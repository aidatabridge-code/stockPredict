import json
import sqlite3
from contextlib import contextmanager

from .events import DATA


class Store:
    def __init__(self, directory=DATA):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / 'stockpredict.sqlite3'
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS events (
                    dataset TEXT NOT NULL, id TEXT NOT NULL, ticker TEXT NOT NULL,
                    available TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (dataset, id)
                );
                CREATE INDEX IF NOT EXISTS by_ticker
                    ON events (dataset, ticker, available);
                CREATE TABLE IF NOT EXISTS replays (
                    dataset TEXT PRIMARY KEY, total INTEGER NOT NULL, complete INTEGER NOT NULL
                );
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def contains(self, db, dataset, event_id, available):
        return db.execute('SELECT 1 FROM events WHERE dataset=? AND id=? AND available<=?',
                          (dataset, event_id, available)).fetchone() is not None

    def record_batch(self, events, replays):
        with self.connect() as db:
            db.executemany('''INSERT INTO events VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(dataset, id) DO UPDATE SET available=excluded.available,
                payload=excluded.payload WHERE excluded.available < events.available''',
                ((dataset, event['id'], event['ticker'], event['available'], json.dumps(event))
                 for dataset, event in events))
            db.executemany('INSERT OR REPLACE INTO replays VALUES (?, ?, ?)', replays)

    def events(self, dataset, ticker=None, through=None):
        sql = 'SELECT payload FROM events WHERE dataset=?'
        args = [dataset]
        if ticker:
            sql += ' AND ticker=?'
            args.append(ticker)
        if through:
            sql += ' AND available<=?'
            args.append(through.isoformat())
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(sql + ' ORDER BY available, id', args)]

    def datasets(self):
        with self.connect() as db:
            return [{'name': 'live', 'complete': True}, *[
                {'name': name, 'complete': bool(complete), 'total': total}
                for name, total, complete in db.execute('SELECT * FROM replays ORDER BY rowid DESC')
            ]]
