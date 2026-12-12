from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import json

repo = Path(__file__).resolve().parents[2]
root = repo / 'data'
out = repo / 'reports'
name = root / 'trend-research.zip'
with ZipFile(name, 'w', compression=ZIP_DEFLATED) as z:
    for path in ('src/__init__.py','src/research/__init__.py'):
        z.writestr(path, '')
    for module in ('daily_history', 'daily_trend', 'trend_audit', 'signal_policy'):
        path = f'src/research/{module}.py'
        z.write(repo / path, path)
    z.write(repo/'tests/test_daily_trend.py','tests/test_daily_trend.py')
    for file in (root/'daily-market').iterdir():
        if file.name.endswith(('.zip','.CHECKSUM')):
            z.write(file,'data/'+file.name)
    for file in ('daily-frozen.json','trend-audit.json'):
        z.write(out/file,file)
    z.writestr('README.txt', '''Исследовательская симуляция, BTCUSDT и ETHUSDT, Binance USD-M.
Распакуйте архив. Выполните в каталоге с README, Python 3.14:
python -m pip install numpy==2.5.5 pandas==2.3.3 pytest==9.2.0
python -m pytest tests -p no:cacheprovider
python -m src.research.trend_audit data daily-frozen.json replay.json

Последняя команда повторяет отбор по 2021–2023 годам, проверяет его совпадение
с зафиксированным правилом и считает результат на 2024–2026 годах.
В trend-audit.json периоды запускаются по отдельности с 1000 USDT.
Даты означают начало дня UTC. Полный журнал лежит внутри периода 2024-01-01/2026-11-30.
Каждый понедельник в 00 UTC берётся вчерашняя цена открытия относительно средней
последних 50 открытий до текущего дня. Выше — длинная позиция, ниже — короткая.
Номинал каждой позиции 25% текущего капитала. Расходы 0,08% на сторону.
При расчёте funding используется цена открытия восьмичасовой свечи вместо mark price.
Просадка по восьмичасовым отсчётам, без моделирования ликвидаций и стакана.
Архивы взяты из https://data.binance.vision/data/futures/um/monthly/
Описание форматов https://github.com/binance/binance-public-data
''')
with ZipFile(name) as z:
    assert z.testzip() is None
    print(len(z.namelist()), name.stat().st_size)
