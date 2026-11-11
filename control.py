"""Fixed root-side operations for the private Telegram/Bark console."""
import contextlib, fcntl, hashlib, ipaddress, secrets, json, math, os, pwd, re, shlex, shutil, socket, sqlite3, stat, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
ENV = Path('/etc/tg-bark-relay/relay.env')
STATE = Path('/var/lib/tg-bark-relay')
HEALTH = Path('/run/tg-bark-relay/health.json')
AGENT_STATE = Path('/var/lib/tg-bark-console-agent')
LOCK = Path('/run/tg-bark-console-agent/control.lock')
UNIT = 'tg-bark-relay.service'
TZ = ZoneInfo('Asia/Shanghai')
DEFAULT_WINDOWS = [[0,10],[480,490]]
MAX_INPUT = 32768
# Multi-account: the original account ("main") keeps its legacy paths and units; every
# additional account runs as tg-bark-relay@<id>.service with its own env, state and health.
MAIN = 'main'
ACCOUNT_RE = re.compile(r'[a-z0-9]{1,16}')
ACCOUNT_ENV_DIR = Path('/etc/tg-bark-relay/accounts')
ACCOUNT_STATE_ROOT = Path('/var/lib/tg-bark-relay-accounts')
ACCOUNT_RUN_ROOT = Path('/run/tg-bark-relay-accounts')
MONITOR_STATE_ROOT = Path('/var/lib/tg-bark-monitor')
MONITOR_TIMER = 'tg-bark-monitor.timer'
MAX_ACCOUNTS = 8
ACCOUNT = MAIN
_MAIN_PATHS = None
class ControlError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)
def fail(code, message):
    raise ControlError(code, message)
def private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or not path.is_dir(): fail('unsafe_path','服务器目录不符合安全要求。')
    path.chmod(0o700)
def atomic_bytes(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'-',dir=str(path.parent))
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
def read_env():
    if not ENV.exists():return {}
    result={}
    for line in ENV.read_text().splitlines():
        line=line.strip()
        if not line or line.startswith('#') or '=' not in line:continue
        key,value=line.split('=',1)
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*',key):continue
        if value.startswith(('"',"'")):
            try:
                pieces=shlex.split(value,comments=False,posix=True)
                if len(pieces)!=1:fail('config_invalid','服务器配置格式不正确。')
                value=pieces[0]
            except ValueError:fail('config_invalid','服务器配置格式不正确。')
        result[key]=value
    return result
def env_bytes(values):
    lines=[]
    for key,value in values.items():
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*',key):fail('config_invalid','配置字段不合法。')
        value=str(value)
        if any(x in value for x in ('\n','\r','\0')):fail('config_invalid','配置值不能包含换行。')
        value=value.replace('\\','\\\\').replace('"','\\"')
        lines.append(key+'="'+value+'"')
    return ('\n'.join(lines)+'\n').encode()
def valid_account(value):
    if value is None:return MAIN
    if not isinstance(value,str) or not ACCOUNT_RE.fullmatch(value):fail('account_invalid','账号标识不正确。')
    return value
def account_env_path(account):return ACCOUNT_ENV_DIR/(account+'.env')
def account_exists(account):
    path=account_env_path(account)
    return account==MAIN or (path.is_file() and not path.is_symlink())
def select_account(account,must_exist=True):
    """control.py serves one request per process, so the selected account's paths are module state."""
    global ACCOUNT,ENV,STATE,HEALTH,UNIT,MONITOR_TIMER,_MAIN_PATHS
    account=valid_account(account)
    if ACCOUNT==MAIN:_MAIN_PATHS=(ENV,STATE,HEALTH,UNIT,MONITOR_TIMER)
    if account==MAIN:
        if _MAIN_PATHS:ENV,STATE,HEALTH,UNIT,MONITOR_TIMER=_MAIN_PATHS
    else:
        if must_exist and not account_exists(account):fail('account_not_found','账号不存在或已被删除。')
        ENV=account_env_path(account);STATE=ACCOUNT_STATE_ROOT/account;HEALTH=ACCOUNT_RUN_ROOT/account/'health.json'
        UNIT='tg-bark-relay@'+account+'.service';MONITOR_TIMER='tg-bark-monitor@'+account+'.timer'
    ACCOUNT=account
    return account
def run_systemctl(*args,timeout=45):
    try:return subprocess.run(['systemctl',*args],capture_output=True,text=True,timeout=timeout)
    except (OSError,subprocess.TimeoutExpired):fail('service_timeout','服务操作超时，请查看状态后重试。')
def service_info():
    p=run_systemctl('show',UNIT,'--property=ActiveState,SubState,MainPID,NRestarts,UnitFileState',timeout=10)
    d=dict(line.split('=',1) for line in p.stdout.splitlines() if '=' in line)
    return {'active':d.get('ActiveState','inactive'),'substate':d.get('SubState','unknown'),'enabled':d.get('UnitFileState')=='enabled','pid':int(d.get('MainPID','0') or 0),'restarts':int(d.get('NRestarts','0') or 0)}
def windows_of(env):
    try:
        windows=json.loads(env.get('TG_QUIET_WINDOWS',json.dumps(DEFAULT_WINDOWS)))
        if not isinstance(windows,list) or len(windows)>8:raise ValueError()
        result=[]
        for pair in windows:
            if not isinstance(pair,list) or len(pair)!=2:raise ValueError()
            a,b=pair
            if type(a) is not int or type(b) is not int or not 0<=a<1440 or not 0<=b<=1440 or a==b:raise ValueError()
            result.append([a,b])
        return result
    except (ValueError,TypeError):fail('quiet_invalid','免打扰时段配置不正确。')
def hhmm(value):return f'{value//60:02d}:{value%60:02d}'
def parse_clock(value,allow_end=False):
    if not isinstance(value,str) or not re.fullmatch(r'\d{2}:\d{2}',value):fail('quiet_invalid','免打扰时间请使用 HH:mm。')
    h,m=map(int,value.split(':'))
    if allow_end and h==24 and m==0:return 1440
    if h>23 or m>59:fail('quiet_invalid','免打扰时间超出范围。')
    return h*60+m
def quiet_now(env,now=None):
    now=(now or datetime.now(TZ)).astimezone(TZ);minute=now.hour*60+now.minute
    return any(a<=minute<b if a<b else minute>=a or minute<b for a,b in windows_of(env))
def group_rules(env):
    try:
        data=json.loads(env.get('TG_GROUP_ALL_MESSAGES','{}'))
        if not isinstance(data,dict):raise ValueError()
        out={}
        for cid,since in data.items():
            ident,value=int(cid),float(since)
            if ident>=0 or not math.isfinite(value) or value<0:raise ValueError()
            out[ident]=value
        return out
    except (ValueError,TypeError):fail('group_invalid','群提醒配置格式不正确。')
def public_url(value):
    if not isinstance(value,str) or len(value)>512 or any(c.isspace() for c in value):fail('bark_url_invalid','请填写有效的 HTTPS Bark 服务器地址。')
    try:
        u=urllib.parse.urlsplit(value)
        if u.scheme!='https' or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/'):raise ValueError()
        port=u.port or 443
        if not 1<=port<=65535:raise ValueError()
        try:addresses=[ipaddress.ip_address(u.hostname)]
        except ValueError:
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}',u.hostname):raise ValueError()
            addresses=[ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(u.hostname,port,type=socket.SOCK_STREAM)]
        if not addresses or any(not x.is_global for x in addresses):raise ValueError()
    except (ValueError,OSError):fail('bark_url_invalid','Bark 地址必须是可解析的公网 HTTPS 地址，不能含推送 Key 或路径。')
    return urllib.parse.urlunsplit(('https',u.netloc,'','',''))
def quiet_mode_of(env):
    mode=env.get('TG_QUIET_MODE','drop')
    return mode if mode in ('drop','defer') else 'drop'
def monitor_enabled(env):return env.get('MONITOR_NOTIFY','1')=='1'
def label_of(value):
    if not isinstance(value,str) or len(value.strip())>20 or any(ch in value for ch in '\r\n\0"\\'):fail('label_invalid','账号名称最多 20 个字，不能包含引号、反斜杠或换行。')
    return value.strip()
def settings_view(env):
    return {'api_id':int(env.get('TG_API_ID','0') or 0),'api_hash_configured':bool(env.get('TG_API_HASH')),'bark_url':env.get('BARK_URL',''),'bark_key_configured':bool(env.get('BARK_KEY')),'sound':env.get('BARK_SOUND','tri_tone'),'channels_enabled':env.get('TG_CHANNELS','1')!='0','private_enabled':env.get('TG_PRIVATE','1')!='0','quiet_windows':[[hhmm(a),hhmm(b)] for a,b in windows_of(env)],'all_message_group_ids':sorted(group_rules(env)),'quiet_mode':quiet_mode_of(env),'monitor_enabled':monitor_enabled(env),'account_label':env.get('TG_ACCOUNT_LABEL','')}
def session_configured():
    path=STATE/'telegram.session'
    if not path.is_file():return False
    try:
        with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=1) as db:return bool(db.execute('SELECT 1 FROM sessions WHERE length(auth_key)>0 LIMIT 1').fetchone())
    except sqlite3.Error:return False
SOURCE_DIR=Path('/opt/tg-bark-console')
DEPLOYED={'relay':(Path('/opt/tg-bark-relay'),('relay.py','daemon.py','health.py','monitor.py'),'bundle/'),
          'agent':(Path('/opt/tg-bark-console-agent'),('control.py','login_bridge.py'),'')}
def file_digest(path):
    try:return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:return None
def code_status():
    """Compare deployed copies with the console source (or the install manifest when there is none)."""
    drift=[];version=None;checked=0;release=None;source=None
    for label,(directory,names,prefix) in DEPLOYED.items():
        try:manifest=json.loads((directory/'MANIFEST.json').read_text())
        except (OSError,ValueError):manifest={}
        if not isinstance(manifest,dict):manifest={}
        version=version or (manifest.get('version') if isinstance(manifest.get('version'),str) else None)
        if release is None and isinstance(manifest.get('release'),str) and re.fullmatch(r'\d+\.\d+\.\d+',manifest['release']):release=manifest['release']
        if source is None and isinstance(manifest.get('source'),str) and re.fullmatch(r'[0-9a-f]{7,40}',manifest['source']):source=manifest['source']
        expected=manifest.get('files') if isinstance(manifest.get('files'),dict) else {}
        for name in names:
            reference=file_digest(SOURCE_DIR/(prefix+name)) or expected.get(name)
            if not reference:continue
            checked+=1
            if file_digest(directory/name)!=reference:drift.append(label+'/'+name)
    return {'release':release,'source':source,'version':version,'checked':checked,'drift':drift,'consistent':checked>0 and not drift}
def status():
    env=read_env();service=service_info();health={}
    try:
        raw=json.loads(HEALTH.read_text())
        if raw.get('pid')==service['pid'] and service['pid']>0:
            keys=('updated','uptime','rpc_status','rpc_failures','worker_alive','queue_pending','dead_total','delivery_failed','last_delivery_success_at','queue_oldest_ready_age')
            health={k:raw.get(k) for k in keys};health['age_seconds']=max(0,round(time.time()-raw.get('updated',0),1))
    except (OSError,ValueError,TypeError):pass
    return {'ok':True,'service':service,'health':health,'settings':settings_view(env),'telegram_configured':session_configured(),'monitor_notifications_enabled':monitor_enabled(env),'deployment':code_status(),'account':ACCOUNT}
def chats():
    path=STATE/'telegram.session'
    if not path.exists():return {'ok':True,'chats':[]}
    try:
        with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=2) as db:rows=db.execute('SELECT id,name FROM entities WHERE id<0 AND name IS NOT NULL ORDER BY name LIMIT 1000').fetchall()
        return {'ok':True,'chats':[{'id':int(cid),'name':str(name)[:200]} for cid,name in rows]}
    except sqlite3.Error:fail('chats_unavailable','暂时无法读取聊天列表，请稍后重试。')
def validate_settings(payload,env):
    if not isinstance(payload,dict):fail('settings_invalid','配置必须是对象。')
    allowed={'api_id','api_hash','bark_url','bark_key','sound','channels_enabled','private_enabled','quiet_windows','all_message_group_ids','quiet_mode','monitor_enabled','account_label'}
    if set(payload)-allowed:fail('settings_invalid','配置含不支持的字段。')
    if 'account_label' in payload:values_label=label_of(payload['account_label'])
    values=dict(env)
    if payload.get('api_id') not in (None,''):
        try:ident=int(payload['api_id'])
        except (ValueError,TypeError):fail('api_invalid','API ID 必须是正整数。')
        if ident!=int(values.get('TG_API_ID','0') or 0):fail('login_required','更改 Telegram API 凭据需要先完成登录验证。')
    if payload.get('api_hash') not in (None,'') and payload['api_hash']!=values.get('TG_API_HASH'):fail('login_required','更改 Telegram API 凭据需要先完成登录验证。')
    if 'bark_url' in payload:values['BARK_URL']=public_url(payload['bark_url'])
    elif values.get('BARK_URL'):public_url(values['BARK_URL'])
    if payload.get('bark_key') not in (None,''):
        key=payload['bark_key']
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{6,128}',key):fail('bark_key_invalid','Bark Key 格式不正确。')
        values['BARK_KEY']=key
    if 'sound' in payload:
        sound=payload['sound']
        if not isinstance(sound,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',sound):fail('sound_invalid','铃声名称只允许字母、数字、横线和下划线。')
        values['BARK_SOUND']=sound
    for field,name in [('channels_enabled','TG_CHANNELS'),('private_enabled','TG_PRIVATE'),('monitor_enabled','MONITOR_NOTIFY')]:
        if field in payload:
            if type(payload[field]) is not bool:fail('settings_invalid','提醒开关必须是布尔值。')
            values[name]='1' if payload[field] else '0'
    if 'quiet_windows' in payload:
        windows=payload['quiet_windows']
        if not isinstance(windows,list) or len(windows)>8:fail('quiet_invalid','最多配置 8 段免打扰时间。')
        result=[]
        for pair in windows:
            if not isinstance(pair,list) or len(pair)!=2:fail('quiet_invalid','每个免打扰时段需要开始和结束时间。')
            a,b=parse_clock(pair[0]),parse_clock(pair[1],True)
            if a==b:fail('quiet_invalid','开始和结束时间不能相同。')
            result.append([a,b])
        values['TG_QUIET_WINDOWS']=json.dumps(result,separators=(',',':'))
    if 'account_label' in payload:values['TG_ACCOUNT_LABEL']=values_label
    if 'quiet_mode' in payload:
        if payload['quiet_mode'] not in ('drop','defer'):fail('quiet_invalid','安静时段处理方式只能是跳过或补发。')
        values['TG_QUIET_MODE']=payload['quiet_mode']
    if 'all_message_group_ids' in payload:
        ids=payload['all_message_group_ids']
        if not isinstance(ids,list) or len(ids)>200:fail('group_invalid','最多选择 200 个群。')
        old=group_rules(env);result={};now=int(time.time())
        for value in ids:
            if type(value) is not int or not -9007199254740991<=value<0:fail('group_invalid','群 ID 必须是负整数。')
            result[str(value)]=old.get(value,now)
        values['TG_GROUP_ALL_MESSAGES']=json.dumps(result,separators=(',',':'))
    values.setdefault('MONITOR_NOTIFY','1')
    values.update(TG_SESSION=str(STATE/'telegram'),OUTBOX_PATH=str(STATE/'outbox.sqlite3'),TG_HEALTH_PATH=str(HEALTH),PYTHONDONTWRITEBYTECODE='1',PYTHONUNBUFFERED='1')
    windows_of(values)
    return values
def require_ready(env):
    if not env.get('BARK_URL') or not env.get('BARK_KEY'):fail('bark_missing','请先填写 Bark 服务器地址和 Key。')
    if not re.fullmatch(r'\d{1,10}',env.get('TG_API_ID','')) or int(env['TG_API_ID'])<=0 or not re.fullmatch(r'[0-9a-fA-F]{32}',env.get('TG_API_HASH','')):fail('telegram_missing','请先完成 Telegram 登录。')
# Telegram start-up can take ~100s on a slow network (TimeoutStartSec=120).
HEALTH_WAIT=150
def wait_healthy(seconds=HEALTH_WAIT,previous_pid=0):
    start=time.monotonic();end=start+seconds
    while time.monotonic()<end:
        s=service_info()
        try:h=json.loads(HEALTH.read_text())
        except (OSError,ValueError):h={}
        if s['active']=='active' and s['pid']>0 and s['pid']!=previous_pid and h.get('pid')==s['pid'] and h.get('rpc_status')=='ok' and time.time()-h.get('updated',0)<45:return
        if s['active']=='failed' and time.monotonic()-start>3:break
        time.sleep(.4)
    fail('health_failed','新配置未通过 Telegram 连接检查，已尝试恢复原配置。')
def service_args(operation):
    # start/restart of a Type=notify unit would block until READY; wait_healthy() does the waiting.
    return ('--no-block',operation,UNIT) if operation in ('start','restart') else (operation,UNIT)
def checked_service(operation):
    if run_systemctl(*service_args(operation)).returncode!=0:fail('service_failed','通知服务操作失败，请查看当前状态。')
def restore_env(raw):
    if raw is None:ENV.unlink(missing_ok=True)
    else:atomic_bytes(ENV,raw)
def save(payload):
    old=ENV.read_bytes() if ENV.exists() else None
    env=validate_settings(payload,read_env());was_active=service_info()['active']=='active'
    if was_active:require_ready(env)
    previous=service_info()['pid'] if was_active else 0
    atomic_bytes(ENV,env_bytes(env))
    try:
        if was_active:checked_service('restart');wait_healthy(previous_pid=previous)
    except Exception:
        restore_env(old)
        if was_active:run_systemctl(*service_args('restart'))
        raise
    return {'ok':True,'status':status()}
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):return None
def send_test():
    env=read_env();url=public_url(env.get('BARK_URL',''));key=env.get('BARK_KEY','')
    if not key:fail('bark_missing','请先保存 Bark Key。')
    if quiet_now(env):return {'ok':True,'accepted':False,'skipped':'quiet_hours'}
    label=env.get('TG_ACCOUNT_LABEL','')
    body={'device_key':key,'title':('【'+label+'】' if label else '')+'通知配置测试','body':'网页配置测试 · '+datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S'),'sound':env.get('BARK_SOUND','tri_tone'),'level':'active','group':'tg-bark-test','url':'tg://chats'}
    req=urllib.request.Request(url+'/push',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'},method='POST')
    try:
        opener=urllib.request.build_opener(NoRedirect,urllib.request.ProxyHandler({}))
        with opener.open(req,timeout=12) as response:raw=response.read(65537)
        if len(raw)>65536 or json.loads(raw).get('code')!=200:raise ValueError()
    except (OSError,ValueError,urllib.error.URLError):fail('push_failed','Bark 未接受测试推送，请检查服务器地址和 Key。')
    return {'ok':True,'accepted':True}
def service(payload):
    operation=payload.get('operation') if isinstance(payload,dict) else None
    if operation not in ('start','stop','restart'):fail('operation_invalid','只允许启动、停止或重启通知服务。')
    if operation in ('start','restart'):
        require_ready(read_env())
        if not session_configured():fail('telegram_missing','请先完成 Telegram 登录。')
    previous=service_info()['pid'] if operation=='restart' else 0
    checked_service(operation)
    if operation!='stop':wait_healthy(previous_pid=previous)
    return {'ok':True,'status':status()}
def valid_ticket(ticket):
    if not isinstance(ticket,str) or not re.fullmatch(r'[0-9a-f]{32}',ticket):fail('ticket_invalid','登录凭证无效，请重新登录。')
    directory=AGENT_STATE/'pending'/ticket
    try:
        info=directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077:raise ValueError()
        cp=directory/'credentials.json';sp=directory/'telegram.session'
        if cp.is_symlink() or sp.is_symlink():raise ValueError()
        creds=json.loads(cp.read_text())
        if creds.get('authorized') is not True or time.time()-float(creds['created'])>1800 or float(creds['created'])>time.time()+5:raise ValueError()
        if not sp.is_file() or not re.fullmatch(r'[0-9a-fA-F]{32}',str(creds['api_hash'])) or not 0<int(creds['api_id'])<2**31:raise ValueError()
        with sqlite3.connect('file:'+str(sp)+'?mode=ro',uri=True) as db:
            if db.execute('pragma quick_check').fetchone()[0]!='ok' or not db.execute('select 1 from sessions where length(auth_key)>0').fetchone():raise ValueError()
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):fail('ticket_invalid','登录凭证已过期或无效，请重新登录。')
    return directory,creds
def activate(payload):
    if not isinstance(payload,dict):fail('request_invalid','请求格式不正确。')
    directory,creds=valid_ticket(payload.get('ticket'))
    before_env=ENV.read_bytes() if ENV.exists() else None;before=service_info();old_env=read_env()
    fresh=dict(old_env,TG_API_ID=str(creds['api_id']),TG_API_HASH=creds['api_hash'],TG_GROUP_ALL_MESSAGES='{}')
    chosen=payload.get('settings',{})
    if not isinstance(chosen,dict):fail('settings_invalid','配置必须是对象。')
    if 'all_message_group_ids' not in chosen:chosen=dict(chosen,all_message_group_ids=sorted(group_rules(old_env)))
    fresh=validate_settings(chosen,fresh);require_ready(fresh)
    private_dir(AGENT_STATE/'backups')
    backup=Path(tempfile.mkdtemp(prefix='activation-',dir=str(AGENT_STATE/'backups')));backup.chmod(0o700)
    if before_env is not None:atomic_bytes(backup/'relay.env',before_env)
    user=pwd.getpwnam('tg-bark');state_moved=False;new_state=False
    try:
        checked_service('stop')
        if STATE.exists():
            if STATE.is_symlink():fail('unsafe_path','通知数据目录不符合安全要求。')
            os.replace(STATE,backup/'state');state_moved=True
        if ACCOUNT!=MAIN:ACCOUNT_STATE_ROOT.mkdir(mode=0o755,parents=True,exist_ok=True);ACCOUNT_STATE_ROOT.chmod(0o755)
        STATE.mkdir(mode=0o700,parents=True);new_state=True;os.chown(STATE,user.pw_uid,user.pw_gid)
        dst=STATE/'telegram.session';shutil.copy2(directory/'telegram.session',dst);dst.chmod(0o600);os.chown(dst,user.pw_uid,user.pw_gid)
        outbox=STATE/'outbox.sqlite3'
        with sqlite3.connect(outbox) as db:
            db.execute('CREATE TABLE settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            for name in ('relay_enabled_at','channels_enabled_at'):db.execute('INSERT INTO settings(key,value) VALUES(?,?)',(name,json.dumps(time.time())))
        outbox.chmod(0o600);os.chown(outbox,user.pw_uid,user.pw_gid)
        atomic_bytes(ENV,env_bytes(fresh));checked_service('start');wait_healthy()
    except Exception:
        run_systemctl('stop',UNIT)
        if new_state and STATE.exists():shutil.rmtree(STATE)
        if state_moved:os.replace(backup/'state',STATE)
        restore_env(before_env)
        if before['active']=='active':run_systemctl(*service_args('start'))
        raise
    run_systemctl('enable',UNIT,timeout=10)
    run_systemctl('enable','--now',MONITOR_TIMER,timeout=10)
    shutil.rmtree(directory)
    retire_backup(backup,old_env)
    return {'ok':True,'status':status()}
def session_auth_key(path):
    try:
        with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True,timeout=2) as db:
            row=db.execute('SELECT auth_key FROM sessions WHERE length(auth_key)>0 LIMIT 1').fetchone()
            return bytes(row[0]) if row else None
    except sqlite3.Error:return None
LOGOUT_SCRIPT='''import asyncio,json,sys
from telethon import TelegramClient
async def main():
    d=json.loads(sys.stdin.readline())
    c=TelegramClient(d['session'],int(d['api_id']),d['api_hash'],receive_updates=False)
    await asyncio.wait_for(c.connect(),15)
    try:
        if await c.is_user_authorized():await asyncio.wait_for(c.log_out(),15)
    finally:
        if c.is_connected():await c.disconnect()
asyncio.run(main())
'''
def logout_session(session_file,api_id,api_hash):
    """Best effort: revoke a replaced Telegram authorization so its key is useless."""
    data=json.dumps({'session':str(session_file)[:-len('.session')],'api_id':api_id,'api_hash':api_hash})
    try:subprocess.run([sys.executable,'-I','-B','-c',LOGOUT_SCRIPT],input=data+'\n',capture_output=True,text=True,timeout=45,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8'})
    except (OSError,subprocess.TimeoutExpired):pass
def retire_backup(backup,old_env):
    """After a successful activation the rollback copy is dead weight holding live secrets."""
    try:
        old=backup/'state'/'telegram.session'
        current=STATE/'telegram.session'
        key=session_auth_key(old) if old.is_file() and not old.is_symlink() else None
        api_id=str(old_env.get('TG_API_ID',''));api_hash=old_env.get('TG_API_HASH','')
        if key and key!=session_auth_key(current) and re.fullmatch(r'\d{1,10}',api_id) and re.fullmatch(r'[0-9a-fA-F]{32}',api_hash):
            logout_session(old,int(api_id),api_hash)
    finally:
        shutil.rmtree(backup,ignore_errors=True)
def account_ids():
    ids=[MAIN]
    if ACCOUNT_ENV_DIR.is_dir():
        ids+=sorted(p.stem for p in ACCOUNT_ENV_DIR.glob('*.env') if ACCOUNT_RE.fullmatch(p.stem) and p.stem!=MAIN and p.is_file() and not p.is_symlink())
    return ids
def list_accounts():
    out=[]
    for ident in account_ids():
        select_account(ident);env=read_env();svc=service_info()
        out.append({'id':ident,'label':env.get('TG_ACCOUNT_LABEL',''),'active':svc['active'],'telegram_configured':session_configured(),'monitor_enabled':monitor_enabled(env)})
    select_account(MAIN)
    return out
def create_account(payload):
    if not isinstance(payload,dict) or set(payload)!={'label'}:fail('request_invalid','请求格式不正确。')
    label=label_of(payload['label'])
    if not label:fail('label_invalid','请填写账号名称。')
    if len(account_ids())>=MAX_ACCOUNTS:fail('account_limit','最多只能添加 '+str(MAX_ACCOUNTS)+' 个账号。')
    select_account(MAIN);main_env=read_env()
    ident=next((x for x in ('a'+secrets.token_hex(3) for _ in range(50)) if not account_exists(x)),None)
    if ident is None:fail('account_limit','暂时无法创建账号，请重试。')
    # Same phone by default: reuse the main account's Bark and quiet-hour settings.
    base={k:main_env[k] for k in ('BARK_URL','BARK_KEY','BARK_SOUND','TG_QUIET_WINDOWS','TG_QUIET_MODE','TG_USE_IPV6') if main_env.get(k)}
    base.update(TG_API_ID='0',TG_API_HASH='',TG_PRIVATE='1',TG_CHANNELS='1',TG_GROUP_ALL_MESSAGES='{}',MONITOR_NOTIFY='1')
    ACCOUNT_ENV_DIR.mkdir(mode=0o700,parents=True,exist_ok=True);ACCOUNT_ENV_DIR.chmod(0o700)
    ACCOUNT_STATE_ROOT.mkdir(mode=0o755,parents=True,exist_ok=True);ACCOUNT_STATE_ROOT.chmod(0o755)
    select_account(ident,must_exist=False)
    atomic_bytes(ENV,env_bytes(validate_settings({'account_label':label},base)))
    return {'ok':True,'account':ident,'accounts':list_accounts()}
def delete_account(payload):
    if not isinstance(payload,dict) or set(payload)!={'id'}:fail('request_invalid','请求格式不正确。')
    ident=valid_account(payload['id'])
    if ident==MAIN:fail('account_protected','原始账号不能删除。')
    select_account(ident);env=read_env()
    run_systemctl('disable','--now',MONITOR_TIMER,timeout=30)
    if run_systemctl('disable','--now',UNIT,timeout=60).returncode!=0 and service_info()['active']=='active':fail('service_failed','无法停止该账号的转发服务，请稍后重试。')
    session=STATE/'telegram.session';api_id=str(env.get('TG_API_ID',''));api_hash=env.get('TG_API_HASH','')
    if session.is_file() and not session.is_symlink() and re.fullmatch(r'\d{1,10}',api_id) and int(api_id)>0 and re.fullmatch(r'[0-9a-fA-F]{32}',api_hash):
        logout_session(session,int(api_id),api_hash)
    if STATE.is_dir() and not STATE.is_symlink():shutil.rmtree(STATE,ignore_errors=True)
    monitor_state=MONITOR_STATE_ROOT/ident
    if monitor_state.is_dir() and not monitor_state.is_symlink():shutil.rmtree(monitor_state,ignore_errors=True)
    ENV.unlink(missing_ok=True)
    run_systemctl('reset-failed',UNIT,timeout=10)
    return {'ok':True,'accounts':list_accounts()}
@contextlib.contextmanager
def control_lock():
    private_dir(LOCK.parent)
    with open(LOCK,'a') as f:
        os.chmod(LOCK,0o600)
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:fail('busy','另一项配置操作正在进行，请稍后重试。')
        yield
def dispatch(request):
    if not isinstance(request,dict) or set(request)-{'action','payload','account'}:fail('request_invalid','请求格式不正确。')
    action=request.get('action');payload=request.get('payload',{})
    if action=='accounts':return {'ok':True,'accounts':list_accounts()}
    if action in ('create_account','delete_account'):
        with control_lock():return create_account(payload) if action=='create_account' else delete_account(payload)
    select_account(request.get('account'))
    if action=='status':return status()
    if action=='chats':return chats()
    if action not in ('save','test','service','activate'):fail('action_invalid','不支持此操作。')
    with control_lock():
        if action=='save':return save(payload)
        if action=='test':return send_test()
        if action=='service':return service(payload)
        return activate(payload)
def main():
    os.umask(0o077)
    if os.geteuid()!=0 or len(sys.argv)!=1:result={'ok':False,'error':{'code':'permission_denied','message':'助手调用方式不正确。'}}
    else:
        try:
            raw=sys.stdin.buffer.readline(MAX_INPUT+1)
            if not raw or len(raw)>MAX_INPUT:fail('request_invalid','请求过大或为空。')
            result=dispatch(json.loads(raw))
        except ControlError as e:result={'ok':False,'error':{'code':e.code,'message':e.message}}
        except Exception:result={'ok':False,'error':{'code':'operation_failed','message':'操作未完成，请检查服务状态后重试。'}}
    print(json.dumps(result,ensure_ascii=False),flush=True)
if __name__=='__main__':main()
