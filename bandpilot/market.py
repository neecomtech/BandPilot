"""Public-data download only; no credentials or orders."""
import json
import time
import urllib.request
import urllib.parse
import hashlib
from pathlib import Path
from .engine import HOUR

BASE='https://data-api.binance.vision/api/v3/klines'

def download(symbol,start,end,path):
    rows=[]; cursor=start
    while cursor<end:
        query=urllib.parse.urlencode(dict(symbol=symbol,interval='1h',startTime=cursor,endTime=end-1,limit=1000))
        with urllib.request.urlopen(BASE+'?'+query,timeout=30) as response:
            batch=json.load(response)
        if not batch: raise ValueError(f'Missing history at {cursor}')
        for r in batch:
            t=int(r[0])
            if t!=cursor or int(r[6])!=t+HOUR-1:
                raise ValueError(f'Gap or invalid close boundary at {cursor}')
            rows.append(dict(time=t,open=r[1],high=r[2],low=r[3],close=r[4]))
            cursor=t+HOUR
        time.sleep(.15)
    payload=json.dumps(rows,separators=(',',':'))
    p=Path(path);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(payload)
    metadata=dict(symbol=symbol,source=BASE,start=start,end=end,count=len(rows),gaps=0,
                  retrieved_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),sha256=hashlib.sha256(payload.encode()).hexdigest())
    p.with_suffix('.meta.json').write_text(json.dumps(metadata,indent=2))
    return rows,metadata
