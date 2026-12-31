import collections
import glob
import json
import pickle

ev = {}
res = {}
for f in glob.glob('/root/.claude/projects/**/*.jsonl', recursive=True):
    for l in open(f, errors='replace'):
        try:
            o = json.loads(l)
        except ValueError:
            continue
        m = o.get('message') or {}
        c = m.get('content') if isinstance(m, dict) else None
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'tool_use':
                ev.setdefault(b['id'], dict(
                    id=b['id'], tool=b['name'], input=b['input'], cwd=o.get('cwd'), branch=o.get('gitBranch'),
                    sub='/subagents/' in f or bool(o.get('isSidechain')), ts=o.get('timestamp') or '', f=f))
            elif b.get('type') == 'tool_result':
                x = b.get('content')
                if isinstance(x, list):
                    x = '\n'.join(y.get('text', '') for y in x if isinstance(y, dict))
                res[b['tool_use_id']] = (bool(b.get('is_error')), x or '')
for k, e in ev.items():
    e['err'], e['res'] = res.get(k, (False, ''))
pickle.dump(ev, open('/home/user/nonslop/.claude/tmp/main/refusals/ev.pkl', 'wb'))
print(collections.Counter((e['tool'], e['sub']) for e in ev.values()).most_common(30))
E = [e for e in ev.values() if e['err']]
print(len(E), min(e['ts'] for e in ev.values()), max(e['ts'] for e in ev.values()))
c = collections.Counter((e['tool'], e['res'][:75].replace('\n', ' ')) for e in E if 'xit code' not in e['res'][:12])
for k, n in c.most_common(80):
    print(n, k)
