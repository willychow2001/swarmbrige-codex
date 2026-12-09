"""Container-only, stdlib native-provider bridge. Stdout is a sanitized NDJSON API."""
from __future__ import annotations

import collections
import json
import math
import os
from pathlib import Path, PurePosixPath
import queue
import re
import signal
import subprocess
import sys
import threading
import time

MAX_LINE = 1048576
REPO = Path('/workspace/repo')
CACHES = (Path('/home/node/.codex/auth.json'),
          Path('/home/node/.gemini/antigravity-cli/antigravity-oauth-token'))
_JOB_DEADLINE = None


class WorkerError(RuntimeError):
    """Only fixed diagnostic labels belong in this exception."""


class Redactor:
    def __init__(self, caches=CACHES):
        self.caches, self.stamps, self.secrets = caches, {}, set()

    def refresh(self):
        for path in self.caches:
            try:
                stamp = (path.stat().st_mtime_ns, path.stat().st_size)
                if self.stamps.get(path) == stamp:
                    continue
                value = json.loads(path.read_text(encoding='utf-8'))
                self.stamps[path] = stamp
                self._collect(value)
            except (OSError, ValueError):
                continue

    def _collect(self, value):
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = re.sub('[^a-z]', '', key.lower())
                if normalized in {'accesstoken', 'refreshtoken', 'idtoken', 'apikey'}:
                    if isinstance(child, str) and child:
                        self.secrets.add(child)
                self._collect(child)
        elif isinstance(value, list):
            for child in value:
                self._collect(child)

    def text(self, value):
        self.refresh()
        for secret in sorted(self.secrets, key=len, reverse=True):
            value = value.replace(secret, '[REDACTED]')
        value = re.sub(r'(?i)Bearer\s+[^\s"\x1b]+', 'Bearer [REDACTED]', value)
        return re.sub(r'\b(?:sk-[A-Za-z0-9_-]+|ya29\.[A-Za-z0-9._-]+)', '[REDACTED]', value)

    def clean(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.clean(item) for item in value]
        if isinstance(value, dict):
            return {self.text(str(key)): self.clean(item) for key, item in value.items()}
        return value


class Output:
    def __init__(self, redactor=None, stream=None):
        self.redactor, self.stream = redactor or Redactor(), stream or sys.stdout

    def send(self, value):
        self.stream.write(json.dumps(self.redactor.clean(value), ensure_ascii=True) + '\n')
        self.stream.flush()

    def event(self, event_type, **payload):
        self.send(dict(type='event', event_type=event_type, payload=payload))


def read_lines(stream, inbox):
    try:
        while True:
            line = stream.readline(MAX_LINE + 1)
            if not line:
                inbox.put(None)
                return
            if len(line) > MAX_LINE:
                raise WorkerError('protocol_line_too_large')
            value = json.loads(line)
            if not isinstance(value, dict):
                raise WorkerError('protocol_object_required')
            inbox.put(value)
    except (OSError, ValueError, WorkerError):
        inbox.put({'_invalid': True})


def take(inbox, deadline):
    while time.monotonic() < deadline:
        try:
            value = inbox.get(timeout=min(.2, max(.001, deadline-time.monotonic())))
        except queue.Empty:
            continue
        if value is None:
            raise WorkerError('protocol_eof')
        if value.get('_invalid'):
            raise WorkerError('invalid_protocol')
        return value
    raise WorkerError('job_timeout')


def stop_group(proc):
    for sig, grace in ((signal.SIGTERM, .5), (signal.SIGKILL, .1)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    # Signal descendants even when the direct child has already exited.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Native:
    def __init__(self, argv, repo, deadline):
        self.deadline = deadline
        self.proc = subprocess.Popen(argv, cwd=repo, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding='utf-8', start_new_session=True)
        self.inbox = queue.Queue()
        self.saved = collections.deque()
        self.serial = 0
        threading.Thread(target=read_lines, args=(self.proc.stdout, self.inbox), daemon=True).start()

    def send(self, value):
        self.proc.stdin.write(json.dumps(value)+'\n')
        self.proc.stdin.flush()

    def request(self, method, params):
        self.serial += 1
        ident = self.serial
        self.send(dict(id=ident, method=method, params=params))
        while True:
            event = take(self.inbox, self.deadline)
            if event.get('id') == ident and 'method' not in event:
                if 'error' in event:
                    raise WorkerError('native_rpc_error')
                return event.get('result', {})
            self.saved.append(event)

    def event(self):
        if time.monotonic() >= self.deadline:
            raise WorkerError('job_timeout')
        return self.saved.popleft() if self.saved else take(self.inbox, self.deadline)

    def close(self):
        stop_group(self.proc)


def obj(properties):
    return dict(type='object', properties=properties, required=list(properties), additionalProperties=False)


STR = {'type': 'string'}
TOOLS = {
    'swarm_submit_plan': obj({'tasks': {'type':'array', 'items':obj({
        'id': STR, 'objective': STR, 'provider': STR,
        'depends_on': {'type':'array','items':STR}, 'paths': {'type':'array','items':STR}})}}),
    'swarm_state': obj({}),
    'swarm_message': obj({'task_id':STR, 'text':STR}),
    'swarm_wait': obj({'after':{'type':'integer'}}),
    'swarm_finish': obj({'summary':STR}),
}
REVIEW_SCHEMA = obj({'verdict': {'type':'string','enum':['accept','reject']},
                     'findings': {'type':'array','items':STR}, 'summary': STR})


def validate_schema(value, schema):
    kind = schema['type']
    if kind == 'object':
        if not isinstance(value, dict) or set(value) != set(schema['properties']):
            raise WorkerError('tool_arguments_invalid')
        for key, child in value.items():
            validate_schema(child, schema['properties'][key])
    elif kind == 'array':
        if not isinstance(value, list):
            raise WorkerError('tool_arguments_invalid')
        for child in value:
            validate_schema(child, schema['items'])
    elif kind == 'string' and not isinstance(value, str):
        raise WorkerError('tool_arguments_invalid')
    elif kind == 'integer':
        # JSON Schema integer includes numerically integral JSON numbers (1.0).
        if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value) or int(value) != value:
            raise WorkerError('tool_arguments_invalid')
    if 'enum' in schema and value not in schema['enum']:
        raise WorkerError('tool_arguments_invalid')


def callback(params, thread, turn, started, seen):
    call = params.get('callId')
    if (params.get('threadId') != thread or params.get('turnId') != turn
            or not call or call not in started or call in seen
            or params.get('namespace') is not None):
        raise WorkerError('callback_correlation_failed')
    name = params.get('tool')
    if name not in TOOLS:
        raise WorkerError('undeclared_tool')
    validate_schema(params.get('arguments'), TOOLS[name])
    item = started[call]
    if item.get('tool') != name or item.get('arguments') != params['arguments']:
        raise WorkerError('callback_item_mismatch')
    seen.add(call)
    return call, name, params['arguments']


def prompt_for(request):
    role = request['role']
    text = (f"Role: {role}. Objective: {request['objective']}\n"
            f"Base commit: {request['base_commit']}\nAllowed paths (prefixes): "
            f"{json.dumps(request['paths'])}. Empty means repository-wide.\n"
            f"Requested checks (argv): {json.dumps(request['checks'])}\n"
            "Read and respect repository AGENTS.md. Do not access credentials or home profiles. "
            "Keep all work inside /workspace/repo. Never change Git configuration or hooks.\n")
    if role == 'coordinator':
        return text + 'Coordinate only using declared swarm tools. End with a concise summary.'
    if role == 'review':
        return text + ('Do not modify any file or commit. Return only JSON matching: '
                       + json.dumps(REVIEW_SCHEMA))
    return text + 'Implement the objective within allowed paths, run the requested checks, and finish with a concise plain summary.'


def run_codex(request, repo, deadline, output, host):
    native = Native(['codex','-c','cli_auth_credentials_store="file"',
        '-c','analytics.enabled=false','-c','feedback.enabled=false',
        '-c','otel.exporter="none"','-c','otel.trace_exporter="none"',
        '-c','otel.metrics_exporter="none"','app-server'], repo, deadline)
    try:
        native.request('initialize', {'clientInfo':{'name':'swarmbridge','version':'1'},
                                     'capabilities':{'experimentalApi':True}})
        native.send({'method':'initialized'})
        cursor, found = None, False
        for _ in range(20):
            listing = native.request('model/list', dict(limit=100, **({'cursor':cursor} if cursor else {})))
            found = found or any(m.get('model') == request['model'] and not m.get('hidden') for m in listing.get('data', []))
            cursor = listing.get('nextCursor')
            if not cursor:
                break
        else:
            raise WorkerError('model_pagination_limit')
        if not found:
            raise WorkerError('configured_model_unavailable')
        params = dict(model=request['model'], cwd=str(repo), approvalPolicy='never',
            # Docker is the isolation boundary. Nested Linux sandboxing requires
            # capabilities deliberately absent from these containers.
            sandbox='danger-full-access',
            ephemeral=True)
        coordinator = request['role'] == 'coordinator'
        if coordinator:
            params['dynamicTools'] = [dict(type='function',name=name,
                description='Host orchestration operation '+name,inputSchema=schema)
                for name,schema in TOOLS.items()]
        result = native.request('thread/start', params)
        if result.get('model') != request['model']:
            raise WorkerError('model_provenance_mismatch')
        output.event('model_verified', provider='codex', model=request['model'])
        thread = result['thread']['id']
        start = native.request('turn/start', dict(threadId=thread,
            input=[{'type':'text','text':prompt_for(request)}]))
        turn = start['turn']['id']
        started, seen, messages, rejected = {}, set(), [], 0
        while True:
            event = native.event()
            method, params = event.get('method'), event.get('params',{})
            if method and 'id' in event:
                try:
                    if not coordinator or method != 'item/tool/call':
                        raise WorkerError('unexpected_native_request')
                    call, name, arguments = callback(params,thread,turn,started,seen)
                    output.send(dict(type='tool_call',id=call,name=name,arguments=arguments))
                    response = take(host,deadline)
                    if response.get('op') != 'tool_result' or response.get('id') != call:
                        raise WorkerError('host_callback_mismatch')
                    native.send({'id':event['id'],'result':{'success':True,'contentItems':[
                        {'type':'inputText','text':json.dumps(response.get('result'))}]}})
                except WorkerError as exc:
                    if str(exc) == 'tool_arguments_invalid' and rejected < 3:
                        rejected += 1
                        seen.add(params.get('callId'))
                        output.event('tool_rejected', reason='invalid_arguments', name=params.get('tool'))
                        native.send({'id':event['id'],'result':{'success':False,'contentItems':[
                            {'type':'inputText','text':'Arguments do not match the declared schema. Retry with exactly the declared fields and types.'}]}})
                        continue
                    native.send({'id':event['id'],'error':{'code':-32601,'message':'Request denied'}})
                    raise
                continue
            if method == 'error':
                raise WorkerError('provider_error')
            if method in ('item/started','item/completed','item/agentMessage/delta'):
                if params.get('threadId') != thread or params.get('turnId') != turn:
                    raise WorkerError('native_event_scope_mismatch')
            if method == 'item/agentMessage/delta':
                delta = params.get('delta')
                if isinstance(delta,str):
                    output.event('message_delta',text=delta)
            elif method in ('item/started','item/completed'):
                item = params.get('item',{})
                kind = item.get('type')
                if coordinator and kind not in ('userMessage','agentMessage','reasoning','plan',
                        'contextCompaction','dynamicToolCall','functionCallOutput'):
                    raise WorkerError('coordinator_builtin_tool_forbidden')
                if kind == 'dynamicToolCall' and method == 'item/started':
                    if not coordinator or not item.get('id') or item['id'] in started:
                        raise WorkerError('unexpected_dynamic_tool')
                    started[item['id']] = item
                if kind == 'agentMessage' and method == 'item/completed':
                    messages.append(item.get('text',''))
                elif kind not in ('userMessage','agentMessage','reasoning','plan','contextCompaction'):
                    output.event('tool_progress', provider='codex', kind=kind, status=method)
            elif method == 'turn/completed':
                terminal = params.get('turn',{})
                if params.get('threadId') != thread or terminal.get('id') != turn:
                    raise WorkerError('terminal_scope_mismatch')
                if terminal.get('status') != 'completed' or terminal.get('error'):
                    raise WorkerError('native_turn_failed')
                return messages[-1] if messages else ''
    finally:
        native.close()


def terminal_text(text):
    # Remove terminal escape sequences, never persist or emit the capture.
    return re.sub(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))', '', text)


def telemetry_off(text):
    text = terminal_text(text)
    if re.search(r'(?i)sign in|log in|onboarding|accept.{0,20}terms|Enable Telemetry\s+on\b', text):
        return False
    return bool(re.search(r'Enable Telemetry[ \t\r\n]+off\b', text))


def verify_gemini_privacy(repo, deadline):
    import pty
    import select
    import fcntl
    import struct
    import termios
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 160, 0, 0))
    proc = None
    capture = bytearray()
    try:
        env = dict(os.environ, TERM='xterm-256color', COLUMNS='160', LINES='40')
        proc = subprocess.Popen(['agy'],cwd=repo,stdin=slave,stdout=slave,stderr=slave,env=env,
                                start_new_session=True)
        os.close(slave)
        slave = None

        def collect(seconds):
            until = min(deadline, time.monotonic()+seconds)
            while time.monotonic() < until:
                if select.select([master],[],[],min(.1, max(.001,until-time.monotonic())))[0]:
                    try:
                        chunk = os.read(master,65536)
                    except OSError:
                        raise WorkerError('privacy_tui_closed') from None
                    capture.extend(chunk)
                    if len(capture) > MAX_LINE:
                        raise WorkerError('privacy_capture_limit')
                if proc.poll() is not None:
                    raise WorkerError('privacy_tui_closed')

        collect(6)
        startup = terminal_text(capture.decode('utf-8','replace'))
        if re.search(r'(?i)sign in|log in|onboarding|accept.{0,20}terms',startup):
            raise WorkerError('privacy_login_or_onboarding')
        # Commands and search are distinct writes. Never send a selection/toggle.
        os.write(master,b'/config\r')
        collect(2)
        capture.clear()
        os.write(master,b'telemetry')
        collect(2)
        if not telemetry_off(capture.decode('utf-8','replace')):
            raise WorkerError('telemetry_off_not_verified')
    finally:
        if proc:
            for _ in range(2):
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
            stop_group(proc)
        os.close(master)
        if slave is not None:
            os.close(slave)


def parse_agy(event, model, initialized):
    name = event.get('event')
    if name == 'init':
        if initialized or event.get('init',{}).get('model') != model:
            raise WorkerError('model_provenance_mismatch')
        return 'init', event['init']
    if not initialized:
        raise WorkerError('missing_init')
    if name == 'step_update' and isinstance(event.get(name),dict):
        return name, event[name]
    if name == 'result' and isinstance(event.get(name),dict):
        if event[name].get('status') != 'SUCCESS':
            raise WorkerError('native_turn_failed')
        return name, event[name]
    raise WorkerError('unsupported_native_event')


def agy_answer(body, role, messages):
    if role == 'review':
        # --json-schema places the authoritative value in terminal
        # result.structured_output, not necessarily in streamed text deltas.
        structured = body.get('structured_output')
        if structured is None:
            raise WorkerError('missing_structured_review')
        try:
            validate_schema(structured, REVIEW_SCHEMA)
        except WorkerError:
            raise WorkerError('invalid_structured_review') from None
        return json.dumps(structured)
    response = body.get('response')
    return response if isinstance(response, str) and response else ''.join(messages)


def run_agy(request, repo, deadline, output, host):
    if request['role'] == 'coordinator':
        raise WorkerError('gemini_coordinator_unsupported')
    verify_gemini_privacy(repo,deadline)
    output.event('privacy_checked', provider='gemini', telemetry='off')
    listing = subprocess.run(['agy','models'], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=max(.001,min(30,deadline-time.monotonic())))
    models = terminal_text(listing.stdout.decode('utf-8','replace'))
    if listing.returncode or not re.search(r'(?<![\w-])'+re.escape(request['model'])+r'(?![\w-])', models):
        raise WorkerError('configured_model_unavailable')
    # Plan mode can auto-deny the CLI's structured-output submission tool.
    # Review write protection is enforced by the Docker mount, not CLI mode.
    argv = ['agy','--model',request['model'],'--mode','auto','-p',prompt_for(request),
        '--output-format','stream-json']
    if request['role']=='review':
        argv += ['--json-schema',json.dumps(REVIEW_SCHEMA)]
    native = Native(argv,repo,deadline)
    initialized, terminal, messages, answer = False, False, [], ''
    try:
        while True:
            try:
                event = native.event()
            except WorkerError as exc:
                if str(exc)=='protocol_eof' and terminal:
                    break
                raise
            if terminal:
                raise WorkerError('events_after_terminal')
            name, body = parse_agy(event,request['model'],initialized)
            if name == 'init':
                initialized = True
                output.event('model_verified',provider='gemini',model=request['model'])
            elif name == 'step_update':
                delta = body.get('text_delta')
                if body.get('step_type') == 'agent_response' and isinstance(delta,str):
                    messages.append(delta)
                    output.event('message_delta',text=delta)
                if body.get('tool_name') or body.get('step_type')=='tool':
                    output.event('tool_progress',provider='gemini',name=body.get('tool_name','tool'))
            else:
                terminal = True
                if request['role']=='review':
                    output.event('review_envelope', structured_present='structured_output' in body,
                        structured_type=type(body.get('structured_output')).__name__)
                answer = agy_answer(body, request['role'], messages)
        if native.proc.wait(timeout=max(.001, deadline-time.monotonic())) != 0:
            raise WorkerError('native_exit_failed')
        return answer
    finally:
        native.close()


def git(repo, *args):
    remaining = 30 if _JOB_DEADLINE is None else min(30,_JOB_DEADLINE-time.monotonic())
    if remaining <= 0:
        raise WorkerError('job_timeout')
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    proc = subprocess.run(['git','-c','core.hooksPath='+os.devnull,'-c','commit.gpgsign=false',
        '-c','user.name=Swarmbridge','-c','user.email=swarmbridge@localhost',*args],
        cwd=repo,env=env,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=remaining)
    if proc.returncode:
        raise WorkerError('git_operation_failed')
    return proc.stdout


def validate_path(path, allowed):
    parsed = PurePosixPath(path)
    if (not path or parsed.is_absolute() or '\\' in path or ':' in path
            or any(part == '..' or part.lower() == '.git' for part in parsed.parts)):
        raise WorkerError('unsafe_candidate_path')
    if allowed and not any(path == prefix or path.startswith(prefix.rstrip('/')+'/') for prefix in allowed):
        raise WorkerError('candidate_outside_allowed_paths')


def assert_readonly(repo, original_head):
    if git(repo,'rev-parse','HEAD').strip() != original_head or git(repo,'status','--porcelain','--untracked-files=all'):
        raise WorkerError('readonly_workspace_modified')


def make_candidate(repo, base, allowed, bundle):
    # Called only for a disposable repository clone, after the provider exits.
    if repo.is_symlink() or (repo/'.git').is_symlink() or not (repo/'.git').is_dir():
        raise WorkerError('candidate_repository_not_plain_clone')
    actual_root = git(repo,'rev-parse','--show-toplevel').decode().strip()
    if Path(actual_root).resolve() != repo.resolve():
        raise WorkerError('candidate_repository_root_changed')
    if not re.fullmatch(r'[0-9a-fA-F]{40,64}',base):
        raise WorkerError('invalid_base_commit')
    git(repo,'cat-file','-e',base+'^{commit}')
    # Mixed reset also clears a resolved cherry-pick state while preserving the
    # working files. The host reviews the cumulative delta from this exact base.
    git(repo,'reset','--mixed',base)
    git(repo,'add','-A','--','.')
    paths = git(repo,'diff','--cached','--name-only','-z',base).decode('utf-8').split('\0')
    paths = [path for path in paths if path]
    if not paths:
        raise WorkerError('candidate_has_no_changes')
    if len(paths)>1000:
        raise WorkerError('candidate_file_limit')
    for path in paths:
        validate_path(path,allowed)
        current = repo / path
        for parent in (current, *current.parents):
            if parent == repo:
                break
            if parent.is_symlink():
                raise WorkerError('candidate_symlink')
    for entry in git(repo,'ls-files','--stage','-z').split(b'\0'):
        if entry and entry.split(b' ',1)[0] in (b'120000',b'160000'):
            raise WorkerError('candidate_symlink_or_gitlink')
    git(repo,'commit','-m','Swarmbridge candidate')
    commit = git(repo,'rev-parse','HEAD').decode().strip()
    git(repo,'bundle','create',str(bundle),'HEAD')
    return commit


def parse_review(text):
    try:
        value = json.loads(text.strip())
        validate_schema(value,REVIEW_SCHEMA)
        return value
    except (ValueError,WorkerError):
        raise WorkerError('invalid_review_result') from None


def validate_request(request):
    if not isinstance(request,dict):
        raise WorkerError('invalid_request')
    if request.get('provider') not in ('codex','gemini','agy') or request.get('role') not in ('coordinator','implement','repair','review'):
        raise WorkerError('unsupported_provider_or_role')
    for key in ('model','objective','run_id','task_id','base_commit'):
        if not isinstance(request.get(key),str) or not request[key]:
            raise WorkerError('invalid_request')
    if not isinstance(request.get('paths'),list) or not all(isinstance(p,str) for p in request['paths']):
        raise WorkerError('invalid_paths')
    for path in request['paths']:
        validate_path(path,[])
    if not isinstance(request.get('checks'),list) or not all(isinstance(c,list) and c and all(isinstance(a,str) for a in c) for c in request['checks']):
        raise WorkerError('invalid_checks')
    if not isinstance(request.get('metadata',{}),dict):
        raise WorkerError('invalid_metadata')
    timeout = request.get('metadata',{}).get('timeout_seconds',300)
    if not isinstance(timeout,(int,float)) or isinstance(timeout,bool) or not 0 < timeout <= 600:
        raise WorkerError('invalid_job_timeout')
    return timeout


def main():
    global _JOB_DEADLINE
    output, host = Output(), queue.Queue()
    threading.Thread(target=read_lines,args=(sys.stdin,host),daemon=True).start()
    try:
        if sys.platform == 'linux':
            def terminated(signum, frame):
                raise WorkerError('worker_terminated')
            signal.signal(signal.SIGTERM,terminated)
        first = take(host,time.monotonic()+30)
        if first.get('op') != 'start':
            raise WorkerError('start_required')
        request = first.get('request')
        timeout = validate_request(request)
        if sys.platform != 'linux' or Path.home() != Path('/home/node'):
            raise WorkerError('dedicated_linux_container_required')
        deadline = time.monotonic()+timeout
        _JOB_DEADLINE = deadline
        original_head = git(REPO,'rev-parse','HEAD').strip()
        if git(REPO,'status','--porcelain','--untracked-files=all'):
            raise WorkerError('initial_workspace_not_clean')
        if original_head.decode() != request['base_commit']:
            raise WorkerError('base_commit_mismatch')
        runner = run_codex if request['provider']=='codex' else run_agy
        summary = runner(request,REPO,deadline,output,host)
        if time.monotonic() >= deadline:
            raise WorkerError('job_timeout')
        result = dict(type='result',ok=True,summary=summary)
        if request['role'] in ('implement','repair'):
            result['commit'] = make_candidate(REPO,request['base_commit'],request['paths'],Path('/workspace/candidate.bundle'))
            result['artifact'] = 'candidate.bundle'
        else:
            assert_readonly(REPO,original_head)
            if request['role']=='review':
                result['review'] = parse_review(summary)
                result['summary'] = result['review']['summary']
        output.send(result)
        # Keep the owned container alive for bounded trusted artifact extraction.
        # A terminal model result does not release the profile or workspace.
        try:
            take(host, time.monotonic()+30)
        except BaseException:
            pass
        return 0
    except BaseException as exc:
        # Provider exception strings, OS paths and account metadata never escape.
        reason = str(exc) if isinstance(exc,WorkerError) else 'worker_internal_error'
        output.send(dict(type='result',ok=False,summary='Worker failed',error=reason))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
