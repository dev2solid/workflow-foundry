from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from workflow_foundry.plan import compile_request, validate
from workflow_foundry.runtime import Runtime, TransientError
from workflow_foundry.cli import REQUEST, RECORDS, demo
from workflow_foundry.live import compile_live


class FoundryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [100.0]
        self.path = Path(self.tmp.name) / 'workflow.db'
        self.runtime = Runtime(self.path, lambda: self.now[0])
        self.plan = compile_request(REQUEST)

    def tearDown(self):
        self.runtime.close()
        self.tmp.cleanup()

    def test_approval_is_required_and_completed_work_does_not_repeat(self):
        run = self.runtime.start(self.plan, RECORDS)
        waiting = self.runtime.tick(run)
        self.assertEqual(waiting['status'], 'waiting')
        self.assertEqual(waiting['artifacts'], [])
        self.runtime.approve(run, 'publish')
        done = self.runtime.tick(run)
        self.assertEqual(done['status'], 'completed')
        self.assertIn('T-101, T-103', done['artifacts'][0]['content'])
        self.assertEqual(self.runtime.tick(run), done)

    def test_retry_backoff_and_process_restart(self):
        plan = compile_request(REQUEST, fail_first=True)
        run = self.runtime.start(plan, RECORDS)
        self.assertEqual(self.runtime.tick(run)['status'], 'retrying')
        self.assertEqual(self.runtime.tick(run)['tasks'][2]['attempts'], 1)
        self.runtime.close()
        self.runtime = Runtime(self.path, lambda: self.now[0])
        self.now[0] += 2
        result = self.runtime.tick(run)
        self.assertEqual(result['status'], 'waiting')
        self.assertEqual(next(t for t in result['tasks'] if t['id'] == 'summarize')['attempts'], 2)
        self.assertEqual(next(t for t in result['tasks'] if t['id'] == 'load')['attempts'], 1)

    def test_exhausted_retry_then_manual_recovery(self):
        plan = compile_request(REQUEST, fail_first=True)
        plan['tasks'][2]['max_attempts'] = 1
        run = self.runtime.start(plan, RECORDS)
        self.assertEqual(self.runtime.tick(run)['status'], 'failed')
        self.runtime.retry(run, 'summarize')
        original = self.runtime._execute
        def repaired(r, t, i, records, attempt):
            return original(r, t, i, records, 2)
        with patch.object(self.runtime, '_execute', side_effect=repaired):
            self.assertEqual(self.runtime.tick(run)['status'], 'waiting')

    def test_effect_and_checkpoint_rollback_together_on_crash(self):
        run = self.runtime.start(self.plan, RECORDS)
        self.runtime.tick(run)
        self.runtime.approve(run, 'publish')
        original = self.runtime._execute
        def crash(r, t, i, records, attempt):
            output = original(r, t, i, records, attempt)
            if t['op'] == 'publish':
                raise RuntimeError('simulated process failure before checkpoint')
            return output
        with patch.object(self.runtime, '_execute', side_effect=crash):
            with self.assertRaises(RuntimeError):
                self.runtime.tick(run)
        self.assertEqual(self.runtime.status(run)['artifacts'], [])
        self.assertEqual(len(self.runtime.tick(run)['artifacts']), 1)

    def test_approval_bound_to_input_digest(self):
        run = self.runtime.start(self.plan, RECORDS)
        self.runtime.tick(run)
        self.runtime.approve(run, 'publish')
        self.runtime.db.execute('UPDATE tasks SET output=? WHERE run_id=? AND id=?', (json.dumps('changed draft'), run, 'draft'))
        state = self.runtime.tick(run)
        self.assertEqual(state['status'], 'waiting')
        self.assertFalse(state['artifacts'])

    def test_capability_and_approval_validation(self):
        for alteration in ['shell', 'no-approval', 'extra-param', 'duplicate']:
            p = deepcopy(self.plan)
            if alteration == 'shell': p['tasks'][0]['op'] = 'shell'
            if alteration == 'no-approval': p['tasks'][-1]['approval'] = False
            if alteration == 'extra-param': p['tasks'][0]['params'] = {'command': 'bad'}
            if alteration == 'duplicate': p['tasks'].append(deepcopy(p['tasks'][0]))
            with self.assertRaises(ValueError): validate(p)

    def test_cycles_and_bad_edge_types_rejected(self):
        p = deepcopy(self.plan)
        p['tasks'][1]['needs'] = ['filter']
        with self.assertRaises(ValueError): validate(p)
        p = deepcopy(self.plan)
        p['tasks'][-1]['needs'] = ['load']
        with self.assertRaises(ValueError): validate(p)

    def test_unknown_language_does_not_silently_compile(self):
        with self.assertRaises(ValueError): compile_request('delete my files')

    def test_input_and_early_approval_validation(self):
        with self.assertRaises(ValueError): self.runtime.start(self.plan, [{'id': 'x', 'priority': True}])
        run = self.runtime.start(self.plan, [])
        with self.assertRaises(ValueError): self.runtime.approve(run, 'publish')
        with self.assertRaises(ValueError): self.runtime.retry(run, 'load')

    def test_stored_plan_hash_verified(self):
        run = self.runtime.start(self.plan, RECORDS)
        self.runtime.db.execute("UPDATE runs SET hash='changed' WHERE id=?", (run,))
        with self.assertRaises(ValueError): self.runtime.tick(run)

    def test_live_planner_output_gets_same_validation(self):
        body = {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(self.plan)}]}]}
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'test-only'}), patch('workflow_foundry.live.request.urlopen', return_value=BytesIO(json.dumps(body).encode())):
            self.assertEqual(compile_live('make a report', 'test'), self.plan)
        invalid = deepcopy(self.plan)
        invalid['tasks'][-1]['approval'] = False
        body['output'][0]['content'][0]['text'] = json.dumps(invalid)
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'test-only'}), patch('workflow_foundry.live.request.urlopen', return_value=BytesIO(json.dumps(body).encode())):
            with self.assertRaises(ValueError): compile_live('make a report', 'test')

    def test_full_demo_artifact(self):
        result = demo(Path(self.tmp.name) / 'demo')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len(result['artifacts']), 1)


if __name__ == '__main__':
    unittest.main()
