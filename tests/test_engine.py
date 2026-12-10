import unittest
import tempfile
import json
from pathlib import Path
from bandpilot.engine import Engine, Config, D, bands, floor, HOUR
from bandpilot.fixture import generate
from bandpilot.store import Store

class EngineTests(unittest.TestCase):
    def test_population_bands(self):
        self.assertEqual(bands(['100']*20),['100','100','100'])
        self.assertIsNone(bands(['1']*19))
        mean=D('10.5'); sd=(D('33.25')).sqrt()
        self.assertEqual(list(map(D,bands(list(map(str,range(1,21)))))),[mean-2*sd,mean,mean+2*sd])

    def test_ladder_budget_and_rounding(self):
        e=Engine(Config(slippage='0',step='0.000001'))
        e.buy(0,'100',0)
        self.assertEqual([D(x['price']) for x in e.s['cycle']['levels']],list(map(D,['97','94.09','91.26','88.52','85.87'])))
        for i,x in enumerate(e.s['cycle']['levels'],1):e.buy(i,x['price'],i)
        self.assertLessEqual(D(e.s['cycle']['cost']),D('600'))
        self.assertEqual(floor('1.234','.01'),D('1.23'))
        with self.assertRaises(ValueError): Config(budget='10').validate()

    def test_duplicate_gap_and_alignment(self):
        e=Engine(); b=next(generate())
        self.assertTrue(e.step(b)); self.assertFalse(e.step(b))
        with self.assertRaisesRegex(ValueError,'gap'):e.step(dict(b,time=b['time']+2*HOUR))
        with self.assertRaisesRegex(ValueError,'boundary'):e.step(dict(b,time=b['time']+1))
        for b in list(generate())[1:80]:e.step(b)
        self.assertEqual(len(e.s['fours']),20)

    def test_loss_before_multiple_buys(self):
        e=Engine();e.s['running']=True;e.buy(0,'100',0)
        e.step(dict(time=0,open='80',high='100',low='70',close='80'))
        self.assertIsNone(e.s['cycle'])
        self.assertEqual(len([x for x in e.s['trades'] if x['side']=='BUY']),1)
        self.assertLess(D(e.s['trades'][-1]['price']),D('80'))

    def test_pause_retains_levels(self):
        e=Engine();e.buy(0,'100',0);e.s.update(running=True,paused=True)
        e.step(dict(time=0,open='100',high='100',low='96',close='98'))
        self.assertEqual(e.s['cycle']['buys'],1)
        e.s['paused']=False
        e.step(dict(time=HOUR,open='98',high='99',low='96',close='98'))
        self.assertEqual(e.s['cycle']['buys'],2)

    def test_restart_atomic_and_duplicate(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/'state.db');a=Store(path)
            a.update(lambda e:e.s.update(running=True))
            bars=list(generate())
            for b in bars[:130]:a.update(lambda e:e.step(b))
            before=a.load().s
            a.db.close();a=Store(path)
            self.assertEqual(a.load().s,before)
            a.update(lambda e:e.step(bars[129]))
            self.assertEqual(a.load().s,before)
            def fail(e):e.s['realized']='999';raise RuntimeError('failure')
            with self.assertRaises(RuntimeError):a.update(fail)
            self.assertEqual(a.load().s,before)
            a.db.close()

    def test_full_demo_and_determinism(self):
        a=Engine();b=Engine();a.s['running']=b.s['running']=True
        for bar in generate():a.step(bar);b.step(bar)
        self.assertEqual(a.s,b.s)
        self.assertGreater(len(a.s['cycles']),0)
        self.assertTrue(any(x['reason']=='take profit' for x in a.s['cycles']))

    def test_fee_inclusive_liquidation_and_residual(self):
        e=Engine();e.buy(0,'100',0)
        self.assertLess(e.net('100'),D(e.s['cycle']['cost']))
        e.c.min_notional='1000';e.sell(HOUR,'100','manual')
        self.assertGreater(D(e.s['residuals'][0]['qty']),0)
        self.assertEqual(e.s['cycles'][0]['proceeds'],'0.000000')

    def test_known_open_exit_precedes_later_intrabar_low(self):
        e=Engine();e.buy(0,'100',0);e.s['pending']='exit'
        e.step(dict(time=0,open='110',high='111',low='70',close='80'))
        self.assertEqual(e.s['cycles'][0]['reason'],'take profit')

    def test_intrabar_path_sensitivity(self):
        def run(path):
            e=Engine(Config(intrabar=path));e.s['running']=True;e.buy(0,'100',0)
            e.step(dict(time=0,open='100',high='101',low='75',close='80'))
            return e
        a,b=run('loss_first'),run('adds_first')
        self.assertEqual(a.s['cycles'][0]['buys'],1)
        self.assertEqual(b.s['cycles'][0]['buys'],6)

if __name__=='__main__':unittest.main()
