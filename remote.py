"""Bounded SSH transport; no credential persistence or local SSH cache."""
import base64, hashlib, ipaddress, json, logging, re, shlex, socket, stat, time
from pathlib import Path
import paramiko
from install_remote import BARK_ASSETS, CERT_MODE_TEXT, MIN_SYSTEMD, SUPPORTED_TEXT, certificate_mode, certificate_problem, platform_support, systemd_version
logging.getLogger('paramiko').setLevel(logging.CRITICAL)
ROOT = Path(__file__).resolve().parent
MAX_OUTPUT = 512 * 1024
HELPER = '/usr/local/sbin/tg-bark-control'
LOGIN_HELPER = '/usr/local/sbin/tg-bark-login'
def console_sources():
    """Everything install_console.py needs, as (local path, relative path) pairs."""
    from install_console import COPY_DIRS, COPY_FILES
    sources=[]
    for name in COPY_FILES:
        path=ROOT/name
        if path.is_symlink(): raise RemoteError('unsafe_bundle')
        if path.is_file(): sources.append((path,name))
    for directory in COPY_DIRS:
        for path in sorted((ROOT/directory).rglob('*')):
            if '__pycache__' in path.parts: continue
            if path.is_symlink(): raise RemoteError('unsafe_bundle')
            # control.py / login_bridge.py live once at the repository root.
            if path.is_file() and not (directory=='bundle' and path.name in ('control.py','login_bridge.py')):
                sources.append((path,path.relative_to(ROOT).as_posix()))
    names={relative for _,relative in sources}
    if not {'install_console.py','install_remote.py','control.py','login_bridge.py','bundle/relay.py','static/app.js','deploy/nginx.conf'}<=names:
        raise RemoteError('installer_unavailable')
    return sources
class RemoteError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
CONSOLE_URL_RE = re.compile(r'https://(\[[0-9A-Fa-f:]{2,45}\]|[0-9.]{7,15}):[0-9]{1,5}')
BARK_URL_RE = re.compile(r'https://(?:\[[0-9A-Fa-f:]{2,45}\]|[0-9.]{7,15})(?::[0-9]{1,5})?')
FINGERPRINT_RE = re.compile(r'SHA256:[A-Za-z0-9+/=_-]{1,64}')
def fingerprint_of(key):
    return 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
def validate_endpoint(data):
    if not isinstance(data, dict): raise RemoteError('invalid_target')
    try:
        host = str(ipaddress.ip_address(str(data.get('host', '')).strip()))
        ip = ipaddress.ip_address(host)
        if not ip.is_global or ip.is_multicast or ip.is_unspecified: raise ValueError()
        port = data.get('port', 22)
        if isinstance(port, bool) or not str(port).isdigit(): raise ValueError()
        port = int(port)
        if not 1 <= port <= 65535 or data.get('username', 'root') != 'root': raise ValueError()
    except (ValueError, TypeError): raise RemoteError('invalid_target') from None
    return host, port
def validate_fingerprint(value):
    if not isinstance(value, str) or not FINGERPRINT_RE.fullmatch(value): raise RemoteError('fingerprint_required')
    return value
def probe_fingerprint(host, port):
    """Read the host key without authenticating, so it can be confirmed before any password is sent."""
    transport = None
    try:
        sock = socket.create_connection((host, port), timeout=12)
        transport = paramiko.Transport(sock)
        transport.banner_timeout = 15
        transport.start_client(timeout=15)
        return fingerprint_of(transport.get_remote_server_key())
    except Exception: raise RemoteError('ssh_connect_failed') from None
    finally:
        if transport is not None: transport.close()
class HostKeyMismatch(paramiko.SSHException):
    pass
class PinnedHostKey(paramiko.MissingHostKeyPolicy):
    """Abort the handshake before authentication unless the key matches the confirmed fingerprint."""
    def __init__(self, expected):
        self.expected = expected
    def missing_host_key(self, client, hostname, key):
        if fingerprint_of(key) != self.expected: raise HostKeyMismatch('host key mismatch')
def validate_target(data):
    host, port = validate_endpoint(data)
    try:
        password = data.get('password')
        if not isinstance(password, str) or not 1 <= len(password) <= 512 or '\x00' in password: raise ValueError()
    except (ValueError, TypeError): raise RemoteError('invalid_target') from None
    return host, port, password
PREFLIGHT = r'''printf 'uid='; id -u
printf 'machine='; uname -m
awk -F= '/^(ID|VERSION_ID|ID_LIKE|PRETTY_NAME)=/ {gsub(/"/,"",$2);print $1 "=" $2}' /etc/os-release
printf 'systemd='; systemctl --version 2>/dev/null | head -n 1
printf 'free_kb='; df -Pk / | awk 'NR==2 {print $4}'
for spec in 0050 01BB; do
 if awk -v p="$spec" '$4=="0A" && $2 ~ (":" p "$") {found=1} END {exit !found}' /proc/net/tcp /proc/net/tcp6 2>/dev/null; then printf 'port_%s=busy\n' "$spec"; else printf 'port_%s=free\n' "$spec"; fi
done
owner=''
if command -v ss >/dev/null 2>&1; then owner=$(ss -ltnpH 'sport = :80' 2>/dev/null | sed -n 's/.*users:(("\([^"]*\)".*/\1/p' | head -n 1); fi
printf 'owner80=%s\n' "$owner"
if [ -e /var/lib/tg-bark-installer/state.json ] || [ -e /var/lib/tg-bark-console-installer/state.json ] || [ -e /opt/tg-bark-console/install_console.py ]; then printf 'ours=1\n'; else printf 'ours=0\n'; fi
if [ -e /opt/tg-bark-console/app.py ]; then printf 'console=1\n'; else printf 'console=0\n'; fi
if [ -e /opt/tg-bark-relay ] || [ -e /etc/tg-bark-relay ] || [ -e /etc/systemd/system/bark-server.service ] || [ -e /var/lib/bark-server ]; then printf 'existing=1\n'; else printf 'existing=0\n'; fi
'''
class SSH:
    def __init__(self, host, port, password, fingerprint):
        self.host, self.port = host, port
        expected = validate_fingerprint(fingerprint)
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(PinnedHostKey(expected))
        try:
            self.client.connect(hostname=host, port=port, username='root', password=password, allow_agent=False, look_for_keys=False, timeout=12, banner_timeout=15, auth_timeout=15)
            transport = self.client.get_transport(); transport.set_keepalive(20)
            handler = getattr(transport,'auth_handler',None)
            if handler is not None and hasattr(handler,'password'):handler.password=None
            self.fingerprint = fingerprint_of(transport.get_remote_server_key())
            if self.fingerprint != expected: raise HostKeyMismatch('host key mismatch')
        except HostKeyMismatch:
            self.close(); raise RemoteError('fingerprint_mismatch') from None
        except paramiko.AuthenticationException:
            self.close(); raise RemoteError('ssh_auth_failed') from None
        except Exception:
            self.close(); raise RemoteError('ssh_connect_failed') from None
    def close(self): self.client.close()
    def channel(self, command):
        try:
            t = self.client.get_transport()
            if t is None or not t.is_active(): raise RemoteError('ssh_disconnected')
            channel = t.open_session(timeout=15); channel.exec_command(command)
            return channel
        except RemoteError: raise
        except Exception: raise RemoteError('ssh_disconnected') from None
    def capture(self, command, payload=None, timeout=60):
        ch = self.channel(command); chunks=[]; count=0; deadline=time.monotonic()+timeout
        try:
            if payload is not None: ch.sendall((json.dumps(payload,ensure_ascii=False)+'\n').encode())
            ch.shutdown_write()
            while True:
                if time.monotonic()>deadline: raise RemoteError('operation_timeout')
                if ch.recv_ready():
                    part=ch.recv(32768); count+=len(part)
                    if count>MAX_OUTPUT: raise RemoteError('invalid_helper_response')
                    chunks.append(part)
                if ch.recv_stderr_ready(): ch.recv_stderr(32768)
                if ch.exit_status_ready() and not ch.recv_ready() and not ch.recv_stderr_ready(): break
                time.sleep(.02)
            if ch.recv_exit_status()!=0: raise RemoteError('remote_command_failed')
            return b''.join(chunks).decode('utf-8','replace')
        except RemoteError: raise
        except Exception: raise RemoteError('ssh_disconnected') from None
        finally: ch.close()
    @staticmethod
    def redeploy(f):
        return f.get('existing')=='1' and f.get('ours')=='1'
    @classmethod
    def existing_check(cls, f):
        if f.get('existing')=='0':return {'name':'existing','ok':True,'message':'全新服务器：将安装 Bark、转发程序和网页控制台'}
        if cls.redeploy(f):
            what='更新已有控制台' if f.get('console')=='1' else '补装网页控制台'
            return {'name':'existing','ok':True,'message':'检测到本项目之前的安装：保留 Bark、转发程序和 Telegram 登录，'+what+'，并重新生成管理员密码'}
        return {'name':'existing','ok':False,'message':'已有不是本项目安装的 Bark / 转发服务，为避免覆盖已停止'}
    @staticmethod
    def certificate_check(f):
        used={port for port,key in ((80,'port_0050'),(443,'port_01BB')) if f.get(key)!='free'}
        owner=f.get('owner80','').strip()[:32]
        mode=certificate_mode(used,owner)
        return {'name':'ports','ok':mode is not None,'message':CERT_MODE_TEXT[mode] if mode else certificate_problem(owner)}
    def preflight(self):
        text=self.capture(PREFLIGHT,timeout=25)
        f=dict(line.split('=',1) for line in text.splitlines() if '=' in line)
        system=platform_support(f,f.get('machine',''))
        return [
            {'name':'root','ok':f.get('uid')=='0','message':'root 权限'},
            {'name':'os','ok':system['ok'],'message':system['name']+('' if system['ok'] else '（支持：'+SUPPORTED_TEXT+'）')},
            {'name':'architecture','ok':f.get('machine') in BARK_ASSETS,'message':'x86_64 或 ARM64 架构'},
            {'name':'systemd','ok':systemd_version(f.get('systemd',''))>=MIN_SYSTEMD,'message':'systemd '+str(MIN_SYSTEMD)+' 或更高'},
            self.certificate_check(f) if not self.redeploy(f) else {'name':'ports','ok':True,'message':'沿用已有的证书和端口'},
            self.existing_check(f),
            {'name':'disk','ok':f.get('free_kb','').isdigit() and int(f['free_kb'])>=600*1024,'message':'至少 600 MB 可用磁盘'}]
    def control(self, action, payload):
        text=self.capture(HELPER,{'action':action,'payload':payload},timeout=300 if action in ('save','activate','service') else 40)
        try:
            data=json.loads(text)
            if not isinstance(data,dict) or not isinstance(data.get('ok'),bool): raise ValueError()
            return data
        except (ValueError,TypeError): raise RemoteError('invalid_helper_response') from None
    def login(self): return RemoteLogin(self.channel(LOGIN_HELPER))
    def install(self, job_id, progress):
        """Install Bark, the relay and this web console on the target; return its console address and password."""
        if not re.fullmatch(r'[a-f0-9]{32}',job_id): raise RemoteError('invalid_job')
        sources=console_sources()
        base='/root/tg-bark-web-install/'+job_id
        sftp=self.client.open_sftp()
        try:
            def mkdir(path):
                try:
                    attrs=sftp.lstat(path)
                    if not stat.S_ISDIR(attrs.st_mode): raise RemoteError('unsafe_remote_path')
                except OSError as exc:
                    if getattr(exc,'errno',None)==2: sftp.mkdir(path,mode=0o700)
                    else: raise
                sftp.chmod(path,0o700)
            mkdir('/root/tg-bark-web-install'); mkdir(base)
            made={base}
            for source,relative in sources:
                target=base+'/'+relative; directory=base
                for part in relative.split('/')[:-1]:
                    directory+='/'+part
                    if directory not in made: mkdir(directory); made.add(directory)
                try:
                    attrs=sftp.lstat(target)
                    if not stat.S_ISREG(attrs.st_mode): raise RemoteError('unsafe_remote_path')
                except OSError as exc:
                    if getattr(exc,'errno',None)!=2: raise
                sftp.put(str(source),target); sftp.chmod(target,0o600)
        except RemoteError: raise
        except Exception: raise RemoteError('upload_failed') from None
        finally: sftp.close()
        self.capture('command -v python3 >/dev/null 2>&1 || { if command -v apt-get >/dev/null 2>&1; then DEBIAN_FRONTEND=noninteractive apt-get update >/dev/null 2>&1 && DEBIAN_FRONTEND=noninteractive apt-get install -y python3 >/dev/null 2>&1; else dnf -y install python3 >/dev/null 2>&1; fi; }',timeout=300)
        command='/usr/bin/python3 -u -B '+shlex.quote(base+'/install_console.py')+' --host '+shlex.quote(self.host)+' --result-json --reset-password'
        ch=self.channel(command)
        buffer=b''; deadline=time.monotonic()+2400; result={}; failed=False
        try:
            ch.shutdown_write()
            while True:
                if time.monotonic()>deadline: raise RemoteError('installation_timeout')
                if ch.recv_ready():
                    buffer+=ch.recv(16384)
                    if len(buffer)>MAX_OUTPUT: raise RemoteError('invalid_installer_response')
                    while b'\n' in buffer:
                        line,buffer=buffer.split(b'\n',1)
                        try: event=json.loads(line)
                        except ValueError: continue
                        if isinstance(event,dict): failed=self.installer_event(event,progress,result) or failed
                if ch.recv_stderr_ready(): ch.recv_stderr(32768)
                if ch.exit_status_ready() and not ch.recv_ready() and not ch.recv_stderr_ready(): break
                time.sleep(.05)
            if failed or ch.recv_exit_status()!=0 or 'console_url' not in result: raise RemoteError('installation_failed')
            return result
        except RemoteError: raise
        except Exception: raise RemoteError('ssh_disconnected') from None
        finally: ch.close()
    def installer_event(self, event, progress, result):
        """Handle one JSON line from install_console.py --result-json; True when it reports failure."""
        kind=event.get('event')
        if kind=='progress':
            step=str(event.get('step','')); message=str(event.get('message',''))
            if re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',step) and len(message)<=500: progress({'step':step,'message':message})
        elif kind=='console_preflight' and not event.get('ok'):
            for check in (event.get('checks') or [])[:20]:
                if isinstance(check,dict) and not check.get('ok'): progress({'step':'preflight','message':'未通过：'+str(check.get('message',''))[:300]})
            return True
        elif kind=='error':
            progress({'step':'error','message':str(event.get('message','安装未完成。'))[:300]}); return True
        elif kind=='complete':
            url=event.get('bark_url')
            if isinstance(url,str) and BARK_URL_RE.fullmatch(url): result['bark_url']=url
        elif kind=='console_ready':
            url,password,bark=event.get('url'),event.get('password'),event.get('bark_url')
            match=CONSOLE_URL_RE.fullmatch(url) if isinstance(url,str) else None
            if not match or match.group(1).strip('[]')!=self.host: return True
            if password is not None and not (isinstance(password,str) and re.fullmatch(r'[A-Za-z0-9_-]{16,128}',password)): return True
            result.update(console_url=url,admin_password=password)
            if isinstance(bark,str) and BARK_URL_RE.fullmatch(bark): result['bark_url']=bark
        return False
class RemoteLogin:
    def __init__(self, channel):
        self.channel=channel; self.buffer=b''; self.phase='start'
    def close(self): self.channel.close()
    def exchange(self,payload):
        try:
            self.channel.sendall((json.dumps(payload,ensure_ascii=False)+'\n').encode())
            deadline=time.monotonic()+75
            while time.monotonic()<deadline:
                if b'\n' in self.buffer:
                    line,self.buffer=self.buffer.split(b'\n',1); data=json.loads(line)
                    if not isinstance(data,dict): raise RemoteError('invalid_helper_response')
                    event=data.get('event','')
                    if event!='error' or not data.get('retryable'): self.phase=event
                    if event=='authorized' or (event=='error' and not data.get('retryable')): self.close()
                    return data
                if self.channel.recv_ready():
                    self.buffer+=self.channel.recv(8192)
                    if len(self.buffer)>32768: raise RemoteError('invalid_helper_response')
                if self.channel.recv_stderr_ready(): self.channel.recv_stderr(8192)
                if self.channel.exit_status_ready() and not self.channel.recv_ready() and b'\n' not in self.buffer: raise RemoteError('login_interrupted')
                time.sleep(.02)
            raise RemoteError('operation_timeout')
        except RemoteError:
            self.close(); raise
        except Exception:
            self.close(); raise RemoteError('login_interrupted') from None
