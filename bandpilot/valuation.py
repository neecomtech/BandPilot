"""Historical third-asset commission valuation, never using a future candle."""
from .engine import D
from .preflight import PreflightBlocked
from .testnet import ExchangeRejected

class TradeValuator:
    def __init__(self,client):self.client=client

    def __call__(self,fill,base,quote):
        asset=fill['commissionAsset'];t=int(fill['time']);start=(t//1000-1)*1000
        if asset in (base,quote) or D(fill['commission'])==0:return {},None
        for symbol,inverse in ((asset+quote,False),(quote+asset,True)):
            try:rows=self.client.klines(symbol,'1s',start,start+999)
            except ExchangeRejected as exc:
                if exc.code==-1121:continue
                raise
            if len(rows)!=1 or int(rows[0][0])!=start or int(rows[0][6])!=start+999 or start+999>=t:
                raise PreflightBlocked('Contemporaneous commission conversion candle unavailable')
            value=D(rows[0][4])
            if not value.is_finite() or value<=0:raise PreflightBlocked('Invalid commission conversion')
            price=D(1)/value if inverse else value
            return {asset:str(price)},dict(symbol=symbol,close_time=start+999,price=str(price),source='Testnet completed prior 1s candle')
        raise PreflightBlocked('No Testnet conversion pair for commission asset')
