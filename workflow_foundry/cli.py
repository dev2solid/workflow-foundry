import argparse
import json
from pathlib import Path
import sys
from .plan import compile_request
from .runtime import Runtime
from .live import compile_live

REQUEST = 'summarize tickets with priority at least 3, draft a report, ask for approval, publish'
RECORDS = [{'id': 'T-101', 'priority': 5}, {'id': 'T-102', 'priority': 2}, {'id': 'T-103', 'priority': 3}]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n')


def demo(out):
    out.mkdir(parents=True, exist_ok=True)
    now = [1000.0]
    runtime = Runtime(out / 'workflow.db', clock=lambda: now[0])
    try:
        plan = compile_request(REQUEST, fail_first=True)
        save(out / 'plan.json', plan)
        run = runtime.start(plan, RECORDS)
        first = runtime.tick(run)
        assert first['status'] == 'retrying'
        save(out / '01-retry-checkpoint.json', first)
    finally:
        runtime.close()
    # Reopen the database to demonstrate a real process-boundary recovery.
    now[0] += 2
    runtime = Runtime(out / 'workflow.db', clock=lambda: now[0])
    try:
        waiting = runtime.tick(run)
        assert waiting['status'] == 'waiting' and not waiting['artifacts']
        save(out / '02-awaiting-approval.json', waiting)
        # Explicitly scripted approval for this synthetic local-only demo.
        runtime.approve(run, 'publish')
        completed = runtime.tick(run)
        assert completed['status'] == 'completed' and len(completed['artifacts']) == 1
        runtime.tick(run)
        assert len(runtime.status(run)['artifacts']) == 1
        save(out / '03-completed.json', completed)
        (out / 'report.txt').write_text(completed['artifacts'][0]['content'])
        print('Compiled → transient failure → reopened checkpoint → approval pause → one local artifact')
        print(f'Run: {run}\nArtifacts: {out}')
        return completed
    finally:
        runtime.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Compile bounded requests into durable, approval-gated workflows.')
    commands = parser.add_subparsers(dest='command', required=True)
    d = commands.add_parser('demo')
    d.add_argument('--out', type=Path, default=Path('runs/demo'))
    c = commands.add_parser('compile')
    c.add_argument('request')
    c.add_argument('--model', help='Optional OpenAI model ID, makes one paid request')
    c.add_argument('--out', type=Path, default=Path('runs/plan.json'))
    for name in ('start', 'resume', 'status', 'approve', 'retry'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--db', type=Path, default=Path('runs/workflow.db'))
        if name == 'start':
            cmd.add_argument('--plan', type=Path, required=True)
            cmd.add_argument('--input', type=Path, required=True)
        else:
            cmd.add_argument('run')
        if name in ('approve', 'retry'):
            cmd.add_argument('task')
    args = parser.parse_args(argv)
    runtime = None
    try:
        if args.command == 'demo':
            demo(args.out)
            return 0
        if args.command == 'compile':
            plan = compile_live(args.request, args.model) if args.model else compile_request(args.request)
            save(args.out, plan)
            print(f'Validated plan: {args.out}')
            return 0
        runtime = Runtime(args.db)
        if args.command == 'start':
            run = runtime.start(json.loads(args.plan.read_text()), json.loads(args.input.read_text()))
            result = runtime.tick(run)
        elif args.command == 'resume':
            result = runtime.tick(args.run)
        elif args.command in ('approve', 'retry'):
            getattr(runtime, args.command)(args.run, args.task)
            result = runtime.tick(args.run)
        else:
            result = runtime.status(args.run)
        print(json.dumps(result, indent=2))
        return 1 if result['status'] == 'failed' else 0
    except (ValueError, OSError, TypeError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    finally:
        if runtime:
            runtime.close()
