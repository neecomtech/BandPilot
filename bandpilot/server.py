from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import sqlite3
from pathlib import Path
from .store import Store
from .engine import Config
from .dashboard import payload

def make_server(db='data/paper.sqlite',port=8080,testnet_directory=None,session_mode='testnet'):
    path=Path(testnet_directory)/'engine.sqlite' if testnet_directory else Path(db)
    if testnet_directory and not path.is_file():raise ValueError('Testnet session does not exist; run a monitor/worker first')
    if session_mode not in ('paper-market','testnet','testnet-simulation'):raise ValueError('Live execution is disabled')
    mode=session_mode if testnet_directory else 'paper'
    check=Store(path,mode=mode);check.db.close()
    token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,format,*args):pass  # No request paths/headers in persistent logs.
        def reply(self,status,data,kind='application/json'):
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('X-Frame-Options','DENY')
            self.end_headers()
            self.wfile.write(data if isinstance(data,bytes) else json.dumps(data).encode())
        def host_ok(self):
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}')
        def do_GET(self):
            if not self.host_ok():self.reply(403,dict(error='Host rejected'));return
            if self.path=='/api/state':
                store=Store.existing(path,mode=mode,readonly=True)
                try:
                    result=payload(store);result['csrf']=token;self.reply(200,result)
                finally:store.db.close()
            elif self.path=='/':
                self.reply(200,(Path(__file__).parent.parent/'web/index.html').read_bytes(),'text/html; charset=utf-8')
            else: self.reply(404,dict(error='Not found'))
        def do_POST(self):
            # Consume a bounded body before rejecting headers; unread POST data can
            # turn a useful 403 into a TCP reset on Windows.
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=4096:raise ValueError('Invalid request size')
                self.connection.settimeout(3)
                raw=self.rfile.read(length)
                if len(raw)!=length:raise ValueError('Incomplete request body')
            except (ValueError,OSError) as exc:
                self.reply(400,dict(error='Invalid or incomplete request body'));return
            if not self.host_ok():self.reply(403,dict(error='Host rejected'));return
            if self.path!='/api/action':self.reply(404,dict(error='Not found'));return
            # Same-origin browser requests only; bind to loopback, no CORS.
            origin=self.headers.get('Origin')
            if origin and origin != f'http://{self.headers.get("Host")}':
                self.reply(403,dict(error='Origin rejected')); return
            supplied=self.headers.get('X-BandPilot-CSRF','')
            if not supplied.isascii() or not secrets.compare_digest(supplied,token):
                self.reply(403,dict(error='Control token required'));return
            if self.headers.get('Content-Type')!='application/json':
                self.reply(415,dict(error='JSON required')); return
            store=None
            try:
                data=json.loads(raw)
                if not isinstance(data,dict):raise ValueError('JSON object required')
                store=Store.existing(path,mode=mode)
                def action(e):
                    cmd=data.get('action')
                    if mode in ('paper-market','testnet','testnet-simulation'):
                        if set(data)-{'action','confirmed'}:raise ValueError('Testnet settings and order enablement are worker-only')
                        from .runtime import dashboard_control
                        dashboard_control(e,cmd,data.get('confirmed') is True)
                    elif cmd=='start':
                        if e.s['cycle'] or e.s['cursor'] is not None:
                            raise ValueError('Session already started; resume it or use a separate paper database')
                        cfg=Config(**data['config']); cfg.validate(); e.c=cfg
                        e.s['running']=True
                    elif cmd=='pause':
                        e.s['paused']=True
                        if e.s['pending']=='entry': e.s['pending']=None
                    elif cmd=='resume':
                        e.s['paused']=False; e.s['running']=True
                    elif cmd=='exit':
                        if data.get('confirmed') is not True: raise ValueError('Manual exit confirmation required')
                        if not e.s['series']: raise ValueError('No price available')
                        e.sell(e.s['cursor'],e.s['series'][-1]['close'],'manual confirmed')
                        e.s['paused']=True
                    else: raise ValueError('Unknown action')
                store.update(action)
                self.reply(200,dict(ok=True))
            except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
                self.reply(400,dict(error=str(exc)))
            except sqlite3.OperationalError:self.reply(503,dict(error='Worker database busy; retry the control'))
            finally:
                if store:store.db.close()
    return ThreadingHTTPServer(('127.0.0.1',port),Handler)

def serve(db='data/paper.sqlite',port=8080,testnet_directory=None):
    server=make_server(db,port,testnet_directory)
    print(f'BandPilot: http://127.0.0.1:{server.server_port} ({"Testnet" if testnet_directory else "paper fixture"}; live disabled)',flush=True)
    try:server.serve_forever()
    finally:server.server_close()
