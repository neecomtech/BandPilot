"""Signed Testnet user stream. Events are hints; journal/REST remain accounting authority."""
import hashlib
import hmac
import json
from uuid import uuid4
from .rate import Deferred

ENDPOINT='wss://ws-api.testnet.binance.vision/ws-api/v3'

def subscription(client,request_id):
    if not client.key or not client.secret:raise ValueError('Testnet credentials unavailable')
    params=dict(apiKey=client.key,recvWindow=5000,timestamp=client.now())
    payload='&'.join(f'{k}={params[k]}' for k in sorted(params))
    params['signature']=hmac.new(client.secret.encode(),payload.encode(),hashlib.sha256).hexdigest()
    return dict(id=request_id,method='userDataStream.subscribe.signature',params=params)

class UserStream:
    def __init__(self,runtime,factory=None):
        self.runtime=runtime;self.store=runtime.store;self.client=runtime.client
        self.factory=factory;self.ws=None;self.sid=None;self.request=None;self.heartbeat=None
        self.opened=0;self.failures=0;self.last_check=0;self.last_recovery=0
        required=bool(self.client.key and self.client.secret)
        def initialize(e):
            s=e.x.setdefault('user_stream',dict(seen=[],dirty=0,targets=[]))
            s.update(required=required,connected=False,ready=False,recovering=required,
                     state='disconnected' if required else 'credentials_missing',
                     reason='REST recovery required' if required else 'Credentials unavailable; public monitoring continues',retry_at=0)
            s['dirty']+=1
        self.store.update(initialize)

    def state(self):return self.store.load().x['user_stream']

    def update(self,**values):self.store.update(lambda e:e.x['user_stream'].update(values))

    def disconnect(self,reason='Authenticated stream disconnected',backoff=True):
        if self.ws is not None:
            try:self.ws.close()
            except Exception:pass
        self.ws=None;self.sid=None;self.request=None;self.heartbeat=None
        s=self.state()
        if not s['required']:return
        self.failures+=1
        wait=min(30000,1000*2**min(self.failures,5)) if backoff else 0
        self.update(connected=False,ready=False,recovering=True,state='recovering',reason=reason,
                    retry_at=self.client.clock()+wait)

    def connect(self):
        if not self.state()['required']:return False
        if self.client.clock()<self.state().get('retry_at',0):return False
        if self.factory is None:
            import websocket
            factory=websocket.create_connection
        else:factory=self.factory
        self.client.rate.acquire(4,priority=True)  # Connection + signature subscription.
        try:
            self.ws=factory(ENDPOINT,timeout=3)
            self.ws.settimeout(.05)
            self.request='bp-sub-'+uuid4().hex
            self.ws.send(json.dumps(subscription(self.client,self.request)))
            self.opened=self.client.clock();self.last_check=self.opened
            self.update(connected=False,ready=False,recovering=True,state='subscribing',reason='Awaiting authenticated subscription')
            return True
        except Exception:
            self.disconnect('Authenticated connection failed')
            return False

    def handle(self,message):
        data=json.loads(message) if isinstance(message,(str,bytes)) else message
        if not isinstance(data,dict):raise ValueError('Invalid authenticated frame')
        now=self.client.now()
        if 'id' in data:
            rid=data['id']
            if rid is None or rid not in (self.request,self.heartbeat):return False
            status=data.get('status')
            counts=[int(l['count']) for l in data.get('rateLimits',[]) if l.get('rateLimitType')=='REQUEST_WEIGHT' and l.get('interval')=='MINUTE' and l.get('intervalNum')==1]
            self.client.rate.observe({'X-MBX-USED-WEIGHT-1M':str(max(counts))} if counts else {},status if type(status) is int else 400)
            if status!=200:
                retry=data.get('error',{}).get('data',{}).get('retryAfter',data.get('retryAfter'))
                until=None
                if type(retry) is int and retry>now:
                    until=self.client.clock()+retry-now
                    self.client.rate.update(lambda s:s.update(until=max(s['until'],until)))
                self.disconnect('Authenticated subscription or heartbeat rejected')
                if until:self.update(retry_at=max(self.state()['retry_at'],until))
                return False
            if rid==self.request:
                sid=data.get('result',{}).get('subscriptionId')
                if type(sid) is not int or sid<0:raise ValueError('Invalid subscription acknowledgement')
                self.sid=sid;self.request=None;self.failures=0
                self.update(connected=True,ready=False,recovering=True,state='recovering',reason='Subscribed; reconciling REST state',last_message_at=now)
                return True
            subscriptions=data.get('result')
            if not isinstance(subscriptions,list) or not any(x.get('subscriptionId')==self.sid for x in subscriptions):
                self.disconnect('Authenticated subscription no longer active');return False
            self.heartbeat=None;self.update(last_message_at=now)
            return True
        if data.get('e')=='serverShutdown':
            self.disconnect('Authenticated stream shutdown');return False
        if self.sid is None:
            # No event can authenticate an account before its subscription acknowledgement.
            return False
        if data.get('subscriptionId')!=self.sid:
            self.disconnect('Unexpected authenticated subscription identity');return False
        event=data.get('event')
        if not isinstance(event,dict):raise ValueError('Invalid authenticated event envelope')
        kind=event.get('e')
        if kind in ('eventStreamTerminated','listenKeyExpired'):
            self.disconnect('Authenticated subscription ended');return False
        if kind not in ('executionReport','outboundAccountPosition','balanceUpdate','externalLockUpdate','listStatus'):
            self.disconnect('Unknown authenticated event; REST recovery required');return False
        t=int(event['E'])
        if t>now+1000:raise ValueError('Authenticated event timestamp is in the future')
        # Persist only a digest and reconciliation hints, never balances or raw authenticated messages.
        digest=hashlib.sha256(json.dumps(event,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        def hint(e):
            s=e.x['user_stream']
            if digest in s['seen']:return False
            if kind=='executionReport':
                candidates={event.get('c'),event.get('C')}
                found=False
                for o in e.x['orders']:
                    cid=self.runtime.journal.client_id(o['cycle'],str(o['sequence']))
                    if cid in candidates and event.get('s')==e.c.pair:
                        s['targets']=list(set(s['targets'])|{o['sequence']});found=True;break
                if not found:s['external_event']=True
            s['seen']=(s['seen']+[digest])[-256:]
            s.update(dirty=s['dirty']+1,ready=False,recovering=True,state='recovering',
                     reason='Account event pending REST reconciliation',last_event_at=max(s.get('last_event_at',0),t),last_message_at=now)
            return True
        return self.store.update(hint)

    def recover(self):
        previous=getattr(self.client,'priority',False)
        self.client.priority=True
        try:return self._recover()
        finally:self.client.priority=previous

    def _recover(self):
        s=self.state()
        if not s['required'] or not s['recovering']:return False
        if self.client.clock()<(self.store.load().x.get('retry_at') or 0):return False
        e=self.store.load();targets=set(s['targets'])
        for o in e.x['orders']:
            if o in e.outstanding() or o['cycle']==e.x['cycle_id']:targets.add(o['sequence'])
        dispatcher=self.runtime.dispatcher
        if dispatcher is None:return False
        for seq in sorted(targets):
            if not dispatcher.reconcile_order(seq):
                return False  # Never compare balances before an uncertain accepted fill is recovered.
        if not self.runtime.refresh():return False
        now=self.client.now()
        def finish(engine):
            current=engine.x['user_stream']
            if current['dirty']!=s['dirty']:return False
            current.update(ready=True,recovering=False,targets=[],external_event=False,reconciled_at=now,
                           state='healthy' if current['connected'] else 'rest_fallback',
                           reason=None if current['connected'] else 'Authenticated stream offline; REST verified, new buys blocked')
            return True
        result=self.store.update(finish);self.last_recovery=self.client.clock()
        return result

    def service(self):
        """Called only by the worker loop, on the SQLite owner thread."""
        if not self.state()['required']:return
        try:
            if self.ws is None:self.connect()
            if self.ws is not None:
                if self.factory is None:
                    import websocket
                    timeout_error=websocket.WebSocketTimeoutException
                else:timeout_error=TimeoutError
                drained=False
                for _ in range(100):
                    try:message=self.ws.recv()
                    except (timeout_error,TimeoutError):drained=True;break
                    if not message:raise ConnectionError('Authenticated socket closed')
                    self.handle(message)
                    if self.ws is None:break
                if not drained and self.ws is not None:
                    self.update(ready=False,recovering=True,state='recovering',reason='Draining authenticated event backlog')
                    return
                age=self.client.clock()-self.opened
                if age>23*3600000:self.disconnect('Scheduled authenticated stream rotation')
                elif self.request and age>5000:self.disconnect('Authenticated subscription acknowledgement timed out')
                elif self.heartbeat and self.client.clock()-self.last_check>10000:self.disconnect('Authenticated heartbeat timed out')
                elif self.sid is not None and not self.heartbeat and self.client.clock()-self.last_check>30000:
                    self.client.rate.acquire(2,priority=True)
                    self.heartbeat='bp-health-'+uuid4().hex;self.last_check=self.client.clock()
                    self.ws.send(json.dumps(dict(id=self.heartbeat,method='session.subscriptions')))
            if self.state()['recovering'] and (self.client.clock()-self.last_recovery>=1000):
                self.last_recovery=self.client.clock();self.recover()
        except Deferred as exc:self.update(ready=False,recovering=True,state='recovering',reason='Authenticated recovery request backoff',retry_at=exc.retry_at)
        except Exception:
            # Do not persist a library exception that could contain a signed frame or account payload.
            self.disconnect('Authenticated stream interrupted; REST recovery required')
