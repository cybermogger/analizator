// Public Binance Spot prices only. No account data, keys or background polling.
(() => {
  'use strict';

  const API = 'https://data-api.binance.vision/api/v3/';
  const HOUR = 3600000;
  // Binance Spot /klines, interval=1h, 2026-12-13 UTC. Each row holds the
  // first open and 24 hourly closes. All pairs use a USDT quote.
  const day = [
    ['BTC', 47625.37, [47740.48, 47885.56, 47949.89, 47964.49, 48104.95, 48437.21, 48364.11, 48656.86, 48241.74, 48210.84, 47690.01, 47682.11, 47766.68, 47883.74, 47976.36, 47861.15, 47664.16, 48004.7, 47983.24, 47974.74, 47951.85, 47903.6, 47843.57, 47601.21]],
    ['ETH', 1458.35, [1464.3, 1467.03, 1470.75, 1471.09, 1474.94, 1487.84, 1486.48, 1493.07, 1484.98, 1486.82, 1472.33, 1474.76, 1472.87, 1480.91, 1481.54, 1481.47, 1469.34, 1478.53, 1477.67, 1477.28, 1478.52, 1476.44, 1474.67, 1469.86]],
    ['BNB', 449.78, [451.45, 451.98, 453.5, 453.4, 454.99, 456.1, 455.75, 456.67, 453.78, 453.06, 450.86, 450.61, 450.52, 451.28, 451.27, 451.36, 449.03, 451.05, 450.28, 450.16, 450.19, 450.87, 450.61, 449.19]],
    ['SOL', 57.11, [57.34, 57.47, 57.62, 57.56, 57.86, 58.05, 58.02, 58.21, 57.85, 58.02, 57.49, 57.48, 57.52, 57.44, 57.63, 57.69, 57.48, 57.9, 57.77, 57.88, 57.99, 57.73, 57.7, 57.47]],
    ['XRP', 0.7776, [0.7811, 0.7822, 0.7815, 0.7823, 0.7847, 0.7907, 0.7906, 0.7932, 0.7879, 0.7874, 0.7811, 0.7821, 0.7829, 0.7848, 0.7845, 0.7835, 0.7829, 0.7889, 0.7894, 0.7896, 0.7907, 0.7893, 0.7868, 0.7858]],
    ['DOGE', 0.04758, [0.04784, 0.04797, 0.04811, 0.04798, 0.04823, 0.0486, 0.04878, 0.04908, 0.0488, 0.04866, 0.04827, 0.04809, 0.04792, 0.04795, 0.04801, 0.04814, 0.04793, 0.0481, 0.04807, 0.04812, 0.04815, 0.04789, 0.04793, 0.04789]],
    ['ADA', 0.1234, [0.1241, 0.124, 0.1243, 0.1236, 0.1243, 0.1252, 0.1252, 0.1257, 0.1251, 0.1251, 0.1239, 0.1237, 0.1234, 0.1242, 0.1239, 0.1239, 0.1234, 0.124, 0.1244, 0.1243, 0.1244, 0.124, 0.1238, 0.1237]],
    ['LINK', 7.128, [7.174, 7.193, 7.201, 7.178, 7.216, 7.265, 7.249, 7.279, 7.249, 7.272, 7.24, 7.217, 7.201, 7.237, 7.243, 7.233, 7.208, 7.252, 7.229, 7.243, 7.237, 7.236, 7.223, 7.21]],
    ['AVAX', 5.718, [5.748, 5.753, 5.79, 5.796, 5.796, 5.819, 5.828, 5.856, 5.837, 5.857, 5.826, 5.835, 5.803, 5.822, 5.822, 5.807, 5.76, 5.794, 5.806, 5.805, 5.796, 5.768, 5.755, 5.749]],
    ['DOT', 0.538, [0.546, 0.544, 0.548, 0.547, 0.547, 0.553, 0.554, 0.558, 0.556, 0.557, 0.556, 0.552, 0.551, 0.554, 0.554, 0.552, 0.548, 0.553, 0.555, 0.553, 0.558, 0.558, 0.557, 0.556]],
    ['SUI', 0.5786, [0.5817, 0.581, 0.5833, 0.5803, 0.5827, 0.588, 0.5883, 0.5904, 0.5876, 0.5881, 0.585, 0.5834, 0.5819, 0.5833, 0.5824, 0.5827, 0.5795, 0.5832, 0.5832, 0.5835, 0.5836, 0.5811, 0.5802, 0.5776]],
    ['LTC', 39.84, [40.29, 40.13, 39.83, 39.85, 40.07, 40.17, 40.21, 40.16, 40.46, 40.68, 40.47, 40.17, 40.26, 39.69, 39.67, 39.77, 39.78, 39.83, 40.25, 40.49, 40.2, 40.02, 39.92, 40.04]],
  ];
  const pairs = day.map(([base]) => base + 'USDT');

  function quote(base, open, series) {
    const price = series[series.length - 1];
    const change = 100 * (price / open - 1);
    if (!Number.isFinite(change)) throw new Error('Некорректное изменение цены');
    return {base, price, change, series};
  }

  const snapshot = {
    asOf: Date.UTC(2026, 11, 13, 23, 59, 59, 999),
    source: 'Binance Spot · USDT · архив 13.12.2026 UTC',
    live: false,
    rows: day.map(([base, open, series]) => quote(base, open, series))
  };

  function positive(raw) {
    const n = Number(raw);
    if (typeof raw !== 'string' || !Number.isFinite(n) || n <= 0) {
      throw new Error('Некорректная цена Binance');
    }
    return n;
  }

  async function get(path, params, signal) {
    const response = await fetch(API + path + '?' + new URLSearchParams(params), {
      signal, credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer'
    });
    if (!response.ok) throw new Error('Binance HTTP ' + response.status);
    const rows = await response.json();
    if (!Array.isArray(rows)) throw new Error('Неожиданный ответ Binance');
    return rows;
  }

  async function history(symbol, boundary, signal) {
    const bars = await get('klines', {
      symbol, interval: '1h', limit: 23, endTime: boundary - 1
    }, signal);
    if (bars.length !== 23) throw new Error('Неполная история Binance');
    return bars.map((bar, i) => {
      const expected = boundary - (23 - i) * HOUR;
      if (!Array.isArray(bar) || bar[0] !== expected || bar[6] !== expected + HOUR - 1) {
        throw new Error('Пропуск в часовых свечах Binance');
      }
      return positive(bar[4]);
    });
  }

  // One batched 24h ticker request per refresh. Fetch closed candle history
  // once per UTC hour. Never join live tickers to the offline archive.
  let cached;
  let pending;
  async function readMarket() {
    const signal = AbortSignal.timeout(10000);
    const tickers = await get('ticker/24hr', {
      symbols: JSON.stringify(pairs), type: 'MINI'
    }, signal);
    const bySymbol = new Map(tickers.map(t => [t.symbol, t]));
    const now = Date.now();
    if (tickers.length !== pairs.length || pairs.some(symbol => !bySymbol.has(symbol))) {
      throw new Error('Неполный список котировок Binance');
    }
    const current = pairs.map(symbol => {
      const t = bySymbol.get(symbol);
      if (!Number.isSafeInteger(t.closeTime) || !Number.isSafeInteger(t.openTime) ||
          t.closeTime - t.openTime !== 24 * HOUR ||
          t.closeTime < now - 120000 || t.closeTime > now + 10000) {
        throw new Error('Нет свежей котировки Binance');
      }
      return {time: t.closeTime, open: positive(t.openPrice), price: positive(t.lastPrice)};
    });
    const asOf = Math.min(...current.map(q => q.time));
    const boundary = Math.floor(asOf / HOUR) * HOUR;
    if (cached?.boundary !== boundary) {
      const series = await Promise.all(pairs.map(symbol => history(symbol, boundary, signal)));
      cached = {boundary, series};
    }
    const rows = current.map((q, i) => quote(day[i][0], q.open, [...cached.series[i], q.price]));
    return {asOf, source: 'Binance Spot · USDT', live: true, rows};
  }

  function load() {
    if (!pending) pending = readMarket().finally(() => { pending = undefined; });
    return pending;
  }

  window.AnalizatorQuotes = {snapshot, load};
})();
