'use strict';
const assets={
  BTC:['Bitcoin','#f79518','₿'],ETH:['Ethereum','#657eea','◆'],BNB:['BNB','#eeb322','◆'],
  SOL:['Solana','#272638','≡'],XRP:['XRP','#393b47','X'],DOGE:['Dogecoin','#b99638','Ð'],
  ADA:['Cardano','#2756c4','A'],LINK:['Chainlink','#2957e7','⬡'],AVAX:['Avalanche','#da4848','▲'],
  DOT:['Polkadot','#df267b','P'],SUI:['Sui','#4894d7','S'],LTC:['Litecoin','#455a83','Ł']
};
const shapes={
  ETH:'<path d="M12 0 5 12l7 4 7-4z"/><path opacity=".6" d="M5 13.5 12 24l7-10.5-7 4z"/>',
  SOL:'<path fill="#48dfbe" d="M5 4h17l-3 4H2z"/><path fill="#799ced" d="M2 10h17l3 4H5z"/><path fill="#af68ef" d="M5 16h17l-3 4H2z"/>',
  BNB:'<path d="m12 1 7 7-2.7 2.7L12 6.4l-4.3 4.3L5 8zM1 12l2.7-2.7L6.4 12l-2.7 2.7zm8 0 3-3 3 3-3 3zm8.6 0 2.7-2.7L23 12l-2.7 2.7zM5 16l2.7-2.7 4.3 4.3 4.3-4.3L19 16l-7 7z"/>',
  XRP:'<path stroke="white" fill="none" stroke-width="2.5" d="M3 5l5 4q4 3 8 0l5-4M3 19l5-4q4-3 8 0l5 4"/>'
};
let tape=AnalizatorQuotes.snapshot;
function quoteRow(q,small){
  const [name,color,letter]=assets[q.base];
  const icon=shapes[q.base]?`<svg viewBox="0 0 24 24">${shapes[q.base]}</svg>`:letter;
  const lowest=Math.min(...q.series),span=Math.max(...q.series)-lowest||1;
  const line=q.series.map((p,i)=>(i*100/(q.series.length-1))+','+(31-27*(p-lowest)/span)).join(' ');
  const pct=`<small class="${tone(q.change)}">${fmt(q.change,true)}%</small>`;
  const row=document.createElement('a');
  row.className='quote';
  row.href='#risk';
  row.title='Рассчитать сделку · '+q.base+'/USDT';
  row.innerHTML=`<span class="pair"><span class="coin" aria-hidden="true" style="background:${color}">${icon}</span>
    <span>${q.base}<small>${small?'USDT':name}</small></span></span>
    <svg aria-hidden="true" class="spark ${tone(q.change)}" viewBox="0 0 100 35" preserveAspectRatio="none"><polyline points="${line}"/></svg>
    <span>${price(q.price)}${small?pct:''}</span>${small?'':'<span>'+pct+'</span><svg><use href="#arrow"/></svg>'}`;
  row.onclick=()=>{$('base').value=q.base;resetTicket();};
  return row;
}
function drawMarket(){
  const query=$('filter').value.trim().toUpperCase();
  const data=tape.rows.filter(q=>(q.base+'/USDT '+assets[q.base][0]).toUpperCase().includes(query));
  const order=$('sort').value;
  if(order!=='base')data.sort((a,b)=>(order==='up'?-1:1)*(a.change-b.change));
  $('tickers').replaceChildren(...data.map(q=>quoteRow(q,false)));
  if(!data.length)$('tickers').textContent='Нет совпадений. Попробуйте другой тикер.';
}
function stamp(t){
  return new Date(t).toLocaleString('ru-RU',{timeZone:'UTC',hour:'2-digit',minute:'2-digit',second:'2-digit'})+' UTC';
}
function paintTape(){
  $('short-source').classList.toggle('fresh',tape.live);
  $('short-source').textContent=tape.live?stamp(tape.asOf):'Архив · 13.12.26';
  document.querySelector('#market .stamp').textContent=tape.source+(tape.live?' · '+stamp(tape.asOf):'');
  $('mini').replaceChildren(...tape.rows.slice(0,6).map(q=>quoteRow(q,true)));
  drawMarket();
}
async function refreshQuotes(){
  if($('refresh').disabled)return;
  $('refresh').disabled=true;
  try {tape=await AnalizatorQuotes.load();}
  catch {tape=AnalizatorQuotes.snapshot;}
  finally {$('refresh').disabled=false;}
  paintTape();
}
$('filter').oninput=drawMarket;
$('sort').onchange=drawMarket;
$('refresh').onclick=refreshQuotes;
$('base').replaceChildren(...tape.rows.map(q=>new Option(q.base+'/USDT',q.base)));

function roundPrice(n){return Number(n.toPrecision(7));}
function read(id){return Number($(id).value.trim().replace(',','.'));}
function setLevels(){
  const p=read('entry'), sign=Number(settings.side);
  if(p>0&&Number.isFinite(p)){
    $('stop').value=roundPrice(p*(1-sign*.02));
    $('take').value=roundPrice(p*(1+sign*.04));
  }
  calculate();
}
function resetTicket(){
  $('entry').value=tape.rows.find(q=>q.base===$('base').value).price;
  document.querySelector('#ticket .stamp').textContent='Основа расчёта · '+tape.source+(tape.live?' · '+stamp(tape.asOf):'');
  setLevels();
}
function calculate(){
  const [entry,margin,lev,stop,take]=['entry','margin','lev','stop','take'].map(read);
  const sign=Number(settings.side), fee=.0005, size=margin*lev, units=size/entry;
  const liquidation=entry*(1-sign/lev)/(1-sign*fee);
  const net=exit=>units*(sign*(exit-entry)-fee*(entry+exit));
  const result=$('result');
  if(![entry,margin,lev,stop,take,size,units].every(v=>Number.isFinite(v)&&v>0) ||
      ![net(stop),net(take)].every(Number.isFinite)){
    result.textContent='Укажите положительные числа во всех полях.';return;
  }
  if(sign*(entry-stop)<=0||sign*(take-entry)<=0){
    result.textContent=sign>0?'Для лонга стоп ниже цены входа, а цель выше.':'Для шорта стоп выше цены входа, а цель ниже.';return;
  }
  if(sign*(stop-liquidation)<=0){
    result.textContent='До достижения стопа маржа будет исчерпана. Уменьшите плечо или измените стоп.';return;
  }
  const lines=[
    ['Номинал',fmt(size)+' USDT'],['Объём',fmt(units,false,6)+' '+$('base').value],
    ['Цена безубытка',price(entry*(1+sign*fee)/(1-sign*fee))+' USDT'],
    ['При выходе по стопу',fmt(net(stop),true)+' USDT','down'],
    ['При выходе по цели',fmt(net(take),true)+' USDT',tone(net(take))],
    ['Потеря маржи до стопа',fmt(-net(stop)/margin*100)+'%','down']
  ];
  result.innerHTML=lines.map(([k,v,c])=>`<div class="line"><span>${k}</span><b class="${c||''}">${v}</b></div>`).join('');
}
$('ticket').onsubmit=e=>e.preventDefault();
$('ticket').oninput=calculate;
$('base').onchange=resetTicket;
$('entry').oninput=()=>{document.querySelector('#ticket .stamp').textContent='Цена входа указана вручную';};
$('reset').onclick=resetTicket;
wire('side',setLevels);
function route(){
  const views=['portfolios','signals','market','risk'];
  const key=views.includes(location.hash.slice(1))?location.hash.slice(1):'portfolios';
  for(const name of views) $(name).hidden=name!==key;
  for(const link of document.querySelectorAll('nav a')){
    if(link.hash==='#'+key)link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  if(key==='risk'&&!$('entry').value)resetTicket();
  if(key==='signals')drawSignals();
  if(key==='portfolios')drawPortfolio();
  requestAnimationFrame(()=>window.scrollTo(0,0));
}
paintTape();
route();
window.addEventListener('hashchange',route);
refreshQuotes();
setInterval(()=>{if(!document.hidden)refreshQuotes();},60000);
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden&&(!tape.live||Date.now()-tape.asOf>60000)){
    if(tape.live){tape=AnalizatorQuotes.snapshot;paintTape();}
    refreshQuotes();
  }
});
