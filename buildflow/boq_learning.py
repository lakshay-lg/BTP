"""Residential BOQ inference using auditable work packages and published dependencies."""

import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter

from .planner_review import allocations, split_value
from .boq_source import extract_rows
from .boq_source import decimal_value
from .residential_evidence import transfer
from .residential_network import network
from .residential_taxonomy import (
    DATA,
    NONWORK,
    PACKAGES,
    SeedIndex,
    classify,
    clean,
    compatible,
    item_context,
    structural_element,
    unit_of,
)
from .residential_view import INDIAN, PROJECTS, published_schedule, selected_projects


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def catalogue(root, scope):
    projects = selected_projects(scope)
    schedule_ids = {v[1]: k for k, v in PROJECTS.items()}
    pairs = {}
    for folder in (root / "paired_boq_and_schedules").glob("*"):
        key = next(
            (
                schedule_ids[p.name]
                for p in folder.glob("*.csv")
                if p.name in schedule_ids
            ),
            None,
        )
        for p in folder.glob("*boq.csv"):
            pairs[p.name] = key
    result = {}
    paths = [p for folder in ("residential_boqs/processed", "testing_boqs") for p in (root / folder).glob("*.csv")]
    for path in sorted(paths, key=lambda p: p.name):
        key = pairs.get(path.name) if path.parent.name != "testing_boqs" else None
        domestic = (
            key in INDIAN
            if key
            else path.name.startswith(
                ("iitk_", "mizoram_", "pcbassam_", "sitesetu_", "houseyog_", "dwss_")
            )
        )
        if scope == "mixed" or domestic:
            result[path.name] = (path, key if key in projects else None)
    return result


# Keep complete projects out of training, including their BOQs and paired schedules.
FROZEN = ("iitk_", "mizoram_", "houseyog_", "ijarcset_cumbum")
CONVERSIONS = {
    "t": ("kg", Decimal(1000)),
    "qtl": ("kg", Decimal(100)),
    "ft2": ("m2", Decimal(".09290304")),
    "ft3": ("m3", Decimal(".028316846592")),
}


@lru_cache(maxsize=1)
def dar_examples():
    examples = []
    for name in ("vol1_items.json", "vol2_items.json"):
        for entry in json.loads((DATA / "dar" / name).read_text()):
            description = " ".join(
                filter(None, [entry.get("item_desc"), entry.get("sub_desc")])
            )
            row = classify(description, raw_unit=(entry.get("basis") or {}).get("unit"))
            if row["package"] in PACKAGES and row["unit"]:
                examples.append(
                    (row["package"], description, "CPWD DAR " + entry["id"])
                )
    return examples


@lru_cache(maxsize=32)
def references(root, scope, exclude, omit_file):
    keys = [
        k
        for k in selected_projects(scope)
        if k not in {"cumbum", exclude}
        and not ((exclude or "").startswith("brickly-") and k.startswith("brickly-"))
    ]
    charts = {
        k: published_schedule(root / "residential_schedules/processed", k)["rows"]
        for k in keys
    }
    # Unpaired schedules supply task wording and explicit links. Stage/payment
    # tables have no task identity and must never become activity dependencies.
    paired_names = {project[1] for project in PROJECTS.values()}
    for path in sorted((root / "residential_schedules/processed").glob("*_schedule.csv")):
        if path.name in paired_names or (scope == "india" and not path.name.startswith("irjet_trivandrum_")):
            continue
        activities = []
        for row in csv_rows(path):
            task = row.get("Activity_Name") or row.get("Task_Name")
            identity = row.get("Activity_ID") or row.get("Task_ID") or row.get("Activity_No")
            if task and identity:
                activities.append(dict(
                    id=identity, name=task, phase=row.get("WBS_Name") or row.get("WBS_Section")
                    or row.get("WBS_Division") or row.get("WBS_Phase") or "",
                    summary="summary" in row.get("Row_Type", "").lower(),
                    milestone=row.get("Is_Milestone") == "True" or row.get("Row_Type") == "Milestone",
                    predecessors=row.get("Predecessors", ""),
                ))
        if activities:
            charts[path.stem] = activities
    examples = list(dar_examples())
    for key, rows in charts.items():
        for r in rows:
            if not r["summary"] and not r["milestone"]:
                pkg = classify(r["name"], r["phase"], schedule=True)["package"]
                if pkg in PACKAGES:
                    examples.append((pkg, r["name"], key + " " + r["id"]))
    for name, (path, key) in catalogue(root, scope).items():
        if (
            name == omit_file
            or name.startswith(FROZEN)
            or key not in keys
        ):
            continue
        tasks = {
            r["id"]: r
            for r in charts.get(key, [])
            if not r["summary"] and not r["milestone"]
        }
        for r in csv_rows(path):
            if r.get("Resource_Type") or "summary" in r.get("Row_Type", "").lower():
                continue
            task = tasks.get(r.get("Primavera_Activity_ID") or r.get("Stage_ID"))
            if task:
                pkg = classify(task["name"], task["phase"], schedule=True)["package"]
            else:
                pkg = classify(r["Description"], r["Section"], r["Unit"])["package"]
            if pkg in PACKAGES and compatible(pkg, unit_of(r["Unit"])):
                examples.append((pkg, r["Description"], name + " item " + r["Item"]))
    return charts, SeedIndex(examples)


def numeric(value):
    try:
        return decimal_value(value)
    except ValueError:
        return None


@lru_cache(maxsize=1)
def norms():
    result = {
        r["activity_class"]: r
        for r in json.loads((DATA / "residential_productivity.json").read_text())[
            "items"
        ]
    }
    # One worker per labour code. For mechanised excavation also include one of each machine.
    for vol, codes in [
        (1, {"2.8.1", "5.9.6", "5.9.7", "6.1.1", "6.1.2", "6.4.1", "6.4.2"}),
        (2, {"13.9.1", "13.9.2", "13.10", "13.16.1", "13.41.1", "13.80"}),
    ]:
        for entry in json.loads((DATA / "dar" / f"vol{vol}_items.json").read_text()):
            if entry["id"] not in codes:
                continue
            mechanised = entry["id"] == "2.8.1"
            roles = {"LABOUR", "MACHINERY"} if mechanised else {"LABOUR"}
            coefficients = defaultdict(Decimal)
            for resource in entry["resources"]:
                if resource["section"] in roles and resource["unit"] == "day":
                    coefficients[resource["code"]] += Decimal(str(resource["qty"]))
            basis = Decimal(str(entry["basis"]["qty"]))
            limiting_days = max(coefficients.values())
            crew = (
                "one of each machine and labour role"
                if mechanised
                else "one worker per labour role"
            )
            result[entry["id"]] = dict(
                unit=entry["basis"]["unit"],
                source=f"CPWD DAR V{vol} {entry['id']} · proxy, {crew}",
                basis_quantity=basis,
                limiting_days=limiting_days,
                output_per_gang_day=basis / limiting_days,
            )
    return result


def norm_for(pkg, text, zone):
    if re.search(r"with curing|including curing for", text):
        return None
    if pkg == "MASONRY_WALLS" and "brick" in text:
        mix = re.search(r"\b1 (4|6)\b", text)
        if mix:
            suffix = "1" if mix[1] == "4" else "2"
            if zone in {"SUBSTRUCTURE", "PLINTH"}:
                return "6.1." + suffix
            if zone == "SUPERSTRUCTURE" or zone.startswith("FLOOR_"):
                return "6.4." + suffix
    if pkg in {"INTERNAL_PLASTER", "EXTERNAL_PLASTER"} and re.search(r"\b1 3\b", text):
        thickness = re.search(r"\b(6|12|15|20)\s*mm\b", text)
        if thickness:
            return {"6": "13.16.1", "12": "13.9.1", "15": "13.10", "20": "13.9.2"}[
                thickness[1]
            ]
    if pkg == "PAINTING_PUTTY":
        if "putty" in text and "cement" in text:
            return "13.80"
        if "acrylic distemper" in text and "prim" in text:
            return "13.41.1"
    if pkg == "EXCAVATION" and re.search(r"mechanical|excavator|machine", text):
        return (
            "2.8.1"
            if re.search(r"\btrenche?s?\b|foundation trenches|\bdrains?\b", text)
            else "EXCAVATION_MECHANICAL"
        )
    if pkg == "FORMWORK":
        if zone == "SUBSTRUCTURE" and re.search(
            r"footing|foundation|bases of columns", text
        ):
            return "SHUTTERING_FOUNDATION"
        element = structural_element(text)
        if element == "column":
            return "5.9.6"
        if element == "stairs" and "spiral" not in text:
            return "5.9.7"
    if (
        pkg == "FOUNDATION_RCC_MASONRY"
        and re.search(r"\brcc\b|reinforced concrete", text)
        and "masonry" not in text
    ):
        return "RCC_FOOTING"
    return {
        "BACKFILL_COMPACTION": "BACKFILLING",
        "PCC_BLINDING": "PCC_LEAN",
        "REINFORCEMENT": "STEEL_REINFORCEMENT",
        "RCC_COLUMNS": "RCC_SUPERSTRUCTURE",
        "RCC_BEAMS_SLABS": "RCC_SUPERSTRUCTURE",
    }.get(pkg)


def solve_partial(groups, edges, blocked):
    predecessors = {r["id"]: set() for r in groups}
    for e in edges:
        predecessors[e["s"]].add(e["p"])
    sorter = TopologicalSorter(predecessors)
    try:
        sorter.prepare()
    except CycleError as exc:
        cycle = list(exc.args[1])
    else:
        cycle = []
    eligible = set()
    by_id = {r["id"]: r for r in groups}
    while sorter.is_active():
        batch = sorter.get_ready()
        for i in batch:
            if (
                i not in blocked
                and by_id[i]["duration"]
                and predecessors[i] <= eligible
            ):
                eligible.add(i)
        sorter.done(*batch)
    graph = network(
        [r for r in groups if r["id"] in eligible],
        [e for e in edges if e["p"] in eligible and e["s"] in eligible],
    )
    graph["cycle"] = cycle
    return graph


class SelectBuilding(ValueError):
    def __init__(self, choices):
        super().__init__("Choose a building and reattach the original workbook.")
        self.choices = choices


def predict(
    content,
    filename,
    root,
    scope,
    exclude=None,
    overrides=None,
    fingerprint=None,
    *,
    rules_only=False,
    building="",
    outputs=None,
    splits=None,
):
    files = catalogue(root, "mixed")
    identity = hashlib.sha256(content).hexdigest()
    outputs, splits = outputs or {}, splits or {}
    if (overrides or outputs or splits) and identity != fingerprint:
        raise ValueError("Review decisions belong to a different BOQ")
    same = next((n for n, (p, _) in files.items() if p.read_bytes() == content), None)
    charts, index = references(
        root, scope, (files[same][1] if same else None) or exclude, same
    )
    rows, groups, review, nonscheduled = [], {}, [], []
    items = extract_rows(content, filename)
    if any(item["building"] for item in items):
        for item in items:
            if not item["building"]:
                item["building"] = f"Other rows · {item['sheet']}"
    buildings = sorted({item["building"] for item in items})
    if (building or len(buildings) > 1) and building not in buildings:
        raise SelectBuilding(buildings)
    for item in items:
        if building and item["building"] != building:
            continue
        ctx = item["context"]
        if "summary" in ctx.get("row type", "").lower():
            continue
        desc = str(item["description"] or "")
        context = item_context(item)
        label = classify(
            desc,
            context,
            item["unit"],
            resource=ctx.get("resource type"),
            index=None if rules_only else index,
        )
        rid = f"{item['sheet']}:{item['row']}"
        if overrides and rid in overrides:
            pkg = overrides[rid]
            if pkg not in NONWORK and (
                pkg not in PACKAGES
                or (
                    str(item["unit"] or "").strip()
                    and not compatible(pkg, label["unit"])
                )
            ):
                raise ValueError("Invalid package or incompatible unit for " + rid)
            label.update(
                package=pkg,
                reason="Reviewer override",
                element=(
                    structural_element(clean(desc))
                    if pkg in {"FORMWORK", "REINFORCEMENT"}
                    else None
                ),
            )
        qty, amount = numeric(item["quantity"]), numeric(item["amount"])
        if (
            amount is None
            and item["amount"] in (None, "")
            and "amount" not in item["uncached"]
        ):
            rate = numeric(item["rate"])
            if qty is not None and rate is not None:
                amount = qty * rate
        r = dict(
            **label,
            id=rid,
            name=desc,
            context=context,
            amount=amount,
            quantity=qty,
            sheet=item["sheet"],
            source_row=item["row"],
            currency=ctx.get("currency", "").strip().upper(),
        )
        r["source_unit"] = item["unit"] or ""
        rows.append(r)
        pkg, zone, unit = r["package"], r["zone"], r["unit"]
        if (rid in splits or rid in outputs) and (
            not pkg or pkg in NONWORK or qty is None or qty <= 0 or not unit
        ):
            raise ValueError(
                f"{rid}: approve a work package with a measured quantity and unit first."
            )
        if not pkg:
            review.append(r)
            continue
        if pkg in NONWORK:
            nonscheduled.append(r)
            continue
        parts = (
            allocations(splits[rid], qty, rid)
            if rid in splits
            else [(qty, zone, r.get("element"), "")]
        )
        approved_output = decimal_value(outputs[rid]) if rid in outputs else None
        if rid in outputs and (approved_output is None or approved_output <= 0):
            raise ValueError(f"{rid}: crew output must be positive.")
        r["parts"] = []
        for (qty, zone, element, area), amount in zip(
            parts, split_value(amount, [p[0] for p in parts])
        ):
            key = (
                pkg,
                zone,
                (
                    element
                    if pkg in {"FORMWORK", "REINFORCEMENT"} or area or rid in splits
                    else None
                ),
                area,
            )
            if key not in groups:
                groups[key] = dict(
                    id=f"P{len(groups) + 1}",
                    package=pkg,
                    zone=zone,
                    name=" · ".join(
                        filter(
                            None, (pkg.replace("_", " ").title(), zone, key[2], area)
                        )
                    ),
                    area=area,
                    allocation_element=key[2],
                    source_rows=[],
                    quantities=defaultdict(Decimal),
                    amount=Decimal(0),
                    missing_prices=0,
                    bases=set(),
                    elements=set(),
                    known_effort=Decimal(0),
                    pending_effort_rows=[],
                    duration=None,
                    summary=False,
                )
            group = groups[key]
            group["source_rows"].append(rid)
            r["activity"] = group["id"]
            group["amount"] += amount or 0
            group["missing_prices"] += amount is None
            base, factor = CONVERSIONS.get(unit, (unit, 1))
            if pkg in {"FORMWORK", "REINFORCEMENT"}:
                group["elements"].add(element)
            if qty is not None and base:
                group["quantities"][base] += qty * factor
            code = norm_for(pkg, clean(" ".join((desc, context, element or ""))), zone)
            norm = norms().get(code)
            r.update(norm_code=None, effort=None)
            if approved_output is not None:
                effort = qty / approved_output
                group["known_effort"] += effort
                r.update(norm_code="Planner output", effort=effort)
                group["bases"].add(
                    f"Planner output · {approved_output} {unit}/gang-day"
                )
            elif norm and qty is not None and qty > 0 and base == unit_of(norm["unit"]):
                measured = qty * factor
                if "basis_quantity" in norm:
                    effort = measured * norm["limiting_days"] / norm["basis_quantity"]
                else:
                    effort = measured / Decimal(str(norm["output_per_gang_day"]))
                r.update(norm_code=code, effort=effort)
                group["known_effort"] += effort
                basis = f"{norm['source']} · {norm['output_per_gang_day']:.4g} {norm['unit']}/gang-day"
                if pkg == "EXCAVATION":
                    basis += " · mechanised crew assumed"
                group["bases"].add(basis)
            else:
                group["pending_effort_rows"].append(rid)
            r["parts"].append(
                dict(activity=group["id"], quantity=qty, effort=r["effort"])
            )
        if len(parts) > 1:
            r["activity"] = ", ".join(p["activity"] for p in r["parts"])
            efforts = [p["effort"] for p in r["parts"]]
            r["effort"] = sum(efforts) if all(e is not None for e in efforts) else None
    if (set(overrides or {}) | set(splits) | set(outputs)) - {r["id"] for r in rows}:
        raise ValueError("Unknown source row in review decisions")
    for r in nonscheduled:
        if r["package"] == "COST_ONLY_SURCHARGE":
            parent = classify(
                re.sub(r"^extra (for|over) ", "", r["name"], flags=re.I),
                r["context"],
                r["unit"],
            )
            matches = [
                g
                for g in groups.values()
                if g["package"] == parent["package"] and g["zone"] == r["zone"]
            ]
            group = matches[0] if len(matches) == 1 else None
            if group:
                group["amount"] += r["amount"] or 0
                group["missing_prices"] += r["amount"] is None
                r["activity"] = group["id"]
                group["source_rows"].append(r["id"])
    for group in groups.values():
        bases = sorted(group.pop("bases"))
        missing = len(group["pending_effort_rows"])
        if missing:
            bases.append(f"{missing} work row(s) need quantity, unit or norm review")
        else:
            group["duration"] = max(
                1, math.ceil(group["known_effort"] - Decimal("1e-12"))
            )
        group["basis"] = " / ".join(bases)
    activities = list(groups.values())
    reference_skips = {}
    edges, issues, blocked = transfer(
        activities,
        charts,
        None if rules_only else index,
        reference_skips=reference_skips,
    )
    for group in activities:
        group.pop("elements")
    graph = solve_partial(activities, edges, blocked)
    display_graph = network(activities, edges, complete=False)
    for row_id, node in display_graph.get("nodes", {}).items():
        if row_id in graph["nodes"]:
            solved_node = graph["nodes"][row_id]
            node.update({k: solved_node[k] for k in ("critical", "es", "ef")})
    if graph["cycle"]:
        issues.append("Cycle requiring review · " + " → ".join(graph["cycle"]))
    return dict(
        rows=rows,
        groups=activities,
        matched=sum(
            bool(r.get("activity")) and r["package"] not in NONWORK for r in rows
        ),
        review=review,
        price_review=[r for r in rows if r["amount"] is None],
        nonscheduled=nonscheduled,
        edges=edges,
        issues=issues,
        reference_skips=reference_skips,
        graph=graph,
        display_graph=display_graph,
        fingerprint=identity,
        library_boq=same,
        packages=sorted(set(PACKAGES) | NONWORK),
        reviewed=overrides or {},
        unpriced=sum(r["amount"] is None for r in rows),
        known_amount=sum(r["amount"] or 0 for r in rows),
        sources=list(charts),
    )
