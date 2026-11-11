"""Isolated Telegram authorization bridge; JSON lines, never reuses a live session."""
import asyncio, fcntl, json, logging, os, re, secrets, shutil, signal, sys, time
from pathlib import Path
from telethon import TelegramClient, errors, functions
import control
logging.disable(logging.CRITICAL)
TIMEOUT=600

class InputError(ValueError):
    """Malformed caller input, distinct from Telegram RPC/runtime errors."""
    pass

def emit(event,**fields):
    print(json.dumps(dict(event=event,**fields),ensure_ascii=False),flush=True)

def scrub_expired(parent):
    now=time.time()
    for path in parent.iterdir():
        if re.fullmatch(r'[0-9a-f]{32}',path.name) and not path.is_symlink() and path.is_dir():
            try:
                if now-path.stat().st_mtime>1800:shutil.rmtree(path)
            except OSError:pass

async def main():
    os.umask(0o077)
    if os.geteuid()!=0 or len(sys.argv)!=1:
        emit('error',code='permission_denied',message='助手调用方式不正确。',retryable=False);return
    control.private_dir(control.LOCK.parent)
    lock=open(control.LOCK.parent/'login.lock','a');os.chmod(lock.name,0o600)
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        emit('error',code='busy',message='已有 Telegram 登录正在进行，请完成或取消后重试。',retryable=False);lock.close();return
    reader=asyncio.StreamReader(limit=32768)
    protocol=asyncio.StreamReaderProtocol(reader)
    transport,_=await asyncio.get_running_loop().connect_read_pipe(lambda:protocol,sys.stdin.buffer)
    deadline=time.monotonic()+TIMEOUT
    async def receive():
        remain=deadline-time.monotonic()
        if remain<=0:raise asyncio.TimeoutError()
        try:line=await asyncio.wait_for(reader.readline(),remain)
        except ValueError:raise InputError() from None
        if not line:raise EOFError()
        if len(line)>32768:raise InputError()
        try:value=json.loads(line)
        except (ValueError,TypeError):raise InputError() from None
        if not isinstance(value,dict):raise InputError()
        return value
    client=None;stage=None;keep=False
    try:
        initial=await receive();env=control.read_env()
        if set(initial)-{'api_id','api_hash','phone'}:raise InputError()
        raw_id=initial.get('api_id') or env.get('TG_API_ID','0')
        if isinstance(raw_id,bool):raise InputError()
        try:api_id=int(raw_id)
        except (ValueError,TypeError,OverflowError):raise InputError() from None
        api_hash=initial.get('api_hash') or env.get('TG_API_HASH','');phone=initial.get('phone','')
        if not 0<api_id<2**31 or not isinstance(api_hash,str) or not re.fullmatch(r'[0-9a-fA-F]{32}',api_hash):
            emit('error',code='api_invalid',message='请填写有效的 Telegram API ID 和 API Hash。',retryable=False);return
        if not isinstance(phone,str):raise InputError()
        phone=phone.replace(' ','').replace('-','')
        if not re.fullmatch(r'\+[1-9][0-9]{6,14}',phone):
            emit('error',code='phone_invalid',message='手机号需包含国家区号，例如 +44…。',retryable=False);return
        parent=control.AGENT_STATE/'pending';control.private_dir(parent);scrub_expired(parent)
        ticket=secrets.token_hex(16);stage=parent/ticket;stage.mkdir(mode=0o700)
        client=TelegramClient(str(stage/'telegram'),api_id,api_hash,use_ipv6=env.get('TG_USE_IPV6','0')=='1',flood_sleep_threshold=0,request_retries=3,raise_last_call_error=True,connection_retries=1,auto_reconnect=False,device_model='Bark Notification Relay',system_version='Debian 12',app_version='1.0')
        await asyncio.wait_for(client.connect(),20)
        sent=await asyncio.wait_for(client.send_code_request(phone),30)
        emit('code_required')
        logged_in=False;need_password=False
        for attempt in range(5):
            request=await receive()
            if set(request)!={'code'} or not isinstance(request['code'],str) or not re.fullmatch(r'[0-9]{3,10}',request['code'].replace(' ','')):
                emit('error',code='invalid_code',message='请输入 Telegram 发来的数字验证码。',retryable=True);continue
            try:
                await asyncio.wait_for(client.sign_in(phone=phone,code=request['code'].replace(' ',''),phone_code_hash=sent.phone_code_hash),30)
                logged_in=True;break
            except errors.SessionPasswordNeededError:
                need_password=True;break
            except errors.PhoneCodeInvalidError:
                emit('error',code='invalid_code',message='验证码不正确，请重试。',retryable=True)
            except errors.PhoneCodeExpiredError:
                emit('error',code='code_expired',message='验证码已过期，请重新开始登录。',retryable=False);return
        if need_password:
            emit('password_required')
            for attempt in range(5):
                request=await receive()
                if set(request)!={'password'} or not isinstance(request['password'],str) or not 1<=len(request['password'])<=512:
                    emit('error',code='invalid_password',message='请输入 Telegram 两步验证密码。',retryable=True);continue
                try:
                    await asyncio.wait_for(client.sign_in(password=request['password']),30)
                    logged_in=True;request.clear();break
                except errors.PasswordHashInvalidError:
                    request.clear();emit('error',code='invalid_password',message='两步验证密码不正确，请重试。',retryable=True)
        if not logged_in:
            emit('error',code='attempt_limit',message='尝试次数过多，请重新开始登录。',retryable=False);return
        await asyncio.wait_for(client(functions.updates.GetStateRequest()),20)
        try:await asyncio.wait_for(client.get_dialogs(limit=200),20)
        except (asyncio.TimeoutError,errors.RPCError):pass
        await asyncio.wait_for(client.disconnect(),10);client=None
        data={'authorized':True,'created':time.time(),'api_id':api_id,'api_hash':api_hash}
        control.atomic_bytes(stage/'credentials.json',json.dumps(data).encode())
        for p in stage.iterdir():
            if p.is_file():p.chmod(0o600)
        keep=True;emit('authorized',ticket=ticket)
    except EOFError:pass
    except asyncio.CancelledError:raise
    except asyncio.TimeoutError:emit('error',code='timeout',message='登录等待超时，请重新开始。',retryable=False)
    except errors.FloodWaitError as exc:emit('error',code='rate_limited',message='Telegram 暂时限制登录请求，请稍后再试。',retryable=False,retry_after=min(int(exc.seconds),86400))
    except InputError:emit('error',code='request_invalid',message='登录请求格式不正确。',retryable=False)
    except errors.PhoneNumberInvalidError:emit('error',code='phone_invalid',message='Telegram 不接受这个手机号，请核对国家区号。',retryable=False)
    except Exception:emit('error',code='telegram_login_failed',message='Telegram 登录未完成，请稍后重试。',retryable=False)
    finally:
        if client is not None:
            try:await asyncio.wait_for(client.disconnect(),5)
            except Exception:pass
        if stage is not None and not keep:
            try:shutil.rmtree(stage)
            except OSError:pass
        transport.close();lock.close()

if __name__=='__main__':
    try:asyncio.run(main())
    except (KeyboardInterrupt,BrokenPipeError):pass
