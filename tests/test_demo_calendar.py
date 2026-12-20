"""Verify the Pages payload without market archives or network access."""
import json
import math
from statistics import mean, median

import pytest

from src.research.calendar_report import load_history
from tools.research import export_demo_calendar as demo


def test_published_calendar_has_only_verified_monthly_aggregates():
    history = load_history()
    data = json.loads(demo.OUTPUT.read_text(encoding='utf-8'))
    assert set(data) == {'months', 'capital', 'currency', 'portfolios'}
    assert data['capital'] == 1000 and data['currency'] == 'USDT'
    assert data['months'] == [f'{2024+i//12}-{i%12+1:02}' for i in range(35)]
    assert list(data['portfolios']) == ['balanced', 'dual', 'cautious', 'adaptive']
    for mode, series in data['portfolios'].items():
        assert set(series) == {'net', 'drawdown_pct', 'summary'}
        net, dd = series['net'], series['drawdown_pct']
        expected = history[mode]
        assert series['summary'] == expected
        assert len(net) == len(dd) == history['months']
        assert all(math.isfinite(x) and x >= -1000. for x in net)
        assert mean(net) == pytest.approx(expected['mean'], abs=1e-8)
        assert median(net) == pytest.approx(expected['median'], abs=1e-8)
        assert min(net) == pytest.approx(expected['worst'], abs=1e-8)
        assert sum(x < 0 for x in net) == expected['losses']
        # A monthly decline cannot exceed the month's maximum drawdown,
        # which in turn cannot exceed the running drawdown over all months.
        for pnl, drawdown in zip(net, dd, strict=True):
            assert 0 <= drawdown <= expected['continuous_dd'] + 1e-8
            assert drawdown + 1e-8 >= -pnl/10


def test_export_requires_all_verified_reports(monkeypatch, tmp_path):
    history = load_history()
    del history['adaptive']
    monkeypatch.setattr(demo.calendar_report, 'load_history', lambda: history)
    with pytest.raises(ValueError, match='four verified'):
        demo.build(tmp_path, tmp_path)


def test_export_rejects_changed_replay(monkeypatch):
    history = load_history()
    changed = dict(history['balanced'], months=35, mean=history['balanced']['mean'] + 1)
    monkeypatch.setattr(demo.calendar, 'summary', lambda data, sample: changed)
    with pytest.raises(ValueError, match='balanced'):
        demo.extract('balanced', None, history)
