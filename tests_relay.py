"""Unit tests for the Telegram -> Bark relay core (bundle/relay.py)."""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("TG_QUIET_WINDOWS", "[[0,10],[480,490]]")
sys.path.insert(0, str(Path(__file__).resolve().parent / "bundle"))

import aiohttp  # noqa: E402
from telethon import types  # noqa: E402

import relay  # noqa: E402

SH = relay.SHANGHAI


def at(hour, minute, second=0):
    return datetime(2026, 11, 11, hour, minute, second, tzinfo=SH)


def channel(cid=100, **kw):
    return types.Channel(id=cid, title="Chan", photo=types.ChatPhotoEmpty(),
                         date=datetime.now(timezone.utc), broadcast=True,
                         access_hash=1, **kw)


def settings(mute_until=None):
    return types.PeerNotifySettings(mute_until=mute_until)


class FakeResponse:
    def __init__(self, status, data=None, headers=None, bad_json=False):
        self.status, self._data = status, data
        self.headers = headers or {}
        self._bad = bad_json

    async def json(self, content_type=None):
        if self._bad:
            raise ValueError("not json")
        return self._data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeHttp:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        if self.error:
            raise self.error
        return self.response


CONF = {"bark_url": "https://bark.example", "bark_key": "devicekey", "sound": "tri_tone"}


class QuietHours(unittest.TestCase):
    def test_quiet_windows(self):
        self.assertTrue(relay.quiet(at(0, 5)))
        self.assertFalse(relay.quiet(at(0, 10)))
        self.assertTrue(relay.quiet(at(8, 9)))
        self.assertFalse(relay.quiet(at(12, 0)))

    def test_seconds_until_quiet_end(self):
        self.assertEqual(relay.seconds_until_quiet_end(at(12, 0)), 0.0)
        self.assertAlmostEqual(relay.seconds_until_quiet_end(at(0, 5, 30)), 270, delta=0.01)

    def test_wrapping_and_all_day_windows(self):
        with patch.object(relay, "QUIET_WINDOWS", [[1380, 60]]):
            self.assertAlmostEqual(relay.seconds_until_quiet_end(at(23, 30)), 5400, delta=0.01)
            self.assertAlmostEqual(relay.seconds_until_quiet_end(at(0, 30)), 1800, delta=0.01)
        with patch.object(relay, "QUIET_WINDOWS", [[0, 1440]]):
            self.assertEqual(relay.seconds_until_quiet_end(at(12, 0)), 3600.0)

    def test_quiet_mode_parsing(self):
        self.assertEqual(relay.quiet_mode("defer"), "defer")
        self.assertEqual(relay.quiet_mode("bogus"), "drop")


class Helpers(unittest.TestCase):
    def test_clipped_keeps_valid_utf8(self):
        self.assertEqual(relay.clipped("abc", 10), "abc")
        out = relay.clipped("你好" * 50, 20)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(len(out.encode()), 20)

    def test_retry_after(self):
        self.assertEqual(relay.retry_after("10"), 10.0)
        self.assertEqual(relay.retry_after(None), 0.0)
        self.assertEqual(relay.retry_after("99999"), 3600.0)
        self.assertEqual(relay.retry_after("garbage"), 0.0)


class SendBark(unittest.IsolatedAsyncioTestCase):
    async def send(self, http):
        with patch.object(relay, "seconds_until_quiet", return_value=float("inf")):
            return await relay.send_bark(http, CONF, {"title": "t", "body": "b", "_x": 1})

    async def test_accepted_and_private_fields_stripped(self):
        http = FakeHttp(FakeResponse(200, {"code": 200}))
        self.assertEqual(await self.send(http), (True, False, 0.0, ""))
        url, body = http.calls[0]
        self.assertEqual(url, "https://bark.example/push")
        self.assertNotIn("_x", body)
        self.assertEqual(body["device_key"], "devicekey")

    async def test_permanent_rejection(self):
        ok, retryable, _, err = await self.send(FakeHttp(FakeResponse(200, {"code": 400})))
        self.assertEqual((ok, retryable, err), (False, False, "bark_code_400"))

    async def test_retryable_responses(self):
        ok, retryable, wait, err = await self.send(
            FakeHttp(FakeResponse(429, {}, {"Retry-After": "7"})))
        self.assertEqual((ok, retryable, wait, err), (False, True, 7.0, "bark_http_429"))
        self.assertTrue((await self.send(FakeHttp(FakeResponse(503))))[1])
        self.assertEqual((await self.send(FakeHttp(FakeResponse(200, bad_json=True))))[3],
                         "bark_invalid_response")
        self.assertTrue((await self.send(FakeHttp(error=aiohttp.ClientError())))[1])

    async def test_quiet_hours_short_circuit(self):
        http = FakeHttp(FakeResponse(200, {"code": 200}))
        with patch.object(relay, "seconds_until_quiet", return_value=0.0):
            result = await relay.send_bark(http, CONF, {})
        self.assertEqual(result[3], "quiet_hours")
        self.assertEqual(http.calls, [])


def message(mid=1, chat_id=555, date=None, **kw):
    base = dict(id=mid, chat_id=chat_id, date=date or datetime.now(timezone.utc),
                out=False, action=None, is_private=True, is_group=False,
                peer_id=types.PeerUser(chat_id), chat=None, input_chat=None, mentioned=False)
    base.update(kw)
    return SimpleNamespace(**base)


class BoxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box = relay.Box(os.path.join(self.tmp.name, "outbox.sqlite3"))

    async def asyncTearDown(self):
        self.box.close()
        self.tmp.cleanup()

    def row(self, mid, chat_id=555):
        return self.box.db.execute(
            "SELECT * FROM outbox WHERE chat_id=? AND msg_id=?", (chat_id, mid)).fetchone()

    async def test_put_is_idempotent_and_claimable(self):
        self.assertTrue(self.box.put(message(1)))
        self.assertFalse(self.box.put(message(1)))
        claimed = self.box.claim()
        self.assertEqual((claimed["msg_id"], self.row(1)["state"]), (1, "inflight"))
        self.box.finish(claimed, "sent")
        self.assertEqual(self.row(1)["state"], "sent")

    async def test_not_before_defers_claim(self):
        self.box.put(message(2), not_before=time.time() + 600)
        self.assertIsNone(self.box.claim())
        self.assertGreater(self.box.delay(), 500)
        self.assertEqual(self.row(2)["state"], "pending")

    async def test_old_messages_expire(self):
        self.box.put(message(3, date=datetime.now(timezone.utc) - timedelta(days=2)))
        self.assertEqual((self.row(3)["state"], self.row(3)["error"]), ("suppressed", "expired"))

    async def test_retry_reschedules(self):
        self.box.put(message(4))
        claimed = self.box.claim()
        self.box.retry(claimed, 120, "bark_http_503")
        r = self.row(4)
        self.assertEqual((r["state"], r["error"]), ("retry", "bark_http_503"))
        self.assertGreater(r["next_try"], time.time() + 100)


class RelayHarness(unittest.IsolatedAsyncioTestCase):
    conf = {}

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.box = relay.Box(os.path.join(self.tmp.name, "outbox.sqlite3"))
        self.r = relay.Relay(SimpleNamespace(), self.box, dict(CONF, **self.conf))
        self.r.own_id, self.r.started_at, self.r.channels_enabled_at = 1, 0, 0

    async def asyncTearDown(self):
        self.box.close()
        self.tmp.cleanup()

    def count(self, state=None):
        sql, args = "SELECT COUNT(*) FROM outbox", ()
        if state:
            sql, args = sql + " WHERE state=?", (state,)
        return self.box.db.execute(sql, args).fetchone()[0]


class ChannelNotificationTests(RelayHarness):
    def update(self, peer, mute_until=None):
        self.r.notifications.on_update(types.UpdateNotifySettings(
            peer=peer, notify_settings=settings(mute_until)))

    async def test_unhandled_scopes_do_not_raise(self):
        # Regression: Telethon 1.45 has no types.NotifyAll.
        self.update(types.NotifyUsers())
        self.update(types.NotifyChats())
        self.assertIsNone(self.r.notifications.cached_enabled(channel()))

    async def test_cached_verdicts(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        self.update(types.NotifyPeer(types.PeerChannel(100)), future)
        self.assertIs(self.r.notifications.cached_enabled(channel(100)), False)
        self.update(types.NotifyPeer(types.PeerChannel(200)), None)
        self.assertIsNone(self.r.notifications.cached_enabled(channel(200)))
        self.update(types.NotifyBroadcasts(), None)
        self.assertIs(self.r.notifications.cached_enabled(channel(200)), True)
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.update(types.NotifyPeer(types.PeerChannel(300)), past)
        self.assertIs(self.r.notifications.cached_enabled(channel(300)), True)


class AcceptFilters(RelayHarness):
    def channel_message(self, chat, mid=10):
        return message(mid, chat_id=-1000000000000 - chat.id, is_private=False,
                       peer_id=types.PeerChannel(chat.id), chat=chat)

    async def test_left_channel_never_queued(self):
        await self.r.accept(self.channel_message(channel(left=True)))
        self.assertEqual(self.count(), 0)

    async def test_muted_channel_never_queued(self):
        future = datetime.now(timezone.utc) + timedelta(days=1)
        self.r.notifications._remember(-1000000000100, settings(future))
        await self.r.accept(self.channel_message(channel(100)))
        self.assertEqual(self.count(), 0)

    async def test_unknown_mute_state_is_queued(self):
        with patch.object(relay, "quiet", return_value=False):
            await self.r.accept(self.channel_message(channel(100)))
        self.assertEqual(self.count("pending"), 1)

    async def test_channels_disabled(self):
        self.r.c["channels"] = False
        await self.r.accept(self.channel_message(channel(100)))
        self.assertEqual(self.count(), 0)

    async def test_drop_mode_suppresses_quiet_messages(self):
        with patch.object(relay, "quiet", return_value=True):
            await self.r.accept(message(20))
        self.assertEqual(self.count("suppressed"), 1)

    async def test_defer_mode_schedules_after_quiet_hours(self):
        self.r.c["quiet_mode"] = "defer"
        with patch.object(relay, "seconds_until_quiet_end", return_value=600.0):
            await self.r.accept(message(21))
        row = self.box.db.execute("SELECT state,next_try FROM outbox").fetchone()
        self.assertEqual(row["state"], "pending")
        self.assertGreater(row["next_try"], time.time() + 590)

    async def test_ignored_and_own_private_chats(self):
        self.r.c["ignore_users"] = {777000}
        await self.r.accept(message(30, chat_id=777000))
        await self.r.accept(message(31, chat_id=1))
        self.assertEqual(self.count(), 0)


class QuietGate(RelayHarness):
    async def test_drop_mode(self):
        with patch.object(relay, "quiet", return_value=True):
            with self.assertRaises(relay.Suppress):
                self.r.quiet_gate(time.time())

    async def test_defer_mode(self):
        self.r.c["quiet_mode"] = "defer"
        with patch.object(relay, "seconds_until_quiet_end", return_value=300.0):
            with self.assertRaises(relay.RetryLater) as ctx:
                self.r.quiet_gate(time.time())
        self.assertGreaterEqual(ctx.exception.delay, 300)
        with patch.object(relay, "seconds_until_quiet_end", return_value=0.0):
            self.r.quiet_gate(time.time())


class AccountLabel(unittest.TestCase):
    def test_label_prefixes_title_and_group(self):
        payload = {"title": "张三", "body": "hi", "group": "Telegram"}
        self.assertEqual(relay.labelled(payload, ""), payload)
        out = relay.labelled(payload, "工作号")
        self.assertEqual((out["title"], out["group"]), ("【工作号】张三", "Telegram·工作号"))
        self.assertEqual(payload["title"], "张三")


class LinksAndPrivacy(RelayHarness):
    def test_deep_links(self):
        msg = SimpleNamespace(id=7, reply_to=None)
        self.assertEqual(relay.Relay.deep_link(msg, types.User(id=42)), "tg://user?id=42")
        self.assertEqual(relay.Relay.deep_link(msg, types.User(id=42, username="alice")),
                         "tg://resolve?domain=alice")
        self.assertEqual(relay.Relay.deep_link(msg, channel(100)),
                         "tg://privatepost?channel=100&post=7")

    async def test_private_protection_lookup_is_cached(self):
        full = SimpleNamespace(full_user=SimpleNamespace(
            noforwards_my_enabled=False, noforwards_peer_enabled=True))
        self.r.io = AsyncMock(return_value=types.InputPeerUser(42, 1))
        self.r.rpc = AsyncMock(return_value=full)
        msg, user = SimpleNamespace(noforwards=False), types.User(id=42)
        self.assertIs(await self.r.protected(msg, user), True)
        self.assertIs(await self.r.protected(msg, user), True)
        self.assertEqual(self.r.rpc.await_count, 1)


if __name__ == "__main__":
    unittest.main()
