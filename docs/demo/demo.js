'use strict';
const $ = id => document.getElementById(id);
const fmt = (n, sign=false, decimals=2) => n.toLocaleString('ru-RU', {
  minimumFractionDigits:decimals, maximumFractionDigits:decimals, signDisplay:sign?'exceptZero':'auto'
});
const price = n => fmt(n, false, n>=100?2:n>=1?4:6);
const tone = n => n>0?'up':n<0?'down':'';
const stats = items => items.map(([name,value,cls='',units=''])=>
  `<div><span>${name}</span><b class="${cls}">${value}${units?'<small>'+units+'</small>':''}</b></div>`).join('');
const book = {
  balanced:['Balanced','#b49aff','Основной портфель. Каждую неделю пересматривает позиции по BTC и ETH с учётом прошлых результатов.'],
  dual:['Dual','#77c1fc','Две части портфеля реагируют на движение цен за 21 и 84 дня. Для них выделено 30% и 70% капитала.'],
  cautious:['Умеренный','#51d3b1','Сигналы Balanced. В момент еженедельного пересмотра целевое плечо каждой части ограничено 2× до расходов.'],
  adaptive:['Адаптивный','#efb96c','Размер позиций зависит от совместной волатильности BTC и ETH за 21 день. При пересмотре действует предел 3×, для базовой части 1,5×.']
};
const settings = {variants:'balanced',metric:'net',universe:'control',horizon:'72',side:'1'};
let calendar, signals;
const charts = new Map();

function choose(id,key) {
  settings[id]=key;
  for(const b of $(id).querySelectorAll('button')) b.setAttribute('aria-pressed',String(b.dataset.key===key));
}
function wire(id,update) {
  $(id).addEventListener('click',e=>{
    const button=e.target.closest('button');
    if(button){choose(id,button.dataset.key);update();}
  });
}
function month(date){
  const [y,m]=date.split('-');
  return ['Янв','Фев','Мар','Апр','Май','Июн','Июл','Авг','Сен','Окт','Ноя','Дек'][Number(m)-1]+' '+y;
}
function labelCells(id){
  const head=$(id).closest('table').tHead.rows[0];
  for(const row of $(id).rows){
    for(const cell of row.cells)cell.dataset.label=head.cells[cell.cellIndex].textContent;
  }
}

// Labels and series come from the versioned research exports, independent of spot quotes.
function plot(id, dates, values, color, percent=false) {
  const box=$(id);
  charts.set(id,()=>plot(id,dates,values,color,percent));
  const w=box.clientWidth,h=box.clientHeight;
  if(!w||!h)return;
  const left=w>420?62:42, right=w-12, top=13, bottom=h-29;
  const min=Math.min(0,...values),max=Math.max(0,...values);
  const target=(max-min)/4 || 1, power=10**Math.floor(Math.log10(target));
  const step=power*([1,1.5,2,2.5,3,4,5,6,8,10].find(v=>v*power>=target)||10);
  const lo=Math.floor(min/step)*step, hi=Math.ceil(max/step)*step || step;
  const x=i=>left+(right-left)*i/(values.length-1);
  const y=v=>bottom-(v-lo)/(hi-lo)*(bottom-top);
  const points=values.map((v,i)=>[x(i),y(v)]);
  const path='M'+points.map(pt=>pt.join(',')).join(' L');
  const fill='fill-'+id;
  let svg=`<svg viewBox="0 0 ${w} ${h}" aria-hidden="true">
    <defs><linearGradient id="${fill}" x1="0" x2="0" y1="0" y2="1">
    <stop stop-color="${color}" stop-opacity=".4"/><stop offset="1" stop-color="${color}" stop-opacity=".015"/>
    </linearGradient></defs>`;
  for(let n=lo;n<=hi+.000001;n+=step){
    svg+=`<path stroke="${n===0?'#585a6b':'#30313c'}" stroke-dasharray="${n===0?'0':'3 5'}" stroke-width="1" d="M${left} ${y(n)}H${right}"/>
      <text x="0" y="${y(n)+4}">${fmt(n,false,Number.isInteger(n)?0:1)}${percent?'%':''}</text>`;
  }
  const ticks=Math.min(dates.length,Math.max(3,Math.floor(w/95)));
  for(let i=0;i<ticks;i++){
    const idx=Math.round(i*(dates.length-1)/(ticks-1));
    svg+=`<text x="${x(idx)}" text-anchor="${i===0?'start':i===ticks-1?'end':'middle'}" y="${h-3}">${month(dates[idx])}</text>`;
  }
  svg+=`<path fill="url(#${fill})" stroke="none" d="${path} L${right} ${y(0)} H${left} Z"/>
    <path d="${path}" stroke="${color}" stroke-width="2.6"/>
    <circle cx="${right}" cy="${points.at(-1)[1]}" r="8" fill="${color}" stroke="none" opacity=".22"/>
    <circle cx="${right}" cy="${points.at(-1)[1]}" r="4" fill="${color}" stroke="none"/>
    <g visibility="hidden"><line y1="${top}" y2="${bottom}" stroke="${color}" stroke-width="1" stroke-dasharray="4 4"/>
    <circle r="5" stroke="${color}" fill="var(--card)" stroke-width="3"/></g></svg>`;
  box.innerHTML=svg+'<div class="hint" hidden></div>';
  const hint=box.lastChild, marker=box.querySelector('g');
  const describe=i=>fmt(values[i],!percent)+(percent?'%':' USDT');
  box.setAttribute('role','slider');
  box.setAttribute('aria-label',percent?'Просадка по месяцам':'Результат по месяцам');
  box.setAttribute('aria-valuemin','1');
  box.setAttribute('aria-valuemax',String(values.length));
  box.tabIndex=0;
  let idx=values.length-1;
  function show(i,visible=true){
    idx=Math.max(0,Math.min(values.length-1,i));
    const label=month(dates[idx]), amount=describe(idx);
    box.setAttribute('aria-valuenow',String(idx+1));
    box.setAttribute('aria-valuetext',label+' '+amount);
    marker.setAttribute('visibility',visible?'visible':'hidden');
    hint.hidden=!visible;
    if(!visible)return;
    const [cx,cy]=points[idx];
    marker.setAttribute('transform','translate('+cx+' 0)');
    marker.querySelector('circle').setAttribute('cy',cy);
    hint.innerHTML=`${label}<b>${amount}</b>`;
    hint.style.left=Math.max(0,Math.min(w-hint.offsetWidth,cx-hint.offsetWidth/2))+'px';
    hint.style.top=(cy>82?cy-77:cy+12)+'px';
  }
  const track=e=>show(Math.round((e.clientX-box.getBoundingClientRect().left-left)/(right-left)*(values.length-1)));
  box.onpointermove=track;
  box.onpointerdown=track;
  box.onpointerleave=box.onblur=()=>show(idx,false);
  box.onfocus=()=>show(idx);
  box.onkeydown=e=>{
    const keys={ArrowLeft:idx-1,ArrowRight:idx+1,ArrowUp:idx+1,ArrowDown:idx-1,Home:0,End:values.length-1};
    if(Object.hasOwn(keys,e.key)){e.preventDefault();show(keys[e.key]);}
  };
  show(idx,false);
}
const observer=new ResizeObserver(entries=>{
  for(const {target} of entries) charts.get(target.id)?.();
});
document.querySelectorAll('.plot').forEach(node=>observer.observe(node));
function drawPortfolio(){
  if(!calendar)return;
  const key=settings.variants, series=calendar.portfolios[key], summary=series.summary;
  const dd=settings.metric==='drawdown_pct';
  document.querySelector('.mainchart h2').textContent=dd?'Просадка по месяцам':'Прибыль по месяцам';
  $('stats').innerHTML=stats([
    ['Средняя прибыль',fmt(summary.mean,true),'up','USDT'],
    ['Месяцы в плюсе',series.net.filter(n=>n>0).length+' / '+series.net.length],
    ['Макс. просадка',fmt(summary.continuous_dd)+'%','down']
  ]);
  $('rule').textContent=book[key][2];
  $('rule').previousElementSibling.style.background=book[key][1];
  plot('portfolio-chart',calendar.months,series[settings.metric],dd?'#ff8b99':book[key][1],dd);
  for(const row of $('comparison').rows) row.classList.toggle('selected',row.dataset.variant===key);
}
function initCalendar(data){
  calendar=data;
  for(const [key,[name,color]] of Object.entries(book)){
    const {summary:s,net}=calendar.portfolios[key];
    const row=$('comparison').insertRow();
    row.dataset.variant=key;
    row.innerHTML=`<td><button><i class="swatch" style="background:${color}"></i>${name}</button></td>
      <td class="up">${fmt(s.mean,true)} USDT</td><td class="down">${fmt(s.worst)} USDT</td>
      <td>${net.filter(v=>v>0).length} / ${net.length}</td>
      <td><span class="lossbar"><i style="width:${s.continuous_dd}%"></i></span>${fmt(s.continuous_dd)}%</td>`;
    row.querySelector('button').onclick=()=>{
      choose('variants',key);drawPortfolio();$('portfolios').scrollIntoView({block:'start'});
    };
  }
  labelCells('comparison');
  drawPortfolio();
}

function drawSignals(){
  if(!signals)return;
  const data=signals[settings.universe], stress=$('stress').checked;
  const key=(settings.horizon==='72'?'':'prior_')+(stress?'stress':'standard');
  const years=Object.keys(data), rows=years.map(y=>data[y][key]);
  const sum=field=>rows.reduce((s,r)=>s+r[field],0);
  const total=sum('net');
  $('outcome').innerHTML=stats([
    ['Чистый итог',fmt(total,true),tone(total),'USDT'],['Сделок',fmt(sum('trades'),false,0)],
    ['Сделок в плюсе',fmt(100*sum('wins')/sum('trades'))+'%'],
    ['Макс. просадка',fmt(Math.max(...rows.map(r=>r.mtm_dd_pct)))+'%','down']
  ]);
  $('costs').textContent='Старт каждого года с 1 000 USDT · Вход через '+(stress?'30 мин · 0,15%':'15 мин · 0,075%')+
    ' за сторону · Итог по годам без реинвестирования. Последний период заканчивается 13 декабря 2026 года.';
  $('annual').innerHTML=rows.map((r,i)=>`<tr><td>${years[i]}</td><td>${r.trades}</td><td>${fmt(r.win_pct)}%</td>
     <td>${fmt(r.gross,true)}</td><td>${fmt(-r.fees,true)}</td><td>${fmt(r.funding,true)}</td>
     <td class="${tone(r.net)}">${fmt(r.net,true)} USDT</td></tr>`).join('');
  labelCells('annual');
  $('sample').textContent=(settings.universe==='control'?'Монеты, отложенные для проверки. ':'Монеты для подбора параметров. SUI учтена с 2024 года. ')+
    data['2026'].symbols.slice(1).join(' · ');
  const year=years.includes($('year').value)?$('year').value:years.at(-1);
  $('year').replaceChildren(...years.map(y=>new Option(y,y,false,y===year)));
  const s=data[year][key];
  plot('signal-chart',Object.keys(s.month_mtm),Object.values(s.month_mtm),'#b699ff');
  $('concentration').textContent='Если исключить сигналы трёх самых прибыльных дней по дате решения, результат за '+year+
    ' год составит '+fmt(s.excluding_best_three_days,true)+' USDT. На графике прибыль распределена по месяцу переоценки.';
}
$('variants').innerHTML=Object.entries(book).map(([k,[name]])=>`<button data-key="${k}">${name}</button>`).join('');
choose('variants','balanced');
for(const id of ['variants','metric'])wire(id,drawPortfolio);
for(const id of ['universe','horizon'])wire(id,drawSignals);
for(const id of ['stress','year'])$(id).onchange=drawSignals;
async function loadReport(filename){
  const response=await fetch(filename+'.json',{credentials:'omit'});
  if(!response.ok)throw Error('Report unavailable');
  return response.json();
}
loadReport('calendar').then(initCalendar).catch(()=>$('problem').hidden=false);
loadReport('signals').then(data=>{signals=data;drawSignals();}).catch(()=>$('problem').hidden=false);
