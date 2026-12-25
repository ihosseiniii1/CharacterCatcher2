"""The designed "Full view" page of a character picture: GET /view/<id>?k=<key>&l=<id,id,...>

A real page of this site (not a bare picture): the picture on an ambient backdrop with zoom / pan / swipe,
the character's details, actions (save, copy ID, copy link, original file) and a filmstrip of the pictures
that were open next to it. The page needs no API token: like /img/<id> it carries the picture key `k`,
which only unlocks pictures. The data is embedded in the page, so nothing else is fetched except pictures.
"""
import json

LIST_MAX = 60


def render(items, at, key):
    """items: [{char_id, name, rarity, anime, account, at, n}]; at: index of the opened one; key: picture key."""
    data = json.dumps({"items": items, "at": at, "key": key}, ensure_ascii=False)
    # The data sits inside a <script>: nothing in it may end the script or start a comment.
    for raw, safe in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        data = data.replace(raw, safe)
    return PAGE.replace("__DATA__", data)


PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#12132a">
<title>نمایش کامل · Catch Panel</title>
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<style>
:root{--bg:#eef0fb;--solid:#fff;--surf:#ffffffd9;--surf2:#eceefa;--line:#e2e5f4;--txt:#1d1f3a;--mut:#6b6f92;--acc:#5b54e8;--acc2:#a45cf0;--on:#fff;--ok:#0f8f68;--bad:#d03a5c;
 --leg:#a97800;--div:#7a4fe0;--mys:#0b8c85;--sup:#cc3d7e;--com:#737893;--stage:#e3e5f7;--sh:0 18px 40px -22px #3a3a8a55,0 2px 8px -4px #3a3a8a22;color-scheme:light}
:root[data-theme=dark]{--bg:#12132a;--solid:#1d1f3d;--surf:#1d1f3dd9;--surf2:#292c52;--line:#31345c;--txt:#eef0ff;--mut:#a2a6cc;--acc:#8f88ff;--acc2:#c07cff;--on:#12132a;--ok:#5fe0b0;--bad:#ff7f9b;
 --leg:#ffd666;--div:#bfa3ff;--mys:#5fded3;--sup:#ff93c0;--com:#a6abc8;--stage:#0d0e21;--sh:0 20px 45px -24px #000c;color-scheme:dark}
:root[data-mono][data-theme=light]{--bg:#f3f3f3;--solid:#fff;--surf:#ffffffe6;--surf2:#ececec;--line:#dcdcdc;--txt:#0b0b0b;--mut:#656565;--acc:#111;--acc2:#3a3a3a;--on:#fff;--stage:#e4e4e4}
:root[data-mono][data-theme=dark]{--bg:#000;--solid:#101010;--surf:#101010e6;--surf2:#1d1d1d;--line:#2d2d2d;--txt:#f4f4f4;--mut:#9b9b9b;--acc:#fff;--acc2:#d0d0d0;--on:#000;--stage:#050505}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--txt);font:14px/1.7 system-ui,"Vazirmatn","Segoe UI",Tahoma,sans-serif;overflow:hidden}
button,a{font:inherit;color:inherit}
button{cursor:pointer}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;direction:ltr;unicode-bidi:isolate}
.app{height:100dvh;display:grid;grid-template-columns:minmax(0,1fr) 380px;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}

/* ---- stage ---- */
.stage{position:relative;min-width:0;min-height:0;overflow:hidden;background:var(--stage);user-select:none;-webkit-user-select:none}
.amb{position:absolute;inset:-60px;opacity:.55;filter:blur(50px) saturate(1.5);transition:opacity .5s}
.amb img{width:100%;height:100%;object-fit:cover}
.veil{position:absolute;inset:0;background:radial-gradient(ellipse at center,transparent 40%,color-mix(in srgb,var(--stage) 65%,transparent))}
.canvas{position:absolute;inset:64px 0 170px;display:grid;grid-template:minmax(0,1fr)/minmax(0,1fr);place-items:center;padding:6px 64px;cursor:zoom-in;touch-action:none}
.canvas.zoomed{cursor:grab}.canvas.drag{cursor:grabbing}
.pic{display:block;grid-area:1/1;max-width:100%;max-height:100%;min-width:0;min-height:0;width:auto;height:auto;border-radius:22px;box-shadow:0 30px 70px -28px #000a,0 0 0 1px #ffffff1c;object-fit:contain;transform-origin:center;will-change:transform,opacity;opacity:0;transition:transform .22s cubic-bezier(.2,.8,.2,1),opacity .35s;-webkit-user-drag:none}
.pic.drag{transition:opacity .35s}
.pic.ready{opacity:1}
.skel{grid-area:1/1;position:relative;width:min(300px,70%);max-height:100%;aspect-ratio:4/5;border-radius:22px;background:var(--surf2);overflow:hidden}
.skel::after{content:"";position:absolute;inset:0;background:linear-gradient(100deg,transparent 30%,color-mix(in srgb,var(--txt) 12%,transparent) 50%,transparent 70%);transform:translateX(-100%);animation:shim 1.3s linear infinite}
@keyframes shim{to{transform:translateX(100%)}}
.msg{grid-area:1/1;display:none;place-items:center;text-align:center;color:var(--mut);padding:24px}
.msg.on{display:grid}.msg svg{width:46px;height:46px;opacity:.6;margin-bottom:8px}

.bar{position:absolute;inset:0 0 auto;z-index:4;display:flex;align-items:center;gap:10px;padding:12px 14px;pointer-events:none}
.bar>*{pointer-events:auto}
.bar .grow{flex:1;min-width:0}
.count{padding:5px 14px;border-radius:99px;background:var(--surf);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border:1px solid var(--line);font-size:12px;font-variant-numeric:tabular-nums}
.gb{display:grid;place-items:center;width:42px;height:42px;border-radius:50%;border:1px solid var(--line);background:var(--surf);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);color:var(--txt);padding:0;transition:transform .15s,background .15s}
.gb:hover{transform:scale(1.07);background:var(--solid)}.gb:active{transform:scale(.95)}
.soldtag{position:absolute;z-index:4;top:70px;left:16px;padding:5px 15px;border-radius:12px;font-size:13px;font-weight:800;letter-spacing:1px;color:#fff;background:linear-gradient(120deg,#e23a62,#b41d43);box-shadow:0 10px 26px -10px #e23a62cc;pointer-events:none}
.gb svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.gb[hidden]{display:none}.nftag{position:fixed;inset:0;z-index:3;display:grid;place-items:center;overflow:hidden;background:#be102455;pointer-events:none}.nftag[hidden]{display:none}.nftag span{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%) rotate(-30deg);text-align:center;direction:ltr;white-space:nowrap;padding:12px 100vw;font-size:clamp(30px,9vw,64px);font-weight:900;letter-spacing:4px;color:#fff;background:#d3122bdd}
.nav{position:absolute;top:50%;z-index:3;translate:0 -50%}
.nav.prev{inset-inline-start:14px}.nav.next{inset-inline-end:14px}
.tools{position:absolute;z-index:4;inset-inline:0;bottom:112px;margin-inline:auto;width:max-content;display:flex;align-items:center;gap:2px;padding:4px;border-radius:99px;background:var(--surf);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border:1px solid var(--line);box-shadow:var(--sh)}
.tools button{display:grid;place-items:center;min-width:38px;height:36px;border:0;border-radius:99px;background:none;padding:0 8px;font-size:18px;line-height:1}
.tools button:hover{background:var(--surf2)}
.tools .zv{min-width:54px;text-align:center;font-size:12px;font-variant-numeric:tabular-nums;color:var(--mut)}
.strip{position:absolute;z-index:4;inset:auto 0 0;display:flex;gap:8px;overflow-x:auto;padding:10px 14px 14px;scrollbar-width:none;touch-action:pan-x;background:linear-gradient(transparent,color-mix(in srgb,var(--stage) 80%,transparent))}
.strip::-webkit-scrollbar{display:none}.strip[hidden]{display:none}
.strip button{flex:none;width:56px;height:70px;padding:0;border:2px solid transparent;border-radius:14px;overflow:hidden;background:var(--surf2);opacity:.65;transition:opacity .2s,transform .2s,border-color .2s}
.strip button:hover{opacity:1}.strip button[aria-current=true]{opacity:1;border-color:var(--acc);transform:translateY(-4px)}
.strip img{width:100%;height:100%;object-fit:cover;display:block}.strip .nop{display:grid;place-items:center}.strip .nop::after{content:'';width:20px;height:20px;opacity:.45;background:currentColor;-webkit-mask:url("data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.800' stroke-linecap='round' stroke-linejoin='round'><rect x='3' y='4' width='18' height='16' rx='3'/><circle cx='9' cy='10' r='1.500'/><path d='M21 16l-5-5-8 9'/></svg>") center/contain no-repeat;mask:url("data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.800' stroke-linecap='round' stroke-linejoin='round'><rect x='3' y='4' width='18' height='16' rx='3'/><circle cx='9' cy='10' r='1.500'/><path d='M21 16l-5-5-8 9'/></svg>") center/contain no-repeat}

/* ---- side card ---- */
.side{min-height:0;overflow-y:auto;background:var(--solid);border-inline-start:1px solid var(--line);padding:26px 22px 22px;display:flex;flex-direction:column;gap:16px;box-shadow:var(--sh)}
.eyebrow{display:flex;align-items:center;gap:8px}
.eyebrow small{color:var(--mut)}
.tier{display:inline-flex;align-items:center;gap:6px;padding:3px 12px;border-radius:99px;font-size:12px;font-weight:700;color:var(--c,var(--com));background:color-mix(in srgb,var(--c,var(--com)) 14%,transparent);border:1px solid color-mix(in srgb,var(--c,var(--com)) 40%,transparent)}
.tier.Legendary{--c:var(--leg)}.tier.Divine{--c:var(--div)}.tier.Mystical{--c:var(--mys)}.tier.Supreme{--c:var(--sup)}.tier.Cataphract{--c:#c96a2e}.tier.CrossVerse{--c:#5a9be0}
h1{margin:0;font-size:26px;line-height:1.35;overflow-wrap:anywhere}
.anime{margin:-8px 0 0;color:var(--mut)}
.facts{display:grid;gap:0;border-radius:20px;background:var(--surf2);padding:4px 16px}
.facts div{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 0}
.facts div+div{border-top:1px solid var(--line)}
.facts span{color:var(--mut);font-size:12.5px}.facts b{font-weight:600;text-align:end;overflow-wrap:anywhere}
.acts{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;padding:11px 14px;border-radius:16px;border:1px solid var(--line);background:var(--surf2);text-decoration:none;font-weight:600;transition:transform .15s,filter .15s}
.btn:hover{filter:brightness(1.06)}.btn:active{transform:scale(.97)}
.btn svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;flex:none}
.btn.pri{grid-column:1/-1;border:0;color:var(--on);background:linear-gradient(120deg,var(--acc),var(--acc2));box-shadow:0 10px 24px -12px var(--acc)}
.keys{margin-top:auto;color:var(--mut);font-size:12px;display:flex;flex-wrap:wrap;gap:6px 14px}
kbd{font:11px ui-monospace,Menlo,Consolas,monospace;padding:1px 7px;border-radius:7px;border:1px solid var(--line);background:var(--surf2)}
.toast{position:fixed;z-index:20;inset-inline:0;bottom:calc(24px + env(safe-area-inset-bottom));margin-inline:auto;width:max-content;max-width:90vw;padding:10px 18px;border-radius:99px;background:var(--txt);color:var(--bg);font-weight:600;opacity:0;translate:0 14px;transition:.25s;pointer-events:none}
.toast.on{opacity:1;translate:0 0}.toast.bad{background:var(--bad);color:#fff}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}

/* ---- phone: picture on top, details as a sheet below ---- */
.solo .canvas{bottom:84px}.solo .tools{bottom:24px}
@media(max-width:860px){
 .app{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr) auto}
 .canvas{inset:58px 0 152px;padding:4px 10px}
 .tools{bottom:94px}
 .solo .canvas{bottom:76px}.solo .tools{bottom:20px}
 .nav{display:none}
 .strip button{width:46px;height:58px;border-radius:12px}
 .side{max-height:40dvh;border-inline-start:0;border-top:1px solid var(--line);border-radius:28px 28px 0 0;padding:18px 18px 16px;gap:12px;margin-top:-22px;position:relative;z-index:5}
 .side::before{content:"";width:42px;height:4px;border-radius:9px;background:var(--line);align-self:center;margin-top:-6px}
 h1{font-size:21px}.keys{display:none}
 .strip{padding-bottom:30px}
}
@media(max-width:860px) and (hover:none){.canvas{bottom:112px}.tools{display:none}.solo .canvas{bottom:36px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
<div class="app" id="app">
 <section class="stage" id="stage" aria-label="نمایش عکس">
  <div class="amb" id="amb" aria-hidden="true"></div><div class="veil" aria-hidden="true"></div>
  <div class="bar">
   <button class="gb" id="close" aria-label="بستن" title="بستن (Esc)"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
   <span class="grow"></span>
   <span class="count" id="count" aria-live="polite"></span>
   <button class="gb" id="fs" aria-label="تمام‌صفحه" title="تمام‌صفحه (F)"><svg viewBox="0 0 24 24"><path d="M4 9V5.500A1.500 1.500 0 0 1 5.500 4H9M15 4h3.500A1.500 1.500 0 0 1 20 5.500V9M20 15v3.500a1.500 1.500 0 0 1-1.500 1.500H15M9 20H5.500A1.500 1.500 0 0 1 4 18.500V15"/></svg></button>
  </div>
  <div class="soldtag" id="soldtag" hidden>SOLD</div><div class="nftag" id="nftag" hidden><span>NOT FOUND</span></div>
  <div class="canvas" id="canvas">
   <div class="skel" id="skel"></div>
   <img class="pic" id="pic" alt="" draggable="false">
   <div class="msg" id="msg"><div><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="1.800"/><path d="M21 16l-5-5-8 9"/></svg><div id="msgt">تصویری برای این کاراکتر ذخیره نشده</div></div></div>
  </div>
  <button class="gb nav prev" id="prev" aria-label="عکس قبلی" title="قبلی (→)"><svg viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></svg></button>
  <button class="gb nav next" id="next" aria-label="عکس بعدی" title="بعدی (←)"><svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg></button>
  <div class="tools" role="group" aria-label="بزرگ‌نمایی">
   <button id="zout" aria-label="کوچک‌نمایی" title="−">−</button><button class="zv" id="zv" aria-label="اندازه‌ی واقعی" title="بازنشانی (0)">100%</button><button id="zin" aria-label="بزرگ‌نمایی" title="+">+</button>
  </div>
  <nav class="strip" id="strip" aria-label="عکس‌های دیگر"></nav>
 </section>
 <aside class="side" id="side" aria-live="polite">
  <div class="eyebrow"><span id="tier"></span><small id="idx"></small></div>
  <h1 id="name" dir="auto"></h1>
  <p class="anime" id="anime" dir="auto"></p>
  <div class="facts" id="facts"></div>
  <div class="acts">
   <a class="btn pri" id="dl" download><svg viewBox="0 0 24 24"><path d="M12 4v11M7 11l5 5 5-5M5 20h14"/></svg>ذخیره‌ی عکس روی دستگاه</a>
   <button class="btn" id="cid"><svg viewBox="0 0 24 24"><rect x="8" y="8" width="12" height="12" rx="2.500"/><path d="M16 8V6.500A2.500 2.500 0 0 0 13.500 4h-7A2.500 2.500 0 0 0 4 6.500v7A2.500 2.500 0 0 0 6.500 16H8"/></svg>کپی ID</button>
   <button class="btn" id="clink"><svg viewBox="0 0 24 24"><path d="M10 14a4 4 0 0 0 5.700 0l3-3a4 4 0 0 0-5.700-5.700l-1 1M14 10a4 4 0 0 0-5.700 0l-3 3a4 4 0 0 0 5.700 5.700l1-1"/></svg>کپی لینک</button>
   <a class="btn" id="raw" target="_blank" rel="noopener" style="grid-column:1/-1"><svg viewBox="0 0 24 24"><path d="M14 4h6v6M20 4l-9 9M18 14v4.500A1.500 1.500 0 0 1 16.500 20h-11A1.500 1.500 0 0 1 4 18.500v-11A1.500 1.500 0 0 1 5.500 6H10"/></svg>باز کردن فایل اصلی</a>
  </div>
  <div class="keys" aria-hidden="true"><span><kbd>←</kbd> <kbd>→</kbd> عوض کردن عکس</span><span><kbd>+</kbd> <kbd>−</kbd> زوم</span><span><kbd>F</kbd> تمام‌صفحه</span><span><kbd>Esc</kbd> بستن</span></div>
 </aside>
</div>
<div class="toast" id="toast" role="status"></div>
<script type="application/json" id="data">__DATA__</script>
<script>
(function(){
'use strict';
const D=JSON.parse(document.getElementById('data').textContent),items=D.items,KEY=D.key;let at=Math.min(Math.max(+D.at||0,0),items.length-1);
const $=id=>document.getElementById(id),fa=n=>Number(n).toLocaleString('fa-IR');
/* theme: the same choice as in the panel */
try{const m=localStorage.getItem('cp_theme')||'system',dark=m==='dark'||m==='black'||(m==='system'&&matchMedia('(prefers-color-scheme:dark)').matches),d=document.documentElement;
 d.dataset.theme=dark?'dark':'light';d.toggleAttribute('data-mono',m==='black'||m==='white');
 const tc=document.querySelector('meta[name=theme-color]');if(tc)tc.content=getComputedStyle(d).getPropertyValue('--stage').trim()||'#12132a'}catch(e){}
const src=(c,size,dl)=>'/img/'+encodeURIComponent(c.char_id)+'?size='+size+'&k='+encodeURIComponent(KEY)+(dl?'&dl=1':'');
const EMO=/[\p{Extended_Pictographic}\u{FE0F}\u{200D}]/gu,EMT={'\u269C':'Divine','\u{1F4AE}':'Mystical','\u2753':'Supreme','\u{1F7E1}':'Legendary'};
function tierOf(r){const raw=String(r||''),l=raw.toLowerCase(),k=Object.keys(EMT).find(x=>raw.includes(x));
 const c=l.includes('legend')?'Legendary':l.includes('divine')?'Divine':l.includes('mystic')?'Mystical':l.includes('supreme')?'Supreme':l.includes('cataphract')?'Cataphract':l.includes('cross verse')||l.includes('crossverse')?'CrossVerse':(k?EMT[k]:'');
 return{cls:c,text:raw.replace(EMO,'').trim()||c||'',emoji:(raw.match(EMO)||[]).join('')}}
const when=t=>{try{return new Intl.DateTimeFormat('fa-IR',{dateStyle:'medium',timeStyle:'short',timeZone:'Asia/Tehran'}).format(new Date(t*1000))}catch(e){return''}};
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let toastT;function toast(t,bad){const e=$('toast');e.textContent=t;e.className='toast on'+(bad?' bad':'');clearTimeout(toastT);toastT=setTimeout(()=>e.className='toast',1900)}
async function copy(t,ok){try{await navigator.clipboard.writeText(t)}catch(e){const a=document.createElement('textarea');a.value=t;a.style.cssText='position:fixed;opacity:0';document.body.appendChild(a);a.select();let done=false;try{done=document.execCommand('copy')}catch(x){}a.remove();if(!done)return toast('کپی نشد',1)}toast(ok)}

/* ---- zoom & pan ---- */
const Z={z:1,x:0,y:0},pic=$('pic'),cv=$('canvas'),img=pic;
function bounds(){const w=img.clientWidth*Z.z,h=img.clientHeight*Z.z,W=cv.clientWidth,H=cv.clientHeight;return[Math.max(0,(w-W)/2)+60,Math.max(0,(h-H)/2)+60]}
function apply(smooth){if(Z.z<=1){Z.x=Z.y=0}else{const[bx,by]=bounds();Z.x=Math.max(-bx,Math.min(bx,Z.x));Z.y=Math.max(-by,Math.min(by,Z.y))}
 pic.classList.toggle('drag',!smooth);pic.style.transform='translate('+Z.x+'px,'+Z.y+'px) scale('+Z.z+')';
 cv.classList.toggle('zoomed',Z.z>1);$('zv').textContent=fa(Math.round(Z.z*100))+'٪'}
function zoomAt(nz,cx,cy,smooth){nz=Math.min(6,Math.max(1,nz));const r=cv.getBoundingClientRect(),ox=cx-(r.left+r.width/2),oy=cy-(r.top+r.height/2),k=nz/Z.z;
 Z.x=ox-(ox-Z.x)*k;Z.y=oy-(oy-Z.y)*k;Z.z=nz;apply(smooth!==false)}
const mid=()=>{const r=cv.getBoundingClientRect();return[r.left+r.width/2,r.top+r.height/2]};
$('zin').onclick=()=>zoomAt(Z.z*1.5,...mid());$('zout').onclick=()=>zoomAt(Z.z/1.5,...mid());$('zv').onclick=()=>{Z.z=1;apply(true)};
cv.addEventListener('wheel',e=>{e.preventDefault();zoomAt(Z.z*Math.exp(-e.deltaY*.0018),e.clientX,e.clientY,false)},{passive:false});
cv.addEventListener('dblclick',e=>{e.preventDefault();Z.z>1?(Z.z=1,apply(true)):zoomAt(2.5,e.clientX,e.clientY)});
const ptrs=new Map();let pan=null,pinch=null,swipe=null;
cv.addEventListener('pointerdown',e=>{cv.setPointerCapture(e.pointerId);ptrs.set(e.pointerId,{x:e.clientX,y:e.clientY});
 if(ptrs.size===2){const[a,b]=[...ptrs.values()];pinch={d:Math.hypot(a.x-b.x,a.y-b.y),z:Z.z};pan=swipe=null}
 else{pan={x:e.clientX,y:e.clientY,ox:Z.x,oy:Z.y};swipe={x:e.clientX,t:Date.now()}}});
cv.addEventListener('pointermove',e=>{if(!ptrs.has(e.pointerId))return;ptrs.set(e.pointerId,{x:e.clientX,y:e.clientY});
 if(pinch&&ptrs.size===2){const[a,b]=[...ptrs.values()];zoomAt(pinch.z*Math.hypot(a.x-b.x,a.y-b.y)/pinch.d,(a.x+b.x)/2,(a.y+b.y)/2,false);return}
 if(pan&&Z.z>1){Z.x=pan.ox+e.clientX-pan.x;Z.y=pan.oy+e.clientY-pan.y;cv.classList.add('drag');apply(false)}});
const end=e=>{if(!ptrs.has(e.pointerId))return;ptrs.delete(e.pointerId);cv.classList.remove('drag');
 if(swipe&&Z.z<=1&&items.length>1&&!pinch){const dx=e.clientX-swipe.x;if(Math.abs(dx)>70&&Date.now()-swipe.t<700)go(dx>0?-1:1)}
 if(ptrs.size<2)pinch=null;if(!ptrs.size)pan=swipe=null};
cv.addEventListener('pointerup',end);cv.addEventListener('pointercancel',end);

/* ---- show one picture ---- */
const pre=new Set();function preload(i){const c=items[(i+items.length)%items.length];if(!c||pre.has(c.char_id))return;pre.add(c.char_id);new Image().src=src(c,'l')}
let token=0;
function show(i,dir){at=(i+items.length)%items.length;const c=items[at],my=++token;Z.z=1;Z.x=Z.y=0;apply(true);
 document.title=(c.name||'?')+' · Catch Panel';
 const t=tierOf(c.rarity);$('tier').innerHTML=t.text||t.emoji?'<span class="tier '+t.cls+'">'+esc(t.emoji+' '+t.text).trim()+'</span>':'';
 const sd=$('soldtag'),sold=+c.sold||0,tot=+c.n||sold;sd.hidden=!(sold>0);sd.textContent='SOLD'+(tot&&sold<tot?' ×'+fa(sold):'');
 $('nftag').hidden=!(+c.nf>0);$('idx').textContent=items.length>1?fa(at+1)+' از '+fa(items.length):'';$('count').textContent=items.length>1?fa(at+1)+' / '+fa(items.length):'نمایش کامل';
 $('name').textContent=c.name||'؟';$('anime').textContent=c.anime||'';$('anime').hidden=!c.anime;
 const F=(k,v,m)=>v?'<div><span>'+k+'</span><b'+(m?' class="mono"':'')+'>'+esc(v)+'</b></div>':'';
 $('facts').innerHTML=F('شناسه',c.char_id,1)+F('گیرنده',c.account)+F('زمان',c.at?when(c.at):'')+F('تعداد catch',c.n?fa(c.n)+' بار':'')+F('فروخته‌شده',sold?fa(sold)+(tot&&sold<tot?' از '+fa(tot):''):'');
 $('dl').href=src(c,'l',1);$('dl').setAttribute('download',String(c.name||'character').replace(/[^\w\u0600-\u06FF-]+/g,'_')+'_'+c.char_id+'.jpg');$('raw').href=src(c,'l');
 pic.classList.remove('ready');$('skel').style.display='';$('msg').classList.remove('on');
 img.alt=c.name||'';
 img.onload=()=>{if(my!==token)return;$('skel').style.display='none';pic.classList.add('ready');$('amb').innerHTML='<img src="'+esc(img.currentSrc||img.src)+'" alt="">';apply(true)};
 img.onerror=()=>{if(my!==token)return;$('skel').style.display='none';$('msg').classList.add('on');$('amb').innerHTML=''};
 img.src=src(c,'l');
 const st=$('strip');[...st.children].forEach((b,n)=>b.setAttribute('aria-current',n===at));
 const cur=st.children[at];if(cur){const a=cur.getBoundingClientRect(),b=st.getBoundingClientRect();st.scrollTo({left:st.scrollLeft+(a.left+a.width/2)-(b.left+b.width/2),behavior:dir===undefined?'auto':'smooth'})}
 preload(at+1);preload(at-1);
 try{const u=new URL(location.href);u.pathname='/view/'+encodeURIComponent(c.char_id);history.replaceState(null,'',u)}catch(e){}}
const go=d=>{if(items.length>1)show(at+d,d)};
$('prev').onclick=()=>go(-1);$('next').onclick=()=>go(1);

/* ---- strip, actions, keys ---- */
$('strip').hidden=items.length<2;$('app').classList.toggle('solo',items.length<2);$('prev').hidden=$('next').hidden=items.length<2;
if(items.length>1){$('strip').innerHTML=items.map((c,n)=>'<button data-n="'+n+'" aria-label="'+esc(c.name||'')+'"><img src="'+src(c,'s')+'" alt="" loading="lazy" decoding="async"></button>').join('');
 $('strip').addEventListener('error',e=>{if(e.target.tagName==='IMG'){e.target.style.display='none';e.target.parentNode.classList.add('nop')}},true);
 $('strip').addEventListener('click',e=>{const b=e.target.closest('button[data-n]');if(b)show(+b.dataset.n,+b.dataset.n>at?1:-1)})}
$('cid').onclick=()=>copy(String(items[at].char_id),'ID کپی شد');
$('clink').onclick=()=>copy(location.href,'لینک کپی شد');
$('dl').addEventListener('click',()=>toast('دانلود شروع شد'));
const fsOK=!!(document.documentElement.requestFullscreen);$('fs').hidden=!fsOK;
$('fs').onclick=()=>{document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen().catch(()=>toast('تمام‌صفحه پشتیبانی نشد',1))};
function leave(){if(document.fullscreenElement)return document.exitFullscreen();window.close();setTimeout(()=>{location.href='/'},180)}
$('close').onclick=leave;
document.addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey)return;const k=e.key;
 if(k==='Escape')leave();else if(k==='ArrowLeft')go(1);else if(k==='ArrowRight')go(-1);else if(k==='+'||k==='=')zoomAt(Z.z*1.4,...mid());
 else if(k==='-'||k==='_')zoomAt(Z.z/1.4,...mid());else if(k==='0'){Z.z=1;apply(true)}else if((k==='f'||k==='F')&&fsOK)$('fs').click();else return;e.preventDefault()});
addEventListener('resize',()=>apply(true));
if(!items.length){$('msg').classList.add('on');$('skel').style.display='none'}else show(at);
})();
</script>
</body>
</html>
"""
