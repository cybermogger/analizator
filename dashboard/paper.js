// Independent demo account. Only the server chooses a fill price and updates the ledger.
(() => {
  'use strict';
  const root = $('paper-panel');
  const FEE = .0005;
  const MAX_AGE = 30_000;
  const valid = Number.isFinite;
  const usd = (n, signed=false) => valid(n) ? decimal(n, signed) + ' $' : '—';
  const quantity = n => valid(n) ? n.toLocaleString('ru-RU', {maximumSignificantDigits:8}) : '—';
  const direction = side => side === 'long' ? 'Лонг' : 'Шорт';
  const sourceLabel = p => ({relative_v1:'Отклонение от BTC',trend:'Тренды',manual:'Вручную'})[p.entry_source] || 'Источник не записан';
  const stamp = ms => new Date(ms).toLocaleString('ru-RU', {
    day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'
  });
  const market = item => venueName(item.venue) + ' · ' + (item.market_type === 'spot' ? 'Спот' : 'Фьючерсы');
  const pair = item => item.base + '/' + item.quote;
  const label = item => pair(item) + ' · ' + market(item);
  const mark = n => valid(n) && n > 0 ? n.toLocaleString('ru-RU', {
    maximumFractionDigits: n >= 100 ? 2 : n >= 1 ? 5 : 10
  }) : '—';
  const fresh = q => Boolean(q && valid(q.bid) && valid(q.ask) && q.ask >= q.bid && q.bid > 0 &&
    valid(q.received_at_ms) && q.received_at_ms <= Date.now() && Date.now() - q.received_at_ms <= MAX_AGE &&
    (q.expires_at_ms == null || q.expires_at_ms >= Date.now()));

  function group(tag, cls, ...children) {
    const node = el(tag, cls);
    node.append(...children);
    return node;
  }
  function button(text, cls, click) {
    const node = el('button', cls, text);
    node.type = 'button';
    node.addEventListener('click', click);
    return node;
  }
  function pressed(node, selected) {
    node.setAttribute('aria-pressed', String(selected));
  }

  let state, selected = '', side = 'long', leverage = 1;
  let busy = false, offline = false, sequence = 0, lastOptions, lastHistory;
  let byId = new Map(), selectedLabel = '', lastFreshIds = '';
  const positionCards = new Map();
  const summary = el('dl', 'pd-summary');
  const stats = el('dl', 'pd-stats');
  const accountNote = el('span', 'pd-note');
  const account = group('div', 'pd-account panel',
    group('div', 'pd-head', el('span', 'pd-badge', 'Демосчёт'), accountNote), summary, stats);
  const picker = el('select', 'pd-select');
  picker.id = 'paper-instrument';
  const pickerLabel = el('label', 'pd-label', 'Инструмент');
  pickerLabel.htmlFor = picker.id;
  const tokenIcon = el('span', 'pd-token');
  const quoteAge = el('span', 'pd-note');
  const book = el('dl', 'pd-book');
  const sideButtons = ['long', 'short'].map(value => {
    const btn = button('', 'pd-side pd-' + value, () => { side = value; preview(); });
    btn.append(icon(value === 'long' ? 'up' : 'down'), direction(value));
    return btn;
  });
  const amount = el('input');
  amount.id = 'paper-margin';
  amount.inputMode = 'decimal';
  amount.autocomplete = 'off';
  amount.maxLength = 14;
  amount.value = '100';
  amount.addEventListener('input', preview);
  const amountLabel = el('label', 'pd-label', 'Маржа');
  amountLabel.htmlFor = amount.id;
  const available = el('span', 'pd-note');
  function levels(prefix, onInput){
    function field(key, title, cls){
      const input = el('input');
      input.id = prefix + '-' + key;
      input.inputMode = 'decimal';
      input.autocomplete = 'off';
      input.placeholder = 'Цена';
      input.maxLength = 24;
      const name = el('label', 'pd-label '+cls, title);
      name.htmlFor = input.id;
      if (onInput) input.addEventListener('input', onInput);
      return {input, node:group('div','',name,group('div','pd-input',input))};
    }
    const tp = field('tp','Тейк-профит','long'), sl = field('sl','Стоп-лосс','short');
    const parse = input => {
      const raw = input.value.trim().replace(',','.');
      if (!raw) return null;
      return /^\d*\.?\d+$/.test(raw) && Number(raw)>0 && valid(Number(raw)) ? Number(raw) : NaN;
    };
    return {
      node:group('div','pd-levels',tp.node,sl.node),
      set(p={}){ tp.input.value=p.take_profit??''; sl.input.value=p.stop_loss??''; },
      read(){ return {take_profit:parse(tp.input),stop_loss:parse(sl.input)}; },
      lock(value){ tp.input.disabled=sl.input.disabled=value; }
    };
  }
  function levelProblem(levels, side, exit, entry=exit){
    const {take_profit:tp,stop_loss:sl}=levels;
    const sign=side==='long'?1:-1;
    if (Number.isNaN(tp) || Number.isNaN(sl)) return 'Введите положительную цену или оставьте поле пустым.';
    if (tp!==null && [entry,exit].some(price=>sign*(tp-price)<=0))
      return 'Тейк-профит должен быть '+(sign>0?'выше':'ниже')+' цены с учётом спреда.';
    if (sl!==null && [entry,exit].some(price=>sign*(sl-price)>=0))
      return 'Стоп-лосс должен быть '+(sign>0?'ниже':'выше')+' цены с учётом спреда.';
    return '';
  }
  const limits=levels('paper',preview);
  const portions=[10,25,50,100].map(n=>button(n+'%', '',()=>{
    amount.value=(Math.floor(state.available*n/(1+leverage*FEE))/100).toFixed(2);
    preview();
  }));
  const riskLevels=[.5,1,2];
  const riskButtons=riskLevels.map(pct=>button(String(pct).replace('.',',')+'%', '',()=>{
    const margin=stopMargin(pct);
    if(margin==null)return;
    amount.value=margin.toFixed(2);
    preview();
  }));
  const stopSizer=group('div','pd-stop-sizer',
    el('p','pd-label','Подобрать маржу по риску до стопа'),
    group('div','pd-gear pd-portions',...riskButtons),
    el('p','pd-note','Доля капитала при выходе точно по стопу с обеими комиссиями. Расчёт разовый. При проскальзывании убыток может быть больше.'));
  stopSizer.hidden=true;
  const slider=el('input','pd-slider');
  slider.type='range';
  slider.min='1';
  slider.max='20';
  slider.step='1';
  slider.setAttribute('aria-label','Плечо сделки');
  slider.addEventListener('input',()=>{leverage=Number(slider.value);preview();});
  const leverageSteps=[1,2,3,5,10,15,20];
  const gear=leverageSteps.map(x=>button(x+'×','',()=>{leverage=x;preview();}));
  const maxGear = el('span', 'pd-note');
  const orderTotals = el('dl', 'pd-totals');
  const hint = el('p', 'pd-hint wait');
  hint.id = 'paper-hint';
  const entry = button('Открыть позицию', 'pd-action', () => {
    const order = preview();
    if (order) submit(order);
  });
  entry.setAttribute('aria-describedby', hint.id);
  const message = el('p', 'pd-feedback');
  message.setAttribute('role','status');
  const marginNote = el('p','pd-note pd-mode');
  const riskNote = el('p','pd-hint wait');
  const ticket = group('div', 'panel pd-ticket',
    group('div', 'pd-head', el('h2', '', 'Новая сделка'), el('span', 'pd-badge', 'Демо · По рынку')),
    group('div', 'pd-field', pickerLabel, quoteAge),
    group('div', 'pd-pair', tokenIcon, picker),
    book, group('div', 'pd-sides', ...sideButtons), marginNote,
    group('div', 'pd-field', amountLabel, available),
    group('div', 'pd-input', amount, el('span', '', '$')),
    group('div','pd-gear pd-portions',...portions),
    group('div', 'pd-field', el('span','pd-label','Плечо'), maxGear), slider,
    group('div', 'pd-gear', ...gear),
    limits.node, el('p','pd-note pd-mode','Укажите цены выхода или оставьте поля пустыми. Исполнение по свежей котировке может отличаться от уровня.'),
    stopSizer, orderTotals, riskNote, hint, entry, message);
  const count = el('span', 'count', 0);
  const live = el('div', 'pd-open');
  const historyList = el('div', 'pd-history');
  const jump = button('К позициям', 'pd-jump', () => positions.scrollIntoView({block:'start'}));
  const positions = group('div', 'panel pd-positions',
    group('div', 'pd-head', el('h2', '', 'Открытые позиции'), count), live);
  const historyPanel = group('div', 'panel pd-closed', el('h2', '', 'История сделок'), historyList);
  const performance = el('section','panel pd-performance');
  performance.hidden = true;
  const rules = group('details', 'pd-rules',
    group('summary', '', 'Как работает демосчёт', icon('chevron')),
    el('p', '', 'Демосчёт отделён от портфелей BTC и ETH. USD, USDT и USDC считаются равными. ' +
      'Покупка проходит по лучшей цене продажи, продажа — по лучшей цене покупки. ' +
      'Цена может измениться до исполнения. Комиссия — 0,05% при открытии и закрытии. Фандинг не учитывается.'),
    el('p', '', 'Демо-маржа на споте использует цену спотовой пары без займа и процентов. Тейк-профит и стоп-лосс закрывают всю позицию по первой обнаруженной цене выхода на работающем сервере. Пропущенные движения между проверками не восстанавливаются. При исчерпании маржи приоритет имеет ликвидация.'),
    el('p', '', 'Для одного инструмента доступна одна позиция. Маржа изолирована. Когда очередная котировка ' +
      'показывает исчерпание маржи, симулятор закрывает позицию. Плавающий результат рассчитан по цене выхода.'));
  account.firstChild.append(jump);
  root.append(account, ticket, group('div', 'pd-ledger', positions, performance, historyPanel, rules));

  let rankedMode=false, relativeMode=true, decision=null, nextExpiry=Infinity;
  let studyMode=true;
  const watcher=()=>studyMode?state?.market72:state?.relative;
  const endpoint=()=>'/api/paper'+(rankedMode?'?signals=1'+
    (studyMode?'&mode=market72':relativeMode?'&mode=relative&decision='+decision:''):'');
  function currentSignals(){
    const rows=relativeMode?watcher()?.rows:state?.ranked;
    return offline?[]:(rows||[]).filter(row=>(!relativeMode||row.state==='ready') &&
      row.expires_at_ms>Date.now() && fresh(byId.get(row.instrument_id)));
  }
  function setMethod(relative,study=false){
    if(busy)return;
    relativeMode=relative;
    studyMode=study;
    leverage=1;
    selected=selectedLabel='';
    decision=null;
    rankSide='all';
    $('best-search').value='';
    for(const b of rankButtons)pressed(b,b.dataset.rankSide==='all');
    limits.set();
    message.textContent='';
    draw();
  }
  $('study-mode').addEventListener('click',()=>setMethod(true,true));
  $('relative-mode').addEventListener('click',()=>setMethod(true));
  $('trend-mode').addEventListener('click',()=>setMethod(false));
  function chooseSignal(row){
    selected=row.instrument_id;
    decision=row.decision_ms??null;
    selectedLabel='';
    side=row.side;
    leverage=1;
    if(relativeMode)amount.value='83.33';
    limits.set();
    message.textContent='';
  }
  let rankSide='all';
  const rankButtons=document.querySelectorAll('[data-rank-side]');
  for(const btn of rankButtons)btn.addEventListener('click',()=>{
    rankSide=btn.dataset.rankSide;
    for(const b of rankButtons)pressed(b,b===btn);
    draw();
  });
  $('best-search').addEventListener('input',draw);
  function matchesRankFilter(row){
    const search=$('best-search').value.trim().toUpperCase();
    return (rankSide==='all'||rankSide===row.side) &&
      label(byId.get(row.instrument_id)).toUpperCase().includes(search);
  }
  function drawMonitor(all){
    const watch=watcher();
    const box=$('relative-status'), monitor=$('relative-monitor');
    box.hidden=monitor.hidden=!relativeMode;
    if(!relativeMode)return;
    if(!offline && state && Array.isArray(state.ranked) && watch===undefined){
      box.replaceChildren(el('strong','','Ожидается обновление сервера'),
        el('p','strategy-note','Расчёты на новых котировках появятся после перезапуска анализатора. Исторические результаты уже доступны. Демосчёт продолжает работать.'));
      monitor.hidden=true;
      return;
    }
    const now=Date.now(), stale=!watch||now>=watch.decision_ms+3600000;
    const rows=offline||stale?[]:watch.rows;
    const title=offline?'Нет связи':watch?.status==='disabled'?'Наблюдение отключено':
      !rows.length?'Нет свежих данных Binance':all.length?(studyMode?'Есть условия для наблюдения':'Есть сигнал для демо'):
      rows.some(r=>r.state==='pending')&&now<watch.entry_from_ms?'Ждём начала окна входа':'Сейчас без входа';
    const note=rows.length?'Проверено '+rows.length+' из 11 · Срез '+stamp(watch.decision_ms)+
      ' · Следующий срез '+stamp(watch.decision_ms+3600000):'Ждём синхронные часовые свечи Binance USDⓈ-M по монетам и BTC. Другие биржи для этого сигнала не используются.';
    box.replaceChildren(el('strong',all.length?'long':'',title),el('p','strategy-note',note));
    if(studyMode && rows.length && valid(watch.score)){
      const trend=watch.score>0?'Рост':watch.score<0?'Снижение':'Без направления';
      box.append(el('p','pd-score',trend+' · Баланс голосов '+decimal(watch.score,true,0)+' из 36'));
    }
    monitor.hidden=!rows.length;
    if(!rows.length)return;
    const reasons={quiet:'Нет условий',pending:'Ожидание',expired:'Окно закрыто',
      cooldown:studyMode?'Пауза 72 ч':'Пауза 24 ч',spread:'Широкий спред',no_quote:'Ждём цену',
      history:'Мало данных',market:'Против рынка'};
    monitor.replaceChildren(group('div','pd-head',el('strong','','Проверка условий'),el('span','pd-note','За 4 часа к BTC')));
    const grid=group('div','pd-conditions');
    const search=$('best-search').value.trim().toUpperCase();
    const filtered=rows.filter(r=>(r.base+'/USDT').includes(search) &&
      (rankSide==='all'||(r.shock && r.side===rankSide)));
    if(!filtered.length){
      monitor.append(el('p','strategy-note','Нет совпадений. Попробуйте другую монету или снимите фильтр направления.'));
      return;
    }
    for(const name of ['Монета','Сдвиг','Объём','Цена','Статус'])grid.append(el('span','pd-note',name));
    for(const r of filtered){
      const ready=all.includes(r);
      const reason=ready?direction(r.side):r.shock && !r.cooldown && !r.filtered && !r.uncertain && now>=watch.entry_until_ms?
        reasons.expired:r.state==='pending'&&now>=watch.entry_from_ms?'Проверка':reasons[r.state]||'Ждём цену';
      grid.append(el('strong','',r.base),
        el('span',Math.abs(r.z)>=3?'pd-hit':'',decimal(r.z,true,1)+'σ'),
        el('span',r.volume_ratio>=2?'pd-hit':'',decimal(r.volume_ratio,false,1)+'×'),
        el('span',Math.abs(r.move_pct)>=1.5?'pd-hit':'',decimal(r.move_pct,true,1)+'%'),
        el('span',ready?r.side:'pd-note',reason));
    }
    monitor.append(grid,el('p','strategy-note','Сдвиг показывает изменение отношения цены монеты к BTC в единицах волатильности. Подсветка означает, что порог пройден. После сигнала пауза по монете длится '+(studyMode?'72':'24')+' ч.'));
  }
  function drawForward(){
    const box=$('forward-results');
    const s=state?.forward?.[studyMode?'market72':'relative'];
    box.hidden=!relativeMode || !s || offline;
    if(box.hidden)return;
    const labels={open:'В работе',waiting:'Ждём цену',missed:'Пропуск'};
    box.replaceChildren(group('div','pd-head',el('strong','','Проверка на новых котировках'),
      el('strong',tone(s.net_funded),s.settled?usd(s.net_funded,true):'—')),
      el('p','strategy-note','Проверено окон входа по 11 монетам — '+s.hours+
        (s.since_ms?' · С '+stamp(s.since_ms):'')+' · Закрыто '+s.closed+
        ' · В работе '+s.active+' · Пропущено '+s.missed+' · Задержка выхода более минуты у '+s.late));
    if(s.closed)box.append(el('p','strategy-note','С фандингом учтено '+s.settled+' из '+s.closed+
      ' · Из них прибыльных '+s.wins_funded+' · Все закрытые без фандинга '+usd(s.net,true)));
    for(const row of s.recent){
      const final=valid(row.funding)?row.net+row.funding:null;
      box.append(group('div','pd-forward-row',el('strong','',row.base+' · '+direction(row.side)),
        el('span','pd-note',stamp(row.decision_ms)),el('strong',tone(final),row.status==='closed'?
          (valid(final)?usd(final,true):'Ждём фандинг'):labels[row.status])));
    }
    box.append(el('p','strategy-note','Сервер проверяет сигналы отдельно от демосчёта. Вход с 15-й до 30-й минуты часа, выход по первой свежей цене через '+
      (studyMode?'72':'24')+' ч. Учтены спред и 0,075% на сторону. В итог входят только сделки с подтверждённым фандингом. При остановке сервера возможны пропуски и задержки.'));
  }
  function drawRanking(){
    ticket.hidden=false;
    if(!rankedMode)return;
    const all=currentSignals();
    const rows=all.filter(matchesRankFilter);
    drawMonitor(all);
    drawForward();
    pressed($('study-mode'),studyMode);
    pressed($('relative-mode'),relativeMode&&!studyMode);
    pressed($('trend-mode'),!relativeMode);
    $('method-note').textContent=studyMode?'Фоновая проверка на новых ценах. Сигналы не открывают позиции на демосчёте.':
      relativeMode?'Эксперимент для демо. В четырёх из шести периодов после расходов получен убыток.':
      'Старый рейтинг для наблюдения. Два или три совпадения на 15 мин, 1 ч и 4 ч показывают прошлое движение. На проверке после расходов правило убыточно.';
    const activeSelection=rows.some(r=>r.instrument_id===selected && r.side===side &&
      (!relativeMode||r.decision_ms===decision));
    ticket.hidden=studyMode || (relativeMode && !activeSelection && !message.textContent);
    $('study-guide').hidden=!studyMode;
    $('relative-guide').hidden=studyMode || !ticket.hidden;
    const watch=watcher();
    const times=relativeMode&&watch?[watch.entry_from_ms,watch.entry_until_ms,
      watch.decision_ms+3600000].filter(t=>t>Date.now()):[];
    nextExpiry=Math.min(...times,...all.map(r=>r.expires_at_ms));
    $('best-count').textContent=String(rows.length);
    const list=$('best-list');
    const focused=document.activeElement?.dataset.ranked;
    list.replaceChildren();
    if(!rows.length && all.length){
      list.append(empty('find','Нет совпадений','Попробуйте другую монету или направление.'));
      return;
    }
    if(!rows.length && relativeMode)return;
    if(!rows.length){
      list.append(empty('signals',offline?'Нет связи':'Ждём свежих сигналов',
        'Нужны свежая котировка и одинаковое направление хотя бы на двух из трёх интервалов.'));
      return;
    }
    rows.forEach(row=>{
      const q=byId.get(row.instrument_id);
      if(studyMode){
        list.append(group('article','panel pd-candidate',
          group('div','pd-head',instrument(q),el('span','pd-badge',direction(row.side)+' · 72 ч')),
          el('p','strategy-note','Наблюдение · Размер '+usd(row.notional)+' · Волатильность '+
            decimal(row.risk_pct,false,2)+'% в день')));
        return;
      }
      const active=activeSelection && selected===row.instrument_id && row.side===side;
      const card=el('article','panel pd-candidate'+(relativeMode?' pd-leader':'')+(active?' pd-picked':''));
      const header=group('div','pd-head',instrument(q),
        el('span','pd-badge '+row.side,relativeMode?direction(row.side)+' · 24 ч':
          (row.side==='long'?'Рост':'Снижение')+' · '+row.votes+'/3'));
      const action=button(active?'К заявке':relativeMode?'Выбрать':'Вручную','pd-choose',()=>{
        if(!currentSignals().includes(row))return draw();
        if(!active)chooseSignal(row);
        draw();
        ticket.scrollIntoView({block:'start'});
        amount.focus({preventScroll:true});
      });
      action.dataset.ranked=row.instrument_id;
      action.disabled=busy;
      action.setAttribute('aria-label',action.textContent+' · '+label(q));
      const info=group('div','pd-ranking-details',
        el('strong','',mark(row.side==='long'?q.ask:q.bid)),
        el('span','pd-note','Спред '+decimal(row.spread_bps/100,false,3)+'%'));
      const frames=relativeMode?el('span','pd-note','Вход до '+stamp(state.relative.entry_until_ms)):
        group('div','pd-frames',...row.trends.map((t,j)=>
        el('span',t==='UP'?'long':t==='DOWN'?'short':'', ['15м','1ч','4ч'][j]+(t==='UP'?' ↑':t==='DOWN'?' ↓':' →'))));
      card.append(header,group('div','pd-head pd-offer',info,frames,action));
      list.append(card);
      if(focused===row.instrument_id)action.focus({preventScroll:true});
    });
  }
  $('to-paper').addEventListener('click',()=>changeWorkspace('paper'));

  function renderAccount(missing) {
    const hide = missing || offline;
    const value = hide ? null : state?.unrealized;
    const x = hide ? null : state?.leverage;
    accountNote.textContent = offline ? 'Нет связи' : !state ? 'Загрузка…' :
      'Виртуальные средства · Старт ' + usd(state.capital);
    summary.replaceChildren(
      metric('Баланс', usd(state?.balance)),
      metric('Капитал', usd(hide ? null : state?.equity)),
      metric('Доступно', usd(state?.available)),
      metric('Плавающий итог', usd(value,true), tone(value)));
    stats.replaceChildren(
      metric('Закрытая прибыль', usd(state?.realized_profit,true), tone(state?.realized_profit)),
      metric('Закрытые убытки', usd(state?.realized_loss,true), tone(state?.realized_loss)),
      metric('Комиссии', usd(state?.fees)),
      metric('Маржа', usd(state?.margin)),
      metric('Плечо счёта', valid(x) ? decimal(x)+'×' : '—'));
  }

  // Keep the user's selected contract even if the feed temporarily drops it.
  function syncOptions(force=false) {
    const items = [...byId.values()].sort((a,b) => label(a).localeCompare(label(b)));
    if (!selected && !rankedMode) {
      selected = (items.find(q => q.base === 'BTC' && q.market_type === 'perpetual') || items[0])?.instrument_id || '';
    }
    const options = items.filter(q=>!rankedMode || q.instrument_id===selected).map(q => [q.instrument_id, label(q)]);
    if (byId.has(selected)) selectedLabel = label(byId.get(selected));
    else options.unshift([selected, selectedLabel || selected || 'Ожидание котировок…']);
    const key = JSON.stringify(options);
    if (!force && document.activeElement === picker) return;
    if (key !== lastOptions) {
      picker.replaceChildren(...options.map(([id,text]) => new Option(text,id)));
      lastOptions = key;
    }
    picker.value = selected;
  }
  picker.addEventListener('change', () => {
    selected = picker.value;
    limits.set();
    selectedLabel = picker.selectedOptions[0]?.textContent || '';
    side = 'long';
    leverage = 1;
    message.textContent = '';
    preview();
  });
  picker.addEventListener('blur', () => syncOptions(true));

  function ageLabel(q) {
    quoteAge.textContent = offline ? 'Нет связи' : fresh(q)
      ? 'Цена · ' + Math.floor((Date.now() - q.received_at_ms)/1000) + ' с назад'
      : 'Нет свежей цены';
    quoteAge.classList.toggle('wait', offline || !fresh(q));
  }

  function liquidationPrice(entry,side,leverage){
    const sign=side==='long'?1:-1;
    return entry*(1-sign/leverage)/(1-sign*FEE);
  }

  function stopMargin(pct){
    const q=byId.get(selected), stop=limits.read().stop_loss;
    if(busy || offline || !fresh(q) || !valid(stop) || !valid(state?.equity) || state.equity<=0 ||
      !valid(state.available) || state.available<=0)return null;
    const long=side==='long', sign=long?1:-1;
    const fill=long?q.ask:q.bid, exit=long?q.bid:q.ask;
    if(sign*(exit-stop)<=0 || sign*(stop-liquidationPrice(fill,side,leverage))<=0)return null;
    const perDollar=leverage*(sign*(fill-stop)+FEE*(fill+stop))/fill;
    const budget=state.equity*pct/100;
    const margin=Math.floor(100*Math.min(budget/perDollar,state.available/(1+leverage*FEE)))/100;
    return valid(margin) && margin>0 ? margin : null;
  }

  function preview() {
    const q = byId.get(selected);
    const spot = q?.market_type === 'spot';
    const priced = !offline && fresh(q);
    const signalOk = !rankedMode || currentSignals().some(row=>
      row.instrument_id===selected && row.side===side && matchesRankFilter(row) &&
      (!relativeMode||row.decision_ms===decision));
    marginNote.textContent = (spot?'Демо-маржа по спотовой цене. ':'') +
      (rankedMode?(relativeMode?'Эксперимент · На проверке 2025 года −19,18%. В тесте 83,33 $ без плеча. Выход через 24 ч вручную.':
        'Вход по старому тренду по вашему выбору. Прибыльность не подтверждена.'):'');
    ageLabel(q);
    if (tokenIcon.dataset.symbol !== (q?.base || '')) {
      tokenIcon.dataset.symbol = q?.base || '';
      tokenIcon.replaceChildren(coin(q?.base));
    }
    picker.disabled = busy || rankedMode || !byId.size;
    slider.disabled=busy;
    slider.value=String(leverage);
    limits.lock(busy);
    portions.forEach(b=>b.disabled=busy || !state || offline);
    amount.disabled = busy;
    sideButtons.forEach((b,i) => {
      b.disabled = busy || rankedMode;
      pressed(b, side === (i ? 'short' : 'long'));
    });
    gear.forEach((b,i) => {
      b.disabled = busy;
      pressed(b, leverage === leverageSteps[i]);
    });
    maxGear.textContent = 'Изолированное · '+leverage+'×';
    available.textContent = 'Доступно ' + usd(state?.available);
    const raw = amount.value.trim().replace(',','.');
    const margin = /^\d+(?:\.\d{0,2})?$/.test(raw) ? Number(raw) : NaN;
    const notional = margin * leverage;
    const rate = priced ? q[side === 'long' ? 'ask' : 'bid'] : NaN;
    const fee = notional * FEE;
    const action = side === 'long' ? 'Открыть лонг' : 'Открыть шорт';
    book.replaceChildren(metric('Покупка', mark(priced ? q.ask : null), 'long'),
                         metric('Продажа', mark(priced ? q.bid : null), 'short'));
    orderTotals.replaceChildren(
      metric('Цена входа ≈', mark(rate)),
      metric('Количество', quantity(notional / rate) + (q ? ' ' + q.base : '')),
      metric('Номинал', usd(notional)),
      metric('Комиссия за вход', valid(fee) ? decimal(fee, false, 4) + ' $' : '—'));
    const levels = limits.read();
    const exit = priced ? q[side==='long'?'bid':'ask'] : NaN;
    const sign = side==='long'?1:-1;
    const liquidation = liquidationPrice(rate,side,leverage);
    stopSizer.hidden=!valid(levels.stop_loss);
    riskButtons.forEach((b,i)=>b.disabled=stopMargin(riskLevels[i])==null);
    riskNote.textContent='';
    if(priced && margin>0 && valid(notional)){
      const breakeven=rate*(1+sign*FEE)/(1-sign*FEE);
      const adverse=rate*(1-sign*.01);
      const cost=Math.max(-margin,notional/rate*((adverse-rate)*sign-adverse*FEE))-fee;
      orderTotals.append(metric('Безубыток с комиссиями',mark(breakeven)),
        metric('Если цена против на 1%',usd(cost,true),'short'));
      if(leverage>=5 || (state?.equity>0&&-cost>=state.equity*.01))
        riskNote.textContent='При плече '+leverage+'× движение против позиции на 1% стоит около '+
          decimal(-100*cost/margin,false,1)+'% маржи с комиссиями.'+(levels.stop_loss===null?' Стоп-лосс не задан.':'');
    }
    if (priced && liquidation>0)orderTotals.append(metric('Ликвидация ≈',mark(liquidation),'wait'));
    for (const [level,name] of [[levels.take_profit,'Итог при TP ≈'],[levels.stop_loss,'Итог при SL ≈']]){
      if(!valid(level) || !priced || !(margin>0))continue;
      const pnl=Math.max(-margin,notional/rate*((level-rate)*sign-level*FEE))-fee;
      orderTotals.append(metric(name,usd(pnl,true),tone(pnl)));
      if(level===levels.stop_loss && state?.equity>0 && pnl<0 && (level-liquidation)*sign>0 &&
          (exit-level)*sign>0){
        const pct=-100*pnl/state.equity;
        orderTotals.append(metric('Риск до стопа от капитала',decimal(pct,false,2)+'%',pct>=2?'short':''));
      }
    }
    const problem = offline ? 'Нет связи с демосчётом.' :
      !state ? 'Загрузка котировок…' :
      !signalOk ? 'Выберите действующий сигнал из рейтинга.' :
      !priced ? 'Ждём свежую котировку по этому инструменту.' :
      state.positions.some(p => p.instrument_id === selected) ? 'Позиция уже открыта.' :
      !(margin > 0) ? 'Введите сумму с точностью до цента.' :
      !valid(state.available) || margin + fee > state.available ? 'Недостаточно средств с учётом комиссии.' :
      (exit-liquidation)*sign<=0 ? 'Спред исчерпывает маржу. Уменьшите плечо.' :
      levels.stop_loss!==null && (levels.stop_loss-liquidation)*sign<=0 ? 'Стоп-лосс должен сработать до ликвидации.' :
      levelProblem(levels,side,exit,rate);
    hint.textContent = problem;
    entry.disabled = busy || Boolean(problem);
    entry.className = 'pd-action pd-' + side;
    entry.textContent = busy ? 'Исполняем…' : action + (q ? ' · ' + q.base : '');
    if (!entry.disabled) return { action:'open', instrument_id:selected, side, margin, leverage, simulated_margin:spot, ...levels };
  }

  function instrument(item) {
    return group('div','pd-instrument', coin(item.base),
      group('div','',el('strong','',pair(item)), el('small','',market(item)+(item.simulated_margin?' · Демо-маржа':''))));
  }

  function empty(iconName, title, note) {
    return group('div','pd-empty', icon(iconName), el('strong','',title), el('span','',note));
  }

  function protectionEditor(id){
    const inputs=levels('edit-'+id);
    const feedback=el('p','pd-feedback');
    feedback.setAttribute('role','status');
    const adjust=el('select','pd-adjust');
    adjust.setAttribute('aria-label','Плечо открытой позиции');
    for(let i=1;i<=20;i++)adjust.append(new Option(i+'×',i));
    const collateral=el('span','pd-note');
    function showMargin(){
      const position=state.positions.find(p=>p.position_id===id);
      if(!position)return;
      const margin=position.units*position.entry_price/Number(adjust.value);
      collateral.textContent='Маржа '+usd(margin)+' · Ликвидация ≈ '+mark(liquidationPrice(position.entry_price, position.side,Number(adjust.value)));
    }
    adjust.addEventListener('change',showMargin);
    const edit=group('details','pd-edit',el('summary','','Изменить плечо и TP / SL'),
      group('div','pd-field',group('label','pd-label','Плечо ',adjust),collateral),
      el('p','pd-note','При смене плеча изменится залог. Объём и цена входа сохранятся.'),inputs.node,
      el('p','pd-note','Чтобы снять уровень, очистите поле и сохраните изменения.'),feedback);
    edit.addEventListener('toggle',()=>{
      if(edit.open){
        const position=state.positions.find(p=>p.position_id===id);
        if(!position)return;
        inputs.set(position);
        adjust.value=String(position.leverage);
        showMargin();
        feedback.textContent='';
      }
    });
    const save=button('Сохранить изменения','pd-save',async()=>{
      const p=state.positions.find(p=>p.position_id===id);
      if(!p || busy || offline || !fresh(byId.get(p.instrument_id)))return;
      const values=inputs.read();
      const problem=levelProblem(values,p.side,p.price);
      if(problem){ feedback.textContent=problem;feedback.className='pd-feedback wait';return; }
      inputs.lock(true);
      adjust.disabled=true;
      await submit({action:'protect',position_id:id,leverage:Number(adjust.value),...values});
      adjust.disabled=false;
      inputs.lock(false);
      feedback.textContent=message.textContent;
      feedback.className=message.className;
    });
    edit.append(save);
    return edit;
  }

  function renderPositions() {
    const rows = state?.positions || [];
    count.textContent = String(rows.length);
    for (const [id,card] of positionCards) {
      if (!rows.some(p => p.position_id === id)) {
        card.remove();
        positionCards.delete(id);
      }
    }
    if (!state) {
      live.replaceChildren(empty('clock', offline ? 'Счёт недоступен' : 'Загружаем счёт', 'Ожидаем данные от сервера.'));
    } else if (!rows.length) {
      live.replaceChildren(empty('market','Нет открытых позиций','Выберите монету и откройте виртуальную сделку.'));
    } else {
      live.querySelector('.pd-empty')?.remove();
    }
    let missing = false;
    for (const p of rows) {
      const id = p.position_id;
      const priced = !offline && fresh(byId.get(p.instrument_id)) && valid(p.price) && valid(p.unrealized);
      if (!priced) missing = true;
      let card = positionCards.get(id);
      if (!card) {
        const close = button('Закрыть', 'pd-close', () => {
          if (fresh(byId.get(p.instrument_id)) && !offline && !close.disabled) {
            submit({action:'close', position_id:id});
          }
        });
        close.setAttribute('aria-label', 'Закрыть ' + label(p));
        const badge = el('span', 'pd-badge ' + p.side, direction(p.side) + ' · ' + p.leverage + '×');
        card = group('article', 'pd-position',
          group('div','pd-head',instrument(p),badge,close),
          el('p','strategy-note',sourceLabel(p)+(p.entry_source==='relative_v1'?
            ' · 24 ч истекают '+stamp(p.opened_at_ms+86400000)+' · Выход вручную':'')),
          el('dl','pd-grid'),protectionEditor(id));
        live.append(card);
        positionCards.set(id,card);
      }
      card.querySelector('.pd-badge').textContent=direction(p.side)+' · '+p.leverage+'×';
      for(const b of card.querySelectorAll('button'))b.disabled = busy || !priced;
      card.querySelector('dl').replaceChildren(
        metric('Вход', mark(p.entry_price)), metric('Сейчас', priced ? mark(p.price) : '—'),
        metric('Плавающий итог', priced ? usd(p.unrealized,true) : 'Нет цены', priced ? tone(p.unrealized) : 'wait'),
        metric('Объём', quantity(p.units) + ' ' + p.base),
        metric('Маржа', usd(p.margin)), metric('Открытие', stamp(p.opened_at_ms)),
        metric('Тейк-профит', mark(p.take_profit),p.take_profit?'long':''),
        metric('Стоп-лосс', mark(p.stop_loss),p.stop_loss?'short':''),
        metric('Ликвидация ≈',mark(liquidationPrice(p.entry_price,p.side,p.leverage))));
    }
    renderAccount(missing);
  }

  function renderHistory() {
    const rows = state?.history || [];
    const stats=state?.source_stats;
    const key = JSON.stringify([rows,stats]);
    if (lastHistory === key) return;
    lastHistory = key;
    performance.hidden=!stats?.total.count;
    if(!performance.hidden){
      performance.replaceChildren(group('div','pd-head',el('h2','','Итог по источникам'),
        el('strong',tone(stats.total.net),usd(stats.total.net,true))),
        el('p','strategy-note','Все закрытые сделки · Обе комиссии учтены · У старых сделок источник может быть неизвестен.'));
      for(const [entry_source,s] of Object.entries(stats.by_source)){
        if(!s.count)continue;
        performance.append(group('div','pd-performance-item',
          group('div','pd-head',el('strong','',sourceLabel({entry_source})),el('strong',tone(s.net),usd(s.net,true))),
          el('p','strategy-note','В плюсе '+s.wins+' из '+s.count+' · Средняя сделка '+usd(s.avg_net,true)+
            ' · Наибольший убыток '+usd(s.max_loss)+' · Комиссии '+usd(s.fees))));
      }
    }
    if (!rows.length) {
      historyList.replaceChildren(empty('clock','Сделок пока нет','Здесь появятся итоги закрытых позиций.'));
      return;
    }
    historyList.replaceChildren(...rows.map(p => {
      const reason = {liquidation:'Ликвидация',take_profit:'Тейк-профит',stop_loss:'Стоп-лосс',close:'Вручную'};
      const info = direction(p.side)+' · '+p.leverage+'× · '+(reason[p.reason]||'Закрытие');
      return group('article', 'pd-record',
        group('div', 'pd-head', instrument(p), el('span','pd-badge ' + p.side,info),
          el('strong', tone(p.net), usd(p.net,true))),
        group('div','pd-trace', el('span','',stamp(p.closed_at_ms)),
          el('span','',mark(p.entry_price)+' → '+mark(p.exit_price)),
          el('span','', 'Комиссии ' + usd(p.fees)),el('span','',sourceLabel(p))));
    }));
  }

  function freshIds() {
    return JSON.stringify([...byId.values()].filter(fresh).map(q => q.instrument_id));
  }

  function draw() {
    drawRanking();
    syncOptions();
    preview();
    renderPositions();
    renderHistory();
    lastFreshIds = freshIds();
  }

  function update(data) {
    if (!Array.isArray(data.positions) || !Array.isArray(data.history) || !Array.isArray(data.quotes)) {
      throw Error('Incomplete snapshot');
    }
    byId = new Map(data.quotes.map(q => [q.instrument_id,q]));
    state = data;
    offline = false;
    draw();
  }

  async function refresh() {
    if (busy) return;
    const request = ++sequence;
    try {
      const data = await requestJSON(endpoint());
      if (request === sequence) update(data);
    } catch {
      if (request !== sequence) return;
      offline = true;
      draw();
    }
  }

  async function submit(order) {
    if (busy || offline) return;
    ++sequence;
    busy = true;
    message.textContent = '';
    draw();
    let reload = false;
    try {
      const response = await fetch(endpoint(), {
        method:'POST', cache:'no-store', signal:AbortSignal.timeout(10000),
        headers:{'Content-Type':'application/json','X-Paper-Trade':'1'},
        body: JSON.stringify({...order, request_id:crypto.randomUUID()})
      });
      const data = await response.json();
      if (response.ok) {
        update(data);
        if(order.action==='open')limits.set();
        message.textContent = order.action === 'open' ? 'Демо-позиция открыта.' :
          order.action==='protect' && data.positions.some(p=>p.position_id===order.position_id)
            ? 'Параметры позиции сохранены.' : 'Демо-позиция закрыта.';
        message.className = 'pd-feedback long';
        preview();
      } else {
        message.textContent = data.error || 'Сделка отклонена.';
        message.className = 'pd-feedback wait';
        reload = true;
      }
    } catch {
      offline = true;
      message.textContent = 'Статус сделки неизвестен. Сверьте позиции и историю перед повтором.';
      message.className = 'pd-feedback wait';
      reload = true;
    } finally {
      busy = false;
      draw();
      if (reload) refresh();
    }
  }

  function open(id, best=false) {
    if(rankedMode!==best){
      rankedMode=best;
      leverage=1;
      side='long';
      selected=selectedLabel='';
      if(best){
        $('best-panel').append(ticket);
        relativeMode=true;
        studyMode=true;
        decision=null;
        rankSide='all';
        $('best-search').value='';
        for(const b of rankButtons)pressed(b,b.dataset.rankSide==='all');
        if(state){state.ranked=[];state.relative=null;state.market72=null;state.forward=null;}
      }else root.insertBefore(ticket,root.querySelector('.pd-ledger'));
      limits.set();
      message.textContent='';
    }
    if (id && !busy) {
      selected = id;
      limits.set();
      selectedLabel = '';
      leverage = 1;
      side = 'long';
      message.textContent = '';
    }
    syncOptions(true);
    draw();
    return refresh();
  }

  function tick() {
    if ((root.hidden && $('best-panel').hidden) || !state) return;
    ageLabel(byId.get(selected));
    if ((rankedMode && Date.now()>=nextExpiry) || freshIds() !== lastFreshIds) draw();
  }
  window.paperDesk = {open, refresh, tick};
})();
