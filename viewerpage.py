"""The public "viewer mode" of the collection: GET /viewer?k=<key>

A shareable, read-only page: whoever opens the link sees every anime of the catch history and
its characters (picture, name, ID, rarity, catch counts) and can step through the pictures with
the existing full-view page (/view/<id>). Inside one anime a capsule search bar sits next to the
rarity chips and filters just that anime's characters by name or ID. The link carries the picture key `k` — the same key that
unlocks /img and /view — so it unlocks pictures and these read-only lists, never the API or the
panel. Lists come from /api/viewer/* (the same queries the panel's collection uses, guarded by the
key instead of the token); everything else happens in the page. Rotating the panel token (the
bot's "New link") invalidates the key and with it every viewer link and picture link.
"""
import json


def render(key):
    """key: the picture key (derived from the panel token). Embedded in the page; nothing else."""
    data = json.dumps({"key": key}, ensure_ascii=False)
    # The data sits inside a script block: nothing in it may end the script or start a comment.
    for raw, safe in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        data = data.replace(raw, safe)
    return PAGE.replace("__DATA__", data)


def denied():
    """A /viewer link without (or with a wrong) key: a small friendly page instead of plain text."""
    return MINI.replace("__MSG__", "این لینک نامعتبر است یا باطل شده. لینک نمایش را دوباره از پنل یا ربات بگیر.")


def unready():
    """The viewer link itself is fine but the owner account is not logged in yet."""
    return MINI.replace("__MSG__", "کلکسیون هنوز آماده نیست؛ اول اکانت owner را از ربات وارد کن.")


MINI = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>کلکسیون · Catch Panel</title>
<style>body{min-height:100dvh;margin:0;display:grid;place-items:center;background:#12132a;color:#eef0ff;
font:14px/1.8 system-ui,"Vazirmatn","Segoe UI",Tahoma,sans-serif;padding:24px}p{max-width:420px;text-align:center;
background:#1d1f3d;border:1px solid #31345c;border-radius:18px;padding:22px 26px;margin:0;box-shadow:0 30px 60px -30px #000c}</style></head>
<body><p>__MSG__</p></body></html>
"""

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#12132a">
<title>کلکسیون · Catch Panel</title>
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Vazirmatn:wght@400;500;700;900&display=swap">
<style>
:root{--bg:#eef0fb;--solid:#fff;--surf:#ffffffd9;--surf2:#eceefa;--line:#e2e5f4;--txt:#1d1f3a;--mut:#6b6f92;--acc:#5b54e8;--acc2:#a45cf0;--ok:#0f8f68;--bad:#d03a5c;
 --leg:#a97800;--div:#7a4fe0;--mys:#0b8c85;--sup:#cc3d7e;--com:#737893;--sh:0 18px 40px -22px #3a3a8a55,0 2px 8px -4px #3a3a8a22;color-scheme:light}
:root[data-theme=dark]{--bg:#12132a;--solid:#1d1f3d;--surf:#1d1f3dd9;--surf2:#292c52;--line:#31345c;--txt:#eef0ff;--mut:#a2a6cc;--acc:#8f88ff;--acc2:#c07cff;--ok:#5fe0b0;--bad:#ff7f9b;
 --leg:#ffd666;--div:#bfa3ff;--mys:#5fded3;--sup:#ff93c0;--com:#a6abc8;--sh:0 20px 45px -24px #000c;color-scheme:dark}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html{scroll-behavior:smooth}
body{margin:0;min-height:100dvh;background:var(--bg);color:var(--txt);font:14px/1.7 system-ui,"Vazirmatn","Segoe UI",Tahoma,sans-serif}
button,input{font:inherit;color:inherit}
button{cursor:pointer}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;direction:ltr;unicode-bidi:isolate}

/* ---- top bar ---- */
.top{position:sticky;top:0;z-index:9;display:flex;flex-wrap:wrap;align-items:center;gap:10px;padding:12px clamp(14px,4vw,28px);
 background:color-mix(in srgb,var(--solid) 82%,transparent);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:10px;margin-inline-end:auto}
.brand svg{width:30px;height:30px;flex:none}
h1{margin:0;font-size:19px}
.badge{display:inline-flex;align-items:center;padding:2px 11px;border-radius:99px;font-size:12px;font-weight:700;color:var(--acc);
 background:color-mix(in srgb,var(--acc) 12%,transparent);border:1px solid color-mix(in srgb,var(--acc) 32%,transparent);font-variant-numeric:tabular-nums}
.search{flex:1 1 220px;max-width:420px;min-width:150px;padding:9px 16px;border-radius:14px;border:1px solid var(--line);
 background:var(--surf2);outline:none;transition:border-color .2s,box-shadow .2s}
.search:focus{border-color:var(--acc);box-shadow:0 0 0 3px color-mix(in srgb,var(--acc) 22%,transparent)}

main{max-width:1180px;margin:0 auto;padding:20px clamp(14px,4vw,28px) 40px}
.note{border-radius:16px;border:1px solid var(--line);background:var(--surf2);padding:12px 16px;margin:0 0 14px;overflow-wrap:anywhere}
.note.bad{border-color:color-mix(in srgb,var(--bad) 45%,transparent);color:var(--bad)}
.empty{grid-column:1/-1;text-align:center;color:var(--mut);padding:44px 10px;border:1px dashed var(--line);border-radius:20px}
.btn{display:inline-flex;align-items:center;gap:8px;padding:9px 15px;border-radius:14px;border:1px solid var(--line);background:var(--surf2);
 text-decoration:none;font-weight:600;color:var(--txt);transition:transform .15s,filter .15s}
.btn:hover{filter:brightness(1.06)}.btn:active{transform:scale(.97)}
.btn svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}

/* ---- toolbar of one anime ---- */
.abar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:2px 0 14px}
.abar h2{margin:0;font-size:17px;overflow-wrap:anywhere}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 14px}
.chip{display:inline-flex;align-items:center;gap:7px;padding:4px 13px;border-radius:99px;border:1px solid var(--line);background:var(--surf2);font-size:12.5px;font-weight:600;transition:transform .15s,filter .15s}
.chip .cc{font-variant-numeric:tabular-nums;font-size:11px;opacity:.72}
.chip:hover{filter:brightness(1.06)}.chip:active{transform:scale(.96)}
.chip[aria-pressed=true]{color:#fff;background:linear-gradient(120deg,var(--acc),var(--acc2));border-color:transparent;box-shadow:0 8px 18px -10px var(--acc)}
.chipsbar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 14px}
.chipsbar .chips{margin:0}
.csearch{flex:1 1 210px;max-width:340px;min-width:160px;padding:8px 16px;border-radius:99px;border:1px solid var(--line);background:var(--surf2);outline:none;transition:border-color .2s,box-shadow .2s}
.csearch:focus{border-color:var(--acc);box-shadow:0 0 0 3px color-mix(in srgb,var(--acc) 22%,transparent)}
.more{display:grid;place-items:center;margin:18px 0 4px}

/* ---- anime cards ---- */
.acards{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px}
.acard{display:flex;flex-direction:column;gap:3px;align-items:flex-start;text-align:start;padding:14px 16px;border-radius:18px;
 border:1px solid var(--line);background:var(--solid);box-shadow:var(--sh);transition:transform .18s;position:relative;overflow:hidden}
.acard::after{content:"";position:absolute;inset-inline-start:0;top:0;bottom:0;width:3px;background:linear-gradient(180deg,var(--acc),var(--acc2))}
.acard:hover{transform:translateY(-3px)}.acard:active{transform:scale(.98)}
.acard b{font-size:14.5px;overflow-wrap:anywhere}
.acard small{color:var(--mut);font-variant-numeric:tabular-nums}

/* ---- character cards ---- */
.cgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:12px}
.char{position:relative;display:flex;flex-direction:column;gap:6px;padding:10px;border-radius:18px;border:1px solid var(--line);
 background:var(--solid);box-shadow:var(--sh);transition:transform .18s;overflow:hidden;text-align:center}
.char:hover{transform:translateY(-3px)}.char:active{transform:scale(.97)}
.pic{position:relative;display:block;aspect-ratio:4/5;border-radius:13px;overflow:hidden;background:var(--surf2)}
.pic.sk::after{content:"";position:absolute;inset:0;background:linear-gradient(100deg,transparent 30%,color-mix(in srgb,var(--txt) 10%,transparent) 50%,transparent 70%);
 transform:translateX(-100%);animation:shim 1.3s linear infinite}
@keyframes shim{to{transform:translateX(100%)}}
.pic img{width:100%;height:100%;object-fit:cover;display:block;opacity:0;transition:opacity .3s}
.pic img.on{opacity:1}
.pic .ph{position:absolute;inset:0;display:grid;place-items:center;font-size:11.5px;color:var(--mut);padding:6px}
.soldtag{position:absolute;top:6px;inset-inline-start:6px;padding:2px 9px;border-radius:9px;font-size:10.5px;font-weight:800;letter-spacing:.5px;color:#fff;
 background:linear-gradient(120deg,#e23a62,#b41d43);box-shadow:0 6px 14px -6px #e23a62cc;pointer-events:none}
.nftag{position:absolute;inset:0;display:grid;background:#be102455;pointer-events:none}
.nftag span{position:absolute;left:50%;top:50%;width:230%;transform:translate(-50%,-50%) rotate(-24deg);padding:3px 0;text-align:center;
 font-size:13px;font-weight:900;letter-spacing:2px;color:#fff;background:#d3122bdd;white-space:nowrap}
.char b{font-size:13px;line-height:1.45;overflow-wrap:anywhere}
.crow{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11.5px;color:var(--mut)}
.tier{display:inline-flex;padding:1px 9px;border-radius:99px;font-size:10.5px;font-weight:700;color:var(--c,var(--com));
 background:color-mix(in srgb,var(--c,var(--com)) 13%,transparent);border:1px solid color-mix(in srgb,var(--c,var(--com)) 38%,transparent)}
.tier.Legendary{--c:var(--leg)}.tier.Divine{--c:var(--div)}.tier.Mystical{--c:var(--mys)}.tier.Supreme{--c:var(--sup)}
.tier.Cataphract{--c:#c96a2e}.tier.CrossVerse{--c:#5a9be0}
.small-note{margin:14px 2px 0;color:var(--mut);font-size:12px}

/* ---- skeleton blocks ---- */
.skg{border-radius:18px;background:var(--surf2);position:relative;overflow:hidden}
.skg::after{content:"";position:absolute;inset:0;background:linear-gradient(100deg,transparent 30%,color-mix(in srgb,var(--txt) 10%,transparent) 50%,transparent 70%);
 transform:translateX(-100%);animation:shim 1.3s linear infinite}

footer{max-width:1180px;margin:0 auto;padding:0 clamp(14px,4vw,28px) 26px;color:var(--mut);font-size:12px;display:flex;gap:8px;align-items:center}
footer svg{width:14px;height:14px;opacity:.7}
.toast{position:fixed;z-index:20;inset-inline:0;bottom:22px;margin-inline:auto;width:max-content;max-width:90vw;padding:9px 17px;border-radius:99px;
 background:var(--txt);color:var(--bg);font-weight:600;opacity:0;translate:0 14px;transition:.25s;pointer-events:none}
.toast.on{opacity:1;translate:0 0}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
@media(max-width:560px){.acards{grid-template-columns:repeat(auto-fill,minmax(160px,1fr))}.cgrid{grid-template-columns:repeat(auto-fill,minmax(104px,1fr));gap:9px}
 h1{font-size:17px}.brand svg{width:26px;height:26px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}html{scroll-behavior:auto}}
/* ---- same look as the panel: font, glow background, glass surfaces, pills ---- */
:root{--b1:#c9c2ff;--b2:#bfe6ff}:root[data-theme=dark]{--b1:#3b2f8f;--b2:#153f6b}
:root[data-mono]{--acc:#222;--acc2:#666;--b1:#fff;--b2:#e4e4e4;--bg:#f2f2f2;--surf2:#e9e9e9;--line:#ddd;--txt:#141414;--mut:#666}
:root[data-mono][data-theme=dark]{--acc:#777;--acc2:#444;--b1:#161616;--b2:#0c0c0c;--bg:#050505;--solid:#141414;--surf:#141414cc;--surf2:#222;--line:#2b2b2b;--txt:#f2f2f2;--mut:#999}
body{font:14px/1.8 Vazirmatn,Tahoma,system-ui,sans-serif;background:radial-gradient(55% 45% at 90% 0,var(--b1),transparent 70%),radial-gradient(50% 45% at 0 25%,var(--b2),transparent 70%),var(--bg);background-attachment:fixed}
.top{top:12px;max-width:1136px;margin:12px auto 0;width:calc(100% - 28px);border:1px solid #ffffff33;border-radius:32px;padding:10px 18px;background:var(--surf);box-shadow:var(--sh)}
h1{font-weight:900}
.search,.csearch{border-radius:99px;background:var(--solid)}
.btn{border:0;border-radius:99px;min-height:40px}
.badge,.tier,.chip{border-color:transparent}.chip{background:var(--surf);box-shadow:var(--sh)}
.note,.empty{border-radius:24px;background:var(--surf)}
.acard,.char{background:var(--surf);border-color:#ffffff33;backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px)}
.acard{border-radius:24px;padding:16px 18px}.acard::after{display:none}
.char{border-radius:26px}.pic{border-radius:18px}
.skg{border-radius:24px!important}
footer{justify-content:center}
</style>
</head>
<body>
<header class="top">
 <div class="brand">
  <svg viewBox="0 0 48 48" aria-hidden="true"><defs><linearGradient id="g" x2="1" y2="1"><stop stop-color="#5b54e8"/><stop offset="1" stop-color="#c05cf0"/></linearGradient></defs>
  <rect width="48" height="48" rx="24" fill="url(#g)"/><path d="M33 15a13 13 0 1 0 0 18" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round"/><circle cx="31" cy="24" r="4.5" fill="#fff"/></svg>
  <h1>کلکسیون</h1><span class="badge" id="nb" hidden></span>
 </div>
 <input type="search" class="search" id="q" placeholder="جستجوی انیمه، یا اسم / ID کاراکتر" aria-label="جستجو">
</header>
<main>
 <div id="note"></div>
 <div id="abar" class="abar" hidden></div>
 <div id="chipsbar" class="chipsbar" hidden>
  <div id="chips" class="chips" hidden></div>
  <input type="search" class="csearch" id="cq" placeholder="جستجو در همین انیمه…" aria-label="جستجوی کاراکتر در این انیمه">
 </div>
 <div id="grid" class="acards" aria-live="polite"></div>
 <div id="more"></div>
 <p class="small-note">این صفحه فقط برای نمایش است؛ برای دیدن بزرگ هر عکس روی کاراکتر بزن.</p>
</main>
<footer><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="5" y="3" width="14" height="18" rx="3"/><path d="M10 7h4"/></svg>
 نمایش عمومی کلکسیون · Catch Panel</footer>
<div class="toast" id="toast" role="status"></div>
<script type="application/json" id="data">__DATA__</script>
<script>
(function(){
'use strict';
const KEY=JSON.parse(document.getElementById('data').textContent).key;
const $=id=>document.getElementById(id),$$=s=>[...document.querySelectorAll(s)],fa=n=>Number(n||0).toLocaleString('fa-IR');
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const slug=s=>encodeURIComponent((String(s).match(/[\p{L}\p{N}]+/gu)||[s]).join('-'));
/* theme: the same choice as in the panel */
try{const m=localStorage.getItem('cp_theme')||'system',dark=m==='dark'||m==='black'||(m==='system'&&matchMedia('(prefers-color-scheme:dark)').matches),d=document.documentElement;
 d.dataset.theme=dark?'dark':'light';d.toggleAttribute('data-mono',m==='black'||m==='white');
 const tc=document.querySelector('meta[name=theme-color]');if(tc)tc.content=dark?'#12132a':'#eef0fb'}catch(e){}

/* ---- state ---- */
const V={list:null,err:'',aq:'',alim:120,anime:'',chars:null,rar:'all',clim:120,sr:null,sq:'',shown:[],busy:0};
let toastT;function toast(t){const e=$('toast');e.textContent=t;e.className='toast on';clearTimeout(toastT);toastT=setTimeout(()=>e.className='toast',1800)}
async function get(path){const r=await fetch(path+(path.includes('?')?'&':'?')+'k='+encodeURIComponent(KEY),{headers:{'Accept':'application/json'}});
 let j=null;try{j=await r.json()}catch(e){}if(!r.ok)throw new Error((j&&j.error)||('خطا '+r.status));return j}
const img=(id,size,dl)=>'/img/'+encodeURIComponent(id)+'?size='+size+'&k='+encodeURIComponent(KEY)+(dl?'&dl=1':'');

/* rarity badge: the same tiers as the panel */
const EMO=/[\p{Extended_Pictographic}\u{FE0F}\u{200D}]/gu,EMT={'\u269C':'Divine','\u{1F4AE}':'Mystical','\u2753':'Supreme','\u{1F7E1}':'Legendary'};
function tierOf(r){const raw=String(r||''),l=raw.toLowerCase(),k=Object.keys(EMT).find(x=>raw.includes(x));
 const c=l.includes('legend')?'Legendary':l.includes('divine')?'Divine':l.includes('mystic')?'Mystical':l.includes('supreme')?'Supreme':l.includes('cataphract')?'Cataphract':l.includes('cross verse')||l.includes('crossverse')?'CrossVerse':(k?EMT[k]:'');
 return{cls:c,text:raw.replace(EMO,'').trim()||c||''}}
const rb=r=>{const t=tierOf(r);return t.text?'<span class="tier '+t.cls+'">'+esc(t.text)+'</span>':''};
const badges=c=>{const s=+c.sold||0,k=+c.nf||0;
 return (k?'<i class="nftag"><span>NOT FOUND'+(k<(+c.n||k)?' ×'+fa(k):'')+'</span></i>':'')+
        (s?'<i class="soldtag">SOLD'+((+c.n)&&s<(+c.n)?' ×'+fa(s):'')+'</i>':'')};

/* ---- lazy pictures ---- */
let io=null;
function observe(){$$('.pic[data-img] img[data-src]').forEach(el=>{if(io)io.observe(el);else el.src=el.dataset.src})}
if('IntersectionObserver' in window)io=new IntersectionObserver(es=>es.forEach(en=>{if(!en.isIntersecting)return;io.unobserve(en.target);
 en.target.src=en.target.dataset.src;delete en.target.dataset.src}),{rootMargin:'420px'});
/* load / error of the thumbnails (resource events do not bubble: capture them at the top) */
document.addEventListener('load',e=>{const t=e.target;if(t.tagName==='IMG'&&t.dataset.img!==undefined){t.classList.add('on');
 const p=t.closest('.pic');if(p)p.classList.remove('sk')}},true);
document.addEventListener('error',e=>{const t=e.target;if(t.tagName==='IMG'&&t.dataset.img!==undefined){const p=t.closest('.pic');
 if(p){p.classList.remove('sk');t.remove();const ph=p.querySelector('.ph');if(ph)ph.hidden=false}}},true);

/* ---- cards ---- */
const charCard=(c,i)=>'<button class="char" data-a="cview" data-i="'+i+'" aria-label="'+esc(c.name||c.char_id||'')+'">'+
 '<span class="pic'+(c.img&&c.char_id?' sk':'')+'"'+(c.img&&c.char_id?' data-img="'+esc(c.char_id)+'"':'')+'>'+
 (c.img&&c.char_id?'<img alt="" decoding="async" loading="lazy" data-src="'+esc(img(c.char_id,'s'))+'">':'')+
 '<span class="ph"'+(c.img&&c.char_id?' hidden':'')+'>بدون تصویر</span>'+badges(c)+'</span>'+
 '<b>'+esc(c.name||'؟')+'</b><span class="crow"><span class="mono">'+esc(c.char_id||'—')+'</span>'+rb(c.rarity)+'</span>'+
 (+c.n>1?'<span class="crow"><span>'+fa(c.n)+' بار گرفته‌شده</span></span>':'')+'</button>';
const animeCard=a=>'<button class="acard" data-a="aopen" data-name="'+esc(a.anime)+'"><b>'+esc(a.anime)+'</b>'+
 '<small>'+fa(a.chars)+' کاراکتر · '+fa(a.catches)+' بار گرفته‌شده</small></button>';
const SKG=(cls,n)=>'<div class="'+cls+'" style="grid-column:1/-1">'+Array.from({length:n},()=>'<div class="skg" style="height:'+(cls==='acards'?'76px':'186px')+';border-radius:18px"></div>').join('')+'</div>';

/* ---- painting ---- */
function note(t,bad){$('note').innerHTML=t?'<div class="note'+(bad?' bad':'')+'">'+t+'</div>':''}
function paintBar(){const b=$('abar'),cb=$('chipsbar'),ch=$('chips'),q=$('q');
 if(!V.anime){b.hidden=true;b.innerHTML='';cb.hidden=true;ch.hidden=true;ch.innerHTML='';q.hidden=false;return}
 const all=V.chars||[],rs=[...new Set(all.map(c=>c.rarity||'?'))],cnt={};
 all.forEach(c=>{const k=c.rarity||'?';cnt[k]=(cnt[k]||0)+1});
 b.hidden=false;b.innerHTML='<button class="btn" data-a="aback"><svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg>همه‌ی انیمه‌ها</button>'+
  '<h2>'+esc(V.anime)+'</h2>'+(V.chars?'<span class="badge">'+fa(all.length)+' کاراکتر</span>':'');
 q.hidden=true;cb.hidden=false;                                    /* inside an anime the inline search takes over */
 ch.hidden=rs.length<2;
 ch.innerHTML=rs.length<2?'':[['all','همه',all.length],...rs.map(r=>[r,esc(r),cnt[r]||0])]
  .map(x=>'<button class="chip" data-a="rar" data-v="'+x[0]+'" aria-pressed="'+(V.rar===x[0])+'"><span>'+x[1]+'</span><span class="cc">'+fa(x[2])+'</span></button>').join('')}
function paint(){paintBar();const g=$('grid'),m=$('more');
 if(V.anime){                                    /* one anime: its characters */
  if(!V.chars){g.className='cgrid';g.innerHTML=V.err?'':SKG('cgrid',10);m.innerHTML='';
   note(V.err?'<b>دریافت نشد:</b> '+esc(V.err)+' <button class="btn" data-a="retry" style="margin-inline-start:8px">دوباره</button>':'',!!V.err);observe();return}
  const s=V.aq.trim().toLowerCase(),l=V.chars.filter(c=>(V.rar==='all'||(c.rarity||'?')===V.rar)&&(!s||(c.name+' '+c.char_id).toLowerCase().includes(s)));
  V.shown=l.slice(0,V.clim);g.className='cgrid';
  g.innerHTML=V.shown.map((c,i)=>charCard(c,i)).join('')||'<div class="empty">کاراکتری پیدا نشد</div>';
  m.innerHTML=l.length>V.clim?'<p class="more"><button class="btn" data-a="cmore">نمایش بیشتر ('+fa(l.length-V.clim)+')</button></p>':'';
  note('');observe();return}
 if(V.sr&&V.sr.length){                          /* character search across every anime */
  V.shown=V.sr.slice(0,V.alim);g.className='cgrid';
  g.innerHTML=V.shown.map((c,i)=>charCard(c,i)).join('');
  m.innerHTML=V.sr.length>V.alim?'<p class="more"><button class="btn" data-a="smore">نمایش بیشتر ('+fa(V.sr.length-V.alim)+')</button></p>':'';
  note('نتیجه‌ی جستجوی کاراکتر برای «'+esc(V.sq)+'»');observe();return}
 if(!V.list){g.className='acards';g.innerHTML=V.err?'':SKG('acards',9);m.innerHTML='';
  note(V.err?'<b>دریافت نشد:</b> '+esc(V.err)+' <button class="btn" data-a="retry" style="margin-inline-start:8px">دوباره</button>':'',!!V.err);observe();return}
 const s=V.aq.trim().toLowerCase(),l=V.list.filter(a=>!s||a.anime.toLowerCase().includes(s));
 g.className='acards';
 g.innerHTML=l.slice(0,V.alim).map(animeCard).join('')||'<div class="empty">انیمه‌ای پیدا نشد. فقط کاراکترهای ثبت‌شده در تاریخچه‌ی catch اینجا دیده می‌شوند.</div>';
 m.innerHTML=l.length>V.alim?'<p class="more"><button class="btn" data-a="amore">نمایش بیشتر ('+fa(l.length-V.alim)+')</button></p>':'';
 note('');observe()}

/* ---- data ---- */
async function loadList(){const my=++V.busy;V.err='';paint();
 try{const r=await get('/api/viewer/anime');if(my!==V.busy)return;V.list=r.anime;
  const b=$('nb');b.hidden=!V.list.length;b.textContent=V.list.length?fa(V.list.length)+' انیمه':''}
 catch(e){if(my!==V.busy)return;V.err=e.message}
 paint()}
async function openAnime(name){const my=++V.busy;V.anime=name;V.chars=null;V.rar='all';V.clim=120;V.sr=null;V.err='';V.aq='';$('cq').value='';paint();
 try{const r=await get('/api/viewer/characters?name='+encodeURIComponent(name));if(my!==V.busy)return;V.chars=r.characters;if(r.name)V.anime=r.name}
 catch(e){if(my!==V.busy)return;V.err=e.message}
 paint()}
function closeAnime(){V.anime='';V.chars=null;V.sr=null;V.err='';V.alim=120;V.aq=$('q').value.trim();$('cq').value='';paint()}

/* ---- search: anime names locally, characters through the API ---- */
let st=0,mark=0;
$('q').addEventListener('input',()=>{clearTimeout(st);st=setTimeout(()=>{const q=V.aq=$('q').value.trim();
 if(!q){V.sr=null;paint();return}                                  /* cleared: the plain lists again */
 if(V.anime){V.clim=120;paint();return}                            /* inside an anime: filter locally */
 if(q.length<2&&!/^[0-9۰-۹]+$/.test(q)){V.sr=null;paint();return}
 const my=++V.busy;mark++;paint();                                 /* skeleton while asking */
 setTimeout(async()=>{if(mark!==st)return;try{const r=await get('/api/viewer/search?q='+encodeURIComponent(q));
  if(my!==V.busy)return;V.sr=r.characters;V.sq=q;V.alim=120}catch(e){if(my!==V.busy)return;V.sr=null;V.err=e.message}paint()},200)},220)});

/* ---- per-anime search bar: filters only the open anime's characters, next to the chips ---- */
let st2=0;
$('cq').addEventListener('input',()=>{clearTimeout(st2);st2=setTimeout(()=>{V.aq=$('cq').value.trim();V.clim=120;paint()},150)});

/* ---- hash routing: #a=<slug> is one anime ---- */
function route(){const h=location.hash.replace(/^#a=/,'');
 if(!h){closeAnime();return}
 let name='';try{name=decodeURIComponent(h)}catch(e){}
 const hit=(V.list||[]).find(a=>slug(a.anime).toLowerCase()===slug(name).toLowerCase());
 if(!hit){closeAnime();return}
 if(V.anime&&slug(V.anime).toLowerCase()===slug(hit.anime).toLowerCase())return;
 openAnime(hit.anime)}
addEventListener('hashchange',route);

/* ---- clicks ---- */
document.addEventListener('click',e=>{const b=e.target.closest('[data-a]');if(!b)return;const a=b.dataset.a;
 if(a==='aopen')location.hash='#a='+slug(b.dataset.name);
 else if(a==='aback')location.hash='';
 else if(a==='rar'){V.rar=b.dataset.v;V.clim=120;paint()}
 else if(a==='cmore'){V.clim+=240;paint()}
 else if(a==='amore'||a==='smore'){V.alim+=240;paint()}
 else if(a==='retry'){if(V.anime)openAnime(V.anime);else loadList()}
 else if(a==='cview'){const c=V.shown[+b.dataset.i];
  if(!c||!/^[0-9]{1,15}$/.test(String(c.char_id||'')))return toast('این کاراکتر شناسه ندارد');
  const ids=V.shown.map(x=>x&&x.char_id).filter(x=>x&&/^[0-9]{1,15}$/.test(String(x))).map(String).filter((x,i,arr)=>arr.indexOf(x)===i);
  const at=Math.max(0,ids.indexOf(String(c.char_id))),from=Math.max(0,Math.min(at-30,ids.length-60)),win=ids.slice(from,from+60);
  location.href='/view/'+encodeURIComponent(c.char_id)+'?k='+encodeURIComponent(KEY)+(win.length>1?'&l='+win.join(','):'')}});
if(!('IntersectionObserver' in window))observe();

/* ---- boot ---- */
loadList().then(route);
})();
</script>
</body>
</html>
"""
