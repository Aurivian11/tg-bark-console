"""Health supervision for an already connected, authorized Telegram client."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import socket
import tempfile
import time
from telethon.tl.functions.updates import GetStateRequest

HEALTH = Path(os.environ.get("TG_HEALTH_PATH", "/run/tg-bark-relay/health.json"))
UNFINISHED = ("pending", "retry", "inflight")


class AuthRequired(RuntimeError):
    pass


def auth_error(exc):
    return getattr(exc, "code", None) == 401 or type(exc).__name__ in {
        "AuthKeyUnregisteredError", "AuthKeyDuplicatedError",
        "SessionRevokedError", "SessionExpiredError",
    }


def atomic_json(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def notify(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.2)
        sock.connect(address)
        sock.sendall(message.encode())


async def sleep_until_stop(stop, seconds):
    try:
        await asyncio.wait_for(stop.wait(), max(0.01, seconds))
    except asyncio.TimeoutError:
        pass


def check_task(task, name):
    if not task.done():
        return
    if task.cancelled():
        raise RuntimeError(name + " unexpectedly cancelled")
    exc = task.exception()
    if exc is not None:
        if auth_error(exc):
            raise AuthRequired(type(exc).__name__) from exc
        raise exc
    raise RuntimeError(name + " unexpectedly exited")


async def supervise(client, box, stop, worker):
    started = time.monotonic()
    rpc = dict(last_ok=None, failures=0, failed_since=None,
               status="starting", suppressed_until=0.0, error=None)

    async def probe():
        next_probe = time.monotonic()
        while not stop.is_set():
            await sleep_until_stop(stop, next_probe - time.monotonic())
            if stop.is_set():
                return
            rpc["status"] = "checking"
            try:
                await asyncio.wait_for(
                    client(GetStateRequest(), flood_sleep_threshold=0), 8)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                now = time.monotonic()
                if auth_error(exc):
                    raise AuthRequired(type(exc).__name__) from exc
                if type(exc).__name__ in {"FloodWaitError", "FloodPremiumWaitError"}:
                    wait = max(1, int(getattr(exc, "seconds", 60)))
                    rpc.update(status="flood_wait", suppressed_until=now + wait,
                               failures=0, failed_since=None, error=type(exc).__name__)
                    next_probe = now + wait
                    continue
                rpc["failures"] += 1
                if rpc["failed_since"] is None:
                    rpc["failed_since"] = now
                rpc.update(status="failed", suppressed_until=0.0,
                           error=type(exc).__name__)
            else:
                rpc.update(last_ok=time.monotonic(), failures=0, failed_since=None,
                           status="ok", suppressed_until=0.0, error=None)
            next_probe = time.monotonic() + 60

    rpc_task = asyncio.create_task(probe(), name="telegram-health-rpc")
    ready = False
    try:
        while not stop.is_set():
            tick, wall = time.monotonic(), time.time()
            check_task(worker, "outbox worker")
            check_task(rpc_task, "Telegram probe")
            failed_age = tick - rpc["failed_since"] if rpc["failed_since"] is not None else 0.0
            if rpc["failures"] >= 3 and failed_age > 180:
                raise RuntimeError("Telegram RPC continuously failing >180s")
            inflight = box.inflight_since
            inflight_age = max(0.0, tick - inflight) if inflight is not None else None
            if inflight_age is not None and inflight_age > 90:
                raise RuntimeError("Bark send stalled >90s")
            marks = ",".join("?" for _ in UNFINISHED)
            row = box.db.execute(
                f"""SELECT COUNT(*) AS n, MIN(created) AS oldest,
                    MIN(CASE WHEN COALESCE(next_try,0)<=? THEN
                        MAX(created,COALESCE(next_try,0)) END) AS oldest_ready
                    FROM outbox WHERE state IN ({marks})""",
                (wall, *UNFINISHED)).fetchone()
            delivery = box.db.execute("""SELECT
                COUNT(CASE WHEN state='dead' THEN 1 END) AS dead_total,
                MAX(CASE WHEN state='dead' THEN next_try END) AS failed,
                MAX(CASE WHEN state='sent' THEN next_try END) AS sent
                FROM outbox WHERE state IN ('dead','sent')""").fetchone()
            delivery_failed = delivery["failed"] is not None and (
                delivery["sent"] is None or delivery["failed"] > delivery["sent"])
            last_ok = rpc["last_ok"] if rpc["last_ok"] is not None else started
            atomic_json(HEALTH, {
                "version": 1, "pid": os.getpid(), "updated": wall,
                "updated_mono": tick, "uptime": tick - started,
                "rpc_status": rpc["status"], "rpc_error": rpc["error"],
                "rpc_failures": rpc["failures"], "rpc_failure_age": failed_age,
                "rpc_last_ok_age": tick - last_ok,
                "rpc_ever_ok": rpc["last_ok"] is not None,
                "rpc_suppressed_remaining": max(0.0, rpc["suppressed_until"] - tick),
                "worker_alive": True, "inflight_age": inflight_age,
                "queue_pending": row["n"],
                "dead_total": delivery["dead_total"], "delivery_failed": delivery_failed,
                "last_delivery_failed_at": delivery["failed"],
                "last_delivery_success_at": delivery["sent"],
                "queue_oldest_age": max(0.0, wall - row["oldest"]) if row["oldest"] is not None else None,
                "queue_oldest_ready_age": max(0.0, wall - row["oldest_ready"]) if row["oldest_ready"] is not None else None,
            })
            notify(("READY=1\n" if not ready else "") + "WATCHDOG=1")
            ready = True
            await sleep_until_stop(stop, 15 - (time.monotonic() - tick))
    finally:
        rpc_task.cancel()
        await asyncio.gather(rpc_task, return_exceptions=True)

