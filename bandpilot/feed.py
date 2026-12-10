"""UTC Testnet data continuity. WebSocket delivery never substitutes for backfill."""
import json
from .engine import D,HOUR

class Feed:
    def __init__(self,store,client):
        if store.mode not in ('paper-market','testnet','testnet-simulation'):raise ValueError('Market driver requires an isolated Testnet database')
        if store.mode=='testnet-simulation' and not getattr(client,'simulation',False):raise ValueError('Simulation feed requires a simulated client')
        self.store,self.client=store,client

    def invalidate(self,reason):
        def mark(e):
            feed=e.x.setdefault('feed',{})
            feed.update(ready=False,connected=False,reason=reason)
            e.x.update(market_ready=False,candle_ready=False)
            if e.s['pending']=='entry':e.s['pending']=None
        self.store.update(mark)

    @staticmethod
    def bar(row,interval=HOUR):
        t=int(row[0])
        if t%interval or int(row[6])!=t+interval-1:raise ValueError('Invalid exchange candle boundary')
        return dict(time=t,open=str(row[1]),high=str(row[2]),low=str(row[3]),close=str(row[4]))

    def backfill(self):
        self.invalidate('REST backfill / native 4H verification in progress')
        now=self.client.now();e=self.store.load();symbol=e.c.pair
        end=now//HOUR*HOUR
        start=e.s['cursor']+HOUR if e.s['cursor'] is not None else ((end-84*HOUR)//(4*HOUR))*(4*HOUR)
        bars=[];cursor=start
        while cursor<end:
            rows=self.client.klines(symbol,'1h',cursor,end-1)
            if not rows:raise ValueError('Testnet hourly history incomplete; wait for post-reset warmup or recover gaps')
            for row in rows:
                b=self.bar(row)
                if b['time']!=cursor or b['time']+HOUR>end:raise ValueError('Gap, duplicate, or incomplete REST candle')
                bars.append(b);cursor+=HOUR
            if len(bars)>100000:raise ValueError('Backfill limit reached; staged recovery required')
        # Validate before committing; partial data may never enable trading.
        for b in bars:self.store.update(lambda engine,b=b:engine.on_candle(b,now,historical=True))
        self.verify_four(now)
        def complete(engine):
            if len(engine.s['fours'])<20:raise ValueError('Fewer than twenty completed 4H candles')
            engine.x.setdefault('feed',{}).update(ready=True,reason=None,backfill_at=now,
                latest_closed=engine.s['cursor'],source='Binance public market data / simulated account' if self.store.mode=='paper-market' else 'Simulated Testnet REST' if self.store.mode=='testnet-simulation' else 'Binance Spot Testnet REST')
            engine.x.update(candle_ready=True,market_ready=False)
        self.store.update(complete)
        return len(bars)

    def verify_four(self,now,extra=None):
        e=self.store.load();start=now//(4*HOUR)*(4*HOUR)-4*HOUR
        rows=self.client.klines(e.c.pair,'4h',start,start+4*HOUR-1)
        if len(rows)!=1:raise ValueError('Native 4H history missing')
        native=self.bar(rows[0],4*HOUR)
        group=[b for b in e.s['series'] if start<=b['time']<start+4*HOUR]
        if extra is not None and start<=extra['time']<start+4*HOUR and all(b['time']!=extra['time'] for b in group):
            group.append(extra)
        if len(group)!=4 or [b['time'] for b in group]!=[start+i*HOUR for i in range(4)]:
            raise ValueError('Cannot verify native 4H candle against hourly history')
        expected=dict(open=D(group[0]['open']),high=max(D(b['high']) for b in group),
                      low=min(D(b['low']) for b in group),close=D(group[-1]['close']))
        if native['time']!=start or any(D(native[k])!=v for k,v in expected.items()):
            raise ValueError('Native 4H / aggregated 1H mismatch')
        self.store.update(lambda engine:engine.x.setdefault('feed',{}).update(verified_four=start))

    def handle(self,message):
        data=json.loads(message) if isinstance(message,(str,bytes)) else message
        data=data.get('data',data)
        now=self.client.now();e=self.store.load()
        if data.get('e')=='serverShutdown':
            self.invalidate('Exchange stream shutdown');raise ConnectionError('Reconnect and backfill required')
        if data.get('s')!=e.c.pair:raise ValueError('Unexpected stream symbol')
        event=data.get('e')
        source='Binance public market data / simulated account' if self.store.mode=='paper-market' else 'Simulated Testnet REST + WebSocket' if self.store.mode=='testnet-simulation' else 'Binance Spot Testnet REST + WebSocket'
        self.store.update(lambda engine:engine.x.setdefault('feed',{}).update(connected=True,stream_event_at=now,source=source))
        if event=='kline':
            k=data['k']
            if k['x'] is not True:return False
            interval=k['i']
            if interval not in ('1h','4h'):raise ValueError('Unexpected candle interval')
            row=[k['t'],k['o'],k['h'],k['l'],k['c'],'0',k['T']]
            b=self.bar(row,HOUR if interval=='1h' else 4*HOUR)
            if b['time']+(HOUR if interval=='1h' else 4*HOUR)>now:raise ValueError('Stream marked an incomplete candle closed')
            if interval=='4h':
                # 1H/4H stream delivery order is unspecified; REST verifies both after the boundary.
                self.store.update(lambda engine:engine.x.setdefault('feed',{}).update(four_check_due=True))
                return True
            if e.s['cursor'] is not None and b['time']>e.s['cursor']+HOUR:
                self.invalidate('WebSocket hourly gap');self.backfill();return False
            if e.s['cursor'] is not None and b['time']<=e.s['cursor']:return False
            if not e.x.get('feed',{}).get('ready'):return False
            if (b['time']+HOUR)%(4*HOUR)==0:self.verify_four(now,extra=b)
            self.store.update(lambda engine:engine.on_candle(b,now))
            return True
        if event=='24hrTicker':
            if not e.x.get('feed',{}).get('ready'):return False
            # Unlike bookTicker, this stream supplies an exchange event timestamp E.
            return self.store.update(lambda engine:engine.on_quote(int(data['E']),data['b'],data['a'],now))
        return False

    def stream_url(self):
        symbol=self.store.load().c.pair.lower()
        return ('wss://data-stream.binance.vision/stream?streams=' if self.store.mode=='paper-market' else 'wss://stream.testnet.binance.vision/stream?streams=')+ '/'.join(symbol+s for s in ('@kline_1h','@kline_4h','@ticker'))
