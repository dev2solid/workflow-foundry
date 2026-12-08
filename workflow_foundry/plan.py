"""Validated DAG intermediate representation and a constrained language compiler."""
import hashlib
import json
import re

OPERATORS = {'load', 'filter', 'summarize', 'draft', 'publish'}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate(plan):
    if not isinstance(plan, dict) or set(plan) != {'version', 'tasks'} or type(plan['version']) is not int or plan['version'] != 1:
        raise ValueError('Plan requires version=1 and tasks')
    tasks = plan['tasks']
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 32:
        raise ValueError('Plan must have 1 to 32 tasks')
    known = {}
    required = {'id', 'op', 'needs', 'params', 'max_attempts', 'approval'}
    for task in tasks:
        if not isinstance(task, dict) or set(task) != required:
            raise ValueError('Task fields do not match the IR schema')
        key = task['id']
        if not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}', key) or key in known:
            raise ValueError('Task IDs must be unique simple identifiers')
        if not isinstance(task['op'], str) or task['op'] not in OPERATORS:
            raise ValueError('Operator is not in the capability allowlist')
        if not isinstance(task['needs'], list) or not all(isinstance(n, str) for n in task['needs']) or len(task['needs']) != len(set(task['needs'])):
            raise ValueError('Dependencies must be unique task IDs')
        if type(task['max_attempts']) is not int or not 1 <= task['max_attempts'] <= 5:
            raise ValueError('Retry budget must be 1 to 5 attempts')
        if type(task['approval']) is not bool or (task['op'] == 'publish' and not task['approval']):
            raise ValueError('Publish always requires approval')
        params = task['params']
        if not isinstance(params, dict):
            raise ValueError('params must be an object')
        allowed = {'load': set(), 'filter': {'min_priority'}, 'summarize': {'fail_first'}, 'draft': set(), 'publish': set()}[task['op']]
        if set(params) - allowed:
            raise ValueError('Unknown operator parameter')
        if task['op'] == 'filter' and (type(params.get('min_priority')) is not int or not 1 <= params['min_priority'] <= 5):
            raise ValueError('Filter priority must be an integer from 1 to 5')
        if 'fail_first' in params and type(params['fail_first']) is not bool:
            raise ValueError('fail_first must be boolean')
        known[key] = task
    # Typed edges prevent plans that are acyclic but not executable.
    input_types = {'filter': {'load', 'filter'}, 'summarize': {'load', 'filter'}, 'draft': {'summarize'}, 'publish': {'draft'}}
    for task in tasks:
        if task['op'] == 'load':
            if task['needs']:
                raise ValueError('load cannot have dependencies')
        elif len(task['needs']) != 1 or task['needs'][0] not in known or known[task['needs'][0]]['op'] not in input_types[task['op']]:
            raise ValueError('Dependency output type does not match operator input')
    done, ordered = set(), []
    while len(done) < len(tasks):
        ready = [t for t in tasks if t['id'] not in done and set(t['needs']) <= done]
        if not ready:
            raise ValueError('Workflow contains a dependency cycle')
        for task in ready:
            done.add(task['id'])
            ordered.append(task)
    return {'version': 1, 'tasks': ordered}


def compile_request(text, fail_first=False):
    """A deliberately bounded offline grammar; unsupported requests fail visibly."""
    match = re.fullmatch(r'\s*summarize tickets with priority at least ([1-5]),\s*draft a report,\s*ask for approval,\s*publish[.!]?\s*', text, re.I)
    if not match:
        raise ValueError('Offline grammar: summarize tickets with priority at least N, draft a report, ask for approval, publish (N=1..5). Use --model for AI planning.')
    specs = [('load', 'load', [], {}), ('filter', 'filter', ['load'], {'min_priority': int(match[1])}),
             ('summarize', 'summarize', ['filter'], {'fail_first': fail_first}),
             ('draft', 'draft', ['summarize'], {}), ('publish', 'publish', ['draft'], {})]
    return validate({'version': 1, 'tasks': [{'id': key, 'op': op, 'needs': needs, 'params': params,
                                            'max_attempts': 3, 'approval': op == 'publish'} for key, op, needs, params in specs]})
