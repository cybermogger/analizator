const $ = (id) => document.getElementById(id);
let markets = [];
let quotes = [];
const el = (tag, className, value) => { const node = document.createElement(tag); if (className) node.className = className; if (value != null) node.textContent = String(value); return node; };
const age = (ms) => { if (ms == null || !Number.isFinite(Number(ms))) return "—"; const delta = Math.max(0, Date.now() - Number(ms)); return delta < 60000 ? "только что" : delta < 3600000 ? `${Math.floor(delta / 60000)} мин назад` : `${Math.floor(delta / 3600000)} ч назад`; };
const price = (value) => { const n = Number(value); if (!Number.isFinite(n) || n <= 0) return "—"; return n.toLocaleString("ru-RU", { maximumFractionDigits: n < .01 ? 8 : n < 1 ? 5 : 2 }); };
let marketView = 'all';
const preferredMarkets = new Map();
let workspaceTab;
const seenCards = new Set();
let favorites;
try { favorites = new Set(JSON.parse(localStorage.getItem('analizator.favorites') || '[]')); } catch { favorites = new Set(); }
const venueName = name => ({'binance':'Binance','coinbase':'Coinbase','kraken':'Kraken','binance-usdm':'Binance','binance-spot':'Binance','coinbase-advanced':'Coinbase','hyperliquid':'Hyperliquid','kraken-spot':'Kraken'}[name] || name);

function svgNode(tag, attrs, value) {
  const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  if(value!=null) node.textContent=value;
  return node;
}
function icon(name) {
  const svg=svgNode('svg',{class:'icon','aria-hidden':'true'});
  svg.append(svgNode('use',{href:'#i-'+name}));
  return svg;
}
function coin(base) {
  const ticker=String(base || '?').toUpperCase();
  const badge=el('span','coin-icon');
  badge.setAttribute('aria-hidden','true');
  const svg=svgNode('svg',{viewBox:'0 0 32 32'});
  const path=(d,fill='currentColor')=>svg.append(svgNode('path',{d,fill}));
  const known=['BTC','ETH','SOL','HYPE','XRP','BNB','DOGE','USDT','ADA','TRX','TON'];
  if(known.includes(ticker)) badge.dataset.asset=ticker;
  if(ticker==='BTC'){
    const glyph=svgNode('text',{x:16,y:24,'text-anchor':'middle',transform:'rotate(14 16 16)',fill:'white','font-size':23,'font-weight':700,'font-family':'Segoe UI Symbol, Arial'},'₿');
    svg.append(glyph);
  } else if(ticker==='ETH'){
    path('M16 3 8 16l8 4.5L24 16Z','#fff');
    path('M16 3v17.5L24 16Z','#bdcaff');
    path('M8 17.8 16 29l8-11.2-8 4.6Z','#fff');
    path('M16 22.4V29l8-11.2Z','#bdcaff');
  } else if(ticker==='SOL'){
    path('M9 7h17l-3.8 4H5.4Z','#4ceac1');
    path('M5.4 14h16.8l3.8 4H9Z','#769dfd');
    path('M9 21h17l-3.8 4H5.4Z','#b274fa');
  } else if(ticker==='HYPE'){
    path('M4 16c0-6 2-9 5-9 4.5 0 4 5 7 5s3-5 7-5c3 0 5 3 5 9s-2 9-5 9c-4 0-4-5-7-5s-2.5 5-7 5c-3 0-5-3-5-9Z','#77fce2');
  } else if(ticker==='XRP'){
    path('M5 8h4l4.8 4.5a3.3 3.3 0 0 0 4.4 0L23 8h4l-7 6.4a6 6 0 0 1-8 0ZM5 24h4l4.8-4.5a3.3 3.3 0 0 1 4.4 0L23 24h4l-7-6.4a6 6 0 0 0-8 0Z');
  } else if(ticker==='BNB'){
    path('m16 4 7 7-3 3-4-4-4 4-3-3zm0 24-7-7 3-3 4 4 4-4 3 3zM4 16l3-3 3 3-3 3zm9 0 3-3 3 3-3 3zm9 0 3-3 3 3-3 3z');
  } else {
    badge.textContent=({DOGE:'Ð',USDT:'₮',ADA:'₳'})[ticker] || ticker.replace(/^\d+(?=[A-Z])/,'').slice(0,1);
    if(!known.includes(ticker)) badge.dataset.tone=String([...ticker].reduce((n,c)=>n+c.charCodeAt(0),0)%6);
    return badge;
  }
  badge.append(svg);
  return badge;
}

const closes = f => Array.isArray(f?.sparkline) && f.sparkline.every(v=>Number.isFinite(v) && v>0) ? f.sparkline : [];
const quote = f => closes(f).at(-1) ?? f?.source_close ?? f?.reference_mid;
const periodSteps={'5m':1,'15m':3,'1h':12,'2h':24};
const periodLabel=h=>({'5m':'5 мин','15m':'15 мин','1h':'1 ч','2h':'2 ч'})[h] ?? h;
const staleBars=f=>!(Number(f?.signal_anchor_ms)>0 && Date.now()-Number(f.signal_anchor_ms)<900000);
function quoteLabel(f) {
  const raw=Number(quote(f));
  const value=raw>=1 && Number.isFinite(raw)
    ? raw.toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2}) : price(raw);
  if(value==='—') return value;
  return ['USD','USDT','USDC'].includes(f.quote) ? '$'+value : value+' '+f.quote;
}
const shortTime = ms=>new Date(ms).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
const marketLabel = f=>venueName(f.venue)+' · '+(f.market_type==='spot'?'Спот':'Фьючерсы');
const titleLabel = f=>f.base+'/'+f.quote+' · '+marketLabel(f);
function changeLabel(values){
  if(values.length<2) return el('span','','—');
  const change=100*(values.at(-1)/values[0]-1);
  const badge=el('span','move '+(change>0?'long':change<0?'short':'flat'));
  badge.append(icon(change>0?'up':change<0?'down':'flat'),change.toLocaleString('ru-RU',{minimumFractionDigits:2,maximumFractionDigits:2,signDisplay:'exceptZero'})+'%');
  badge.title='По закрытым свечам за '+(values.length-1)*5+' мин';
  return badge;
}

// Use a fixed time scale based on bar closes, independent of the quote card interval.
let chartId='', steps=0, cursor=-1, plotPoints=[];
function chooseAsset(){
  const picker=$('asset-select');
  const found=quotes.find(f=>f.instrument_id===chartId);
  const ordered=[...quotes].filter(f=>closes(f).length>1);
  const active=found || ordered.find(f=>f.base==='BTC' && f.quote==='USDT') || ordered.find(f=>f.base==='BTC') || ordered[0] || quotes[0];
  const options=quotes.map(f=>new Option(titleLabel(f),f.instrument_id));
  picker.replaceChildren(...options);
  picker.disabled=!active;
  if(!active) {
    $('asset-name').textContent='Инструмент';
    $('asset-icon').replaceChildren();
    $('asset-source').textContent='Нет котировок';
    $('asset-price').textContent='—';
    $('asset-move').replaceChildren();
    $('asset-duration').textContent='';
    return drawChart();
  }
  picker.value=active.instrument_id;
  $('asset-icon').replaceChildren(coin(active.base));
  $('asset-name').textContent=active.base+' / '+active.quote;
  $('asset-source').textContent=marketLabel(active);
  $('asset-price').textContent=quoteLabel(active);
  drawChart();
}
function drawChart(){
  const host=$('graph'), f=quotes.find(x=>x.instrument_id===$('asset-select').value);
  const data=closes(f);
  if(steps && data.length<=steps)steps=0;
  const values=steps ? data.slice(-steps-1) : data;
  hideCursor();
  plotPoints=[];
  $('asset-move').replaceChildren(changeLabel(values));
  const minutes=(values.length-1)*5;
  const duration=(minutes>=60?Math.floor(minutes/60)+' ч ':'')+(minutes%60?minutes%60+' мин':'');
  const anchor=Number(f?.signal_anchor_ms);
  const old=staleBars(f);
  $('asset-duration').textContent=minutes>0?(old?'Архив · ':'')+'за '+duration:'';
  $('asset-duration').classList.toggle('warning',old);
  for(const button of document.querySelectorAll('[data-range]')){
    button.disabled=Number(button.dataset.range)>0 && data.length<=Number(button.dataset.range);
    button.setAttribute('aria-pressed',String(steps===Number(button.dataset.range)));
  }
  if(values.length<2){
    host.replaceChildren(el('div','empty',quotes.length?'Ждём закрытия свечей':'Нет данных для графика'));
    return;
  }
  const width=host.clientWidth, height=host.clientHeight;
  if(width<100 || height<80)return;
  const min=Math.min(...values),max=Math.max(...values);
  const span=max-min || min*.002;
  const decimals=Math.max(0,Math.min(10,Math.ceil(-Math.log10(span/6))));
  const axis=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:decimals,minimumFractionDigits:decimals});
  const right=width-17-axis(max).length*6.8, bottom=height-28;
  const svg=svgNode('svg',{width,height,viewBox:'0 0 '+width+' '+height,role:'img','aria-label':'Закрытия '+f.base+' за '+duration});
  const gradient=svgNode('linearGradient',{id:'chart-fill',x1:0,y1:0,x2:0,y2:1});
  for (const [offset,opacity] of [[0,.38],[.55,.14],[1,0]]) gradient.append(svgNode('stop',{offset,'stop-color':'#9764ff','stop-opacity':opacity}));
  svg.append(gradient);
  const high=max+span*(max===min ? .5 : .09), interval=span*(max===min?1:1.18);
  const y=v=>9+(high-v)*(bottom-9)/interval;
  for(let i=0;i<5;i++){
    const v=high-interval*i/4, yy=y(v);
    svg.append(svgNode('line',{x1:3,x2:right,y1:yy,y2:yy,class:'grid-line'}),
               svgNode('text',{x:width-1,y:yy+4,'text-anchor':'end'},axis(v)));
  }
  plotPoints=values.map((v,i)=>{
    const ago=values.length-1-i;
    const label=anchor>0?shortTime(anchor+300000*(1-ago)):ago?'−'+5*ago+'м':'0м';
    return {x:4+(right-12)*i/(values.length-1),y:y(v),v,label};
  });
  const ticks=Math.min(values.length,Math.max(3,Math.floor(right/92)+1));
  for(let j=0;j<ticks;j++){
    const pt=plotPoints[Math.round(j*(values.length-1)/(ticks-1))];
    svg.append(svgNode('text',{x:pt.x,y:height-4,'text-anchor':j===0?'start':j===ticks-1?'end':'middle'},pt.label));
  }
  const path=plotPoints.map((pt,i)=>(i?'L':'M')+pt.x+' '+pt.y).join(' ');
  const end=plotPoints.at(-1);
  svg.append(svgNode('path',{d:path+' V'+bottom+' H4 Z',fill:'url(#chart-fill)'}),
             svgNode('path',{d:path,class:'price-line'}),
             svgNode('circle',{cx:end.x,cy:end.y,r:9,fill:'#a886ff','fill-opacity':.2}),
             svgNode('circle',{cx:end.x,cy:end.y,r:4.5,fill:'#bfa7ff',stroke:'#211637','stroke-width':1.5}));
  const pointer=svgNode('g',{id:'pointer',visibility:'hidden'});
  pointer.append(svgNode('path',{d:'M0 0V'+bottom,stroke:'#b9adcf','stroke-dasharray':'4 4'}),
                 svgNode('circle',{r:5,fill:'#b39aff',stroke:'#fff','stroke-width':1.5}));
  svg.append(pointer);host.replaceChildren(svg);
}
function hideCursor(){
  cursor=-1;
  $('pointer')?.setAttribute('visibility','hidden');
  $('tooltip').hidden=true;
}
function showCursor(index){
  if(!plotPoints.length)return;
  cursor=Math.min(Math.max(0,index),plotPoints.length-1);
  const {x,y,v,label}=plotPoints[cursor], tip=$('tooltip');
  $('pointer').setAttribute('visibility','visible');
  $('pointer').setAttribute('transform','translate('+x+' 0)');
  $('pointer').lastChild.setAttribute('cy',y);
  tip.hidden=false;
  tip.textContent=label+' · '+price(v);
  tip.style.left=Math.max(0,Math.min(x-tip.offsetWidth/2,$('plot').clientWidth-tip.offsetWidth))+'px';
  tip.style.top=Math.max(-4,y-44)+'px';
}
$('plot').addEventListener('pointermove',ev=>{
  if(!plotPoints.length)return;
  const pos=ev.clientX-$('plot').getBoundingClientRect().left;
  showCursor(Math.round((pos-4)*(plotPoints.length-1)/(plotPoints.at(-1).x-4)));
});
$('plot').addEventListener('pointerleave',hideCursor);
$('plot').addEventListener('blur',hideCursor);
$('plot').addEventListener('keydown',e=>{
  if(!['ArrowLeft','ArrowRight'].includes(e.key))return;
  e.preventDefault();
  showCursor(cursor<0?plotPoints.length-1:cursor+(e.key==='ArrowRight'?1:-1));
});
$('asset-select').addEventListener('change',e=>{chartId=e.target.value; chooseAsset();});
for (const btn of document.querySelectorAll('[data-range]'))btn.addEventListener('click',()=>{steps=Number(btn.dataset.range);drawChart();});
function expandChart(open){
  $('asset-panel').classList.toggle('large',open);
  $('expand-chart').setAttribute('aria-pressed',String(open));
  $('expand-chart').setAttribute('aria-label',open?'Свернуть график':'Увеличить график');
  $('expand-chart').replaceChildren(icon(open?'close':'expand'));
}
$('expand-chart').addEventListener('click',()=>expandChart(!$('asset-panel').classList.contains('large')));
new ResizeObserver(drawChart).observe($('graph'));

function pulse(){
  // Compare closes on one instrument per ticker. Do not mix quotes from different venues.
  const n=periodSteps[$('trend-window').value], coins=new Map();
  for(const f of quotes){
    if(!f.base || staleBars(f) || closes(f).length<=n)continue;
    const previous=coins.get(f.base);
    if(!previous || Number(f.signal_anchor_ms)>Number(previous.signal_anchor_ms))coins.set(f.base,f);
  }
  const count=coins.size, stats=[0,0,0];
  for(const f of coins.values()){
    const prices=closes(f), change=prices.at(-1)/prices.at(-1-n)-1;
    stats[change>.001?0:change<-.001?2:1]++;
  }
  ['up-count','flat-count','down-count'].forEach((id,i)=>$(id).textContent=count?stats[i]:'—');
  $('rise-share').textContent=count?Math.round(stats[0]*100/count)+'%':'—';
  $('rise-label').textContent=count?'в росте':'нет данных';
  $('trend-note').textContent=count?'Активов: '+count+' · боковик в пределах ±0,1%':'Ожидаем свежие свечи';
  const ring=$('trend-ring'); ring.replaceChildren();
  const ticks=56;
  for(let i=0;i<ticks;i++){
    const pos=count*(i+.5)/ticks;
    ring.append(svgNode('rect',{x:147.35,y:8,width:5.3,height:28,rx:2.6,
      transform:'rotate('+(-88+176*i/(ticks-1))+' 150 150)',
      class:!count?'dim':pos<stats[0]?'long':pos<count-stats[2]?'wait':'short'}));
  }
}
$('trend-window').addEventListener('change',pulse);
function drawMarkets() {
  const query = $("market-search").value.trim().toUpperCase();
  const type = $("market-filter").value;
  const rows = $("market-rows"); rows.replaceChildren();
  let filtered = markets.filter(m => (!query || `${m.base} ${m.instrument_id}`.toUpperCase().includes(query)) && (type === "all" || (type === "perp" ? m.market_type !== "spot" : m.market_type === "spot")));
  const coinRows=new Map(); for(const item of filtered){ const saved=coinRows.get(item.base); if(!saved || item.instrument_id===preferredMarkets.get(item.base) || item.quote==='USDT' && saved.quote!=='USDT')coinRows.set(item.base,item); } filtered=[...coinRows.values()];
  if (!filtered.length) { const tr = el("tr"); const td = el("td", "empty", markets.length ? "По запросу ничего не найдено" : "Пока нет проверенных рыночных наблюдений"); td.colSpan = 5; tr.append(td); rows.append(tr); return; }
  for (const m of filtered) {
    const tr = el("tr"); const instrument = el("td"); instrument.append(coin(m.base),el("span", "asset-name", m.base || "—"), el("span", "asset-sub", `${venueName(m.venue) || '—'} · ${m.quote || '—'} · ${m.market_type==='spot'?'Спот':'Фьючерсы'}`)); tr.append(instrument);
    tr.append(el("td", "", price(m.price)));
    const trends = el("td"); for (const tf of ["15m", "1h", "4h"]) { const t = m.trends?.[tf]; trends.append(el("span", `trend ${t === "DOWN" ? "down" : t === "UP" ? "" : "na"}`, `${tf} ${t === "UP" ? "↑" : t === "DOWN" ? "↓" : "—"}`)); } tr.append(trends);
    const fresh = freshObservation(m,Date.now());
    tr.append(el("td", `status ${fresh ? "" : "bad"}`, fresh ? "Свежие" : "Проверь свежесть"));
    const score = el("td", "score", m.observation_score == null ? "—" : `${m.observation_score}/100`); score.append(el("small", "", age(m.observed_at_ms))); tr.append(score);
    rows.append(tr);
  }
}
function drawEvents(events) {
  const list = $("event-list"); list.replaceChildren();
  if (!events.length) { list.append(el("div", "empty", "Пока нет проверенных событий в ленте")); return; }
  for (const event of events) {
    const row = el("article", `event ${event.contradiction_state === "retracted" ? "retracted" : ""}`);
    row.append(el("div", "event-type", ({LISTING:'Листинг',DELISTING:'Делистинг',PROTOCOL_UPGRADE:'Обновление сети',HACK_EXPLOIT:'Инцидент безопасности',REGULATORY:'Регулирование',ETF:'ETF',MACRO:'Макроэкономика',PARTNERSHIP:'Партнёрство',OUTAGE:'Сбой',TOKEN_UNLOCK:'Разблокировка',BURN:'Сжигание',GOVERNANCE:'Управление'}[event.event_type] || 'Событие рынка')));
    const main = el("div", "event-main"); main.append(el("strong", "", event.summary_ru || "Перевод готовится…"));
    main.append(el("p", "", `${(event.assets || []).join(", ") || "Рынок в целом"} · ${(event.source_ids || []).join(", ") || "Источник не указан"}${event.contradiction_state && event.contradiction_state !== "none" ? ` · статус: ${event.contradiction_state}` : ""}`)); row.append(main);
    main.append(el('div','translation-label',event.translation_status==='ORIGINAL_RU'?'Оригинал на русском':event.summary_ru?'Машинный перевод · EN → RU':'Русский перевод пока недоступен'));
    const original=el('details','event-original');original.append(el('summary','','Оригинал'),el('p','',event.summary || ''));main.append(original);
    const meta = el("div", "event-meta", age(event.received_at_ms));
    const url = (event.evidence_urls || []).find(value => { try { const parsed = new URL(value); return parsed.protocol === "https:"; } catch { return false; } });
    if (url) { const link = el("a", "", "Первоисточник"); link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer"; meta.append(link); }
    row.append(meta); list.append(row);
  }
}
function drawCandidates(candidates) {
  const list = $("candidate-list"); list.replaceChildren();
  if (!candidates.length) { list.append(el("div", "empty", "Ончейн-источники пока не дали проверенных кандидатов")); return; }
  for (const candidate of candidates) {
    const row = el("article", "event"); row.append(el("div", "event-type", candidate.status || "НАБЛЮДЕНИЕ"));
    const main = el("div", "event-main"); main.append(el("strong", "", `${candidate.symbol || "Без тикера"} · ${candidate.chain_id || "—"} / ${candidate.contract_address || "—"}`));
    const liquidity = Number(candidate.liquidity_usd ?? NaN); const capacity = Number(candidate.proven_sellable_capacity_usd ?? NaN);
    main.append(el("p", "", `Ликвидность: ${Number.isFinite(liquidity) ? `$${liquidity.toLocaleString("ru-RU")}` : "неизвестно"} · Доказанный выход: ${Number.isFinite(capacity) ? `$${capacity.toLocaleString("ru-RU")}` : "неизвестно"} · Идентичность: ${candidate.official_identity_confirmed ? "подтверждена" : "не подтверждена"}`));
    if (candidate.risk_flags?.length) main.append(el("p", "", `Риски: ${candidate.risk_flags.join(", ")}`)); row.append(main);
    row.append(el("div", "event-meta", age(candidate.as_of_ms))); list.append(row);
  }
}

let sparkId=0;
function sparkline(values) {
  if (!values || values.length < 2 || !values.every(v=>Number.isFinite(v) && v>0)) return null;
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 280 64'); svg.setAttribute('preserveAspectRatio','none'); svg.setAttribute('role','img'); svg.setAttribute('aria-label','История закрытых 5-минутных свечей'); svg.classList.add('sparkline',values.at(-1)>values[0]?'long':values.at(-1)<values[0]?'short':'wait');
  const min = Math.min(...values), max = Math.max(...values), range = max-min || 1;
  const points = values.map((v,i)=>`${i*280/(values.length-1)},${56-(v-min)*48/range}`).join(' ');
  const area = document.createElementNS(svg.namespaceURI,'polygon'); area.setAttribute('points',`0,64 ${points} 280,64`); area.classList.add('spark-area');
  const line = document.createElementNS(svg.namespaceURI,'polyline'); line.setAttribute('points',points); line.classList.add('spark-line');
  const gradient=svgNode('linearGradient',{id:'spark-'+(++sparkId),x1:0,y1:0,x2:0,y2:1});
  for(const [offset,opacity] of [[0,.23],[1,0]]) gradient.append(svgNode('stop',{offset,'stop-color':'currentColor','stop-opacity':opacity}));
  area.setAttribute('fill','url(#'+gradient.id+')');
  svg.append(gradient,area,line); return svg;
}
function matchesFilter(f) {
  return marketView==='all' || marketView===f.market_type ||
    (marketView==='favorites' && favorites.has(f.instrument_id));
}
function drawQuotes(){
  $('favorite-count').textContent=favorites.size;
  const query = $('forecast-search').value.trim().toUpperCase();
  const select = $('forecast-instrument'), selected = select.value;
  const matching = quotes.filter(f => !query || `${f.base} ${f.instrument_id}`.toUpperCase().includes(query));
  select.replaceChildren(el('option','','Все инструменты')); select.firstChild.value = '';
  for (const f of matching) { const option=el('option','',`${f.base}/${f.quote} · ${venueName(f.venue)} · ${f.market_type === 'spot' ? 'Спот' : 'Фьючерсы'}`); option.value=f.instrument_id; select.append(option); }
  select.value = matching.some(f=>f.instrument_id===selected) ? selected : '';
  const horizon = $('forecast-horizon').value;
  const period = periodSteps[horizon];
  const change = f => {
    const points=closes(f);
    return points.length>period && !staleBars(f) ? points.at(-1)/points.at(-1-period)-1 : -Infinity;
  };
  let rows = matching.filter(f=>(!select.value || f.instrument_id===select.value) && matchesFilter(f));
  if (!select.value) {
    const groups=new Map();
    for (const f of rows) { const key=String(f.base).toUpperCase(); if (!groups.has(key)) groups.set(key,[]); groups.get(key).push(f); }
    rows=[...groups.values()].map(items=>{
      items.sort((a,b)=>(Number(staleBars(a))-Number(staleBars(b))) || (Number(b.market_type==='perpetual')-Number(a.market_type==='perpetual')) || (Number(b.quote==='USDT')-Number(a.quote==='USDT')) || a.instrument_id.localeCompare(b.instrument_id));
      return items.find(f=>f.instrument_id===preferredMarkets.get(items[0].base)) || items[0];
    });
  }
  if ($('forecast-sort').value==='name') rows.sort((a,b)=>String(a.base).localeCompare(String(b.base)));

  else rows.sort((a,b)=>change(b)-change(a));
  const list=$('forecast-list');
  const focus=list.contains(document.activeElement)?[document.activeElement.closest('article')?.dataset.identity,document.activeElement.tagName,document.activeElement.className]:null;
  list.replaceChildren();
  $('market-count').textContent=String(rows.length);
  $('forecast-status').textContent=quotes.length ?
    'Инструментов в обзоре '+rows.length :
    'Получаем рыночные данные…';
  $('forecast-status').classList.toggle('sr-only',Boolean(rows.length));
  if(!rows.length){
    const text=marketView==='favorites' && !favorites.size?'Нажмите звезду на карточке, чтобы добавить актив в избранное.':
      quotes.length?'Подходящих инструментов нет. Измените поиск или фильтр.':'Загружаем историю цен с бирж.';
    list.append(el('div','empty',text));
    return;
  }
  rows.forEach((f,index)=>{
    const key=f.instrument_id;
    const row=el('article','forecast-card');row.dataset.identity=key;
    if(!seenCards.has(key)){row.classList.add('enter');row.style.animationDelay=Math.min(index,6)*26+'ms';seenCards.add(key);}
    const head=el('div','coin-head'),title=el('div','coin-name');
    const chartButton=el('button','asset-link');
    chartButton.title='Показать на графике';
    chartButton.setAttribute('aria-label','Показать '+titleLabel(f)+' на графике');
    chartButton.append(f.base || 'Актив',el('small','',' / '+f.quote));
    chartButton.addEventListener('click',()=>{
      chartId=f.instrument_id;
      changeWorkspace('insights');
      $('plot').focus({preventScroll:true});
    });
    const h3=el('h3');h3.append(chartButton);title.append(h3);
    const alternatives=matching.filter(item=>item.base===f.base && matchesFilter(item));
    const venue=el('div','venue-line',marketLabel(f));
    if(alternatives.length>1 && !select.value){
      const picker=el('select','venue-picker');
      picker.setAttribute('aria-label','Выбрать рынок '+f.base);
      for(const item of alternatives)picker.append(new Option(titleLabel(item),item.instrument_id));
      picker.value=f.instrument_id;
      picker.addEventListener('change',()=>{preferredMarkets.set(f.base,picker.value);drawQuotes();drawMarkets();});
      venue.append(icon('chevron'),picker);
    }
    title.append(venue);
    const star=el('button','favorite');
    star.append(icon('star'));
    const saved=favorites.has(f.instrument_id);
    star.setAttribute('aria-label',(saved?'Убрать из избранного ':'Добавить в избранное ')+f.base);
    star.setAttribute('aria-pressed',String(saved));
    star.addEventListener('click',()=>{
      if(saved) favorites.delete(f.instrument_id);else favorites.add(f.instrument_id);
      try {localStorage.setItem('analizator.favorites',JSON.stringify([...favorites]));}catch{}
      drawQuotes();
    });
    head.append(coin(f.base),title,star);row.append(head);
    const quoteRow=el('div','coin-price'),value=el('div');
    value.append(el('strong','',quoteLabel(f)));
    const points=closes(f);
    if(points.length>period){
      const delta=changeLabel(points.slice(-period-1));
      delta.append(el('small','',staleBars(f)?'архив':'за '+periodLabel(horizon)));
      value.append(delta);
    }
    quoteRow.append(value);
    if(points.length>period)quoteRow.append(sparkline(points.slice(-period-1)));
    else quoteRow.append(el('small','dimmed','Мало свечей'));
    row.append(quoteRow);
    if(['USD','USDT','USDC'].includes(f.quote)){
      const trade=el('button','trade-demo');
      trade.append(icon('wallet'),'Демо-сделка');
      trade.setAttribute('aria-label','Демо-сделка · '+titleLabel(f));
      trade.addEventListener('click',()=>changeWorkspace('paper',{instrumentId:f.instrument_id}));
      row.append(trade);
    }
    list.append(row);
    if(focus && focus[0]===key){
      [...row.querySelectorAll('button,select,summary')].find(x=>x.tagName===focus[1] && x.className===focus[2])?.focus({preventScroll:true});
    }
  });
}
async function refreshX(){
  try{const response=await fetch('/api/x-status',{cache:'no-store',signal:AbortSignal.timeout(8000)});if(!response.ok)throw Error(response.status);const data=await response.json();
    $('x-state').textContent=(data.status==='healthy'?'X API подключён. ':'X API не подключён: требуется доступ и Bearer Token. ')+data.note;
    const host=$('x-accounts');host.replaceChildren();for(const account of data.accounts){const link=el('a','x-account','@'+account.handle);link.href=account.profile_url;link.target='_blank';link.rel='noopener noreferrer';link.append(el('small','',account.category));host.append(link);}
  }catch{$('x-state').textContent='Не удалось проверить подключение X.';}
}

// The weekly portfolio and five-minute market watch are independent feeds.
const variants = {balanced:'Balanced', dual:'Dual', cautious:'Умеренный', adaptive:'Адаптивный'};
const portfolioLimits = {
  cautious:'«Умеренный» использует сигналы Balanced. При еженедельном пересмотре целевое плечо каждой части ограничено 2× до расходов. После изменения цен и списания расходов фактическое плечо может быть выше.',
  adaptive:'«Адаптивный» использует сигналы Balanced. Раз в неделю он оценивает совместные движения BTC и ETH за 21 день. Для трёх частей портфеля цель по дневной волатильности — до 3%, плечо при пересмотре — до 3× до расходов. Для базовой части лимит остаётся 1,5×. Фактическое плечо и потери могут быть выше.'
};

function showPortfolioLimits(id, keys){
  const note=$(id);
  note.textContent=keys.map(k=>portfolioLimits[k]).filter(Boolean).join(' ');
  note.hidden=!note.textContent;
}
const books = {
  base:'Базовая часть', capped8:'Окно 21 день', long7:'Окно 84 дня',
  long8:'Окно 84 дня', slow10:'Окно 56 дней',
};
let selectedPortfolio = 'balanced';
let strategy;
const tone = n => n>0 ? 'long' : n<0 ? 'short' : '';
const decimal = (n, signed=false, digits=2) => Number.isFinite(n) ? n.toLocaleString('ru-RU',{
  minimumFractionDigits:digits, maximumFractionDigits:digits, signDisplay:signed?'exceptZero':'auto'
}) : '—';
const money = (n, currency, signed=false) => decimal(n,signed)+' '+currency;
const utc = ms => Number.isFinite(ms) ? new Date(ms).toLocaleString('ru-RU',{
  timeZone:'UTC',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'
})+' UTC' : '—';
const monthName = tag => new Date(tag+'-01T00:00:00Z').toLocaleDateString('ru-RU',{
  timeZone:'UTC',month:'long',year:'numeric'
});

function metric(label, value, color='', detail=''){
  const group = el('div');
  group.append(el('dt','',label),el('dd',color,value));
  if(detail)group.append(el('dd','metric-detail',detail));
  return group;
}

const multiple=n=>Number.isFinite(n)?decimal(n)+'×':'—';
const localClock=ms=>new Date(ms).toLocaleTimeString('ru-RU');
function positionCard(position,live){
  const symbol=assetName(position.symbol);
  const units=position.units;
  const direction=units>0?'Лонг':units<0?'Шорт':'Нет позиции';
  const card=el('article','position');
  const head=el('div','position-heading');
  head.append(coin(symbol),el('strong','',symbol),el('span','position-side '+tone(units),direction));
  const pnl=el('div','position-pnl');
  pnl.append(el('span','','Плавающий результат'),el('strong',tone(position.unrealized),money(position.unrealized,strategy.currency,true)));
  const details=el('dl');
  const quantity=Math.abs(units).toLocaleString('ru-RU',{maximumFractionDigits:8});
  details.append(metric('Цена входа',price(position.entry_price)),
                 metric(live?'Текущая цена':'Цена среза',price(position.price)),
                 metric('Объём',quantity+' '+symbol),
                 metric('Номинал',money(Math.abs(position.notional),strategy.currency)),
                 metric('Вклад в плечо счёта',multiple(position.exposure_x)));
  card.append(head,pnl,details);
  return card;
}

function drawBooks(portfolio){
  const bar=$('allocation-bar'), list=$('books');
  bar.replaceChildren();
  list.replaceChildren();
  for(const book of portfolio.books){
    const percent=100*book.share;
    const mark=el('span','allocation-segment');
    mark.style.width=percent+'%';
    bar.append(mark);
    const item=el('div','book-item');
    const label=el('div','book-title');
    label.append(el('i','dot'),books[book.rule]||book.rule);
    item.append(label,el('strong','',decimal(percent,false,1)+'%'),el('span','',money(book.equity,strategy.currency)));
    if(book.failed || book.paused){
      item.append(el('small',book.failed?'short':'wait',book.failed?'Капитал исчерпан':'Пауза'));
    }
    list.append(item);
  }
  $('portfolio-cost').textContent='Стартовые доли и капитал каждой части на '+utc(strategy.as_of_ms)+
    '. Баланс включает закрытые сделки, расходы и фандинг. Капитал учитывает также плавающий результат. Эффективное плечо — общий номинал позиций, делённый на капитал.';
}

function drawStrategy(){
  const data=strategy;
  const name=selectedPortfolio;
  for(const button of document.querySelectorAll('[data-portfolio]')){
    button.setAttribute('aria-pressed',String(button.dataset.portfolio===name));
  }
  $('portfolio-role').textContent=name===(data?.primary||'balanced')?'Основной портфель':'Для сравнения';
  showPortfolioLimits('portfolio-limit',[name]);
  if(!data)return;
  drawSignals();
  const status=$('strategy-status'), connection=$('connection'), message=$('strategy-message');
  const ready=data.status==='ready';
  $('strategy-data').hidden=!ready;
  message.hidden=ready && !data.message;
  message.textContent=data.message || '';
  message.className=ready?'strategy-context':'';
  $('simulation-note').textContent='Виртуальный расчёт с начала месяца по фьючерсам BTC и ETH. Реальные ордера не отправляются.';
  const labels={ready:'Рассчитано',loading:'Загрузка',stale:'Задержка',error:'Ошибка'};
  connection.textContent=labels[data.status]||'Нет данных';
  connection.className='connection'+(ready?'':data.status==='error'?' offline':' pending');
  status.className=ready?'':data.status==='error'?'short':'wait';
  status.textContent=ready?data.venue+' · Срез '+utc(data.as_of_ms):'BTC / ETH';
  if(!ready){
    message.textContent=data.message || 'Ждём полного набора цен и ставок финансирования.';
    for(const id of ['positions','portfolio-summary','portfolio-ledger','mark-note','allocation-bar','books','portfolio-cost','settlement','rebalance']){
      $(id).replaceChildren();
    }
    return;
  }
  const settled=data.portfolios[name];
  const live=data.live?.expires_at_ms>Date.now()?data.live:null;
  const portfolio=live?{...settled,...live.portfolios[name]}:settled;
  const pnl=portfolio.net, unit=data.currency;
  status.textContent=data.venue+' · '+(live?'Котировки на '+localClock(live.received_at_ms):'Срез '+utc(data.as_of_ms));
  status.className=live?'':'wait';
  connection.textContent=live?'В сети':'Срез';
  connection.className='connection'+(live?'':' pending');
  $('portfolio-summary').replaceChildren(
    metric('Баланс, '+unit,decimal(portfolio.balance),'','Старт '+money(data.capital,unit)),
    metric('Капитал, '+unit,decimal(portfolio.equity),'','С учётом позиций'),
    metric('За месяц, '+unit,decimal(pnl,true),tone(pnl),decimal(100*pnl/data.capital,true)+'%'),
    metric('Эффективное плечо',multiple(portfolio.leverage),'','Номинал '+money(portfolio.gross,unit))
  );
  const cashMetric=(label,n,digits=2)=>metric(label,decimal(n,true,digits),tone(n));
  $('portfolio-ledger').replaceChildren(
    cashMetric('Закрытая прибыль',portfolio.realized_profit),
    cashMetric('Закрытый убыток',portfolio.realized_loss),
    cashMetric('Издержки',-portfolio.fees),
    cashMetric('Фандинг',portfolio.funding,4),
    cashMetric('Итог с расходами',portfolio.realized_net),
    cashMetric('Плавающий итог',portfolio.unrealized)
  );
  $('positions').replaceChildren(...portfolio.positions.map(p=>positionCard(p,live)));
  const caption=$('mark-note');
  caption.replaceChildren(el('span',live?'':'wait',live?'Текущая цена — середина спреда.':'Свежих цен нет. Показаны результаты на '+utc(data.as_of_ms)+'.'));
  const dd=el('span','','Макс. просадка по 8-часовым срезам ');
  dd.append(el('b',portfolio.drawdown_pct>0?'short':'',decimal(portfolio.drawdown_pct)+'%'));
  caption.append(dd);
  $('settlement').textContent='Следующий срез · '+utc(data.next_settlement_ms);
  $('rebalance').textContent='Пересмотр позиций · '+utc(data.next_rebalance_ms);
  drawBooks(portfolio);
  $('simulation-note').textContent='BTC / ETH · '+monthName(data.month)+' · Виртуальный расчёт с начала месяца. Реальные ордера не отправляются.';
}
for(const button of document.querySelectorAll('[data-portfolio]')){
  button.addEventListener('click',()=>{
    showTrends=false;
    selectedPortfolio=button.dataset.portfolio;
    drawStrategy();
  });
}

const signalLabels={
  open:'Открытие', close:'Закрытие', flip:'Разворот',
  increase:'Увеличение', reduce:'Сокращение', writeoff:'Списание'
};
const assetName=symbol=>symbol.replace(/USDT$/,'');
const signalSize=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:8,signDisplay:'exceptZero'});
let showTrends=false, trendsExpireAt=Infinity;
function signalCard(position,events,live){
  const symbol=assetName(position.symbol), units=position.units;
  const last=events.find(event=>event.symbol===position.symbol);
  const card=el('article','panel signal-card');
  const head=el('div','position-heading');
  head.append(coin(symbol),el('h2','',symbol),el('span','signal-venue',strategy.venue));
  const direction=el('strong','signal-direction '+tone(units));
  direction.append(icon(units>0?'up':units<0?'down':'flat'),units>0?'Лонг':units<0?'Шорт':'Нет позиции');
  const note=last?.at_ms===strategy.as_of_ms?signalLabels[last.action]:units?'Удержание':'Вне рынка';
  const decision=el('div','signal-decision');
  decision.append(direction,el('span','',note));
  const details=el('dl');
  details.append(metric('Цена входа',price(position.entry_price)),
    metric(live?'Текущая цена':'Цена среза',price(position.price)),
    metric('Размер, '+symbol,signalSize(units),tone(units)));
  card.append(head,decision,details);
  return card;
}
function signalRow(event){
  const row=el('div','signal-row');
  const symbol=assetName(event.symbol);
  const asset=el('div','signal-asset');
  asset.append(coin(symbol),el('strong','',symbol));
  const action=el('div','signal-action',signalLabels[event.action]);
  const side=event.after || event.before;
  if(side)action.append(el('span',tone(side),side>0?'Лонг':'Шорт'));
  const size=el('span','signal-size');
  size.append(signalSize(event.before),el('span','',' → '),signalSize(event.after));
  const at=el('time','',utc(event.at_ms));
  at.dateTime=new Date(event.at_ms).toISOString();
  row.append(asset,action,size,el('span','signal-price',price(event.price)),at);
  return row;
}
function drawSignals(){
  if(workspaceTab!=='signals')return;
  const view=showTrends?'market':selectedPortfolio;
  for(const button of document.querySelectorAll('[data-signals]')){
    button.setAttribute('aria-pressed',String(button.dataset.signals===view));
  }
  $('trend-data').hidden=!showTrends;
  const ready=strategy?.status==='ready' && Date.now()<strategy.next_settlement_ms;
  const message=$('signal-message');
  message.hidden=showTrends || ready;
  $('signal-data').hidden=showTrends || !ready;
  $('signal-time').textContent='';
  $('signal-source').textContent='';
  if(showTrends)return drawTrendSignals();
  if(!ready){
    message.textContent=strategy?.message || 'Ждём подтверждения нового среза по BTC и ETH.';
    $('signal-cards').replaceChildren();
    $('signal-list').replaceChildren();
    return;
  }
  const book=strategy.portfolios[view];
  const live=strategy.live?.expires_at_ms>Date.now()?strategy.live.portfolios[view]:null;
  const events=[...(book.signals||[])].sort((a,b)=>b.at_ms-a.at_ms);
  $('signal-source').textContent=(view===strategy.primary?'Основной портфель':'Для сравнения')+' · '+strategy.currency;
  showPortfolioLimits('signal-limit',[view]);
  $('signal-time').textContent='Срез '+utc(strategy.as_of_ms);
  $('signal-cards').replaceChildren(...(live||book).positions.map(p=>signalCard(p,events,live)));
  $('signal-count').textContent=Array.isArray(book.signals)?events.length:'—';
  $('signal-month').textContent=monthName(strategy.month);
  const list=$('signal-list');
  if(events.length){
    const labels=el('div','signal-row signal-labels');
    for(const text of ['Монета','Действие','Объём до → после','Цена, '+strategy.currency,'Время сигнала'])labels.append(el('span','',text));
    list.replaceChildren(labels,...events.map(signalRow));
  }else{
    list.replaceChildren(el('div','empty',book.signals?'В этом месяце изменений позиций пока нет.':'Журнал сигналов пока недоступен.'));
  }
  $('signal-next').textContent=strategy.next_settlement_ms===strategy.next_rebalance_ms
    ? 'Следующий срез и пересмотр позиций · '+utc(strategy.next_settlement_ms)
    : 'Следующий срез · '+utc(strategy.next_settlement_ms)+' / Пересмотр позиций · '+utc(strategy.next_rebalance_ms);
}
for(const button of document.querySelectorAll('[data-signals]')){
  button.addEventListener('click',()=>{
    showTrends=button.dataset.signals==='market';
    if(showTrends)drawSignals();
    else {
      selectedPortfolio=button.dataset.signals;
      drawStrategy();
      if(!strategy)drawSignals();
    }
  });
}

const trendFrames=['15m','1h','4h'];
const observationTtl=180000;
function freshObservation(m,now){
  const delay=now-Number(m.observed_at_ms);
  return m.observation_status==='OBSERVED' && delay>=0 && delay<observationTtl &&
    trendFrames.every(tf=>m.quality?.[tf]==='FRESH');
}
function drawTrendSignals(){
  const now=Date.now();
  const fresh=markets.filter(m=>freshObservation(m,now));
  const aligned=fresh.filter(m=>['UP','DOWN'].includes(m.trends?.['15m']) &&
    trendFrames.every(tf=>m.trends[tf]===m.trends['15m']));
  const list=$('trend-list');
  const focused=document.activeElement?.dataset.chart;
  trendsExpireAt=Math.min(...fresh.map(m=>Number(m.observed_at_ms)+observationTtl));
  $('signal-source').textContent=fresh.length?'Совпадений '+aligned.length+' из '+fresh.length:'';
  list.replaceChildren();
  if(!aligned.length){
    list.append(el('div','empty',fresh.length?'На трёх интервалах пока нет совпадений.':'Ждём свежих наблюдений на всех трёх интервалах.'));
    return;
  }
  for(const m of aligned){
    const row=el('div','trend-row');
    const up=m.trends['15m']==='UP';
    let chart;
    const name=el('div','signal-asset'), pair=el('div','',m.base+' / '+m.quote);
    pair.append(el('small','',marketLabel(m)));
    name.append(coin(m.base),pair);
    const trend=el('strong',up?'long':'short');
    trend.append(icon(up?'up':'down'),up?' Рост':' Спад');
    row.append(name,trend,el('span','',price(m.price)),el('time','',age(m.observed_at_ms)));
    if(quotes.some(q=>q.instrument_id===m.instrument_id)){
      chart=el('button','trend-chart','График');
      chart.dataset.chart=m.instrument_id;
      chart.setAttribute('aria-label','Показать '+titleLabel(m)+' на графике');
      chart.addEventListener('click',()=>{
        chartId=m.instrument_id;
        changeWorkspace('insights');
      });
      row.append(chart);
    }
    list.append(row);
    if(chart && focused===m.instrument_id)chart.focus({preventScroll:true});
  }
}

function drawHistory(data){
  const history=data.history;
  const host=$('audit-content');
  showPortfolioLimits('history-limit',Object.keys(portfolioLimits).filter(k=>history?.[k]));
  if(!history?.balanced || !history?.dual){
    $('history-period').textContent='';
    host.replaceChildren(el('p','wait','Результаты бэктеста сейчас недоступны.'));
    return;
  }
  $('history-period').textContent=monthName(history.start)+' — '+monthName(history.end)+
    ' · Старт каждого месяца — '+money(data.capital,'USDT')+'.';
  host.replaceChildren();
  for(const [key,name] of Object.entries(variants)){
    const row=history[key];
    if(!row)continue;
    const card=el('article','history-card');
    const heading=el('h3','',name);
    heading.append(el('small','',key===data.primary?'Основной':'Для сравнения'));
    const summary=el('dl');
    summary.append(metric('Среднее за месяц',money(row.mean,'USDT',true),tone(row.mean)),
                   metric('Медиана',money(row.median,'USDT',true),tone(row.median)),
                   metric('Худший месяц',money(row.worst,'USDT',true),tone(row.worst)),
                   metric('Убыточных месяцев',row.losses+' из '+history.months),
                   metric('Макс. просадка',decimal(row.continuous_dd)+'%',row.continuous_dd>0?'short':''));
    card.append(heading,summary);
    host.append(card);
  }
}

let strategySequence=0;
async function refreshStrategy(){
  const sequence=++strategySequence;
  try{
    const data=await requestJSON('/api/strategy');
    if(sequence!==strategySequence)return;
    if(data.status==='ready'){
      if(!data.venue || !['USDC','USDT'].includes(data.currency) || !Number.isFinite(data.as_of_ms) || !Number.isFinite(data.next_settlement_ms) ||
         Date.now() >= data.next_settlement_ms){
        data.status='stale';
        data.message='Срез устарел. Ждём обновления цен и ставок финансирования.';
      }else if(!['balanced','dual'].every(k=>Array.isArray(data.portfolios?.[k]?.positions) &&
        Array.isArray(data.portfolios[k].books) && Number.isFinite(data.portfolios[k].equity))){
        throw Error('Incomplete portfolios');
      }else{
        // A running daemon can serve updated static assets before its next start.
        // Preserve the original portfolios without inventing comparison data.
        for(const key of Object.keys(portfolioLimits)){
          const book=data.portfolios[key];
          const missing=!Array.isArray(book?.positions) || !Array.isArray(book.books) || !Number.isFinite(book.equity);
          for(const button of document.querySelectorAll('[data-portfolio="'+key+'"],[data-signals="'+key+'"]')){
            button.hidden=missing;
          }
          if(missing && selectedPortfolio===key)selectedPortfolio='balanced';
        }
      }
    }
    strategy=data;
    drawHistory(data);
    drawStrategy();
  }catch{
    if(sequence!==strategySequence)return;
    strategy={status:'error',message:'Не удалось получить расчёт портфеля. Проверьте соединение с анализатором.'};
    drawStrategy();
    drawHistory(strategy);
  }
}

function selectFilter(value){
  marketView=value;
  document.querySelectorAll('[data-filter]').forEach(item=>item.setAttribute('aria-pressed',String(item.dataset.filter===value)));
  drawQuotes();
}
function resetSearch(){
  $('forecast-search').value='';
  $('forecast-instrument').value='';
}
for(const button of document.querySelectorAll('[data-filter]'))button.addEventListener('click',()=>{
  $('forecast-instrument').value='';
  const filter=button.dataset.filter;
  const tab=filter==='favorites'?'favorites':'quotes';
  if(workspaceTab===tab)selectFilter(filter);
  else changeWorkspace(tab,{filter});
});
$('show-options').addEventListener('click',()=>{
  $('options').hidden=!$('options').hidden;
  $('show-options').setAttribute('aria-expanded',String(!$('options').hidden));
});
$('reset-options').addEventListener('click',()=>{
  resetSearch();$('forecast-sort').value='change';
  if(workspaceTab==='favorites')changeWorkspace('quotes',{filter:'all'});
  else selectFilter('all');
});
$('forecast-search').addEventListener('input',drawQuotes);
$('forecast-instrument').addEventListener('change',drawQuotes);
$('forecast-sort').addEventListener('change',drawQuotes);
$('forecast-horizon').addEventListener('change',drawQuotes);
$('market-search').addEventListener('input',drawMarkets);
$('market-filter').addEventListener('change',drawMarkets);

const rail=$('rail');
const mobile=matchMedia('(max-width: 900px)');
function menu(open){
  $('scrim').hidden=!open;
  rail.classList.toggle('open',open);
  rail.inert=mobile.matches && !open;
  $('overview').inert=open;
  $('menu').setAttribute('aria-expanded',String(open));
  document.body.classList.toggle('drawer-open',open);
  if(open)$('menu-close').focus();
}
mobile.addEventListener('change',()=>menu(false));
menu(false);
$('menu').addEventListener('click',()=>menu(true));
for(const id of ['menu-close','scrim'])$(id).addEventListener('click',()=>{menu(false);$('menu').focus();});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'){
    if(rail.classList.contains('open')){menu(false);$('menu').focus();}
    expandChart(false);hideCursor();
  }
});
const tabs=new Map([...rail.querySelectorAll('[data-tab]')].map(button=>[button.dataset.tab,button]));
const railToggles=[$('rail-toggle'),$('sidebar-toggle')];
function setCompact(compact){
  document.body.classList.toggle('compact-rail',compact);
  const label=compact?'Развернуть меню':'Свернуть меню';
  for(const toggle of railToggles){
    toggle.title=label;
    toggle.setAttribute('aria-label',label);
    toggle.setAttribute('aria-expanded',String(!compact));
  }
  $('sidebar-toggle').querySelector('span').textContent=label;
}
try { setCompact(localStorage.getItem('analizator.compactRail')==='1'); } catch { setCompact(false); }
for(const toggle of railToggles)toggle.addEventListener('click',()=>{
  const compact=!document.body.classList.contains('compact-rail');
  setCompact(compact);
  try { localStorage.setItem('analizator.compactRail',compact?'1':'0'); } catch {}
});

function changeWorkspace(tab,{instrumentId,filter,fromHistory=false}={}){
  if(!tabs.has(tab))tab='overview';
  const button=tabs.get(tab), target=button.getAttribute('aria-controls');
  const title=button.querySelector('.nav-label').textContent;
  const previous=workspaceTab;
  workspaceTab=tab;
  if(!fromHistory && location.hash!=='#'+tab)history.pushState(null,'','#'+tab);
  menu(false);
  expandChart(false);
  for(const [name,link] of tabs){
    link.setAttribute('aria-pressed',String(name===tab));
    if(name===tab)link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  for(const section of document.querySelectorAll('main > section'))section.hidden=section.id!==target;
  document.title=title+' · Analizator';
  $('page-title').textContent=title;
  if(target==='forecast-panel'){
    if(!filter && !fromHistory)resetSearch();
    $('quotes-heading').textContent=title;
    selectFilter(tab==='favorites'?'favorites':filter || (marketView==='favorites'?'all':marketView));
  }
  if(tab==='insights')chooseAsset();
  if(tab==='signals')drawSignals();
  if(tab==='x')refreshX();
  if(tab==='paper' || tab==='best')window.paperDesk.open(instrumentId,tab==='best');
  window.scrollTo({top:0,behavior:'instant'});
  if(previous && !filter)$('page-title').focus({preventScroll:true});
}
for(const [tab,button] of tabs){
  button.title=button.querySelector('.nav-label').textContent;
  button.addEventListener('click',()=>changeWorkspace(tab));
}
for(const link of document.querySelectorAll('.brand,.skip')){
  link.addEventListener('click',event=>{
    event.preventDefault();
    changeWorkspace('overview');
  });
}
function followLocation(){
  const hash=location.hash.slice(1);
  // Accept saved links from the former scrolling dashboard as well.
  const alias=new Map([['forecast-panel','quotes'],['best-panel','best']]);
  changeWorkspace(alias.get(hash)||hash,{fromHistory:true});
}
history.scrollRestoration='manual';
window.addEventListener('hashchange',followLocation);
window.addEventListener('DOMContentLoaded',followLocation);

async function requestJSON(url){
  const res=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(10000)});
  if(!res.ok)throw Error('HTTP '+res.status);
  return res.json();
}
async function providerHealth(){
  const host=$('provider-list');
  try{
    const data=await requestJSON('/api/health');
    host.replaceChildren();
    for(const [key,provider] of Object.entries(data.providers||{})){
      const line=el('div','source');
      const status=provider.status==='healthy'?'healthy':provider.status==='stale'?'stale':'missing';
      const text=({healthy:'На связи',stale:'Есть задержка',missing:'Нет свежих данных'})[status];
      const dot=el('span','dot '+status);dot.setAttribute('role','img');dot.setAttribute('aria-label',text);
      line.title=text;line.append(venueName(key),dot);host.append(line);
    }
    if(!host.children.length)host.textContent='Подключение…';
  }catch{host.textContent='Источники недоступны';}
}
function setQuotes(items,problem){
  quotes=Array.isArray(items)?items:[];
  chooseAsset();pulse();drawQuotes();
  if(workspaceTab==='signals' && showTrends)drawTrendSignals();
  if(problem){
    $('forecast-status').textContent=problem;
    $('forecast-list').replaceChildren();
  }
}
async function refresh(event){
  if($('refresh').disabled)return;
  $('refresh').disabled=true;
  const manual=event?.type==='click';
  const background=Promise.allSettled([providerHealth(),refreshStrategy(),manual && ['paper','best'].includes(workspaceTab) && window.paperDesk.refresh()]);
  try{
    const data=await requestJSON('/api/snapshot');
    markets=Array.isArray(data.markets)?data.markets:[];
    $('event-count').textContent=String(data.event_count??0);
    $('updated').textContent='Обновлено '+new Date(data.as_of_ms).toLocaleTimeString('ru-RU');
    drawMarkets();
    drawEvents(data.events||[]);drawCandidates(data.candidates||[]);
    setQuotes(data.forecasts);
    if(manual && workspaceTab==='x')await refreshX();
  }catch{
    markets=[];drawMarkets();
    $('event-count').textContent='—';$('updated').textContent='Нет связи';
    setQuotes([],'Не удалось обновить котировки. Предыдущие цены скрыты.');
    for(const id of ['candidate-list','event-list']){
      $(id).replaceChildren(el('div','empty','Нет связи. Данные появятся после подключения.'));
    }
  }finally{await background;$('refresh').disabled=false;}
}
function tick(){
  $('clock').textContent=new Date().toLocaleTimeString('ru-RU');
  window.paperDesk?.tick();
  if(workspaceTab==='signals' && showTrends && Date.now()>=trendsExpireAt)drawTrendSignals();
  if(strategy?.live && Date.now()>=strategy.live.expires_at_ms){
    strategy.live=null;
    drawStrategy();
  }
  if(strategy?.status==='ready' && Date.now()>=strategy.next_settlement_ms){
    strategy={...strategy,status:'stale',portfolios:{},message:'Ждём цены и ставки финансирования нового периода.'};
    drawStrategy();
  }
}
$('refresh').addEventListener('click',refresh);
tick();pulse();refresh();
setInterval(tick,1000);
setInterval(()=>{
  if(document.hidden)return;
  if(['paper','best'].includes(workspaceTab))window.paperDesk?.refresh();
  if(['overview','signals'].includes(workspaceTab) && !$('refresh').disabled)refreshStrategy();
},8000);
setInterval(refresh,20000);
