import argparse
import json
import time
import csv
from pathlib import Path
from dataclasses import replace
from .engine import Engine, Config, D, HOUR
from .fixture import generate
from .store import Store

def report(bars, c, source='synthetic engineering fixture'):
    e = Engine(c)
    e.s['running'] = True
    peak = D(c.budget)
    dd = D(0)
    exposure = 0
    for b in bars:
        e.step(b)
        cy = e.s['cycle']
        equity = D(c.budget)+D(e.s['realized'])
        if cy:
            exposure += 1
            equity += e.net(b['close'])-D(cy['cost'])
        equity += sum(D(r['qty'])*D(b['close'])-D(r['cost']) for r in e.s['residuals'])
        peak = max(peak,equity)
        dd = max(dd,(peak-equity)/peak)
    cycles = e.s['cycles']
    return dict(settings=c.__dict__, source=source, start=bars[0]['time'], end=bars[-1]['time']+HOUR,
                gaps=0, completed_cycles=len(cycles), fees=e.s['fees'], net_return=str((equity-D(c.budget))/D(c.budget)),
                max_mark_to_market_drawdown=str(dd), all_six_buys=sum(x['buys']==6 for x in cycles),
                committed_hours=exposure, cycle_hours=[(x['end']-x['start'])/HOUR for x in cycles],
                open_position=e.s['cycle'], open_position_net_liquidation_value=str(e.net(bars[-1]['close'])) if e.s['cycle'] else '0',
                residuals=e.s['residuals'], residual_marked_value=str(sum(D(r['qty'])*D(bars[-1]['close']) for r in e.s['residuals'])), ending_equity=str(equity),
                buy_hold_return=str((D(bars[-1]['close'])*(1-D(c.slippage))*(1-D(c.fee)))/(D(bars[0]['open'])*(1+D(c.slippage))*(1+D(c.fee)))-1),
                events=e.s['events'])

def backtest(output):
    bars = list(generate())
    # Holdout declared before comparison: last 320 of 960 hours, no parameter fitting.
    reports=[]
    for name, data in [('development', bars[:640]), ('holdout', bars[640:])]:
        for entry, exit in [('recovery','reentry'), ('immediate','reentry'), ('recovery','touch')]:
            for cost in ['0.0005','0.001','0.003']:
                r=report(data,Config(entry=entry,exit=exit,fee=cost,slippage=cost))
                r['period']=name
                reports.append(r)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(json.dumps(dict(warning='Synthetic only. Not evidence of market profitability. Regime-market comparison and intrabar sensitivity remain unfinished.', holdout='last 320 hours reserved before comparisons', runs=reports),indent=2))
    print(f'Wrote {len(reports)} simulated runs to {output}')

def historical():
    from .market import download
    from datetime import datetime, timezone
    def ts(date): return int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()*1000)
    path=Path('data/BTCUSDT-2024-1h.json')
    if not path.exists(): download('BTCUSDT',ts('2024-01-01'),ts('2025-01-01'),path)
    bars=json.loads(path.read_text())
    import hashlib
    metadata=json.loads(path.with_suffix('.meta.json').read_text())
    if hashlib.sha256(path.read_text().encode()).hexdigest()!=metadata['sha256']:
        raise ValueError('Historical cache checksum mismatch')
    if len(bars)!=8784 or any(bars[i]['time']!=bars[0]['time']+i*HOUR for i in range(len(bars))):
        raise ValueError('Historical cache failed continuity validation')
    reports=[]
    for name,start,end in [('Q1 development','2024-01-01','2024-04-01'),('Q2 development','2024-04-01','2024-07-01'),('Q3 development','2024-07-01','2024-10-01'),('Q4 holdout','2024-10-01','2025-01-01')]:
        data=[b for b in bars if ts(start)<=b['time']<ts(end)]
        for entry,exit in [('recovery','reentry'),('immediate','reentry'),('recovery','touch')]:
            for cost in ['0.0005','0.001','0.003']:
                r=report(data,Config(entry=entry,exit=exit,fee=cost,slippage=cost),source='Binance public REST BTCUSDT 1h; cached with SHA256')
                r['period']=name;reports.append(r)
            r=report(data,Config(entry=entry,exit=exit,intrabar='adds_first'),source='Binance public REST BTCUSDT 1h; cached with SHA256')
            r['period']=name;reports.append(r)
    Path('data/historical-report.json').write_text(json.dumps(dict(holdout='2024-10-01 through 2025-01-01 exclusive, reserved before downloading/comparing',assumptions='Loss-first hourly path; no leverage; flat at start of each quarter; first 80h warmup; buy-hold fully invested from first open; bot has varying exposure; fees and slippage same rate on each side; no parameter selection on holdout',runs=reports),indent=2))
    for r in reports:
        if r['settings']['fee']=='0.001':print(r['period'],r['settings']['entry'],r['settings']['exit'],'cycles',r['completed_cycles'],'return',round(float(r['net_return'])*100,2),'%','hold',round(float(r['buy_hold_return'])*100,2),'%')

def worker(db, interval, once):
    store=Store(db)
    bars=list(generate())
    while True:
        try:
            def tick(e):
                if not e.s['running']:
                    return
                cursor=e.s['cursor']
                b=next((b for b in bars if cursor is None or b['time']>cursor),None)
                if b:
                    e.step(b)
                else:
                    e.s['running']=False
                    e.log(cursor,'Fixture complete; final open position retained at last mark')
            store.update(tick)
            store.db.execute('INSERT OR REPLACE INTO health VALUES(1,?,NULL)',(time.time(),))
        except Exception as exc:
            store.db.execute('INSERT OR REPLACE INTO health VALUES(1,?,?)',(time.time(),str(exc)))
        if once:
            break
        time.sleep(interval)

def main():
    p=argparse.ArgumentParser(description='BandPilot paper replay and Testnet driver; live disabled')
    sub=p.add_subparsers(dest='command',required=True)
    b=sub.add_parser('backtest'); b.add_argument('--output',default='data/backtest.json')
    sub.add_parser('historical')
    d=sub.add_parser('testnet-demo'); d.add_argument('--directory',default='data/testnet-demo')
    a=sub.add_parser('testnet-acceptance',help='Bounded lifecycle acceptance; defaults to isolated simulation')
    a.add_argument('--directory');a.add_argument('--mode',choices=['simulation','testnet'],default='simulation');a.add_argument('--config')
    a.add_argument('--max-seconds',type=float,default=30);a.add_argument('--max-steps',type=int,default=100);a.add_argument('--max-requests',type=int,default=250)
    a.add_argument('--max-orders',type=int,default=6);a.add_argument('--max-quote',default='600');a.add_argument('--testnet-orders',action='store_true',help='Explicitly allow a bounded virtual manual buy/exit test on Binance Spot Testnet only')
    m=sub.add_parser('testnet-monitor');m.add_argument('--directory',default='data/testnet-monitor');m.add_argument('--pair',default='BTCUSDT');m.add_argument('--once',action='store_true');m.add_argument('--seconds',type=float)
    t=sub.add_parser('testnet-worker');t.add_argument('--directory',default='data/testnet-worker');t.add_argument('--config',required=True);t.add_argument('--orders',action='store_true',help='Enable virtual Testnet orders only after preflight');t.add_argument('--once',action='store_true');t.add_argument('--seconds',type=float)
    st=sub.add_parser('testnet-status');st.add_argument('--directory',default='data/testnet-worker')
    ctl=sub.add_parser('testnet-control');ctl.add_argument('--directory',default='data/testnet-worker');ctl.add_argument('action',choices=['pause','resume','exit','halt']);ctl.add_argument('--confirm',action='store_true')
    ep=sub.add_parser('testnet-new-epoch');ep.add_argument('--directory',required=True);ep.add_argument('--new-directory',required=True);ep.add_argument('--config',required=True);ep.add_argument('--confirm-reset',action='store_true')
    pm=sub.add_parser('paper-market');pm.add_argument('--directory',default='data/paper-market');pm.add_argument('--config');pm.add_argument('--cash',default='600');pm.add_argument('--once',action='store_true');pm.add_argument('--seconds',type=float)
    pm.add_argument('--fill-model',help='JSON file: latency_ms, interval_ms, fraction, timeout_ms; persisted per session')
    pa=sub.add_parser('paper-acceptance');pa.add_argument('--directory',default='data/paper-acceptance')
    pa.add_argument('--extended',action='store_true');pa.add_argument('--hours',type=int,default=480)
    pa.add_argument('--max-seconds',type=float,default=300,help='Extended offline scenario wall checkpoint limit (max 300)')
    soak=sub.add_parser('paper-soak',help='Hard-supervised offline continuous-paper soak; live disabled')
    soak.add_argument('--directory',default='data/paper-soak');soak.add_argument('--hours',type=int)
    soak.add_argument('--max-seconds',type=float);soak.add_argument('--max-cpu-seconds',type=float)
    soak.add_argument('--max-memory-mb',type=int);soak.add_argument('--max-disk-mb',type=int)
    soak.add_argument('--max-events',type=int);soak.add_argument('--max-orders',type=int)
    soak.add_argument('--max-history',type=int);soak.add_argument('--max-state-mb',type=int)
    soak.add_argument('--resume',action='store_true');soak.add_argument('--extend-budget',action='store_true',help='Explicitly raise cumulative ceilings; never reset consumed usage')
    integrity=sub.add_parser('paper-soak-inspect',help='Read-only frozen lineage integrity inspection')
    integrity.add_argument('--directory',required=True);integrity.add_argument('--max-artifact-mb',type=int,default=512)
    migration=sub.add_parser('paper-soak-migrate',help='Registered copy migration; original artifacts remain unchanged')
    migration.add_argument('--source',required=True);migration.add_argument('--destination',required=True)
    migration.add_argument('--max-artifact-mb',type=int,default=512)
    export=sub.add_parser('paper-soak-export',help='Export a verified portable data-only lineage bundle')
    export.add_argument('--directory',required=True);export.add_argument('--output',required=True);export.add_argument('--max-artifact-mb',type=int,default=512)
    bundle=sub.add_parser('paper-soak-verify',help='Verify a portable bundle; optionally restore to a fresh directory')
    bundle.add_argument('--archive',required=True);bundle.add_argument('--expected-sha256');bundle.add_argument('--restore-directory')
    bundle.add_argument('--max-artifact-mb',type=int,default=512)
    w=sub.add_parser('worker'); w.add_argument('--db',default='data/paper.sqlite'); w.add_argument('--interval',type=float,default=1); w.add_argument('--once',action='store_true')
    s=sub.add_parser('serve'); source=s.add_mutually_exclusive_group();source.add_argument('--db',default='data/paper.sqlite');source.add_argument('--testnet-directory');source.add_argument('--paper-directory');s.add_argument('--port',type=int,default=8080)
    args=p.parse_args()
    if args.command=='backtest': backtest(args.output)
    elif args.command=='historical': historical()
    elif args.command=='testnet-demo':
        from .simulation import demo
        demo(args.directory)
    elif args.command=='testnet-acceptance':
        from .acceptance import run_acceptance,Limits
        report,root=run_acceptance(args.directory,args.mode,Limits(args.max_seconds,args.max_steps,args.max_requests,args.max_orders,args.max_quote),args.config,args.testnet_orders)
        print(f'Acceptance {report["status"]}: {root/"REPORT.md"}')
        if report['status']!='passed':raise SystemExit(2)
    elif args.command in ('testnet-monitor','testnet-worker'):
        from .runtime import configuration,run
        c,operator=configuration(getattr(args,'config',None),getattr(args,'pair','BTCUSDT'))
        run(args.directory,c,operator,getattr(args,'orders',False),args.once,args.seconds)
    elif args.command=='testnet-status':
        from .runtime import summary
        store=Store(Path(args.directory)/'engine.sqlite',mode='testnet')
        try:print(json.dumps(summary(store),indent=2))
        finally:store.db.close()
    elif args.command=='testnet-control':
        from .runtime import control
        print(json.dumps(control(args.directory,args.action,args.confirm),indent=2))
    elif args.command=='testnet-new-epoch':
        from .runtime import new_epoch,configuration
        c,_=configuration(args.config)
        print(json.dumps(new_epoch(args.directory,args.new_directory,c,args.confirm_reset),indent=2))
    elif args.command=='paper-market':
        from .paper_market import run
        from .runtime import configuration
        c,_=configuration(args.config)
        from .paper_fills import FillModel
        model=FillModel(**json.loads(Path(args.fill_model).read_text(encoding='utf-8'))).validate() if args.fill_model else None
        run(args.directory,c,args.cash,args.once,args.seconds,model)
    elif args.command=='paper-soak-export':
        from .soak_portable import export_lineage
        print(json.dumps(export_lineage(args.directory,args.output,args.max_artifact_mb),indent=2))
    elif args.command=='paper-soak-verify':
        from .soak_portable import verify_package
        result=verify_package(args.archive,args.max_artifact_mb,args.expected_sha256,args.restore_directory)
        print(json.dumps(result,indent=2))
        if result['status']!='passed':raise SystemExit(2)
    elif args.command=='paper-soak-inspect':
        from .soak_integrity import inspect_lineage
        result=inspect_lineage(args.directory,args.max_artifact_mb)
        print(json.dumps(result,indent=2))
        if result['status']!='passed':raise SystemExit(2)
    elif args.command=='paper-soak-migrate':
        from .soak_migration import migrate_lineage
        print(json.dumps(migrate_lineage(args.source,args.destination,args.max_artifact_mb),indent=2))
    elif args.command=='paper-soak':
        from .paper_soak import run_soak,SoakLimits
        from dataclasses import asdict
        values=asdict(SoakLimits())
        if args.resume:
            import sqlite3
            target=(Path(args.directory)/'soak.sqlite').resolve()
            if not target.is_file():raise ValueError('No durable offline-soak checkpoint')
            db=sqlite3.connect(target.as_uri()+'?mode=ro',uri=True)
            try:values=json.loads(db.execute('SELECT payload FROM manifest WHERE id=1').fetchone()[0])['limits']
            finally:db.close()
        names=dict(hours='hours',seconds='max_seconds',cpu_seconds='max_cpu_seconds',memory_mb='max_memory_mb',
            disk_mb='max_disk_mb',events='max_events',orders='max_orders',history='max_history',state_mb='max_state_mb')
        for field,argument in names.items():
            value=getattr(args,argument)
            if value is not None:values[field]=value
        result=run_soak(args.directory,SoakLimits(**values),args.resume,args.extend_budget)
        print(f'Paper soak {result["status"]}: {Path(args.directory).resolve()/"REPORT.md"}')
        if result['status']!='passed':raise SystemExit(2)
    elif args.command=='paper-acceptance':
        from .paper_acceptance import run_acceptance
        if args.extended:
            from .paper_extended import run_extended
            result=run_extended(args.directory,args.hours,args.max_seconds)
        else:result=run_acceptance(args.directory)
        print(json.dumps(result,indent=2))
        if result['status']!='passed':raise SystemExit(2)
    elif args.command=='worker': worker(args.db,args.interval,args.once)
    else:
        from .server import serve
        if args.paper_directory:
            from .server import make_server
            server=make_server(port=args.port,testnet_directory=args.paper_directory,session_mode='paper-market')
            print(f'Paper market dashboard: http://127.0.0.1:{args.port}')
            try:server.serve_forever()
            finally:server.server_close()
        else:serve(args.db,args.port,args.testnet_directory)

if __name__=='__main__':
    try:main()
    except (ValueError,OSError,ArithmeticError) as exc:raise SystemExit(f'BandPilot: {exc}') from None
