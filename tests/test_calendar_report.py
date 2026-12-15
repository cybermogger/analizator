import json

import pytest

from src.research import calendar_report as report


def test_frozen_calendar_summary_matches_standard_study():
    source = json.loads(report._SUMMARY.read_text(encoding='utf-8'))
    assert source['source'] == 'monthly-calendar.json'
    assert source['source_sha256'] == 'ca3913b4d7572a83f992215d46391086a50c336daec25372a6ab612e9347352e'
    history = report.load_history()
    assert (history['start'], history['end'], history['months']) == ('2024-01', '2026-11', 35)
    assert history['balanced'] == pytest.approx(dict(
        mean=303.299253, median=209.048463, worst=-198.804382, losses=5, continuous_dd=48.969829))
    assert history['dual'] == pytest.approx(dict(
        mean=314.460713, median=201.766769, worst=-129.669161, losses=7, continuous_dd=55.103923))
    assert history['cautious'] == pytest.approx(dict(
        mean=109.786388, median=78.380068, worst=-33.452402, losses=5, continuous_dd=31.249303))
    assert history['adaptive'] == pytest.approx(dict(
        mean=98.036119, median=75.918538, worst=-44.209613, losses=5, continuous_dd=25.945783))


def test_adaptive_summary_is_bound_to_sizing_and_independent(monkeypatch, tmp_path):
    history = report.load_history()
    history.pop('adaptive')
    for param, value in [('ADAPTIVE_CAP', 4.), ('ADAPTIVE_DAYS', 20), ('ADAPTIVE_DAILY_VOL', .02)]:
        with monkeypatch.context() as patch:
            patch.setattr(report.calendar, param, value)
            assert report.load_history() == history
    data = json.loads(report._ADAPTIVE.read_text(encoding='utf-8'))
    path = tmp_path / 'adaptive.json'
    monkeypatch.setattr(report, '_ADAPTIVE', path)
    assert report.load_history() == history
    data['standard']['losses'] = 0
    path.write_text(json.dumps(data), encoding='utf-8')
    assert report.load_history() == history


def test_cautious_checksum_is_independent_and_covers_the_cap(monkeypatch, tmp_path):
    history = report.load_history()
    history.pop('cautious')
    with monkeypatch.context() as patch:
        patch.setattr(report.calendar, 'cautious_rules', lambda: report.calendar.RULES)
        assert report.load_history() == history
    data = json.loads(report._CAUTIOUS.read_text(encoding='utf-8'))
    path = tmp_path / 'capped.json'
    monkeypatch.setattr(report, '_CAUTIOUS', path)
    assert report.load_history() == history
    data['standard']['mean'] += 10
    path.write_text(json.dumps(data), encoding='utf-8')
    assert report.load_history() == history


def test_modified_or_missing_history_is_not_published(monkeypatch, tmp_path):
    source = json.loads(report._SUMMARY.read_text(encoding='utf-8'))
    path = tmp_path / 'history.json'
    monkeypatch.setattr(report, '_SUMMARY', path)
    with pytest.raises(ValueError):
        report.load_history()
    source['history']['dual']['mean'] += 10
    for data in (json.dumps(source), '{}', '[', 'null'):
        path.write_text(data, encoding='utf-8')
        with pytest.raises(ValueError):
            report.load_history()


def test_edited_portfolios_or_rules_hide_the_history(monkeypatch):
    calendar = report.calendar
    for key in ('PORTFOLIOS', 'RULES'):
        mapping = getattr(calendar, key).copy()
        del mapping[next(iter(mapping))]
        with monkeypatch.context() as patch:
            patch.setattr(calendar, key, mapping)
            with pytest.raises(ValueError):
                report.load_history()
    monkeypatch.setattr(calendar, 'SIDE_COST', .0016)
    with pytest.raises(ValueError):
        report.load_history()


def test_builder_filters_and_checks_study_before_export(tmp_path):
    history = report.load_history()
    history.pop('cautious')
    history.pop('adaptive')
    source = tmp_path / 'monthly-calendar.json'
    data = report._settings()
    data['methods'] = {
        key: {'standard': dict(history[key], months=35, extra=42), 'double': {}}
        for key in ('balanced', 'dual')
    }
    source.write_text(json.dumps(data), encoding='utf-8')
    assert report.build_summary(source)['history'] == history
    data['methods']['dual']['standard']['losses'] = 36
    source.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='metrics'):
        report.build_summary(source)
    data['rules']['base']['gross'] *= 2
    source.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='settings'):
        report.build_summary(source)
