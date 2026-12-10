"""Render the existing, reproducible historical report as Markdown."""
import json
from pathlib import Path

def main():
    runs=json.loads(Path('data/historical-report.json').read_text())['runs']
    def default(r):
        c=r['settings']
        return c['entry']=='recovery' and c['exit']=='reentry'
    def pct(v):return f'{float(v)*100:.2f}%'
    lines=['# Historical results — 2026-12-10','',
    'Simulated orders only. BTCUSDT, Binance public REST 1H OHLC, calendar 2024 UTC; 8,784 contiguous hours, zero gaps. Source and SHA256 in data/BTCUSDT-2024-1h.meta.json. Q4 reserved as holdout before downloading/comparing. No parameters were fitted.', '',
    'Each quarter starts flat with 600 USDT, six fee-inclusive tranches, 12% deployed-cost loss threshold, 1 USDT minimum profit. First 80 hours warm up 4H indicators. Assumed historical tick 0.01, quantity step 0.00001, minimum notional 5 USDT; account-specific historical filters unverified. Cycle budgets do not compound. Base costs are 0.1% fees plus 0.1% adverse slippage per side.', '',
    '| Period | Cycles | Return | Max MTM drawdown | Fees USDT | All six buys | Committed hours | Buy & hold |',
    '|---|---:|---:|---:|---:|---:|---:|---:|']
    base=[r for r in runs if default(r) and r['settings']['fee']=='0.001' and r['settings']['intrabar']=='loss_first']
    for r in base:
        lines.append(f"| {r['period']} | {r['completed_cycles']} | {pct(r['net_return'])} | {pct(r['max_mark_to_market_drawdown'])} | {float(r['fees']):.3f} | {r['all_six_buys']} | {r['committed_hours']} | {pct(r['buy_hold_return'])} |")
    lines+=['','Q1 and Q4 were rising, Q2 falling, Q3 roughly sideways, classified retrospectively by buy-and-hold return. Q3 is negative; the bot substantially underperforms buy-and-hold in the rising holdout. Buy-and-hold is fully invested from the first open and valued net of costs at the last close; the bot waits and enters in fractions. Exposure differs, so no risk-adjusted superiority is established.', '',
    '| Period | Entry / exit | Return at base costs |','|---|---|---:|']
    for r in runs:
        c=r['settings']
        if c['fee']=='0.001' and c['intrabar']=='loss_first':
            lines.append(f"| {r['period']} | {c['entry']} / {c['exit']} | {pct(r['net_return'])} |")
    lines+=['','Immediate entry buys after the completed below-band 4H candle. Touch exit sells after the completed 1H touch candle, at the next open; it has no intrabar knowledge.', '',
    '| Period | 0.05% fee + 0.05% slippage | 0.1% + 0.1% | 0.3% + 0.3% | Adds-before-loss at base costs |',
    '|---|---:|---:|---:|---:|']
    for period in dict.fromkeys(r['period'] for r in runs):
        xs=[r for r in runs if r['period']==period and default(r)]
        lines.append('| '+period+' | '+' | '.join(pct(r['net_return']) for r in xs)+' |')
    lines+=['','Default path: open-price loss first, pending executable open exit next, then intrabar loss before adds. The alternative allows adds before the low and then checks loss; it is a sensitivity scenario, not operational policy or a guaranteed bound. Q3 shows worse losses after additional buys. OHLC cannot establish true path or liquidity; finer data and actual fills can differ.', '',
    '| Period | Longest closed cycle hours | Open base | Open net liquidation USDT | Residual mark USDT | Ending equity USDT |',
    '|---|---:|---:|---:|---:|---:|']
    for r in base:
        q=(r['open_position'] or {}).get('qty','0')
        lines.append(f"| {r['period']} | {max(r['cycle_hours'],default=0):g} | {q} | {float(r['open_position_net_liquidation_value']):.3f} | {float(r['residual_marked_value']):.3f} | {float(r['ending_equity']):.3f} |")
    lines+=['','Full settings, source timestamps, cycle durations, fees, open cost basis, residuals and events are in data/historical-report.json: 48 runs (three variants × four quarters × three costs, plus one alternative path each). Synthetic runs are separate in data/backtest.json. Actual account filters, commissions, latency, partial-fill liquidity and an intrabar touch variant remain unverified.']
    Path('docs/RESULTS.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')

if __name__=='__main__':main()
