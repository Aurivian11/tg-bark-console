#!/usr/bin/env python3
"""Install the private console on Debian 12; --check is strictly read-only."""
import argparse, fcntl, hashlib, ipaddress, json, os, platform, pwd, re, secrets, shutil, socket, subprocess, sys, tempfile, time
import urllib.request
from pathlib import Path
sys.dont_write_bytecode=True
SOURCE=Path(__file__).resolve().parent
DEST=Path('/opt/tg-bark-console')
AGENT=Path('/opt/tg-bark-console-agent')
CONFIG=Path('/etc/tg-bark-console')
SYSTEMD=Path('/etc/systemd/system')
NGINX_CONFIG=Path('/etc/nginx/conf.d/tg-bark-console.conf')
INSTALL_STATE=Path('/var/lib/tg-bark-console-installer/state.json')
RELAY=Path('/opt/tg-bark-relay')
CERT=Path('/etc/bark/tls/fullchain.pem')
KEY=Path('/etc/bark/tls/key.pem')
BACKEND_PORT=9088
COPY_FILES=('app.py','remote.py','broker.py','control.py','login_bridge.py','install_remote.py','install_console.py','requirements.txt','README.md','SECURITY.md','example.env','.gitignore')
COPY_DIRS=('static','bundle','deploy')
UNITS=('tg-bark-console-agent.service','tg-bark-console.service','tg-bark-console-cert-refresh.service','tg-bark-console-cert-refresh.timer')
class InstallError(Exception):pass

def command(args,timeout=30,check=True,input_text=None,umask=-1):
    try:
        p=subprocess.run(args,input=input_text,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=timeout,umask=umask,env={**os.environ,'DEBIAN_FRONTEND':'noninteractive','PIP_NO_CACHE_DIR':'1','PYTHONDONTWRITEBYTECODE':'1'})
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise InstallError('命令无法完成：'+str(args[0])) from exc
    if check and p.returncode:
        raise InstallError('命令执行失败：'+str(args[0])+'。请在服务器检查对应服务或软件源。')
    return p

def atomic(path,data,mode=0o600):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'-',dir=str(path.parent))
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,'wb') as f:f.write(data if isinstance(data,bytes) else data.encode());f.flush();os.fsync(f.fileno())
        os.replace(name,path);os.chown(path,0,0)
    finally:
        if os.path.exists(name):os.unlink(name)

def origin(host,port):
    return 'https://'+('['+host+']' if ':' in host else host)+':'+str(port)

def validate_host(value):
    try:
        ip=ipaddress.ip_address(value)
        if not ip.is_global:raise ValueError()
        return str(ip)
    except ValueError:raise argparse.ArgumentTypeError('host 必须是公网 IPv4 或 IPv6 地址，不含方括号。')

def read_state():
    if not INSTALL_STATE.exists():return {}
    try:
        data=json.loads(INSTALL_STATE.read_text())
        if not isinstance(data,dict):raise ValueError()
        return data
    except (OSError,ValueError):raise InstallError('控制台安装记录损坏，请先检查 '+str(INSTALL_STATE))

def unit_pid(unit):
    p=command(['systemctl','show',unit,'--property=MainPID','--value'],check=False)
    try:return int(p.stdout.strip())
    except ValueError:return 0

def listeners():
    # /proc is present on supported Linux hosts even when iproute2/ss is absent.
    result={};socket_ports={}
    for name in ('tcp','tcp6'):
        path=Path('/proc/net')/name
        try:rows=path.read_text().splitlines()[1:]
        except FileNotFoundError:
            if name=='tcp6':continue
            raise InstallError('无法读取系统 TCP 监听状态。')
        except OSError:raise InstallError('无法读取系统 TCP 监听状态。')
        for line in rows:
            fields=line.split()
            if len(fields)<10 or fields[3]!='0A':continue
            try:port=int(fields[1].rsplit(':',1)[1],16)
            except (ValueError,IndexError):continue
            result.setdefault(port,set());socket_ports.setdefault(fields[9],set()).add(port)
    if not socket_ports:return result
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():continue
        try:fds=list((proc/'fd').iterdir())
        except OSError:continue
        for fd in fds:
            try:target=os.readlink(fd)
            except OSError:continue
            if target.startswith('socket:[') and target.endswith(']'):
                for port in socket_ports.get(target[8:-1],()):result[port].add(int(proc.name))
    return result

def make_venv_readable(path):
    # Virtual environments contain code, not credentials. Fix interrupted older installs too.
    path=Path(path)
    if path.is_symlink():raise InstallError('Python 环境目录不能是符号链接。')
    for item in (path,*path.rglob('*')):
        if item.is_symlink():continue
        mode=0o755 if item.is_dir() or item.stat().st_mode&0o111 else 0o644
        item.chmod(mode)

def has_console_port(port):
    if not NGINX_CONFIG.is_file() or not (CONFIG/'console.env').is_file():return False
    text=NGINX_CONFIG.read_text()
    return bool(re.search(r'listen\s+(?:\[::\]:)?'+str(port)+r'\s',text))

def check(host,port):
    checks=[]
    def add(name,ok,message):checks.append({'name':name,'ok':bool(ok),'message':message})
    add('root',os.geteuid()==0,'需要以 root 运行，包括只读预检。')
    try:release=dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    except OSError:release={}
    supported=release.get('ID','').strip('"')=='debian' and release.get('VERSION_ID','').strip('"')=='12' and platform.machine()=='x86_64'
    add('system',supported,'自动安装支持 Debian 12 x86_64。')
    add('disk',shutil.disk_usage('/').free>=600*1024*1024,'至少需要 600 MB 可用磁盘。')
    needed=('app.py','remote.py','broker.py','control.py','login_bridge.py','install_remote.py','requirements.txt','static/index.html','static/app.js','static/style.css','bundle/relay.py','bundle/daemon.py','bundle/health.py','bundle/monitor.py','deploy/nginx.conf',*[('deploy/'+name) for name in UNITS],'deploy/tg-bark-console-cert-refresh')
    add('source',all((SOURCE/name).is_file() and not (SOURCE/name).is_symlink() for name in needed),'源码及部署模板必须完整且为普通文件。')
    saved=read_state()
    resume=bool(saved.get('bootstrap_install_id') and not saved.get('bootstrap_done'))
    add('install_record',not resume or (saved.get('host')==host and re.fullmatch('[0-9a-f]{32}',str(saved.get('bootstrap_install_id','')))),'未完成的安装只能使用原主机地址继续。')
    present=any(p.exists() for p in (RELAY,Path('/etc/tg-bark-relay/relay.env'),SYSTEMD/'bark-server.service'))
    if present and not resume:
        required=(RELAY/'relay.py',RELAY/'venv/bin/python',Path('/etc/tg-bark-relay/relay.env'),SYSTEMD/'tg-bark-relay.service',SYSTEMD/'bark-server.service')
        complete=all(p.is_file() for p in required)
        add('existing_relay',complete,'已有通知服务必须完整；不会覆盖已有 session、配置或业务源代码。')
        code=(RELAY/'relay.py').read_text() if (RELAY/'relay.py').is_file() else ''
        add('relay_config_support',all(k in code for k in ('BARK_SOUND','TG_PRIVATE','TG_QUIET_WINDOWS','TG_GROUP_ALL_MESSAGES')),'旧版 relay 需先备份并升级到支持网页配置的版本。')
        cert_ok=False
        if CERT.is_file() and KEY.is_file():
            cert_ok=command(['openssl','x509','-in',str(CERT),'-checkip',host,'-noout'],check=False).returncode==0 and command(['openssl','x509','-in',str(CERT),'-checkend','3600','-noout'],check=False).returncode==0
        add('certificate',cert_ok,'已有证书需匹配 host 且剩余有效期超过一小时。')
    else:add('bootstrap',True,'将安装或继续安装 Bark / relay；登录绑定前不会启动转发。')
    ports=listeners();console_pid=unit_pid('tg-bark-console.service');nginx_pid=unit_pid('nginx.service')
    backend_free=BACKEND_PORT not in ports or (console_pid>0 and console_pid in ports[BACKEND_PORT])
    add('backend_port',backend_free,'内部端口 9088 必须空闲，或属于本控制台。')
    console_free=port not in ports or (has_console_port(port) and nginx_pid>0 and nginx_pid in ports[port])
    add('https_port',console_free,'网页 HTTPS 端口必须空闲，或属于本控制台。')
    if not present and not resume:add('bark_ports',80 not in ports and 443 not in ports,'全新安装需要 80/443 空闲，且公网可访问。')
    return {'ok':all(c['ok'] for c in checks),'host':host,'url':origin(host,port),'relay_present':present,'resume_bootstrap':resume,'checks':checks}
def copy_sources():
    DEST.mkdir(parents=True,exist_ok=True);DEST.chmod(0o755)
    for name in COPY_FILES:
        path=SOURCE/name
        if path.exists():
            if path.is_symlink() or not path.is_file():raise InstallError('拒绝复制非普通源码文件。')
            atomic(DEST/name,path.read_bytes(),0o644)
    for directory in COPY_DIRS:
        if (SOURCE/directory).is_symlink():raise InstallError('源码目录不能包含符号链接。')
        (DEST/directory).mkdir(parents=True,exist_ok=True);(DEST/directory).chmod(0o755)
        for path in (SOURCE/directory).rglob('*'):
            if path.is_symlink():raise InstallError('源码目录不能包含符号链接。')
            if '__pycache__' in path.parts or path.suffix=='.pyc':continue
            target=DEST/path.relative_to(SOURCE)
            if path.is_dir():target.mkdir(parents=True,exist_ok=True);target.chmod(0o755)
            elif path.is_file():atomic(target,path.read_bytes(),0o644)
def create_admin():
    path=CONFIG/'admin.json'
    if path.exists():
        if path.is_symlink():raise InstallError('admin.json 不能是符号链接。')
        try:
            saved=json.loads(path.read_text())
            if len(bytes.fromhex(saved['hash']))!=32 or len(bytes.fromhex(saved['salt']))<16:raise ValueError()
        except (ValueError,KeyError):raise InstallError('已有 admin.json 格式无效；不会覆盖已有管理密码。')
        path.chmod(0o600);return None
    password=secrets.token_urlsafe(24);salt=os.urandom(16)
    value={'salt':salt.hex(),'hash':hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1,dklen=32).hex(),'n':16384,'r':8,'p':1}
    atomic(path,json.dumps(value)+'\n');return password
def nginx_text(port):
    text=(DEST/'deploy/nginx.conf').read_text()
    if 'listen 9443 ssl http2;' not in text:raise InstallError('nginx 模板格式不匹配。')
    return text.replace('listen 9443 ssl http2;',f'listen {port} ssl http2;\n    listen [::]:{port} ssl http2;',1)
def perform(host,port,report):
    os.umask(0o077)
    saved=read_state();copy_sources()
    for name in ('control.py','login_bridge.py'):atomic(DEST/'bundle'/name,(DEST/name).read_bytes(),0o644)
    if not report['relay_present'] or report['resume_bootstrap']:
        ident=saved.get('bootstrap_install_id') or secrets.token_hex(16)
        saved.update(host=host,bootstrap_install_id=ident,bootstrap_done=False)
        INSTALL_STATE.parent.mkdir(parents=True,exist_ok=True);INSTALL_STATE.parent.chmod(0o700);atomic(INSTALL_STATE,json.dumps(saved)+'\n')
        print('正在安装 Bark 和通知服务基础环境……',flush=True)
        p=subprocess.run([sys.executable,'-u','-B',str(DEST/'install_remote.py')],input=json.dumps({'host':host,'install_id':ident})+'\n',text=True,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'})
        if p.returncode:raise InstallError('基础安装尚未完成，可使用相同命令重试；未自动启动 Telegram 转发。')
        saved['bootstrap_done']=True;atomic(INSTALL_STATE,json.dumps(saved)+'\n')
    print('正在安装独立网页环境……',flush=True)
    had_nginx=shutil.which('nginx') is not None
    command(['apt-get','update'],timeout=300)
    packages=['python3-venv','ca-certificates']+([] if had_nginx else ['nginx'])
    command(['apt-get','install','-y',*packages],timeout=600)
    default=Path('/etc/nginx/sites-enabled/default')
    if not had_nginx and default.is_symlink() and default.resolve()==Path('/etc/nginx/sites-available/default'):default.unlink()
    try:pwd.getpwnam('tg-console')
    except KeyError:command(['useradd','--system','--home-dir','/var/lib/tg-bark-console','--shell','/usr/sbin/nologin','tg-console'])
    command([sys.executable,'-m','venv',str(DEST/'venv')],timeout=120,umask=0o022)
    command([str(DEST/'venv/bin/pip'),'install','--no-cache-dir','-r',str(DEST/'requirements.txt')],timeout=600,umask=0o022)
    make_venv_readable(DEST/'venv')
    AGENT.mkdir(parents=True,exist_ok=True);AGENT.chmod(0o755)
    for name in ('control.py','login_bridge.py'):atomic(AGENT/name,(DEST/name).read_bytes(),0o644)
    # Root wrappers are not sudo grants; the web process uses the Unix broker.
    for name,module in [('tg-bark-control','control.py'),('tg-bark-login','login_bridge.py')]:
        wrapper='#!/bin/sh\n[ "$#" -eq 0 ] || exit 64\nexec env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-relay/venv/bin/python -u -B /opt/tg-bark-console-agent/'+module+'\n'
        atomic(Path('/usr/local/sbin')/name,wrapper,0o755)
    CONFIG.mkdir(parents=True,exist_ok=True);CONFIG.chmod(0o700)
    password=create_admin()
    if password:print('初始管理密码（仅显示一次，请立即保存）：'+password,flush=True)
    else:print('已保留原管理密码。',flush=True)
    atomic(CONFIG/'console.env','CONSOLE_ORIGIN='+origin(host,port)+'\nCONSOLE_AGENT_SOCKET=/run/tg-bark-console-ipc/control.sock\n')
    for name in UNITS:atomic(SYSTEMD/name,(DEST/'deploy'/name).read_bytes(),0o644)
    atomic('/usr/local/sbin/tg-bark-console-cert-refresh',(DEST/'deploy/tg-bark-console-cert-refresh').read_bytes(),0o755)
    previous=NGINX_CONFIG.read_bytes() if NGINX_CONFIG.exists() else None
    atomic(NGINX_CONFIG,nginx_text(port),0o644)
    try:command(['nginx','-t'])
    except InstallError:
        if previous is None:NGINX_CONFIG.unlink(missing_ok=True)
        else:atomic(NGINX_CONFIG,previous,0o644)
        raise InstallError('nginx 校验失败，已恢复本控制台的 nginx 配置；其他站点未修改。')
    command(['systemctl','daemon-reload'])
    command(['systemd-analyze','verify',*[str(SYSTEMD/n) for n in UNITS]])
    command(['systemctl','enable','--now','nginx.service','tg-bark-console-agent.service','tg-bark-console.service','tg-bark-console-cert-refresh.timer'],timeout=360)
    command(['systemctl','restart','tg-bark-console-agent.service'],timeout=360)
    command(['systemctl','restart','tg-bark-console.service'],timeout=90)
    command(['systemctl','reload','nginx.service'])
    command(['systemctl','start','tg-bark-console-cert-refresh.service'])
    healthy=False;url=origin(host,port)
    for _ in range(10):
        try:
            req=urllib.request.Request(url+'/api/session',headers={'Cache-Control':'no-cache'})
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req,timeout=4) as response:data=json.loads(response.read(32768))
            healthy=response.status==200 and isinstance(data,dict) and data.get('authenticated') is False
        except Exception:time.sleep(1)
        if healthy:break
    if not healthy:raise InstallError('网页服务已安装，但公网 HTTPS 检查未通过。请检查所选端口、安全组、IPv6路由和证书；不会因此重启原 Telegram 转发。')
    saved.update(host=host,console_port=port,installed_at=int(time.time()));atomic(INSTALL_STATE,json.dumps(saved)+'\n')
    print('安装完成：'+url,flush=True)
    print('现有 Telegram 会话和规则未覆盖。新服务器请在网页继续登录 Telegram 并绑定 Bark。',flush=True)
def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host',required=True,type=validate_host,help='证书对应的公网 IP，IPv6 不加方括号')
    parser.add_argument('--port',type=int,default=9443,help='网页 HTTPS 端口（默认 9443）')
    parser.add_argument('--check',action='store_true',help='仅预检，不安装、不写配置、不重启任何服务')
    args=parser.parse_args(argv)
    if not 1024<=args.port<=65535 or args.port==BACKEND_PORT:parser.error('网页端口必须在 1024–65535，且不能使用内部 9088。')
    try:
        report=check(args.host,args.port)
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        if not report['ok']:return 1
        if args.check:return 0
        with open('/run/lock/tg-bark-console-installer.lock','a') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise InstallError('另一个控制台安装任务正在运行。')
            perform(args.host,args.port,report)
        return 0
    except InstallError as exc:
        print('安装未完成：'+str(exc),file=sys.stderr);return 1
if __name__=='__main__':raise SystemExit(main())
