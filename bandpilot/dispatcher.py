"""Bridge the durable strategy outbox to the isolated Testnet journal."""
from pathlib import Path
import time
from .testnet import UnknownOutcome,MissingOrder
from .engine import D
from .preflight import PreflightBlocked
from .rate import Deferred

class Dispatcher:
    def __init__(self, store, journal, base, quote, preflight=None,valuator=None):
        if store.mode == 'paper' or store.mode != journal.mode:
            raise ValueError('Dispatcher mode isolation violation')
        engine_path = store.db.execute('PRAGMA database_list').fetchone()[2]
        if Path(engine_path).resolve() == Path(journal.path).resolve():
            raise ValueError('Engine and order journal require separate databases')
        if base+quote != store.load().c.pair:
            raise ValueError('Explicit base/quote assets must match selected pair')
        self.store,self.journal,self.base,self.quote = store,journal,base,quote
        self.preflight = preflight
        self.valuator=valuator

    def apply(self,e,intent,snapshot,fills,valuations):
        prices=dict(intent.get('fee_valuations',{}))
        prices.update(valuations or {})
        if self.valuator:
            for fill in fills:
                tid=str(fill['id'])
                if tid not in prices and tid not in intent['applied']:
                    value,source=self.valuator(fill,self.base,self.quote)
                    prices[tid]=value
                    if source:intent.setdefault('fee_valuation_sources',{})[tid]=source
        intent['fee_valuations']=prices
        e.apply_snapshot(intent['sequence'],snapshot,fills,self.base,self.quote,prices)

    def reconcile_order(self,sequence):
        """Recover a known intent without submitting/canceling, including terminal events."""
        def reconcile(e):
            intent=next(o for o in e.x['orders'] if o['sequence']==sequence)
            cid=self.journal.client_id(intent['cycle'],str(sequence))
            row=self.journal.db.execute('SELECT status FROM intents WHERE cid=?',(cid,)).fetchone()
            if not row or row[0]=='DEFERRED':return True  # Proven local-only intent.
            try:
                self.journal.reconcile(cid)
                snapshot,fills=self.journal.snapshot(cid)
                self.apply(e,intent,snapshot,fills,None)
                if (e.x['blocker'] or '').startswith(('Order recovery:','Fill reconciliation:')):e.x['blocker']=None
                return True
            except Deferred as exc:
                e.x['retry_at']=exc.retry_at;e.x['blocker']='Order recovery: request backoff active'
            except MissingOrder as exc:
                if intent['status'] in ('FILLED','CANCELED','EXPIRED','REJECTED','EXPIRED_IN_MATCH'):
                    e.x.setdefault('account_epoch',{})['halted']=True
                e.x['blocker']='Order recovery: '+str(exc)
            except (UnknownOutcome,ValueError,ArithmeticError) as exc:
                e.x['blocker']='Order recovery: '+str(exc)
            return False
        return self.store.update(reconcile)

    def pump(self, now=None, valuations=None,reconcile_only=False):
        """One serialized reconciliation. Commit trades and their applied IDs together.

        The journal commits independently before every mutation. A process crash
        rolls back engine state, but the next pump queries the same client ID.
        Actual Testnet submissions remain gated pending feed/account preflight.
        """
        def dispatch(e):
            pending = e.outstanding()
            if not pending: return False
            intent = pending[0]
            cid = self.journal.client_id(intent['cycle'],str(intent['sequence']))
            exists = self.journal.db.execute('SELECT status FROM intents WHERE cid=?',(cid,)).fetchone()
            try:
                if reconcile_only:
                    if not exists or exists[0]=='DEFERRED':return False
                    self.journal.reconcile(cid)
                    snapshot,fills=self.journal.snapshot(cid)
                    self.apply(e,intent,snapshot,fills,valuations)
                    return True
                if intent['cancel'] and (not exists or exists[0]=='DEFERRED'):
                    # Intent is still solely local; there is no exchange mutation to cancel.
                    e.apply_snapshot(intent['sequence'],dict(status='CANCELED',executedQty='0',localOnly=True),[],self.base,self.quote)
                    if exists:self.journal.db.execute("UPDATE intents SET status='CANCELED',result=? WHERE cid=?",('{"status":"CANCELED","executedQty":"0"}',cid))
                    return True
                if intent['cancel']:
                    self.journal.cancel(cid)
                elif exists and exists[0]!='DEFERRED':
                    self.journal.reconcile(cid)
                else:
                    if intent['status'] != 'READY':
                        raise UnknownOutcome('Local/journal conflict; automatic submission blocked')
                    current = now if now is not None else int(time.time()*1000)
                    quote = e.x['quote']
                    cursor = e.s['cursor']
                    if (not quote or not e.x['market_ready'] or cursor is None or
                        not 0 <= current-quote['time'] <= e.x['max_quote_age_ms'] or
                        current-(cursor+3600000)>3600000+e.x['max_quote_age_ms']):
                        e.x['blocker'] = 'Submission blocked: market data stale or incomplete'
                        return False
                    if intent['side']=='BUY' and (e.s['paused'] or e.x['exit']):
                        intent['cancel'] = True
                        return False
                    if intent['side']=='BUY' and intent['level'] and D(quote['ask'])>D(e.s['cycle']['levels'][intent['level']-1]['price']):
                        intent['cancel'] = True
                        return False
                    if (e.x['blocker'] or '').startswith('Submission blocked:'):
                        e.x['blocker'] = None
                    if e.x['blocker'] and intent['side']=='BUY' and not e.x['blocker'].startswith('Preflight:'): return False
                    if e.x['mode']=='testnet' or self.preflight is not None:
                        if self.preflight is None:
                            e.x['blocker'] = 'Testnet submissions gated: feed, filters, permissions and balances need preflight'
                            return False
                        self.preflight(e,intent)  # Must raise unless all current execution checks pass.
                    self.journal.submit(intent['cycle'],str(intent['sequence']),intent['params'])
                snapshot,fills = self.journal.snapshot(cid)
                self.apply(e,intent,snapshot,fills,valuations)
                # Only a resolved order blocker may be cleared automatically.
                if (e.x['blocker'] or '').startswith(('Order recovery:', 'Fill reconciliation:')):
                    e.x['blocker'] = None
                return True
            except Deferred as exc:
                e.x['blocker']='Preflight: request budget/backoff; retry scheduled'
                e.x['retry_at']=exc.retry_at
                return False
            except PreflightBlocked as exc:
                e.x['blocker']='Preflight: '+str(exc)
                e.x['preflight']=dict(account='blocked',reason=str(exc))
                return False
            except UnknownOutcome as exc:
                intent['status'] = 'UNKNOWN'
                e.x['blocker'] = 'Order recovery: '+str(exc)
                return False
            except (ValueError, ArithmeticError) as exc:
                # apply_snapshot is atomic even when commission valuation is missing.
                e.x['blocker'] = 'Fill reconciliation: '+str(exc)
                return False
        return self.store.update(dispatch)
