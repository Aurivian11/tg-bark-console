"""Offline regression checks for first-login DC migration and login error reporting.

Run on the server with the relay virtualenv:
  /opt/tg-bark-relay/venv/bin/python -B tests_login_flow.py

Uses real Telethon send_code_request/_call with an in-memory session and scripted
sender. Socket connections are forbidden. No code is sent to Telegram.
"""
import asyncio
import contextlib
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from telethon import TelegramClient, errors, functions, types
from telethon.sessions import MemorySession
import login_bridge as bridge
import control

PHONE = '+12025550123'
API_ID = 12345
API_HASH = 'a' * 32


def sent_code():
    return types.auth.SentCode(
        type=types.auth.SentCodeTypeApp(length=5),
        phone_code_hash='synthetic-phone-hash')


class ScriptedSender:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def send(self, request, ordered=False):
        self.requests.append(request)
        future = asyncio.get_running_loop().create_future()
        if not self.outcomes:
            raise AssertionError('unexpected additional RPC request')
        outcome = self.outcomes.pop(0)
        if callable(outcome):
            outcome = outcome(request)
        if isinstance(outcome, Exception):
            future.set_exception(outcome)
        else:
            future.set_result(outcome)
        return future


def migrate(request):
    return errors.PhoneMigrateError(request=request, capture=5)


def flood(request):
    return errors.FloodWaitError(request=request, capture=60)


def offline_client(outcomes, api_id=API_ID, api_hash=API_HASH, **options):
    session = MemorySession()
    session.set_dc(2, '127.0.0.1', 443)
    client = TelegramClient(session, api_id, api_hash, **options)
    sender = ScriptedSender(outcomes)
    client._sender = sender
    client._loop = asyncio.get_running_loop()
    switches = []

    async def switch_dc(dc):
        switches.append(dc)
        session.set_dc(dc, '127.0.0.1', 443)

    client._switch_dc = switch_dc
    client.is_user_authorized = AsyncMock(return_value=False)
    client.connect = AsyncMock(return_value=None)
    client.disconnect = AsyncMock(return_value=None)
    return client, sender, switches


@contextlib.contextmanager
def forbid_network():
    with patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')), \
            patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('network forbidden')):
        yield


class TelethonMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_zero_retries_reproduces_migration_failure(self):
        with forbid_network():
            client, sender, switches = offline_client(
                [migrate, sent_code()], request_retries=0,
                flood_sleep_threshold=0)
            with self.assertRaisesRegex(ValueError, 'Request was unsuccessful'):
                await client.send_code_request(PHONE)
        self.assertEqual(len(sender.requests), 1)
        self.assertEqual(switches, [5])
        self.assertEqual(client.session.dc_id, 5)

    async def test_bounded_retries_finish_first_login_after_migration(self):
        with forbid_network():
            client, sender, switches = offline_client(
                [migrate, sent_code()], request_retries=3,
                raise_last_call_error=True, flood_sleep_threshold=0)
            result = await client.send_code_request(PHONE)
        self.assertEqual(result.phone_code_hash, 'synthetic-phone-hash')
        self.assertEqual(len(sender.requests), 2)
        self.assertTrue(all(isinstance(r, functions.auth.SendCodeRequest)
                            for r in sender.requests))
        self.assertEqual(switches, [5])

    async def test_flood_wait_does_not_sleep_or_repeat_login_request(self):
        with forbid_network():
            client, sender, switches = offline_client(
                [flood], request_retries=3,
                raise_last_call_error=True, flood_sleep_threshold=0)
            with patch('telethon.client.users.asyncio.sleep', new_callable=AsyncMock) as sleep:
                with self.assertRaises(errors.FloodWaitError) as caught:
                    await client.send_code_request(PHONE)
                sleep.assert_not_awaited()
        self.assertEqual(caught.exception.seconds, 60)
        self.assertEqual(len(sender.requests), 1)
        self.assertEqual(switches, [])

    async def test_exhausted_migrations_preserve_rpc_error_class(self):
        with forbid_network():
            client, sender, switches = offline_client(
                [migrate] * 4, request_retries=3,
                raise_last_call_error=True, flood_sleep_threshold=0)
            with self.assertRaises(errors.PhoneMigrateError):
                await client.send_code_request(PHONE)
        self.assertEqual(len(sender.requests), 4)
        self.assertEqual(switches, [5] * 4)


class BridgeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def run_bridge(self, outcomes, initial=None):
        events, clients, options = [], [], []
        initial = {'phone': PHONE} if initial is None else initial
        with tempfile.TemporaryDirectory(prefix='tg-bark-login-regression-') as temp:
            root = Path(temp)
            env = root / 'relay.env'
            env.write_text('TG_API_ID="' + str(API_ID) + '"\nTG_API_HASH="' + API_HASH + '"\n')
            original_umask = os.umask(0o077)

            def factory(path, api_id, api_hash, **kwargs):
                self.assertTrue(Path(path).is_relative_to(root / 'state' / 'pending'))
                options.append(dict(kwargs))
                value = offline_client(outcomes, api_id=api_id, api_hash=api_hash, **kwargs)
                clients.append(value)
                return value[0]

            def emit(event, **fields):
                events.append(dict(event=event, **fields))

            readfd, writefd = os.pipe()
            try:
                with os.fdopen(writefd, 'wb') as input_writer:
                    input_writer.write((json.dumps(initial) + '\n').encode())
                with os.fdopen(readfd, 'rb', buffering=0) as input_reader, \
                        patch.multiple(control, ENV=env, AGENT_STATE=root/'state', LOCK=root/'locks/control.lock'), \
                        patch.object(bridge, 'TelegramClient', side_effect=factory), \
                        patch.object(bridge, 'emit', side_effect=emit), \
                        patch.object(bridge.sys, 'stdin', SimpleNamespace(buffer=input_reader)), \
                        patch.object(bridge.sys, 'argv', ['login_bridge.py']), \
                        patch.object(bridge.os, 'geteuid', return_value=0), \
                        forbid_network():
                    await bridge.main()
                pending = root / 'state' / 'pending'
                self.assertFalse(pending.exists() and any(pending.iterdir()),
                                 'abandoned login must discard its staged data')
                for client, _, _ in clients:
                    client.disconnect.assert_awaited()
            finally:
                os.umask(original_umask)
        return events, clients, options

    async def test_real_rpc_loop_reaches_code_required_after_dc_migration(self):
        events, clients, options = await self.run_bridge([migrate, sent_code()])
        self.assertEqual([e['event'] for e in events], ['code_required'])
        self.assertEqual(len(clients), 1)
        self.assertEqual(options[0]['request_retries'], 3)
        self.assertTrue(options[0]['raise_last_call_error'])
        self.assertEqual(options[0]['flood_sleep_threshold'], 0)
        _, sender, switches = clients[0]
        self.assertEqual(len(sender.requests), 2)
        self.assertEqual(switches, [5])

    async def test_runtime_value_error_is_not_reported_as_bad_input(self):
        events, clients, _ = await self.run_bridge([ValueError('synthetic internal RPC failure')])
        self.assertEqual(len(clients[0][1].requests), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'error')
        self.assertEqual(events[0]['code'], 'telegram_login_failed')
        self.assertFalse(events[0]['retryable'])

    async def test_flood_wait_is_reported_without_second_request(self):
        events, clients, _ = await self.run_bridge([flood])
        self.assertEqual(len(clients[0][1].requests), 1)
        self.assertEqual(events[0]['code'], 'rate_limited')
        self.assertEqual(events[0]['retry_after'], 60)
        self.assertFalse(events[0]['retryable'])

    async def test_bad_input_stops_before_creating_client(self):
        events, clients, _ = await self.run_bridge([], initial={'phone': PHONE, 'extra': 'forbidden'})
        self.assertEqual(clients, [])
        self.assertEqual(events[0]['code'], 'request_invalid')
        self.assertFalse(events[0]['retryable'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
