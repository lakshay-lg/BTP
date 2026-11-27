"""Score the model on paired projects through BOQ-row -> schedule-activity links.

RGMCET and Brickly use links published by their authors. Bali and Morada use
links reconstructed by scripts/link_paired_boqs.py. A model group maps to the
set of activities its rows link to, so one group may cover several activities.

Group A is published before group B when some activity of A reaches some
activity of B through published links and nothing of B reaches anything of A.
Pairs with shared or interleaved activities are left unscored.

Every project is held out: its own schedule is excluded from the evidence pool.
A baseline that chains groups in BOQ order is scored the same way.

Run from repository root: python -m scripts.score_linked_pairs
"""
import csv
import random
from collections import defaultdict
from pathlib import Path

from buildflow.boq_learning import build_reference_pool, catalogue, csv_rows, predict
from buildflow.residential_audit import reachable
from buildflow.residential_network import source_edges
from buildflow.residential_view import PROJECTS, published_schedule
from scripts.residential_holdout import boq_input

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "datasets"
LINKS = ROOT / "docs/residential-evaluation/links"
OUT = ROOT / "docs/residential-evaluation/linked-pair-scores.csv"


def project_inputs():
    """(key, BOQ path with Stage_ID links, link source) for every linked project."""
    for path, key in catalogue(DATA, "mixed").values():
        if not key:
            continue
        rebuilt = LINKS / key / path.name
        if rebuilt.exists():
            yield key, rebuilt, "reconstructed"
        elif any("Primavera_Activity_ID" in r or "Stage_ID" in r for r in csv_rows(path)[:1]):
            yield key, path, "published"


def task_ids(record):
    raw = record.get("Primavera_Activity_ID") or record.get("Stage_ID") or ""
    return {t.strip() for t in raw.split("|") if t.strip()}


def group_tasks(result, records, tasks):
    rows = {r["id"]: r for r in result["rows"]}
    out = defaultdict(set)
    for g in result["groups"]:
        for rid in g["source_rows"]:
            row = rows.get(rid)
            if row and row.get("source_row"):
                out[g["id"]] |= task_ids(records[row["source_row"] - 2]) & set(tasks)
    return {gid: ts for gid, ts in out.items() if ts}


def published_order(a, b, before):
    if a & b:
        return None
    ab = any((x, y) in before for x in a for y in b)
    ba = any((y, x) in before for x in a for y in b)
    if ab and not ba:
        return "ab"
    if ba and not ab:
        return "ba"
    return None


def score(edges, sets, before, direct):
    """Precision of direct links, order agreement through paths, recall of published links."""
    gids = sorted(sets)
    pub = {}
    for i, a in enumerate(gids):
        for b in gids[i + 1:]:
            o = published_order(sets[a], sets[b], before)
            if o:
                pub[(a, b) if o == "ab" else (b, a)] = any(
                    (x, y) in direct for x in sets[a if o == "ab" else b] for y in sets[b if o == "ab" else a])
    links = [(p, s) for p, s in edges if p in sets and s in sets]
    correct = sum((p, s) in pub for p, s in links)
    reversed_ = sum((s, p) in pub for p, s in links)
    closure = reachable(set(edges))
    asserted = [(a, b) for a, b in pub if (a, b) in closure or (b, a) in closure]
    agree = sum((a, b) in closure and (b, a) not in closure for a, b in asserted)
    gold = [pair for pair, is_direct in pub.items() if is_direct]
    found = sum(pair in closure and pair[::-1] not in closure for pair in gold)
    return dict(links_scored=correct + reversed_, links_correct=correct, links_reversed=reversed_,
                order_pairs=len(pub), order_asserted=len(asserted), order_correct=agree,
                published_links=len(gold), published_links_recovered=found)


def evaluate(key, path, source, seed=None):
    training = tuple(k for k in PROJECTS if k != key)
    pool = build_reference_pool(DATA, "mixed", training, path.name)
    records = csv_rows(path)
    if seed is not None:
        # Row order carries sequence; shuffling removes it from both methods.
        random.Random(seed).shuffle(records)
    result = predict(boq_input(records), path.name, DATA, "mixed", key, reference_pool=pool,
                     standard_gates=False, dsr_defaults=True)
    chart = published_schedule(DATA / "residential_schedules/processed", key)
    tasks = {t["id"] for t in chart["rows"] if not t["summary"] and not t["milestone"]}
    parsed, _ = source_edges(chart["rows"])
    direct = {(e["p"], e["s"]) for e in parsed if e["p"] in tasks and e["s"] in tasks}
    before = reachable(direct)
    sets = group_tasks(result, records, tasks)
    model = [(e["p"], e["s"]) for e in result["edges"]]
    line = {r["id"]: r["source_row"] for r in result["rows"]}
    first = {g["id"]: min(line[r] for r in g["source_rows"] if r in line) for g in result["groups"]
             if g["id"] in sets and any(r in line for r in g["source_rows"])}
    order = sorted(first, key=first.get)
    baseline = list(zip(order, order[1:]))
    linked_rows = sum(1 for r in records if task_ids(r) & tasks)
    base = dict(project=key, links=source, row_order="original" if seed is None else f"shuffled #{seed}", boq_rows=len(records), rows_linked=linked_rows,
                rows_mapped=result["matched"], groups=len(result["groups"]), groups_linked=len(sets),
                published_activities=len(tasks), published_links_total=len(direct))
    return ([base | {"method": "model"} | score(model, sets, before, direct),
             base | {"method": "boq-order baseline"} | score(baseline, sets, before, direct)])


def pct(a, b):
    return f"{a}/{b} ({a / b:.0%})" if b else "-"


if __name__ == "__main__":
    out = []
    for key, path, source in project_inputs():
        for seed in (None, 1, 2, 3, 4, 5):
            out.extend(evaluate(key, path, source, seed))
    with OUT.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(out[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(out)
    for r in out:
        print(f"{r['project']:14} {r['row_order']:12} {r['method']:19} rows linked {pct(r['rows_linked'], r['boq_rows']):13} "
              f"groups {r['groups_linked']:2}/{r['groups']:2} | links correct {pct(r['links_correct'], r['links_scored']):13} "
              f"| order {pct(r['order_correct'], r['order_asserted']):13} of {r['order_pairs']:3} pairs "
              f"| published links recovered {pct(r['published_links_recovered'], r['published_links'])}")
    print(f"wrote {OUT}")
