import sqlite3
import json
from pathlib import Path
from .engine import Engine, Config

class Store:
    @classmethod
    def existing(cls,path,mode='paper',readonly=False):
        """Attach without schema writes so dashboard reads do not wait on a worker tick."""
        if mode not in ('paper','paper-market','testnet-simulation','testnet'):raise ValueError('Live execution is disabled')
        target=Path(path).resolve()
        if not target.is_file():raise ValueError('Session database does not exist')
        self=cls.__new__(cls);self.mode=mode
        self.db=sqlite3.connect(target.as_uri()+('?mode=ro' if readonly else '?mode=rw'),uri=True,timeout=10,isolation_level=None)
        try:
            row=self.db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()
            if not row or row[0]!=mode:raise ValueError('Database mode isolation violation')
        except BaseException:self.db.close();raise
        return self

    def __init__(self, path='data/paper.sqlite', mode='paper'):
        if mode not in ('paper', 'paper-market', 'testnet-simulation', 'testnet'):
            raise ValueError('Live execution is disabled')
        self.mode = mode
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='intents'").fetchone():
            self.db.close()
            raise ValueError('Order journal cannot be opened as an engine database')
        self.db.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        # Old databases belong exclusively to the original paper worker.
        old_state = self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='state'").fetchone()
        self.db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', ('mode', 'paper' if old_state else mode))
        if self.db.execute("SELECT value FROM metadata WHERE key='mode'").fetchone()[0] != mode:
            self.db.close()
            raise ValueError('Database mode isolation violation')
        self.db.execute('CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS health (id INTEGER PRIMARY KEY, heartbeat REAL, error TEXT)')
        if mode == 'paper': initial = Engine()
        else:
            from .execution import ExecutionEngine
            initial = ExecutionEngine(mode=mode)
        self.db.execute('INSERT OR IGNORE INTO state VALUES (1,?)', (json.dumps(dict(config=Config().__dict__, state=initial.s)),))

    def load(self):
        data = json.loads(self.db.execute('SELECT payload FROM state WHERE id=1').fetchone()[0])
        if self.mode == 'paper':
            return Engine(Config(**data['config']), data['state'])
        from .execution import ExecutionEngine
        return ExecutionEngine(Config(**data['config']), data['state'], mode=self.mode)

    def update(self, action):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            e = self.load()
            result = action(e)
            self.db.execute('UPDATE state SET payload=? WHERE id=1', (json.dumps(dict(config=e.c.__dict__, state=e.s)),))
            self.db.execute('COMMIT')
            return result
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
