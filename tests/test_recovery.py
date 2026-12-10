import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path
from bandpilot.testnet import Journal, UnknownOutcome, TestnetClient, account_fills

class FakeExchange:
    def __init__(self): self.submissions=0;self.late=False
    def submit(self,p):self.submissions+=1;raise TimeoutError()
    def query(self,s,c):return dict(orderId=1,status='CANCELED' if self.late else 'PARTIALLY_FILLED',executedQty='0.8' if self.late else '0.4')
    def trades(self,s,o):
        return [dict(id=1,qty='0.4')]+([dict(id=2,qty='0.4')] if self.late else [])
    def cancel(self,s,c):self.late=True

class RecoveryTests(unittest.TestCase):
    def test_trade_pagination_starts_at_oldest_and_advances(self):
        client=TestnetClient('placeholder','placeholder')
        first=[dict(id=i) for i in range(1000)]
        with patch.object(client,'request',side_effect=[first,[dict(id=1000)]]) as request:
            self.assertEqual(len(client.trades('BTCUSDT',42)),1001)
            self.assertEqual(request.call_args_list[0].args[2]['fromId'],0)
            self.assertEqual(request.call_args_list[1].args[2]['fromId'],1000)
            self.assertEqual(request.call_args_list[1].args[2]['orderId'],42)

    def test_timeout_restart_partial_and_cancel_race(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/'testnet.sqlite');fake=FakeExchange();j=Journal(path,fake)
            params=dict(symbol='BTCUSDT',side='BUY',type='MARKET',quoteOrderQty='100')
            with self.assertRaises(UnknownOutcome):j.submit('cycle1','0',params)
            self.assertEqual(fake.submissions,1)
            j.db.close();j=Journal(path,fake)
            self.assertEqual(j.submit('cycle1','0',params)['executedQty'],'0.4')
            self.assertEqual(fake.submissions,1)
            with self.assertRaises(UnknownOutcome):j.submit('cycle1','1',params)
            cid=j.db.execute('SELECT cid FROM intents').fetchone()[0]
            self.assertEqual(j.cancel(cid)['executedQty'],'0.8')
            j.reconcile(cid)
            self.assertEqual(j.db.execute('SELECT COUNT(*) FROM fills').fetchone()[0],2)
            j.db.close()

    def test_mode_gate(self):
        for mode in ('live','paper'):
            with self.assertRaises(ValueError):TestnetClient('key','secret',mode=mode)

    def test_commission_assets(self):
        def f(asset,fee):return dict(qty='1',price='100',commission=fee,commissionAsset=asset,isBuyer=True)
        self.assertEqual(account_fills([f('BTC','.01')],'BTC','USDT')['inventory'],'0.99')
        self.assertEqual(account_fills([f('USDT','1')],'BTC','USDT')['cash'],'-101')
        with self.assertRaises(ValueError):account_fills([f('BNB','.01')],'BTC','USDT')
        self.assertEqual(account_fills([f('BNB','.01')],'BTC','USDT',{'BNB':'200'})['cash'],'-102.00')

    def test_partial_sell_retains_inventory(self):
        fills=[dict(qty='1',price='100',commission='0.1',commissionAsset='USDT',isBuyer=True),
               dict(qty='0.4',price='110',commission='0.044',commissionAsset='USDT',isBuyer=False)]
        result=account_fills(fills,'BTC','USDT')
        self.assertEqual(result['inventory'],'0.6')
        self.assertEqual(result['cash'],'-56.144')

    def test_exchange_quote_amount_is_authoritative(self):
        f=dict(qty='1',price='100',quoteQty='100.00000001',commission='.1',commissionAsset='USDT',isBuyer=True)
        self.assertEqual(account_fills([f],'BTC','USDT')['cash'],'-100.10000001')

if __name__=='__main__':unittest.main()
