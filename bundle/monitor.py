"""Root oneshot monitor; never creates a Telegram client or restarts services."""
import asyncio
import fcntl
import json
import math
import os
from pathlib import Path
import socket
import sys
import time
import aiohttp
from health import atomic_json
from relay import config, send_bark

UNIT = os.environ.get("MONITOR_UNIT", "tg-bark-relay.service")
HEALTH = Path(os.environ.get("TG_HEALTH_PATH", "/run/tg-bark-relay/health.json"))
STATE_DIR = Path(os.environ.get("MONITOR_STATE_DIR", "/var/lib/tg-bark-monitor"))
STATE = STATE_DIR / "state.json"
MAINTENANCE = Path("/run/tg-bark-maintenance")
COOLDOWN = 1800


def number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite value")
    return value


async def service_state():
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/systemctl", "show", UNIT,
        "--property=ActiveState", "--property=MainPID",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), 5)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError("systemctl show failed")
    values = dict(line.split("=", 1) for line in output.decode().splitlines() if "=" in line)
    return values.get("ActiveState", "unknown"), int(values.get("MainPID", "0"))


async def bark_health(http, c):
    async with http.get(c["bark_url"].rstrip("/") + "/healthz",
                        allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError("Bark health HTTP " + str(response.status))


async def inspect(http, c):
    errors = []
    unit, bark = await asyncio.gather(
        service_state(), bark_health(http, c), return_exceptions=True)
    active, mainpid = "unknown", 0
    if isinstance(unit, BaseException):
        errors.append("无法读取 relay 的 systemd 状态")
    else:
        active, mainpid = unit
        if active != "active":
            errors.append("relay 服务状态：" + active)
    if isinstance(bark, BaseException):
        errors.append("Bark 公网 HTTPS /healthz 检查失败")
    try:
        h = json.loads(HEALTH.read_text())
        age = time.monotonic() - number(h["updated_mono"])
        if age < -2 or age > 45:
            errors.append("relay 健康文件超过 45 秒未更新或来自旧启动")
        elif active == "active" and int(h["pid"]) != mainpid:
            errors.append("健康文件 PID 与 systemd MainPID 不一致")
        elif active == "active":
            age = max(0.0, age)
            remaining = number(h["rpc_suppressed_remaining"])
            deferred = remaining > 0 and remaining - age > -10
            if number(h["rpc_last_ok_age"]) + age > 180 and not deferred:
                errors.append("Telegram RPC 超过 180 秒未成功")
            if not h["worker_alive"]:
                errors.append("Bark outbox worker 已退出")
            elif h["inflight_age"] is not None and number(h["inflight_age"]) + age > 90:
                errors.append("Bark 单次发送超过 90 秒未结束")
            if h.get("delivery_failed", False):
                errors.append("最近一次永久投递失败后尚无成功投递")
            oldest = h["queue_oldest_ready_age"]
            if oldest is not None and number(oldest) + age > 300:
                errors.append("outbox 中可重试消息已等待超过 300 秒")
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        errors.append("relay 健康文件缺失或格式错误")
    return errors


def initial_state():
    return dict(bad=0, good=0, incident=False, alerted=False,
                last_alert=0.0, next_send=0.0, incident_started=None,
                last_fault=[])


def read_state():
    try:
        saved = json.loads(STATE.read_text())
        if not isinstance(saved, dict):
            raise ValueError("state is not an object")
        state = initial_state()
        state.update(saved)
        for key in ("bad", "good"):
            state[key] = max(0, int(state[key]))
        for key in ("last_alert", "next_send"):
            state[key] = max(0.0, number(state[key]))
        if any(type(state[k]) is not bool for k in ("incident", "alerted")):
            raise ValueError("bad incident flags")
        if not isinstance(state["last_fault"], list) or any(
                not isinstance(item, str) for item in state["last_fault"]):
            raise ValueError("bad fault history")
        return state
    except (OSError, ValueError, TypeError, OverflowError):
        return initial_state()


async def once():
    if MAINTENANCE.exists():
        return
    c, state = config(), read_state()
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=10, connect=4),
        trust_env=False,
    ) as http:
        errors = await inspect(http, c)
        now, kind = time.time(), None
        state.update(checked_at=now, errors=errors)
        if errors:
            state["bad"] += 1
            state["good"] = 0
            state["last_fault"] = errors
            if state["bad"] >= 2:
                if not state["incident"]:
                    state["incident_started"] = now
                state["incident"] = True
                if now >= state["next_send"] and now - state["last_alert"] >= COOLDOWN:
                    kind = "fault"
        else:
            state["bad"] = 0
            state["good"] += 1
            if state["incident"] and state["good"] >= 2 and now >= state["next_send"]:
                kind = "recovery"
        # Quiet hours and delivery failures must never count as successful notice.
        state["notifications_enabled"] = os.environ.get("MONITOR_NOTIFY", "1") == "1"
        if not state["notifications_enabled"]:
            # No alert can be pending while notifications are off; start clean when
            # they are re-enabled instead of sending a stale "recovered" message.
            state.update(incident=False, alerted=False, incident_started=None,
                         last_alert=0.0, next_send=0.0)
            atomic_json(STATE, state)
            return
        atomic_json(STATE, state)
        if kind is None:
            return
        if kind == "recovery":
            body = "连续两次检查正常。"
            if not state["alerted"]:
                body += "\n此前故障提醒未成功送达。"
            if state["last_fault"]:
                body += "\n此前故障：" + "；".join(state["last_fault"])
        else:
            body = "\n".join(errors)
        label = os.environ.get("TG_ACCOUNT_LABEL", "").strip()[:20]
        payload = {
            "title": ("TG→Bark 已恢复" if kind == "recovery" else "TG→Bark 监控告警")
            + ("（" + label + "）" if label else ""),
            "body": socket.gethostname() + "\n" + body,
            "group": "tg-bark-monitor", "level": "active",
        }
        if c.get("sound"):
            payload["sound"] = c["sound"]
        try:
            ok, retryable, retry_after, error = await asyncio.wait_for(
                send_bark(http, c, payload), 12)
        except Exception:
            ok, retryable, retry_after, error = False, True, 60, "send_failed"
        now = time.time()
        if ok:
            state.update(next_send=0.0, delivery="ok")
            if kind == "fault":
                state.update(last_alert=now, alerted=True)
            else:
                state.update(incident=False, alerted=False, last_alert=0.0,
                             next_send=0.0, bad=0, good=0,
                             incident_started=None, last_fault=[])
        elif error == "quiet_hours":
            state.update(next_send=now + 60, delivery="quiet_hours")
        else:
            delay = max(60.0, number(retry_after or 0)) if retryable else COOLDOWN
            state.update(next_send=now + delay, delivery="send_failed")
            print("Bark monitor notification not delivered", file=sys.stderr)
        atomic_json(STATE, state)


def main():
    os.umask(0o077)
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE_DIR.chmod(0o700)
    with (STATE_DIR / "monitor.lock").open("a") as lock:
        os.fchmod(lock.fileno(), 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        try:
            asyncio.run(once())
        except Exception as exc:
            print("Bark monitor failed: " + type(exc).__name__, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

