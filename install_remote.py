#!/usr/bin/env python3
"""Fixed Debian 12 bootstrap. JSON on stdin; no credentials are accepted here."""
import fcntl, hashlib, ipaddress, json, os, platform, pwd, re, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

BASE=Path(__file__).resolve().parent
STATE=Path('/var/lib/tg-bark-installer/state.json')
BARK_SHA='aaede9e304524550ad8b11ea8ae99fa0a84145064d128a211f4437374ece97a9'
ACME_SHA='c7d68b021cfd6380ea83a82962abde5b484779fee0b97d38681dfa1396bbc8d7'
UNIT=Path('/etc/systemd/system')
class InstallError(Exception):
 def __init__(self,code,message):self.code=code;self.message=message

RELAY_FILES=('relay.py','daemon.py','health.py','monitor.py')
AGENT_FILES=('control.py','login_bridge.py')
def source_file(name):
 # Helpers live once at the repository root; bundle/ copies are only a legacy fallback.
 for candidate in (BASE/name,BASE/'bundle'/name):
  if candidate.is_file() and not candidate.is_symlink():return candidate
 return None
def file_digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def write_manifests(source=None):
 """Record what was deployed so the console can detect drifted or stale copies."""
 files={'relay':{n:file_digest(Path('/opt/tg-bark-relay')/n) for n in RELAY_FILES},
        'agent':{n:file_digest(Path('/opt/tg-bark-console-agent')/n) for n in AGENT_FILES}}
 version=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()[:12]
 for label,directory in (('relay','/opt/tg-bark-relay'),('agent','/opt/tg-bark-console-agent')):
  atomic(Path(directory)/'MANIFEST.json',json.dumps({'version':version,'source':source,'files':files[label]},sort_keys=True)+'\n',0o644)
 return version

def emit(event,**kwargs):print(json.dumps({'event':event,**kwargs},ensure_ascii=False),flush=True)
def step(name,message):emit('progress',step=name,message=message)
def atomic(path,text,mode=0o600):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 temp=path.with_name(path.name+'.new');temp.write_text(text);temp.chmod(mode);os.replace(temp,path)
def run(args,timeout=300,ok=(0,),umask=-1):
 try:r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=timeout,umask=umask,env={**os.environ,'DEBIAN_FRONTEND':'noninteractive','PIP_NO_CACHE_DIR':'1','PYTHONDONTWRITEBYTECODE':'1'})
 except subprocess.TimeoutExpired:raise InstallError('command_timeout','安装步骤超时，可在当前任务重试。')
 log=Path('/var/log/tg-bark-installer.log')
 with log.open('a') as f:f.write('\n'+r.stdout[-32768:])
 log.chmod(0o600)
 if r.returncode not in ok:raise InstallError('command_failed','安装步骤失败，详细记录保存在目标服务器 /var/log/tg-bark-installer.log。')
 return r.stdout

def listening_ports():
 ports=set()
 for name in ('tcp','tcp6'):
  try:rows=(Path('/proc/net')/name).read_text().splitlines()[1:]
  except FileNotFoundError:
   if name=='tcp6':continue
   raise InstallError('port_check_failed','无法读取系统 TCP 监听状态。')
  except OSError:raise InstallError('port_check_failed','无法读取系统 TCP 监听状态。')
  for row in rows:
   fields=row.split()
   if len(fields)<4 or fields[3]!='0A':continue
   try:ports.add(int(fields[1].rsplit(':',1)[1],16))
   except (IndexError,ValueError):continue
 return ports

def make_venv_readable(path):
 path=Path(path)
 if path.is_symlink():raise InstallError('unsafe_venv','Python 环境目录不能是符号链接。')
 for item in (path,*path.rglob('*')):
  if item.is_symlink():continue
  item.chmod(0o755 if item.is_dir() or item.stat().st_mode&0o111 else 0o644)

def download(url,path,digest):
 req=urllib.request.Request(url,headers={'User-Agent':'tg-bark-console/1.0'})
 try:
  with urllib.request.urlopen(req,timeout=60) as r:data=r.read(64*1024*1024+1)
 except Exception:raise InstallError('download_failed','无法下载已固定版本的安装文件，请检查目标服务器联网。')
 if len(data)>64*1024*1024 or hashlib.sha256(data).hexdigest()!=digest:raise InstallError('checksum_failed','安装文件校验失败，已停止。')
 Path(path).parent.mkdir(parents=True,exist_ok=True);Path(path).write_bytes(data);Path(path).chmod(0o700)

def account(name):
 try:pwd.getpwnam(name)
 except KeyError:run(['useradd','--system','--home-dir','/var/lib/'+name,'--shell','/usr/sbin/nologin',name])

def main():
 os.umask(0o077)
 if os.geteuid()!=0:raise InstallError('root_required','安装需要 root 权限。')
 raw=sys.stdin.readline(32769)
 if len(raw)>32768:raise InstallError('invalid_request','安装参数过长。')
 cfg=json.loads(raw);host=str(ipaddress.ip_address(cfg['host']));install_id=cfg['install_id']
 if not ipaddress.ip_address(host).is_global or not re.fullmatch('[a-f0-9]{32}',install_id):raise InstallError('invalid_request','公网 IP 或任务编号无效。')
 lock=open('/run/lock/tg-bark-installer.lock','w')
 try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError:lock.close();raise InstallError('busy','目标服务器已有安装任务正在运行。')
 try:
  prior=json.loads(STATE.read_text()) if STATE.exists() else {}
  ours=prior.get('install_id')==install_id
  release=dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
  if release.get('ID','').strip('"')!='debian' or release.get('VERSION_ID','').strip('"')!='12' or platform.machine()!='x86_64':raise InstallError('unsupported_system','当前自动安装支持 Debian 12 x86_64。')
  if not ours and any(Path(p).exists() for p in ('/opt/tg-bark-relay','/etc/tg-bark-relay/relay.env','/etc/systemd/system/bark-server.service')):raise InstallError('existing_service','目标已有通知服务，已停止安装以避免覆盖。')
  if shutil.disk_usage('/').free<600*1024*1024:raise InstallError('disk_space','目标可用磁盘不足 600 MB。')
  if not ours:
   if listening_ports() & {80,443}:raise InstallError('port_conflict','目标 80 或 443 端口被占用，未修改现有业务。')
  STATE.parent.mkdir(parents=True,exist_ok=True);STATE.parent.chmod(0o700)
  def mark(phase):atomic(STATE,json.dumps({'install_id':install_id,'host':host,'phase':phase,'updated':time.time()}))
  UNIT.mkdir(parents=True,exist_ok=True)
  mark('installing');step('system','检查通过，准备系统依赖。')
  run(['apt-get','update'],600)
  run(['apt-get','install','-y','python3-venv','curl','openssl','socat','ca-certificates'],600)
  run(['timedatectl','set-ntp','true'],30,ok=(0,1))
  account('tg-bark');account('bark')
  for p in ('/opt/tg-bark-relay','/opt/tg-bark-console-agent'):
   Path(p).mkdir(parents=True,exist_ok=True);Path(p).chmod(0o755)
  for p in ('/etc/tg-bark-relay','/var/lib/tg-bark-relay','/etc/bark/tls','/var/lib/tg-bark-console-agent'):
   Path(p).mkdir(parents=True,exist_ok=True);Path(p).chmod(0o700)
  step('python','安装通知程序及独立 Python 环境。')
  bundle=BASE/'bundle'
  for name in RELAY_FILES:
   source=bundle/name
   if not source.is_file():raise InstallError('missing_bundle','安装包缺少通知程序。')
   compile(source.read_text(),str(source),'exec');shutil.copy2(source,Path('/opt/tg-bark-relay')/name);(Path('/opt/tg-bark-relay')/name).chmod(0o644)
  for name in AGENT_FILES:
   source=source_file(name)
   if source is None:raise InstallError('missing_bundle','安装包缺少配置助手。')
   compile(source.read_text(),str(source),'exec');shutil.copy2(source,Path('/opt/tg-bark-console-agent')/name);(Path('/opt/tg-bark-console-agent')/name).chmod(0o644)
  write_manifests()
  run(['python3','-m','venv','/opt/tg-bark-relay/venv'],umask=0o022)
  run(['/opt/tg-bark-relay/venv/bin/pip','install','--no-cache-dir','Telethon==1.45.0','aiohttp==3.14.5','tzdata'],600,umask=0o022)
  make_venv_readable('/opt/tg-bark-relay/venv')
  url='https://'+('['+host+']' if ':' in host else host)
  env=Path('/etc/tg-bark-relay/relay.env')
  if not env.exists():
   atomic(env,'TG_API_ID=0\nTG_API_HASH=\nTG_SESSION=/var/lib/tg-bark-relay/telegram\nOUTBOX_PATH=/var/lib/tg-bark-relay/outbox.sqlite3\nBARK_URL='+url+'\nBARK_KEY=\nBARK_SOUND=tri_tone\nTG_USE_IPV6='+('1' if ':' in host else '0')+'\nTG_PRIVATE=1\nTG_CHANNELS=1\nTG_GROUP_ALL_MESSAGES=\'{}\'\nPYTHONDONTWRITEBYTECODE=1\nPYTHONUNBUFFERED=1\nMONITOR_NOTIFY=1\nTG_QUIET_MODE=drop\n')
  u=pwd.getpwnam('tg-bark');os.chown('/var/lib/tg-bark-relay',u.pw_uid,u.pw_gid)
  for name in ('tg-bark-relay.service','tg-bark-monitor.service','tg-bark-monitor.timer'):
   shutil.copy2(bundle/name,UNIT/name);(UNIT/name).chmod(0o644)
  # Alerts follow MONITOR_NOTIFY in relay.env (toggled from the console); drop the old override.
  Path(UNIT/'tg-bark-monitor.service.d/notifications.conf').unlink(missing_ok=True)
  for label,module in (('control','control.py'),('login','login_bridge.py')):
   atomic('/usr/local/sbin/tg-bark-'+label,'#!/bin/sh\nexec /opt/tg-bark-relay/venv/bin/python -u -B /opt/tg-bark-console-agent/'+module+'\n',0o755)
  step('bark','下载 Bark 并校验官方版本文件。')
  binary=Path('/usr/local/bin/bark-server')
  if not binary.exists() or hashlib.sha256(binary.read_bytes()).hexdigest()!=BARK_SHA:
   download('https://github.com/Finb/bark-server/releases/download/v2.3.9/bark-server_linux_amd64',binary,BARK_SHA)
  binary.chmod(0o755)
  atomic(UNIT/'bark-server.service','''[Unit]
 Description=Bark notification server
 Wants=network-online.target
 After=network-online.target
 StartLimitIntervalSec=0
 [Service]
 Type=simple
 User=bark
 Group=bark
 StateDirectory=bark-server
 StateDirectoryMode=0700
 UMask=0077
 LoadCredential=fullchain.pem:/etc/bark/tls/fullchain.pem
 LoadCredential=key.pem:/etc/bark/tls/key.pem
 ExecStart=/usr/local/bin/bark-server --addr :443 --data /var/lib/bark-server --cert %d/fullchain.pem --key %d/key.pem
 Restart=on-failure
 RestartSec=5
 LimitCORE=0
 NoNewPrivileges=yes
 PrivateTmp=yes
 ProtectSystem=strict
 ProtectHome=yes
 ProtectKernelTunables=yes
 ProtectKernelModules=yes
 ProtectControlGroups=yes
 CapabilityBoundingSet=CAP_NET_BIND_SERVICE
 AmbientCapabilities=CAP_NET_BIND_SERVICE
 RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
 StandardOutput=null
 StandardError=null
 [Install]
 WantedBy=multi-user.target
 ''',0o644)
  step('certificate','为目标 IP 申请 HTTPS 证书，验证需要公网 80 端口可达。')
  home=Path('/var/lib/tg-bark-acme');home.mkdir(exist_ok=True);home.chmod(0o700);acme=home/'acme.sh'
  if not acme.exists() or hashlib.sha256(acme.read_bytes()).hexdigest()!=ACME_SHA:
   download('https://raw.githubusercontent.com/acmesh-official/acme.sh/3.1.6/acme.sh',acme,ACME_SHA)
  cert=Path('/etc/bark/tls/fullchain.pem')
  valid=cert.exists() and subprocess.run(['openssl','x509','-in',str(cert),'-checkend','172800','-noout'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
  if not valid:
   run([str(acme),'--issue','--home',str(home),'--server','letsencrypt','--standalone','--certificate-profile','shortlived','--days','3','--keylength','ec-256','-d',host,'--listen-v6' if ':' in host else '--listen-v4'],300,ok=(0,2))
   run([str(acme),'--install-cert','--home',str(home),'-d',host,'--ecc','--key-file','/etc/bark/tls/key.pem','--fullchain-file','/etc/bark/tls/fullchain.pem','--reloadcmd','systemctl try-restart bark-server.service'],120)
  for p in (cert,Path('/etc/bark/tls/key.pem')):
   if not p.exists():raise InstallError('certificate_failed','证书未准备好，请检查公网 80 端口是否可达后重试。')
   p.chmod(0o600)
  atomic(UNIT/'bark-cert-renew.service','''[Unit]
 Description=Renew Bark IP certificate
 Wants=network-online.target
 After=network-online.target
 [Service]
 Type=oneshot
 ExecStart=/var/lib/tg-bark-acme/acme.sh --cron --home /var/lib/tg-bark-acme
 UMask=0077
 TimeoutStartSec=600
 ''',0o644)
  atomic(UNIT/'bark-cert-renew.timer','''[Unit]
 Description=Check Bark certificate renewal twice daily
 [Timer]
 OnCalendar=*-*-* 03,15:17:00
 RandomizedDelaySec=20m
 Persistent=true
 [Install]
 WantedBy=timers.target
 ''',0o644)
  step('verify','启用 Bark，验证 HTTPS。Telegram 转发将在登录和绑定手机后启用。')
  run(['systemctl','daemon-reload'])
  run(['systemd-analyze','verify',str(UNIT/'bark-server.service'),str(UNIT/'tg-bark-relay.service'),str(UNIT/'tg-bark-monitor.service')])
  run(['systemctl','enable','--now','bark-server.service','bark-cert-renew.timer'])
  healthy=False
  for _ in range(10):
   try:
    with urllib.request.urlopen(url+'/healthz',timeout=4) as resp:healthy=resp.status==200
   except Exception:time.sleep(1)
   if healthy:break
  if not healthy:raise InstallError('health_failed','Bark 已安装，但 HTTPS 健康检查未通过。请检查目标 443 端口和安全组。')
  mark('ready');emit('complete',phase='installed',bark_url=url,message='安装完成，请继续登录 Telegram 并绑定手机 Bark。')
 finally:
  lock.close()

if __name__=='__main__':
 try:main()
 except InstallError as e:
  emit('error',code=e.code,message=e.message);sys.exit(1)
 except Exception:
  emit('error',code='installer_error',message='安装未完成，当前服务不会自动启用。请检查目标服务器安装日志后重试。');sys.exit(1)
