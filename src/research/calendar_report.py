"""Build the dashboard extract with python -m src.research.calendar_report monthly-calendar.json."""

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from . import monthly_calendar as calendar


_SUMMARY = Path(__file__).resolve().parents[2] / 'reports' / 'monthly-calendar-summary.json'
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


def load_history():
    """Return only the validated standard-scenario metrics, without the original export."""
    try:
        summary = json.loads(_SUMMARY.read_text(encoding='utf-8'))
        if not isinstance(summary, dict):
            raise ValueError('Invalid calendar summary')
        checksum = summary.pop('checksum')
        if checksum != _checksum(summary):
            raise ValueError('Calendar summary or settings changed')
        return summary['history']
    except (OSError, KeyError, TypeError, IndexError) as exc:
        raise ValueError('Unavailable calendar summary') from exc


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    extract = build_summary(parser.parse_args().source)
    _SUMMARY.write_text(json.dumps(extract, indent=2, allow_nan=False) + '\n', encoding='utf-8')
