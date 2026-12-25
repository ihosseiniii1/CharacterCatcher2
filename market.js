/* Black market, character profile and anime pages.
   They are real pages of the panel (/market, /char/<id>, /anime/<name>): they live inside the site's own shell, so the
   rail, header, footer, wallpaper, page motion, address and Back button are the site's. Built from its parts (window.CP). */
(()=>{
'use strict';
const CP=window.CP;
const {api,esc,toast,go,animeSlug,ic,inFx,outFx,FX,rb,fa,RM,EASE_IN,PILL}=CP;
const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
const idle=f=>'requestIdleCallback' in window?requestIdleCallback(f,{timeout:900}):setTimeout(f,150);
const anim=(el,kf,o)=>!el||RM.matches||!el.animate?Promise.resolve():el.animate(kf,{duration:360,easing:EASE_IN,fill:'backwards',...o}).finished.catch(()=>{});

/* ---------- look ---------- */
const CSS=`
.xp{--px:22px}
[data-x]{cursor:var(--c-hand)}.xp [hidden],#top [hidden]{display:none!important}
.xh{--r:var(--acc);position:relative}
.xh.legendary{--r:var(--leg)}.xh.divine{--r:var(--div)}.xh.mystical{--r:var(--mys)}.xh.supreme{--r:var(--sup)}.xh.cataphract{--r:var(--cat)}.xh.crossverse{--r:var(--cvs)}
.xlogo{flex:none;width:38px;height:38px}.xlogo .f{fill:currentColor;stroke:none;opacity:.22}
.xnav{display:flex;align-items:center;gap:6px}.xnav small{min-width:50px;text-align:center}
.xsec{margin:4px 6px 8px;font-size:14px}
/* profile */
.xmain{display:grid;grid-template-columns:minmax(0,380px) minmax(0,1fr);gap:28px;align-items:start}
.xside{position:sticky;top:84px}.xinfo{min-width:0}
.xart.pic{aspect-ratio:4/5;border-radius:34px;touch-action:pan-y;box-shadow:0 0 0 3px var(--solid),0 0 0 6px color-mix(in srgb,var(--r) 75%,transparent)}
.xart img{position:absolute;inset:0}.xart .xl{animation:fade .4s}.xart:hover img{transform:scale(1.04)}
.xexp{position:absolute;z-index:2;bottom:12px;inset-inline-start:12px;display:inline-flex;align-items:center;gap:6px;padding:1px 13px;border-radius:99px;background:#0009;color:#fff;font-size:12.5px;backdrop-filter:blur(8px)}.xexp .i{width:16px;height:16px}
.xmeta{display:flex;flex-wrap:wrap;gap:8px;align-items:center;min-height:32px}.xmeta .tier{padding:2px 14px;font-size:13px;background:color-mix(in srgb,var(--c) 14%,var(--solid))}
.xname{margin:10px 0 4px;font-size:clamp(28px,5vw,42px);font-weight:900;line-height:1.3;overflow-wrap:anywhere}
.xstats{display:grid;grid-template-columns:repeat(3,1fr);margin:16px 0;border-radius:26px;background:var(--surf);box-shadow:var(--sh);border:1px solid var(--line);text-align:center;overflow:hidden}
.xstats>div{padding:14px 8px;color:var(--mut);font-size:12px}.xstats>div+div{border-inline-start:1px solid var(--line)}.xstats b{display:block;font-size:26px;font-weight:900;line-height:1.4;color:var(--txt)}
.xacts{display:flex;flex-wrap:wrap;gap:8px}.xacts .pri{flex:1 0 100%;min-height:46px}
.xtabs{margin:18px 0 12px}.xbox{margin:0;min-height:130px}
.xav{width:42px;height:42px;flex:none;display:grid;place-items:center;border-radius:50%;background:var(--surf2);color:var(--acc);font-weight:800}
/* anime */
.xfan{display:flex;justify-content:center;padding:18px 0 8px}
.xfan .pic{width:clamp(76px,17vw,124px);aspect-ratio:3/4;flex:none;margin-inline:-9px;border-radius:20px;border:3px solid var(--solid);box-shadow:0 14px 28px -14px #0009}
.xfan .pic:nth-child(odd){transform:translateY(12px) rotate(-4deg)}.xfan .pic:nth-child(even){transform:rotate(3deg)}.xfan .pic:nth-child(3){z-index:1;transform:translateY(-4px) scale(1.08)}
.xc0{text-align:center;margin:18px 0 0;font-size:clamp(26px,5vw,38px);font-weight:900;line-height:1.3;overflow-wrap:anywhere}
.xp .char{content-visibility:auto;contain-intrinsic-size:auto 250px}
.xp .char .ck{display:block}.xp .char .ck::before{content:"";position:absolute;inset:-10px}
.xp .char.picked .ck{animation:xpop .35s cubic-bezier(.3,1.6,.5,1)}@keyframes xpop{from{transform:scale(.6)}}
.xmore{text-align:center;margin:18px 0 0}
/* black market */
.xhero{background:linear-gradient(135deg,color-mix(in srgb,var(--acc) 15%,transparent),transparent 62%),var(--surf)}
.xhrow{display:flex;align-items:center;gap:16px;margin-bottom:18px}.xhrow .xlogo{width:64px;height:64px}.xhrow h2{font-size:20px;font-weight:900;margin:0}.xhrow p{margin:2px 0 0}
.xhead{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.xhead>div:first-child{flex:1 1 220px;min-width:0}.xhead small{display:block}.xsel{flex:1 1 280px;min-width:0}
.xsrc{display:flex;gap:10px;overflow-x:auto;padding:4px var(--px) 10px;margin:0 calc(var(--px) * -1) 6px;scrollbar-width:none;-webkit-mask-image:linear-gradient(90deg,transparent,#000 var(--px),#000 calc(100% - var(--px)),transparent);mask-image:linear-gradient(90deg,transparent,#000 var(--px),#000 calc(100% - var(--px)),transparent)}
.xsrc::-webkit-scrollbar{display:none}
.xacc{flex:none;min-width:150px;text-align:start;padding:12px 16px;border-radius:24px;background:var(--solid);border:1px solid var(--line);outline:2px solid transparent;outline-offset:-2px;transition:transform .25s,outline-color .25s,background .25s}
.xacc:hover{transform:translateY(-3px)}.xacc:active{transform:scale(.97)}.xacc[aria-pressed=true]{outline-color:var(--acc);background:color-mix(in srgb,var(--acc) 10%,var(--solid))}
.xacc b{display:flex;align-items:center;gap:8px}.xacc small{display:block;color:var(--mut)}
.xtools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:6px 0 16px}.xtools .search{flex:1 1 220px;max-width:340px}
@media(max-width:760px){.xmain{grid-template-columns:1fr;gap:16px}.xside{position:static;max-width:340px;width:100%;margin:auto}}
@media(max-width:700px){.xp{--px:12px}.xstats b{font-size:22px}.xhrow .xlogo{width:52px;height:52px}}
`;
document.head.insertAdjacentHTML('beforeend','<style id="xcss">'+CSS+'</style>');

/* ---------- helpers ---------- */
const META=new Map();
const remember=a=>(a||[]).forEach(c=>c&&c.char_id&&META.set(String(c.char_id),{...META.get(String(c.char_id)),...c}));
const lv=r=>(String(r||'').normalize('NFKC').toLowerCase().match(/legendary|divine|mystical|supreme|cataphract|crossverse/)||[''])[0];
const when=t=>new Date(t*1000).toLocaleDateString('fa-IR');
const fail=e=>{if(!e||e.message==='401')return;toast(e.message||'خطا',1)};
const put=(el,h)=>{if(!el||el._h===h)return false;el._h=h;el.innerHTML=h;return true};
const arr=d=>'<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="'+d+'"/></svg>';
const DL='<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 11l5 5 5-5M5 20h14"/></svg>';
const CPY='<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><rect class="f" x="8" y="8" width="12" height="12" rx="3"/><rect x="8" y="8" width="12" height="12" rx="3"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></svg>';
const sk=(w,h,r=12)=>'<i class="sk" style="width:'+(typeof w==='number'?w+'px':w)+';height:'+h+'px;border-radius:'+r+'px;flex:none"></i>';
/* SOLD tag over the picture (the CSS lives in the panel) */
const nfTag=(k,n)=>'<i class="nftag"><span>NOT FOUND'+(n&&k<n?' ×'+fa(k):'')+'</span></i>';
const soldB=c=>{if(!c)return'';const k=+c.nf||(+c.gifted===2?1:0),s=+c.sold||(+c.gifted===1?1:0);
  return(k?nfTag(k,c.n):'')+(s?'<i class="soldtag">SOLD'+(c.sold&&c.n&&c.sold<c.n?' ×'+fa(c.sold):'')+'</i>':'')};
const skRows=n=>Array.from({length:n},()=>'<div class="line">'+sk(42,42,50)+'<span>'+sk('55%',14,8)+sk('30%',11,8)+'</span></div>').join('');
const skGrid=()=>Array.from({length:8},()=>'<div class="char"><i class="sk" style="height:180px;border-radius:20px"></i><i class="sk" style="width:60%;height:14px;margin-inline:auto"></i></div>').join('');
const pic=id=>{const u=id&&CP.IMG.mem.get(id+':s');return u&&!CP.IMG.none.has(id)?'<span class="pic done"><img src="'+u+'" alt="" decoding="async"></span>':'<span class="pic" data-img="'+esc(id)+'"><span class="ph mut">'+ic('image')+'</span></span>'};
const R=(L,k)=>$('[data-r="'+k+'"]',L.el);
const fanGet=n=>{try{return JSON.parse(localStorage.getItem('cp_fan')||'{}')[n]||null}catch(e){return null}};
const fanSet=(n,ids)=>{try{const o=JSON.parse(localStorage.getItem('cp_fan')||'{}');if(ids&&ids.length)o[n]=ids;else delete o[n];localStorage.setItem('cp_fan',JSON.stringify(o))}catch(e){}};
const count=(el,to)=>{const n=+to||0;if(RM.matches||n<2){el.textContent=fa(n);return}const t0=performance.now();(function f(t){const k=Math.min(1,(t-t0)/650);el.textContent=fa(Math.round(n*(1-Math.pow(1-k,3))));if(k<1&&el.isConnected)requestAnimationFrame(f)})(t0)};
const stagger=g=>[...g.children].slice(0,24).forEach((c,i)=>anim(c,FX.pop,{duration:420,delay:Math.min(i,12)*35}));
let io=null;
function observePics(root){const els=$$('.pic[data-img]',root);if(!els.length)return;
  if(!('IntersectionObserver' in window)){els.forEach(p=>CP.loadPic(p));return}
  io=io||new IntersectionObserver(es=>es.forEach(en=>{if(en.isIntersecting){io.unobserve(en.target);CP.loadPic(en.target)}}),{rootMargin:'400px'});
  els.forEach(p=>io.observe(p))}
const LOGO=(()=>{const inner=ic('pirate').replace(/^<svg[^>]*>/,'').replace(/<\/svg>$/,'');
  return '<svg class="xlogo" viewBox="0 0 48 48" role="img" aria-label="بلک مارکت"><defs><linearGradient id="xlg" x2="1" y2="1"><stop style="stop-color:var(--lg1,#2b2566)"/><stop offset="1" style="stop-color:var(--lg2,#8a3fd0)"/></linearGradient></defs><rect width="48" height="48" rx="24" fill="url(#xlg)"/><g transform="translate(8.4 8.4) scale(1.3)" style="color:var(--lgi,#fff)" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+inner+'</g></svg>'})();

/* ---------- the page that is mounted right now ---------- */
let CUR=null,vOpen=false,vSkip=false,pend=null;
const cur=k=>{const L=CUR;return L&&L.el.isConnected&&$('#xp')===L.el&&(!k||L.kind===k)?L:null};
const viewing=()=>!!$('#viewer .vbox');
const setTopInfo=(L,title,extra)=>{L.top={title,extra:extra||''};CP.header()};
CP.topInfo=page=>CUR&&CUR.kind===page&&CUR.top?CUR.top:{title:page==='char'?'پروفایل کاراکتر':'انیمه',extra:''};
CP.mount=page=>{const root=$('#xp');if(!root)return;const L=CUR={el:root,kind:page,s:{},top:null};
  if(page==='market')mkMount(L);else if(page==='char')chMount(L);else anMount(L)};
/* the panel's popstate handler asks first: this only handles the picture viewer's own history entry */
CP.pop=()=>{if(vOpen){vOpen=false;if(viewing())CP.closeViewer();return true}if(vSkip){vSkip=false;return true}return false};
new MutationObserver(()=>{if(vOpen&&!viewing()){vOpen=false;vSkip=true;history.back();setTimeout(()=>{vSkip=false},900)}}).observe($('#viewer'),{childList:true});

/* ---------- data ---------- */
const PC=new Map(),M={st:null,at:0,src:0,items:[],sel:new Map(),q:'',lim:120,y:0};   // sel: account id -> Set(char ids)
let list=[];
const selOf=a=>M.sel.get(a)||new Set();
const totalSel=()=>{let n=0;M.sel.forEach(s=>n+=s.size);return n};
/* the server's answer is kept in this browser; without a connection the kept one is shown */
const saved=(key,req)=>req.then(d=>{CP.metaPut(key,d);return d},async e=>{if(e.net){const d=await CP.metaGet(key);if(d)return d}throw e});
function getProfile(id,force){const c=PC.get(id);
  if(c&&!force){if(c.p)return c.p;if(Date.now()-c.at<20000)return Promise.resolve(c.d)}
  if(PC.size>60)PC.delete(PC.keys().next().value);
  const p=saved('prof:'+id,api('/api/char/'+encodeURIComponent(id)+'/profile')).then(d=>{PC.set(id,{at:Date.now(),d});return d},e=>{PC.delete(id);throw e});
  PC.set(id,{at:0,p});return p}
function getMarket(force){if(!force&&M.st&&Date.now()-M.at<4000)return Promise.resolve(M.st);
  return api('/api/market').then(m=>{M.st=m;M.at=Date.now();return m},()=>M.st)}

/* ---------- moving between pages ---------- */
const flipSource=f=>{if(!f||!f.isConnected)return null;return f.matches&&f.matches('.pic')?f:(f.querySelector&&f.querySelector('.pic'))||f};
function leave(){const m=cur('market');if(m)M.y=scrollY;const pg=CP.page;if(pg!=='char'&&pg!=='anime')CP.setPar(pg)}
function openChar(id,ids,from){id=String(id);if(ids)list=[...new Set(ids.map(String))];if(!list.includes(id))list=[id];
  const s=flipSource(from);pend=s?{r:s.getBoundingClientRect(),t:Date.now()}:null;leave();go('/char/'+encodeURIComponent(id))}
function openAnime(name,from){pend=null;leave();go('/anime/'+animeSlug(name))}
function flipKf(art,a){const b=art.getBoundingClientRect();
  if(!a||!a.width||!b.width||a.bottom<0||a.top>innerHeight||a.right<0||a.left>innerWidth)return null;const s=a.width/b.width;
  return[{transform:'translate('+(a.left+a.width/2-b.left-b.width/2)+'px,'+(a.top+a.height/2-b.top-b.height/2)+'px) scale('+s+')',borderRadius:(22/s)+'px'},{transform:'none',borderRadius:'34px'}]}

/* ---------- profile ---------- */
function chMount(L){const id=String(CP.arg),nm=!/^\d+$/.test(id);   // /char/<number> = one catch, /char/<name> = the character's own profile
  if(!nm&&!list.includes(id))list=[id];
  L.s={id,tab:nm?'var':'own',d:null,n:0,err:'',name:nm,cid:''};   // the whole character opens on its variants (like the collection); one catch opens on its holders
  pfShell(L);pfNav(L);pfHead(L);pfStats(L);pfActs(L);pfBody(L);pfArt(L);
  const f=pend&&Date.now()-pend.t<3000?pend.r:null;pend=null;const kf=f&&flipKf(R(L,'art'),f);
  if(kf)anim(R(L,'art'),kf,{duration:460});else anim(R(L,'art'),FX.pop,{duration:420});
  $$('.xinfo>*',L.el).forEach((e,i)=>anim(e,FX.rise,{duration:420,delay:120+i*45}));
  requestAnimationFrame(()=>CP.place(true));pfLoad(L)}
function pfShell(L){const tabs=L.s.name?[['var','واریانت‌ها'],['own','دارنده‌ها'],['log','تاریخچه'],['ani','انیمه‌ای']]
                                       :[['own','دارنده‌ها'],['log','تاریخچه'],['var','واریانت‌ها'],['ani','انیمه‌ای']];
  L.el.innerHTML='<div class="xh"><div class="xmain"><div class="xside"><button class="pic xart" data-x="full" aria-label="ویو کامل" data-r="art"></button></div>'
  +'<div class="xinfo"><div class="xmeta" data-r="meta"></div><h1 class="xname" data-r="name"></h1><div class="xstats" data-r="stats"></div><div class="xacts" data-r="acts"></div>'
  +'<div class="xtabs"><div class="seg" role="tablist">'+PILL+tabs.map(([k,n])=>'<button data-x="tab" data-v="'+k+'" aria-pressed="'+(L.s.tab===k)+'">'+n+'</button>').join('')+'</div></div>'
  +'<div class="card xbox" data-r="body"></div></div></div></div>'}
function pfNav(L){const i=list.indexOf(L.s.id);
  setTopInfo(L,'پروفایل کاراکتر',!L.s.name&&list.length>1?'<span class="xnav"><button class="btn ibtn sm" data-x="step" data-v="-1" aria-label="قبلی">'+arr('M9 5l7 7-7 7')+'</button><small class="mut" dir="ltr">'+(i+1)+' / '+list.length+'</small><button class="btn ibtn sm" data-x="step" data-v="1" aria-label="بعدی">'+arr('M15 5l-7 7 7 7')+'</button></span>':'')}
function pfHead(L){const m=META.get(L.s.id)||{},d=L.s.d||{},rar=d.rarity||m.rarity,an=d.anime||m.anime,name=d.name||m.name;
  $('.xh',L.el).className='xh '+lv(rar);
  R(L,'meta').innerHTML=(rar?rb(rar):sk(84,26,99))+(an?'<button class="btn sm" data-x="anime">'+esc(an)+arr('M15 5l-7 7 7 7')+'</button>':'');
  R(L,'name').innerHTML=name?esc(name):sk('62%',36,12)}
function pfStats(L,fresh){const d=L.s.d,box=R(L,'stats');
  const v=d?[d.holders.reduce((s,h)=>s+h.n,0),d.holders.length,d.catches]:null;
  box.innerHTML=['موجودی','اکانت','ثبت‌شده'].map(t=>'<div><b>'+(v?'':'—')+'</b>'+t+'</div>').join('');
  if(v)$$('b',box).forEach((b,i)=>fresh?count(b,v[i]):b.textContent=fa(v[i]))}
function pfActs(L){const d=L.s.d,m=M.st,id=L.s.id,to=m&&m.accounts.find(a=>a.tg_id===m.target),can=to&&d&&d.holders.find(h=>h.id!==to.id);
  R(L,'acts').innerHTML=(can?'<button class="btn pri" data-x="one" data-v="'+can.id+'"'+(m.busy?' disabled':'')+'>'+ic('gift')+'ارسال به '+esc(to.name)+'</button>':'')
  +(!L.s.name&&d&&d.base?'<button class="btn" data-x="prof" data-v="'+esc(d.base)+'">'+ic('users')+'پروفایل کاراکتر (همه‌ی واریانت‌ها)</button>':'')
  +(d&&(L.s.name||d.base||d.name)?'<button class="btn" data-x="allchar">'+ic('gift')+'انتقال کل این شخصیت</button>':'')
  +'<button class="btn" data-x="full">'+ic('full')+'ویو کامل</button><button class="btn" data-x="save">'+DL+'دانلود</button><button class="btn" data-x="copy" data-v="'+esc(id)+'">'+CPY+'<span class="mono">ID '+esc(id)+'</span></button>'}
function pfBody(L,fresh){const box=R(L,'body');if(!box)return;const d=L.s.d,tab=L.s.tab,m=M.st,to=m&&m.accounts.find(a=>a.tg_id===m.target);
  $$('[data-x=tab]',L.el).forEach(b=>b.setAttribute('aria-pressed',b.dataset.v===tab));
  let h;
  if(!d)h=L.s.err?'<div class="note bad">'+esc(L.s.err)+'</div><button class="btn" data-x="retry">'+ic('refresh')+'تلاش دوباره</button>':skRows(3);
  else if(tab==='own')h=d.holders.map(x=>'<div class="line"><span class="xav">'+esc([...x.name][0]||'?')+'</span><span>'+esc(x.name)+'<small>'+fa(x.n)+' عدد</small></span>'+(to?(x.id!==to.id?'<button class="btn sm" data-x="one" data-v="'+x.id+'"'+(m.busy?' disabled':'')+'>ارسال</button>':'<span class="badge acc">مقصد</span>'):'')+'</div>').join('')||'<div class="empty">هیچ اکانتی آن را ندارد.</div>';
  else if(tab==='log')h=d.timeline.map(t=>'<div class="line">'+ic(t.gifted?'gift':'okc')+'<span>'+esc(t.account)+'<small>'+(t.gifted?'گیفت شده':'دریافت شده')+'</small></span><small class="mut">'+when(t.at)+'</small></div>').join('')||'<div class="empty">ثبتی نیست.</div>';
  else if(tab==='var'){const vs=L.s.name?(d.related||[]):(d.variants||[]);   // the whole character: every catch of it, like the collection
   h=vs.length?'<div class="cgrid">'+vs.map(c=>charCard(c)).join('')+'</div>':'<div class="empty">واریانتی از این کاراکتر ثبت نشده.</div>'}
  else if(tab==='ani'){const vs=L.s.name?(d.anime_related||[]):(d.related||[]);   // the anime: the other characters of it
   h=vs.length?'<div class="cgrid">'+vs.map(c=>charCard(c)).join('')+'</div>':'<div class="empty">کاراکتر دیگری از این انیمه ثبت نشده.</div>'}
  box.innerHTML=h;observePics(box);if(fresh)anim(box,FX.rise,{duration:320})}
const charCard=(c,sel)=>'<button class="char'+(sel?' picked':'')+'" data-x="prof" data-v="'+esc(c.char_id)+'" data-id="'+esc(c.char_id)+'">'+(sel===undefined?'':'<i class="ck"></i>')+pic(c.char_id)+soldB(c)+'<b>'+esc(c.name||c.char_id)+(c.n>1?' <span class="mut">×'+fa(c.n)+'</span>':'')+'</b><span class="row"><span class="mono mut">'+esc(c.char_id)+'</span>'+(c.rarity?rb(c.rarity):'')+'</span></button>';
/* big picture: the thumbnail shows at once, the full picture fades in over it when ready */
async function pfArt(L){const id=L.s.cid||L.s.id,art=R(L,'art'),alive=()=>L.el.isConnected&&L.s.id===id,mem=CP.IMG.mem;
  const first=mem.get(id+':l')||mem.get(id+':s'),exp='<span class="xexp">'+ic('full')+'ویو کامل</span>';
  art.classList.toggle('done',!!first);
  art.innerHTML=(first?'<img class="xi" src="'+first+'" alt="" decoding="async">':'<span class="ph mut">'+ic('image')+'</span>')+exp;
  if(mem.has(id+':l'))return;
  try{
    if(!first){const t=await CP.getImage(id,'s',alive);if(!alive())return;if(t)art.insertAdjacentHTML('afterbegin','<img class="xi xl" src="'+t+'" alt="" decoding="async">')}
    const u=await CP.getImage(id,'l',alive);if(!alive())return;
    if(!u){art.classList.add('done');if(!art.querySelector('img'))art.innerHTML='<span class="ph mut">بدون تصویر</span>'+exp;return}
    const im=new Image();im.className='xi xl';im.alt='';im.decoding='async';im.src=u;try{await im.decode()}catch(e){}
    if(!alive())return;const old=$$('img',art);art.insertBefore(im,art.firstChild);art.classList.add('done');setTimeout(()=>old.forEach(o=>o.remove()),450)}
  catch(e){if(alive())art.classList.add('done')}}
async function pfLoad(L,force){const id=L.s.id,n=++L.s.n;L.s.err='';
  try{const [d]=await Promise.all([L.s.name?saved('nprof:'+id,api('/api/name/'+encodeURIComponent(id)+'/profile')):getProfile(id,force),getMarket()]);if(!L.el.isConnected||L.s.n!==n)return;
    L.s.d=d;L.s.cid=L.s.name?((d.related&&d.related[0]&&d.related[0].char_id)||''):'';   // the cover picture of the whole character; one catch must only ever act on its own ID
    if(!L.s.name)remember([{char_id:id,name:d.name,rarity:d.rarity,anime:d.anime,n:d.catches}]);
    else remember([...(d.related||[]),...(d.anime_related||[])]);
    pfHead(L);pfStats(L,true);pfActs(L);pfBody(L,true);
    const side=$('.xside',L.el);if(side){$$('.nftag',side).forEach(e=>e.remove());if(!L.s.name&&d.nf)side.insertAdjacentHTML('beforeend',nfTag(d.nf,d.catches))}if(L.s.name&&L.s.cid)pfArt(L);
    idle(()=>pfWarm(L))}
  catch(e){if(!L.el.isConnected||L.s.n!==n)return;L.s.err=e.message==='401'?'':(e.message||'خطا');pfBody(L)}}
function pfWarm(L){if(!L.el.isConnected||L.s.name||list.length<2)return;const i=list.indexOf(L.s.id),at=d=>list[(i+d+list.length)%list.length];
  [1,-1].forEach(d=>{const n=at(d);if(n&&n!==L.s.id)getProfile(n).catch(()=>{})});
  const nx=at(1);if(nx&&nx!==L.s.id&&!CP.IMG.mem.has(nx+':l'))CP.getImage(nx,'l',()=>L.el.isConnected).catch(()=>{})}
function pfStep(L,dir){if(L.s.name)return;const i=list.indexOf(L.s.id);if(list.length<2||i<0)return;
  const id=list[(i+dir+list.length)%list.length];L.s={...L.s,id,d:null,err:''};CP.setArg(id);
  pfNav(L);pfHead(L);pfStats(L);pfActs(L);pfBody(L);pfArt(L);
  const kf=[{opacity:0,translate:(-dir*44)+'px'},{opacity:1,translate:'0'}];
  [R(L,'art'),...$$('.xinfo>*:not(.xtabs)',L.el)].forEach((e,k)=>anim(e,kf,{duration:340,delay:k*18}));
  if(scrollY>160)scrollTo({top:0,behavior:RM.matches?'auto':'smooth'});
  pfLoad(L)}
function full(L){const d=L.s.d||{};
  if(L.s.name){const vs=(d.related||[]).filter(c=>c.char_id);if(!vs.length)return toast('واریانتی برای ویو کامل نیست',1);
   remember(vs);history.pushState({x:'viewer'},'');vOpen=true;
   return CP.viewer(vs.map(c=>({...META.get(c.char_id),char_id:c.char_id,img:true})),0,R(L,'art'))}
  remember([{char_id:L.s.id,name:d.name,rarity:d.rarity,anime:d.anime,n:d.catches,account:(d.holders||[]).map(h=>h.name).join('، ')}]);
  history.pushState({x:'viewer'},'');vOpen=true;
  CP.viewer(list.map(i=>({...META.get(i),char_id:i,img:true})),list.indexOf(L.s.id),R(L,'art'))}
async function save(L){const id=L.s.cid||L.s.id;let u=CP.IMG.mem.get(id+':l');
  try{if(!u)u=await CP.getImage(id,'l',()=>true)}catch(e){return fail(e)}
  if(!u)return toast('تصویری برای ذخیره نیست',1);
  const m=META.get(id)||{},a=document.createElement('a');a.href=u;a.download=String(m.name||'character').replace(/[^\w\u0600-\u06FF-]+/g,'_')+'_'+id+'.jpg';document.body.append(a);a.click();a.remove()}
async function copy(v){try{await navigator.clipboard.writeText(v);toast('کپی شد')}catch(e){toast('کپی نشد. شناسه: '+v,1)}}

/* ---------- anime ---------- */
async function anMount(L){const slug=String(CP.arg);
  L.s={name:slug,items:[],rar:'',lim:120,edit:false,pick:[]};
  L.el.innerHTML='<div class="xh"><div data-r="top"><div class="xfan">'+sk(110,150,20)+'</div><h1 class="xc0">'+esc(slug.replace(/-/g,' '))+'</h1></div><div class="cgrid" data-r="grid" style="margin-top:18px">'+skGrid()+'</div><div class="xmore" data-r="more"></div></div><div data-r="dock"></div>';
  setTopInfo(L,'انیمه','');
  try{let r;
    try{r=await api('/api/anime/characters?name='+encodeURIComponent(slug));CP.charsSave(r.name||slug,r.characters)}
    catch(e){if(!e.net)throw e;const m=await CP.charsSaved(slug);
      if(!m||!m.list)throw new Error('آفلاین هستی و این انیمه هنوز در مرورگر ذخیره نشده');r={name:m.name,characters:m.list}}
    if(!L.el.isConnected)return;
    L.s.name=r.name||slug;remember(r.characters.map(c=>({...c,anime:L.s.name})));L.s.items=r.characters.filter(c=>c.char_id);anTop(L);anGrid(L,true)}
  catch(e){if(!L.el.isConnected)return;R(L,'grid').innerHTML='<div class="note bad" style="grid-column:1/-1">'+esc(e.message||'خطا')+'</div>';fail(e)}}
const anExtra=L=>'<button class="btn sm" data-x="fanedit">'+ic('image')+(L.s.edit?'پایان انتخاب':'انتخاب عکس‌های بالا')+'</button><button class="btn sm" data-x="bulk">'+ic('album')+'انتخاب و دانلود گروهی</button>';
function anTop(L){const a=L.s.items,cnt={};a.forEach(c=>{const k=lv(c.rarity)||'other';cnt[k]=(cnt[k]||0)+1});
  const rare=(cnt.legendary||0)+(cnt.divine||0)+(cnt.mystical||0)+(cnt.supreme||0)+(cnt.cataphract||0)+(cnt.crossverse||0),tabs=[['','همه',a.length],...Object.keys(cnt).map(k=>[k,k==='other'?'سایر':k[0].toUpperCase()+k.slice(1),cnt[k]])];
  setTopInfo(L,'انیمه',anExtra(L));
  R(L,'top').innerHTML='<div class="xfan">'+fanIds(L).map(pic).join('')+'</div><h1 class="xc0">'+esc(L.s.name)+'</h1>'
   +'<div class="xstats"><div><b data-n="'+a.length+'">0</b>کاراکتر</div><div><b data-n="'+a.reduce((s,c)=>s+(c.n||0),0)+'">0</b>ثبت‌شده</div><div><b data-n="'+rare+'">0</b>کمیاب</div></div>'
    +'<div class="xacts" style="justify-content:center;margin:12px 0"><button class="btn pri" data-x="allanime" style="flex:0 1 320px">'+ic('gift')+'انتقال کل این انیمه</button></div>'
   +(tabs.length>2?'<div class="xtabs"><div class="seg">'+PILL+tabs.map(([k,n,c])=>'<button data-x="rar" data-v="'+k+'" aria-pressed="'+(L.s.rar===k)+'">'+n+' <small class="mut">'+fa(c)+'</small></button>').join('')+'</div></div>':'');
  $$('.xstats b',R(L,'top')).forEach(b=>count(b,b.dataset.n));observePics(R(L,'top'));
  $$('.xfan .pic',L.el).forEach((p,i)=>anim(p,[{opacity:0,translate:'0 30px'},{opacity:1,translate:'0'}],{duration:520,delay:i*70}));
  requestAnimationFrame(()=>CP.place(true))}
/* the five pictures on top: the saved choice for this anime, or the first five */
const fanAuto=L=>L.s.items.slice(0,5).map(c=>c.char_id);
function fanIds(L){if(L.s.edit&&L.s.pick.length)return L.s.pick;const ok=new Set(L.s.items.map(c=>c.char_id)),v=(fanGet(L.s.name)||[]).filter(i=>ok.has(i));return v.length?v.slice(0,5):fanAuto(L)}
function fanPaint(L){const f=$('.xfan',L.el);if(!f)return;f.innerHTML=fanIds(L).map(pic).join('');observePics(f);$$('.pic',f).forEach(p=>anim(p,FX.pop,{duration:320}))}
function fanDock(L){const n=L.s.pick.length;setDock(R(L,'dock'),L.s.edit?'<div class="bulk row"><b>'+fa(n)+' / ۵ عکس</b><span class="sp"></span><button class="btn sm" data-x="fanreset">خودکار</button><button class="btn sm" data-x="fancancel">انصراف</button><button class="btn sm pri" data-x="fansave">ذخیره</button></div>':'')}
function fanEdit(L,on){L.s.edit=on;L.s.pick=[];fanDock(L);fanPaint(L);anGrid(L);setTopInfo(L,'انیمه',anExtra(L));if(on)toast('تا ۵ کاراکتر را برای عکس‌های بالا انتخاب کن')}
function fanToggle(L,id,card){const i=L.s.pick.indexOf(id);if(i>=0)L.s.pick.splice(i,1);else{if(L.s.pick.length>=5)return toast('حداکثر ۵ عکس',1);L.s.pick.push(id)}
  card.classList.toggle('picked',L.s.pick.includes(id));fanDock(L);fanPaint(L)}
function anGrid(L,enter){const g=R(L,'grid'),all=L.s.items.filter(c=>!L.s.rar||(lv(c.rarity)||'other')===L.s.rar),shown=all.slice(0,L.s.lim);
  g.innerHTML=shown.map(c=>charCard(c,L.s.edit?L.s.pick.includes(c.char_id):undefined)).join('')||'<div class="empty" style="grid-column:1/-1">کاراکتری نیست</div>';
  R(L,'more').innerHTML=all.length>L.s.lim?'<button class="btn" data-x="more">نمایش بیشتر ('+fa(all.length-L.s.lim)+')</button>':'';
  observePics(g);if(enter)stagger(g)}

/* ---------- black market ---------- */
const mcard=c=>'<div class="char'+(selOf(M.src).has(c.char_id)?' picked':'')+'" data-id="'+esc(c.char_id)+'"><button class="ck" data-x="pick" data-v="'+esc(c.char_id)+'" aria-label="انتخاب '+esc(c.name||c.char_id)+'"></button><div data-x="prof" data-v="'+esc(c.char_id)+'">'+pic(c.char_id)+'</div><b>'+esc(c.name||c.char_id)+(c.n>1?' <span class="mut">×'+fa(c.n)+'</span>':'')+'</b><span class="row"><span class="mono mut">'+esc(c.char_id)+'</span>'+rb(c.rarity)+'</span></div>';
function mkMount(L){
  L.el.innerHTML='<section class="card xhero"><div class="xhrow">'+LOGO+'<div><h2>انتقال کاراکتر بین اکانت‌ها</h2><p class="mut">از هر اکانت پنل به یک اکانت مقصد؛ با گروه موقت و گیفت پشت‌سرهم، بدون دردسر.</p></div></div><div class="xhead" data-r="dest">'+sk('100%',44,22)+'</div></section><section class="card" data-r="job" hidden></section>'
   +'<h3 class="xsec">از کدام اکانت</h3><div class="xsrc" data-r="src">'+sk(160,62,24)+'</div>'
   +'<div class="xtools"><input type="search" class="search" id="xq" placeholder="جستجوی اسم، انیمه یا ID" aria-label="جستجو در موجودی" autocomplete="off" value="'+esc(M.q)+'"><span class="badge acc" data-r="cnt"></span><span class="sp"></span><button class="btn sm" data-x="all">انتخاب همه</button></div>'
   +'<div class="cgrid" data-r="grid">'+skGrid()+'</div><div class="xmore" data-r="more"></div><div data-r="dock"></div>';
  [...L.el.children].forEach((e,i)=>anim(e,FX.rise,{duration:420,delay:i*45}));
  if(M.st&&M.items.length){mkDest(L);mkJob(L);mkSrc(L);mkGrid(L);if(M.y){scrollTo(0,M.y);M.y=0}}
  mkLoad(L,!!(M.st&&M.items.length))}
function retryLoad(L){clearTimeout(L.s&&L.s.rt);L.s&&(L.s.rt=setTimeout(()=>{if(L.el.isConnected&&(!M.st||Date.now()-M.at>5000))mkLoad(L)},1800))}
async function mkLoad(L,warm){
  clearTimeout(L.s&&L.s.rt);
  try{await getMarket(true);if(!M.st)throw new Error('اتصال به پنل برقرار نشد')}catch(e){if(L.el.isConnected&&!warm){R(L,'grid').innerHTML='<div class="note bad" style="grid-column:1/-1">'+esc(e.message||'خطا')+'</div>';retryLoad(L)}return fail(e)}
  if(!L.el.isConnected)return;const m=M.st,ok=m.accounts.find(a=>a.id===M.src&&a.tg_id!==m.target),first=m.accounts.find(a=>a.tg_id!==m.target);
  if(!ok){M.src=first?first.id:0}     // selections survive switching the source account on purpose
  mkDest(L);mkJob(L);mkSrc(L);dock(L);await mkStock(L,warm)}
function mkDest(L){const m=M.st;if(!m)return;const el=R(L,'dest');if(el)el.hidden=false;   // a failed first load used to hide it for good
  const opts=(m.accounts.some(a=>a.tg_id===m.target)?'':'<option value="'+m.target+'" selected>'+m.target+' (داخل پنل نیست)</option>')+m.accounts.filter(a=>a.tg_id).map(a=>'<option value="'+a.tg_id+'"'+(a.tg_id===m.target?' selected':'')+'>'+esc(a.name)+(a.username?' @'+esc(a.username):'')+' · '+a.tg_id+'</option>').join('');
  put(R(L,'dest'),'<div><b>اکانت مقصد</b><small class="mut">همه‌ی کاراکترهای انتخاب‌شده به این اکانت می‌روند</small></div><div class="xsel"><select id="xto" aria-label="اکانت مقصد">'+opts+'</select></div>')}
function mkJob(L){const m=M.st,j=(m&&m.job)||{},box=R(L,'job');if(!box)return;const on=!!j.state;box.hidden=!on;
  if(!box._built){box.innerHTML='<div class="row"><b data-j="state"></b><span class="mut" data-j="src"></span><span class="sp"></span><span class="badge acc" data-j="count"></span><button class="btn sm bad" data-x="cancel" data-j="cancel">'+ic('stop')+'توقف</button></div><div class="progress" style="margin-top:12px"><i data-j="bar" style="width:0"></i></div><div class="note bad" data-j="err" style="margin:12px 0 0" hidden></div>';box._built=1}
  if(on){const q=k=>$('[data-j='+k+']',box);q('state').textContent=j.state;q('src').textContent=j.source||'';q('count').textContent=fa(j.done||0)+' / '+fa(j.total||0);
    q('bar').style.width=(j.total?Math.min(100,(j.done||0)/j.total*100):0)+'%';q('cancel').hidden=!m.busy;const e=q('err');e.hidden=!j.error;e.textContent=j.error||''}}
function mkSrc(L){const m=M.st;if(!m)return;const el=R(L,'src'),sl=el.scrollLeft;
  const h=m.accounts.filter(a=>a.tg_id!==m.target).map(a=>'<button class="xacc" data-x="src" data-v="'+a.id+'" aria-pressed="'+(a.id===M.src)+'"><b><i class="dot '+(a.online?'ok':'mut')+'"></i>'+esc(a.name)+(Number(a.tg_id)===338266658?' <span class="badge god">GOD</span>':'')+'</b><small>'+fa(a.count)+' کاراکتر'+(a.online?'':' · قطع')+'</small></button>').join('')||'<div class="empty">اکانتی برای انتقال نیست</div>';
  if(put(el,h))el.scrollLeft=sl}
async function mkStock(L,quiet){const src=M.src,g=R(L,'grid'),n=L.s.n=(L.s.n||0)+1;
  if(!src){M.items=[];return mkGrid(L)}
  if(!quiet){g.innerHTML=skGrid();R(L,'more').innerHTML=''}
  try{const r=await api('/api/market/stock?aid='+src);if(L.s.n!==n||!L.el.isConnected)return;M.items=r.items;mkGrid(L,!quiet)}
  catch(e){if(L.s.n!==n||!L.el.isConnected)return;g.innerHTML='<div class="note bad" style="grid-column:1/-1">'+esc(e.message||'خطا')+'</div>';fail(e)}}
function mkGrid(L,enter){const g=R(L,'grid');if(!g)return;const q=M.q.toLowerCase();
  const all=M.items.filter(c=>!q||(c.name+' '+c.anime+' '+c.char_id).toLowerCase().includes(q)),shown=all.slice(0,M.lim);L.s.all=all;
  remember(shown.map(c=>({char_id:c.char_id,name:c.name,rarity:c.rarity,anime:c.anime,n:c.n})));
  g.innerHTML=shown.map(mcard).join('')||'<div class="empty" style="grid-column:1/-1">'+(/^\d+$/.test(q)?'<button class="btn" data-x="manual">انتخاب ID '+esc(q)+' (خارج از لیست)</button>':'کاراکتری نیست')+'</div>';
  R(L,'cnt').textContent=fa(all.length)+' کاراکتر';
  R(L,'more').innerHTML=all.length>M.lim?'<button class="btn" data-x="more">نمایش بیشتر ('+fa(all.length-M.lim)+')</button>':'';
  observePics(g);if(enter)stagger(g);dock(L)}
function dock(L){const el=R(L,'dock');if(!el)return;const m=M.st,n=totalSel(),ac=[...M.sel].filter(([,s])=>s.size).length,to=m&&m.accounts.find(a=>a.tg_id===m.target);
  setDock(el,n?'<div class="bulk row"><b>'+fa(n)+' انتخاب‌شده'+(ac>1?' از '+fa(ac)+' اکانت':'')+'</b><span class="sp"></span><button class="btn sm" data-x="clear">لغو</button><button class="btn sm pri" data-x="send"'+(m&&m.busy?' disabled':'')+'>ارسال'+(to?' به '+esc(to.name):'')+'</button></div>':'')}
function setDock(el,h){if(!el||el._h===h)return;const had=!!el.firstElementChild;el._h=h;
  if(h){el.innerHTML=h;if(!had)inFx(el.firstElementChild,FX.pop,320)}
  else if(had)outFx(el.firstElementChild,FX.pop,320).then(()=>{if(!el._h)el.innerHTML=''})}
async function mkRefresh(){const m=await getMarket(true),L=cur('market');if(L&&m){mkJob(L);mkSrc(L);dock(L)}return m}
async function send(from,ids){
  try{await api('/api/market/send',{from,ids});M.sel.clear();toast('انتقال شروع شد');await mkRefresh();
    const L=cur('market');if(L){$$('.char.picked',L.el).forEach(c=>c.classList.remove('picked'));dock(L)}else go('market')}
  catch(e){fail(e)}}
async function sendAll(kind,name){        // every copy of one anime / one character, from all accounts at once
  try{const [n,m]=await Promise.all([api('/api/market/group?'+kind+'='+encodeURIComponent(name)),getMarket(true)]);
    if(!m)return;if(m.busy)return toast('یک انتقال در حال انجام است',1);
    if(!n.total)return toast('کاراکتری برای انتقال نیست',1);
    const to=m.accounts.find(a=>a.tg_id===m.target);
    CP.confirm(kind==='anime'?'انتقال کل انیمه':'انتقال کل شخصیت',
      fa(n.total)+' کاراکتر از '+fa(n.accounts)+' اکانت به '+esc(to?to.name:String(m.target))+' منتقل می‌شود. ادامه؟',
      ()=>api('/api/market/send',{[kind]:name}).then(()=>{toast('انتقال شروع شد');go('market')}).catch(fail))}
  catch(e){fail(e)}}
async function sendSel(){                 // several accounts hand their characters over in ONE group
  const items=[];M.sel.forEach((s,aid)=>{if(s.size)items.push({aid,ids:[...s]})});
  if(!items.length)return;
  try{await api('/api/market/send',{items});M.sel.clear();toast('انتقال '+fa(items.length)+' اکانتی شروع شد');await mkRefresh();
    const L=cur('market');if(L){$$('.char.picked',L.el).forEach(c=>c.classList.remove('picked'));dock(L)}else go('market')}
  catch(e){fail(e)}}
setInterval(()=>{const L=cur('market');if(!L||document.hidden||!(M.st&&M.st.busy))return;
  mkRefresh().then(m=>{if(m&&!m.busy&&L.el.isConnected)mkStock(L,true)})},1500);

/* ---------- events ---------- */
let swiped=0;
document.addEventListener('click',e=>{
  const t=e.target.closest('#view [data-x],#top [data-x]');if(!t)return;const a=t.dataset.x,v=t.dataset.v,L=cur();if(!L)return;
  if(a==='full'&&Date.now()-swiped<350)return;
  switch(a){
   case'prof':{const card=t.closest('.char'),g=t.closest('.cgrid');if(L.kind==='anime'&&L.s.edit){fanToggle(L,v,card);break}openChar(v,g?$$('.char',g).map(c=>c.dataset.id):null,card||t);break}
   case'anime':{const n=(L.s.d&&L.s.d.anime)||(META.get(L.s.id)||{}).anime;n&&openAnime(n,t);break}
   case'full':full(L);break;
   case'save':save(L);break;
   case'copy':copy(v);break;
   case'step':pfStep(L,+v);break;
   case'tab':if(L.s.tab!==v){L.s.tab=v;pfBody(L);anim(R(L,'body'),FX.rise,{duration:300});requestAnimationFrame(()=>CP.place())}break;
   case'retry':L.s.err='';pfBody(L);pfLoad(L,true);break;
   case'one':{const d=L.s.d,h=d&&L.s.name&&(d.holders||[]).find(x=>x.id===+v);send(+v,h&&h.ids&&h.ids.length?h.ids:[L.s.cid||L.s.id]);break}
   case'allchar':{const d=L.s.d;d&&sendAll('character',L.s.name?L.s.id:(d.base||d.name));break}
   case'allanime':sendAll('anime',L.s.name);break;
   case'rar':if(L.s.rar!==v){L.s.rar=v;L.s.lim=120;$$('[data-x=rar]',L.el).forEach(b=>b.setAttribute('aria-pressed',b.dataset.v===v));requestAnimationFrame(()=>CP.place());anGrid(L,true)}break;
   case'fanedit':fanEdit(L,!L.s.edit);break;
   case'fanreset':L.s.pick=[];fanDock(L);fanPaint(L);$$('.char.picked',L.el).forEach(c=>c.classList.remove('picked'));break;
   case'fancancel':fanEdit(L,false);break;
   case'fansave':fanSet(L.s.name,L.s.pick);fanEdit(L,false);toast('عکس‌های بالا ذخیره شد');break;
   case'bulk':go('/collection/'+animeSlug(L.s.name));break;
   case'more':if(L.kind==='anime'){L.s.lim+=120;anGrid(L)}else{M.lim+=120;mkGrid(L)}break;
   case'src':if(M.src!==+v){M.src=+v;$$('[data-x=src]',L.el).forEach(b=>b.setAttribute('aria-pressed',b.dataset.v===v));dock(L);mkStock(L)}break;   // selections survive the switch
   case'pick':{let s=M.sel.get(M.src);if(!s){s=new Set();M.sel.set(M.src,s)}
     if(s.has(v))s.delete(v);else s.add(v);
     t.closest('.char').classList.toggle('picked',s.has(v));dock(L);break}
   case'all':{let s=M.sel.get(M.src);if(!s){s=new Set();M.sel.set(M.src,s)}
     const vis=(L.s.all||[]),every=vis.length&&vis.every(c=>s.has(c.char_id));
     if(every)vis.forEach(c=>s.delete(c.char_id));else vis.forEach(c=>s.add(c.char_id));
     $$('.char',R(L,'grid')).forEach(c=>c.classList.toggle('picked',s.has(c.dataset.id)));dock(L);break}
   case'clear':M.sel.clear();$$('.char.picked',L.el).forEach(c=>c.classList.remove('picked'));dock(L);break;
   case'manual':{let s=M.sel.get(M.src);if(!s){s=new Set();M.sel.set(M.src,s)}s.add(M.q);dock(L);break}
   case'send':sendSel();break;
   case'cancel':api('/api/market/cancel',{}).then(mkRefresh).catch(fail);break}});
let qT=0;
document.addEventListener('input',e=>{if(e.target.id!=='xq')return;clearTimeout(qT);const v=e.target.value.trim();
  qT=setTimeout(()=>{const L=cur('market');M.q=v;M.lim=120;L&&mkGrid(L)},120)});
document.addEventListener('change',e=>{if(e.target.id!=='xto')return;
  api('/api/market/target',{tg_id:+e.target.value}).then(async()=>{M.sel.clear();const m=await getMarket(true),L=cur('market');if(!L||!m)return;
    const first=m.accounts.find(a=>a.tg_id!==m.target);if(!m.accounts.some(a=>a.id===M.src&&a.tg_id!==m.target))M.src=first?first.id:0;
    mkJob(L);mkSrc(L);dock(L);mkStock(L)}).catch(fail)});
document.addEventListener('keydown',e=>{const L=cur();if(!L||viewing()||L.kind==='market')return;
  if(e.key==='Escape'){if($('#layer .dialog,#layer .drawer,.sel-menu'))return;const b=$('#top [data-a=xback]');b&&b.click();return}
  if(L.kind==='char'&&(e.key==='ArrowLeft'||e.key==='ArrowRight')&&!e.target.closest('input,textarea,select')){e.preventDefault();pfStep(L,e.key==='ArrowLeft'?1:-1)}});
document.addEventListener('wheel',e=>{const s=e.target.closest&&e.target.closest('.xsrc');if(!s||Math.abs(e.deltaY)<Math.abs(e.deltaX)||s.scrollWidth<=s.clientWidth)return;s.scrollLeft-=e.deltaY;e.preventDefault()},{passive:false});
/* swipe the picture to move through the list (touch only) */
let sw=null;
document.addEventListener('pointerdown',e=>{sw=e.pointerType!=='mouse'&&e.target.closest('#xp .xart')?{x:e.clientX,y:e.clientY}:null});
document.addEventListener('pointerup',e=>{if(!sw)return;const dx=e.clientX-sw.x,dy=e.clientY-sw.y;sw=null;const L=cur('char');
  if(L&&Math.abs(dx)>70&&Math.abs(dy)<45){swiped=Date.now();pfStep(L,dx>0?1:-1)}});
document.addEventListener('pointercancel',()=>sw=null);

CP.pirateLogo=LOGO;CP.remember=remember;CP.profile=openChar;CP.anime=openAnime;CP.market=()=>go('market');
/* if the panel mounted an xpage before this file was ready, mount it now — this was the "selector sometimes does not
   come on the black market" race: the /api/state answer won against this script and #xp stayed empty forever */
const remount=()=>{try{const pg=window.CP&&CP.page;if(pg&&(pg==='market'||pg==='char'||pg==='anime')){const el=document.getElementById('xp');if(el&&!el.childElementCount&&CP.mount)CP.mount(pg)}}catch(e){}};
setTimeout(remount,0);window.addEventListener('load',()=>setTimeout(remount,250));document.addEventListener('visibilitychange',()=>!document.hidden&&setTimeout(remount,0));
})();
