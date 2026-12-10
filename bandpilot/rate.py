"""Persistent conservative request budget; callers schedule retries, never mutations."""
import json
import sqlite3
import time

class Deferred(RuntimeError):
    def __init__(self, retry_at, reason='Request backoff active'):
        self.retry_at=retry_at
        super().__init__(reason)

class RateGate:
    def __init__(self, path=':memory:', clock=None):
        self.clock=clock or (lambda:int(time.time()*1000))
        self.db=sqlite3.connect(path,isolation_level=None)
        self.db.execute('CREATE TABLE IF NOT EXISTS transport_budget (id INTEGER PRIMARY KEY, payload TEXT)')
        self.db.execute('INSERT OR IGNORE INTO transport_budget VALUES (1,?)',
                        (json.dumps(dict(window=0,used=0,limit=600,until=0,failures=0)),))

    def update(self, action):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            s=json.loads(self.db.execute('SELECT payload FROM transport_budget WHERE id=1').fetchone()[0])
            result=action(s)
            self.db.execute('UPDATE transport_budget SET payload=? WHERE id=1',(json.dumps(s),))
            self.db.execute('COMMIT');return result
        except BaseException:
            self.db.execute('ROLLBACK');raise

    def acquire(self, weight, priority=False):
        now=self.clock()
        def reserve(s):
            if now<s['until']:return s['until']
            minute=now//60000
            if minute!=s['window']:s.update(window=minute,used=0)
            budget=s['limit'] if priority else max(1,s['limit']*3//4)
            if s['used']+weight>budget:return (minute+1)*60000+250
            s['used']+=weight
        until=self.update(reserve)
        if until is not None:raise Deferred(until)

    def observe(self, headers, status=200):
        h={k.lower():v for k,v in headers.items()};now=self.clock()
        def record(s):
            minute=now//60000
            if s['window']!=minute:s.update(window=minute,used=0)
            s['used']=max(s['used'],int(h.get('x-mbx-used-weight-1m',0)))
            if status in (418,429) or status>=500:
                s['failures']+=1
                fallback=min(60000,1000*2**min(s['failures'],6))
                if status==418:fallback=max(fallback,300000)
                try:delay=int(float(h['retry-after'])*1000)
                except (KeyError,ValueError):delay=fallback
                s['until']=max(s['until'],now+max(1000,delay))
            elif status<400:s['failures']=0
        self.update(record)

    def configure(self, limits):
        minute=[int(l['limit']) for l in limits if l['rateLimitType']=='REQUEST_WEIGHT' and l['interval']=='MINUTE' and l['intervalNum']==1]
        if minute:self.update(lambda s:s.update(limit=max(1,min(3000,min(minute)//2))))
