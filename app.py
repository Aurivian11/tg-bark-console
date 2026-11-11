"""Private Telegram/Bark console. Secrets stay in memory or privileged helpers."""

import asyncio, contextlib, hashlib, hmac, json, os, re, secrets, time, uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from remote import (
    SSH,
    RemoteError,
    validate_target,
    validate_endpoint,
    validate_fingerprint,
    probe_fingerprint,
    MAX_OUTPUT,
)

ROOT = Path(__file__).resolve().parent
AGENT_SOCKET = os.environ.get("CONSOLE_AGENT_SOCKET", "/run/tg-bark-console-ipc/control.sock")
ORIGIN = os.environ.get("CONSOLE_ORIGIN", "https://localhost:9443").rstrip("/")
if urlsplit(ORIGIN).scheme != "https" or urlsplit(ORIGIN).path:
    raise RuntimeError("CONSOLE_ORIGIN must be an HTTPS origin")
HOST = urlsplit(ORIGIN).netloc
COOKIE = "__Host-tgbark"
SESSION_TTL = 1800
SESSION_MAX = 8 * 3600
JOB_TTL = 1800
JOB_MAX = 2 * 3600
SESSIONS = {}
JOBS = {}
CONNECTING = set()
ATTEMPTS = defaultdict(deque)
LOCAL_LOCK = asyncio.Lock()
ERROR_TEXT = {
    "invalid_request": "请核对填写的信息。",
    "unauthorized": "请先登录控制台。",
    "csrf_failed": "页面验证已失效，请刷新后重试。",
    "rate_limited": "尝试过于频繁，请稍后重试。",
    "login_failed": "管理密码不正确。",
    "admin_unavailable": "管理密码尚未配置。",
    "invalid_target": "请填写公网 IP、有效 SSH 端口、root 用户和密码。",
    "ssh_auth_failed": "SSH 密码验证失败。",
    "ssh_connect_failed": "无法连接目标 SSH，请检查地址、端口和网络。",
    "ssh_disconnected": "SSH 连接已断开，请重新连接。",
    "preflight_failed": "目标服务器检查未通过，请先处理冲突。",
    "fingerprint_mismatch": "SSH 主机指纹不匹配。",
    "job_not_found": "任务不存在或已过期。",
    "job_busy": "该服务器已有正在进行的任务。",
    "job_not_ready": "请先完成安装。",
    "operation_timeout": "操作超时，请稍后重试。",
    "helper_failed": "操作未完成，请检查服务状态后重试。",
    "helper_unavailable": "配置服务暂不可用，请稍后重试。",
    "invalid_helper_response": "服务返回异常，请稍后重试。",
    "installation_failed": "安装未完成，可在同一任务重试。",
    "installation_timeout": "安装超时，可在同一任务中重试。",
    "installer_unavailable": "安装模板尚未准备好。",
    "upload_failed": "安装文件传输失败。",
    "login_interrupted": "Telegram 登录已中断，请重新开始。",
    "login_not_started": "请先发送 Telegram 登录验证码。",
    "invalid_code": "验证码不正确，请重新输入。",
    "invalid_password": "两步验证密码不正确，请重试。",
    "invalid_ticket": "登录授权已过期，请重新登录 Telegram。",
    "invalid_settings": "通知配置无效，请检查输入。",
    "body_too_large": "提交内容过大。",
    "origin_denied": "请求来源不允许。",
    "invalid_phone": "请填写带国家区号的手机号。",
    "expired_code": "验证码已过期，请重新发送。",
    "service_failed": "服务启动失败，已尝试恢复原配置。",
}
ERROR_TEXT.update(
    {
        "settings_invalid": "通知配置无效，请检查填写内容。",
        "api_invalid": "Telegram API ID 或 API Hash 格式不正确。",
        "bark_key_invalid": "Bark Key 格式不正确。",
        "bark_missing": "请先填写 Bark 地址和设备 Key。",
        "bark_url_invalid": "Bark 地址必须是有效的公网 HTTPS 服务地址。",
        "busy": "另一个配置操作正在进行，请稍后重试。",
        "chats_unavailable": "暂时无法读取聊天列表，请先完成 Telegram 登录。",
        "group_invalid": "请填写有效的群 ID。",
        "health_failed": "服务未通过健康检查，已尝试恢复旧配置。",
        "login_required": "请先完成 Telegram 登录验证。",
        "push_failed": "测试通知发送失败，请检查 Bark 地址和 Key。",
        "quiet_invalid": "免打扰时间格式不正确。",
        "sound_invalid": "铃声名称格式不正确。",
        "telegram_missing": "请先填写 Telegram API 信息并完成登录。",
        "ticket_invalid": "登录授权已失效，请重新登录 Telegram。",
        "service_timeout": "服务操作超时，请查看状态后重试。",
    }
)
ERROR_TEXT.update({"installation_failed": "安装未完成，请查看上方进度中的原因后，可在同一任务重试。"})
ERROR_TEXT.update({"fingerprint_required": "请先获取并核对服务器指纹，再输入密码连接。"})
ERROR_TEXT.update(
    {
        "account_invalid": "账号标识不正确。",
        "account_not_found": "账号不存在或已被删除，请刷新页面。",
        "account_limit": "账号数量已达上限。",
        "account_protected": "原始账号不能删除。",
        "label_invalid": "账号名称最多 20 个字，不能包含引号、反斜杠或换行。",
    }
)
MAIN_ACCOUNT = "main"
ACCOUNT_RE = re.compile(r"[a-z0-9]{1,16}")


def account_of(request):
    """Which Telegram account a /api/local request targets (?account=, default main)."""
    value = request.query_params.get("account", MAIN_ACCOUNT)
    if not ACCOUNT_RE.fullmatch(value):
        raise APIError("account_invalid")
    return value


def local_scope(account):
    # The main account keeps the historical "local" scope for login flows and tickets.
    return "local" if account == MAIN_ACCOUNT else "local:" + account


ERROR_TEXT.update(
    {
        "request_invalid": "请求格式不正确，请核对填写内容后重试。",
        "telegram_login_failed": "Telegram 登录未完成，请检查连接后重试。",
        "phone_invalid": "Telegram 不接受这个手机号，请核对国家区号。",
        "code_expired": "验证码已过期，请重新发送。",
        "timeout": "Telegram 登录等待超时，请重新开始。",
        "attempt_limit": "登录尝试次数过多，请重新开始。",
    }
)


class APIError(Exception):
    def __init__(self, code, status=400):
        self.code = code
        self.status = status


def public_error(code):
    code = (
        code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,64}", code) else "helper_failed"
    )
    return {"code": code, "message": ERROR_TEXT.get(code, "操作未完成，请核对配置或稍后重试。")}


def redact(data):
    if isinstance(data, dict):
        return {
            k: redact(v)
            for k, v in data.items()
            if k.lower()
            not in {
                "api_hash",
                "bark_key",
                "password",
                "code",
                "phone",
                "auth_key",
                "session",
                "raw_env",
            }
        }
    if isinstance(data, list):
        return [redact(x) for x in data]
    return data


def helper_result(data):
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        raise APIError("invalid_helper_response", 502)
    if not data["ok"]:
        error = data.get("error", {})
        code = error.get("code") if isinstance(error, dict) else "helper_failed"
        return JSONResponse({"ok": False, "error": public_error(code)}, status_code=400)
    return redact(data)


@dataclass
class Session:
    owner: str
    csrf: str
    created: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    flows: dict = field(default_factory=dict)
    tickets: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def expired(self):
        now = time.monotonic()
        return now - self.touched > SESSION_TTL or now - self.created > SESSION_MAX


@dataclass
class Job:
    id: str
    owner: str
    host: str
    port: int
    ssh: object
    checks: list
    fingerprint: str
    phase: str = "preflight"
    progress: list = field(default_factory=list)
    error: object = None
    created: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: object = None
    bark_url: object = None
    console: object = None

    def expired(self):
        now = time.monotonic()
        return now - self.touched > JOB_TTL or now - self.created > JOB_MAX

    def view(self):
        owner = next(
            (s for s in SESSIONS.values() if s.owner == self.owner and not s.expired()), None
        )
        return {
            "ok": True,
            "id": self.id,
            "host": self.host,
            "port": self.port,
            "phase": self.phase,
            "fingerprint": self.fingerprint,
            "bark_url": self.bark_url,
            "console": self.console if self.phase in ("ready", "configured") else None,
            "checks": self.checks,
            "progress": list(self.progress[-100:]),
            "error": self.error,
            "telegram": flow_status(owner, self.id),
        }


def flow_status(s, scope):
    if s is None:
        return None
    ticket = s.tickets.get(scope)
    if ticket and ticket[1] > time.monotonic():
        return {"event": "authorized", "ticket": ticket[0]}
    flow = s.flows.get(scope)
    if flow is not None and flow.phase in ("code_required", "password_required"):
        return {"event": flow.phase}
    return None


def session_for(request, required=True, touch=True):
    token = request.cookies.get(COOKIE, "")
    key = hashlib.sha256(token.encode()).hexdigest() if token else ""
    s = SESSIONS.get(key)
    if s is None or s.expired():
        if required:
            raise APIError("unauthorized", 401)
        return None
    if touch:
        s.touched = time.monotonic()
    return s


def require_write(request):
    s = session_for(request)
    if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), s.csrf):
        raise APIError("csrf_failed", 403)
    return s


def job_for(s, job_id, ready=False):
    j = JOBS.get(job_id)
    if j is None or j.owner != s.owner or j.expired():
        raise APIError("job_not_found", 404)
    j.touched = time.monotonic()
    if ready and j.phase not in ("ready", "configured"):
        raise APIError("job_not_ready", 409)
    return j


def writable_settings(data):
    if not isinstance(data, dict):
        raise APIError("invalid_settings")
    allowed = {
        "api_id",
        "api_hash",
        "bark_url",
        "bark_key",
        "sound",
        "channels_enabled",
        "private_enabled",
        "quiet_windows",
        "all_message_group_ids",
        "quiet_mode",
        "monitor_enabled",
        "account_label",
    }
    derived = {"api_hash_configured", "bark_key_configured"}
    if set(data) - allowed - derived:
        raise APIError("invalid_settings")
    return {k: v for k, v in data.items() if k in allowed}


async def payload(request):
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, TypeError):
        raise APIError("invalid_request") from None


def prune_attempts(now, limit=1024, window=300):
    # Forget only stale or oldest sources; never reset everyone's counters at once.
    for key in [k for k, h in ATTEMPTS.items() if not h or now - h[-1] > window]:
        ATTEMPTS.pop(key, None)
    while len(ATTEMPTS) > limit:
        ATTEMPTS.pop(min(ATTEMPTS, key=lambda k: ATTEMPTS[k][-1]), None)


def verify_password(password):
    if not isinstance(password, str) or not 1 <= len(password) <= 256:
        return False
    location = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/etc/tg-bark-console")) / "admin.json"
    try:
        d = json.loads(location.read_text())
        value = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(d["salt"]),
            n=int(d.get("n", 16384)),
            r=int(d.get("r", 8)),
            p=int(d.get("p", 1)),
            dklen=32,
        )
        return hmac.compare_digest(value, bytes.fromhex(d["hash"]))
    except Exception:
        raise APIError("admin_unavailable", 503) from None


def local_request(action, data, account):
    request = {"action": action, "payload": data}
    if account != MAIN_ACCOUNT:
        request["account"] = account
    return request


async def invoke_local(action, data, account=MAIN_ACCOUNT):
    writer = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(AGENT_SOCKET, limit=MAX_OUTPUT + 1), 5
        )
        writer.write(b'{"mode":"control"}\n')
        writer.write(
            (json.dumps(local_request(action, data, account), ensure_ascii=False) + "\n").encode()
        )
        await writer.drain()
        raw = await asyncio.wait_for(
            read_bounded(reader), 300 if action in ("save", "activate", "service") else 40
        )
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except asyncio.TimeoutError:
        raise APIError("operation_timeout", 504) from None
    except (ValueError, TypeError):
        raise APIError("invalid_helper_response", 502) from None
    except OSError:
        raise APIError("helper_unavailable", 503) from None
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def read_bounded(stream, limit=MAX_OUTPUT):
    chunks = []
    size = 0
    while True:
        chunk = await stream.read(32768)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > limit:
            raise APIError("invalid_helper_response", 502)
        chunks.append(chunk)


class LocalLogin:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.phase = "start"

    @classmethod
    async def create(cls):
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(AGENT_SOCKET, limit=32768), 5
            )
            writer.write(b'{"mode":"login"}\n')
            await writer.drain()
            return cls(reader, writer)
        except asyncio.TimeoutError:
            raise APIError("operation_timeout", 504) from None
        except OSError:
            raise APIError("helper_unavailable", 503) from None

    async def close(self):
        self.writer.close()
        with contextlib.suppress(Exception):
            await self.writer.wait_closed()

    async def exchange(self, data):
        try:
            self.writer.write((json.dumps(data, ensure_ascii=False) + "\n").encode())
            await self.writer.drain()
            line = await asyncio.wait_for(self.reader.readline(), 75)
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError()
            event = value.get("event")
            if event != "error" or not value.get("retryable"):
                self.phase = event
            if event == "authorized" or (event == "error" and not value.get("retryable")):
                await self.close()
            return value
        except asyncio.TimeoutError:
            await self.close()
            raise APIError("operation_timeout", 504) from None
        except Exception:
            await self.close()
            raise APIError("login_interrupted", 502) from None


async def close_flow(flow):
    if isinstance(flow, LocalLogin):
        await flow.close()
    else:
        await asyncio.to_thread(flow.close)


async def close_session(s):
    for flow in list(s.flows.values()):
        with contextlib.suppress(Exception):
            await close_flow(flow)
    s.flows.clear()
    s.tickets.clear()
    for jid, j in list(JOBS.items()):
        if j.owner == s.owner:
            j.phase = "expired"
            j.ssh.close()
            if j.task:
                j.task.cancel()
            JOBS.pop(jid, None)


async def cleanup_loop():
    while True:
        await asyncio.sleep(30)
        for key, s in list(SESSIONS.items()):
            if s.expired():
                SESSIONS.pop(key, None)
                await close_session(s)
        for jid, j in list(JOBS.items()):
            if j.expired():
                j.ssh.close()
                if j.task:
                    j.task.cancel()
                JOBS.pop(jid, None)
                for s in SESSIONS.values():
                    flow = s.flows.pop(jid, None)
                    s.tickets.pop(jid, None)
                    if flow:
                        with contextlib.suppress(Exception):
                            await close_flow(flow)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        for s in list(SESSIONS.values()):
            await close_session(s)
        SESSIONS.clear()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class SecurityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        method = scope["method"]
        path = scope.get("path", "")

        async def secure_send(message):
            if message["type"] == "http.response.start":
                extra = {
                    b"cache-control": b"no-store, max-age=0",
                    b"pragma": b"no-cache",
                    b"x-content-type-options": b"nosniff",
                    b"x-frame-options": b"DENY",
                    b"referrer-policy": b"no-referrer",
                    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
                    b"content-security-policy": b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'",
                }
                message["headers"] = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() not in extra
                ] + list(extra.items())
            await send(message)

        async def deny(code, status):
            return await JSONResponse(
                {"ok": False, "error": public_error(code)}, status_code=status
            )(scope, receive, secure_send)

        if headers.get(b"host", b"").decode().lower() != HOST.lower():
            return await deny("origin_denied", 403)
        if method not in ("GET", "HEAD", "POST"):
            return await deny("invalid_request", 405)
        if method == "POST":
            if headers.get(b"origin", b"").decode() != ORIGIN:
                return await deny("origin_denied", 403)
            if (
                headers.get(b"content-type", b"").split(b";")[0].strip().lower()
                != b"application/json"
            ):
                return await deny("invalid_request", 415)
            chunks = []
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > 32768:
                    return await deny("body_too_large", 413)
                chunks.append(chunk)
                if not message.get("more_body"):
                    break
            raw = b"".join(chunks)
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return await receive()

            return await self.app(scope, replay, secure_send)
        return await self.app(scope, receive, secure_send)


app.add_middleware(SecurityMiddleware)


@app.exception_handler(APIError)
async def api_error(request, exc):
    return JSONResponse({"ok": False, "error": public_error(exc.code)}, status_code=exc.status)


@app.exception_handler(RemoteError)
async def remote_error(request, exc):
    return JSONResponse({"ok": False, "error": public_error(exc.code)}, status_code=400)


@app.exception_handler(Exception)
async def unexpected_error(request, exc):
    return JSONResponse({"ok": False, "error": public_error("helper_failed")}, status_code=500)


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html", media_type="text/html")


@app.get("/app.js")
async def javascript():
    return FileResponse(ROOT / "static" / "app.js", media_type="text/javascript")


@app.get("/style.css")
async def stylesheet():
    return FileResponse(ROOT / "static" / "style.css", media_type="text/css")


@app.get("/api/session")
async def session_status(request: Request):
    s = session_for(request, required=False)
    return {
        "ok": True,
        "authenticated": bool(s),
        "csrf": s.csrf if s else None,
        "deployments": [
            j.view() for j in JOBS.values() if s and j.owner == s.owner and not j.expired()
        ],
        "telegram": flow_status(s, local_scope(account_of(request))),
    }


@app.post("/api/login")
async def login(request: Request):
    data = await payload(request)
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1"):
        peer = request.headers.get("x-real-ip", peer)
    now = time.monotonic()
    if len(ATTEMPTS) > 1024:
        prune_attempts(now)
    history = ATTEMPTS[peer]
    while history and now - history[0] > 300:
        history.popleft()
    if len(history) >= 5:
        raise APIError("rate_limited", 429)
    history.append(now)
    valid = await asyncio.to_thread(verify_password, data.get("password"))
    data.clear()
    if not valid:
        raise APIError("login_failed", 401)
    old = session_for(request, required=False)
    if old:
        await close_session(old)
        for key, s in list(SESSIONS.items()):
            if s is old:
                SESSIONS.pop(key, None)
    if len(SESSIONS) >= 32:
        raise APIError("rate_limited", 429)
    history.clear()
    token = secrets.token_urlsafe(32)
    s = Session(secrets.token_hex(16), secrets.token_urlsafe(32))
    SESSIONS[hashlib.sha256(token.encode()).hexdigest()] = s
    response = JSONResponse({"ok": True, "authenticated": True, "csrf": s.csrf})
    response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", path="/")
    return response


@app.post("/api/logout")
async def logout(request: Request):
    s = require_write(request)
    await close_session(s)
    for key, value in list(SESSIONS.items()):
        if value is s:
            SESSIONS.pop(key, None)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


@app.get("/api/local/accounts")
async def local_accounts(request: Request):
    session_for(request)
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("accounts", {}))


@app.post("/api/local/accounts")
async def local_create_account(request: Request):
    require_write(request)
    data = await payload(request)
    label = data.get("label")
    if set(data) != {"label"} or not isinstance(label, str) or not 1 <= len(label.strip()) <= 20:
        raise APIError("label_invalid")
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("create_account", {"label": label.strip()}))


@app.post("/api/local/accounts/delete")
async def local_delete_account(request: Request):
    s = require_write(request)
    data = await payload(request)
    ident = data.get("id")
    if set(data) != {"id"} or not isinstance(ident, str) or not ACCOUNT_RE.fullmatch(ident):
        raise APIError("account_invalid")
    if ident == MAIN_ACCOUNT:
        raise APIError("account_protected")
    async with s.lock:
        flow = s.flows.pop(local_scope(ident), None)
        s.tickets.pop(local_scope(ident), None)
        if flow:
            with contextlib.suppress(Exception):
                await close_flow(flow)
        async with LOCAL_LOCK:
            return helper_result(await invoke_local("delete_account", {"id": ident}))


@app.get("/api/local/status")
async def local_status(request: Request):
    session_for(request)
    account = account_of(request)
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("status", {}, account))


@app.get("/api/local/chats")
async def local_chats(request: Request):
    session_for(request)
    account = account_of(request)
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("chats", {}, account))


@app.post("/api/local/settings")
async def local_settings(request: Request):
    require_write(request)
    account = account_of(request)
    data = writable_settings(await payload(request))
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("save", data, account))


@app.post("/api/local/test")
async def local_test(request: Request):
    require_write(request)
    account = account_of(request)
    async with LOCAL_LOCK:
        return helper_result(await invoke_local("test", {}, account))


@app.post("/api/local/service")
async def local_service(request: Request):
    require_write(request)
    account = account_of(request)
    data = await payload(request)
    if data.get("operation") not in ("start", "stop", "restart"):
        raise APIError("invalid_request")
    async with LOCAL_LOCK:
        return helper_result(
            await invoke_local("service", {"operation": data["operation"]}, account)
        )


def validate_login_start(data):
    phone = str(data.get("phone", "")).replace(" ", "").replace("-", "")
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", phone):
        raise APIError("invalid_phone")
    value = {"phone": phone}
    if data.get("api_id") not in (None, ""):
        api_id = data["api_id"]
        if isinstance(api_id, bool) or not str(api_id).isdigit() or not 1 <= int(api_id) < 2**31:
            raise APIError("invalid_request")
        value["api_id"] = int(api_id)
    if data.get("api_hash"):
        if not isinstance(data["api_hash"], str) or not re.fullmatch(
            r"[a-fA-F0-9]{32}", data["api_hash"]
        ):
            raise APIError("invalid_request")
        value["api_hash"] = data["api_hash"]
    return value


def validate_login_submit(flow, data):
    if flow.phase == "code_required":
        code = str(data.get("code", "")).replace(" ", "")
        if not re.fullmatch(r"[0-9]{3,10}", code):
            raise APIError("invalid_code")
        return {"code": code}
    if flow.phase == "password_required":
        password = data.get("password")
        if not isinstance(password, str) or not 1 <= len(password) <= 512 or "\x00" in password:
            raise APIError("invalid_password")
        return {"password": password}
    raise APIError("login_not_started", 409)


def login_event(s, scope, event):
    name = event.get("event")
    if name == "authorized":
        ticket = event.get("ticket")
        if not isinstance(ticket, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,160}", ticket):
            raise APIError("invalid_helper_response", 502)
        s.tickets[scope] = (ticket, time.monotonic() + 1800)
        s.flows.pop(scope, None)
        return {"ok": True, "event": name, "ticket": ticket}
    if name in ("code_required", "password_required"):
        return {"ok": True, "event": name}
    if name == "error":
        raw = event.get("error", {})
        code = event.get("code") or (raw.get("code") if isinstance(raw, dict) else None)
        if code == "login_failed":
            code = "telegram_login_failed"  # Older login helpers use this code too.
        retry = event.get("retryable") is True
        if not retry:
            s.flows.pop(scope, None)
        error = public_error(code)
        return {
            "ok": False,
            "event": "error",
            "code": error["code"],
            "error": error,
            "retryable": retry,
        }
    raise APIError("invalid_helper_response", 502)


async def start_login(s, scope, data, j=None):
    value = validate_login_start(data)
    old = s.flows.pop(scope, None)
    s.tickets.pop(scope, None)
    if old:
        await close_flow(old)
    flow = await LocalLogin.create() if j is None else await asyncio.to_thread(j.ssh.login)
    s.flows[scope] = flow
    try:
        event = (
            await flow.exchange(value)
            if isinstance(flow, LocalLogin)
            else await asyncio.to_thread(flow.exchange, value)
        )
        return login_event(s, scope, event)
    except Exception:
        s.flows.pop(scope, None)
        await close_flow(flow)
        raise
    finally:
        value.clear()
        data.clear()


async def submit_login(s, scope, data):
    flow = s.flows.get(scope)
    if flow is None:
        raise APIError("login_not_started", 409)
    value = validate_login_submit(flow, data)
    try:
        event = (
            await flow.exchange(value)
            if isinstance(flow, LocalLogin)
            else await asyncio.to_thread(flow.exchange, value)
        )
        return login_event(s, scope, event)
    except Exception:
        s.flows.pop(scope, None)
        await close_flow(flow)
        raise
    finally:
        value.clear()
        data.clear()


def activate_payload(s, scope, data):
    stored = s.tickets.get(scope)
    ticket = data.get("ticket")
    settings = data.get("settings", {})
    if (
        not isinstance(ticket, str)
        or not stored
        or stored[1] < time.monotonic()
        or not hmac.compare_digest(stored[0], ticket)
    ):
        raise APIError("invalid_ticket", 403)
    if not isinstance(settings, dict):
        raise APIError("invalid_settings")
    return {"ticket": ticket, "settings": writable_settings(settings)}


@app.post("/api/local/telegram/start")
async def local_telegram_start(request: Request):
    s = require_write(request)
    scope = local_scope(account_of(request))
    data = await payload(request)
    async with s.lock:
        return await start_login(s, scope, data)


@app.post("/api/local/telegram/submit")
async def local_telegram_submit(request: Request):
    s = require_write(request)
    scope = local_scope(account_of(request))
    data = await payload(request)
    async with s.lock:
        return await submit_login(s, scope, data)


@app.post("/api/local/activate")
async def local_activate(request: Request):
    s = require_write(request)
    account = account_of(request)
    scope = local_scope(account)
    data = await payload(request)
    async with s.lock:
        value = activate_payload(s, scope, data)
        async with LOCAL_LOCK:
            result = await invoke_local("activate", value, account)
        if result.get("ok"):
            s.tickets.pop(scope, None)
        return helper_result(result)


@app.post("/api/deployments/fingerprint")
async def deployment_fingerprint(request: Request):
    # Step one of the wizard: no credentials leave the console until the host key is confirmed.
    require_write(request)
    host, port = validate_endpoint(await payload(request))
    if len(CONNECTING) >= 20:
        raise APIError("rate_limited", 429)
    return {
        "ok": True,
        "host": host,
        "port": port,
        "fingerprint": await asyncio.to_thread(probe_fingerprint, host, port),
    }


@app.post("/api/deployments")
async def create_deployment(request: Request):
    s = require_write(request)
    data = await payload(request)
    host, port, password = validate_target(data)
    target = (host, port)
    if target in CONNECTING or any(
        (j.host, j.port) == target and not j.expired() and all(c["ok"] for c in j.checks)
        for j in JOBS.values()
    ):
        raise APIError("job_busy", 409)
    if len(JOBS) + len(CONNECTING) >= 20 or sum(j.owner == s.owner for j in JOBS.values()) >= 10:
        raise APIError("rate_limited", 429)
    fingerprint = validate_fingerprint(data.get("fingerprint"))
    CONNECTING.add(target)
    ssh = None
    try:
        ssh = await asyncio.to_thread(SSH, host, port, password, fingerprint)
        password = None
        data.clear()
        checks = await asyncio.to_thread(ssh.preflight)
        job = Job(uuid.uuid4().hex, s.owner, host, port, ssh, checks, ssh.fingerprint)
        JOBS[job.id] = job
        if not all(c["ok"] for c in checks):
            ssh.close()
            job.error = public_error("preflight_failed")
        return job.view()
    except Exception:
        if ssh:
            ssh.close()
        raise
    finally:
        password = None
        data.clear()
        CONNECTING.discard(target)


@app.get("/api/deployments/{job_id}")
async def get_deployment(job_id: str, request: Request):
    return job_for(session_for(request), job_id).view()


async def install_job(j):
    async with j.lock:

        def progress(item):
            if j.phase == "installing":
                j.progress.append(item)
                if len(j.progress) > 100:
                    del j.progress[:-100]

        try:
            installed = await asyncio.to_thread(j.ssh.install, j.id, progress)
            if isinstance(installed, dict) and isinstance(installed.get("bark_url"), str):
                j.bark_url = installed["bark_url"]
            if isinstance(installed, dict) and installed.get("console_url"):
                # The new server's own console: the user finishes Telegram and Bark setup there.
                j.console = {
                    "url": installed["console_url"],
                    "admin_password": installed.get("admin_password"),
                }
            result = await asyncio.to_thread(j.ssh.control, "status", {})
            if not result.get("ok"):
                raise RemoteError("installation_failed")
            j.phase = "ready"
            j.error = None
            j.touched = time.monotonic()
        except asyncio.CancelledError:
            j.phase = "expired"
            j.ssh.close()
            raise
        except Exception as exc:
            j.phase = "error"
            j.error = public_error(
                exc.code if isinstance(exc, RemoteError) else "installation_failed"
            )


@app.post("/api/deployments/{job_id}/install")
async def install_deployment(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id)
    data = await payload(request)
    if j.phase not in ("preflight", "error"):
        raise APIError("job_busy", 409)
    if not all(c["ok"] for c in j.checks):
        raise APIError("preflight_failed", 409)
    fingerprint = data.get("fingerprint")
    if not isinstance(fingerprint, str) or not hmac.compare_digest(fingerprint, j.fingerprint):
        raise APIError("fingerprint_mismatch", 409)
    j.phase = "installing"
    j.error = None
    j.task = asyncio.create_task(install_job(j))
    return j.view()


@app.post("/api/deployments/{job_id}/close")
async def close_deployment(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id)
    j.phase = "expired"
    j.ssh.close()
    if j.task:
        j.task.cancel()
    flow = s.flows.pop(job_id, None)
    s.tickets.pop(job_id, None)
    if flow:
        await close_flow(flow)
    JOBS.pop(job_id, None)
    return {"ok": True}


@app.get("/api/deployments/{job_id}/status")
async def remote_status(job_id: str, request: Request):
    j = job_for(session_for(request), job_id, True)
    async with j.lock:
        return helper_result(await asyncio.to_thread(j.ssh.control, "status", {}))


@app.get("/api/deployments/{job_id}/chats")
async def remote_chats(job_id: str, request: Request):
    j = job_for(session_for(request), job_id, True)
    async with j.lock:
        return helper_result(await asyncio.to_thread(j.ssh.control, "chats", {}))


@app.post("/api/deployments/{job_id}/settings")
async def remote_settings(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    data = writable_settings(await payload(request))
    async with j.lock:
        return helper_result(await asyncio.to_thread(j.ssh.control, "save", data))


@app.post("/api/deployments/{job_id}/test")
async def remote_test(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    async with j.lock:
        return helper_result(await asyncio.to_thread(j.ssh.control, "test", {}))


@app.post("/api/deployments/{job_id}/service")
async def remote_service(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    data = await payload(request)
    if data.get("operation") not in ("start", "stop", "restart"):
        raise APIError("invalid_request")
    async with j.lock:
        return helper_result(
            await asyncio.to_thread(j.ssh.control, "service", {"operation": data["operation"]})
        )


@app.post("/api/deployments/{job_id}/telegram/start")
async def remote_telegram_start(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    data = await payload(request)
    async with j.lock:
        return await start_login(s, job_id, data, j)


@app.post("/api/deployments/{job_id}/telegram/submit")
async def remote_telegram_submit(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    data = await payload(request)
    async with j.lock:
        return await submit_login(s, job_id, data)


@app.post("/api/deployments/{job_id}/activate")
async def remote_activate(job_id: str, request: Request):
    s = require_write(request)
    j = job_for(s, job_id, True)
    data = await payload(request)
    async with j.lock:
        value = activate_payload(s, job_id, data)
        result = await asyncio.to_thread(j.ssh.control, "activate", value)
        if result.get("ok"):
            s.tickets.pop(job_id, None)
            j.phase = "configured"
        return helper_result(result)
