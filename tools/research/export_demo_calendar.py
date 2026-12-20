"""Export the public Binance BTC/ETH backtest from local research archives.

Run python -m tools.research.export_demo_calendar HISTORY DECEMBER.
Use the same inputs as src.research.calendar_report --adaptive. Only monthly
aggregates from the standard scenario and the verified summaries are exported.
"""
import argparse
import json
from math import isclose
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from src.research import calendar_report, monthly_calendar as calendar
from src.research.daily_history import MONTHS, SYMBOLS


OUTPUT = Path(__file__).resolve().parents[2] / 'docs' / 'demo' / 'calendar.json'
MODES = ('balanced', 'dual', 'cautious', 'adaptive')


def offline_market(folder, december):
    # The historical loader refreshes checksum sidecars. Stage only the exact
    # required files so missing inputs fail locally and originals stay intact.
    with TemporaryDirectory() as temp:
        staging = Path(temp)
        for symbol in SYMBOLS:
            for month in MONTHS:
                kinds = ('1d', 'fundingRate', '8h') if month >= '2021-01' else ('1d', 'fundingRate')
                for kind in kinds:
                    for suffix in ('.zip', '.zip.CHECKSUM'):
                        name = f'{symbol}-{kind}-{month}{suffix}'
                        copyfile(folder / name, staging / name)
        return calendar.market_data(staging, december)


def extract(name, data, reference):
    sample = slice(calendar.START, None)
    stats = calendar.summary(data, sample)
    if stats['months'] != reference['months'] or not all(
        isclose(stats[k], value, rel_tol=0, abs_tol=1e-7)
        for k, value in reference[name].items()
    ):
        raise ValueError(f'Archive does not reproduce the {name} report')
    # Each row starts at 1,000 USDT. Drawdown uses the within-month 8h path,
    # unlike continuous_dd which carries balances and peaks across months.
    rows = data[0][sample]
    return {
        'net': rows[:, 0].round(8).tolist(),
        'drawdown_pct': rows[:, 1].round(8).tolist(),
        'summary': reference[name],
    }


def build(folder, december):
    history = calendar_report.load_history()
    if any(name not in history for name in MODES):
        raise ValueError('All four verified calendar reports are required')
    bounds = calendar.boundaries(0)
    months = bounds[calendar.START:-1].strftime('%Y-%m').tolist()
    if (months[0], months[-1], len(months)) != (history['start'], history['end'], history['months']):
        raise ValueError('Calendar period mismatch')
    daily, prices, rates, high, low = offline_market(folder, december)
    targets = calendar.signals(daily, prices.index)
    market = prices, rates, high, low, targets
    portfolios = {}
    for name, _, _, data in calendar.evaluate(market, 'standard', 0):
        if name in ('balanced', 'dual'):
            portfolios[name] = extract(name, data, history)

    cost, delay = calendar.SCENARIOS['standard']
    for name, rules, sizes in (
        ('cautious', calendar.cautious_rules(), targets),
        ('adaptive', calendar.adaptive_rules(), calendar.adaptive_signals(daily, prices.index, targets)),
    ):
        trace = []
        rows = calendar.replay(prices, rates, high, low, sizes, list(rules.values()), bounds,
                               stress=cost, delay=delay, trace=trace)
        cash = calendar.allocations(rows[:, 0, 0], calendar.PORTFOLIOS['balanced'])
        portfolios[name] = extract(name, calendar.portfolio(trace, rows, cash), history)
    return dict(months=months, capital=1000, currency='USDT',
                portfolios={name: portfolios[name] for name in MODES})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('december', type=Path)
    args = parser.parse_args()
    payload = json.dumps(build(args.history, args.december), separators=(',', ':'), allow_nan=False)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(payload + '\n', encoding='utf-8')
