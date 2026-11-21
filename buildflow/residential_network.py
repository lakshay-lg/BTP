"""Source relationship decoding and activity-on-node CPM in working-day offsets."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import re


def source_edges(rows):
    by_id = {r['id']: r for r in rows}
    names = defaultdict(list)
    for r in rows:
        names[r['name'].casefold()].append(r['id'])
    edges, issues = [], []
    for row in rows:
        raw = row.get('predecessors') or ''
        if row['summary'] or not raw.strip():
            continue
        parts = re.split(r';' if row.get('relation') else r'[;,]', raw)
        relations = (row.get('relation') or '').split(';')
        for i, token in enumerate(parts):
            pred = token.strip()
            relation = 'FS'
            lag = 0
            if row.get('relation'):
                ids = names.get(pred.casefold(), [])
                pred = ids[0] if len(ids) == 1 else None
                match = re.fullmatch(r'(FS|SS|FF|SF)([+-]\d+)?(?: days?)?', relations[i].strip() if i < len(relations) else '')
                if match:
                    relation, lag = match[1], int(match[2] or 0)
                else:
                    pred = None
            elif parenthesized := re.fullmatch(r"(.+?)\s+\((FS|SS|FF|SF)(?:([+-]\d+)d)?\)", pred, re.I):
                pred, rel, offset = parenthesized.groups()
                relation, lag = rel.upper(), int(offset or 0)
            elif pred not in by_id:
                match = re.fullmatch(r'(\d+)(FS|SS|FF|SF|TI|II|TT|IT)([+-]\d+)?(?:\s*(?:days?|dias?))?', pred, re.I)
                if match:
                    pred, rel, offset = match.groups()
                    relation = {'TI':'FS','II':'SS','TT':'FF','IT':'SF'}.get(rel.upper(),rel.upper())
                    lag = int(offset or 0)
            if pred not in by_id or by_id[pred]['summary'] or pred == row['id']:
                issues.append(f"{row['id']} ← {token.strip()} (unresolved or summary)")
                continue
            if by_id[pred].get('stage_lag'):
                lag = int(by_id[pred]['stage_lag'])
            edges.append(dict(p=pred, s=row['id'], rel=relation, lag=lag))
    return edges, issues


def network(rows, edges, complete=True):
    nodes = {r['id']: dict(r) for r in rows if not r['summary']}
    incoming = {i: [] for i in nodes}
    outgoing = defaultdict(list)
    for e in edges:
        incoming[e['s']].append(e)
        outgoing[e['p']].append(e)
    try:
        order = list(TopologicalSorter({i:[e['p'] for e in ps] for i,ps in incoming.items()}).static_order())
    except CycleError:
        return dict(error="Cycle in the proposed links. Review the network before scheduling.")
    levels, lanes = {}, defaultdict(int)
    starts, durations = {}, {}
    for i in order:
        r = nodes[i]
        m = re.fullmatch(r'(\d+(?:\.\d+)?)(?:\s*days?)?',str(r.get('duration') or '').strip())
        durations[i] = float(m[1]) if m else None
        levels[i] = max((levels[e['p']]+1 for e in incoming[i]), default=0)
        r.update(x=12+levels[i]*205, y=12+lanes[levels[i]]*70)
        lanes[levels[i]] += 1
    solved = bool(nodes) and complete and all(d is not None for d in durations.values())
    if solved:
        def weight(e):
            a,b = durations[e['p']], durations[e['s']]
            return {'FS':a,'SS':0,'FF':a-b,'SF':-b}[e['rel']] + e['lag']
        for i in order:
            starts[i] = max([0]+[starts[e['p']]+weight(e) for e in incoming[i]])
        finish = max(starts[i]+durations[i] for i in order)
        latest = {}
        for i in reversed(order):
            latest[i] = min([finish-durations[i]]+[latest[e['s']]-weight(e) for e in outgoing[i]])
            nodes[i].update(es=starts[i], ef=starts[i]+durations[i], critical=abs(latest[i]-starts[i])<1e-7)
    return dict(nodes=nodes, edges=edges, solved=solved,
                width=(max(levels.values(), default=0)+1)*205,
                height=max(lanes.values(),default=1)*70+15)
