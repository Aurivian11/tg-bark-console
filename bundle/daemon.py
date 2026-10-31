"""Own the single Telegram client and fail the service on task failure."""
import asyncio
import contextlib
import os
import signal
import sys
import time
import aiohttp
from telethon import TelegramClient
from telethon.tl.functions.updates import GetStateRequest
from relay import Box, Relay, RetryLater, config
from health import AuthRequired, auth_error, notify, sleep_until_stop, supervise


async def main_async():
    c = config()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    box, client, relay, http = None, None, None, None
    tasks = []

    def stopping():
        stop.set()
        if box is not None:
            box.wake.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping)

    async def startup_call(factory):
        while not stop.is_set():
            try:
                return await asyncio.wait_for(factory(), 30)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if auth_error(exc):
                    raise AuthRequired(type(exc).__name__) from exc
                if isinstance(exc, RetryLater):
                    delay = max(1.0, exc.delay)
                elif type(exc).__name__ in {"FloodWaitError", "FloodPremiumWaitError"}:
                    delay = max(1.0, float(exc.seconds))
                else:
                    raise
                until = time.monotonic() + delay
                while not stop.is_set() and time.monotonic() < until:
                    notify("EXTEND_TIMEOUT_USEC=60000000")
                    await sleep_until_stop(stop, min(15, until - time.monotonic()))
        raise asyncio.CancelledError()

    try:
        box = Box(c["db_path"])
        client = TelegramClient(
            c["session"], c["api_id"], c["api_hash"],
            use_ipv6=os.environ.get("TG_USE_IPV6", "0") == "1",
            flood_sleep_threshold=0, request_retries=1,
            connection_retries=3, retry_delay=2, auto_reconnect=True,
            catch_up=True, device_model="Bark Notification Relay",
            system_version="Debian 12", app_version="1.0")
        relay = Relay(client, box, c)
        http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10, connect=4), trust_env=False)

        async def initialize():
            await startup_call(client.connect)
            # A direct authenticated RPC preserves FloodWait/401 distinctions.
            await startup_call(lambda: client(GetStateRequest(), flood_sleep_threshold=0))
            await startup_call(relay.start)

        stopper = asyncio.create_task(stop.wait(), name="stop-signal")
        startup = asyncio.create_task(initialize(), name="relay-startup")
        tasks.extend((stopper, startup))
        await asyncio.wait((stopper, startup), return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            return
        await startup
        worker = asyncio.create_task(relay.worker(stop, http), name="outbox-worker")
        reconcile = asyncio.create_task(relay.reconcile(stop), name="reconcile")
        health = asyncio.create_task(supervise(client, box, stop, worker), name="supervise")
        tasks.extend((worker, reconcile, health))
        done, _ = await asyncio.wait(
            (stopper, worker, reconcile, health), return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            return
        for task in done:
            if task.cancelled():
                raise RuntimeError(task.get_name() + " unexpectedly cancelled")
            exc = task.exception()
            if exc is not None:
                if auth_error(exc):
                    raise AuthRequired(type(exc).__name__) from exc
                raise exc
        raise RuntimeError("relay task unexpectedly exited")
    finally:
        stopping()
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 10)
        if relay is not None:
            relay.close()
        if http is not None:
            await http.close()
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.disconnect(), 10)
        if box is not None:
            box.close()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)


def main():
    try:
        asyncio.run(main_async())
        return 0
    except AuthRequired:
        print("Telegram authorization required; automatic restart disabled", file=sys.stderr)
        return 78
    except Exception as exc:
        print("relay failed: " + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

