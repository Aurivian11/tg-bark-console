#!/usr/bin/env python3
"""Bootstrap for apt- and dnf-based systemd distributions. JSON on stdin; no credentials are accepted here."""
import fcntl, hashlib, ipaddress, json, os, platform, pwd, re, secrets, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

BASE=Path(__file__).resolve().parent
STATE=Path('/var/lib/tg-bark-installer/state.json')
# Checksums are the sha256 digests GitHub publishes for the v2.3.9 release assets.
BARK_RELEASE='https://github.com/Finb/bark-server/releases/download/v2.3.9/'
BARK_ASSETS={'x86_64':('bark-server_linux_amd64','aaede9e304524550ad8b11ea8ae99fa0a84145064d128a211f4437374ece97a9'),
             'aarch64':('bark-server_linux_armv8','9b8470cce74ab7295890c2684da3d565bdf78adf8dd16174fb41311df6d84d95')}
BARK_SHA=BARK_ASSETS['x86_64'][1]
MIN_PYTHON=(3,10)      # aiohttp / FastAPI / uvicorn floor
MIN_SYSTEMD=247        # LoadCredential=
PORT_RANGE=(10000,32767)  # below the Linux ephemeral range, so outgoing sockets never squat on it
APT_MINIMUM={'debian':12,'ubuntu':22}
DNF_MINIMUM={'rhel':9,'centos':9,'rocky':9,'almalinux':9,'ol':9,'fedora':38}
SUPPORTED_TEXT='Debian 12+、Ubuntu 22.04+、RHEL / Rocky / AlmaLinux / CentOS Stream 9+、Fedora 38+（x86_64 或 ARM64，systemd 247+）'
PYTHON_CANDIDATES=('python3','python3.13','python3.12','python3.11','python3.10')
ACME_SHA='c7d68b021cfd6380ea83a82962abde5b484779fee0b97d38681dfa1396bbc8d7'
UNIT=Path('/etc/systemd/system')
class InstallError(Exception):
 def __init__(self,code,message):self.code=code;self.message=message

RELAY_FILES=('relay.py','daemon.py','health.py','monitor.py')
AGENT_FILES=('control.py','login_bridge.py')
# The original account keeps the plain units; extra accounts use the @ templates.
UNIT_FILES=('tg-bark-relay.service','tg-bark-monitor.service','tg-bark-monitor.timer','tg-bark-relay@.service','tg-bark-monitor@.service','tg-bark-monitor@.timer')
def source_file(name):
 # Helpers live once at the repository root; bundle/ copies are only a legacy fallback.
 for candidate in (BASE/name,BASE/'bundle'/name):
  if candidate.is_file() and not candidate.is_symlink():return candidate
 return None
def file_digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def release_version():
 """The project version from the VERSION file shipped next to this script."""
 try:text=(BASE/'VERSION').read_text().strip()
 except OSError:return None
 return text if re.fullmatch(r'\d+\.\d+\.\d+',text) else None
def write_manifests(source=None):
 """Record what was deployed so the console can detect drifted or stale copies."""
 files={'relay':{n:file_digest(Path('/opt/tg-bark-relay')/n) for n in RELAY_FILES},
        'agent':{n:file_digest(Path('/opt/tg-bark-console-agent')/n) for n in AGENT_FILES}}
 version=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()[:12]
 for label,directory in (('relay','/opt/tg-bark-relay'),('agent','/opt/tg-bark-console-agent')):
  atomic(Path(directory)/'MANIFEST.json',json.dumps({'version':version,'release':release_version(),'source':source,'files':files[label]},sort_keys=True)+'\n',0o644)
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

def os_release():
    try:lines=Path('/etc/os-release').read_text().splitlines()
    except OSError:return {}
    return {k:v.strip().strip('"\'') for k,v in (line.split('=',1) for line in lines if '=' in line)}

def platform_support(release,machine):
    """Classify an os-release mapping: package family, readable name and whether we can install."""
    ident=str(release.get('ID','')).lower();like=str(release.get('ID_LIKE','')).lower().split()
    version=str(release.get('VERSION_ID',''))
    try:major=int(version.split('.')[0])
    except ValueError:major=None
    family=minimum=None
    if ident in APT_MINIMUM:family,minimum='apt',APT_MINIMUM[ident]
    elif ident in DNF_MINIMUM:family,minimum='dnf',DNF_MINIMUM[ident]
    elif 'debian' in like or 'ubuntu' in like:family='apt'
    elif any(x in like for x in ('rhel','fedora','centos')):family='dnf'
    # Derivatives and rolling releases have no known floor; the Python and systemd checks decide.
    ok=family is not None and machine in BARK_ASSETS and (minimum is None or major is None or major>=minimum)
    name=str(release.get('PRETTY_NAME') or (ident+' '+version).strip() or '未知系统')[:80]
    return {'ok':ok,'family':family,'name':name,'arch':machine}

def systemd_version(text):
    m=re.search(r'systemd\s+(\d+)',text or '')
    return int(m.group(1)) if m else 0

def random_port(exclude=()):
    low,high=PORT_RANGE
    for _ in range(500):
        port=low+secrets.randbelow(high-low+1)
        if port not in exclude:return port
    raise InstallError('port_unavailable','没有找到可用的随机端口。')

def valid_port(value):
    return isinstance(value,int) and not isinstance(value,bool) and 1<=value<=65535

def choose_bark_port(requested,prior,used):
    """Explicit request > port of this installation (state or deployed unit) > a random free port."""
    if requested is not None:
        if not valid_port(requested) or requested==80:raise InstallError('invalid_request','Bark 端口无效；80 端口保留给证书验证。')
        return requested
    if valid_port(prior.get('bark_port')):return prior['bark_port']
    try:m=re.search(r'--addr \S*:(\d{1,5})\b',Path(UNIT/'bark-server.service').read_text())
    except OSError:m=None
    if m and valid_port(int(m.group(1))):return int(m.group(1))
    return random_port(set(used)|{80})

def install_packages(family):
    if family=='apt':
        run(['apt-get','update'],600)
        run(['apt-get','install','-y','python3-venv','curl','openssl','socat','ca-certificates'],600)
    else:
        # Minimal RHEL images ship curl-minimal, which conflicts with curl: only add what is missing.
        missing=[name for name in ('curl','openssl','socat') if shutil.which(name) is None]
        run(['dnf','-y','install','python3','python3-pip','ca-certificates',*missing],900)

def python_version(executable):
    try:r=subprocess.run([executable,'-c','import sys;print("%d.%d"%sys.version_info[:2])'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=15)
    except (OSError,subprocess.TimeoutExpired):return None
    m=re.fullmatch(r'(\d+)\.(\d+)',r.stdout.strip())
    return (int(m.group(1)),int(m.group(2))) if m and r.returncode==0 else None

def usable_python():
    for name in PYTHON_CANDIDATES:
        path=shutil.which(name)
        if path and (python_version(path) or (0,0))>=MIN_PYTHON:return path
    return None

def find_python(family):
    """A Python new enough for the virtual environments; RHEL 9's default 3.9 needs a side-by-side one."""
    found=usable_python()
    if not found and family=='dnf':
        for package in ('python3.12','python3.11'):
            try:run(['dnf','-y','install',package,package+'-pip'],900)
            except InstallError:continue
            found=usable_python()
            if found:break
    if not found:raise InstallError('python_missing','需要 Python 3.10 或更高版本，当前系统的软件源无法提供。')
    return found

def quiet(args,timeout=60):
    try:return subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=timeout)
    except (OSError,subprocess.TimeoutExpired):return None

def open_firewall(ports):
    """Best effort: allow our TCP ports through an active firewalld or ufw. Cloud security groups stay manual."""
    used=[]
    if shutil.which('firewall-cmd'):
        state=quiet(['firewall-cmd','--state'])
        if state is not None and state.returncode==0:
            for port in ports:quiet(['firewall-cmd','--permanent','--add-port=%d/tcp'%port])
            quiet(['firewall-cmd','--reload']);used.append('firewalld')
    if shutil.which('ufw'):
        status=quiet(['ufw','status'])
        if status is not None and 'Status: active' in status.stdout:
            for port in ports:quiet(['ufw','allow','%d/tcp'%port])
            used.append('ufw')
    return used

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
 req=urllib.request.Request(url,headers={'User-Agent':'tg-bark-console/'+(release_version() or '0')})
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
 cfg=json.loads(raw);host=str(ipaddress.ip_address(cfg['host']));install_id=cfg['install_id'];requested_port=cfg.get('bark_port')
 if not ipaddress.ip_address(host).is_global or not re.fullmatch('[a-f0-9]{32}',install_id):raise InstallError('invalid_request','公网 IP 或任务编号无效。')
 lock=open('/run/lock/tg-bark-installer.lock','w')
 try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError:lock.close();raise InstallError('busy','目标服务器已有安装任务正在运行。')
 try:
  prior=json.loads(STATE.read_text()) if STATE.exists() else {}
  ours=prior.get('install_id')==install_id
  system=platform_support(os_release(),platform.machine())
  if not system['ok']:raise InstallError('unsupported_system','当前自动安装支持 '+SUPPORTED_TEXT+'。')
  if systemd_version(run(['systemctl','--version'],30))<MIN_SYSTEMD:raise InstallError('unsupported_system','需要 systemd '+str(MIN_SYSTEMD)+' 或更高版本。')
  if not ours and any(Path(p).exists() for p in ('/opt/tg-bark-relay','/etc/tg-bark-relay/relay.env','/etc/systemd/system/bark-server.service')):raise InstallError('existing_service','目标已有通知服务，已停止安装以避免覆盖。')
  if shutil.disk_usage('/').free<600*1024*1024:raise InstallError('disk_space','目标可用磁盘不足 600 MB。')
  used=listening_ports()
  bark_port=choose_bark_port(requested_port,prior if ours else {},used)
  if not ours:
   if 80 in used:raise InstallError('port_conflict','目标 80 端口被占用（申请证书需要），未修改现有业务。')
   if bark_port in used:raise InstallError('port_conflict','所选 Bark 端口 '+str(bark_port)+' 已被占用，未修改现有业务。')
  STATE.parent.mkdir(parents=True,exist_ok=True);STATE.parent.chmod(0o700)
  def mark(phase):atomic(STATE,json.dumps({'install_id':install_id,'host':host,'phase':phase,'bark_port':bark_port,'updated':time.time()}))
  UNIT.mkdir(parents=True,exist_ok=True)
  mark('installing');step('system','检查通过（'+system['name']+'），准备系统依赖。')
  install_packages(system['family'])
  python=find_python(system['family'])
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
  run([python,'-m','venv','/opt/tg-bark-relay/venv'],umask=0o022)
  run(['/opt/tg-bark-relay/venv/bin/pip','install','--no-cache-dir','Telethon==1.45.0','aiohttp==3.14.5','tzdata'],600,umask=0o022)
  make_venv_readable('/opt/tg-bark-relay/venv')
  url='https://'+('['+host+']' if ':' in host else host)+('' if bark_port==443 else ':'+str(bark_port))
  env=Path('/etc/tg-bark-relay/relay.env')
  if not env.exists():
   atomic(env,'TG_API_ID=0\nTG_API_HASH=\nTG_SESSION=/var/lib/tg-bark-relay/telegram\nOUTBOX_PATH=/var/lib/tg-bark-relay/outbox.sqlite3\nBARK_URL='+url+'\nBARK_KEY=\nBARK_SOUND=tri_tone\nTG_USE_IPV6='+('1' if ':' in host else '0')+'\nTG_PRIVATE=1\nTG_CHANNELS=1\nTG_GROUP_ALL_MESSAGES=\'{}\'\nPYTHONDONTWRITEBYTECODE=1\nPYTHONUNBUFFERED=1\nMONITOR_NOTIFY=1\nTG_QUIET_MODE=drop\n')
  u=pwd.getpwnam('tg-bark');os.chown('/var/lib/tg-bark-relay',u.pw_uid,u.pw_gid)
  for name in UNIT_FILES:
   shutil.copy2(bundle/name,UNIT/name);(UNIT/name).chmod(0o644)
  # Alerts follow MONITOR_NOTIFY in relay.env (toggled from the console); drop the old override.
  Path(UNIT/'tg-bark-monitor.service.d/notifications.conf').unlink(missing_ok=True)
  for label,module in (('control','control.py'),('login','login_bridge.py')):
   atomic('/usr/local/sbin/tg-bark-'+label,'#!/bin/sh\nexec /opt/tg-bark-relay/venv/bin/python -u -B /opt/tg-bark-console-agent/'+module+'\n',0o755)
  step('bark','下载 Bark 并校验官方版本文件。')
  binary=Path('/usr/local/bin/bark-server')
  asset,digest=BARK_ASSETS[platform.machine()]
  if not binary.exists() or hashlib.sha256(binary.read_bytes()).hexdigest()!=digest:
   download(BARK_RELEASE+asset,binary,digest)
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
 ExecStart=/usr/local/bin/bark-server --addr :__BARK_PORT__ --data /var/lib/bark-server --cert %d/fullchain.pem --key %d/key.pem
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
 '''.replace('__BARK_PORT__',str(bark_port)),0o644)
  firewalls=open_firewall([80,bark_port])
  if firewalls:step('firewall','已在本机 '+' / '.join(firewalls)+' 放行 TCP 80 和 '+str(bark_port)+'。')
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
  if not healthy:raise InstallError('health_failed','Bark 已安装，但 HTTPS 健康检查未通过。请检查目标 TCP '+str(bark_port)+' 端口和安全组。')
  mark('ready');emit('complete',phase='installed',bark_url=url,bark_port=bark_port,message='安装完成。Bark 使用 TCP '+str(bark_port)+' 端口，证书续期需要 TCP 80；请确认安全组已放行，然后继续登录 Telegram 并绑定手机 Bark。')
 finally:
  lock.close()

if __name__=='__main__':
 try:main()
 except InstallError as e:
  emit('error',code=e.code,message=e.message);sys.exit(1)
 except Exception:
  emit('error',code='installer_error',message='安装未完成，当前服务不会自动启用。请检查目标服务器安装日志后重试。');sys.exit(1)
