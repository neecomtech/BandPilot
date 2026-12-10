"""Synthetic OHLC fixture, explicitly not Binance historical data."""
import math
from .engine import HOUR

def generate(count=960):
    previous = 100.0
    for i in range(count):
        phase = i % 160
        # Long quiet baseline, shock, recovery, upper touch and retracement.
        p = 100 + math.sin(i*.3)*.2
        if 80 <= phase < 88: p = 100-(phase-79)*1.2
        elif 88 <= phase < 104: p = 90+(phase-88)*.7
        elif 104 <= phase < 120: p = 101+(phase-104)*.65
        elif 120 <= phase < 136: p = 111-(phase-120)*.8
        yield dict(time=1704067200000+i*HOUR, open=f'{previous:.6f}', high=f'{max(previous,p)+.3:.6f}', low=f'{min(previous,p)-.3:.6f}', close=f'{p:.6f}')
        previous = p
