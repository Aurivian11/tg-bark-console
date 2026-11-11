"""Privileged, fixed-operation Unix broker. No network listener or shell API."""

import asyncio, json, os, pwd, re, shutil, socket, struct, time
from pathlib import Path

SOCKET = Path("/run/tg-bark-console-ipc/control.sock")
AGENT = Path("/opt/tg-bark-console-agent")
PYTHON = "/opt/tg-bark-relay/venv/bin/python"
LIMIT = 32768
ALLOWED_UID = pwd.getpwnam("tg-console").pw_uid
SLOTS = asyncio.Semaphore(4)


def event_error(code, message):
    return (
        json.dumps(
            {
                "ok": False,
                "event": "error",
                "code": code,
                "message": message,
                "error": {"code": code, "message": message},
            },
            ensure_ascii=False,
        )
        + "\n"
    ).encode()


async def send(writer, data):
    try:
        writer.write(data)
        await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass


async def spawn(module):
    return await asyncio.create_subprocess_exec(
        PYTHON,
        "-u",
        "-B",
        str(AGENT / module),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        limit=1048576,
    )


async def control(reader, writer):
    raw = await asyncio.wait_for(reader.readline(), 10)
    if not raw or len(raw) > LIMIT:
        raise ValueError()
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or set(value) - {"action", "payload", "account"}
        or value.get("action")
        not in (
            "status",
            "chats",
            "save",
            "test",
            "service",
            "activate",
            "accounts",
            "create_account",
            "delete_account",
        )
    ):
        raise ValueError()
    p = await spawn("control.py")
    try:
        # Finish the helper even if the HTTP caller disconnects during apply/rollback.
        out, _ = await asyncio.wait_for(p.communicate(raw), 310)
        if p.returncode != 0 or not out or len(out) > 1048576:
            raise ValueError()
        json.loads(out)
        await send(writer, out)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


async def login(reader, writer):
    p = await spawn("login_bridge.py")

    async def incoming():
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                if len(raw) > LIMIT:
                    break
                p.stdin.write(raw)
                await p.stdin.drain()
        except (ValueError, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if not p.stdin.is_closing():
                p.stdin.close()

    async def outgoing():
        while True:
            raw = await p.stdout.readline()
            if not raw:
                break
            if len(raw) > LIMIT:
                raise ValueError()
            json.loads(raw)
            writer.write(raw)
            await writer.drain()

    pump = asyncio.create_task(incoming())
    try:
        await asyncio.wait_for(outgoing(), 620)
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        if not p.stdin.is_closing():
            p.stdin.close()
        try:
            await asyncio.wait_for(p.wait(), 8)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()


async def handle(reader, writer):
    try:
        peer = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _, uid, _ = struct.unpack("3i", peer)
        if uid not in (0, ALLOWED_UID):
            return
        if SLOTS.locked():
            await send(writer, event_error("busy", "另一项操作正在进行，请稍后重试。"))
            return
        async with SLOTS:
            raw = await asyncio.wait_for(reader.readline(), 5)
            if len(raw) > LIMIT:
                raise ValueError()
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"mode"}:
                raise ValueError()
            if data["mode"] == "control":
                await control(reader, writer)
            elif data["mode"] == "login":
                await login(reader, writer)
            else:
                raise ValueError()
    except (ValueError, asyncio.TimeoutError, ConnectionError, OSError):
        await send(writer, event_error("helper_failed", "操作未完成，请检查服务状态后重试。"))
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass


async def cleanup():
    while True:
        parent = Path("/var/lib/tg-bark-console-agent/pending")
        if parent.exists():
            for path in parent.iterdir():
                try:
                    if (
                        re.fullmatch("[0-9a-f]{32}", path.name)
                        and not path.is_symlink()
                        and path.is_dir()
                        and time.time() - path.stat().st_mtime > 2100
                    ):
                        shutil.rmtree(path)
                except OSError:
                    pass
        await asyncio.sleep(300)


async def main():
    if os.geteuid() != 0:
        raise RuntimeError("root required")
    os.umask(0o117)
    SOCKET.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, path=str(SOCKET), limit=LIMIT + 1)
    os.chmod(SOCKET, 0o660)
    task = asyncio.create_task(cleanup())
    try:
        async with server:
            await server.serve_forever()
    finally:
        task.cancel()
        SOCKET.unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
