import sys, io, json, hashlib, zipfile, subprocess,re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parents[2]/'data'
sys.path.insert(0,str(ROOT.parent))
import numpy as np
import pandas as pd
from src.research import signal_audit as audit
DATA=ROOT/'november-data'
DATA.mkdir(exist_ok=True, parents=True)
START=1793491200000
END=1796083200000
def get(url):
    def request(extra):
        for attempt in range(3):
            try:return subprocess.run(['curl','--noproxy','*','--fail','--silent','--show-error','--max-time','6',*extra,url],capture_output=True,check=True,timeout=8,creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                if attempt==2:raise
    if not url.endswith('.zip'):return request([])
    raw=request(['--range','0-16383','--dump-header','-'])
    header,first=raw.split(b'\r\n\r\n',1)
    match=re.search(rb'content-range:\s*bytes \d+-\d+/(\d+)',header,re.I)
    if not match:return first
    total=int(match[1])
    def part(start):
        end=min(start+16383,total-1)
        body=request(['--range',f'{start}-{end}'])
        assert len(body)==end-start+1
        return body
    with ThreadPoolExecutor(max_workers=8) as pool:
        return first+b''.join(pool.map(part,range(len(first),total,16384)))
def fetch(symbol):
    if (DATA/(symbol+'.npz')).exists():return
    bars=[]; rates=[]; sources=[]
    for month in ['2026-10','2026-11']:
        for kind in ['klines','fundingRate']:
            segment=f'klines/{symbol}/5m/{symbol}-5m-{month}' if kind=='klines' else f'fundingRate/{symbol}/{symbol}-fundingRate-{month}'
            url=f'https://data.binance.vision/data/futures/um/monthly/{segment}.zip'
            path=DATA/(segment.split('/')[-1]+'.zip')
            body=path.read_bytes() if path.exists() else get(url)
            checksum=get(url+'.CHECKSUM').decode().split()[0]
            assert hashlib.sha256(body).hexdigest()==checksum
            path.write_bytes(body)
            sources.append(dict(url=url,sha256=checksum))
            with zipfile.ZipFile(io.BytesIO(body)) as z:
                raw=z.read(z.namelist()[0])
            if kind=='klines':
                f=pd.read_csv(io.BytesIO(raw),header=None,low_memory=False)
                f=f[pd.to_numeric(f[0],errors='coerce').notna()].iloc[:,:7].astype(float)
                f.columns=['open_time','open','high','low','close','volume','close_time']
                bars.append(f)
            else:
                f=pd.read_csv(io.BytesIO(raw)).rename(columns={'calc_time':'timestamp','last_funding_rate':'rate'})
                rates.append(f[['timestamp','rate']].astype(float))
    f=pd.concat(bars).sort_values('open_time').drop_duplicates('open_time')
    # Keep prior history for warmup; only November entries count.
    f=f[f.open_time>=START-350*300000]
    assert len(f)==8990 and np.all(np.diff(f.open_time)==300000)
    r=pd.concat(rates).sort_values('timestamp').drop_duplicates('timestamp')
    np.savez_compressed(DATA/(symbol+'.npz'),**{k:f[k].to_numpy() for k in f},funding_time=r.timestamp.to_numpy(),funding_rate=r.rate.to_numpy())
    (DATA/(symbol+'-sources.json')).write_text(json.dumps(sources,indent=2))
    print('verified',symbol,len(f),flush=True)
def replay(symbol):
    audit.PROFILES={'profit_2h':('profit',24)}
    # Align 15-minute decisions to UTC, with no October positions carried in.
    import inspect
    code=inspect.getsource(audit.replay_symbol).replace('range(300,len(frame)-25,3)','range(350,len(frame)-25,3)')
    scope=dict(audit.__dict__);exec(code,scope)
    scope['replay_symbol'](symbol,DATA)
def result():
    rows=[]
    for symbol in audit.SYMBOLS:
        rows.extend(r for r in json.loads((DATA/(symbol+'-trades.json')).read_text())['profit_2h'] if START<=r['entry_at_ms']<END and r['exit_at_ms']<END)
    def portfolio(fraction,stress=1):
        equity=peak=1000.;dd=0.;active=[];filled=[];skipped=0
        def close(t):
            nonlocal equity,peak,dd,active
            due=sorted((p for p in active if p['exit_at_ms']<=t),key=lambda p:(p['exit_at_ms'],p['symbol']))
            active=[p for p in active if p['exit_at_ms']>t]
            for p in due:
                equity+=p['pnl'];peak=max(peak,equity);dd=max(dd,1-equity/peak)
        for r in sorted(rows,key=lambda r:(r['entry_at_ms'],r['symbol'])):
            close(r['entry_at_ms'])
            margin=equity*fraction
            if equity<=0 or len(active)>=4 or sum(p['margin'] for p in active)+margin>equity+1e-8:
                skipped+=1;continue
            if margin*5>r['liquidity_notional_cap']:
                skipped+=1;continue
            net=r['net_return']-(stress-1)*(r['fees']+r['spread']+r['slippage'])
            p={**r,'margin':margin,'notional':margin*5,'pnl':margin*5*net}
            active.append(p);filled.append(p)
        close(float('inf'))
        gains=sum(p['pnl'] for p in filled if p['pnl']>0);losses=-sum(p['pnl'] for p in filled if p['pnl']<0)
        return dict(margin_percent=fraction*100,initial_equity=1000,final_equity=equity,pnl=equity-1000,
            return_percent=(equity/1000-1)*100,trades=len(filled),wins=sum(p['pnl']>0 for p in filled),
            profit_factor=gains/losses if losses else None,max_closed_drawdown_percent=dd*100,
            skipped_capacity=skipped,fees=sum(p['notional']*p['fees']*stress for p in filled),
            spread_slippage=sum(p['notional']*(p['spread']+p['slippage'])*stress for p in filled),
            funding=sum(p['notional']*p['funding'] for p in filled)),filled
    out=ROOT/'outputs';out.mkdir(exist_ok=True)
    scenarios=[]
    for fraction in [.05,.1,.25]:
        stats,trades=portfolio(fraction);stress,_=portfolio(fraction,2)
        scenarios.append(dict(base=stats,double_costs=stress))
        pd.DataFrame(trades).to_csv(out/f'november-trades-{int(fraction*100)}pct.csv',index=False)
    report=dict(commit='bf80df5',period='2026-11-01 / 2026-12-01 UTC',profile='profit_2h',
        historical_gate_bypassed_for_research=True,leverage=5,max_positions=4,total_margin_cap_percent=100,
        limitations=['Research replay, not full live-service reproduction','Closed-equity drawdown only; liquidation not simulated','Last 2h entries excluded for complete outcome','Fixed 12-contract universe; no historical order books'],scenarios=scenarios)
    (out/'november-1000.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
if __name__=='__main__':
    if sys.argv[1]=='result':result()
    else:
        fn=fetch if sys.argv[1]=='fetch' else replay
        with ThreadPoolExecutor(max_workers=4 if sys.argv[1]=='fetch' else 3) as pool:list(pool.map(fn,sys.argv[2:] or audit.SYMBOLS))
