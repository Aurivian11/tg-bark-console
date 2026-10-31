"""Offline tests; never invoke installation on the host."""
import contextlib, hashlib, io, json, os, tempfile, unittest
from pathlib import Path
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
   root=Path(temp);(root/'deploy').mkdir();(root/'deploy/nginx.conf').write_text('listen 9443 ssl http2;\nproxy_request_buffering off;')
   with patch.object(m,'DEST',root):text=m.nginx_text(9444)
   self.assertIn('listen 9444 ssl http2;',text);self.assertIn('listen [::]:9444 ssl http2;',text);self.assertIn('proxy_request_buffering off;',text)
if __name__=='__main__':unittest.main(verbosity=2)
