"""Installer simulation; no system mutations or network calls."""
import contextlib,importlib.util,io,json,tempfile,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

class InstallerTests(unittest.TestCase):
 def setUp(self):
  spec=importlib.util.spec_from_file_location('installer',Path(__file__).with_name('install_remote.py'))
  self.x=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.x)
 def test_private_targets_rejected(self):
  for host in ('127.0.0.1','169.254.169.254','10.1.2.3','::1'):
   with patch('sys.stdin',io.StringIO(json.dumps({'host':host,'install_id':'a'*32}))),patch('os.geteuid',return_value=0):
    with self.assertRaises(self.x.InstallError) as got:self.x.main()
    self.assertEqual(got.exception.code,'invalid_request')
 def simulate(self,host,bark_port=None,tcp='',expect='--standalone',fail=None):
  x=self.x;cfg={'host':host,'install_id':'a'*32,**({'bark_port':bark_port} if bark_port else {})}
  with tempfile.TemporaryDirectory(prefix='installer-test-') as directory:
   root=Path(directory)
   def path(v):
    p=Path(v)
    return root/str(p).lstrip('/') if p.is_absolute() and not str(p).startswith(str(root)) else p
   path('/etc').mkdir();path('/etc/os-release').write_text('ID=debian\nVERSION_ID="12"\n')
   path('/run/lock').mkdir(parents=True);path('/var/log').mkdir(parents=True)
   path('/proc/net').mkdir(parents=True);path('/proc/net/tcp').write_text('header\n'+tcp);path('/proc/net/tcp6').write_text('header\n')
   source=Path(__file__).parent/'bundle';calls=[];call_options=[]
   def run(argv,*a,**kw):
    calls.append(argv);call_options.append((argv,kw))
    if '-m' in argv and 'venv' in argv:path('/opt/tg-bark-relay/venv').mkdir(parents=True,exist_ok=True)
    if '--install-cert' in argv:
     path('/etc/bark/tls/fullchain.pem').write_text('fake-cert')
     path('/etc/bark/tls/key.pem').write_text('fake-key')
    return 'systemd 252 (252.39)' if argv[:2]==['systemctl','--version'] else ''
   def download(url,dest,digest):
    Path(dest).parent.mkdir(parents=True,exist_ok=True);Path(dest).write_bytes(b'fake-download')
   class Health:
    status=200
    def __enter__(self):return self
    def __exit__(self,*a):pass
   original_open=open
   def mapped_open(file,*a,**kw):return original_open(path(file) if str(file)=='/run/lock/tg-bark-installer.lock' else file,*a,**kw)
   x.STATE=path('/var/lib/tg-bark-installer/state.json');x.UNIT=path('/etc/systemd/system')
   stdout=io.StringIO()
   with patch.object(x,'Path',side_effect=path),patch.object(x,'run',side_effect=run),patch.object(x,'download',side_effect=download),patch.object(x,'account'),patch.object(x,'open_firewall',return_value=[]),patch.object(x,'find_python',return_value='/usr/bin/python3'),patch.object(x.platform,'machine',return_value='x86_64'),patch.object(x.os,'geteuid',return_value=0),patch.object(x.os,'chown'),patch.object(x.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=999,pw_gid=999)),patch.object(x.urllib.request,'urlopen',return_value=Health()),patch('builtins.open',side_effect=mapped_open),patch('sys.stdin',io.StringIO(json.dumps(cfg))),patch('sys.stdout',stdout):
    if fail:
     with self.assertRaises(x.InstallError) as got:x.main()
    else:x.main()
   if fail:
    self.assertEqual(got.exception.code,fail)
    self.assertFalse(any('--issue' in c for c in calls));return
   events=[json.loads(l) for l in stdout.getvalue().splitlines()]
   self.assertEqual(events[-1]['event'],'complete')
   env=path('/etc/tg-bark-relay/relay.env').read_text()
   self.assertIn('TG_API_ID=0',env);self.assertIn('MONITOR_NOTIFY=1',env);self.assertIn('TG_QUIET_MODE=drop',env)
   self.assertIn('TG_USE_IPV6='+('1' if ':' in host else '0'),env)
   self.assertIn('StandardOutput=null',path('/etc/systemd/system/bark-server.service').read_text())
   port=json.loads(x.STATE.read_text())['bark_port']
   self.assertTrue(port==bark_port if bark_port else 10000<=port<=32767)
   self.assertIn('--addr :%d --data'%port,path('/etc/systemd/system/bark-server.service').read_text())
   self.assertTrue(events[-1]['bark_url'].endswith(':%d'%port));self.assertEqual(events[-1]['bark_port'],port)
   self.assertIn('BARK_URL='+events[-1]['bark_url']+'\n',env)
   self.assertFalse(any('tg-bark-relay.service' in c and 'enable' in c for c in calls))
   self.assertEqual(path('/etc/tg-bark-relay/relay.env').stat().st_mode&0o777,0o600)
   self.assertEqual(json.loads(x.STATE.read_text())['phase'],'ready')
   environment_steps=[kw for cmd,kw in call_options if ('-m' in cmd and 'venv' in cmd) or cmd[0].endswith('/bin/pip')]
   self.assertEqual(len(environment_steps),2)
   self.assertTrue(all(kw.get('umask')==0o022 for kw in environment_steps))
   self.assertEqual(path('/opt/tg-bark-relay/venv').stat().st_mode&0o777,0o755)
   service=path('/etc/systemd/system/bark-cert-renew.service').read_text()
   self.assertIn('ExecStart=/usr/bin/python3 -B /var/lib/tg-bark-acme/cert_renew.py --renew',service)
   self.assertIn('def renew_certificate',path('/var/lib/tg-bark-acme/cert_renew.py').read_text())
   issue=[c for c in calls if '--issue' in c]
   self.assertEqual(len(issue),1);self.assertIn(expect,issue[0])
   self.assertEqual(json.loads(x.STATE.read_text())['cert_mode'],'alpn' if expect=='--alpn' else 'standalone')
 def test_ipv4_bootstrap(self):self.simulate('93.184.216.34')
 def test_ipv6_bootstrap(self):self.simulate('2606:4700:4700::1111')
 def test_explicit_bark_port(self):self.simulate('93.184.216.34',bark_port=24443)
 def test_busy_port_80_falls_back_to_tls_alpn(self):
  self.simulate('93.184.216.34',tcp=' 0: 00000000:0050 00000000:0000 0A\n',expect='--alpn')
 def test_busy_80_and_443_without_shareable_server_stops(self):
  tcp=' 0: 00000000:0050 00000000:0000 0A\n 1: 00000000:01BB 00000000:0000 0A\n'
  self.simulate('93.184.216.34',tcp=tcp,fail='port_conflict')


class CertificateSharingTests(unittest.TestCase):
    def setUp(self):
        import install_remote
        self.x = install_remote

    def test_mode_priority(self):
        mode = self.x.certificate_mode
        self.assertEqual(mode(set()), 'standalone')
        self.assertEqual(mode({80}, 'caddy'), 'alpn')
        self.assertEqual(mode({80}, 'caddy', bark_port=443), None)
        self.assertEqual(mode({80, 443}, 'nginx'), 'nginx')
        self.assertEqual(mode({80, 443}, 'apache2'), 'apache')
        self.assertEqual(mode({80, 443}, 'httpd'), 'apache')
        self.assertIsNone(mode({80, 443}, 'caddy'))
        self.assertIn('caddy', self.x.certificate_problem('caddy'))

    def test_issue_commands(self):
        home = Path('/h')
        cmd = lambda mode, host='203.0.113.9': self.x.issue_command(Path('/h/acme.sh'), home, host, mode)
        self.assertIn('--standalone', cmd('standalone'))
        self.assertEqual(cmd('alpn')[cmd('alpn').index('--alpn'):][:3], ['--alpn', '--tlsport', '443'])
        self.assertIn('--listen-v6', cmd('alpn', '2001:db8::1'))
        web = cmd('nginx')
        self.assertEqual(web[web.index('--webroot') + 1], str(self.x.ACME_WEBROOT))
        self.assertNotIn('--standalone', web)
        self.assertIn('--webroot', cmd('apache'))

    def test_nginx_config_parsing(self):
        dump = ('# configuration file /etc/nginx/nginx.conf:\nhttp { include /etc/nginx/conf.d/*.conf; }\n'
                '# configuration file /etc/nginx/conf.d/site.conf:\nserver { listen 80 default_server; listen [::]:80; server_name example.com; }\n'
                'server { listen 10.0.0.5:80; listen 443 ssl; server_name _; }\n'
                '# configuration file /etc/nginx/conf.d/tg-bark-acme.conf:\nserver { listen 80; server_name 203.0.113.9; }\n')
        sections = self.x.nginx_sections(dump)
        self.assertEqual(set(sections), {'/etc/nginx/nginx.conf', '/etc/nginx/conf.d/site.conf', '/etc/nginx/conf.d/tg-bark-acme.conf'})
        self.assertEqual(self.x.nginx_port80_listens(sections['/etc/nginx/conf.d/site.conf']), ['80', '[::]:80', '10.0.0.5:80'])
        self.assertEqual(self.x.nginx_port80_listens('server { listen 443 ssl; }'), ['80'])
        self.assertEqual(self.x.nginx_port80_listens(self.x.nginx_sections('# configuration file /a:\n# listen 8080;\nserver {\n    listen 80; # listen 81;\n}\n')['/a']), ['80'])
        self.assertEqual(self.x.probe_targets(['80', '[::]:80', '10.0.0.5:80']), ['127.0.0.1', '[::1]', '10.0.0.5'])
        self.assertEqual(self.x.host_header('2001:db8::1'), '[2001:db8::1]')

    def share(self, dump, check_rc=0, reachable=True):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name); (root / 'conf.d').mkdir()
        conf = root / 'conf.d/tg-bark-acme.conf'
        reloads = []
        def fake_subprocess_run(args, **kw):
            if args[:2] == ['nginx', '-t']:
                return SimpleNamespace(returncode=check_rc, stdout='')
            if args[:2] == ['nginx', '-s']:
                reloads.append(args); return SimpleNamespace(returncode=0, stdout='')
            return SimpleNamespace(returncode=0, stdout='')
        dumps = iter([dump, dump + '\n# configuration file ' + str(conf) + ':\n'])
        with patch.object(self.x, 'NGINX_ACME_CONF', conf), patch.object(self.x, 'ACME_WEBROOT', root / 'webroot'), \
             patch.object(self.x, 'nginx_dump', side_effect=lambda: next(dumps)), \
             patch.object(self.x, 'run', side_effect=lambda args, *a, **k: reloads.append(args) or ''), \
             patch.object(self.x.subprocess, 'run', side_effect=fake_subprocess_run), \
             patch.object(self.x.shutil, 'which', return_value=None), \
             patch.object(self.x, 'webroot_reachable', return_value=reachable):
            try:
                self.x.share_nginx('203.0.113.9')
                return conf, reloads, None
            except self.x.InstallError as exc:
                return conf, reloads, exc

    def test_share_nginx_adds_dedicated_server_block(self):
        dump = '# configuration file /etc/nginx/conf.d/site.conf:\nserver { listen 80 default_server; listen [::]:80; server_name _; }\n'
        conf, reloads, error = self.share(dump)
        self.assertIsNone(error)
        text = conf.read_text()
        self.assertIn('server_name 203.0.113.9;', text)
        self.assertIn('    listen 80;\n    listen [::]:80;\n', text)
        self.assertNotIn('default_server', text)
        self.assertIn('location ^~ /.well-known/acme-challenge/', text)
        self.assertIn(['nginx', '-s', 'reload'], reloads)

    def test_port80_view_ignores_sites_on_other_ports(self):
        text = ('server { listen 9443 ssl; server_name 203.0.113.9; location / { proxy_pass http://b; } }\n'
                'server {\n  listen 80; listen [::]:80;\n  server_name example.com;\n  location /x { return 404; }\n}\n'
                'server { server_name implicit.example; }\n'
                'upstream b { server 127.0.0.1:9088; }\n')
        listens, names = self.x.nginx_port80_view(text)
        self.assertEqual(listens, ['80', '[::]:80'])
        self.assertEqual(names, {'example.com', 'implicit.example'})
        dump = '# configuration file /etc/nginx/conf.d/console.conf:\n' + text
        conf, reloads, error = self.share(dump)
        self.assertIsNone(error)

    def share_apache(self, check_rc=0, reachable=True):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / 'conf-available').mkdir(); (root / 'conf-enabled').mkdir()
        conf, enabled = root / 'conf-available/tg-bark-acme.conf', root / 'conf-enabled/tg-bark-acme.conf'
        calls = []
        fake = lambda args, **kw: calls.append(args) or SimpleNamespace(returncode=check_rc if 'configtest' in args else 0, stdout='')
        with patch.object(self.x, 'apache_layout', return_value=(conf, enabled, 'apache2')), \
             patch.object(self.x, 'ACME_WEBROOT', root / 'webroot'), \
             patch.object(self.x, 'run', side_effect=lambda args, *a, **k: calls.append(args) or ''), \
             patch.object(self.x.subprocess, 'run', side_effect=fake), \
             patch.object(self.x.shutil, 'which', return_value=None), \
             patch.object(self.x, 'webroot_reachable', return_value=reachable):
            try:
                self.x.share_apache('203.0.113.9'); error = None
            except self.x.InstallError as exc:
                error = exc
        return conf, enabled, calls, error

    def test_share_apache_adds_global_alias(self):
        conf, enabled, calls, error = self.share_apache()
        self.assertIsNone(error)
        text = conf.read_text()
        self.assertIn('Alias /.well-known/acme-challenge/ ' + str(self.x.ACME_WEBROOT), text.replace(str(Path(conf).parents[1] / 'webroot'), str(self.x.ACME_WEBROOT)))
        self.assertIn('Require all granted', text)
        self.assertIn('ProxyPass /.well-known/acme-challenge/ !', text)
        self.assertTrue(enabled.is_symlink())
        self.assertIn(['systemctl', 'reload', 'apache2'], calls)

    def test_share_apache_rolls_back(self):
        for kwargs in ({'check_rc': 1}, {'reachable': False}):
            conf, enabled, calls, error = self.share_apache(**kwargs)
            self.assertIsNotNone(error)
            self.assertFalse(conf.exists())
            self.assertFalse(enabled.is_symlink())

    def renew(self, used, owner='', due_in=-60, prior='standalone', check_only=False):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state = root / 'state.json'
        state.write_text(json.dumps({'host': '203.0.113.9', 'bark_port': 24443, 'cert_mode': prior, 'install_id': 'a' * 32}))
        conf = root / 'acme' / '203.0.113.9_ecc' / '203.0.113.9.conf'
        conf.parent.mkdir(parents=True)
        conf.write_text("Le_Webroot='no'\nLe_NextRenewTime='%d'\n" % int(time.time() + due_in))
        runs, shares = [], []
        with patch.object(self.x, 'STATE', state), patch.object(self.x, 'ACME_HOME', root / 'acme'), \
             patch.object(self.x, 'listening_ports', return_value=set(used)), patch.object(self.x, 'port_owner', return_value=owner), \
             patch.object(self.x, 'run', side_effect=lambda args, *a, **k: runs.append(args) or ''), \
             patch.object(self.x, 'open_firewall', return_value=[]), \
             patch.object(self.x, 'share_nginx', side_effect=lambda h: shares.append(('nginx', h))), \
             patch.object(self.x, 'share_apache', side_effect=lambda h: shares.append(('apache', h))), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.x.renew_certificate(check_only=check_only)
        return runs, shares, json.loads(state.read_text()), out.getvalue()

    def test_renewal_waits_until_due(self):
        runs, shares, state, out = self.renew(set(), due_in=3600 * 30)
        self.assertEqual((runs, shares), ([], []))
        self.assertIn('未到续期时间', out)

    def test_renewal_switches_mode_when_ports_changed(self):
        # Installed with a free port 80; since then nginx took 80 and 443.
        runs, shares, state, out = self.renew({80, 443}, owner='nginx', prior='standalone')
        self.assertEqual(shares, [('nginx', '203.0.113.9')])
        issue = next(r for r in runs if '--issue' in r)
        self.assertIn('--webroot', issue); self.assertIn('--force', issue)
        self.assertTrue(any('--install-cert' in r for r in runs))
        self.assertEqual(state['cert_mode'], 'nginx')
        self.assertIn('上次为 standalone', out)

    def test_renewal_prefers_free_ports(self):
        runs, shares, state, _ = self.renew({80}, owner='caddy', prior='nginx')
        self.assertIn('--alpn', next(r for r in runs if '--issue' in r))
        self.assertEqual((shares, state['cert_mode']), ([], 'alpn'))
        runs, _, state, _ = self.renew(set(), prior='alpn')
        self.assertIn('--standalone', next(r for r in runs if '--issue' in r))

    def test_renewal_without_any_mode_fails_loudly(self):
        with self.assertRaises(self.x.InstallError) as ctx:
            self.renew({80, 443}, owner='caddy')
        self.assertIn('caddy', ctx.exception.message)

    def test_renewal_check_is_read_only(self):
        runs, shares, state, out = self.renew({80, 443}, owner='nginx', check_only=True)
        self.assertEqual((runs, shares, state['cert_mode']), ([], [], 'standalone'))
        self.assertEqual(json.loads(out)['mode'], 'nginx')

    def test_share_nginx_refuses_existing_site_for_the_ip(self):
        dump = '# configuration file /etc/nginx/conf.d/site.conf:\nserver { listen 80; server_name 203.0.113.9; }\n'
        conf, reloads, error = self.share(dump)
        self.assertEqual(error.code, 'webserver_share')
        self.assertFalse(conf.exists())
        self.assertEqual(reloads, [])

    def test_share_nginx_rolls_back_on_bad_config_or_unreachable_webroot(self):
        dump = '# configuration file /etc/nginx/conf.d/site.conf:\nserver { listen 80; server_name _; }\n'
        conf, _, error = self.share(dump, check_rc=1)
        self.assertEqual(error.code, 'webserver_config')
        self.assertFalse(conf.exists())
        conf, reloads, error = self.share(dump, reachable=False)
        self.assertEqual(error.code, 'webserver_share')
        self.assertFalse(conf.exists())
        # Applied once, then reloaded again after the file was removed.
        self.assertEqual(reloads.count(['nginx', '-s', 'reload']), 2)

class PlatformTests(unittest.TestCase):
    def setUp(self):
        import install_remote
        self.x = install_remote

    def support(self, machine="x86_64", **release):
        return self.x.platform_support(release, machine)

    def test_supported_distributions(self):
        for release, family in (
            ({"ID": "debian", "VERSION_ID": "12"}, "apt"),
            ({"ID": "debian", "VERSION_ID": "13"}, "apt"),
            ({"ID": "ubuntu", "VERSION_ID": "22.04"}, "apt"),
            ({"ID": "ubuntu", "VERSION_ID": "24.04"}, "apt"),
            ({"ID": "linuxmint", "VERSION_ID": "22", "ID_LIKE": "ubuntu debian"}, "apt"),
            ({"ID": "rocky", "VERSION_ID": "9.5", "ID_LIKE": "rhel centos fedora"}, "dnf"),
            ({"ID": "almalinux", "VERSION_ID": "10.0"}, "dnf"),
            ({"ID": "rhel", "VERSION_ID": "9.4"}, "dnf"),
            ({"ID": "centos", "VERSION_ID": "9"}, "dnf"),
            ({"ID": "fedora", "VERSION_ID": "41"}, "dnf"),
        ):
            for machine in ("x86_64", "aarch64"):
                got = self.support(machine, **release)
                self.assertEqual((got["ok"], got["family"]), (True, family), (release, machine))

    def test_unsupported_distributions_and_architectures(self):
        for release in ({"ID": "debian", "VERSION_ID": "11"}, {"ID": "ubuntu", "VERSION_ID": "20.04"},
                        {"ID": "centos", "VERSION_ID": "7"}, {"ID": "rhel", "VERSION_ID": "8.10"},
                        {"ID": "alpine", "VERSION_ID": "3.20"}, {}):
            self.assertFalse(self.support(**release)["ok"], release)
        self.assertFalse(self.support("armv7l", ID="debian", VERSION_ID="12")["ok"])

    def test_systemd_version(self):
        self.assertEqual(self.x.systemd_version("systemd 252 (252.39-1~deb12u2)\n+PAM"), 252)
        self.assertEqual(self.x.systemd_version(""), 0)

    def test_bark_assets_cover_supported_architectures(self):
        self.assertEqual(set(self.x.BARK_ASSETS), {"x86_64", "aarch64"})
        for asset, digest in self.x.BARK_ASSETS.values():
            self.assertTrue(asset.startswith("bark-server_linux_"))
            self.assertRegex(digest, "^[0-9a-f]{64}$")

    def test_python_floor_and_side_by_side_install(self):
        x = self.x
        versions = {"/usr/bin/python3": (3, 9), "/usr/bin/python3.12": (3, 12)}
        installed = []
        def which(name):
            path = "/usr/bin/" + name
            return path if path == "/usr/bin/python3" or (name == "python3.12" and installed) else None
        with patch.object(x.shutil, "which", side_effect=which), \
                patch.object(x, "python_version", side_effect=versions.get), \
                patch.object(x, "run", side_effect=lambda argv, *a, **k: installed.append(argv) or ""):
            with self.assertRaises(x.InstallError):
                x.find_python("apt")
            self.assertEqual(x.find_python("dnf"), "/usr/bin/python3.12")
        self.assertEqual(installed, [["dnf", "-y", "install", "python3.12", "python3.12-pip"]])

    def test_firewall_is_untouched_when_no_tool_is_active(self):
        with patch.object(self.x.shutil, "which", return_value=None), patch.object(self.x, "quiet") as quiet:
            self.assertEqual(self.x.open_firewall([80, 20000]), [])
        quiet.assert_not_called()

    def test_firewall_rules_for_active_firewalld(self):
        calls = []
        def quiet(argv, timeout=60):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout="running")
        with patch.object(self.x.shutil, "which", side_effect=lambda n: "/usr/bin/" + n if n == "firewall-cmd" else None), \
                patch.object(self.x, "quiet", side_effect=quiet):
            self.assertEqual(self.x.open_firewall([80, 20000]), ["firewalld"])
        self.assertIn(["firewall-cmd", "--permanent", "--add-port=20000/tcp"], calls)
        self.assertEqual(calls[-1], ["firewall-cmd", "--reload"])


class VersionTests(unittest.TestCase):
    def test_version_file_and_manifest(self):
        import install_remote as x
        self.assertRegex(x.release_version(), r"^\d+\.\d+\.\d+$")
        self.assertEqual(x.release_version(), Path(__file__).with_name("VERSION").read_text().strip())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relay, agent = root / "opt/tg-bark-relay", root / "opt/tg-bark-console-agent"
            relay.mkdir(parents=True)
            agent.mkdir(parents=True)
            for name in x.RELAY_FILES:
                (relay / name).write_text(name)
            for name in x.AGENT_FILES:
                (agent / name).write_text(name)
            remap = lambda v: root / str(v).lstrip("/") if str(v).startswith("/opt/") else Path(v)
            with patch.object(x, "Path", side_effect=remap):
                x.write_manifests("7f4288f")
            manifest = json.loads((relay / "MANIFEST.json").read_text())
        self.assertEqual((manifest["release"], manifest["source"]), (x.release_version(), "7f4288f"))

    def test_malformed_version_is_ignored(self):
        import install_remote as x
        with tempfile.TemporaryDirectory() as temp, patch.object(x, "BASE", Path(temp)):
            self.assertIsNone(x.release_version())
            (Path(temp) / "VERSION").write_text("latest\n")
            self.assertIsNone(x.release_version())


class PortChoiceTests(unittest.TestCase):
    def setUp(self):
        import install_remote
        self.x = install_remote

    def test_random_port_range_and_exclusions(self):
        low, high = self.x.PORT_RANGE
        self.assertLess(high, 32768)
        for _ in range(200):
            self.assertTrue(low <= self.x.random_port() <= high)
        with patch.object(self.x.secrets, "randbelow", side_effect=[0, 0, 5]):
            self.assertEqual(self.x.random_port({low}), low + 5)

    def test_bark_port_priority(self):
        x = self.x
        with tempfile.TemporaryDirectory() as temp, patch.object(x, "UNIT", Path(temp)):
            self.assertEqual(x.choose_bark_port(24443, {"bark_port": 20001}, set()), 24443)
            self.assertEqual(x.choose_bark_port(None, {"bark_port": 20001}, set()), 20001)
            port = x.choose_bark_port(None, {}, {80})
            self.assertTrue(x.PORT_RANGE[0] <= port <= x.PORT_RANGE[1])
            # An installation made before ports were random keeps the port its unit already uses.
            (Path(temp) / "bark-server.service").write_text("ExecStart=/usr/local/bin/bark-server --addr :443 --data /x\n")
            self.assertEqual(x.choose_bark_port(None, {}, set()), 443)
            (Path(temp) / "bark-server.service").write_text("ExecStart=/usr/local/bin/bark-server --addr 0.0.0.0:8443 --data /x\n")
            self.assertEqual(x.choose_bark_port(None, {}, set()), 8443)
            for bad in (80, 0, 70000, True, "443"):
                with self.assertRaises(x.InstallError):
                    x.choose_bark_port(bad, {}, set())

class PortPreflightTests(unittest.TestCase):
 def test_proc_listeners_and_ipv6_optional(self):
  import install_remote as installer
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);(root/'tcp').write_text('header\n 0: 00000000:0050 00000000:0000 0A\n 1: 00000000:01BB 00000000:0000 01\n')
   with patch.object(installer,'Path',return_value=root):self.assertEqual(installer.listening_ports(),{80})
   (root/'tcp6').write_text('header\n 0: 0000:01BB 0000:0000 0A\n')
   with patch.object(installer,'Path',return_value=root):self.assertEqual(installer.listening_ports(),{80,443})
 def test_unreadable_ipv4_table_fails_closed(self):
  import install_remote as installer
  with tempfile.TemporaryDirectory() as temp,patch.object(installer,'Path',return_value=Path(temp)):
   with self.assertRaises(installer.InstallError) as result:installer.listening_ports()
   self.assertEqual(result.exception.code,'port_check_failed')

if __name__=='__main__':unittest.main()
