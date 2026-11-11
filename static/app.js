'use strict';
(() => {
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const state = { account: 'main', accounts: [], csrf: '', authenticated: false, view: 'overview', status: null, settingsLoaded: false, chats: [], job: null, step: 1, poll: null, localTicket: null, remoteTicket: null, tg: {local: null, remote: null} };
const defaults = {account_label:'',bark_url:'',sound:'tri_tone',channels_enabled:true,private_enabled:true,quiet_windows:[['00:00','00:10'],['08:00','08:10']],all_message_group_ids:[],quiet_mode:'drop',monitor_enabled:true};
const titles = {overview:'当前服务',deploy:'部署新服务器',settings:'通知设置'};
let toastTimer;
function text(id, value) { const element = document.getElementById(id); if (element) element.textContent = value == null ? '—' : String(value); }
function message(id, value, kind = '') { const element = document.getElementById(id); if (!element) return; element.textContent = value || ''; element.className = 'form-message' + (kind ? ' ' + kind : ''); }
function toast(value) { clearTimeout(toastTimer); text('toast',value); $('#toast').hidden=false; toastTimer=setTimeout(()=>{$('#toast').hidden=true;},4000); }
function globalMessage(value, kind='') { const element=$('#global-message'); element.textContent=value; element.hidden=!value; element.className='global-message'+(kind?' '+kind:''); }
function errorMessage(data) { if (typeof data?.error?.message==='string') return data.error.message; if (typeof data?.detail==='string') return data.detail; if (typeof data?.message==='string') return data.message; return '操作未完成，请检查配置后重试。'; }
function accountUrl(path) {if(state.account==='main'||!/^\/api\/(?:local\/(?!accounts)|session$)/.test(path))return path;return path+(path.includes('?')?'&':'?')+'account='+encodeURIComponent(state.account);}
async function api(path, options={}) {
 const {body, method=body===undefined?'GET':'POST'}=options;
 const longMutation=method==='POST'&&/^\/api\/(?:local|deployments\/[^/]+)\/(?:settings|activate|service)$/.test(path);
 const controller=new AbortController(); const timeout=setTimeout(()=>controller.abort(),longMutation?320000:135000);
 try {
  const headers={'Accept':'application/json'};
  if(body!==undefined) headers['Content-Type']='application/json';
  if(method!=='GET' && state.csrf) headers['X-CSRF-Token']=state.csrf;
  const response=await fetch(accountUrl(path),{method,headers,body:body===undefined?undefined:JSON.stringify(body),credentials:'same-origin',cache:'no-store',signal:controller.signal});
  let data; try {data=await response.json();} catch (_) {data={};}
  if(response.status===401 && path!=='/api/login') showLogin('登录已过期，请重新登录。');
  if(!response.ok || data.ok===false || data.event==='error') {const err=new Error(errorMessage(data));err.data=data;err.status=response.status;throw err;}
  return data;
 } catch(err) {
  if(err.name==='AbortError') throw new Error('请求等待超时。请刷新运行状态，确认结果后再重试。');
  if(err instanceof TypeError) throw new Error('暂时无法连接控制台，请检查网络后重试。');
  throw err;
 } finally {clearTimeout(timeout);}
}
async function busy(button, action) { if(button.disabled) return; button.disabled=true;button.classList.add('busy-indicator');try {return await action();} finally {button.disabled=false;button.classList.remove('busy-indicator');} }
function showLogin(reason='') {
 state.authenticated=false;state.csrf='';state.localTicket=null;state.remoteTicket=null;state.tg={local:null,remote:null};clearTimeout(state.poll);state.job=null;state.settingsLoaded=false;
 $$('input[type="password"]').forEach(input=>{input.value='';});
 $('#app-shell').hidden=true;$('#login-screen').hidden=false;message('login-error',reason);
}
async function enterApp(session) {
 state.authenticated=true;state.csrf=session.csrf||state.csrf;$('#login-screen').hidden=true;$('#app-shell').hidden=false;message('login-error','');
 route(location.hash.slice(1) || 'overview');
 await loadAccounts();
 await Promise.allSettled([loadStatus(true),loadChats()]);
 if(session.telegram&&['code_required','password_required','authorized'].includes(session.telegram.event)) {
  telegramEvent('local',session.telegram);$('.account-details').open=true;
  if(!session.deployments?.length)route('settings');
 }
 restoreDeployment(session.deployments);
}
function route(view) {
 if(!titles[view]) view='overview';state.view=view;
 $$('.view').forEach(element=>{element.hidden=element.id!=='view-'+view;});
 $$('.nav-item').forEach(element=>element.classList.toggle('active',element.dataset.view===view));
 text('breadcrumb-title',titles[view]);$('#account-bar').hidden=view==='deploy';
 if(location.hash!=='#'+view) history.replaceState(null,'','#'+view);
 if(view==='overview' && state.authenticated) loadStatus().catch(()=>{});
}
function formatTime(value) { if(!value)return '暂无记录'; const date=new Date(Number(value)*1000); if(Number.isNaN(date.getTime()))return '—';return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(date); }
function duration(seconds) { if(!Number.isFinite(Number(seconds)))return '—';const s=Math.max(0,Number(seconds));if(s>=86400)return Math.floor(s/86400)+' 天 '+Math.floor(s%86400/3600)+' 小时';if(s>=3600)return Math.floor(s/3600)+' 小时 '+Math.floor(s%3600/60)+' 分钟';return Math.floor(s/60)+' 分钟'; }
function renderStatus(data, fill=false) {
 if(data.account&&data.account!==state.account)return;
 state.status=data;const service=data.service||{},health=data.health||{},settings=data.settings||{};
 const current=state.accounts.find(a=>a.id===(data.account||'main'));if(current){current.active=service.active;current.telegram_configured=!!data.telegram_configured;current.label=settings.account_label||'';renderAccounts();}
 const active=service.active==='active'||service.active===true;
 const badge=$('#service-badge');badge.textContent=active?'● 运行中':'● 已暂停 / 未启动';badge.className='badge '+(active?'success':'neutral');
 text('current-host',location.hostname.replace(/^\[|\]$/g,''));
 text('service-uptime',active?duration(health.uptime):'—');text('last-push',formatTime(health.last_delivery_success_at));
 text('auto-restart',service.enabled===true||service.enabled==='enabled'?'已开启':'未开启');
 const fresh=Number.isFinite(Number(health.updated))&&Number(health.updated)>0&&Date.now()/1000-Number(health.updated)<90&&(!health.pid||Number(health.pid)===Number(service.pid));const rpcOk=active&&fresh&&health.rpc_status==='ok';text('telegram-health',rpcOk?'连接正常':active&&!fresh?'等待最新运行状态':active?'正在连接或等待恢复':data.telegram_configured?'已配置，服务未运行':'尚未登录');
 $('#pipeline-telegram').className='pipeline-dot '+(rpcOk?'good':active?'pending':'bad');
 const pending=Number(health.queue_pending||0);text('queue-health',pending===0?'没有等待中的消息':pending+' 条消息等待处理');$('#pipeline-queue').className='pipeline-dot '+(pending===0?'good':'pending');
 text('bark-health',settings.bark_key_configured?'已绑定接收设备':'尚未绑定接收设备');$('#pipeline-bark').className='pipeline-dot '+(settings.bark_key_configured?'good':'pending');
 const windows=Array.isArray(settings.quiet_windows)?settings.quiet_windows:[];text('quiet-summary',windows.length?windows.map(pair=>pair.join('–')).join(' / ')+(settings.quiet_mode==='defer'?' · 结束后补发':' · 期间跳过'):'未设置安静时段');const dep=data.deployment||{};const depName=(dep.release?'v'+dep.release:'未知版本')+(dep.source?'（'+dep.source+'）':'');text('code-note',dep.consistent?'ⓘ 程序版本 '+depName+'，已部署的转发程序和配置助手与源码一致。':dep.drift&&dep.drift.length?'⚠ 程序版本 '+depName+'，以下已部署文件与源码不一致：'+dep.drift.join('、')+'。请运行 sync_local.py 同步。':'ⓘ 暂无安装记录，无法校验已部署程序的版本。');text('monitor-note',settings.monitor_enabled===false?'ⓘ 故障与恢复提醒已关闭，运行状态仅在这里查看。':'ⓘ 故障与恢复提醒已开启：转发服务异常时会推送到手机，恢复后再通知一次。');
 text('rule-private',settings.private_enabled===false?'已关闭':'已开启');text('rule-channels',settings.channels_enabled===false?'已关闭':'已开启');
 const groups=Array.isArray(settings.all_message_group_ids)?settings.all_message_group_ids:[];text('rule-groups',groups.length?groups.length+' 个指定群':'尚未添加');
 const toggle=$('#service-toggle');toggle.dataset.operation=active?'stop':'start';toggle.textContent=active?'暂停转发':'启用转发';
 text('overview-updated','更新于 '+new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date()));
 if(fill||!state.settingsLoaded) {fillSettings('local',settings);state.settingsLoaded=true;const f=$('#local-tg-start');if(f){f.elements.api_id.value=settings.api_id||'';f.elements.api_hash.placeholder=settings.api_hash_configured?'留空使用现有 API Hash':'填写 API Hash';f.elements.api_hash.required=!settings.api_hash_configured;}}
}
async function loadStatus(fill=false) {try{const result=await api('/api/local/status');renderStatus(result,fill);globalMessage('');return result;}catch(err){globalMessage(err.message);throw err;} }
async function loadChats() {try{const result=await api('/api/local/chats');state.chats=(result.chats||[]).filter(chat=>Number(chat.id)<0);renderChats('local',state.chats);}catch(_){/* Manual IDs remain available. */} }
function settingsMarkup(scope) {
 return '<h3 class="settings-section-title">账号名称</h3><label class="field">显示在通知标题中，例如【工作号】；只有一个账号时可以留空<input name="account_label" maxlength="20" autocomplete="off" placeholder="例如 工作号"></label>'+
 '<h3 class="settings-section-title">Bark 接收设备</h3><p class="settings-section-description">填入接收手机生成的地址和推送 Key。</p>'+
 '<label class="field">Bark 服务器地址<input name="bark_url" type="url" required placeholder="https://你的服务器地址" autocomplete="off" spellcheck="false" maxlength="300"></label>'+
 '<label class="field">推送 Key 或完整链接<input name="bark_key" type="password" autocomplete="off" placeholder="'+(scope==='local'?'留空保留现有 Key':'粘贴手机 Bark 生成的推送链接或 Key')+'" maxlength="512"><small>'+(scope==='local'?'密钥已保存时不会回显。':'先在手机 Bark 的服务器列表中添加上方地址。')+'</small></label>'+
 '<label class="field">提示音名称<input name="sound" list="'+scope+'-sounds" value="tri_tone" required pattern="(?:[A-Za-z0-9_]|-){1,64}" maxlength="64"><datalist id="'+scope+'-sounds"><option value="tri_tone">三全音</option><option value="bell">铃声</option><option value="default">默认</option></datalist><small>自定义提示音需要先导入手机 Bark；三全音使用 tri_tone。</small></label>'+
 '<h3 class="settings-section-title">提醒范围</h3>'+
 '<div class="toggle-row"><div class="toggle-copy"><strong>个人私聊</strong><p>提醒用户和机器人发来的私聊消息。</p></div><label class="switch"><input name="private_enabled" type="checkbox" checked aria-label="开启个人私聊提醒"><span></span></label></div>'+
 '<div class="toggle-row"><div class="toggle-copy"><strong>未静音频道</strong><p>跟随 Telegram 频道的通知设置。</p></div><label class="switch"><input name="channels_enabled" type="checkbox" checked aria-label="开启未静音频道提醒"><span></span></label></div>'+
 '<h3 class="settings-section-title">指定群 · 全部新消息</h3><p class="settings-section-description">从已缓存聊天中选择，或填写群 ID；规则仅对群组生效，不补发历史消息。</p>'+
 '<div class="group-selector" id="'+scope+'-group-selector"></div><label class="field">群 ID（每行一个，也可用逗号分隔）<textarea name="all_message_group_ids" rows="2" placeholder="例如 -123456789" spellcheck="false"></textarea></label>'+
 '<h3 class="settings-section-title">安静时段</h3><p class="settings-section-description">使用北京时间；结束时间可填 24:00，表示当天结束。</p><div class="quiet-controls" id="'+scope+'-quiet-rows"></div><button type="button" class="text-button quiet-add" data-quiet-add="'+scope+'">＋ 添加时段</button>'+
 '<label class="field field-gap">安静时段内收到的消息<select name="quiet_mode"><option value="drop">直接跳过，结束后不补发</option><option value="defer">暂存，安静时段结束后补发</option></select><small>补发只针对 24 小时内的消息。</small></label>'+
 '<h3 class="settings-section-title">故障提醒</h3>'+
 '<div class="toggle-row"><div class="toggle-copy"><strong>故障与恢复提醒</strong><p>转发服务连续两次检查异常时通过 Bark 提醒，恢复后再通知一次。</p></div><label class="switch"><input name="monitor_enabled" type="checkbox" checked aria-label="开启故障与恢复提醒"><span></span></label></div>';
}
function addQuiet(scope,pair=['00:00','00:10']) {
 const container=$('#'+scope+'-quiet-rows');if(container.children.length>=8){toast('最多添加 8 个安静时段');return;}
 const row=document.createElement('div');row.className='quiet-window';
 const start=document.createElement('input');start.type='time';start.required=true;start.value=pair[0];start.setAttribute('aria-label','安静时段开始时间');
 const end=document.createElement('input');end.type='text';end.required=true;end.value=pair[1];end.maxLength=5;end.placeholder='HH:mm';end.autocomplete='off';end.pattern='(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)';end.title='结束时间使用 HH:mm，可填 24:00 表示当天结束';end.setAttribute('aria-label','安静时段结束时间（可填24:00）');
 const sep=document.createElement('span');sep.textContent='至';const remove=document.createElement('button');remove.type='button';remove.className='quiet-remove';remove.textContent='×';remove.setAttribute('aria-label','删除这个安静时段');remove.addEventListener('click',()=>row.remove());
 row.append(start,sep,end,remove);container.append(row);
}
function fillSettings(scope,settings={}) {
 const f=$('#'+scope+'-settings'),s={...defaults,...settings};
 f.elements.account_label.value=s.account_label||'';f.elements.bark_url.value=s.bark_url||'';f.elements.bark_key.value='';f.elements.bark_key.required=scope==='remote'&&!s.bark_key_configured;f.elements.bark_key.placeholder=s.bark_key_configured?'已配置，留空保留现有 Key':'粘贴手机 Bark 的推送链接或 Key';
 f.elements.sound.value=s.sound||'tri_tone';f.elements.channels_enabled.checked=s.channels_enabled!==false;f.elements.private_enabled.checked=s.private_enabled!==false;f.elements.monitor_enabled.checked=s.monitor_enabled!==false;f.elements.quiet_mode.value=s.quiet_mode==='defer'?'defer':'drop';f.elements.all_message_group_ids.value=(s.all_message_group_ids||[]).join('\n');
 $('#'+scope+'-quiet-rows').replaceChildren();(s.quiet_windows||[]).forEach(pair=>addQuiet(scope,pair));
 if(scope==='local')renderChats(scope,state.chats);
}
function readGroupIds(value) {const values=value.trim()?value.trim().split(/[\s,，]+/):[];if(values.some(v=>!/^-\d+$/.test(v)||!Number.isSafeInteger(Number(v))))throw new Error('群 ID 请填写负整数，每行一个或用逗号分隔。');return [...new Set(values.map(Number))];}
function renderChats(scope,chats) {
 const root=$('#'+scope+'-group-selector');root.replaceChildren();let selected=[];try{selected=readGroupIds($('#'+scope+'-settings').elements.all_message_group_ids.value);}catch(_){}
 chats.forEach(chat=>{const row=document.createElement('label');row.className='group-option';const input=document.createElement('input');input.type='checkbox';input.checked=selected.includes(Number(chat.id));input.dataset.chatId=String(chat.id);const name=document.createElement('span');name.textContent=chat.name||'未命名群';const id=document.createElement('small');id.textContent=String(chat.id);input.addEventListener('change',()=>{const f=$('#'+scope+'-settings');let ids;try{ids=new Set(readGroupIds(f.elements.all_message_group_ids.value));}catch(_){ids=new Set();}input.checked?ids.add(Number(chat.id)):ids.delete(Number(chat.id));f.elements.all_message_group_ids.value=[...ids].join('\n');});row.append(input,name,id);root.append(row);});
}
function readSettings(scope) {
 const f=$('#'+scope+'-settings');if(!f.reportValidity())throw new Error('请先完成标出的配置项。');
 let bark_url=f.elements.bark_url.value.trim().replace(/\/+$/,''),bark_key=f.elements.bark_key.value.trim();
 if(/^https:\/\//i.test(bark_key)){let parsed;try{parsed=new URL(bark_key);}catch(_){throw new Error('Bark 推送链接格式不正确。');}const parts=parsed.pathname.split('/').filter(Boolean);if(!parts.length||parsed.username||parsed.password||parsed.search||parsed.hash)throw new Error('请粘贴不含额外参数的 Bark 推送链接。');bark_url=parsed.origin;bark_key=decodeURIComponent(parts[0]);f.elements.bark_url.value=bark_url;}
 let url;try{url=new URL(bark_url);}catch(_){throw new Error('请填写完整的 HTTPS Bark 地址。');}if(url.protocol!=='https:'||url.username||url.password||url.search||url.hash)throw new Error('Bark 地址必须是没有附加参数的 HTTPS 地址。');
 const quiet_windows=$$('.quiet-window',$('#'+scope+'-quiet-rows')).map(row=>{const inputs=$$('input',row);if(!inputs[0].value||!inputs[1].value)throw new Error('请填写安静时段的开始和结束时间。');if(inputs[0].value===inputs[1].value)throw new Error('安静时段的开始和结束时间不能相同。');return [inputs[0].value,inputs[1].value];});
 return {account_label:f.elements.account_label.value.trim(),bark_url,bark_key,sound:f.elements.sound.value.trim(),channels_enabled:f.elements.channels_enabled.checked,private_enabled:f.elements.private_enabled.checked,monitor_enabled:f.elements.monitor_enabled.checked,quiet_mode:f.elements.quiet_mode.value,quiet_windows,all_message_group_ids:readGroupIds(f.elements.all_message_group_ids.value)};
}
function telegramMarkup(scope) {
 return '<form id="'+scope+'-tg-start" class="telegram-start-form"><div class="form-grid"><label class="field">App API ID<input name="api_id" type="number" min="1" required placeholder="数字 API ID" autocomplete="off"></label><label class="field">App API Hash<input name="api_hash" type="password" required placeholder="填写 API Hash" autocomplete="off" maxlength="128"></label><label class="field wide">Telegram 手机号<input name="phone" type="tel" required placeholder="+国家区号 手机号" autocomplete="off" maxlength="32"></label></div><p class="field-helper muted">API 信息可在 <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org</a> 获取。</p><div id="'+scope+'-tg-start-message" class="form-message" role="status"></div><button class="button primary" type="submit">发送登录验证码</button></form>'+
 '<div id="'+scope+'-tg-verify" class="verification-block" hidden><h3 id="'+scope+'-verify-title">输入登录验证码</h3><p id="'+scope+'-verify-note">请查看已登录的 Telegram 应用。</p><form id="'+scope+'-tg-code" class="code-form"><label class="field"><span id="'+scope+'-verify-label">验证码</span><input name="value" type="text" required autocomplete="off" inputmode="numeric" maxlength="128"></label><div id="'+scope+'-tg-code-message" class="form-message" role="alert"></div><button class="button primary" type="submit">继续验证</button><button type="button" class="text-button telegram-restart" data-tg-restart="'+scope+'">重新开始</button></form></div><div id="'+scope+'-tg-success" class="telegram-success" hidden><strong>✓ Telegram 登录已验证</strong><span>登录信息已安全保存在服务器，完成配置后即可启用。</span></div>';
}
function telegramBase(scope) {if(scope==='local')return '/api/local';if(!state.job)throw new Error('请先连接新服务器。');return '/api/deployments/'+encodeURIComponent(state.job.id);}
function resetTelegram(scope) {
 state.tg[scope]=null;state[scope+'Ticket']=null;$('#'+scope+'-tg-start').hidden=false;$('#'+scope+'-tg-verify').hidden=true;$('#'+scope+'-tg-success').hidden=true;$('#'+scope+'-tg-code').reset();message(scope+'-tg-start-message','');message(scope+'-tg-code-message','');if(scope==='local')$('#local-activate-wrap').hidden=true;
}
function telegramEvent(scope,result) {
 if(result.event==='authorized') {
  if(!result.ticket)throw new Error('登录验证已返回，但缺少激活凭证，请重新开始。');
  state[scope+'Ticket']=result.ticket;state.tg[scope]='authorized';$('#'+scope+'-tg-start').hidden=true;$('#'+scope+'-tg-verify').hidden=true;$('#'+scope+'-tg-success').hidden=false;
  if(scope==='local')$('#local-activate-wrap').hidden=false;else{setStep(4);api(telegramBase(scope)+'/chats').then(data=>renderChats('remote',(data.chats||[]).filter(c=>Number(c.id)<0))).catch(()=>{});}
  return;
 }
 if(!['code_required','password_required'].includes(result.event))throw new Error('登录状态暂不可用，请重新开始。');
 state.tg[scope]=result.event;$('#'+scope+'-tg-start').hidden=true;$('#'+scope+'-tg-verify').hidden=false;$('#'+scope+'-tg-success').hidden=true;
 const password=result.event==='password_required',input=$('#'+scope+'-tg-code').elements.value;
 text(scope+'-verify-title',password?'输入两步验证密码':'输入登录验证码');text(scope+'-verify-note',password?'你的账号已开启两步验证。密码仅用于这次登录。':'验证码通常发到已登录的 Telegram 应用。');text(scope+'-verify-label',password?'两步验证密码':'验证码');
 input.type=password?'password':'text';input.inputMode=password?'text':'numeric';input.value='';input.focus();
}
function bindTelegram(scope) {
 $('#'+scope+'-tg-start').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget;busy($('button[type="submit"]',f),async()=>{message(scope+'-tg-start-message','正在请求登录验证…','info');try{const body={api_id:Number(f.elements.api_id.value),api_hash:f.elements.api_hash.value.trim(),phone:f.elements.phone.value.trim()};f.elements.api_hash.value='';const result=await api(telegramBase(scope)+'/telegram/start',{body});f.elements.phone.value='';message(scope+'-tg-start-message','');telegramEvent(scope,result);}catch(err){message(scope+'-tg-start-message',err.message);}});});
 $('#'+scope+'-tg-code').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget;busy($('button[type="submit"]',f),async()=>{message(scope+'-tg-code-message','正在验证…','info');try{const password=state.tg[scope]==='password_required';const body=password?{password:f.elements.value.value}:{code:f.elements.value.value.trim().replace(/\s/g,'')};f.elements.value.value='';const result=await api(telegramBase(scope)+'/telegram/submit',{body});message(scope+'-tg-code-message','');telegramEvent(scope,result);}catch(err){message(scope+'-tg-code-message',err.message);if(err.data?.retryable===false)message(scope+'-tg-code-message',err.message+' 请点击“重新开始”。');}});});
}
function setStep(step) {
 state.step=step;$$('.stepper li').forEach(item=>{const n=Number(item.dataset.step);item.classList.toggle('current',n===step);item.classList.toggle('done',n<step);});
 ['connect','install','telegram','bind','done'].forEach((name,index)=>{$('#deploy-'+name).hidden=index+1!==step;});
}
function restoreDeployment(jobs) {
 if(!Array.isArray(jobs)||!jobs.length||state.job)return;
 const available=jobs.filter(job=>job.phase!=='expired');const job=available[available.length-1];if(!job)return;
 state.step=1;state.job=job;$('#connect-form').elements.host.value=job.host||'';$('#connect-form').elements.port.value=job.port||22;renderJob(job);
 if(job.phase==='preflight')setStep(1);
 if(job.phase==='installing'){setStep(2);pollJob();}
 if(job.phase==='ready'){
  fillSettings('remote',{...defaults,bark_url:jobBark(job)});text('new-bark-url',jobBark(job));setStep(3);
  if(job.telegram&&['code_required','password_required','authorized'].includes(job.telegram.event))telegramEvent('remote',job.telegram);
 }
 if(job.phase==='configured')completeDeployment();
 route('deploy');globalMessage('已恢复上一项部署进度。未保存到浏览器的输入需要重新填写。','success');
}
function jobBark(job) {return job&&job.bark_url?job.bark_url:barkAddress(job&&job.host);}
function barkAddress(host) {const plain=String(host||'').replace(/^\[|\]$/g,'');return 'https://'+(plain.includes(':')?'['+plain+']':plain);}
function renderJob(job) {
 state.job=job;text('host-fingerprint',job.fingerprint||'—');
 const checks=$('#checks-list');checks.replaceChildren();(job.checks||[]).forEach(check=>{const li=document.createElement('li'),symbol=document.createElement('span'),body=document.createElement('div'),title=document.createElement('span'),detail=document.createElement('small');symbol.className='check-symbol'+(check.ok?'':' failed');symbol.textContent=check.ok?'✓':'×';title.textContent=check.name||'环境检查';detail.textContent=check.message||'';body.append(title,detail);li.append(symbol,body);checks.append(li);});
 if(job.phase==='preflight'){const ok=(job.checks||[]).every(c=>c.ok);$('#preflight-result').hidden=false;$('#preflight-badge').className='badge '+(ok?'success':'error');text('preflight-badge',ok?'检查通过':'需要处理');$('#install-button').disabled=!ok;message('preflight-message',ok?'':'请处理上面的冲突后重新连接。');}
 const progress=$('#progress-list');progress.replaceChildren();(job.progress||[]).forEach(item=>{const li=document.createElement('li');li.textContent=item.message||item.step||'正在处理';progress.append(li);});
 if(job.progress?.length)text('install-current',job.progress[job.progress.length-1].message||'正在安装…');
 if(job.phase==='installing'){$('#progress-fill').className='running';$('#retry-install-button').hidden=true;$('#retry-connect-button').hidden=true;message('install-message','');if(state.step<2)setStep(2);}
 if(job.phase==='ready'){$('#retry-install-button').hidden=true;$('#retry-connect-button').hidden=true;message('install-message','');$('#progress-fill').className='complete';text('install-current','安装完成');if(state.step<3){fillSettings('remote',{...defaults,bark_url:jobBark(job)});text('new-bark-url',jobBark(job));setStep(3);}}
 if(job.phase==='error'||job.phase==='expired'){clearTimeout(state.poll);message('install-message',job.error?.message||'安装任务已结束，请检查连接后重试。');$('#retry-install-button').hidden=job.phase!=='error';$('#retry-connect-button').hidden=false;if(state.step<2)setStep(2);$('#progress-fill').className='failed';}
}
async function pollJob() {
 clearTimeout(state.poll);if(!state.job||!state.authenticated)return;
 try{const result=await api('/api/deployments/'+encodeURIComponent(state.job.id));renderJob(result);if(result.phase==='installing')state.poll=setTimeout(pollJob,2500);}
 catch(err){message('install-message',err.message);if(state.authenticated)state.poll=setTimeout(pollJob,6000);}
}
function completeDeployment() {
 setStep(5);text('done-host',state.job.host);const address=jobBark(state.job);const a=$('#done-url');a.textContent=address;a.href=address;message('done-message','转发已启用。点击测试按钮确认手机能够接收。','success');state.remoteTicket=null;
}
async function testNotification(scope,button) {
 await busy(button,async()=>{const id=scope==='local'?null:'done-message';try{const result=await api((scope==='local'?'/api/local':telegramBase('remote'))+'/test',{body:{}});const notice=result.skipped==='quiet_hours'?'当前处于安静时段，测试通知已跳过。':result.accepted?'测试通知已提交，请查看手机是否收到。':'测试请求已完成，请查看手机。';if(id)message(id,notice,'success');else toast(notice);}catch(err){if(id)message(id,err.message);else globalMessage(err.message);}});
}
function resetDeployment() {
 clearTimeout(state.poll);state.job=null;state.remoteTicket=null;state.step=1;resetProbe();resetTelegram('remote');$('#connect-form').elements.password.value='';$('#preflight-result').hidden=true;$('#retry-install-button').hidden=true;$('#retry-connect-button').hidden=true;$('#progress-list').replaceChildren();$('#progress-fill').className='';['connect-message','preflight-message','install-message','remote-settings-message','done-message'].forEach(id=>message(id,''));setStep(1);
}
['local','remote'].forEach(scope=>{$('#'+scope+'-settings-fields').innerHTML=settingsMarkup(scope);$('#'+scope+'-telegram').innerHTML=telegramMarkup(scope);fillSettings(scope,defaults);bindTelegram(scope);});
document.addEventListener('click',event=>{const nav=event.target.closest('[data-view]');if(nav){event.preventDefault();route(nav.dataset.view);}const quiet=event.target.closest('[data-quiet-add]');if(quiet)addQuiet(quiet.dataset.quietAdd);const restart=event.target.closest('[data-tg-restart]');if(restart)resetTelegram(restart.dataset.tgRestart);});
window.addEventListener('hashchange',()=>{if(state.authenticated)route(location.hash.slice(1));});
$('#login-form').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget;busy($('button[type="submit"]',f),async()=>{message('login-error','');const password=f.elements.password.value;f.elements.password.value='';try{const result=await api('/api/login',{body:{password}});const session=result.csrf?result:await api('/api/session');await enterApp(session);}catch(err){message('login-error',err.message);}});});
$('#logout-button').addEventListener('click',event=>busy(event.currentTarget,async()=>{try{await api('/api/logout',{body:{}});}catch(_){}showLogin();resetDeployment();}));
$('#refresh-settings').addEventListener('click',event=>busy(event.currentTarget,async()=>{try{await loadStatus(true);await loadChats();toast('已读取服务器当前配置');}catch(_){}}));
$('#local-settings').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget;busy($('button[type="submit"]',f),async()=>{message('local-settings-message','正在保存并应用…','info');try{const body=readSettings('local');f.elements.bark_key.value='';const result=await api('/api/local/settings',{body});if(result.status)renderStatus(result.status,true);else await loadStatus(true);message('local-settings-message','配置已应用。','success');}catch(err){message('local-settings-message',err.message);}});});
$('#local-activate-button').addEventListener('click',event=>busy(event.currentTarget,async()=>{if(!state.localTicket)return;try{const settings=readSettings('local');$('#local-settings').elements.bark_key.value='';globalMessage('正在切换 Telegram 登录，请稍候。','success');const result=await api('/api/local/activate',{body:{ticket:state.localTicket,settings}});state.localTicket=null;resetTelegram('local');if(result.status)renderStatus(result.status,true);else await loadStatus(true);await loadChats();globalMessage('新的 Telegram 登录和配置已应用。','success');}catch(err){globalMessage(err.message);}}));
$('#test-button').addEventListener('click',event=>testNotification('local',event.currentTarget));
async function serviceAction(button,operation){await busy(button,async()=>{try{const result=await api('/api/local/service',{body:{operation}});if(result.status)renderStatus(result.status);else await loadStatus();toast(operation==='stop'?'转发已暂停':operation==='restart'?'转发服务已重启':'转发已启用');}catch(err){globalMessage(err.message);}});}
$('#service-toggle').addEventListener('click',event=>serviceAction(event.currentTarget,event.currentTarget.dataset.operation));
$('#restart-button').addEventListener('click',event=>serviceAction(event.currentTarget,'restart'));
function resetProbe(){state.probe=null;$('#fingerprint-confirm').hidden=true;text('probe-fingerprint','—');$('button[type="submit"]',$('#connect-form')).textContent='获取服务器指纹 →';}
$('#connect-form').addEventListener('input',event=>{if(state.probe&&['host','port'].includes(event.target.name))resetProbe();});
$('#connect-form').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget,submit=$('button[type="submit"]',f);busy(submit,async()=>{$('#preflight-result').hidden=true;const host=f.elements.host.value.trim(),port=Number(f.elements.port.value);try{
 if(!state.probe||state.probe.host!==host||state.probe.port!==port){message('connect-message','正在读取服务器指纹（此步骤不会发送密码）…','info');const probe=await api('/api/deployments/fingerprint',{body:{host,port}});state.probe={host,port,fingerprint:probe.fingerprint};text('probe-fingerprint',probe.fingerprint);$('#fingerprint-confirm').hidden=false;submit.textContent='指纹一致，连接并检查 →';message('connect-message','请先与服务商控制台核对指纹，一致后再继续。','info');return;}
 message('connect-message','正在连接并检查环境…','info');const body={host,port,username:'root',password:f.elements.password.value,fingerprint:state.probe.fingerprint};f.elements.password.value='';const result=await api('/api/deployments',{body});renderJob(result);message('connect-message','');
}catch(err){message('connect-message',err.message);if(/指纹/.test(err.message))resetProbe();}});});
async function installCurrentJob(button,messageId){await busy(button,async()=>{if(!state.job)return;message(messageId,'');try{const result=await api('/api/deployments/'+encodeURIComponent(state.job.id)+'/install',{body:{fingerprint:state.job.fingerprint}});setStep(2);renderJob(result);pollJob();}catch(err){message(messageId,err.message);}});}
$('#install-button').addEventListener('click',event=>installCurrentJob(event.currentTarget,'preflight-message'));
$('#retry-install-button').addEventListener('click',event=>installCurrentJob(event.currentTarget,'install-message'));
$('#remote-settings').addEventListener('submit',event=>{event.preventDefault();const f=event.currentTarget;busy($('button[type="submit"]',f),async()=>{message('remote-settings-message','正在保存配置并启用服务…','info');try{if(!state.remoteTicket)throw new Error('请先完成 Telegram 登录验证。');const settings=readSettings('remote');f.elements.bark_key.value='';await api(telegramBase('remote')+'/activate',{body:{ticket:state.remoteTicket,settings}});completeDeployment();}catch(err){message('remote-settings-message',err.message);}});});
$('#remote-test-button').addEventListener('click',event=>testNotification('remote',event.currentTarget));
$('#copy-bark-url').addEventListener('click',async()=>{try{await navigator.clipboard.writeText($('#new-bark-url').textContent);toast('Bark 地址已复制');}catch(_){toast('无法自动复制，请长按选择上方地址。');}});
async function newDeployment(){if(state.job){try{await api('/api/deployments/'+encodeURIComponent(state.job.id)+'/close',{body:{}});}catch(_){}}resetDeployment();}
$('#new-deployment-button').addEventListener('click',event=>busy(event.currentTarget,newDeployment));
$('#retry-connect-button').addEventListener('click',event=>busy(event.currentTarget,newDeployment));
setInterval(()=>{if(state.authenticated&&state.view==='overview'&&!document.hidden)loadStatus().catch(()=>{});},15000);
api('/api/session').then(session=>{if(session.authenticated)enterApp(session);else{state.csrf=session.csrf||'';showLogin();}}).catch(err=>showLogin(err.message));
})();
function accountName(a) {return a.label||(a.id==='main'?'主账号':'账号 '+a.id);}
function renderAccounts() {
 const select=$('#account-select');select.replaceChildren();
 if(!state.accounts.some(a=>a.id===state.account))state.account='main';
 state.accounts.forEach(a=>{const option=document.createElement('option');option.value=a.id;option.textContent=accountName(a)+' · '+(a.active==='active'?'运行中':a.telegram_configured?'已暂停':'未登录');select.append(option);});
 select.value=state.account;$('#account-delete').hidden=state.account==='main';
}
async function loadAccounts() {try{const result=await api('/api/local/accounts');state.accounts=result.accounts||[];}catch(_){if(!state.accounts.length)state.accounts=[{id:'main',label:'',active:'unknown'}];}renderAccounts();}
async function switchAccount(id) {state.account=id;state.settingsLoaded=false;state.chats=[];resetTelegram('local');renderAccounts();await Promise.allSettled([loadStatus(true),loadChats()]);}
$('#account-select').addEventListener('change',event=>{switchAccount(event.currentTarget.value).catch(()=>{});});
$('#account-add').addEventListener('click',event=>busy(event.currentTarget,async()=>{const label=(prompt('给新账号起个名字（会显示在通知标题里，最多 20 个字）：')||'').trim();if(!label)return;try{const result=await api('/api/local/accounts',{body:{label}});state.accounts=result.accounts||state.accounts;await switchAccount(result.account);route('settings');$('.account-details').open=true;toast('已添加账号“'+label+'”，请在下方登录 Telegram。');}catch(err){toast(err.message);}}));
$('#account-delete').addEventListener('click',event=>busy(event.currentTarget,async()=>{const account=state.accounts.find(a=>a.id===state.account);if(!account||account.id==='main')return;if(!confirm('删除账号“'+accountName(account)+'”？\n将停止它的转发，注销服务器上的这个 Telegram 登录，并删除它的配置和消息队列。此操作无法撤销。'))return;try{const result=await api('/api/local/accounts/delete',{body:{id:account.id}});state.accounts=result.accounts||[];await switchAccount('main');toast('账号已删除。');}catch(err){toast(err.message);}}));
