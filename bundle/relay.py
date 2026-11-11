"""Personal Telegram -> Bark core. One TelegramClient; metadata-only durable outbox."""
import asyncio
import contextlib
import email.utils
import json
import logging
import os
import random
import sqlite3
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
from telethon import events, errors, functions, types, utils

LOG = logging.getLogger("tg_bark")
SHANGHAI = ZoneInfo("Asia/Shanghai")
UNKNOWN = object()
ACTIVE_STATES = ("pending", "retry", "inflight")


def config():
    return {
        "api_id": int(os.environ["TG_API_ID"]),
        "api_hash": os.environ["TG_API_HASH"],
        "session": os.getenv("TG_SESSION", "/var/lib/tg-bark-relay/telegram"),
        "db_path": os.getenv("OUTBOX_PATH", "/var/lib/tg-bark-relay/outbox.sqlite3"),
        "bark_url": os.environ["BARK_URL"].rstrip("/"),
        "bark_key": os.environ["BARK_KEY"],
        "sound": os.getenv("BARK_SOUND", "tri_tone"),
        "bark_timeout": 15,
        "body_bytes": 1800,
        "reconcile_seconds": 600,
        "dialog_limit": 200,
        "message_limit": 100,
        "channels": os.getenv("TG_CHANNELS", "1") != "0",
        "private": os.getenv("TG_PRIVATE", "1") != "0",
        "group_all_messages": {int(cid): float(since) for cid, since in json.loads(
            os.getenv("TG_GROUP_ALL_MESSAGES", "{}")).items()},
        "ignore_users": {int(x) for x in os.getenv(
            "TG_IGNORE_USER_IDS", "777000,42777").split(",") if x.strip()},
        "quiet_mode": quiet_mode(os.getenv("TG_QUIET_MODE", "drop")),
        "account_label": os.getenv("TG_ACCOUNT_LABEL", "").strip()[:20],
    }


def labelled(payload, label):
    """Prefix the title and group with the account label so several accounts stay distinguishable."""
    if not label:
        return payload
    payload = dict(payload)
    payload["title"] = clipped("【" + label + "】" + str(payload.get("title", "")), 240)
    payload["group"] = "Telegram·" + label
    return payload


def quiet_mode(value):
    """drop: discard quiet-hour messages; defer: deliver them when quiet hours end."""
    return value if value in ("drop", "defer") else "drop"


def timestamp(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    return float(value)


def configured_quiet_windows():
    windows = json.loads(os.getenv("TG_QUIET_WINDOWS", "[[0,10],[480,490]]"))
    if not isinstance(windows, list) or len(windows) > 8:
        raise ValueError("invalid quiet windows")
    for pair in windows:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("invalid quiet window")
        a, b = pair
        if type(a) is not int or type(b) is not int or not 0 <= a < 1440 or not 0 <= b <= 1440 or a == b:
            raise ValueError("invalid quiet boundary")
    return windows


QUIET_WINDOWS = configured_quiet_windows()


def quiet(value=None):
    dt = datetime.now(timezone.utc) if value is None else (
        value if isinstance(value, datetime)
        else datetime.fromtimestamp(float(value), timezone.utc))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(SHANGHAI)
    minute = dt.hour * 60 + dt.minute
    return any(a <= minute < b if a < b else minute >= a or minute < b
               for a, b in QUIET_WINDOWS)


def seconds_until_quiet():
    now = datetime.now(timezone.utc).astimezone(SHANGHAI)
    if quiet(now):
        return 0.0
    if not QUIET_WINDOWS:
        return float("inf")
    starts = [now.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)
              + timedelta(days=day) for day in (0, 1) for start, _ in QUIET_WINDOWS]
    return min((start - now).total_seconds() for start in starts if start > now)


def seconds_until_quiet_end(now=None):
    """Seconds until the current quiet window ends; 0.0 when not in quiet hours."""
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if not quiet(now):
        return 0.0
    local = now.astimezone(SHANGHAI)
    base = local.replace(second=0, microsecond=0)
    for step in range(1, 1442):
        candidate = base + timedelta(minutes=step)
        if not quiet(candidate):
            return max(1.0, (candidate - local).total_seconds())
    return 3600.0  # Quiet all day: look again in an hour; rows still expire after 24h.


def clipped(text, budget):
    text = str(text or "")
    data = text.encode("utf-8")
    return text if len(data) <= budget else data[:max(0, budget - 3)].decode(
        "utf-8", "ignore") + "…"


def retry_after(value):
    if not value:
        return 0.0
    try:
        return min(3600.0, max(0.0, float(value)))
    except (ValueError, TypeError):
        try:
            return min(3600.0, max(0.0, email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError):
            return 0.0


async def send_bark(http, c, payload):
    """Return (accepted, retryable, retry_after_seconds, sanitized_error)."""
    deadline = seconds_until_quiet()
    if deadline <= 0.05:
        return False, False, 0.0, "quiet_hours"
    body = {k: v for k, v in payload.items() if not k.startswith("_")}
    body["device_key"] = c["bark_key"]
    body.setdefault("sound", c.get("sound", "tri_tone"))
    body.setdefault("level", "active")
    url = c["bark_url"].rstrip("/")
    if not url.endswith("/push"):
        url += "/push"
    try:
        async with http.post(
            url, json=body,
            timeout=aiohttp.ClientTimeout(total=min(c.get("bark_timeout", 15), deadline - 0.05))
        ) as response:
            status = response.status
            wait = retry_after(response.headers.get("Retry-After"))
            data = None
            try:
                data = await response.json(content_type=None)
            except (ValueError, UnicodeError, aiohttp.ClientError):
                pass
            code = data.get("code") if isinstance(data, dict) else None
            try:
                code = int(code)
            except (TypeError, ValueError):
                code = None
            if 200 <= status < 300 and code == 200:
                return True, False, 0.0, ""
            if status in (408, 425, 429) or status >= 500:
                return False, True, wait, "bark_http_" + str(status)
            if 200 <= status < 300:
                if code in (408, 425, 429) or (code is not None and code >= 500):
                    return False, True, wait, "bark_code_" + str(code)
                if code is None:
                    return False, True, wait, "bark_invalid_response"
                return False, False, 0.0, "bark_code_" + str(code)
            return False, False, 0.0, "bark_http_" + str(status)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        return False, True, 0.0, "bark_" + type(exc).__name__


class RetryLater(Exception):
    def __init__(self, delay=30, reason="temporary_failure"):
        super().__init__(reason)
        self.delay = max(0.0, float(delay))
        self.reason = reason


class Suppress(Exception):
    pass


class Box:
    """Only identifiers and delivery metadata reach SQLite, never message text."""
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outbox (
                chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL,
                created REAL NOT NULL, source_date REAL NOT NULL,
                state TEXT NOT NULL, next_try REAL NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
                peer_kind TEXT NOT NULL, access_hash INTEGER,
                channel_id INTEGER, payload TEXT,
                PRIMARY KEY(chat_id, msg_id)
            );
            CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, next_try);
        """)
        self.db.execute(
            "UPDATE outbox SET state='retry', next_try=?, error='interrupted' "
            "WHERE state='inflight'", (time.time(),))
        self.db.commit()
        self.wake = asyncio.Event()
        self.inflight_since = None
        self.next_cleanup = 0.0

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))
        self.db.commit()

    def put(self, message, reason="", channel_id=None, not_before=None):
        cid = message.chat_id
        bare, cls = utils.resolve_id(cid)
        kind = "channel" if cls is types.PeerChannel else (
            "chat" if cls is types.PeerChat else "user")
        input_chat = getattr(message, "input_chat", None)
        access_hash = getattr(input_chat, "access_hash", None)
        now = time.time()
        if timestamp(message.date) < now - 86400:
            reason = "expired"
        state = "suppressed" if reason else "pending"
        next_try = now if not_before is None else max(now, float(not_before))
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO outbox"
            "(chat_id,msg_id,created,source_date,state,next_try,error,peer_kind,access_hash,channel_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (cid, message.id, now, timestamp(message.date), state, next_try, reason,
             kind, access_hash, channel_id))
        inserted = cursor.rowcount == 1
        if not inserted and access_hash is not None:
            self.db.execute(
                "UPDATE outbox SET access_hash=? WHERE chat_id=? AND msg_id=? "
                "AND access_hash IS NULL", (access_hash, cid, message.id))
        self.db.commit()
        if inserted:
            self.wake.set()
        return inserted

    @staticmethod
    def expired(row):
        return min(row["created"], row["source_date"]) < time.time() - 86400

    def maintain(self):
        now = time.time()
        self.db.execute(
            "UPDATE outbox SET state='suppressed',error='expired',next_try=?,payload=NULL "
            "WHERE state IN ('pending','retry') AND (source_date<? OR created<?)",
            (now, now - 86400, now - 86400))
        if time.monotonic() >= self.next_cleanup:
            self.db.execute(
                "DELETE FROM outbox WHERE state IN ('sent','suppressed','dead') "
                "AND next_try<?", (now - 30 * 86400,))
            self.next_cleanup = time.monotonic() + 3600
        self.db.commit()

    def claim(self):
        self.maintain()
        row = self.db.execute(
            "SELECT * FROM outbox WHERE state IN ('pending','retry') AND next_try<=? "
            "ORDER BY next_try,created LIMIT 1", (time.time(),)).fetchone()
        if row is None:
            return None
        self.db.execute(
            "UPDATE outbox SET state='inflight', attempts=attempts+1 WHERE chat_id=? AND msg_id=?",
            (row["chat_id"], row["msg_id"]))
        self.db.commit()
        return row

    def delay(self):
        row = self.db.execute(
            "SELECT MIN(MIN(next_try,created+86400,source_date+86400)) "
            "FROM outbox WHERE state IN ('pending','retry')").fetchone()
        cleanup_delay = max(0.0, self.next_cleanup - time.monotonic())
        return cleanup_delay if row[0] is None else min(
            cleanup_delay, max(0.0, row[0] - time.time()))

    def finish(self, row, state, error=""):
        self.db.execute(
            "UPDATE outbox SET state=?,error=?,next_try=?,payload=NULL WHERE chat_id=? AND msg_id=?",
            (state, error[:160], time.time(), row["chat_id"], row["msg_id"]))
        self.db.commit()
        self.wake.set()

    def retry(self, row, delay, error):
        if self.expired(row):
            return self.finish(row, "suppressed", "expired")
        self.db.execute(
            "UPDATE outbox SET state='retry',next_try=?,error=?,payload=NULL "
            "WHERE chat_id=? AND msg_id=?",
            (time.time() + max(0.0, delay), error[:160], row["chat_id"], row["msg_id"]))
        self.db.commit()
        self.wake.set()

    def close(self):
        self.db.close()


class ChannelNotifications:
    """Raw peer settings; None mute_until inherits the broadcasts scope.

    UpdateNotifySettings keeps the cache current, so entries can live long enough
    for accept() to drop muted channels before they ever touch the outbox.
    """
    TTL = 1800
    def __init__(self, relay):
        self.relay = relay
        self.cache = OrderedDict()
        self.failures = OrderedDict()
        self.lock = asyncio.Lock()
        self.generation = 0

    def _remember(self, key, settings):
        self.cache[key] = (time.monotonic() + self.TTL, settings)
        self.cache.move_to_end(key)
        self.failures.pop(key, None)
        while len(self.cache) > 4096:
            self.cache.popitem(last=False)

    def _cached(self, key):
        entry = self.cache.get(key)
        if entry is None:
            return UNKNOWN
        if entry[0] <= time.monotonic():
            self.cache.pop(key, None)
            return UNKNOWN
        self.cache.move_to_end(key)
        return entry[1]

    def on_update(self, update):
        if not isinstance(update, types.UpdateNotifySettings):
            return
        peer = update.peer
        if isinstance(peer, types.NotifyBroadcasts):
            key = 0
        elif isinstance(peer, types.NotifyPeer) and isinstance(peer.peer, types.PeerChannel):
            key = utils.get_peer_id(peer.peer)
        elif isinstance(peer, getattr(types, "NotifyAll", ())):
            self.generation += 1
            self.cache.clear()
            self.failures.clear()
            self.relay.box.wake.set()
            return
        else:
            return
        self.generation += 1
        self._remember(key, update.notify_settings)
        self.relay.box.wake.set()

    async def _settings(self, key, chat=None):
        value = self._cached(key)
        if value is not UNKNOWN:
            return value
        if self.failures.get(key, 0) > time.monotonic():
            return UNKNOWN
        async with self.lock:
            value = self._cached(key)
            if value is not UNKNOWN:
                return value
            if self.failures.get(key, 0) > time.monotonic():
                return UNKNOWN
            generation = self.generation
            try:
                if key == 0:
                    peer = types.InputNotifyBroadcasts()
                else:
                    input_peer = await self.relay.io(
                        lambda: self.relay.client.get_input_entity(chat))
                    peer = types.InputNotifyPeer(input_peer)
                value = await self.relay.rpc(
                    functions.account.GetNotifySettingsRequest(peer=peer))
                if self.generation != generation:
                    current = self._cached(key)
                    if current is not UNKNOWN:
                        return current
                    return UNKNOWN
                self._remember(key, value)
                return value
            except RetryLater as exc:
                current = self._cached(key)
                if self.generation != generation and current is not UNKNOWN:
                    return current
                self.failures[key] = time.monotonic() + max(30, exc.delay)
                self.failures.move_to_end(key)
                while len(self.failures) > 4096:
                    self.failures.popitem(last=False)
                return UNKNOWN

    @staticmethod
    def _mute_until(value):
        if value is UNKNOWN or not hasattr(value, "mute_until"):
            return UNKNOWN
        return value.mute_until

    @staticmethod
    def _verdict(until):
        return until is None or timestamp(until) <= time.time()

    async def enabled(self, chat):
        until = self._mute_until(await self._settings(utils.get_peer_id(chat), chat))
        if until is UNKNOWN:
            return None
        if until is None:
            until = self._mute_until(await self._settings(0))
            if until is UNKNOWN:
                return None
        return self._verdict(until)

    def cached_enabled(self, chat):
        """Cache-only verdict (no RPC): True/False when known, None when unknown."""
        until = self._mute_until(self._cached(utils.get_peer_id(chat)))
        if until is UNKNOWN:
            return None
        if until is None:
            until = self._mute_until(self._cached(0))
            if until is UNKNOWN:
                return None
        return self._verdict(until)


class Relay:
    def __init__(self, client, box, c):
        self.client, self.box, self.c = client, box, c
        self.own_id = None
        self.usernames = set()
        self.rpc_until = 0.0
        self.messages = OrderedDict()
        self.owned_replies = OrderedDict()
        self.user_privacy = OrderedDict()
        self.notifications = ChannelNotifications(self)
        self.started_at = None
        self.channels_enabled_at = None

    async def io(self, factory, timeout=8):
        remaining = self.rpc_until - time.monotonic()
        if remaining > 0:
            raise RetryLater(remaining + 1, "telegram_flood_wait")
        try:
            return await asyncio.wait_for(factory(), timeout)
        except errors.FloodWaitError as exc:
            self.rpc_until = max(self.rpc_until, time.monotonic() + exc.seconds)
            raise RetryLater(exc.seconds + 1, "telegram_flood_wait") from None
        except (asyncio.TimeoutError, OSError, ValueError, errors.RPCError) as exc:
            raise RetryLater(30, "telegram_" + type(exc).__name__) from None

    async def rpc(self, request):
        return await self.io(lambda: self.client(request, flood_sleep_threshold=0))

    async def refresh_identity(self):
        me = await self.io(lambda: self.client.get_me())
        if me is None:
            raise RuntimeError("Telegram session is not authorized")
        self.own_id = me.id
        names = {getattr(me, "username", None)}
        names.update(getattr(x, "username", None)
                     for x in (getattr(me, "usernames", None) or [])
                     if getattr(x, "active", False))
        self.usernames = {x.casefold() for x in names if x}

    async def start(self):
        self.client.flood_sleep_threshold = 0
        await self.refresh_identity()
        self.started_at = self.box.get("relay_enabled_at")
        if self.started_at is None:
            self.started_at = int(time.time())
            self.box.set("relay_enabled_at", self.started_at)
        self.channels_enabled_at = self.box.get("channels_enabled_at")
        if self.channels_enabled_at is None:
            self.channels_enabled_at = int(time.time())
            self.box.set("channels_enabled_at", self.channels_enabled_at)
        self.client.add_event_handler(self.on_message, events.NewMessage(incoming=True))
        self.client.add_event_handler(self.on_raw, events.Raw())

    def close(self):
        self.client.remove_event_handler(self.on_message)
        self.client.remove_event_handler(self.on_raw)

    def group_all_enabled(self, message):
        since = self.c.get("group_all_messages", {}).get(message.chat_id)
        return since is not None and timestamp(message.date) >= since

    def explicit_mention(self, message):
        for entity, text in message.get_entities_text():
            if isinstance(entity, types.MessageEntityMentionName):
                if entity.user_id == self.own_id:
                    return True
            elif isinstance(entity, types.MessageEntityMention):
                if text.lstrip("@").casefold() in self.usernames:
                    return True
        return False

    @staticmethod
    def reply_target(message):
        header = getattr(message, "reply_to", None)
        if not isinstance(header, types.MessageReplyHeader):
            return None
        mid = getattr(header, "reply_to_msg_id", None)
        if (not isinstance(mid, int) or mid <= 0
                or getattr(header, "reply_to_scheduled", False)
                or getattr(header, "reply_to_ephemeral", False)):
            return None
        peer = getattr(header, "reply_to_peer_id", None) or message.peer_id
        same_chat = utils.get_peer_id(peer) == message.chat_id
        top = getattr(header, "reply_to_top_id", None)
        if same_chat and getattr(header, "forum_topic", False) and (top is None or top == mid):
            return None
        return peer, mid

    @staticmethod
    def automatic_mirror(message):
        fwd = getattr(message, "fwd_from", None)
        sender = getattr(message, "from_id", None)
        return bool(fwd and isinstance(sender, types.PeerChannel)
                    and getattr(fwd, "from_id", None) == sender
                    and getattr(fwd, "channel_post", None))

    async def on_message(self, event):
        try:
            await self.accept(event.message)
        except Exception as exc:
            LOG.error("accept failed: %s", type(exc).__name__)
            raise

    async def on_raw(self, update):
        self.notifications.on_update(update)
        if isinstance(update, (types.UpdateDeleteMessages, types.UpdateDeleteChannelMessages)):
            ids = set(update.messages)
            channel = getattr(update, "channel_id", None)
            for key in list(self.owned_replies):
                if key[1] in ids and (channel is None or key[0] == utils.get_peer_id(
                        types.PeerChannel(channel))):
                    self.owned_replies.pop(key, None)

    async def accept(self, message):
        if not getattr(message, "id", None) or not getattr(message, "date", None):
            return
        if getattr(message, "out", False) or getattr(message, "action", None):
            return
        if not getattr(message, "chat_id", None):
            return
        if timestamp(message.date) < self.started_at:
            return
        if message.is_private and (message.chat_id == self.own_id or
                                   message.chat_id in self.c.get("ignore_users", set())):
            return
        if message.is_private and not self.c.get("private", True):
            return
        chat = message.chat
        known_group = isinstance(message.peer_id, types.PeerChat) or (
            isinstance(chat, types.Channel) and bool(chat.megagroup)) or message.is_group is True
        if known_group:
            if not self.group_all_enabled(message) and not self.explicit_mention(message) and not (
                message.mentioned and self.reply_target(message)):
                return
        elif isinstance(chat, types.Channel) and chat.broadcast:
            if not self.c.get("channels", True):
                return
            # Cheap pre-filters: skip the durable outbox for messages build() would drop.
            if not getattr(chat, "min", False) and getattr(chat, "left", False):
                return
            if self.channels_enabled_at and timestamp(message.date) < self.channels_enabled_at:
                return
            if self.notifications.cached_enabled(chat) is False:
                return
        elif not (message.is_private or isinstance(message.peer_id, types.PeerChannel)):
            return
        reason, not_before = "", None
        if self.c.get("quiet_mode", "drop") == "defer":
            delay = seconds_until_quiet_end()
            if delay > 0:
                not_before = time.time() + delay
        elif quiet(message.date) or quiet():
            reason = "quiet"
        channel_id = chat.id if isinstance(chat, types.Channel) and chat.broadcast else None
        if self.box.put(message, reason, channel_id, not_before) and not reason:
            key = (message.chat_id, message.id)
            self.messages[key] = message
            while len(self.messages) > 512:
                self.messages.popitem(last=False)

    async def input_peer(self, row):
        bare, _ = utils.resolve_id(row["chat_id"])
        kind, access_hash = row["peer_kind"], row["access_hash"]
        if kind == "chat":
            return types.InputPeerChat(bare)
        if access_hash is not None:
            if kind == "channel":
                return types.InputPeerChannel(bare, access_hash)
            return types.InputPeerUser(bare, access_hash)
        return await self.io(lambda: self.client.get_input_entity(row["chat_id"]))

    async def source_message(self, row):
        key = (row["chat_id"], row["msg_id"])
        message = self.messages.pop(key, None)
        if message is None:
            peer = await self.input_peer(row)
            message = await self.io(lambda: self.client.get_messages(peer, ids=row["msg_id"]))
        if not message or not getattr(message, "date", None):
            raise Suppress("message_unavailable")
        if message.chat_id != row["chat_id"] or message.id != row["msg_id"]:
            raise Suppress("message_peer_mismatch")
        return message

    async def chat_for(self, message):
        chat = message.chat
        if chat is None or getattr(chat, "min", False):
            chat = await self.io(lambda: message.get_chat())
        if chat is None:
            raise RetryLater(30, "chat_unknown")
        return chat

    async def reply_to_me(self, message):
        if not message.mentioned:
            return False
        target = self.reply_target(message)
        if target is None:
            return False
        peer, mid = target
        key = (utils.get_peer_id(peer), mid)
        cached = self.owned_replies.get(key)
        if cached and cached[0] > time.monotonic():
            self.owned_replies.move_to_end(key)
            return cached[1]
        input_peer = await self.io(lambda: self.client.get_input_entity(peer))
        original = await self.io(lambda: self.client.get_messages(input_peer, ids=mid))
        owned = bool(original and getattr(original, "date", None)
                     and original.chat_id == key[0] and original.id == mid
                     and not getattr(original, "action", None)
                     and (original.sender_id == self.own_id or original.out))
        if original and getattr(original, "date", None):
            self.owned_replies[key] = (time.monotonic() + 300, owned)
            self.owned_replies.move_to_end(key)
            while len(self.owned_replies) > 4096:
                self.owned_replies.popitem(last=False)
        return owned

    PRIVACY_TTL = 300

    async def protected(self, message, chat):
        if getattr(message, "noforwards", False) or getattr(chat, "noforwards", False):
            return True
        if isinstance(chat, types.User):
            cached = self.user_privacy.get(chat.id)
            if cached and cached[0] > time.monotonic():
                self.user_privacy.move_to_end(chat.id)
                return cached[1]
            peer = await self.io(lambda: self.client.get_input_entity(chat))
            full = await self.rpc(functions.users.GetFullUserRequest(
                id=utils.get_input_user(peer)))
            user = full.full_user
            fields = ("noforwards_my_enabled", "noforwards_peer_enabled")
            if not all(hasattr(user, name) for name in fields):
                return None
            result = any(bool(getattr(user, name)) for name in fields)
            self.user_privacy[chat.id] = (time.monotonic() + self.PRIVACY_TTL, result)
            self.user_privacy.move_to_end(chat.id)
            while len(self.user_privacy) > 4096:
                self.user_privacy.popitem(last=False)
            return result
        if not hasattr(message, "noforwards") or not hasattr(chat, "noforwards"):
            return None
        return False

    @staticmethod
    def active_username(chat):
        primary = getattr(chat, "username", None)
        if primary:
            return primary
        return next((x.username for x in (getattr(chat, "usernames", None) or [])
                     if getattr(x, "active", False) and getattr(x, "username", None)), None)

    @staticmethod
    def deep_link(message, chat):
        username = Relay.active_username(chat)
        if isinstance(chat, types.User):
            if username:
                return "tg://resolve?domain=" + quote(username, safe="")
            return "tg://user?id=" + str(chat.id)
        if isinstance(chat, types.Channel):
            if username:
                url = "tg://resolve?domain=" + quote(username, safe="") + "&post=" + str(message.id)
            else:
                url = "tg://privatepost?channel=" + str(chat.id) + "&post=" + str(message.id)
            header = getattr(message, "reply_to", None)
            if isinstance(header, types.MessageReplyHeader) and getattr(header, "forum_topic", False):
                thread = getattr(header, "reply_to_top_id", None) or getattr(header, "reply_to_msg_id", None)
                if thread:
                    url += "&thread=" + str(thread)
            return url
        return "tg://chats"

    @staticmethod
    def media_label(message):
        for attr, label in (("photo", "照片"), ("video", "视频"), ("voice", "语音"),
                            ("video_note", "视频消息"), ("sticker", "贴纸"),
                            ("audio", "音频"), ("document", "文件"),
                            ("poll", "投票"), ("contact", "联系人"), ("geo", "位置")):
            if getattr(message, attr, None):
                return "[" + label + "]"
        return "[新消息]"

    async def build(self, message):
        if message.out or getattr(message, "action", None):
            raise Suppress("outgoing_or_service")
        self.quiet_gate(message.date)
        ttl = getattr(message, "ttl_period", None)
        if ttl and timestamp(message.date) + ttl <= time.time():
            raise Suppress("expired")
        chat = await self.chat_for(message)
        channel = None
        if isinstance(chat, types.User) and message.is_private:
            if not self.c.get("private", True):
                raise Suppress("private_disabled")
            if (chat.id == self.own_id or chat.id in self.c.get("ignore_users", set())
                    or getattr(chat, "support", False)
                    or getattr(chat, "deleted", False)):
                raise Suppress("private_excluded")
            title = utils.get_display_name(chat) or "Telegram 用户"
        elif isinstance(chat, types.Channel) and chat.broadcast and not chat.megagroup:
            if not self.c.get("channels", True) or getattr(chat, "left", False):
                raise Suppress("channel_excluded")
            if timestamp(message.date) < self.channels_enabled_at:
                raise Suppress("channel_before_enabled")
            enabled = await self.notifications.enabled(chat)
            if enabled is None:
                raise RetryLater(30, "channel_mute_unknown")
            if not enabled:
                raise Suppress("channel_muted")
            title = chat.title or "Telegram 频道"
            channel = chat
        elif isinstance(chat, types.Chat) or (
                isinstance(chat, types.Channel) and chat.megagroup):
            if not self.group_all_enabled(message) and not self.explicit_mention(message) and not await self.reply_to_me(message):
                raise Suppress("group_not_targeted")
            sender = message.sender
            if sender is None:
                sender = await self.io(lambda: message.get_sender())
            name = utils.get_display_name(sender) if sender else ""
            title = (getattr(chat, "title", None) or "Telegram 群聊") + "·" + (
                name or getattr(message, "post_author", None) or "未知发言人")
        else:
            raise Suppress("unsupported_peer")
        try:
            protected = await self.protected(message, chat)
        except RetryLater:
            protected = None
        if protected is True:
            body = "收到一条受保护的消息，未转发正文。"
        elif protected is None:
            body = "收到一条消息，隐私状态暂无法确认，未转发正文。"
        else:
            body = message.raw_text or self.media_label(message)
        payload = {
            "title": clipped(title, 240),
            "body": clipped(body, min(1800, self.c.get("body_bytes", 1800))),
            "sound": self.c.get("sound", "tri_tone"),
            "level": "active",
            "group": "Telegram",
            "url": self.deep_link(message, chat),
        }
        return labelled(payload, self.c.get("account_label", "")), channel

    def quiet_gate(self, source_date=None):
        """Drop mode suppresses quiet-hour messages; defer mode reschedules them."""
        if self.c.get("quiet_mode", "drop") == "defer":
            delay = seconds_until_quiet_end()
            if delay > 0:
                raise RetryLater(delay + 1, "quiet_deferred")
            return
        if (source_date is not None and quiet(source_date)) or quiet():
            raise Suppress("quiet")

    @staticmethod
    async def wait_for_work(box, stop, delay):
        tasks = [asyncio.create_task(box.wake.wait()), asyncio.create_task(stop.wait())]
        try:
            await asyncio.wait(tasks, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def worker(self, stop, http):
        while not stop.is_set():
            self.box.wake.clear()
            row = self.box.claim()
            if row is None:
                await self.wait_for_work(self.box, stop, self.box.delay())
                continue
            try:
                if self.box.expired(row):
                    raise Suppress("expired")
                self.quiet_gate(row["source_date"])
                message = await self.source_message(row)
                payload, channel = await self.build(message)
                if channel is not None:
                    enabled = await self.notifications.enabled(channel)
                    if enabled is None:
                        raise RetryLater(30, "channel_mute_unknown")
                    if not enabled:
                        raise Suppress("channel_muted")
                if self.box.expired(row):
                    raise Suppress("expired")
                self.quiet_gate()
                if stop.is_set():
                    self.box.retry(row, 0, "stopped")
                    break
                self.box.inflight_since = time.monotonic()
                try:
                    ok, retryable, delay, error = await send_bark(http, self.c, payload)
                finally:
                    self.box.inflight_since = None
                if ok:
                    self.box.finish(row, "sent")
                elif error == "quiet_hours":
                    if self.c.get("quiet_mode", "drop") == "defer":
                        self.box.retry(row, seconds_until_quiet_end() + 1, "quiet_deferred")
                    else:
                        self.box.finish(row, "suppressed", "quiet")
                elif retryable:
                    self.box.retry(row, max(delay, self.backoff(row)), error)
                else:
                    self.box.finish(row, "dead", error)
                    LOG.error("Bark permanently rejected a notification: %s", error)
            except Suppress as exc:
                self.box.finish(row, "suppressed", str(exc))
            except RetryLater as exc:
                self.box.retry(row, max(exc.delay, self.backoff(row)), exc.reason)
            except asyncio.CancelledError:
                self.box.inflight_since = None
                self.box.retry(row, 0, "interrupted")
                raise
            except Exception as exc:
                self.box.inflight_since = None
                LOG.error("worker failed for %s/%s: %s",
                          row["chat_id"], row["msg_id"], type(exc).__name__)
                self.box.retry(row, self.backoff(row), type(exc).__name__)

    @staticmethod
    def backoff(row):
        return min(300, 2 ** min(int(row["attempts"]) + 1, 8)) + random.random()

    async def scan(self):
        await self.refresh_identity()
        dialogs = await self.io(
            lambda: self.client.get_dialogs(limit=self.c.get("dialog_limit", 200)), timeout=45)
        for dialog in dialogs:
            if self.own_id == dialog.id:
                continue
            cursor_key = "scan:" + str(dialog.id)
            previous = int(self.box.get(cursor_key, 0))
            top = getattr(dialog, "message", None)
            if top is not None:
                if getattr(top, "id", 0) <= previous:
                    continue
                top_date = getattr(top, "date", None)
                if top_date is not None and timestamp(top_date) < max(
                        self.started_at, time.time() - 86400):
                    continue
            messages = await self.io(
                lambda: self.client.get_messages(
                    dialog.input_entity, limit=self.c.get("message_limit", 100), min_id=previous),
                timeout=20)
            newest = previous
            for message in reversed(messages):
                newest = max(newest, message.id)
                await self.accept(message)
            if newest != previous:
                self.box.set(cursor_key, newest)

    async def reconcile(self, stop):
        while not stop.is_set():
            delay = float(self.c.get("reconcile_seconds", 600))
            try:
                await asyncio.wait_for(self.scan(), 300)
            except RetryLater as exc:
                delay = max(delay, exc.delay)
                LOG.warning("reconcile delayed: %s", exc.reason)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("reconcile failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), delay)
            except asyncio.TimeoutError:
                pass

