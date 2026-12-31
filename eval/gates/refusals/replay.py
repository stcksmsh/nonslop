"""Feeds the recorded tool calls to the hooks of a throwaway clone as JSON on stdin. No recorded command is run."""
import json
import os
import pickle
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

D = Path('/home/user/nonslop/.claude/tmp/main/refusals')
SRC = '/home/user/nonslop'
MAIN = D / 'clone'
WORK = MAIN / '.claude/worktrees/w1'
HOME = D / 'home'
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(HOME), "CLAUDE_CODE_ENTRYPOINT": "cli",
       "CLAUDE_CODE_REMOTE": "true", "CLAUDE_PROJECT_DIR": str(MAIN), "LANG": "C.UTF-8",
       "CLAUDE_PLUGIN_ROOT": str(MAIN / 'plugin')}
HOOKS = {'guard': ['plugin/scripts/guard.py'], 'slop': ['plugin/tools/slopstop/slop.py', 'hook', 'pre']}


def mapped(text):
    # one pass with placeholders: the clone's own path starts with SRC and must not be mapped again
    if text == SRC:
        return str(MAIN)
    text = re.sub(re.escape(SRC) + r'/\.claude/worktrees/[\w.-]+', '\0', text)
    text = re.sub(r'((?:cd|pushd|-C)\s+["\']?)' + SRC + r'(?![\w/-])', lambda m: m[1] + '\1', text)
    text = text.replace(SRC + '/', '\1/').replace(SRC, '\2')
    return text.replace('\0', str(WORK)).replace('\1', str(MAIN)).replace('\2', str(D / 'gone' / Path(SRC).name))


def mapped_in(value):
    if isinstance(value, str):
        return mapped(value)
    if isinstance(value, dict):
        return {k: mapped_in(v) for k, v in value.items()}
    return [mapped_in(v) for v in value] if isinstance(value, list) else value


def ask(tool, given, cwd=None, sub=True, hooks=HOOKS):
    where = Path(cwd or WORK)
    while not where.is_dir():
        where = where.parent
    call = {"cwd": str(where), "session_id": "replay", "permission_mode": "default", "hook_event_name": "PreToolUse",
            "tool_name": tool, "tool_input": given}
    if sub:
        call["agent_id"] = "a1"
    said = {}
    for name, args in hooks.items():
        try:
            p = subprocess.run([sys.executable, str(MAIN / args[0]), *args[1:]], input=json.dumps(call), text=True,
                               capture_output=True, env=ENV, cwd=where, timeout=60)
        except subprocess.TimeoutExpired:
            said[name] = 'TIMEOUT'
            continue
        if p.returncode or p.stdout.strip():
            try:
                out = json.loads(p.stdout)['hookSpecificOutput']
                if out.get('permissionDecision') in ('deny', 'ask'):
                    said[name] = out['permissionDecision'] + ': ' + out['permissionDecisionReason']
            except (ValueError, KeyError):
                said[name] = f'rc {p.returncode}: {p.stdout[-200:]} {p.stderr[-300:]}'
    return said


def main():
    ev = pickle.load(open(D / 'ev.pkl', 'rb'))
    seen, jobs = {}, []
    for e in sorted(ev.values(), key=lambda e: e['ts']):
        if e['tool'] not in ('Bash', 'Edit', 'Write'):
            continue
        given = mapped_in(e['input'])
        key = (e['tool'], json.dumps(given, sort_keys=True), mapped(e['cwd'] or ''), e['sub'])
        if key in seen:
            seen[key]['ids'].append(e['id'])
            continue
        seen[key] = job = {'ids': [e['id']], 'tool': e['tool'], 'given': given, 'cwd': key[2], 'sub': e['sub']}
        jobs.append(job)
    def key_of(j):
        return j['tool'], json.dumps(j['given'], sort_keys=True), j['cwd'], j['sub']
    had = {key_of(j): j['said'] for j in pickle.load(open(D / 'replay_old.pkl', 'rb'))}
    print('reused', sum(key_of(j) in had for j in jobs), flush=True)
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else len(jobs)
    with ThreadPoolExecutor(2) as pool:
        for i, (job, said) in enumerate(zip(jobs[:limit], pool.map(
                lambda j: had[key_of(j)] if key_of(j) in had else ask(j['tool'], j['given'], j['cwd'], j['sub']), jobs[:limit]), strict=True)):
            job['said'] = said
            if i % 250 == 0:
                print(i, len(jobs), flush=True)
                pickle.dump(jobs[:i + 1], open(D / 'replay.pkl', 'wb'))
    pickle.dump(jobs[:limit], open(D / 'replay.pkl', 'wb'))
    print('done', limit)


if __name__ == '__main__':
    main()
