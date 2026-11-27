"""Source relationship decoding and activity-on-node CPM in working-day offsets."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
import re


def _summary_leaf_groups(rows):
    """Map small WBS summary IDs (<= 15 leaves) to their non-summary, non-milestone leaf IDs."""
    non_summary = [r for r in rows if not r.get("summary") and not r.get("milestone")]
    by_phase = defaultdict(list)
    for r in non_summary:
        phase = (r.get("phase") or "").strip().casefold()
        if phase:
            by_phase[phase].append(r["id"])

    groups = {}
    for idx, row in enumerate(rows):
        if not row.get("summary"):
            continue
        name = (row.get("name") or "").strip().casefold()
        leaves = list(by_phase.get(name, [])) if name else []
        if not leaves:
            phase = (row.get("phase") or "").strip().casefold()
            contiguous = []
            for nxt in rows[idx + 1 :]:
                if nxt.get("summary"):
                    break
                if not nxt.get("milestone") and (
                    not phase or (nxt.get("phase") or "").strip().casefold() == phase
                ):
                    contiguous.append(nxt["id"])
            leaves = contiguous
        if 1 <= len(leaves) <= 15 and not (idx == 0 and len(leaves) == len(non_summary)):
            groups[row["id"]] = leaves
    return groups


def _parse_pred_token(row, token, relation_text, by_id, names):
    pred = token.strip()
    relation = "FS"
    lag = 0
    if row.get("relation"):
        ids = names.get(pred.casefold(), [])
        pred = ids[0] if len(ids) == 1 else None
        match = re.fullmatch(
            r"(FS|SS|FF|SF)([+-]\d+)?(?: days?)?", relation_text.strip()
        )
        if match:
            relation, lag = match[1], int(match[2] or 0)
        else:
            pred = None
    elif parenthesized := re.fullmatch(
        r"(.+?)\s+\((FS|SS|FF|SF)(?:([+-]\d+)d)?\)", pred, re.I
    ):
        pred, rel, offset = parenthesized.groups()
        relation, lag = rel.upper(), int(offset or 0)
    elif pred not in by_id:
        match = re.fullmatch(
            r"(\d+)(FS|SS|FF|SF|TI|II|TT|IT)([+-]\d+)?(?:\s*(?:days?|dias?d?))?",
            pred,
            re.I,
        )
        if match:
            pred, rel, offset = match.groups()
            relation = {"TI": "FS", "II": "SS", "TT": "FF", "IT": "SF"}.get(
                rel.upper(), rel.upper()
            )
            lag = int(offset or 0)
    return pred, relation, lag


def source_edges(rows):
    by_id = {r["id"]: r for r in rows}
    names = defaultdict(list)
    for r in rows:
        names[r["name"].casefold()].append(r["id"])
    summary_leaves = _summary_leaf_groups(rows)

    parsed = []
    internal_preds = defaultdict(set)
    internal_succs = defaultdict(set)
    leaf_to_group = {}
    for sid, leaves in summary_leaves.items():
        for lid in leaves:
            leaf_to_group.setdefault(lid, sid)

    for row in rows:
        raw = row.get("predecessors") or ""
        if not raw.strip():
            continue
        is_sum = bool(row.get("summary"))
        if is_sum and row["id"] not in summary_leaves:
            continue
        parts = re.split(r";" if row.get("relation") else r"[;,]", raw)
        relations = (row.get("relation") or "").split(";")
        for i, token in enumerate(parts):
            rel_text = relations[i] if i < len(relations) else ""
            pred, relation, lag = _parse_pred_token(row, token, rel_text, by_id, names)
            parsed.append((row, token, pred, relation, lag, is_sum))
            if (
                not is_sum
                and pred in by_id
                and not by_id[pred].get("summary")
                and pred != row["id"]
            ):
                sid = leaf_to_group.get(row["id"])
                if sid and pred in summary_leaves[sid]:
                    internal_preds[row["id"]].add(pred)
                    internal_succs[pred].add(row["id"])

    initial_of = {
        sid: [lid for lid in leaves if not internal_preds[lid]]
        for sid, leaves in summary_leaves.items()
    }
    terminal_of = {
        sid: [lid for lid in leaves if not internal_succs[lid]]
        for sid, leaves in summary_leaves.items()
    }

    edges, issues, seen = [], [], set()

    def add_edge(p, s, rel, lag):
        key = (p, s, rel, lag)
        if key not in seen:
            seen.add(key)
            edges.append(dict(p=p, s=s, rel=rel, lag=lag))

    for row, token, pred, relation, lag, is_sum in parsed:
        if pred in by_id and by_id[pred].get("stage_lag"):
            lag = int(by_id[pred]["stage_lag"])
        if is_sum:
            inits = initial_of.get(row["id"], [])
            if relation == "FS" and 1 <= len(inits) <= 3 and pred != row["id"]:
                if pred in by_id and not by_id[pred].get("summary"):
                    for il in inits:
                        add_edge(pred, il, "FS", lag)
                elif pred in summary_leaves and 1 <= len(terminal_of[pred]) <= 3:
                    for tl in terminal_of[pred]:
                        for il in inits:
                            add_edge(tl, il, "FS", lag)
            continue
        if (
            pred in summary_leaves
            and relation == "FS"
            and pred != row["id"]
            and 1 <= len(terminal_of[pred]) <= 3
        ):
            for tl in terminal_of[pred]:
                add_edge(tl, row["id"], "FS", lag)
            continue
        if pred not in by_id or by_id[pred].get("summary") or pred == row["id"]:
            issues.append(f"{row['id']} ← {token.strip()} (unresolved or summary)")
            continue
        add_edge(pred, row["id"], relation, lag)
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
