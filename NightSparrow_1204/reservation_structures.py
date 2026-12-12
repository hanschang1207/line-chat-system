"""Single-worker SQLite-backed indexes. Synchronize only changed reservation IDs."""
import heapq
from collections import defaultdict, deque
from datetime import datetime
from threading import RLock

lock = RLock()


def install(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS index_changes(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, nonce TEXT, rid INTEGER)""")
    for table, key in [('reservations','id'), ('reminders','reservation_id')]:
        for op in ('INSERT','UPDATE','DELETE'):
            source = 'OLD' if op == 'DELETE' else 'NEW'
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS idx_{table}_{op}
                AFTER {op} ON {table} BEGIN
                INSERT INTO index_changes(nonce,rid)
                VALUES(hex(randomblob(16)),{source}.{key}); END""")
    conn.execute("""INSERT OR IGNORE INTO runtime_settings(key,value)
        VALUES('index_identity',hex(randomblob(16)))""")


class Index:
    def __init__(self, identity):
        self.identity = identity
        self.cursor = 0
        self.nonce = None
        self.by_id = {}
        self.by_phone = defaultdict(dict)
        self.queues = defaultdict(deque)
        self.heap = []
        self.active = {}

    @staticmethod
    def key(row):
        return row['starts_at'], row['table_queue']

    def rank(self, row):
        if row['status'] == 'waitlist':
            return self.queues[self.key(row)].index(row['id']) + 1

    def refresh(self, conn, rid):
        old = self.by_id.pop(rid, None)
        if old:
            self.by_phone[old['phone_key']].pop(rid, None)
            if old['status'] == 'waitlist':
                q = self.queues[self.key(old)]
                if q and q[0] == rid:
                    q.popleft()
                elif rid in q:
                    q.remove(rid)
                if not q:
                    del self.queues[self.key(old)]
        row = conn.execute('SELECT * FROM reservations WHERE id=?',(rid,)).fetchone()
        self.active.pop(rid, None)
        if not row:
            return
        row = dict(row)
        self.by_id[rid] = row
        self.by_phone[row['phone_key']][rid] = row
        if row['status'] == 'waitlist':
            self.queues[self.key(row)].append(rid)
        if row['status'] == 'confirmed':
            due = conn.execute("""SELECT due_at FROM reminders
                WHERE reservation_id=? AND status='pending'""",(rid,)).fetchone()
            if due:
                when = datetime.fromisoformat(due[0])
                self.active[rid] = when
                heapq.heappush(self.heap,(when,rid))

    def due(self, now):
        while self.heap and self.heap[0][0] <= now:
            when, rid = heapq.heappop(self.heap)
            if self.active.get(rid) == when:
                del self.active[rid]
                yield rid


_cache = None


def index(conn):
    global _cache
    identity = conn.execute("SELECT value FROM runtime_settings WHERE key='index_identity'").fetchone()[0]
    state = _cache
    # A rolled-back write may reuse its sequence number. Verify the nonce too.
    if state is None or state.identity != identity or (state.cursor and not conn.execute(
            'SELECT 1 FROM index_changes WHERE seq=? AND nonce=?',
            (state.cursor,state.nonce)).fetchone()):
        state = Index(identity)
        for row in conn.execute('SELECT id FROM reservations ORDER BY id'):
            state.refresh(conn,row[0])
        last = conn.execute('SELECT seq,nonce FROM index_changes ORDER BY seq DESC LIMIT 1').fetchone()
        if last:
            state.cursor,state.nonce = last
        _cache = state
    else:
        for seq,nonce,rid in conn.execute(
                'SELECT seq,nonce,rid FROM index_changes WHERE seq>? ORDER BY seq',(state.cursor,)):
            state.refresh(conn,rid)
            state.cursor,state.nonce = seq,nonce
    return state


def invalidate():
    global _cache
    _cache = None
