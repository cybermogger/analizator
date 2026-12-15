"""One-hour research watch. No trade submission, allocation or calendar interaction."""
import math
import statistics

HOUR = 3_600_000
QUARTER = HOUR // 4
# Backtest assumes 2.5 bp spread/slippage allowance each way.
MAX_SPREAD_BP = 5.


def _points(asset, benchmark, boundary):
    """Match closed hourly bars by exchange time, never by list position alone."""
    size = min(len(asset), len(benchmark))
    if size < 37:
        return None
    ratios, closes, volumes = [], [], []
    start = boundary - size * HOUR
    for i, (a, b) in enumerate(zip(asset[-size:], benchmark[-size:], strict=True)):
        if (a.open_time_ms != start + i * HOUR or a.open_time_ms != b.open_time_ms
                or not a.closed or not b.closed or a.interval != '1h' or b.interval != '1h'
                or not all(math.isfinite(x) and x > 0 for x in (a.close, b.close))
                or not math.isfinite(a.volume) or a.volume < 0):
            return None
        ratios.append(math.log(a.close / b.close))
        closes.append(a.close)
        volumes.append(a.volume)
    diffs = [b-a for a, b in zip(ratios, ratios[1:])]
    # Resolve the backtest's one-at-a-time rule. At least 25 hourly decisions
    # separate eligible setups (15 minutes to entry, then 24 hours in position).
    last = None
    for i in range(36, size):
        if i < size-1 and last is not None and i-last < 25:
            continue
        past = diffs[i-36:i-4]
        avg = sum(past)/32
        sigma = math.sqrt(sum((x-avg)**2 for x in past)/31)
        median = statistics.median(volumes[i-32:i])
        if not sigma or not median:
            if i == size-1:
                return None
            continue
        z = (ratios[i]-ratios[i-4]) / (2*sigma)
        volume = volumes[i]/median
        move = closes[i]/closes[i-4]-1.
        shock = abs(z) >= 3 and volume >= 2 and abs(move) >= .015
        if i == size-1:
            return dict(z=z, volume_ratio=volume, move_pct=move*100,
                        side='short' if z > 0 else 'long',
                        cooldown=last is not None and i-last < 25, shock=shock)
        if shock:
            last = i


def confirmed(q, iid, base, first, now):
    return bool(q and q['instrument_id'] == iid and q['venue'] == 'binance-usdm'
                and q['market_type'] == 'perpetual' and q['base'] == base and q['quote'] == 'USDT'
                and first <= q['received_at_ms'] <= now < q['expires_at_ms']
                and (q.get('exchange_time_ms') is None or first <= q['exchange_time_ms'] <= now)
                and 0 < q['bid'] < q['ask'] and math.isfinite(q['ask']))


def relative_watch(feed, quotes, now, *, market72=False):
    boundary = now // HOUR * HOUR
    first, end = boundary + QUARTER, boundary + 2*QUARTER
    result = dict(decision_ms=boundary, entry_from_ms=first, entry_until_ms=end,
                  status='disabled', rows=[])
    if feed is None:
        return result
    series = feed.histories(now)
    if 'BTC' not in series:
        return dict(result, status='loading')
    contracts = feed.contracts()
    if market72:
        analysis = _market_panel(series, contracts, boundary)
        if analysis is None:
            return dict(result, status='loading')
        result['score'], panel = analysis
    for base, iid in contracts.items():
        if base == 'BTC' or base not in series:
            continue
        info = panel.get(base) if market72 else _points(series[base], series['BTC'], boundary)
        if not info:
            continue
        q = quotes.get(iid)
        state = 'quiet'
        spread = None
        if info.get('uncertain'):
            state = 'history'
        elif info['cooldown']:
            state = 'cooldown'
        elif info.get('filtered'):
            state = 'market'
        elif info['shock']:
            if now < first:
                state = 'pending'
            elif now >= end:
                state = 'expired'
            elif not confirmed(q, iid, base, first, now):
                state = 'no_quote'
            else:
                spread = 20000*(q['ask']-q['bid'])/(q['ask']+q['bid'])
                state = 'ready' if spread <= MAX_SPREAD_BP else 'spread'
        result['rows'].append(dict(info, base=base, instrument_id=iid, state=state,
                                   spread_bps=spread, decision_ms=boundary,
                                   expires_at_ms=min(end,q['expires_at_ms']) if state=='ready' else end))
    result['rows'].sort(key=lambda r: (r['state']!='ready', not r['shock'], -abs(r['z']),r['base']))
    result['status'] = 'observed' if result['rows'] else 'loading'
    return result


def _market_panel(series, contracts, boundary):
    """Same causal rule as the historical study. Never infer a partial basket."""
    from src.research.market72 import signals, LOOKBACK, HOLD, NOTIONAL
    from src.service.relative_feed import BASES

    if not all(base in contracts and base in series for base in BASES):
        return None
    count = min(len(series[b]) for b in BASES)
    if count <= LOOKBACK + HOLD:
        return None
    columns = [series[b][-count:] for b in BASES]
    for column in columns:
        if any(bar.open_time_ms != boundary - (count-i)*HOUR or not bar.closed or bar.interval != '1h'
               for i, bar in enumerate(column)):
            return None
    try:
        values = signals([[c.close for c in bars] for bars in zip(*columns)],
                         [[c.volume for c in bars] for bars in zip(*columns)])
    except ValueError:
        return None
    panel = {}
    for j, base in enumerate(BASES[1:], 1):
        z, volume = float(values['z'][-1,j]), float(values['volume'][-1,j])
        if not math.isfinite(z) or not math.isfinite(volume):
            continue
        # A previous signal outside this rolling window could still suppress a
        # chain of setups. Only a full quiet gap synchronizes all possible histories.
        quiet = 0
        for active in values['admitted'][LOOKBACK:-1,j]:
            quiet = 0 if active else quiet+1
            if quiet == HOLD:
                break
        shock = bool(values['shock'][-1,j])
        panel[base] = dict(z=z, volume_ratio=volume, move_pct=float(values['move'][-1,j])*100,
                           side='short' if z > 0 else 'long', shock=shock,
                           cooldown=bool(values['blocked'][-1,j]), uncertain=quiet < HOLD,
                           filtered=shock and not values['admitted'][-1,j],
                           notional=NOTIONAL*float(values['size'][-1,j]),
                           risk_pct=float(values['risk'][-1,j])*100)
    return int(values['score'][-1]), panel
