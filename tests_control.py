"""Offline control tests. All data and mocked service changes remain in a tempdir."""
import asyncio, importlib.util, io, json, os, shutil, sqlite3, sys, tempfile, time, unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parent))
import control as c
import login_bridge as lb
spec=importlib.util.spec_from_file_location('test_relay_module',Path(__file__).parent/'bundle/relay.py')
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)

class ControlTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory(prefix='console-control-tests-')
  root=Path(self.temp.name);self.root=root
  self.patches=[]
  for key,value in {'ENV':root/'etc/relay.env','STATE':root/'state','HEALTH':root/'health.json','AGENT_STATE':root/'agent','LOCK':root/'run/control.lock'}.items():
   p=patch.object(c,key,value);p.start();self.patches.append(p)
  self.env={'TG_API_ID':'123456','TG_API_HASH':'0'*32,'BARK_URL':'https://8.8.8.8','BARK_KEY':'testkey123','TG_GROUP_ALL_MESSAGES':'{"-9":100}','BARK_SOUND':'tri_tone'}
  c.atomic_bytes(c.ENV,c.env_bytes(self.env))
  self.fake={'active':'inactive','substate':'dead','enabled':False,'pid':0,'restarts':0}
  for p in (patch.object(c,'service_info',lambda:dict(self.fake)),patch.object(c,'run_systemctl',return_value=SimpleNamespace(returncode=0,stdout='')),patch.object(c,'wait_healthy'),patch.object(c,'status',return_value={'ok':True,'marker':'safe'})):
   p.start();self.patches.append(p)
 def tearDown(self):
  for p in reversed(self.patches):p.stop()
  self.temp.cleanup()
 def ticket(self,expired=False):
  name='a'*32;directory=c.AGENT_STATE/'pending'/name;c.private_dir(directory)
  with sqlite3.connect(directory/'telegram.session') as db:
   db.execute('create table sessions (auth_key blob)');db.execute('insert into sessions values(?)',(b'new-auth-key',))
  c.atomic_bytes(directory/'credentials.json',json.dumps({'authorized':True,'created':time.time()-(1900 if expired else 0),'api_id':999999,'api_hash':'1'*32}).encode())
  return name,directory
 def test_env_roundtrip_and_secrets_hidden(self):
  self.assertEqual(c.read_env(),self.env)
  view=c.settings_view(c.read_env());self.assertNotIn('api_hash',view);self.assertNotIn('bark_key',view)
  self.assertTrue(view['api_hash_configured']);self.assertEqual(view['all_message_group_ids'],[-9])
  self.assertEqual(c.ENV.stat().st_mode&0o777,0o600)
 def test_public_urls(self):
  for u in ('http://8.8.8.8','https://127.0.0.1','https://169.254.169.254','https://10.0.0.1','https://[::1]','https://user:pass@8.8.8.8','https://8.8.8.8/key','https://8.8.8.8/?x=1'):
   with self.assertRaises(c.ControlError):c.public_url(u)
  self.assertEqual(c.public_url('https://8.8.8.8/'),'https://8.8.8.8')
 def test_validation_and_api_guard(self):
  for data in ({'api_id':1},{'api_hash':'2'*32},{'bark_key':'bad\nkey'},{'sound':'x;cmd'},{'private_enabled':'yes'},{'all_message_group_ids':[True]},{'all_message_group_ids':[1]},{'quiet_windows':[['25:00','01:00']]},{'quiet_windows':[['00:00','00:00']]},{'command':'reboot'}):
   with self.assertRaises(c.ControlError):c.validate_settings(data,self.env)
 def test_groups_preserve_cutoff_and_new_start(self):
  now=time.time();env=c.validate_settings({'all_message_group_ids':[-9,-10]},self.env);g=c.group_rules(env)
  self.assertEqual(g[-9],100);self.assertTrue(now-1<=g[-10]<=time.time())
  self.assertEqual(env['MONITOR_NOTIFY'],'1')
 def test_quiet_defaults_and_cross_midnight(self):
  for hhmm,want in [('00:00',True),('00:09',True),('00:10',False),('08:09',True),('08:10',False)]:
   self.assertEqual(c.quiet_now({},datetime.fromisoformat('2026-10-31T'+hhmm+':00+08:00')),want)
  env=c.validate_settings({'quiet_windows':[['23:30','01:00']]},self.env)
  for hhmm,want in [('23:29',False),('23:30',True),('00:59',True),('01:00',False)]:
   self.assertEqual(c.quiet_now(env,datetime.fromisoformat('2026-10-31T'+hhmm+':00+08:00')),want)
  self.assertFalse(c.quiet_now({'TG_QUIET_WINDOWS':'[]'}))
 def test_end_of_day_quiet_window_round_trip(self):
  env=c.validate_settings({'quiet_windows':[['00:00','24:00'],['23:30','24:00']]},self.env)
  self.assertEqual(c.settings_view(env)['quiet_windows'],[['00:00','24:00'],['23:30','24:00']])
  for hhmm in ('00:00','12:00','23:59'):
   self.assertTrue(c.quiet_now(env,datetime.fromisoformat('2026-10-31T'+hhmm+':00+08:00')))
  env=c.validate_settings({'quiet_windows':[['23:30','24:00']]},self.env)
  self.assertFalse(c.quiet_now(env,datetime.fromisoformat('2026-10-31T00:00:00+08:00')))
 def test_sound_name_validation_matches_form(self):
  for name in ('tri_tone','bell','custom-tone_2'):
   self.assertEqual(c.validate_settings({'sound':name},self.env)['BARK_SOUND'],name)
  for name in ('custom.caf','bell tone','x;cmd'):
   with self.assertRaises(c.ControlError):c.validate_settings({'sound':name},self.env)
 def test_save_inactive_does_not_start(self):
  c.save({'sound':'bell'});self.assertEqual(c.read_env()['BARK_SOUND'],'bell');c.run_systemctl.assert_not_called()
 def test_save_failure_restores_exact_env(self):
  self.fake['active']='active';old=c.ENV.read_bytes();c.wait_healthy.side_effect=c.ControlError('health_failed','test')
  with self.assertRaises(c.ControlError):c.save({'sound':'bell'})
  self.assertEqual(c.ENV.read_bytes(),old);self.assertEqual(c.run_systemctl.call_count,2)
 def test_ticket_guards(self):
  for value in ('../state','A'*32,None,'x'):
   with self.assertRaises(c.ControlError):c.valid_ticket(value)
  name,_=self.ticket(expired=True)
  with self.assertRaises(c.ControlError):c.valid_ticket(name)
 def test_activate_rollback_preserves_old_state(self):
  c.private_dir(c.STATE);(c.STATE/'sentinel').write_bytes(b'original')
  old=c.ENV.read_bytes();name,_=self.ticket();self.fake['active']='active'
  c.wait_healthy.side_effect=c.ControlError('health_failed','test')
  with patch.object(c.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=os.getuid(),pw_gid=os.getgid())):
   with self.assertRaises(c.ControlError):c.activate({'ticket':name,'settings':{}})
  self.assertEqual((c.STATE/'sentinel').read_bytes(),b'original');self.assertEqual(c.ENV.read_bytes(),old)
 def test_activate_consumes_ticket_and_new_state(self):
  c.private_dir(c.STATE);(c.STATE/'sentinel').write_bytes(b'original');name,directory=self.ticket()
  with patch.object(c.pwd,'getpwnam',return_value=SimpleNamespace(pw_uid=os.getuid(),pw_gid=os.getgid())):c.activate({'ticket':name,'settings':{}})
  self.assertFalse(directory.exists());self.assertFalse((c.STATE/'sentinel').exists());self.assertEqual(c.read_env()['TG_API_ID'],'999999')
  with sqlite3.connect(c.STATE/'outbox.sqlite3') as db:
   rows=dict(db.execute('select key,value from settings'));self.assertLess(abs(time.time()-json.loads(rows['relay_enabled_at'])),2)
  self.assertEqual((c.STATE/'telegram.session').stat().st_mode&0o777,0o600)
 def test_chats_read_only(self):
  c.private_dir(c.STATE)
  with sqlite3.connect(c.STATE/'telegram.session') as db:
   db.execute('create table entities(id integer,name text)');db.executemany('insert into entities values(?,?)',[(-9,'group'),(1,'person')])
  self.assertEqual(c.chats()['chats'],[{'id':-9,'name':'group'}])
 def test_exact_allowed_actions_and_lock(self):
  with self.assertRaises(c.ControlError):c.dispatch({'action':'shell','payload':'id'})
  with c.control_lock():
   with self.assertRaises(c.ControlError):
    with c.control_lock():pass
class RelayConfigTests(unittest.TestCase):
 def test_quiet_boundaries(self):
  with patch.object(r,'QUIET_WINDOWS',[[0,10],[480,490]]):
   for t,want in [('00:00',True),('00:09',True),('00:10',False),('08:09',True),('08:10',False)]:
    self.assertEqual(r.quiet(datetime.fromisoformat('2026-10-31T'+t+':00+08:00')),want)
  with patch.object(r,'QUIET_WINDOWS',[[1410,60]]):
   self.assertTrue(r.quiet(datetime.fromisoformat('2026-10-31T23:31:00+08:00')))
   self.assertTrue(r.quiet(datetime.fromisoformat('2026-11-01T00:30:00+08:00')))
   self.assertFalse(r.quiet(datetime.fromisoformat('2026-11-01T01:00:00+08:00')))
  with patch.object(r,'QUIET_WINDOWS',[]):self.assertEqual(r.seconds_until_quiet(),float('inf'))
 def test_future_quiet_deadline(self):
  class Clock(datetime):
   @classmethod
   def now(cls,tz=None):return cls(2026,10,31,7,59,50,tzinfo=c.TZ).astimezone(tz)
  with patch.object(r,'datetime',Clock),patch.object(r,'QUIET_WINDOWS',[[480,490]]):self.assertEqual(r.seconds_until_quiet(),10)
 def test_private_filter_both_stages(self):
  async def check():
   box=r.Box(':memory:');relay=r.Relay(None,box,{'private':False,'ignore_users':set()});relay.started_at=0;relay.own_id=1
   user=r.types.User(id=99,first_name='test')
   message=SimpleNamespace(id=1,date=datetime.now(c.TZ),chat_id=99,peer_id=r.types.PeerUser(99),chat=user,out=False,action=None,is_private=True,is_group=False)
   with patch.object(r,'quiet',return_value=False):
    await relay.accept(message);self.assertEqual(box.db.execute('select count(*) from outbox').fetchone()[0],0)
    with self.assertRaisesRegex(r.Suppress,'private_disabled'):await relay.build(message)
   box.close()
  asyncio.run(check())

class LoginTests(unittest.TestCase):
 def run_bridge(self,lines,need_password=False,connect_error=None):
  temp=tempfile.TemporaryDirectory(prefix='console-login-tests-');root=Path(temp.name);events=[];clients=[]
  class FakeClient:
   def __init__(self,path,*args,**kwargs):
    clients.append(self);self.disconnected=False
    with sqlite3.connect(path+'.session') as db:
     db.execute('create table sessions(auth_key blob)');db.execute('insert into sessions values(?)',(b'fake',))
   async def connect(self):
    if connect_error:raise connect_error
   async def disconnect(self):self.disconnected=True
   async def send_code_request(self,phone):return SimpleNamespace(phone_code_hash='dummy')
   async def sign_in(self,**kwargs):
    if 'code' in kwargs and need_password:raise lb.errors.SessionPasswordNeededError(request=None)
    if kwargs.get('password')=='wrong':raise lb.errors.PasswordHashInvalidError(request=None)
   async def __call__(self,request):return SimpleNamespace()
   async def get_dialogs(self,**kwargs):return []
  def emit(event,**fields):
   if event=='authorized':self.assertTrue(clients[-1].disconnected)
   events.append(dict(event=event,**fields))
  read_fd,write_fd=os.pipe()
  with os.fdopen(write_fd,'wb') as writer:writer.write(b''.join(json.dumps(line).encode()+b'\n' for line in lines))
  stream=os.fdopen(read_fd,'r')
  try:
   with patch.object(c,'ENV',root/'missing.env'),patch.object(c,'AGENT_STATE',root/'agent'),patch.object(c,'LOCK',root/'run/control.lock'),patch.object(lb,'TelegramClient',FakeClient),patch.object(lb,'emit',emit),patch.object(lb.sys,'stdin',stream),patch.object(lb.sys,'argv',['login_bridge.py']):
    asyncio.run(lb.main())
   return temp,root,events,clients
  finally:
   try:stream.close()
   except OSError:pass
 def test_code_and_2fa_no_secret_output(self):
  request={'api_id':123456,'api_hash':'2'*32,'phone':'+12345678901'}
  temp,root,events,clients=self.run_bridge([request,{'code':'12345'},{'password':'wrong'},{'password':'correct'}],True)
  try:
   self.assertEqual([x['event'] for x in events],['code_required','password_required','error','authorized'])
   self.assertTrue(events[2]['retryable']);ticket=events[-1]['ticket'];stage=root/'agent/pending'/ticket
   self.assertTrue(stage.is_dir());self.assertEqual((stage/'credentials.json').stat().st_mode&0o777,0o600)
   creds=json.loads((stage/'credentials.json').read_text());self.assertTrue(creds['authorized']);self.assertNotIn('password',creds);self.assertNotIn('code',creds)
   rendered=json.dumps(events);self.assertNotIn('correct',rendered);self.assertNotIn('12345',rendered);self.assertNotIn('2'*32,rendered)
  finally:temp.cleanup()
 def test_connection_failure_has_telegram_error_and_cleans_stage(self):
  temp,root,events,clients=self.run_bridge([{'api_id':123456,'api_hash':'2'*32,'phone':'+12345678901'}],connect_error=OSError('synthetic connection failure'))
  try:
   self.assertEqual(events[-1]['code'],'telegram_login_failed');self.assertFalse(events[-1]['retryable'])
   self.assertTrue(clients[0].disconnected);self.assertEqual(list((root/'agent/pending').iterdir()),[])
   self.assertNotIn('synthetic connection failure',json.dumps(events))
  finally:temp.cleanup()
 def test_eof_discards_unfinished_session(self):
  temp,root,events,clients=self.run_bridge([{'api_id':123456,'api_hash':'2'*32,'phone':'+12345678901'}])
  try:
   self.assertTrue(clients[0].disconnected);self.assertEqual(list((root/'agent/pending').iterdir()),[])
  finally:temp.cleanup()
class ReviewFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="console-review-tests-")
        root = Path(self.temp.name)
        self.patches = [patch.object(c, k, v) for k, v in {
            "ENV": root / "etc/relay.env", "STATE": root / "state",
            "HEALTH": root / "health.json", "AGENT_STATE": root / "agent"}.items()]
        for p in self.patches:
            p.start()
        self.env = {"TG_API_ID": "123456", "TG_API_HASH": "0" * 32,
                    "BARK_URL": "https://8.8.8.8", "BARK_KEY": "testkey123"}

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_monitor_toggle_and_quiet_mode(self):
        view = c.settings_view(self.env)
        self.assertTrue(view["monitor_enabled"])
        self.assertEqual(view["quiet_mode"], "drop")
        env = c.validate_settings({"monitor_enabled": False, "quiet_mode": "defer"}, self.env)
        self.assertEqual((env["MONITOR_NOTIFY"], env["TG_QUIET_MODE"]), ("0", "defer"))
        self.assertEqual(c.validate_settings({}, dict(self.env, MONITOR_NOTIFY="0"))["MONITOR_NOTIFY"], "0")
        for bad in ({"monitor_enabled": "yes"}, {"quiet_mode": "later"}):
            with self.assertRaises(c.ControlError):
                c.validate_settings(bad, self.env)

    def test_service_start_does_not_block(self):
        self.assertEqual(c.service_args("restart"), ("--no-block", "restart", c.UNIT))
        self.assertEqual(c.service_args("start"), ("--no-block", "start", c.UNIT))
        self.assertEqual(c.service_args("stop"), ("stop", c.UNIT))

    def test_wait_healthy_requires_new_process(self):
        c.HEALTH.write_text(json.dumps({"pid": 50, "rpc_status": "ok", "updated": time.time()}))
        info = {"active": "active", "pid": 50}
        with patch.object(c, "service_info", return_value=info), patch.object(c.time, "sleep"):
            c.wait_healthy(seconds=1)
            with self.assertRaises(c.ControlError):
                c.wait_healthy(seconds=0.2, previous_pid=50)

    def make_session(self, path, key):
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE sessions (auth_key BLOB)")
            db.execute("INSERT INTO sessions VALUES (?)", (key,))

    def test_retire_backup_logs_out_replaced_session(self):
        backup = Path(self.temp.name) / "backup"
        self.make_session(backup / "state/telegram.session", b"old-key")
        self.make_session(c.STATE / "telegram.session", b"new-key")
        with patch.object(c, "logout_session") as logout:
            c.retire_backup(backup, self.env)
        logout.assert_called_once_with(backup / "state/telegram.session", 123456, "0" * 32)
        self.assertFalse(backup.exists())

    def test_retire_backup_never_logs_out_live_session(self):
        backup = Path(self.temp.name) / "backup"
        self.make_session(backup / "state/telegram.session", b"same-key")
        self.make_session(c.STATE / "telegram.session", b"same-key")
        with patch.object(c, "logout_session") as logout:
            c.retire_backup(backup, self.env)
        logout.assert_not_called()
        self.assertFalse(backup.exists())

    def test_code_status_detects_drift(self):
        root = Path(self.temp.name)
        src, relay_dir, agent_dir = root / "src", root / "relay", root / "agent-code"
        (src / "bundle").mkdir(parents=True)
        relay_dir.mkdir()
        agent_dir.mkdir()
        names = {"relay": ("relay.py",), "agent": ("control.py",)}
        (src / "bundle/relay.py").write_text("v2")
        (src / "control.py").write_text("helper")
        (relay_dir / "relay.py").write_text("v2")
        (agent_dir / "control.py").write_text("helper")
        (relay_dir / "MANIFEST.json").write_text(json.dumps({"version": "abc123", "release": "1.1.0", "source": "7f4288f", "files": {}}))
        deployed = {"relay": (relay_dir, names["relay"], "bundle/"), "agent": (agent_dir, names["agent"], "")}
        with patch.object(c, "SOURCE_DIR", src), patch.object(c, "DEPLOYED", deployed):
            self.assertEqual(c.code_status(), {"release": "1.1.0", "source": "7f4288f", "version": "abc123", "checked": 2, "drift": [], "consistent": True})
            (relay_dir / "relay.py").write_text("v1")
            self.assertEqual(c.code_status()["drift"], ["relay/relay.py"])
        # Without a source checkout the manifest is the reference.
        digest = c.file_digest(relay_dir / "relay.py")
        (relay_dir / "MANIFEST.json").write_text(json.dumps({"version": "abc123", "release": "<script>", "source": "not-hex", "files": {"relay.py": digest}}))
        with patch.object(c, "SOURCE_DIR", root / "missing"), patch.object(c, "DEPLOYED", {"relay": deployed["relay"]}):
            status = c.code_status()
            self.assertTrue(status["consistent"])
            self.assertEqual((status["release"], status["source"]), (None, None))



class MultiAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="console-accounts-tests-")
        root = Path(self.temp.name)
        self.patches = [patch.object(c, k, v) for k, v in {
            "ENV": root / "etc/relay.env", "STATE": root / "state", "HEALTH": root / "run/health.json",
            "UNIT": "tg-bark-relay.service", "MONITOR_TIMER": "tg-bark-monitor.timer",
            "ACCOUNT": c.MAIN, "_MAIN_PATHS": None,
            "ACCOUNT_ENV_DIR": root / "etc/accounts", "ACCOUNT_STATE_ROOT": root / "accounts",
            "ACCOUNT_RUN_ROOT": root / "run/accounts", "MONITOR_STATE_ROOT": root / "monitor",
            "AGENT_STATE": root / "agent"}.items()]
        self.calls = []
        self.patches += [
            patch.object(c, "run_systemctl", side_effect=lambda *a, **k: self.calls.append(a) or SimpleNamespace(returncode=0, stdout="")),
            patch.object(c, "service_info", return_value={"active": "inactive", "substate": "dead", "enabled": False, "pid": 0, "restarts": 0}),
        ]
        for p in self.patches:
            p.start()
        self.main_env = {"TG_API_ID": "123456", "TG_API_HASH": "0" * 32, "BARK_URL": "https://8.8.8.8",
                         "BARK_KEY": "testkey123", "BARK_SOUND": "bell", "TG_QUIET_MODE": "defer"}
        c.atomic_bytes(c.ENV, c.env_bytes(self.main_env))

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def create(self, label="工作号"):
        return c.create_account({"label": label})

    def test_create_copies_bark_settings_and_isolates_paths(self):
        result = self.create()
        ident = result["account"]
        self.assertRegex(ident, r"^a[0-9a-f]{6}$")
        self.assertEqual([a["id"] for a in result["accounts"]], ["main", ident])
        env_file = c.ACCOUNT_ENV_DIR / (ident + ".env")
        c.select_account(ident)
        env = c.read_env()
        self.assertEqual(c.ENV, env_file)
        self.assertEqual((env["BARK_KEY"], env["BARK_SOUND"], env["TG_QUIET_MODE"]), ("testkey123", "bell", "defer"))
        self.assertEqual((env["TG_ACCOUNT_LABEL"], env["TG_API_HASH"], env["MONITOR_NOTIFY"]), ("工作号", "", "1"))
        self.assertEqual(env["TG_SESSION"], str(c.ACCOUNT_STATE_ROOT / ident / "telegram"))
        self.assertEqual(env["TG_HEALTH_PATH"], str(c.ACCOUNT_RUN_ROOT / ident / "health.json"))
        self.assertEqual((c.UNIT, c.MONITOR_TIMER), ("tg-bark-relay@%s.service" % ident, "tg-bark-monitor@%s.timer" % ident))

    def test_switching_back_restores_main_paths(self):
        main_paths = (c.ENV, c.STATE, c.HEALTH, c.UNIT, c.MONITOR_TIMER)
        ident = self.create()["account"]
        c.select_account(ident)
        c.select_account(c.MAIN)
        self.assertEqual((c.ENV, c.STATE, c.HEALTH, c.UNIT, c.MONITOR_TIMER), main_paths)
        self.assertEqual(c.read_env()["BARK_KEY"], "testkey123")

    def test_account_validation(self):
        for bad in ("../x", "A1", "", "x" * 17, 5):
            with self.assertRaises(c.ControlError):
                c.select_account(bad)
        with self.assertRaises(c.ControlError) as ctx:
            c.select_account("a000000")
        self.assertEqual(ctx.exception.code, "account_not_found")
        for bad in ({"label": ""}, {"label": "x" * 21}, {"label": 'a"b'}, {"label": "ok", "x": 1}):
            with self.assertRaises(c.ControlError):
                c.create_account(bad)

    def test_account_limit(self):
        for i in range(c.MAX_ACCOUNTS - 1):
            self.create("号%d" % i)
        with self.assertRaises(c.ControlError) as ctx:
            self.create("多余")
        self.assertEqual(ctx.exception.code, "account_limit")

    def test_dispatch_routes_requests_to_the_selected_account(self):
        ident = self.create()["account"]
        result = c.dispatch({"action": "status", "account": ident})
        self.assertEqual(result["account"], ident)
        self.assertEqual(result["settings"]["account_label"], "工作号")
        self.assertEqual(c.dispatch({"action": "status"})["account"], c.MAIN)

    def test_label_is_saved_per_account(self):
        ident = self.create()["account"]
        c.select_account(ident)
        c.atomic_bytes(c.ENV, c.env_bytes(c.validate_settings({"account_label": "生活号"}, c.read_env())))
        self.assertEqual(c.read_env()["TG_ACCOUNT_LABEL"], "生活号")
        c.select_account(c.MAIN)
        self.assertNotIn("TG_ACCOUNT_LABEL", c.read_env())

    def test_delete_stops_units_logs_out_and_removes_files(self):
        ident = self.create()["account"]
        c.select_account(ident)
        env = dict(c.read_env(), TG_API_ID="654321", TG_API_HASH="1" * 32)
        c.atomic_bytes(c.ENV, c.env_bytes(env))
        session = c.STATE / "telegram.session"
        session.parent.mkdir(parents=True)
        session.write_bytes(b"session")
        (c.MONITOR_STATE_ROOT / ident).mkdir(parents=True)
        c.select_account(c.MAIN)
        with patch.object(c, "logout_session") as logout:
            result = c.delete_account({"id": ident})
        logout.assert_called_once_with(session, 654321, "1" * 32)
        self.assertIn(("disable", "--now", "tg-bark-relay@%s.service" % ident), self.calls)
        self.assertIn(("disable", "--now", "tg-bark-monitor@%s.timer" % ident), self.calls)
        self.assertEqual([a["id"] for a in result["accounts"]], ["main"])
        self.assertFalse((c.ACCOUNT_ENV_DIR / (ident + ".env")).exists())
        self.assertFalse((c.ACCOUNT_STATE_ROOT / ident).exists())
        self.assertFalse((c.MONITOR_STATE_ROOT / ident).exists())
        self.assertEqual(c.read_env()["BARK_KEY"], "testkey123")

    def test_main_account_cannot_be_deleted(self):
        with self.assertRaises(c.ControlError) as ctx:
            c.delete_account({"id": "main"})
        self.assertEqual(ctx.exception.code, "account_protected")


if __name__=='__main__':unittest.main(verbosity=2)
