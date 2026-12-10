import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from bandpilot.server import make_server
from bandpilot.store import Store

class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        store=Store(self.root/'engine.sqlite',mode='testnet')
        def seed(e):
            e.x.update(account_epoch=dict(baseline={'BTC':'PRIVATE-BASELINE'},identity='PRIVATE-IDENTITY'),
                raw_auth=dict(apiKey='PRIVATE-KEY',signature='PRIVATE-SIGNATURE'),runtime=dict(orders_enabled=False,active=False),
                user_stream=dict(required=False,state='credentials_missing',raw_message='PRIVATE-FRAME'),
                quote=dict(time=1000,bid='100',ask='100'))
        store.update(seed);store.db.close()
        self.server=make_server(port=0,testnet_directory=self.root)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.port=self.server.server_port
        _,data=self.request('GET','/api/state');self.csrf=data['csrf']

    def tearDown(self):
        self.server.shutdown();self.thread.join();self.server.server_close();self.temp.cleanup()

    def request(self,method,path,body=None,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        try:
            conn.request(method,path,json.dumps(body) if body is not None else None,headers or {})
            r=conn.getresponse();return r.status,json.loads(r.read())
        finally:conn.close()

    def action(self,data,**headers):
        return self.request('POST','/api/action',data,{'Content-Type':'application/json','X-BandPilot-CSRF':self.csrf,**headers})

    def test_private_state_not_in_browser_payload(self):
        status,data=self.request('GET','/api/state')
        self.assertEqual(status,200);encoded=json.dumps(data)
        for private in ('PRIVATE-','account_epoch','raw_auth','raw_message','fill_records','signature','apiKey'):
            self.assertNotIn(private,encoded)
        self.assertTrue(data['testnet']);self.assertFalse(data['live_enabled'])
        self.assertEqual(data['status']['user_stream']['state'],'credentials_missing')

    def test_pause_persists_and_readonly_resume_cannot_enable_orders(self):
        self.assertEqual(self.action(dict(action='pause'))[0],200)
        store=Store.existing(self.root/'engine.sqlite',mode='testnet',readonly=True)
        try:self.assertTrue(store.load().s['paused'])
        finally:store.db.close()
        self.assertEqual(self.action(dict(action='resume'))[0],400)
        for data in [dict(action='start'),dict(action='resume',orders=True),dict(action='resume',mode='live')]:
            self.assertEqual(self.action(data)[0],400)

    def test_confirmation_required_before_exit_is_queued(self):
        def position(e):
            e.x['cycle_id']='fixture-cycle'
            e.s['cycle']=dict(start=0,qty='.5',cost='50',spent='50',fees='0',anchor='100',tp=None,buys=1,levels=[],pnl='0',proceeds='0')
        store=Store.existing(self.root/'engine.sqlite',mode='testnet');store.update(position);store.db.close()
        self.assertEqual(self.action(dict(action='exit'))[0],400)
        self.assertEqual(self.action(dict(action='exit',confirmed=True))[0],200)
        store=Store.existing(self.root/'engine.sqlite',mode='testnet',readonly=True)
        try:
            self.assertEqual(store.load().x['exit']['reason'],'manual confirmed')
            self.assertFalse(store.load().x['runtime']['orders_enabled'])
        finally:store.db.close()

    def test_origin_host_csrf_and_unknown_routes(self):
        self.assertEqual(self.request('POST','/api/action',dict(action='pause'),{'Content-Type':'application/json'})[0],403)
        self.assertEqual(self.action(dict(action='pause'),Origin='https://unrelated.example')[0],403)
        self.assertEqual(self.request('GET','/api/state',headers={'Host':'unrelated.example'})[0],403)
        self.assertEqual(self.request('GET','/api/missing')[0],404)

    def test_dashboard_read_does_not_wait_for_worker_write(self):
        store=Store.existing(self.root/'engine.sqlite',mode='testnet')
        store.db.execute('BEGIN IMMEDIATE')
        try:self.assertEqual(self.request('GET','/api/state')[0],200)
        finally:store.db.execute('ROLLBACK');store.db.close()

    def test_paper_mode_still_works_and_cannot_open_testnet_as_paper(self):
        with self.assertRaises(ValueError):make_server(db=self.root/'engine.sqlite',port=0)
        paper=make_server(db=self.root/'paper.sqlite',port=0)
        thread=threading.Thread(target=paper.serve_forever,daemon=True);thread.start()
        conn=http.client.HTTPConnection('127.0.0.1',paper.server_port)
        try:
            conn.request('GET','/api/state');r=conn.getresponse();data=json.loads(r.read())
            self.assertFalse(data['testnet']);self.assertIn('metrics',data)
        finally:conn.close();paper.shutdown();thread.join();paper.server_close()

if __name__=='__main__':unittest.main()
