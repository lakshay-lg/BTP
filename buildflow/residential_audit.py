"""Run with python -m buildflow.residential_audit. Writes reports outside the dataset."""

import csv
import random
from collections import defaultdict
from pathlib import Path

from .boq_learning import catalogue, csv_rows, predict, references
from .boq_source import extract_rows
from .residential_baseline import predict_dice
from .residential_network import source_edges
from .residential_taxonomy import PACKAGES, classify
from .residential_view import PROJECTS, published_schedule
from .residential_evidence import transfer


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "datasets"
OUT = ROOT / "docs" / "residential-evaluation"


def reachable(links):
    """Every ordered pair joined by a directed path."""
    after = defaultdict(set)
    for p, s in links:
        after[p].add(s)
    pairs = set()
    for start in list(after):
        stack, seen = list(after[start]), set()
        while stack:
            node = stack.pop()
            if node not in seen:
                seen.add(node)
                pairs.add((start, node))
                stack.extend(after[node])
    return pairs


def order_agreement(published, predicted, task_of):
    """Score predicted order between published tasks, including order through paths.

    published holds (predecessor, successor) task links and predicted holds group
    links. task_of maps each group with one published task to that task. A pair
    counts when the published links order it. A predicted order is correct only
    when it matches the published direction and does not also assert the reverse.
    """
    before = reachable(published)
    model = {
        (task_of[p], task_of[s])
        for p, s in reachable(predicted)
        if p in task_of and s in task_of and task_of[p] != task_of[s]
    }
    mapped = sorted(set(task_of.values()))
    pairs = [
        (u, v)
        for i, u in enumerate(mapped)
        for v in mapped[i + 1 :]
        if (u, v) in before or (v, u) in before
    ]
    asserted = [(u, v) for u, v in pairs if (u, v) in model or (v, u) in model]
    correct = sum(
        ((u, v) in model) == ((u, v) in before) and ((v, u) in model) == ((v, u) in before)
        for u, v in asserted
    )
    return dict(order_pairs=len(pairs), order_asserted=len(asserted), order_correct=correct)


def write(name, rows):
    with (OUT / name).open("w", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def freeze(files):
    # Fixed membership, stratified round-robin by section. Preserve independently entered labels.
    target = OUT / "labels.csv"
    if target.exists():
        return
    rng = random.Random(20261121)
    sample = []
    for prefix, quota in [
        ("houseyog_", 30),
        ("Govt Staff Quarters - Mamit", 50),
        ("IIT Kanpur G+10 Apartments - Civil", 105),
    ]:
        path = next(p for name, (p, _) in files.items() if name.startswith(prefix))
        strata = defaultdict(list)
        for r in extract_rows(path.read_bytes(), path.name):
            strata[r["context"].get("section", "")].append(r)
        for rows in strata.values():
            rng.shuffle(rows)
        picked = []
        while len(picked) < quota and any(strata.values()):
            for rows in strata.values():
                if rows and len(picked) < quota:
                    picked.append(rows.pop())
        for r in sorted(picked, key=lambda r: r["row"]):
            sample.append(
                dict(
                    file=path.name,
                    row=r["row"],
                    section=r["context"].get("section", ""),
                    description=r["description"],
                    unit=r["unit"],
                    gold_package="",
                    gold_zone="",
                )
            )
    write("labels.csv", sample)


def main():
    OUT.mkdir(exist_ok=True)
    files = catalogue(DATASET, "mixed")
    freeze(files)
    gold = {
        (r["file"], int(r["row"])): r
        for r in csv_rows(OUT / "labels.csv")
        if r["gold_package"]
    }
    corpus = []
    for name, (path, key) in files.items():
        content = path.read_bytes()
        rules = predict(content, name, DATASET, "mixed", key, rules_only=True)
        full = predict(content, name, DATASET, "mixed", key, dsr_defaults=True)
        try:
            baseline = predict_dice(content, name, DATASET, "mixed", key)["matched"]
        except ValueError as exc:
            if "500" not in str(exc):
                raise
            baseline = "exceeds baseline limit"
        scored = [
            (r, gold[name, r["source_row"]])
            for r in full["rows"]
            if (name, r["source_row"]) in gold
        ]
        corpus.append(
            dict(
                file=name,
                rows=len(full["rows"]),
                dice_task_matches=baseline,
                rules_work=rules["matched"],
                hybrid_work=full["matched"],
                nonwork=len(full["nonscheduled"]),
                review=len(full["review"]),
                packages=len(full["groups"]),
                edges=len(full["edges"]),
                timed_packages=len(full["graph"]["nodes"]),
                gold_labels=len(scored),
                rules_correct=sum(
                    (r["package"] or "REVIEW")
                    == gold[name, r["source_row"]]["gold_package"]
                    for r in rules["rows"]
                    if (name, r["source_row"]) in gold
                )
                if scored
                else "",
                hybrid_correct=sum(
                    (r["package"] or "REVIEW") == g["gold_package"] for r, g in scored
                )
                if scored
                else "",
                hybrid_assigned=sum(bool(r["package"]) for r, g in scored)
                if scored
                else "",
                hybrid_assigned_correct=sum(
                    r["package"] == g["gold_package"] for r, g in scored
                )
                if scored
                else "",
                zone_correct=sum(r["zone"] == g["gold_zone"] for r, g in scored)
                if scored
                else "",
            )
        )
    write("boq-coverage.csv", corpus)
    schedules = []
    for key in PROJECTS:
        charts, index = references(DATASET, "mixed", key, None)
        rows = published_schedule(DATASET / "residential_schedules/processed", key)[
            "rows"
        ]
        labels = {
            r["id"]: classify(r["name"], r["phase"], schedule=True, index=index)
            for r in rows
            if not r["summary"] and not r["milestone"]
        }
        ids = {
            i: (r["package"], r["zone"])
            for i, r in labels.items()
            if r["package"] in PACKAGES
        }
        pairs = {k: f"P{i}" for i, k in enumerate(sorted(set(ids.values())))}
        edges, unresolved = source_edges(rows)
        gold_edges = {
            (pairs[ids[e["p"]]], pairs[ids[e["s"]]], e["rel"])
            for e in edges
            if e["p"] in ids and e["s"] in ids and ids[e["p"]] != ids[e["s"]]
        }
        elements = defaultdict(set)
        for task_id, package_zone in ids.items():
            elements[package_zone].add(labels[task_id]["element"])
        groups = [
            dict(id=v, package=k[0], zone=k[1], elements=elements[k])
            for k, v in pairs.items()
        ]
        proposed, _, _ = transfer(groups, charts, index)
        pred = {(e["p"], e["s"], e["rel"]) for e in proposed}
        schedules.append(
            dict(
                project=key,
                tasks=len(labels),
                mapped_tasks=len(ids),
                published_links=len(edges),
                unresolved=len(unresolved),
                unique_mapped_typed_edges=len(gold_edges),
                proposed=len(pred),
                recovered=len(gold_edges & pred),
            )
        )
    write("schedule-coverage.csv", schedules)


if __name__ == "__main__":
    main()
