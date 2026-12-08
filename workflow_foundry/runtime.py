"""Durable single-host DAG runtime. Local artifact effects commit with checkpoints."""
import json
from pathlib import Path
import sqlite3
import time
import uuid
from .plan import validate, canonical, fingerprint


class TransientError(Exception):
    pass


class Runtime:
    def __init__(self, path, clock=time.time):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, plan TEXT, hash TEXT, input TEXT);
        CREATE TABLE IF NOT EXISTS tasks(run_id TEXT REFERENCES runs(id), id TEXT, status TEXT,
          attempts INTEGER DEFAULT 0, output TEXT, error TEXT, next_at REAL DEFAULT 0,
          PRIMARY KEY(run_id,id));
        CREATE TABLE IF NOT EXISTS approvals(run_id TEXT, task_id TEXT, input_hash TEXT,
          PRIMARY KEY(run_id,task_id));
        CREATE TABLE IF NOT EXISTS artifacts(run_id TEXT, task_id TEXT, content TEXT,
          PRIMARY KEY(run_id,task_id));
        CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, run_id TEXT, task_id TEXT, event TEXT, time REAL);
        ''')

    def close(self):
        self.db.close()

    def _event(self, run, task, event):
        self.db.execute('INSERT INTO audit(run_id,task_id,event,time) VALUES(?,?,?,?)', (run, task, event, self.clock()))

    def start(self, plan, records):
        plan = validate(plan)
        if not isinstance(records, list) or len(records) > 10000:
            raise ValueError('Input must be a list of at most 10000 tickets')
        ids = set()
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not record['id'] or record['id'] in ids:
                raise ValueError('Each ticket needs a unique string id')
            if type(record.get('priority')) is not int or not 1 <= record['priority'] <= 5:
                raise ValueError('Ticket priority must be an integer from 1 to 5')
            ids.add(record['id'])
        run = uuid.uuid4().hex[:12]
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute('INSERT INTO runs VALUES(?,?,?,?)', (run, canonical(plan), fingerprint(plan), canonical(records)))
            for t in plan['tasks']:
                self.db.execute('INSERT INTO tasks(run_id,id,status) VALUES(?,?,?)', (run, t['id'], 'pending'))
            self._event(run, None, 'created')
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        return run

    def _run(self, run):
        row = self.db.execute('SELECT * FROM runs WHERE id=?', (run,)).fetchone()
        if not row:
            raise ValueError('Unknown run')
        plan = json.loads(row['plan'])
        if fingerprint(plan) != row['hash']:
            raise ValueError('Stored plan hash mismatch')
        return plan, json.loads(row['input'])

    def _states(self, run):
        return {r['id']: dict(r) for r in self.db.execute('SELECT * FROM tasks WHERE run_id=?', (run,))}

    def _inputs(self, task, states):
        return [json.loads(states[n]['output']) for n in task['needs']]

    def approve(self, run, task_id):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            plan, _ = self._run(run)
            states = self._states(run)
            task = next((t for t in plan['tasks'] if t['id'] == task_id), None)
            if not task or not task['approval'] or states[task_id]['status'] != 'waiting':
                raise ValueError('Only a waiting approval can be approved')
            value = fingerprint(self._inputs(task, states))
            self.db.execute('INSERT OR REPLACE INTO approvals VALUES(?,?,?)', (run, task_id, value))
            self.db.execute("UPDATE tasks SET status='pending' WHERE run_id=? AND id=?", (run, task_id))
            self._event(run, task_id, 'approved:' + value)
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def retry(self, run, task_id):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self._run(run)
            row = self._states(run).get(task_id)
            if not row or row['status'] != 'failed':
                raise ValueError('Only a failed task can be retried')
            self.db.execute("UPDATE tasks SET status='pending',attempts=0,error=NULL,next_at=0 WHERE run_id=? AND id=?", (run, task_id))
            self._event(run, task_id, 'manual-retry')
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def _execute(self, run, task, inputs, records, attempt):
        op, params = task['op'], task['params']
        if op == 'load':
            return records
        if op == 'filter':
            return [r for r in inputs[0] if r['priority'] >= params['min_priority']]
        if op == 'summarize':
            if params.get('fail_first') and attempt == 1:
                raise TransientError('Synthetic first-attempt outage')
            selected = inputs[0]
            return {'count': len(selected), 'ticket_ids': [r['id'] for r in selected],
                    'highest_priority': max((r['priority'] for r in selected), default=None)}
        if op == 'draft':
            s = inputs[0]
            return f"Ticket report\nSelected: {s['count']}\nHighest priority: {s['highest_priority']}\nTickets: {', '.join(s['ticket_ids'])}\n"
        if op == 'publish':
            # Deliberately local: effect + completed checkpoint share one SQLite transaction.
            self.db.execute('INSERT INTO artifacts VALUES(?,?,?)', (run, task['id'], inputs[0]))
            return {'artifact': f'{run}/{task["id"]}', 'sha256': fingerprint(inputs[0])}
        raise ValueError('Unsupported operator')

    def tick(self, run):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            plan, records = self._run(run)
            states = self._states(run)
            for task in plan['tasks']:
                row = states[task['id']]
                if row['status'] in ('completed', 'failed') or row['next_at'] > self.clock():
                    continue
                if any(states[n]['status'] != 'completed' for n in task['needs']):
                    continue
                inputs = self._inputs(task, states)
                if task['approval']:
                    approval = self.db.execute('SELECT input_hash FROM approvals WHERE run_id=? AND task_id=?', (run, task['id'])).fetchone()
                    if not approval or approval['input_hash'] != fingerprint(inputs):
                        if row['status'] != 'waiting':
                            self._event(run, task['id'], 'waiting-for-approval')
                        self.db.execute("UPDATE tasks SET status='waiting' WHERE run_id=? AND id=?", (run, task['id']))
                        continue
                attempt = row['attempts'] + 1
                self.db.execute('SAVEPOINT task_effect')
                try:
                    output = self._execute(run, task, inputs, records, attempt)
                    serialized = canonical(output)
                except (TransientError, ValueError) as exc:
                    self.db.execute('ROLLBACK TO task_effect')
                    status = 'retrying' if isinstance(exc, TransientError) and attempt < task['max_attempts'] else 'failed'
                    self.db.execute('UPDATE tasks SET status=?,attempts=?,error=?,next_at=? WHERE run_id=? AND id=?',
                                    (status, attempt, str(exc), self.clock() + 2 ** attempt, run, task['id']))
                    self._event(run, task['id'], status)
                else:
                    self.db.execute("UPDATE tasks SET status='completed',attempts=?,output=?,error=NULL,next_at=0 WHERE run_id=? AND id=?",
                                    (attempt, serialized, run, task['id']))
                    self._event(run, task['id'], 'completed')
                finally:
                    self.db.execute('RELEASE task_effect')
                states = self._states(run)
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        return self.status(run)

    def status(self, run):
        self._run(run)
        rows = list(self._states(run).values())
        statuses = {r['status'] for r in rows}
        status = ('completed' if statuses == {'completed'} else 'failed' if 'failed' in statuses
                  else 'waiting' if 'waiting' in statuses else 'retrying' if 'retrying' in statuses else 'pending')
        return {'run': run, 'status': status, 'tasks': rows,
                'artifacts': [dict(r) for r in self.db.execute('SELECT * FROM artifacts WHERE run_id=?', (run,))],
                'audit': [dict(r) for r in self.db.execute('SELECT * FROM audit WHERE run_id=? ORDER BY seq', (run,))]}
