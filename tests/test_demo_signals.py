"""Check the exact public slice and the frozen research totals offline."""
from decimal import Decimal
import json

import pytest

from tools.research.export_demo_signals import OUTPUT, SOURCE, export


def test_static_signals_are_exactly_the_two_research_panels(tmp_path):
    report = json.loads(SOURCE.read_bytes())
    expected = {key: report[key] for key in ('design', 'control')}
    assert json.loads(OUTPUT.read_bytes()) == expected
    rebuilt = tmp_path / 'signals.json'
    export(output=rebuilt)
    assert rebuilt.read_text(encoding='utf-8') == OUTPUT.read_text(encoding='utf-8')


@pytest.mark.parametrize('panel,scenario,count,net', [
    ('design', 'standard', 1039, '999.50'),
    ('design', 'stress', 1039, '913.38'),
    ('control', 'standard', 486, '-23.41'),
    ('control', 'stress', 486, '-88.13'),
])
def test_trade_counts_and_net_after_costs(panel, scenario, count, net):
    data = json.loads(OUTPUT.read_bytes(), parse_float=Decimal)
    rows = [year[scenario] for year in data[panel].values()]
    assert sum(row['trades'] for row in rows) == count
    assert sum(row['net'] for row in rows) == Decimal(net)
    for row in rows:
        # Gross, funding, fees and net were rounded separately for each year.
        amount = row['gross'] + row['funding'] - row['fees']
        assert abs(amount - row['net']) <= Decimal('0.01')
