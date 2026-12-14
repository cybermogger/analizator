"""Presentation ranking, not a model promotion or cross-venue asset merge."""
import math


def paper_signals(cards, quotes, now_ms):
    """Rank observed trend agreement, keeping each executable market separate."""
    frames = ("15m", "1h", "4h")
    by_id = {q["instrument_id"]: q for q in quotes}
    ranked = []
    for card in cards:
        q = by_id.get(card.get("instrument_id"))
        stamp = card.get("observed_at_ms")
        if (not q or card.get("observation_status") != "OBSERVED"
                or type(stamp) is not int or not 0 <= now_ms - stamp < 180_000
                or not q["received_at_ms"] <= now_ms < q["expires_at_ms"]
                or any(card.get(k) != q[k] for k in ("base", "quote", "venue", "market_type"))):
            continue
        candles, quality = card.get("candles") or {}, card.get("candle_quality") or {}
        if any(quality.get(tf, {}).get("status") != "FRESH" for tf in frames):
            continue
        trends = [candles.get(tf, {}).get("trend") for tf in frames]
        if not all(t in ("UP", "DOWN", "FLAT") for t in trends):
            continue
        up, down = trends.count("UP"), trends.count("DOWN")
        if max(up, down) < 2:
            continue
        spread = 20000 * (q["ask"] - q["bid"]) / (q["ask"] + q["bid"])
        ranked.append(dict(instrument_id=q["instrument_id"], trends=trends,
                           side="long" if up > down else "short", votes=max(up, down),
                           spread_bps=spread, observed_at_ms=stamp,
                           expires_at_ms=min(stamp + 180_000, q["expires_at_ms"])))
    return sorted(ranked, key=lambda row: (-row["votes"], row["spread_bps"], row["instrument_id"]))


def best_signal(rows, now_ms):
    ranked=[]
    for row in rows:
        p=row.get('probabilities') or {}
        received=int(row.get('quote_received_at_ms') or 0)
        if row.get('status')!='ESTIMATE' or not 0<received<=now_ms or now_ms-received>30000:
            continue
        values=[p.get(k) for k in ('LONG','SHORT','WAIT')]
        if any(not isinstance(v,(int,float)) or not math.isfinite(v) or not 0<=v<=100 for v in values): continue
        if not math.isclose(sum(values),100,abs_tol=.01): continue
        side='LONG' if p['LONG']>=p['SHORT'] else 'SHORT'
        ranked.append({**row,'leading_side':side,'leading_percent':p[side]})
    ranked.sort(key=lambda r:(-r['leading_percent'],r['instrument_id'],r['horizon']))
    runners=[]
    seen={ranked[0].get('base',ranked[0]['instrument_id'])} if ranked else set()
    for row in ranked[1:]:
        display=row.get('base',row['instrument_id'])
        if display not in seen:
            runners.append(row);seen.add(display)
        if len(runners)==4: break
    return {'leader':ranked[0] if ranked else None,'runners_up':runners,
        'selection_basis':'maximum_directional_estimate',
        'semantics':'Максимальная оценка LONG/SHORT среди свежих инструментов и горизонтов 5m/15m/1h. Это не доказанная вероятность прибыли; WAIT и фильтры входа сохраняются.'}
