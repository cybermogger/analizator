"""Build the dashboard extracts with python -m src.research.calendar_report.

Use monthly-calendar.json for the frozen study. Use --cautious HISTORY DECEMBER
or --adaptive HISTORY DECEMBER to replay against the same Binance archives.
"""

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

from . import monthly_calendar as calendar


_SUMMARY = Path(__file__).resolve().parents[2] / 'reports' / 'monthly-calendar-summary.json'
_CAUTIOUS = _SUMMARY.with_name('monthly-calendar-cautious.json')
_ADAPTIVE = _SUMMARY.with_name('monthly-calendar-adaptive.json')
_FIELDS = ('mean', 'median', 'worst', 'losses', 'continuous_dd')


def _settings():
    return {
        'usd_per_month': 1000,
        'side_cost': calendar.SIDE_COST,
        'reserve_proxy': .01,
        'rules': {key: calendar.encode(rule) for key, rule in calendar.RULES.items()},
        'components': {
            key: [dict(rule=tag, share=share, policy=asdict(policy))
                  for tag, share, policy in parts]
            for key, parts in calendar.PORTFOLIOS.items()
        },
    }


def _period():
    months = calendar.boundaries(0)[calendar.START:-1]
    return {'start': months[0].strftime('%Y-%m'), 'end': months[-1].strftime('%Y-%m'),
            'months': len(months)}


def _checksum(summary):
    # Bind the extracted figures to the currently imported portfolio definitions.
    inputs = [summary, _settings(), _period(), list(calendar.RULES),
              calendar.SYMBOLS, calendar.SCENARIOS['standard']]
    data = json.dumps(inputs, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(data.encode('utf-8')).hexdigest()


def build_summary(source: Path):
    raw = source.read_bytes()
    report = json.loads(raw)
    if (not isinstance(report, dict) or any(report.get(k) != v for k, v in _settings().items())
            or list(report['rules']) != list(calendar.RULES)):
        raise ValueError('Calendar study settings do not match')
    history = _period()
    for name in ('balanced', 'dual'):
        try:
            values = report['methods'][name]['standard']
            if (values['months'] != history['months']
                    or any(type(values[k]) not in (int, float) for k in _FIELDS)
                    or type(values['losses']) is not int or not 0 <= values['losses'] <= history['months']
                    or not 0 <= values['continuous_dd'] <= 100
                    or not -1000 <= values['worst'] <= min(values['mean'], values['median'])):
                raise ValueError('Invalid calendar study metrics')
        except (KeyError, TypeError) as exc:
            raise ValueError('Incomplete calendar study') from exc
        history[name] = {key: values[key] for key in _FIELDS}
    result = {'source': source.name, 'source_sha256': sha256(raw).hexdigest(), 'history': history}
    return {**result, 'checksum': _checksum(result)}


def _original():
    try:
        summary = json.loads(_SUMMARY.read_text(encoding='utf-8'))
        if not isinstance(summary, dict):
            raise ValueError('Invalid calendar summary')
        checksum = summary.pop('checksum')
        if checksum != _checksum(summary):
            raise ValueError('Calendar summary or settings changed')
        return summary, checksum
    except (OSError, KeyError, TypeError, IndexError) as exc:
        raise ValueError('Unavailable calendar summary') from exc


def _cautious_checksum(data, reference):
    rules = {key: calendar.encode(rule) for key, rule in calendar.cautious_rules().items()}
    return _checksum([reference, 'balanced', rules, calendar.SCENARIOS, data])


def _adaptive_checksum(data, reference):
    rules = {key: calendar.encode(rule) for key, rule in calendar.adaptive_rules().items()}
    return _checksum([reference, 'balanced', 'adaptive', rules, calendar.ADAPTIVE_DAYS,
                      calendar.ADAPTIVE_DAILY_VOL, calendar.SCENARIOS, data])


def build_comparison(folder, december, *, adaptive=False):
    """Reproduce both references on the very same data before adding a comparison."""
    original, reference = _original()
    daily, prices, rates, high, low = calendar.market_data(folder, december)
    market = prices, rates, high, low, calendar.signals(daily, prices.index)
    sample = slice(calendar.START, None)
    for name, _, _, data in calendar.evaluate(market, 'standard', 0):
        if name in ('balanced', 'dual'):
            stats = calendar.summary(data, sample)
            if not all(isclose(stats[k], original['history'][name][k], abs_tol=1e-7, rel_tol=0)
                       for k in _FIELDS):
                raise ValueError('Calendar archive does not reproduce the original results')

    result = {'period': _period(), 'portfolio': 'balanced'}
    if adaptive:
        rules, checksum = calendar.adaptive_rules(), _adaptive_checksum
        market = (*market[:-1], calendar.adaptive_signals(daily, prices.index, market[-1]))
        result.update(target_cap=calendar.ADAPTIVE_CAP, volatility_days=calendar.ADAPTIVE_DAYS,
                      target_daily_volatility=calendar.ADAPTIVE_DAILY_VOL)
    else:
        rules, checksum = calendar.cautious_rules(), _cautious_checksum
        result.update(target_cap=2.)
    for scenario, (cost, delay) in calendar.SCENARIOS.items():
        trace = []
        rows = calendar.replay(*market, list(rules.values()),
                               calendar.boundaries(0), stress=cost, delay=delay, trace=trace)
        cash = calendar.allocations(rows[:, 0, 0], calendar.PORTFOLIOS['balanced'])
        stats = calendar.summary(calendar.portfolio(trace, rows, cash), sample)
        result[scenario] = {key: stats[key] for key in _FIELDS}
    return {**result, 'checksum': checksum(result, reference)}


def load_history():
    """An unavailable comparison must not invalidate the original two portfolios."""
    original, reference = _original()
    history = original['history']
    for label, path, checksum in (('cautious', _CAUTIOUS, _cautious_checksum),
                                  ('adaptive', _ADAPTIVE, _adaptive_checksum)):
        try:
            extra = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(extra, dict) and extra.pop('checksum') == checksum(extra, reference):
                history[label] = extra['standard']
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return history


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('source', type=Path, nargs='?')
    source.add_argument('--cautious', nargs=2, type=Path, metavar=('HISTORY', 'DECEMBER'))
    source.add_argument('--adaptive', nargs=2, type=Path, metavar=('HISTORY', 'DECEMBER'))
    args = parser.parse_args()
    if args.adaptive:
        path, extract = _ADAPTIVE, build_comparison(*args.adaptive, adaptive=True)
    elif args.cautious:
        path, extract = _CAUTIOUS, build_comparison(*args.cautious)
    else:
        path, extract = _SUMMARY, build_summary(args.source)
    path.write_text(json.dumps(extract, indent=2, allow_nan=False) + '\n', encoding='utf-8')
