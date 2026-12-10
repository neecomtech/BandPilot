"""Process-level restart verification with no browser or HTTP server."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from bandpilot.store import Store
from bandpilot.engine import Engine
from bandpilot.fixture import generate

class WorkerTests(unittest.TestCase):
    def test_browser_independent_process_restart(self):
        with tempfile.TemporaryDirectory() as d:
            db=str(Path(d)/'paper.sqlite')
            store=Store(db);store.update(lambda e:e.s.update(running=True))
            bars=list(generate())
            def advance(target):
                process=subprocess.Popen([sys.executable,'-m','bandpilot','worker','--db',db,'--interval','.01'],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                try:
                    deadline=time.monotonic()+20
                    while time.monotonic()<deadline:
                        s=store.load().s
                        if s['cursor'] is not None and s['cursor']>=bars[target]['time']:return s
                        if process.poll() is not None:raise AssertionError(process.stderr.read().decode())
                        time.sleep(.02)
                    raise AssertionError('Worker failed to advance')
                finally:
                    process.terminate();process.wait(timeout=5);process.stderr.close()
            advance(100)
            mid=store.load().s
            self.assertIsNotNone(mid['cycle'])
            advance(160)
            actual=store.load().s
            reference=Engine();reference.s['running']=True
            for bar in bars:
                if bar['time']>actual['cursor']:break
                reference.step(bar)
            self.assertEqual(actual,reference.s)
            self.assertGreater(len(actual['cycles']),0)
            store.db.close()

if __name__=='__main__':unittest.main()
