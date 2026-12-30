"""Cross-device remote approval (item 42), minimal version.

Zero-password: the PC shows a one-time bind code (10 min), the phone
browser exchanges it for a short-lived approval session (1 h, stored
hashed, in memory only). Default OFF; when off every /approval route
404s. Approval sessions are a separate credential class from agent
keys: a bound key cannot mint a bind code (admin is main-key only)
and cannot call decide (session required), so an agent cannot
approve its own queued actions through this page.
"""
import hashlib, hmac, secrets, threading, time

CODE_TTL = 600
SESSION_TTL = 3600
MAX_ATTEMPTS = 5
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class ApprovalStore:
    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._code = None        # {hash, expires, attempts}
        self._sessions = {}      # hash -> expires

    def create_code(self):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        code = raw[:4] + "-" + raw[4:]
        with self._lock:
            self._code = {"hash": hashlib.sha256(
                              raw.encode()).hexdigest(),
                          "expires": self.clock() + CODE_TTL,
                          "attempts": 0}
        return code, self._code["expires"]

    def bind(self, presented):
        """Exchange bind code for a session token, or None."""
        if not isinstance(presented, str):
            return None
        raw = presented.replace("-", "").replace(" ", "").upper()
        with self._lock:
            code = self._code
            if not code or self.clock() > code["expires"]:
                self._code = None
                return None
            code["attempts"] += 1
            if code["attempts"] > MAX_ATTEMPTS:
                self._code = None
                return None
            digest = hashlib.sha256(raw.encode()).hexdigest()
            if not hmac.compare_digest(digest, code["hash"]):
                return None
            self._code = None  # one-time
            token = secrets.token_hex(32)
            self._sessions[hashlib.sha256(
                token.encode()).hexdigest()] = self.clock() + SESSION_TTL
            return token

    def valid_session(self, token):
        if not token or not isinstance(token, str):
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            exp = self._sessions.get(digest)
            if exp is None or self.clock() > exp:
                self._sessions.pop(digest, None)
                return False
            return True

    def revoke_all(self):
        with self._lock:
            self._code = None
            self._sessions.clear()


PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Muse 远程审批</title><style>
body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;
background:#f5f5f7;color:#1d1d1f;margin:0;padding:24px}
.card{background:#fff;border-radius:18px;padding:18px;margin:14px auto;
max-width:520px}
h1{font-size:22px} .desc{color:#6e6e73;font-size:14px}
.meta{font-size:14px;line-height:1.6;word-break:break-all}
.risk-high,.risk-critical{color:#b00020;font-weight:600}
.risk-medium{color:#9a6a00}.risk-low{color:#2e7d32}
button{border:none;border-radius:10px;padding:10px 22px;font-weight:600;
font-size:15px;margin-right:8px}
.ok{background:#1d1d1f;color:#fff}.no{background:#f0f0f2;color:#1d1d1f}
input{font-size:18px;padding:10px;border:1px solid #d1d1d6;
border-radius:10px;width:70%;text-transform:uppercase}
</style></head><body>
<div class="card"><h1>Muse 远程审批</h1>
<p class="desc" id="hint">输入电脑控制中心显示的绑定码（10 分钟有效、
只能用一次）。绑定后 1 小时内可审批待确认动作。批准前请核对每条的
类型、目标、命令与来源。</p>
<div id="bind"><input id="code" placeholder="XXXX-XXXX">
<button class="ok" onclick="bind()">绑定</button></div>
<div id="list"></div></div>
<script>
let token=sessionStorage.getItem('approval_token')||'';
async function api(path,body){const r=await fetch(path,{method:'POST',
headers:{'Content-Type':'application/json','X-Approval-Session':token},
body:JSON.stringify(body||{})});return r.json();}
async function bind(){const r=await api('/approval/bind',
{code:document.getElementById('code').value});
if(r.ok){token=r.session;sessionStorage.setItem('approval_token',token);
document.getElementById('bind').style.display='none';refresh();}
else document.getElementById('hint').textContent=
'绑定失败：码不对或已过期，请在电脑上重新生成。';}
function line(parent,label,value,cls){if(value===undefined||value===null
||value==='')return;const p=document.createElement('p');
p.className='meta '+(cls||'');p.textContent=label+'：'+value;
parent.appendChild(p);}
function summaryText(s){const parts=[];
if(s.target)parts.push(s.target);
if(s.command_preview)parts.push(s.command_preview);
if(s.args_preview)parts.push('参数 '+s.args_preview);
if(s.cwd)parts.push('目录 '+s.cwd);
if(s.window||s.window_title)parts.push('窗口 '+(s.window||s.window_title));
if(s.name||s.label||s.control)parts.push('控件 '+(s.name||s.label||s.control));
if(s.coordinates)parts.push('坐标 '+s.coordinates.join(','));
if(s.content_bytes!==undefined)parts.push('内容 '+s.content_bytes+' 字节');
if(s.text_chars!==undefined)parts.push('文本 '+s.text_chars+' 字');
if(s.steps)parts.push('共 '+s.step_count+' 步：'+s.steps.map(
st=>st.type+(st.target?' '+st.target:'')+
(st.command_preview?' '+st.command_preview:'')).join('；'));
return parts.join(' · ');}
async function refresh(){if(!token)return;
const r=await api('/approval/pending',{});
const el=document.getElementById('list');el.textContent='';
if(!r.ok){const p=document.createElement('p');p.className='desc';
p.textContent='会话已过期，请重新绑定。';el.appendChild(p);
document.getElementById('bind').style.display='';token='';return;}
document.getElementById('bind').style.display='none';
if(!r.pending.length){const p=document.createElement('p');
p.className='desc';p.textContent='暂无待确认动作。';el.appendChild(p);
return;}
for(const item of r.pending){const s=item.summary||{};
const card=document.createElement('div');card.className='card';
line(card,'动作',(s.type||item.category)+'（'+item.category+' 档）');
line(card,'目标',summaryText(s));
line(card,'来源',s.source?((s.source.name||'main')+
'（'+(s.source.kind||'')+'）'):'');
line(card,'风险',(s.risk_level||'')+
((s.risk_reasons&&s.risk_reasons.length)?
'：'+s.risk_reasons.join('；'):''),'risk-'+(s.risk_level||'low'));
line(card,'过期','约 '+Math.max(0,s.expires_in_seconds||0)+' 秒后');
const label=document.createElement('label');label.className='desc';
const box=document.createElement('input');box.type='checkbox';
box.style.width='auto';label.appendChild(box);
label.appendChild(document.createTextNode(
' 批准后 15 分钟内同来源同类低风险免确认'));
card.appendChild(label);card.appendChild(document.createElement('br'));
const ok=document.createElement('button');ok.className='ok';
ok.textContent='批准';ok.onclick=()=>decide(item.id,true,box.checked);
const no=document.createElement('button');no.className='no';
no.textContent='拒绝';no.onclick=()=>decide(item.id,false,false);
card.appendChild(ok);card.appendChild(no);el.appendChild(card);}}
async function decide(id,approve,session){await api('/approval/decide',
{id,approve,session_minutes:session?15:undefined});refresh();}
refresh();setInterval(refresh,5000);
</script></body></html>"""
