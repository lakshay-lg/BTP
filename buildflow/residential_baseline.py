"""Paired-project retrieval baseline. Preserve original task IDs for evidence."""
from collections import Counter, defaultdict
import math
import re

from .boq_source import extract_rows, unit_code
from .boq_source import decimal_value
from .residential_network import network, source_edges
from .residential_view import INDIAN, PROJECTS, published_schedule, selected_projects


from .boq_learning import catalogue, csv_rows


STOP = set('of in and to with work for the by on all providing fixing supply as per including at mm'.split())


def tokens(text):
    text = text.casefold().replace('earth work','earthwork').replace('form work','formwork').replace('shuttering','formwork')
    return set(re.findall(r'[^\W_]+', text)) - STOP


def predict_dice(content, filename, root, scope, exclude=None):
    items = extract_rows(content, filename)
    if len(items) > 500:
        raise ValueError("Use a BOQ with up to 500 measured rows for this baseline")
    queries = [tokens(str(i['description'] or '')) for i in items]
    projects = selected_projects(scope)
    files = catalogue(root, scope)
    candidates = []
    for key in projects:
        if key in {'cumbum', exclude} or (exclude or '').startswith('brickly-') and key.startswith('brickly-'):  # reserved Indian evaluation family
            continue
        chart = published_schedule(root/'residential_schedules/processed', key)
        source = {r['id']:r for r in chart['rows'] if not r['summary'] and not r['milestone']}
        edges, issues = source_edges(chart['rows'])
        examples = [(k,tokens(v['name']),None) for k,v in source.items()]
        for path, paired in files.values():
            if paired != key:
                continue
            for b in csv_rows(path):
                target = b.get('Primavera_Activity_ID') or b.get('Stage_ID')
                if target in source:
                    examples.append((target,tokens(b['Description']),b))
        matches = []
        for query in queries:
            scores = {}
            for task, words, boq in examples:
                overlap = len(query & words)
                score = 2*overlap/(len(query)+len(words)) if overlap else 0
                if score and (task not in scores or score >= scores[task][0]):
                    scores[task] = (score,boq)
            ranked = sorted(scores, key=lambda t:-scores[t][0])
            if ranked and scores[ranked[0]][0] >= 0.50 and (len(ranked)==1 or scores[ranked[0]][0]-scores[ranked[1]][0] >= .08):
                matches.append((ranked[0],*scores[ranked[0]]))
            else:
                matches.append((None,0,None))
        counts = Counter(t for t,_,_ in matches if t)
        mapped = {t for t,n in counts.items() if n==1}
        support = [e for e in edges if e['p'] in mapped and e['s'] in mapped]
        rank = (sum(score for t,score,_ in matches if t in mapped),len(support))
        candidates.append((rank, key, source, matches, support, mapped))
    if not candidates:
        raise ValueError("No eligible paired schedule is available")
    candidates.sort(key=lambda c:c[0], reverse=True)
    rows = []
    for index,item in enumerate(items):
        available = [c for c in candidates if c[3][index][0] in c[5]]
        row = dict(id=f"B{index+1}", name=item['description'],summary=False,duration=None,match=None,
                   source_row=item['row'],sheet=item['sheet'],reason="No unique comparable activity")
        if available:
            # Prefer the strongest row match, breaking ties by whole-project coverage.
            candidate = max(available, key=lambda c:c[3][index][1])
            _,key,source,matches,_,_ = candidate
            task,score,_ = matches[index]
            row.update(match=task, match_name=source[task]['name'], source_title=PROJECTS[key][0],
                       reason="Duration needs Indian productivity")
            unit = unit_code(item['unit'])
            for _,local_key,tasks,local_matches,_,_ in available:
                local_task,_,b = local_matches[index]
                if local_key not in INDIAN or not b or not unit or unit != unit_code(b['Unit']):
                    continue
                try:
                    qty,reference = decimal_value(item['quantity']), decimal_value(b['Quantity'])
                    days = float(tasks[local_task]['duration'])
                    if qty and reference and qty>0 and reference>0 and days>0:
                        row.update(duration=max(1,math.ceil(days*float(qty/reference)-1e-9)),
                                   reason=f"{PROJECTS[local_key][0]} {local_task}: {qty} / {reference} {unit} × {days:g} source days")
                        break
                except (TypeError,ValueError,OverflowError):
                    continue
        rows.append(row)

    observations = defaultdict(list)
    for _,key,_,matches,support,mapped in candidates:
        ids = {task:rows[i]['id'] for i,(task,_,_) in enumerate(matches) if task in mapped}
        for e in support:
            observations[ids[e['p']],ids[e['s']]].append((key,e))
    edges,issues = [],[]
    for (pred,succ), refs in observations.items():
        kinds = {e['rel'] for _,e in refs}
        if len(kinds)>1 or (succ,pred) in observations:
            issues.append(f"{pred} → {succ}: conflicting published direction or relationship type")
            continue
        lags = {e['lag'] for key,e in refs if key in INDIAN}
        lag = next(iter(lags)) if len(lags)==1 else 0
        pending = len(lags)>1 or not lags and any(e['lag'] for _,e in refs)
        if pending:
            issues.append(f"{pred} → {succ}: local lag requires review")
        evidence = ' / '.join(f"{PROJECTS[key][0]} {e['p']} → {e['s']}" for key,e in refs)
        edges.append(dict(p=pred,s=succ,rel=kinds.pop(),lag=lag,pending=pending,evidence=evidence))
    key=candidates[0][1]
    matched=sum(r['match'] is not None for r in rows)
    return dict(project=key,title=PROJECTS[key][0],rows=rows,edges=edges,matched=matched,issues=issues,
                graph=network(rows,edges,complete=matched==len(rows) and bool(edges) and not issues))
