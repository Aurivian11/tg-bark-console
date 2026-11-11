"""Run: python -B tests_backend.py
All privileged, SSH and Telegram boundaries are mocked. No live configuration,
notifications, deployment, or external network requests are performed.
"""
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpx
import app as console
import remote
ORIGINAL_HELPER = console.invoke_local


class FakeSSH:
    def __init__(self, host, port, password, fingerprint):
        if fingerprint != 'SHA256:synthetic-fingerprint':
            raise remote.RemoteError('fingerprint_mismatch')
        self.host = host
        self.port = port
        self.fingerprint = 'SHA256:synthetic-fingerprint'
        self.closed = False
        # Deliberately do not retain the password.
    def preflight(self):
        return [{'name': 'ready', 'ok': True, 'message': 'Synthetic preflight'}]
    def close(self):
        self.closed = True
    def install(self, job_id, progress):
        self.install_id = job_id
        progress({'step': 'packages', 'message': 'Synthetic install completed'})
        return {'console_url': 'https://8.8.8.8:21000', 'admin_password': 'p' * 32,
                'bark_url': 'https://8.8.8.8:24443'}
    def control(self, action, payload):
        return {'ok': True, 'service': {'active': True},
                'settings': {'api_id': 1, 'api_hash': 'synthetic-secret',
                             'bark_key': 'synthetic-secret'}, 'action': action}


class FakeLogin(console.LocalLogin):
    def __init__(self):
        self.phase = 'start'
        self.closed = False
    async def close(self):
        self.closed = True
    async def exchange(self, payload):
        if self.phase == 'start':
            self.phase = 'code_required'
            return {'event': self.phase}
        if self.phase == 'code_required':
            if payload['code'] != '12345':
                return {'event': 'error', 'code': 'invalid_code', 'retryable': True}
            self.phase = 'password_required'
            return {'event': self.phase}
        if payload['password'] != 'synthetic-2fa':
            return {'event': 'error', 'code': 'invalid_password', 'retryable': True}
        self.phase = 'authorized'
        return {'event': 'authorized', 'ticket': 'ab' * 16}


async def fake_helper(action, payload, account='main'):
    return {'ok': True, 'settings': {'api_id': 1, 'api_hash': 'hidden',
                                   'bark_key': 'hidden'}, 'action': action}


class ConsoleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        console.SESSIONS.clear()
        console.JOBS.clear()
        console.CONNECTING.clear()
        console.ATTEMPTS.clear()
        console.LOCAL_LOCK = asyncio.Lock()
        self.patches = [
            patch.object(console, 'verify_password', lambda p: p == 'synthetic-admin'),
            patch.object(console, 'invoke_local', fake_helper),
            patch.object(console, 'SSH', FakeSSH),
            patch.object(console, 'probe_fingerprint', lambda host, port: 'SHA256:synthetic-fingerprint'),
            patch.object(console.LocalLogin, 'create', AsyncMock(side_effect=FakeLogin)),
        ]
        for item in self.patches:
            item.start()
        self.transport = httpx.ASGITransport(app=console.app, raise_app_exceptions=False)
        self.client = httpx.AsyncClient(transport=self.transport, base_url=console.ORIGIN)
        self.other = httpx.AsyncClient(transport=self.transport, base_url=console.ORIGIN)
        self.origin = {'Origin': console.ORIGIN}

    async def asyncTearDown(self):
        for session in list(console.SESSIONS.values()):
            await console.close_session(session)
        await self.client.aclose()
        await self.other.aclose()
        for item in reversed(self.patches):
            item.stop()

    async def login(self, client=None):
        client = client or self.client
        response = await client.post('/api/login', json={'password': 'synthetic-admin'},
                                     headers=self.origin)
        self.assertEqual(response.status_code, 200, response.text)
        return {**self.origin, 'X-CSRF-Token': response.json()['csrf']}

    def owner(self, headers):
        return next(s for s in console.SESSIONS.values()
                    if s.csrf == headers['X-CSRF-Token'])

    async def new_job(self, headers):
        response = await self.client.post('/api/deployments', headers=headers,
            json={'host': '8.8.8.8', 'port': 22, 'username': 'root',
                  'password': 'synthetic-ssh-password',
                  'fingerprint': 'SHA256:synthetic-fingerprint'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn('synthetic-ssh-password', response.text)
        return response.json()['id']
    async def test_login_origin_and_secure_session_cookie(self):
        self.assertEqual((await self.client.get('/api/local/status')).status_code, 401)
        response = await self.client.post('/api/login', json={'password': 'synthetic-admin'})
        self.assertEqual(response.status_code, 403)
        await self.login()
        self.assertTrue((await self.client.get('/api/session')).json()['authenticated'])
        response = await self.client.post('/api/login', headers=self.origin,
                                         json={'password': 'synthetic-admin'})
        for flag in ('Secure', 'HttpOnly', 'SameSite=strict', 'Path=/'):
            self.assertIn(flag, response.headers['set-cookie'])
        self.assertIn('no-store', response.headers['cache-control'])
        self.assertIn("frame-ancestors 'none'", response.headers['content-security-policy'])

    async def test_write_csrf_origin_host_and_body_limits(self):
        headers = await self.login()
        response = await self.client.post('/api/local/settings', headers=self.origin, json={})
        self.assertEqual(response.status_code, 403)
        response = await self.client.post('/api/local/settings', json={},
            headers={**headers, 'Origin': 'https://untrusted.invalid'})
        self.assertEqual(response.status_code, 403)
        response = await self.client.post('/api/local/settings', content=b'x' * 32769,
            headers={**headers, 'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 413)
        response = await self.client.get('/api/session', headers={'Host': 'untrusted.invalid'})
        self.assertEqual(response.status_code, 403)

    async def test_login_rate_limit(self):
        for _ in range(5):
            response = await self.client.post('/api/login', headers=self.origin,
                                             json={'password': 'incorrect'})
            self.assertEqual(response.status_code, 401)
        response = await self.client.post('/api/login', headers=self.origin,
                                         json={'password': 'incorrect'})
        self.assertEqual(response.status_code, 429)

    async def test_secret_redaction_and_fixed_service_operations(self):
        headers = await self.login()
        response = await self.client.get('/api/local/status')
        self.assertNotIn('api_hash', response.json()['settings'])
        self.assertNotIn('bark_key', response.json()['settings'])
        response = await self.client.post('/api/local/settings', headers=headers,
            json={'sound': 'bell', 'api_hash_configured': True})
        self.assertEqual(response.json()['action'], 'save')
        response = await self.client.post('/api/local/service', headers=headers,
                                         json={'operation': 'sh -c id'})
        self.assertEqual(response.status_code, 400)

    async def test_login_retry_and_owner_bound_single_use_ticket(self):
        headers = await self.login()
        other_headers = await self.login(self.other)
        response = await self.client.post('/api/local/telegram/start', headers=headers,
                                         json={'phone': '+441234567890'})
        self.assertEqual(response.json()['event'], 'code_required')
        response = await self.client.post('/api/local/telegram/submit', headers=headers,
                                         json={'code': '00000'})
        self.assertTrue(response.json()['retryable'])
        response = await self.client.post('/api/local/telegram/submit', headers=headers,
                                         json={'code': '12345'})
        self.assertEqual(response.json()['event'], 'password_required')
        response = await self.client.post('/api/local/telegram/submit', headers=headers,
                                         json={'password': 'incorrect'})
        self.assertTrue(response.json()['retryable'])
        response = await self.client.post('/api/local/telegram/submit', headers=headers,
                                         json={'password': 'synthetic-2fa'})
        activation = {'ticket': response.json()['ticket'], 'settings': {}}
        self.assertEqual((await self.other.post('/api/local/activate',
            headers=other_headers, json=activation)).status_code, 403)
        self.assertEqual((await self.client.post('/api/local/activate',
            headers=headers, json=activation)).status_code, 200)
        self.assertEqual((await self.client.post('/api/local/activate',
            headers=headers, json=activation)).status_code, 403)

    async def test_telegram_login_errors_do_not_report_admin_password(self):
        headers = await self.login()
        cases = {'telegram_login_failed': 'Telegram', 'login_failed': 'Telegram',
                 'phone_invalid': '手机号', 'code_expired': '验证码已过期',
                 'timeout': '登录等待超时', 'attempt_limit': '尝试次数过多'}
        for code, expected in cases.items():
            with self.subTest(code=code), patch.object(FakeLogin, 'exchange',
                    AsyncMock(return_value={'event': 'error', 'code': code,
                                            'retryable': False})):
                response = await self.client.post('/api/local/telegram/start',
                    headers=headers, json={'phone': '+441234567890'})
            data = response.json()
            self.assertFalse(data['ok'])
            self.assertIn(expected, data['error']['message'])
            self.assertNotIn('管理密码', data['error']['message'])
            self.assertNotIn('local', self.owner(headers).flows)
        self.assertEqual(console.public_error('login_failed')['message'], '管理密码不正确。')

    async def test_mock_install_owner_lock_and_fingerprint(self):
        headers = await self.login()
        await self.login(self.other)
        job_id = await self.new_job(headers)
        self.assertEqual((await self.other.get('/api/deployments/' + job_id)).status_code, 404)
        response = await self.client.post('/api/deployments', headers=headers,
            json={'host': '8.8.8.8', 'password': 'synthetic-ssh-password'})
        self.assertEqual(response.status_code, 409)
        response = await self.client.post('/api/deployments/' + job_id + '/install',
            headers=headers, json={'fingerprint': 'incorrect'})
        self.assertEqual(response.status_code, 409)
        response = await self.client.post('/api/deployments/' + job_id + '/install',
            headers=headers, json={'fingerprint': 'SHA256:synthetic-fingerprint'})
        self.assertEqual(response.status_code, 200)
        await console.JOBS[job_id].task
        response = await self.client.get('/api/deployments/' + job_id)
        self.assertEqual(response.json()['phase'], 'ready')
        self.assertEqual(console.JOBS[job_id].ssh.install_id, job_id)
        self.assertNotIn('password', vars(console.JOBS[job_id].ssh))
        response = await self.client.get('/api/deployments/' + job_id + '/status')
        self.assertNotIn('bark_key', response.json()['settings'])
    async def test_fingerprint_is_confirmed_before_password(self):
        headers = await self.login()
        response = await self.client.post('/api/deployments/fingerprint', headers=headers,
            json={'host': '8.8.8.8', 'port': 22})
        self.assertEqual(response.json()['fingerprint'], 'SHA256:synthetic-fingerprint')
        response = await self.client.post('/api/deployments', headers=headers,
            json={'host': '8.8.4.4', 'port': 22, 'password': 'synthetic-ssh-password'})
        self.assertEqual(response.json()['error']['code'], 'fingerprint_required')
        response = await self.client.post('/api/deployments', headers=headers,
            json={'host': '8.8.4.4', 'port': 22, 'password': 'synthetic-ssh-password',
                  'fingerprint': 'SHA256:someone-else'})
        self.assertEqual(response.json()['error']['code'], 'fingerprint_mismatch')
    async def test_local_requests_carry_the_selected_account(self):
        headers = await self.login()
        seen = []
        async def recording(action, payload, account="main"):
            seen.append((action, account, payload))
            return {"ok": True, "action": action}
        with patch.object(console, "invoke_local", recording):
            self.assertEqual((await self.client.get("/api/local/status?account=a1b2c3")).status_code, 200)
            await self.client.post("/api/local/settings?account=a1b2c3", headers=headers, json={"account_label": "x"})
            await self.client.post("/api/local/accounts", headers=headers, json={"label": " 工作号 "})
            response = await self.client.get("/api/local/status?account=../etc")
            self.assertEqual(response.json()["error"]["code"], "account_invalid")
            response = await self.client.post("/api/local/accounts/delete", headers=headers, json={"id": "main"})
            self.assertEqual(response.json()["error"]["code"], "account_protected")
            await self.client.post("/api/local/accounts/delete", headers=headers, json={"id": "a1b2c3"})
        self.assertEqual(seen[0][:2], ("status", "a1b2c3"))
        self.assertEqual(seen[1][:2], ("save", "a1b2c3"))
        self.assertEqual(seen[2], ("create_account", "main", {"label": "工作号"}))
        self.assertEqual(seen[3], ("delete_account", "main", {"id": "a1b2c3"}))
        self.assertEqual(len(seen), 4)

    async def test_login_tickets_are_bound_to_one_account(self):
        headers = await self.login()
        owner = self.owner(headers)
        owner.tickets["local:a1b2c3"] = ("c" * 32, time.monotonic() + 100)
        response = await self.client.post("/api/local/activate", headers=headers,
                                          json={"ticket": "c" * 32, "settings": {}})
        self.assertEqual(response.status_code, 403)
        response = await self.client.post("/api/local/activate?account=a1b2c3", headers=headers,
                                          json={"ticket": "c" * 32, "settings": {}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("local:a1b2c3", owner.tickets)

    async def test_finished_install_hands_off_to_the_new_console(self):
        headers = await self.login()
        job_id = await self.new_job(headers)
        self.assertIsNone((await self.client.get('/api/deployments/' + job_id)).json()['console'])
        await self.client.post('/api/deployments/' + job_id + '/install', headers=headers,
                               json={'fingerprint': 'SHA256:synthetic-fingerprint'})
        await console.JOBS[job_id].task
        view = (await self.client.get('/api/deployments/' + job_id)).json()
        self.assertEqual(view['phase'], 'ready')
        self.assertEqual(view['console'], {'url': 'https://8.8.8.8:21000', 'admin_password': 'p' * 32})
        self.assertEqual(view['bark_url'], 'https://8.8.8.8:24443')
        self.assertEqual((await self.other.get('/api/deployments/' + job_id)).status_code, 401)

    async def test_retry_install_reuses_id(self):
        headers = await self.login()
        job_id = await self.new_job(headers)
        job = console.JOBS[job_id]
        def failing_install(*args):
            raise remote.RemoteError('installation_failed')
        original = job.ssh.install
        job.ssh.install = failing_install
        path = '/api/deployments/' + job_id + '/install'
        body = {'fingerprint': job.fingerprint}
        await self.client.post(path, headers=headers, json=body)
        await job.task
        self.assertEqual(job.phase, 'error')
        job.ssh.install = original
        await self.client.post(path, headers=headers, json=body)
        await job.task
        self.assertEqual(job.phase, 'ready')
        self.assertEqual(job.ssh.install_id, job_id)

    async def test_preflight_conflicts_prevent_installation(self):
        headers = await self.login()
        with patch.object(FakeSSH, 'preflight', return_value=[
                {'name': 'existing', 'ok': False, 'message': 'Existing installation'}]):
            job_id = await self.new_job(headers)
        job = console.JOBS[job_id]
        self.assertTrue(job.ssh.closed)
        response = await self.client.post('/api/deployments/' + job_id + '/install',
            headers=headers, json={'fingerprint': job.fingerprint})
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(job.task)

    async def test_refresh_resume_is_owner_bound(self):
        headers = await self.login()
        await self.login(self.other)
        job_id = await self.new_job(headers)
        owner = self.owner(headers)
        owner.tickets['local'] = ('c' * 32, time.monotonic() + 100)
        owner.tickets[job_id] = ('d' * 32, time.monotonic() + 100)
        response = (await self.client.get('/api/session')).json()
        self.assertEqual(response['telegram']['ticket'], 'c' * 32)
        self.assertEqual(response['deployments'][0]['telegram']['ticket'], 'd' * 32)
        response = (await self.other.get('/api/session')).json()
        self.assertEqual(response['deployments'], [])
        self.assertIsNone(response['telegram'])
        owner.tickets[job_id] = ('d' * 32, time.monotonic() - 1)
        response = (await self.client.get('/api/deployments/' + job_id)).json()
        self.assertIsNone(response['telegram'])

    async def test_ttl_and_logout_close_connections(self):
        headers = await self.login()
        job_id = await self.new_job(headers)
        job = console.JOBS[job_id]
        job.touched -= console.JOB_TTL + 1
        self.assertEqual((await self.client.get('/api/deployments/' + job_id)).status_code, 404)
        response = await self.client.post('/api/logout', headers=headers, json={})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(job.ssh.closed)
        self.assertNotIn(job_id, console.JOBS)
        self.assertFalse((await self.client.get('/api/session')).json()['authenticated'])
        headers = await self.login()
        self.owner(headers).touched -= console.SESSION_TTL + 1
        self.assertFalse((await self.client.get('/api/session')).json()['authenticated'])


class ValidationTests(unittest.TestCase):
    def test_public_ip_and_ssh_validation(self):
        denied = ('127.0.0.1', '::1', '169.254.169.254', '10.1.2.3', '192.168.0.2',
                  '0.0.0.0', '224.0.0.1', 'localhost', '8.8.8.8;id', '2001:db8::1')
        for host in denied:
            with self.subTest(host=host), self.assertRaises(remote.RemoteError):
                remote.validate_target({'host': host, 'password': 'synthetic'})
        self.assertEqual(remote.validate_target({
            'host': '8.8.8.8', 'port': '22', 'username': 'root', 'password': 'synthetic'})[:2],
            ('8.8.8.8', 22))
        for key, value in (('port', '22;id'), ('port', 0), ('port', True), ('username', 'other')):
            data = {'host': '8.8.8.8', 'password': 'synthetic', key: value}
            with self.subTest(data=data), self.assertRaises(remote.RemoteError):
                remote.validate_target(data)

    def test_settings_filtering(self):
        self.assertEqual(console.writable_settings({
            'sound': 'bell', 'api_hash_configured': True, 'bark_key_configured': True}),
            {'sound': 'bell'})
        with self.assertRaises(console.APIError):
            console.writable_settings({'command': 'id'})

    def test_remote_mutation_timeout_allows_rollback(self):
        ssh = object.__new__(remote.SSH)
        with patch.object(ssh, 'capture', return_value='{"ok":true}') as capture:
            ssh.control('activate', {})
            capture.assert_called_once_with(remote.HELPER,
                {'action': 'activate', 'payload': {}}, timeout=300)

class Writer:
    def __init__(self):
        self.data = b''
        self.closed = False
    def write(self, data):
        self.data += data
    async def drain(self):
        pass
    def close(self):
        self.closed = True
    async def wait_closed(self):
        pass


class UnixProtocolTests(unittest.IsolatedAsyncioTestCase):
    def stream(self, data):
        reader = asyncio.StreamReader(limit=console.MAX_OUTPUT + 1)
        reader.feed_data(data)
        reader.feed_eof()
        return reader

    async def test_control_protocol_and_300_second_budget(self):
        reader = self.stream(b'{"ok":true,"settings":{"api_id":1}}\n')
        writer = Writer()
        timeouts = []
        original_wait = asyncio.wait_for
        async def record_wait(awaitable, timeout):
            timeouts.append(timeout)
            return await original_wait(awaitable, timeout)
        with patch.object(asyncio, 'open_unix_connection',
                          AsyncMock(return_value=(reader, writer))) as connection, \
             patch.object(asyncio, 'wait_for', record_wait):
            result = await ORIGINAL_HELPER('activate', {'ticket': 'a' * 32})
        self.assertTrue(result['ok'])
        connection.assert_called_once_with(console.AGENT_SOCKET, limit=console.MAX_OUTPUT + 1)
        lines = [json.loads(x) for x in writer.data.splitlines()]
        self.assertEqual(lines, [{'mode': 'control'},
            {'action': 'activate', 'payload': {'ticket': 'a' * 32}}])
        self.assertIn(300, timeouts)
        self.assertTrue(writer.closed)

    async def test_control_output_is_bounded(self):
        reader = self.stream(b'x' * (console.MAX_OUTPUT + 1))
        writer = Writer()
        with patch.object(asyncio, 'open_unix_connection',
                          AsyncMock(return_value=(reader, writer))):
            with self.assertRaises(console.APIError) as result:
                await ORIGINAL_HELPER('status', {})
        self.assertEqual(result.exception.code, 'invalid_helper_response')
        self.assertTrue(writer.closed)

    async def test_control_timeout_closes_only_socket(self):
        reader = self.stream(b'')
        writer = Writer()
        original_wait = asyncio.wait_for
        async def timeout_read(awaitable, timeout):
            if timeout == 300:
                awaitable.close()
                raise asyncio.TimeoutError()
            return await original_wait(awaitable, timeout)
        with patch.object(asyncio, 'open_unix_connection',
                          AsyncMock(return_value=(reader, writer))), \
             patch.object(asyncio, 'wait_for', timeout_read):
            with self.assertRaises(console.APIError) as result:
                await ORIGINAL_HELPER('save', {})
        self.assertEqual(result.exception.code, 'operation_timeout')
        self.assertTrue(writer.closed)

    async def test_missing_broker_is_sanitized(self):
        with patch.object(asyncio, 'open_unix_connection',
                          AsyncMock(side_effect=OSError('synthetic internal detail'))):
            with self.assertRaises(console.APIError) as result:
                await ORIGINAL_HELPER('status', {})
        self.assertEqual(result.exception.code, 'helper_unavailable')
        self.assertNotIn('internal detail', str(result.exception))

    async def test_login_protocol_and_retryable_events(self):
        events = [
            {'event': 'code_required'},
            {'event': 'error', 'code': 'invalid_code', 'retryable': True},
            {'event': 'password_required'},
            {'event': 'authorized', 'ticket': 'a' * 32},
        ]
        reader = self.stream(b''.join((json.dumps(x) + '\n').encode() for x in events))
        writer = Writer()
        with patch.object(asyncio, 'open_unix_connection',
                          AsyncMock(return_value=(reader, writer))):
            flow = await console.LocalLogin.create()
            self.assertEqual((await flow.exchange({'phone': '+441234567890'}))['event'],
                             'code_required')
            self.assertTrue((await flow.exchange({'code': '00000'}))['retryable'])
            self.assertEqual(flow.phase, 'code_required')
            self.assertFalse(writer.closed)
            self.assertEqual((await flow.exchange({'code': '12345'}))['event'],
                             'password_required')
            self.assertEqual((await flow.exchange({'password': 'synthetic-2fa'}))['event'],
                             'authorized')
        self.assertTrue(writer.closed)
        self.assertEqual(json.loads(writer.data.splitlines()[0]), {'mode': 'login'})


class Channel:
    def __init__(self, event):
        self.data = (json.dumps(event) + '\n').encode()
        self.closed = False
    def sendall(self, data):
        pass
    def recv_ready(self):
        return bool(self.data)
    def recv(self, length):
        data, self.data = self.data[:length], self.data[length:]
        return data
    def recv_stderr_ready(self):
        return False
    def exit_status_ready(self):
        return True
    def close(self):
        self.closed = True


class RemoteProtocolTests(unittest.TestCase):
    def test_authorized_event_survives_immediate_process_exit(self):
        channel = Channel({'event': 'authorized', 'ticket': 'a' * 32})
        flow = remote.RemoteLogin(channel)
        self.assertEqual(flow.exchange({'password': 'synthetic'})['event'], 'authorized')
        self.assertTrue(channel.closed)

    def test_retryable_error_preserves_remote_login_phase(self):
        channel = Channel({'event': 'error', 'code': 'invalid_code', 'retryable': True})
        flow = remote.RemoteLogin(channel)
        flow.phase = 'code_required'
        self.assertTrue(flow.exchange({'code': '00000'})['retryable'])
        self.assertEqual(flow.phase, 'code_required')
        self.assertFalse(channel.closed)

    def test_ssh_password_reference_is_cleared_after_authentication(self):
        handler = SimpleNamespace(password='synthetic')
        transport = SimpleNamespace(auth_handler=handler, set_keepalive=lambda n: None,
            get_remote_server_key=lambda: SimpleNamespace(asbytes=lambda: b'synthetic-key'))
        class Client:
            def set_missing_host_key_policy(self, policy):
                pass
            def connect(inner, **kwargs):
                self.assertFalse(kwargs['allow_agent'])
                self.assertFalse(kwargs['look_for_keys'])
            def get_transport(self):
                return transport
            def close(self):
                pass
        expected = remote.fingerprint_of(SimpleNamespace(asbytes=lambda: b'synthetic-key'))
        with patch.object(remote.paramiko, 'SSHClient', return_value=Client()):
            ssh = remote.SSH('8.8.8.8', 22, 'synthetic', expected)
        self.assertIsNone(handler.password)
        self.assertTrue(ssh.fingerprint.startswith('SHA256:'))
        self.assertNotIn('password', vars(ssh))


class ReviewFixTests(unittest.TestCase):
    def tearDown(self):
        console.ATTEMPTS.clear()

    def test_attempt_pruning_keeps_recent_sources(self):
        console.ATTEMPTS.clear()
        now = time.monotonic()
        console.ATTEMPTS["stale"].append(now - 400)
        for i in range(1100):
            console.ATTEMPTS["ip%d" % i].append(now - 100 + i * 0.01)
        console.ATTEMPTS["attacker"].extend([now] * 5)
        console.prune_attempts(now)
        self.assertNotIn("stale", console.ATTEMPTS)
        self.assertLessEqual(len(console.ATTEMPTS), 1024)
        self.assertEqual(len(console.ATTEMPTS["attacker"]), 5)

    def test_login_input_rules_match_bridge(self):
        self.assertEqual(console.validate_login_start({"phone": "+44 7700-900123"})["phone"], "+447700900123")
        with self.assertRaises(console.APIError):
            console.validate_login_start({"phone": "+123456"})
        flow = SimpleNamespace(phase="password_required")
        self.assertEqual(console.validate_login_submit(flow, {"password": "p" * 512})["password"], "p" * 512)

    def test_pinned_policy_rejects_unconfirmed_host_key(self):
        key = SimpleNamespace(asbytes=lambda: b'synthetic-key')
        policy = remote.PinnedHostKey(remote.fingerprint_of(key))
        policy.missing_host_key(None, '8.8.8.8', key)
        with self.assertRaises(remote.HostKeyMismatch):
            policy.missing_host_key(None, '8.8.8.8', SimpleNamespace(asbytes=lambda: b'other-key'))
        with self.assertRaises(remote.RemoteError):
            remote.validate_fingerprint('not-a-fingerprint')

    def test_password_never_sent_when_host_key_differs(self):
        attempts = []
        class Client:
            def set_missing_host_key_policy(self, policy):
                self.policy = policy
            def connect(inner, **kwargs):
                # paramiko consults the policy after key exchange and before auth.
                inner.policy.missing_host_key(inner, kwargs['hostname'], SimpleNamespace(asbytes=lambda: b'mitm-key'))
                attempts.append(kwargs['password'])
            def close(self):
                pass
        expected = remote.fingerprint_of(SimpleNamespace(asbytes=lambda: b'real-key'))
        with patch.object(remote.paramiko, 'SSHClient', return_value=Client()):
            with self.assertRaises(remote.RemoteError) as ctx:
                remote.SSH('8.8.8.8', 22, 'synthetic', expected)
        self.assertEqual(ctx.exception.code, 'fingerprint_mismatch')
        self.assertEqual(attempts, [])

    def preflight(self, **fields):
        base = {'uid': '0', 'machine': 'x86_64', 'ID': 'debian', 'VERSION_ID': '12', 'systemd': 'systemd 252 (252)',
                'free_kb': str(2 * 1024 * 1024), 'port_0050': 'free', 'port_01BB': 'free', 'owner80': '', 'existing': '0'}
        base.update(fields)
        ssh = object.__new__(remote.SSH)
        with patch.object(remote.SSH, 'capture', return_value=''.join('%s=%s\n' % kv for kv in base.items())):
            return {c['name']: c['ok'] for c in ssh.preflight()}

    def test_remote_preflight_accepts_multiple_distributions(self):
        self.assertTrue(all(self.preflight().values()))
        self.assertTrue(all(self.preflight(ID='ubuntu', VERSION_ID='24.04', machine='aarch64').values()))
        self.assertTrue(all(self.preflight(ID='rocky', VERSION_ID='9.5', ID_LIKE='rhel centos fedora').values()))
        self.assertFalse(self.preflight(ID='centos', VERSION_ID='7')['os'])
        self.assertFalse(self.preflight(machine='armv7l')['architecture'])
        self.assertFalse(self.preflight(systemd='systemd 239 (239)')['systemd'])
        self.assertTrue(self.preflight(port_0050='busy')['ports'])
        self.assertTrue(self.preflight(port_0050='busy', port_01BB='busy', owner80='nginx')['ports'])
        self.assertTrue(self.preflight(port_0050='busy', port_01BB='busy', owner80='httpd')['ports'])
        self.assertFalse(self.preflight(port_0050='busy', port_01BB='busy', owner80='caddy')['ports'])
        self.assertFalse(self.preflight(port_0050='busy', port_01BB='busy')['ports'])

    def test_redeploy_onto_a_server_this_project_installed(self):
        self.assertTrue(all(self.preflight(existing='1', ours='1', console='0').values()))
        self.assertTrue(self.preflight(existing='1', ours='1', console='1', port_0050='busy', port_01BB='busy')['ports'])
        self.assertFalse(self.preflight(existing='1', ours='0')['existing'])
        ssh = object.__new__(remote.SSH)
        fields = {'existing': '1', 'ours': '1', 'console': '0'}
        self.assertIn('补装网页控制台', ssh.existing_check(fields)['message'])
        self.assertIn('更新已有控制台', ssh.existing_check(dict(fields, console='1'))['message'])
        self.assertIn('ours=', remote.PREFLIGHT)

    def test_installer_bark_address_format(self):
        for good in ('https://203.0.113.9:21345', 'https://203.0.113.9', 'https://[2001:db8::1]:21345'):
            self.assertTrue(remote.BARK_URL_RE.fullmatch(good), good)
        for bad in ('http://203.0.113.9:21345', 'https://evil.example:21345', 'https://203.0.113.9:21345/path'):
            self.assertFalse(remote.BARK_URL_RE.fullmatch(bad), bad)

    def test_installer_events(self):
        ssh = object.__new__(remote.SSH); ssh.host = '203.0.113.9'
        seen, result = [], {}
        handle = lambda event: ssh.installer_event(event, seen.append, result)
        self.assertFalse(handle({'event': 'progress', 'step': 'console', 'message': '正在安装'}))
        self.assertTrue(handle({'event': 'console_preflight', 'ok': False, 'checks': [{'ok': True, 'message': 'a'}, {'ok': False, 'message': '80 端口被 caddy 占用'}]}))
        self.assertTrue(handle({'event': 'error', 'message': 'nginx 校验失败'}))
        self.assertEqual([s['message'] for s in seen], ['正在安装', '未通过：80 端口被 caddy 占用', 'nginx 校验失败'])
        self.assertTrue(handle({'event': 'console_ready', 'url': 'https://198.51.100.1:21000', 'password': 'p' * 32}))
        self.assertTrue(handle({'event': 'console_ready', 'url': 'https://203.0.113.9:21000', 'password': 'bad pass'}))
        self.assertEqual(result, {})
        self.assertFalse(handle({'event': 'console_ready', 'url': 'https://203.0.113.9:21000', 'password': 'p' * 32, 'bark_url': 'https://203.0.113.9:24443'}))
        self.assertEqual(result, {'console_url': 'https://203.0.113.9:21000', 'admin_password': 'p' * 32, 'bark_url': 'https://203.0.113.9:24443'})
        self.assertFalse(handle({'event': 'console_ready', 'url': 'https://203.0.113.9:21000', 'password': None}))
        self.assertIsNone(result['admin_password'])

    def test_console_sources_cover_the_installer(self):
        names = {relative for _, relative in remote.console_sources()}
        for needed in ('install_console.py', 'install_remote.py', 'control.py', 'login_bridge.py', 'app.py',
                       'requirements.txt', 'bundle/relay.py', 'bundle/tg-bark-relay@.service', 'deploy/nginx.conf', 'static/index.html'):
            self.assertIn(needed, names)
        self.assertNotIn('bundle/control.py', names)
        self.assertFalse(any('__pycache__' in n or n.startswith('tests_') for n in names))

    def test_account_scope_helpers(self):
        self.assertEqual(console.local_scope("main"), "local")
        self.assertEqual(console.local_scope("a1b2c3"), "local:a1b2c3")
        self.assertEqual(console.local_request("status", {}, "main"), {"action": "status", "payload": {}})
        self.assertEqual(console.local_request("status", {}, "a1b2c3")["account"], "a1b2c3")
        self.assertIn("account_label", console.writable_settings({"account_label": "x"}))

    def test_new_settings_fields_are_writable(self):
        data = console.writable_settings({"monitor_enabled": True, "quiet_mode": "defer"})
        self.assertEqual(data, {"monitor_enabled": True, "quiet_mode": "defer"})


if __name__ == '__main__':
    unittest.main(verbosity=2)
