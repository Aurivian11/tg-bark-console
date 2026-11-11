"""Offline tests; never invoke installation on the host."""
import contextlib, hashlib, io, json, os, pwd, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import install_console as m
class ConsoleInstallerTests(unittest.TestCase):
 def test_check_never_calls_mutations(self):
  report={'ok':True,'checks':[]}
  with patch.object(m,'check',return_value=report),patch.object(m,'perform') as perform,patch.object(m,'atomic') as atomic,contextlib.redirect_stdout(io.StringIO()):
   self.assertEqual(m.main(['--host','8.8.8.8','--check']),0)
  perform.assert_not_called();atomic.assert_not_called()
 def test_failed_check_cannot_install(self):
  with patch.object(m,'check',return_value={'ok':False,'checks':[]}),patch.object(m,'perform') as perform,contextlib.redirect_stdout(io.StringIO()):
   self.assertEqual(m.main(['--host','8.8.8.8']),1)
  perform.assert_not_called()
 def test_host_and_origin(self):
  for value in ('127.0.0.1','169.254.169.254','10.0.0.1','localhost','[::1]'):
   with self.assertRaises(Exception):m.validate_host(value)
  self.assertEqual(m.origin('2001:4860:4860::8888',9443),'https://[2001:4860:4860::8888]:9443')
 def test_admin_hash_only_and_rerun_preserves(self):
  with tempfile.TemporaryDirectory() as temp,patch.object(m,'CONFIG',Path(temp)):
   password=m.create_admin();path=Path(temp)/'admin.json';before=path.read_bytes();data=json.loads(before)
   self.assertNotIn(password.encode(),before)
   self.assertEqual(hashlib.scrypt(password.encode(),salt=bytes.fromhex(data['salt']),n=16384,r=8,p=1,dklen=32).hex(),data['hash'])
   self.assertIsNone(m.create_admin());self.assertEqual(path.read_bytes(),before);self.assertEqual(path.stat().st_mode&0o777,0o600)
 def test_copy_is_allowlisted(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);src=root/'src';dst=root/'dst';src.mkdir()
   for name in m.COPY_DIRS:(src/name).mkdir()
   (src/'app.py').write_text('safe');(src/'private.env').write_text('secret');(src/'.git').mkdir();(src/'.git/token').write_text('secret')
   (src/'static/index.html').write_text('safe')
   with patch.object(m,'SOURCE',src),patch.object(m,'DEST',dst):m.copy_sources()
   self.assertTrue((dst/'app.py').exists());self.assertFalse((dst/'private.env').exists());self.assertFalse((dst/'.git').exists())
 def test_symlink_source_rejected(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);src=root/'src';src.mkdir();(src/'app.py').symlink_to('/etc/passwd')
   with patch.object(m,'SOURCE',src),patch.object(m,'DEST',root/'dst'):
    with self.assertRaises(m.InstallError):m.copy_sources()
 def test_nginx_render_keeps_other_directives(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);(root/'deploy').mkdir();(root/'deploy/nginx.conf').write_text('listen 9443 ssl http2;\nproxy_request_buffering off;\nproxy_pass http://127.0.0.1:9088;\nproxy_pass http://127.0.0.1:9088;')
   with patch.object(m,'DEST',root):text=m.nginx_text(9444,21000)
   self.assertEqual(text.count('proxy_pass http://127.0.0.1:21000;'),2);self.assertNotIn('9088',text)
   self.assertIn('listen 9444 ssl http2;',text);self.assertIn('listen [::]:9444 ssl http2;',text);self.assertIn('proxy_request_buffering off;',text)
class PortTests(unittest.TestCase):
    def test_fresh_install_gets_distinct_random_ports(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(m, "CONFIG", Path(temp)), patch.object(m, "SYSTEMD", Path(temp)):
            port, backend = m.resolve_ports(None, {}, {22, 443})
        low, high = m.base.PORT_RANGE
        self.assertTrue(low <= port <= high and low <= backend <= high)
        self.assertNotEqual(port, backend)

    def test_existing_installation_keeps_its_ports(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(m, "CONFIG", Path(temp)), patch.object(m, "SYSTEMD", Path(temp)):
            (Path(temp) / "console.env").write_text("CONSOLE_ORIGIN=https://203.0.113.9:9443\nCONSOLE_AGENT_SOCKET=/run/x\n")
            (Path(temp) / "tg-bark-console.service").write_text("ExecStart=/x/uvicorn app:app --host 127.0.0.1 --port 9088 --no-access-log\n")
            self.assertEqual(m.resolve_ports(None, {}, set()), (9443, 9088))
            self.assertEqual(m.resolve_ports(None, {"console_port": 21111, "backend_port": 22222}, set()), (21111, 22222))
            self.assertEqual(m.resolve_ports(30000, {}, set()), (30000, 9088))
            (Path(temp) / "console.env").write_text("CONSOLE_ORIGIN=https://[2001:db8::1]:18443\n")
            self.assertEqual(m.existing_console_port(), 18443)

    def test_unit_template_gets_backend_port(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "deploy").mkdir()
            (root / "deploy/tg-bark-console.service").write_text("ExecStart=/v/uvicorn app:app --port 9088 --no-access-log\n")
            (root / "deploy/other.service").write_text("ExecStart=/bin/true\n")
            with patch.object(m, "DEST", root):
                self.assertIn("--port 21000 --no-access-log", m.unit_text("tg-bark-console.service", 21000))
                self.assertEqual(m.unit_text("other.service", 21000), "ExecStart=/bin/true\n")

    def test_main_passes_resolved_ports(self):
        report = {"ok": True, "checks": [], "family": "apt"}
        with patch.object(m, "read_state", return_value={}), patch.object(m, "listeners", return_value={}), \
                patch.object(m, "resolve_ports", return_value=(21000, 22000)) as resolve, \
                patch.object(m, "check", return_value=report) as check, patch.object(m, "perform"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.main(["--host", "8.8.8.8", "--check"]), 0)
        self.assertIsNone(resolve.call_args[0][0])
        check.assert_called_once_with("8.8.8.8", 21000, 22000)

    def test_selinux_rules_only_when_enforcing(self):
        with patch.object(m, "selinux_enforcing", return_value=False), patch.object(m, "command") as command:
            m.allow_nginx_port(21000, "dnf")
        command.assert_not_called()
        calls = []
        def fake(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout="")
        with patch.object(m, "selinux_enforcing", return_value=True), patch.object(m.shutil, "which", return_value="/usr/sbin/semanage"), \
                patch.object(m, "command", side_effect=fake):
            m.allow_nginx_port(21000, "dnf")
        self.assertIn(["semanage", "port", "-a", "-t", "http_port_t", "-p", "tcp", "21000"], calls)
        self.assertIn(["setsebool", "-P", "httpd_can_network_connect", "on"], calls)


class FreshInstallPermissionTests(unittest.TestCase):
 def test_copy_roots_are_readable_with_private_umask(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);root.chmod(0o755);src=root/'src';dst=root/'dst';src.mkdir()
   for name in m.COPY_DIRS:
    (src/name).mkdir();(src/name/'sample.txt').write_text('readable')
   previous=os.umask(0o077)
   try:
    with patch.object(m,'SOURCE',src),patch.object(m,'DEST',dst):m.copy_sources()
   finally:os.umask(previous)
   for name in m.COPY_DIRS:
    self.assertEqual((dst/name).stat().st_mode&0o777,0o755)
    self.assertEqual((dst/name/'sample.txt').stat().st_mode&0o777,0o644)
   (dst/'static').chmod(0o700)
   with patch.object(m,'SOURCE',dst),patch.object(m,'DEST',dst):m.copy_sources()
   self.assertEqual((dst/'static').stat().st_mode&0o777,0o755)
   if os.geteuid()==0:
    user=pwd.getpwnam('nobody')
    result=subprocess.run([sys.executable,'-B','-c','from pathlib import Path; assert Path(__import__("sys").argv[1]).read_text()=="readable"',str(dst/'static/sample.txt')],user=user.pw_uid,group=user.pw_gid,extra_groups=(),capture_output=True,text=True)
    self.assertEqual(result.returncode,0,result.stderr)
 @unittest.skipUnless(os.geteuid()==0,'non-root runtime validation needs root to drop privileges')
 def test_real_venv_private_permissions_repaired_without_following_symlinks(self):
  import install_remote as bootstrap
  user=pwd.getpwnam('nobody')
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);root.chmod(0o755)
   for number,installer in enumerate((m,bootstrap)):
    env=root/('venv'+str(number))
    subprocess.run([sys.executable,'-m','venv','--without-pip',str(env)],umask=0o077,check=True,capture_output=True)
    outside=root/('private'+str(number));outside.write_text('secret');outside.chmod(0o600)
    (env/'outside-link').symlink_to(outside)
    def execute():
     return subprocess.run([str(env/'bin/python'),'-B','-c','print("ready")'],user=user.pw_uid,group=user.pw_gid,extra_groups=(),capture_output=True,text=True)
    with self.assertRaises(PermissionError):execute()
    installer.make_venv_readable(env)
    result=execute();self.assertEqual(result.returncode,0,result.stderr);self.assertEqual(result.stdout.strip(),'ready')
    self.assertEqual(outside.stat().st_mode&0o777,0o600)
 def test_venv_creation_uses_explicit_public_umask(self):
  with tempfile.TemporaryDirectory() as temp:
   env=Path(temp)/'venv';previous=os.umask(0o077)
   try:m.command([sys.executable,'-m','venv','--without-pip',str(env)],umask=0o022)
   finally:os.umask(previous)
   self.assertEqual(env.stat().st_mode&0o777,0o755)
 def test_proc_listener_ownership_without_ss(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);(root/'net').mkdir();(root/'123/fd').mkdir(parents=True)
   (root/'net/tcp').write_text('header\n 0: 0100007F:2380 00000000:0000 0A 0:0 00:0 0 0 0 4242\n')
   (root/'net/tcp6').write_text('header\n 0: 0000:24E3 0000:0000 0A 0:0 00:0 0 0 0 5252\n')
   (root/'123/fd/4').symlink_to('socket:[4242]')
   def mapped(value):
    value=str(value)
    return root/value.removeprefix('/proc').lstrip('/') if value=='/proc' or value.startswith('/proc/') else Path(value)
   with patch.object(m,'Path',side_effect=mapped),patch.object(m,'command',side_effect=AssertionError('must not execute ss')):
    self.assertEqual(m.listeners(),{9088:{123},9443:set()})
class RedeployTests(unittest.TestCase):
    def test_unfinished_wizard_bootstrap_is_resumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / 'state.json'
            with patch.object(m.base, 'STATE', state):
                self.assertIsNone(m.unfinished_bootstrap('8.8.8.8'))
                for content, want in ((['x'], None), ({'install_id': 'a' * 32, 'host': '8.8.8.8', 'phase': 'ready'}, None),
                                      ({'install_id': 'a' * 32, 'host': '8.8.4.4', 'phase': 'installing'}, None),
                                      ({'install_id': '../x', 'host': '8.8.8.8', 'phase': 'installing'}, None),
                                      ({'install_id': 'a' * 32, 'host': '8.8.8.8', 'phase': 'installing'}, 'a' * 32)):
                    state.write_text(json.dumps(content))
                    self.assertEqual(m.unfinished_bootstrap('8.8.8.8'), want, content)
                state.write_text('not json')
                self.assertIsNone(m.unfinished_bootstrap('8.8.8.8'))

    def test_reset_password_replaces_existing_admin(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(m, 'CONFIG', Path(tmp)):
                first = m.create_admin()
                self.assertIsNone(m.create_admin())
                second = m.create_admin(reset=True)
                self.assertTrue(first and second and first != second)
                saved = json.loads((Path(tmp) / 'admin.json').read_text())
                digest = hashlib.scrypt(second.encode(), salt=bytes.fromhex(saved['salt']), n=16384, r=8, p=1, dklen=32).hex()
                self.assertEqual(digest, saved['hash'])

    def test_wizard_requests_a_fresh_password(self):
        source = (Path(m.__file__).parent / 'remote.py').read_text()
        self.assertIn("--result-json --reset-password", source)


class RelayUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.relay, self.dest, self.units = root / 'relay', root / 'dest', root / 'units'
        for d in (self.relay, self.dest / 'bundle', self.units):
            d.mkdir(parents=True)
        for name in m.base.RELAY_FILES:
            (self.dest / 'bundle' / name).write_text('NEW = "%s"\n' % name)
            (self.relay / name).write_text('OLD = "%s"\n' % name)
        for name in m.base.UNIT_FILES:
            (self.dest / 'bundle' / name).write_text('[Unit]\n')
            if '@' not in name:
                (self.units / name).write_text('[Unit]\nDescription=existing\n')
        (self.relay / 'MANIFEST.json').write_text('{}')
        self.manifests, self.restarts, self.commands = [], [], []
        for p in (patch.object(m, 'RELAY', self.relay), patch.object(m, 'DEST', self.dest), patch.object(m, 'SYSTEMD', self.units),
                  patch.object(m, 'atomic', lambda path, data, mode=0o600: Path(path).write_bytes(data if isinstance(data, bytes) else data.encode())),
                  patch.object(m.base, 'write_manifests', lambda *a, **k: self.manifests.append(1)),
                  patch.object(m, 'command', lambda args, **k: self.commands.append(args) or SimpleNamespace(returncode=0, stdout='')),
                  patch.object(m, 'say', lambda message, flush=True: None)):
            p.start(); self.addCleanup(p.stop)

    def code(self, name='relay.py'):
        return (self.relay / name).read_text()

    def test_running_relay_is_updated_and_restarted(self):
        instances = [('tg-bark-relay.service', Path('/x')), ('tg-bark-relay@a1b2c3.service', Path('/y'))]
        with patch.object(m, 'relay_instances', return_value=instances), \
             patch.object(m, 'restart_relays', side_effect=lambda i: self.restarts.append(i) or []):
            self.assertTrue(m.update_relay_code())
        self.assertTrue(all(self.code(n).startswith('NEW') for n in m.base.RELAY_FILES))
        self.assertEqual(self.restarts, [instances])
        self.assertEqual(self.manifests, [1])
        self.assertTrue((self.units / 'tg-bark-relay@.service').exists())
        self.assertEqual((self.units / 'tg-bark-relay.service').read_text(), '[Unit]\nDescription=existing\n')
        self.assertIn(['systemctl', 'daemon-reload'], self.commands)

    def test_stopped_relay_is_updated_without_restart(self):
        with patch.object(m, 'relay_instances', return_value=[]), \
             patch.object(m, 'restart_relays', side_effect=lambda i: self.restarts.append(i) or []):
            self.assertTrue(m.update_relay_code())
        self.assertTrue(self.code().startswith('NEW'))
        self.assertEqual(self.restarts, [[]])

    def test_failed_health_check_restores_previous_code(self):
        calls = []
        with patch.object(m, 'relay_instances', return_value=[('tg-bark-relay.service', Path('/x'))]), \
             patch.object(m, 'restart_relays', side_effect=lambda i: calls.append(self.code()) or (['tg-bark-relay.service'] if len(calls) == 1 else [])):
            with self.assertRaises(m.InstallError):
                m.update_relay_code()
        self.assertTrue(calls[0].startswith('NEW') and calls[1].startswith('OLD'))
        self.assertTrue(self.code().startswith('OLD'))
        self.assertEqual(self.manifests, [])

    def test_hand_installed_relay_is_left_alone(self):
        (self.relay / 'MANIFEST.json').unlink()
        self.assertFalse(m.update_relay_code())
        self.assertTrue(self.code().startswith('OLD'))

    def test_current_code_is_a_no_op(self):
        for name in m.base.RELAY_FILES:
            (self.relay / name).write_text('NEW = "%s"\n' % name)
        with patch.object(m, 'restart_relays') as restart:
            self.assertFalse(m.update_relay_code())
        restart.assert_not_called()
        self.assertEqual(self.manifests, [1])

    def test_broken_new_code_never_replaces_the_relay(self):
        (self.dest / 'bundle' / 'relay.py').write_text('def broken(:\n')
        with self.assertRaises(SyntaxError):
            m.update_relay_code()
        self.assertTrue(self.code().startswith('OLD'))


class ResultJsonTests(unittest.TestCase):
    def run_main(self, report, perform_result=None, perform_error=None):
        out = io.StringIO()
        perform = patch.object(m, 'perform', return_value=perform_result, side_effect=perform_error)
        with patch.object(m, 'check', return_value=report), perform, \
             patch.object(m, 'resolve_ports', return_value=(21000, 22000)), patch.object(m, 'listeners', return_value={}), \
             patch.object(m, 'read_state', return_value={}), patch('builtins.open', unittest.mock.mock_open()), \
             patch.object(m.fcntl, 'flock'), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = m.main(['--host', '8.8.8.8', '--result-json', '--reset-password'])
        m.JSON_OUTPUT = False
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_success_ends_with_console_ready(self):
        result = {'url': 'https://8.8.8.8:21000', 'password': 'p' * 32, 'bark_url': 'https://8.8.8.8:24443'}
        code, events = self.run_main({'ok': True, 'checks': [{'name': 'root', 'ok': True}]}, result)
        self.assertEqual(code, 0)
        self.assertEqual(events[0]['event'], 'console_preflight')
        self.assertEqual(events[-1], {'event': 'console_ready', **result})

    def test_failures_are_json_events(self):
        code, events = self.run_main({'ok': False, 'checks': [{'name': 'ports', 'ok': False, 'message': 'x'}]})
        self.assertEqual((code, events[-1]['event'], events[-1]['ok']), (1, 'console_preflight', False))
        code, events = self.run_main({'ok': True, 'checks': []}, perform_error=m.InstallError('nginx 校验失败'))
        self.assertEqual((code, events[-1]), (1, {'event': 'error', 'message': 'nginx 校验失败'}))

    def test_say_never_leaks_the_password_in_json_mode(self):
        out = io.StringIO()
        m.JSON_OUTPUT = True
        try:
            with contextlib.redirect_stdout(out):
                m.say('正在安装独立网页环境……')
        finally:
            m.JSON_OUTPUT = False
        self.assertEqual(json.loads(out.getvalue()), {'event': 'progress', 'step': 'console', 'message': '正在安装独立网页环境……'})
        source = open(m.__file__).read()
        self.assertIn("if not JSON_OUTPUT:say('初始管理密码", source)


if __name__=='__main__':unittest.main(verbosity=2)
