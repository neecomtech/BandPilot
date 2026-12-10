import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_preflight import FakeClient
from bandpilot.runtime import Runtime
from bandpilot.engine import D
from bandpilot.user_stream import UserStream,subscription,ENDPOINT
from bandpilot.testnet import UnknownOutcome
from bandpilot.rate import Deferred

class EventClient(FakeClient):
    def __init__(self):super().__init__();self.records={};self.fail_query=False;self.query_count=0
    def query(self,symbol,cid):
        self.query_count+=1
        if self.fail_query:raise UnknownOutcome('Fixture interruption')
        return self.records[cid][0]
    def trades(self,symbol,oid):return next(f for o,f in self.records.values() if o['orderId']==oid)

class Socket:
    def __init__(self):self.queue=[];self.sent=[];self.closed=False;self.active=True
    def settimeout(self,t):pass
    def send(self,raw):
        data=json.loads(raw);self.sent.append(data)
        result={'subscriptionId':0} if data['method']=='userDataStream.subscribe.signature' else ([{'subscriptionId':0}] if self.active else [])
        self.queue.append(dict(id=data['id'],status=200,result=result))
    def recv(self):
        if not self.queue:raise TimeoutError()
        return json.dumps(self.queue.pop(0))
    def close(self):self.closed=True

class StreamTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.client=EventClient()
        self.runtime=Runtime(self.temp.name,client=self.client,orders=True)
        self.runtime.bootstrap();self.stream=self.runtime.user_stream
    def tearDown(self):self.runtime.close();self.client.rate.db.close();self.temp.cleanup()

    def ack(self,sid=0):
        self.stream.request='fixture-subscribe'
        self.stream.handle(dict(id='fixture-subscribe',status=200,result=dict(subscriptionId=sid)))

    def pending_fill(self):
        self.runtime.store.update(lambda e:(e.x['user_stream'].update(connected=True,ready=True,recovering=False),e.buy(self.client.time,'100',0)))
        intent=self.runtime.store.load().outstanding()[0]
        cid=self.runtime.journal.client_id(intent['cycle'],str(intent['sequence']))
        params=dict(intent['params'],newClientOrderId=cid)
        self.runtime.journal.db.execute('INSERT INTO intents VALUES (?,?,?,NULL)',(cid,json.dumps(params),'UNKNOWN'))
        order=dict(symbol='BTCUSDT',clientOrderId=cid,side='BUY',orderId=1,status='FILLED',executedQty='.5',updateTime=self.client.time)
        trade=dict(symbol='BTCUSDT',orderId=1,id=10,qty='.5',price='100',quoteQty='50',commission='.05',commissionAsset='USDT',isBuyer=True,time=self.client.time)
        self.client.records[cid]=(order,[trade]);self.client.balances[0]['free']='3.5';self.client.balances[1]['free']='9949.95'
        return cid

    def event(self,cid,sid=0,t=None):
        return dict(subscriptionId=sid,event=dict(e='executionReport',E=self.client.time if t is None else t,s='BTCUSDT',c=cid,C='',I=2,t=10,z='99',X='FILLED'))

    def test_hmac_signature_and_fixed_endpoint_no_secret_persistence(self):
        frame=subscription(self.client,'test')
        p=frame['params'];payload='&'.join(f'{k}={p[k]}' for k in sorted(p) if k!='signature')
        self.assertEqual(p['signature'],hmac.new(self.client.secret.encode(),payload.encode(),hashlib.sha256).hexdigest())
        socket=Socket();seen=[]
        self.stream.factory=lambda url,**options:(seen.append(url) or socket)
        self.stream.service()
        self.assertEqual(seen,[ENDPOINT]);self.assertTrue(self.stream.state()['ready'])
        raw=json.dumps(self.runtime.store.load().x['user_stream'])
        self.assertNotIn('signature',raw);self.assertNotIn('apiKey',raw)

    def test_subscription_id_zero_and_rest_recovery_applies_missed_fill_once(self):
        cid=self.pending_fill();self.stream.disconnect(backoff=False);self.ack()
        self.stream.handle(self.event(cid));self.assertTrue(self.stream.recover())
        e=self.runtime.store.load();self.assertEqual(D(e.s['cycle']['qty']),D('.5'))
        self.assertEqual(D(e.s['fees']),D('.05'))
        self.assertFalse(self.stream.handle(self.event(cid)))
        self.stream.disconnect(backoff=False);self.ack(1);self.assertTrue(self.stream.recover())
        self.assertFalse(self.stream.handle(self.event(cid,sid=1)))
        self.assertEqual(len(self.runtime.store.load().s['trades']),1)
        self.assertEqual(D(self.runtime.store.load().s['cycle']['qty']),D('.5'))  # Event z=99 never sizes inventory.

    def test_restart_restores_dirty_recovery_and_trade_deduplication(self):
        cid=self.pending_fill();self.runtime.close()
        self.runtime=Runtime(self.temp.name,client=self.client,orders=True);self.stream=self.runtime.user_stream
        self.runtime.bootstrap();self.ack();self.assertTrue(self.stream.recover())
        self.assertEqual(len(self.runtime.store.load().s['trades']),1)
        self.stream.handle(self.event(cid));self.stream.recover()
        self.assertEqual(len(self.runtime.store.load().s['trades']),1)

    def test_unknown_outcome_keeps_recovery_blocked_until_rest_succeeds(self):
        self.pending_fill();self.ack();self.client.fail_query=True
        self.assertFalse(self.stream.recover());self.assertTrue(self.stream.state()['recovering'])
        self.assertIsNone(self.runtime.store.load().s['cycle'])
        self.client.fail_query=False;self.assertTrue(self.stream.recover())
        self.assertEqual(D(self.runtime.store.load().s['cycle']['qty']),D('.5'))

    def test_outage_blocks_buys_but_rest_verified_risk_exit_can_queue(self):
        self.pending_fill();self.ack();self.assertTrue(self.stream.recover())
        self.stream.disconnect(backoff=False);self.assertTrue(self.stream.recover())
        self.assertEqual(self.stream.state()['state'],'rest_fallback')
        count=len(self.runtime.store.load().x['orders'])
        self.runtime.store.update(lambda e:e.buy(self.client.time,'97',1))
        self.assertEqual(len(self.runtime.store.load().x['orders']),count)
        self.runtime.store.update(lambda e:e.on_quote(self.client.time+1,'70','70',self.client.time+1))
        self.assertEqual(self.runtime.store.load().x['exit']['reason'],'loss')
        self.assertEqual(self.runtime.store.load().outstanding()[0]['side'],'SELL')

    def test_balance_conflict_and_external_event_halt_without_importing_inventory(self):
        self.ack();self.stream.handle(dict(subscriptionId=0,event=dict(e='balanceUpdate',E=self.client.time,a='BTC',d='1000000')))
        self.client.balances[0]['free']='4'
        self.assertFalse(self.stream.recover())
        self.assertTrue(self.runtime.store.load().x['account_epoch']['halted'])
        self.assertIsNone(self.runtime.store.load().s['cycle'])

    def test_termination_wrong_subscription_and_subscription_heartbeat(self):
        socket=Socket();self.stream.factory=lambda *a,**k:socket;self.stream.service()
        self.assertTrue(self.stream.state()['connected'])
        self.client.time+=31000;self.stream.service();socket.active=False
        # Replace queued heartbeat with the exchange reporting no subscription.
        socket.queue=[dict(id=self.stream.heartbeat,status=200,result=[])]
        self.stream.service();self.assertFalse(self.stream.state()['connected'])
        self.ack();self.stream.handle(dict(subscriptionId=0,event=dict(e='eventStreamTerminated',E=self.client.time)))
        self.assertFalse(self.stream.state()['connected'])
        self.ack();self.stream.handle(dict(subscriptionId=9,event=dict(e='outboundAccountPosition',E=self.client.time,B=[])))
        self.assertFalse(self.stream.state()['connected'])

    def test_missing_credentials_never_opens_authenticated_socket(self):
        self.client.key=self.client.secret=''
        other=UserStream(self.runtime,factory=lambda *a,**k:self.fail('Network must not be attempted'))
        other.service();self.assertEqual(other.state()['state'],'credentials_missing')

    def test_library_errors_are_sanitized(self):
        socket=Socket();self.stream.ws=socket
        with patch.object(socket,'recv',side_effect=RuntimeError('PRIVATE-FRAME apiKey=SECRET')):
            self.stream.service()
        self.assertNotIn('PRIVATE-FRAME',json.dumps(self.stream.state()))
        self.assertNotIn('SECRET',json.dumps(self.stream.state()))

    def test_out_of_order_events_do_not_regress_inventory_or_event_watermark(self):
        cid=self.pending_fill();self.ack();self.stream.handle(self.event(cid));self.stream.recover()
        self.assertTrue(self.stream.handle(self.event(cid,t=self.client.time-1000)))
        self.assertTrue(self.stream.recover())
        self.assertEqual(self.stream.state()['last_event_at'],self.client.time)
        self.assertEqual(len(self.runtime.store.load().s['trades']),1)

    def test_null_and_unmatched_response_ids_cannot_authenticate(self):
        self.assertFalse(self.stream.handle(dict(id=None,status=200,result=dict(subscriptionId=0))))
        self.assertFalse(self.stream.handle(dict(id='unmatched',status=200,result=dict(subscriptionId=0))))
        self.assertIsNone(self.stream.sid)

    def test_websocket_retry_after_is_a_server_timestamp_and_is_persisted(self):
        self.stream.request='rate-test';until=self.client.time+120000
        self.stream.handle(dict(id='rate-test',status=429,error=dict(data=dict(retryAfter=until))))
        self.assertGreaterEqual(self.stream.state()['retry_at'],until)
        with self.assertRaises(Deferred):self.client.rate.acquire(1,priority=True)

    def test_closed_cycle_late_fill_is_blocked_instead_of_imported_into_new_cycle(self):
        cid=self.pending_fill();self.ack();self.assertTrue(self.stream.recover())
        store=self.runtime.store
        # Simulate an already closed ledger, then a contradictory exchange history update.
        def closed(e):
            e.s['cycles'].append(e.s['cycle']);e.s['cycle']=None;e.x['cycle_id']=None
        store.update(closed)
        order,fills=self.client.records[cid]
        order['executedQty']='.6'
        fills.append(dict(fills[0],id=11,qty='.1',quoteQty='10',commission='.01'))
        self.stream.handle(self.event(cid,t=self.client.time+1))
        self.assertFalse(self.stream.recover())
        self.assertIsNone(store.load().s['cycle'])
        self.assertIn('different cycle',store.load().x['blocker'])

if __name__=='__main__':unittest.main()
