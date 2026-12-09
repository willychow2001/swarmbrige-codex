"""Read-only local progress display. Does not start the daemon or providers."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import time


def snapshot(database, run_id=None):
    with sqlite3.connect(database.resolve().as_uri()+'?mode=ro', uri=True, timeout=3) as db:
        runs = [json.loads(row[0]) for row in db.execute('SELECT data FROM runs')]
        runs = sorted((r for r in runs if not r['id'].startswith('__')), key=lambda r:r['created_at'], reverse=True)
        run = next((r for r in runs if run_id is None or r['id']==run_id), None)
        if run is None:
            raise ValueError('No matching run')
        tasks = [json.loads(row[0]) for row in db.execute('SELECT data FROM tasks WHERE run_id=? ORDER BY rowid',(run['id'],))]
        profiles = [dict(zip(('id','status','task'), row)) for row in db.execute('SELECT id,status,task_id FROM profiles')]
        events = list(reversed(db.execute('SELECT seq,event_type,task_id,payload FROM events WHERE run_id=? ORDER BY seq DESC LIMIT 100',(run['id'],)).fetchall()))
    visible = {'privacy_checked','cleanup_verified','integrated','check_result','task_failed','run_failed','run_completed','run_cancelled'}
    milestones = []
    for seq, kind, task, raw in events:
        if kind not in visible:
            continue
        payload = json.loads(raw)
        detail = payload.get('error') or payload.get('telemetry') or payload.get('outcome') or ''
        if kind == 'check_result':
            detail = 'exit=' + str(payload.get('exit_code'))
        if kind == 'cleanup_verified':
            detail = 'verified=' + str(payload.get('verified'))
        milestones.append(f'{seq}: {task or "run"} | {kind} | {detail}')
    return run, tasks, profiles, milestones[-8:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, default=Path(__file__).resolve().parents[1]/'.runtime'/'service')
    parser.add_argument('--run')
    parser.add_argument('--watch', action='store_true', help='Refresh every 3 seconds; Ctrl+C stops only this display')
    args = parser.parse_args()
    try:
        while True:
            run, tasks, profiles, events = snapshot(args.home/'state.sqlite3', args.run)
            if args.watch:
                print('\x1b[2J\x1b[H', end='')
            print('Swarmbridge | '+datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S HKT'))
            print('Phase 0: PASS | Phase 1: headless core | Phase 2 dashboard: pending')
            print(f'Run {run["id"]}: {run["status"]}')
            print('Objective: '+run.get('objective','')[:140])
            if run.get('error'):
                print('Reason: '+run['error'])
            print('\nTASK                      PROVIDER   STATUS')
            for task in tasks:
                print(f'{task["id"]:<25} {(task.get("provider") or "-"):<10} {task["status"]}')
            print('\nPROFILE                   STATE         TASK')
            for profile in profiles:
                print(f'{profile["id"]:<25} {profile["status"]:<13} {profile["task"] or "-"}')
            print('\nRECENT MILESTONES\n'+'\n'.join(events))
            if run['status'] == 'completed':
                print('\nReview bundle: '+run.get('metadata',{}).get('bundle_path','not recorded'))
            if not args.watch:
                break
            print('\nRefreshing every 3 seconds. Ctrl+C closes the display only.', flush=True)
            time.sleep(3)
    except KeyboardInterrupt:
        print('\nDisplay stopped. Workers were not cancelled.')


if __name__=='__main__':
    main()
