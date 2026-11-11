"""Installer simulation; no system mutations or network calls."""
import importlib.util,io,json,tempfile,unittest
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
 def simulate(self,host,bark_port=None):
  x=self.x;cfg={'host':host,'install_id':'a'*32,**({'bark_port':bark_port} if bark_port else {})}
  with tempfile.TemporaryDirectory(prefix='installer-test-') as directory:
   root=Path(directory)
   def path(v):
    p=Path(v)
    return root/str(p).lstrip('/') if p.is_absolute() and not str(p).startswith(str(root)) else p
   path('/etc').mkdir();path('/etc/os-release').write_text('ID=debian\nVERSION_ID="12"\n')
   path('/run/lock').mkdir(parents=True);path('/var/log').mkdir(parents=True)
   path('/proc/net').mkdir(parents=True);path('/proc/net/tcp').write_text('header\n');path('/proc/net/tcp6').write_text('header\n')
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
    x.main()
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
 def test_ipv4_bootstrap(self):self.simulate('93.184.216.34')
 def test_ipv6_bootstrap(self):self.simulate('2606:4700:4700::1111')
 def test_explicit_bark_port(self):self.simulate('93.184.216.34',bark_port=24443)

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
