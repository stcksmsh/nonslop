"""Counts the verdicts of the replay against what happened live."""
import pickle
import re
from collections import Counter, defaultdict

from family import family, shape

CORRECT = {11, 203, 224, 66, 131, 169, 200, 212, 213, 214, 215}
DOUBTFUL = {183, 218, 4, 9, 10, 102, 142, 165, 170, 187, 196, 222, 171, 201, 209, 216, 85, 139, 58, 95, 149, 113, 126}


def verdict(n):
    return 'correct' if n in CORRECT else 'doubtful' if n in DOUBTFUL else 'false'


def red(text):
    return re.sub(r'[A-Za-z0-9_\-+=]{40,}', '<long>', text)


def main():
    refs = pickle.load(open('ref.pkl', 'rb'))
    ev = pickle.load(open('ev.pkl', 'rb'))
    replay = pickle.load(open('replay.pkl', 'rb'))
    print('events', Counter(e['tool'] for e in ev.values()), 'replayed', len(replay), Counter(j['tool'] for j in replay))
    print('live', Counter(verdict(e['n']) for e in refs), Counter((e['tool'], verdict(e['n'])) for e in refs))
    by = defaultdict(Counter)
    for e in refs:
        by[family(e['res'])][verdict(e['n'])] += 1
    for k, v in sorted(by.items(), key=lambda t: -sum(t[1].values())):
        print('  live', k, sum(v.values()), dict(v))
    live = {e['id']: e['n'] for e in refs}
    now, still, fresh, gone = defaultdict(list), Counter(), defaultdict(list), []
    for j in replay:
        ns = [live[i] for i in j['ids'] if i in live]
        for said in j['said'].values():
            now[j['tool'], family(said)].append(j)
        if ns:
            still[bool(j['said'])] += len(ns)
            if not j['said']:
                gone += ns
        elif j['said']:
            fresh[j['tool'], family(next(iter(j['said'].values())))].append(j)
    print('live refusals: refused again', still[True], 'not', still[False], sorted(gone))
    for k, v in sorted(now.items(), key=lambda t: -len(t[1])):
        print('  now', len(v), 'calls', sum(len(j['ids']) for j in v), k)
    print('FRESH (passed live, refused now)')
    for k, v in sorted(fresh.items(), key=lambda t: -len(t[1])):
        print('  ', len(v), k, dict(Counter(shape(j['given'].get('command', '')) for j in v)) if k[1] == 'name' else '')
    pickle.dump(dict(fresh), open('fresh.pkl', 'wb'))


if __name__ == '__main__':
    main()
