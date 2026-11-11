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
 def simulate(self,host):
  x=self.x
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
    return ''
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
   with patch.object(x,'Path',side_effect=path),patch.object(x,'run',side_effect=run),patch.object(x,'download',side_effect=download),patch.object(x,'account'),patch.object(x.platform,'machine',return_value='x86_64'),patch.object(x.os,'geteuid',return_value=0),patch.object(x.os,'chown'),patch.object(x.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=999,pw_gid=999)),patch.object(x.urllib.request,'urlopen',return_value=Health()),patch('builtins.open',side_effect=mapped_open),patch('sys.stdin',io.StringIO(json.dumps({'host':host,'install_id':'a'*32}))),patch('sys.stdout',stdout):
    x.main()
   events=[json.loads(l) for l in stdout.getvalue().splitlines()]
   self.assertEqual(events[-1]['event'],'complete')
   env=path('/etc/tg-bark-relay/relay.env').read_text()
   self.assertIn('TG_API_ID=0',env);self.assertIn('MONITOR_NOTIFY=1',env);self.assertIn('TG_QUIET_MODE=drop',env)
   self.assertIn('TG_USE_IPV6='+('1' if ':' in host else '0'),env)
   self.assertIn('StandardOutput=null',path('/etc/systemd/system/bark-server.service').read_text())
   self.assertFalse(any('tg-bark-relay.service' in c and 'enable' in c for c in calls))
   self.assertEqual(path('/etc/tg-bark-relay/relay.env').stat().st_mode&0o777,0o600)
   self.assertEqual(json.loads(x.STATE.read_text())['phase'],'ready')
   environment_steps=[kw for cmd,kw in call_options if ('-m' in cmd and 'venv' in cmd) or cmd[0].endswith('/bin/pip')]
   self.assertEqual(len(environment_steps),2)
   self.assertTrue(all(kw.get('umask')==0o022 for kw in environment_steps))
   self.assertEqual(path('/opt/tg-bark-relay/venv').stat().st_mode&0o777,0o755)
 def test_ipv4_bootstrap(self):self.simulate('93.184.216.34')
 def test_ipv6_bootstrap(self):self.simulate('2606:4700:4700::1111')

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
