"""Refresh the static signal results with python -m tools.research.export_demo_signals."""
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'reports' / 'market72.json'
OUTPUT = ROOT / 'docs' / 'demo' / 'signals.json'


def export(source=SOURCE, output=OUTPUT):
    report = json.loads(source.read_text(encoding='utf-8'))
    payload = {key: report[key] for key in ('design', 'control')}
    text = json.dumps(payload, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text + '\n', encoding='utf-8')


if __name__ == '__main__':
    export()
