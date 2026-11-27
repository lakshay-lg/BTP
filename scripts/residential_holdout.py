"""Run from repository root: python -m scripts.residential_holdout"""
import csv
import io
from collections import defaultdict
from pathlib import Path

from buildflow.boq_learning import build_reference_pool, catalogue, csv_rows, predict
from buildflow.residential_audit import order_agreement
from buildflow.residential_cashflow import working_date
from buildflow.residential_network import source_edges
from buildflow.residential_taxonomy import PACKAGES, canonical_gate, classify
from buildflow.residential_view import PROJECTS, published_schedule

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "datasets"
OUT = ROOT / "docs/residential-evaluation"
FIELDS = ["Item", "Section", "Description", "Unit", "Quantity", "Rate", "Amount",
          "Row_Type", "Resource_Type", "Currency"]


def boq_input(records):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, FIELDS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(records)
    return stream.getvalue().encode()


def evaluate(path, key, *, standard_gates=True, dsr_defaults=True):
    training = tuple(k for k in PROJECTS if k != key)
    pool = build_reference_pool(DATA, "mixed", training, path.name)
    assert set(pool[0]).intersection(PROJECTS) == set(training)
    records = csv_rows(path)
    result = predict(
        boq_input(records),
        path.name,
        DATA,
        "mixed",
        key,
        reference_pool=pool,
        standard_gates=standard_gates,
        dsr_defaults=dsr_defaults,
    )
    # First read of the held-out schedule happens after inference.
    chart = published_schedule(DATA / "residential_schedules/processed", key)
    tasks = {t["id"]: t for t in chart["rows"] if not t["summary"] and not t["milestone"]}
    edges, issues = source_edges(chart["rows"])
    actual = {(e["p"], e["s"], e["rel"]) for e in edges if e["p"] in tasks and e["s"] in tasks}
    groups = {g["id"]: g for g in result["groups"]}
    timed = result["graph"]["nodes"]
    typed = {(e["p"], e["s"], e["rel"]) for e in result["edges"]}
    # A coarser proxy across all projects. Source labels here are machine assigned.
    labels = {}
    for tid, task in tasks.items():
        lab = classify(task["name"], task["phase"], schedule=True, index=pool[1])
        if lab["package"] in PACKAGES:
            labels[tid] = lab["package"], lab["zone"]
    tags = {gid:(g["package"],g["zone"]) for gid,g in groups.items()}
    gold = {(labels[p], labels[s], rel) for p,s,rel in actual
            if p in labels and s in labels and labels[p] != labels[s]}
    proposed = {(tags[p], tags[s], rel) for p,s,rel in typed if tags[p] != tags[s]}
    summary = dict(project=key, rows=len(result["rows"]), mapped=result["matched"],
                   groups=len(groups), dated=len(timed), leaf_tasks=len(tasks),
                   parsed_leaf_links=len(actual), import_issues=len(issues),
                   proxy_gold=len(gold), proxy_pred=len(proposed), proxy_hits=len(gold & proposed),
                   partial_span=max((n["ef"] for n in timed.values()), default=None))
    # Stronger independent scoring for pairs with published BOQ -> task identifiers.
    linked = defaultdict(set)
    if any("Primavera_Activity_ID" in r or "Stage_ID" in r for r in records):
        for row in result["rows"]:
            raw = records[row["source_row"] - 2]
            assert row["name"].strip() == raw["Description"].strip()
            task = raw.get("Primavera_Activity_ID") or raw.get("Stage_ID")
            if row.get("activity") and task in tasks:
                linked[row["activity"]].add(task)
        if standard_gates:
            gate_tasks = defaultdict(list)
            for tid, task in tasks.items():
                gk = canonical_gate(task["name"], task["phase"])
                if gk:
                    gate_tasks[gk].append(tid)
            for gid, g in groups.items():
                if g.get("assumed") and len(gate_tasks.get(g["package"], [])) == 1:
                    linked[gid].add(gate_tasks[g["package"]][0])
        unique = {gid: next(iter(ids)) for gid,ids in linked.items() if len(ids)==1}
        hits = {(unique[p], unique[s], rel) for p,s,rel in typed if p in unique and s in unique} & actual
        summary.update(id_tasks=len(set().union(*linked.values())) if linked else 0,
                       id_pred=len(typed), id_hits=len(hits))
        # Order through paths credits predictions that are correct but indirect.
        summary.update(order_agreement({(p, s) for p, s, _ in actual},
                                       {(p, s) for p, s, _ in typed}, unique))
    comparisons = []
    if linked:
        labeled_predictions = {(unique[p], unique[s], rel) for p,s,rel in typed if p in unique and s in unique}
        for p,s,rel in sorted(actual | labeled_predictions):
            comparisons.append(dict(project=key, predecessor=p, successor=s, relation=rel,
                                    published=(p,s,rel) in actual, predicted=(p,s,rel) in labeled_predictions))
    details = []
    for gid,g in groups.items():
        candidates = linked.get(gid,set())
        task = tasks[next(iter(candidates))] if len(candidates)==1 else {}
        node = timed.get(gid)
        # Calendar sensitivity: assume Mon-Sat and use the published start as day zero.
        start = working_date(chart["first"],int(node["es"]),6) if chart["first"] and node else None
        finish = working_date(chart["first"],int(node["ef"])-1,6) if start else None
        details.append(dict(project=key, group=gid, package=g["package"], zone=g["zone"],
                            predicted_days=g["duration"], es=timed.get(gid,{}).get("es"),
                            ef=timed.get(gid,{}).get("ef"), published_ids="|".join(sorted(candidates)),
                            source_duration=task.get("duration"), source_start=task.get("start"),
                            source_finish=task.get("finish"), model_start=start, model_finish=finish))
    blank = dict(id_tasks=None, id_pred=None, id_hits=None,
                 order_pairs=None, order_asserted=None, order_correct=None)
    return blank | summary, details, comparisons


def write(name, rows):
    with (OUT/name).open("w",newline="") as stream:
        writer = csv.DictWriter(stream, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    folds, activities, edges = [], [], []
    for path,key in catalogue(DATA,"mixed").values():
        if key:
            summary, details, comparisons = evaluate(path,key)
            folds.append(summary)
            activities.extend(details)
            edges.extend(comparisons)
    assert len(folds) == len(PROJECTS)
    write("holdout-linked-edges.csv", edges)
    write("holdout-projects.csv", folds)
    write("holdout-activities.csv", activities)
