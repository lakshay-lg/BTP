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
from .residential_evidence import STAGE_RANK, augment_with_construction_priors, transfer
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
    sequence_fallback,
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
        for p in folder.glob("*.csv"):
            if p.name not in schedule_ids:
                pairs[p.name] = key
    result = {}
    paths = [p for folder in ("residential_boqs/processed", "testing_boqs") for p in (root / folder).glob("*.csv")]
    for path in sorted(paths, key=lambda p: p.name):
        key = pairs.get(path.name) if path.parent.name != "testing_boqs" else None
        domestic = (
            key in INDIAN
            if key
            else path.name.startswith(
                ("IIT Kanpur ", "Govt Staff Quarters - Mamit", "pcbassam_", "sitesetu_", "houseyog_", "dwss_")
            )
        )
        if scope == "mixed" or domestic:
            result[path.name] = (path, key if key in projects else None)
    return result


# Keep complete projects out of training, including their BOQs and paired schedules.
FROZEN = ("IIT Kanpur ", "Govt Staff Quarters - Mamit", "houseyog_", "G+2 House - Cumbum")
CONVERSIONS = {
    "t": ("kg", Decimal(1000)),
    "qtl": ("kg", Decimal(100)),
    "ft2": ("m2", Decimal(".09290304")),
    "ft3": ("m3", Decimal(".028316846592")),
    "yd3": ("m3", Decimal("0.764554857984")),
    "ft": ("m", Decimal("0.3048")),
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
    return build_reference_pool(root, scope, tuple(keys), omit_file, frozen=FROZEN)


def build_reference_pool(root, scope, keys, omit_file, *, frozen=()):
    """Build evidence from the specified paired projects and eligible standalone charts."""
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
            or name.startswith(frozen)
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
    helper_codes = {"0101", "0114", "0115"}
    # One worker per labour code. For mechanised excavation also include one of each machine.
    for vol, codes in [
        (
            1,
            {
                "2.8.1",
                "2.31",
                "4.10",
                "4.11",
                "5.9.6",
                "5.9.7",
                "6.1.1",
                "6.1.2",
                "6.4.1",
                "6.4.2",
                "6.13.1",
                "9.20.1",
                "9.48.1",
                "9.96.1",
                "9.97.1",
                "9.117.1",
                "10.14.1.1",
                "10.28",
                "10.31",
                "11.3.1",
                "11.22.1.1",
                "11.23.1",
                "11.26.1",
                "11.37",
                "11.41.2",
                "11.56.1",
                "12.50",
                "12.51.1",
                "12.52.1",
            },
        ),
        (
            2,
            {
                "13.9.1",
                "13.9.2",
                "13.10",
                "13.16.1",
                "13.37.1",
                "13.39.1",
                "13.41.1",
                "13.44.1",
                "13.46.1",
                "13.47.1",
                "13.48.1",
                "13.50.3",
                "13.61.1",
                "13.80",
                "15.2.1",
                "15.7.4",
                "15.23.1",
                "15.56",
                "17.1.1",
                "17.4.1",
                "17.35.1.1",
                "18.7.1",
                "22.5",
                "22.7.1",
            },
        ),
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
            if mechanised:
                balanced_days = limiting_days
            else:
                skilled = [
                    v for k, v in coefficients.items() if k not in helper_codes
                ]
                balanced_days = max(skilled) if skilled else limiting_days
            crew = (
                "one of each machine and labour role"
                if mechanised
                else "one worker per labour role"
            )
            raw_basis_unit = (entry["basis"]["unit"] or "").strip()
            norm_unit = "no" if raw_basis_unit.lower() == "pan" else raw_basis_unit
            result[entry["id"]] = dict(
                unit=norm_unit,
                source=f"CPWD DAR V{vol} {entry['id']} · proxy, {crew}",
                basis_quantity=basis,
                limiting_days=limiting_days,
                balanced_days=balanced_days,
                output_per_gang_day=basis / limiting_days,
                balanced_output_per_gang_day=basis / balanced_days,
                single_artisan=not mechanised,
            )
    return result


def _effort_for_norm(norm, measured_qty, *, balanced=False):
    if "basis_quantity" in norm:
        days = (
            norm.get("balanced_days", norm["limiting_days"])
            if balanced
            else norm["limiting_days"]
        )
        return measured_qty * days / norm["basis_quantity"]
    return measured_qty / Decimal(str(norm["output_per_gang_day"]))


def _norm_basis_text(norm, *, balanced=False):
    if (
        balanced
        and "balanced_output_per_gang_day" in norm
        and norm["balanced_days"] != norm["limiting_days"]
    ):
        source = norm["source"].replace(
            "one worker per labour role", "balanced skilled crew"
        )
        output = norm["balanced_output_per_gang_day"]
    else:
        source = norm["source"]
        output = norm["output_per_gang_day"]
    return f"{source} · {output:.4g} {norm['unit']}/gang-day"


DSR_GROUP_FALLBACKS = {
    ("EXCAVATION", "m3"): "EXCAVATION_MANUAL_DSR",
    ("PILING", "m3"): "PILING_CONCRETE_CUM",
    ("FOUNDATION_RCC_MASONRY", "m3"): "RCC_FOOTING",
    ("FOUNDATION_RCC_MASONRY", "m"): "REINFORCEMENT_LINEAR_M",
    ("PLINTH_BEAM_DPC", "m3"): "PLINTH_BEAM_CONCRETE",
    ("PLINTH_BEAM_DPC", "m2"): "4.10",
    ("FORMWORK", "m"): "FORMWORK_LINEAR_M",
    ("REINFORCEMENT", "m"): "REINFORCEMENT_LINEAR_M",
    ("MASONRY_WALLS", "m3"): "6.4.2",
    ("MASONRY_WALLS", "m2"): "6.13.1",
    ("LINTELS_CHAJJAS", "m2"): "SHUTTERING_SLAB_BEAM",
    ("ROOF_TRUSS_COVERING", "kg"): "10.28",
    ("INTERNAL_PLASTER", "m2"): "13.9.1",
    ("EXTERNAL_PLASTER", "m2"): "13.10",
    ("FLOORING_TILING", "m2"): "11.37",
    ("FLOORING_TILING", "m"): "FLOORING_SKIRTING_M",
    ("DOORS_WINDOWS", "m2"): "9.20.1",
    ("DOORS_WINDOWS", "no"): "MS_DOOR_FRAME_NO",
    ("DOORS_WINDOWS", "m"): "10.14.1.1",
    ("DOOR_WINDOW_FRAMES", "m2"): "9.20.1",
    ("DOOR_WINDOW_SHUTTERS_GLAZING", "no"): "9.96.1",
    ("PAINTING_PUTTY", "m2"): "13.46.1",
    ("DEMOLITION", "m2"): "15.23.1",
    ("DEMOLITION", "m3"): "15.2.1",
    ("SITE_PREP", "ls"): "SITE_PREP_LS",
    ("SITE_PREP", "m2"): "2.31",
    ("SITE_PREP", "m"): "SITE_PREP_LINEAR_M",
    ("EXTERNAL_WORKS_SEPTIC", "m2"): "EXTERNAL_PAVING_SQM",
    ("EXTERNAL_WORKS_SEPTIC", "no"): "MANHOLE_NO",
    ("FIRE_HVAC_ROUGHIN", "m2"): "MEP_AREA_SQM",
    ("ELECTRICAL_ROUGHIN", "m2"): "MEP_AREA_SQM",
    ("ELECTRICAL_FIXTURES", "m2"): "MEP_AREA_SQM",
    ("PLUMBING_ROUGHIN", "m2"): "MEP_AREA_SQM",
    ("RAILINGS_METALWORK", "m2"): "RAILING_SQM",
}


def _dsr_fallback_code(pkg, base, text):
    if (pkg, base) == ("PLASTERING", "m2"):
        return "13.9.2" if re.search(r"\b20\s*mm\b", text) else "13.9.1"
    return DSR_GROUP_FALLBACKS.get((pkg, base))


def norm_for(pkg, text, zone, unit=""):
    if re.search(r"with curing|including curing for", text):
        return None
    if pkg == "MASONRY_WALLS":
        if unit == "m2" or (
            unit != "m3"
            and re.search(
                r"half brick|100\s*mm|115\s*mm|partition|aac|perforated clay|concrete masonry block",
                text,
            )
        ):
            return "6.13.1"
        if re.search(r"brick|block|aac|masonry", text):
            mix = re.search(r"\b1 (4|6)\b", text)
            suffix = "1" if (mix and mix[1] == "4") else "2"
            if zone in {"SUBSTRUCTURE", "PLINTH"}:
                return "6.1." + suffix
            return "6.4." + suffix
    if pkg in {"INTERNAL_PLASTER", "EXTERNAL_PLASTER"}:
        thickness = re.search(r"\b(6|12|15|20)\s*mm\b", text)
        if thickness:
            return {"6": "13.16.1", "12": "13.9.1", "15": "13.10", "20": "13.9.2"}[
                thickness[1]
            ]
        if re.search(r"gypsum|cement plaster|base coat|finish coat|plaster(?:ing)?", text):
            return "13.9.1"
    if pkg == "PAINTING_PUTTY":
        if "putty" in text or "skim coat" in text:
            return "13.80"
        if "acrylic distemper" in text and "prim" in text:
            return "13.41.1"
        if "water proofing cement paint" in text or "waterproofing cement paint" in text:
            return "13.44.1"
        if "weather coat" in text:
            return "13.47.1"
        if "enamel" in text:
            return "13.61.1"
        if re.search(r"\b(?:primer|priming)\b", text):
            return "13.50.3"
        if re.search(r"\b(?:multi surface|epoxy)\b", text):
            return "13.48.1"
        if re.search(
            r"acrylic|emulsion|exterior paint|plastic emulsion|latex paint|2 coat",
            text,
        ):
            return "13.46.1"
        if "colour washing" in text:
            return "13.39.1"
        if "white washing" in text:
            return "13.37.1"
    if pkg == "EXCAVATION" and re.search(
        r"mechani[sz]ed|mechanical|excavator|machine", text
    ):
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
        if element == "beam/slab" or re.search(
            r"\b(?:slab|beam|soffit|lintel|roof|chajja)\b", text
        ):
            return "SHUTTERING_SLAB_BEAM"
        if unit == "m2":
            return "SHUTTERING_WALL_GENERAL"
    if (
        pkg == "FOUNDATION_RCC_MASONRY"
        and re.search(
            r"\brcc\b|reinforced concrete|pile caps?|concrete in foundation", text
        )
        and "masonry" not in text
    ):
        return "RCC_FOOTING"
    if pkg == "PLINTH_BEAM_DPC":
        if unit == "m2":
            return "4.11" if re.search(r"\b50\s*mm\b", text) else "4.10"
        if unit == "m3":
            return "PLINTH_BEAM_CONCRETE"
    if pkg == "FLOORING_TILING":
        if "vitrified" in text:
            return "11.41.2"
        if "marble" in text:
            return "11.23.1"
        if "granite" in text:
            return "11.56.1"
        if re.search(r"skirting|dado", text):
            return "FLOORING_SKIRTING_M" if unit == "m" else "11.22.1.1"
        if re.search(r"laminate|wood|parquet|vinyl|epoxy", text):
            return "FLOORING_WOOD_LAMINATE"
        if re.search(r"ceramic|tile|tiling|azulejo|porcelanato", text):
            return "11.37"
        if "kota stone" in text:
            return "11.26.1"
        if re.search(r"screed|levelling|leveling|cement concrete flooring", text):
            return "11.3.1"
    if pkg == "WATERPROOFING":
        return "22.5" if re.search(r"bathroom|wc|sunken|wet", text) else "22.7.1"
    if pkg == "DEMOLITION":
        if re.search(r"tile|cladding|flooring", text):
            return "15.23.1"
        if re.search(r"plaster|skirting", text):
            return "15.56"
        if re.search(r"brick|masonry", text):
            return "15.7.4"
        if re.search(r"concrete|rcc", text):
            return "15.2.1"
    if pkg == "SITE_PREP":
        if unit == "m":
            return "SITE_PREP_LINEAR_M"
        if "termite" in text:
            return "ANTI_TERMITE_SQM"
        if re.search(r"clearing|stripping|surface dressing|vegetation", text):
            return "2.31"
    if pkg == "PILING" and unit == "m3":
        return "PILING_CONCRETE_CUM"
    if pkg == "ROOF_TRUSS_COVERING":
        if unit == "kg":
            return "10.28"
        if re.search(r"flashing|gutter|downpipe|ridge", text):
            return "12.51.1"
        if re.search(r"sheet|tile|sheeting|covering|truss", text):
            return "12.50"
    if pkg == "FALSE_CEILING" and re.search(
        r"gypsum|drywall|tiled|false ceiling|suspended ceiling", text
    ):
        return "12.52.1"
    if pkg == "DOOR_WINDOW_SHUTTERS_GLAZING":
        if unit == "no" and "tower bolt" in text:
            return "9.97.1"
        if unit == "no" and re.search(
            r"\b(?:bolts?|aldrops?|handles?|hinges?|latche?s?|locks?|closers?|stoppers?)\b",
            text,
        ):
            return "9.96.1"
        if re.search(r"shutter|window|glazing|glass", text):
            return "9.20.1"
    if pkg == "DOOR_WINDOW_FRAMES":
        if unit == "m":
            return "10.14.1.1"
        if unit == "kg":
            return "10.31"
        if unit == "m3":
            return "WOOD_FRAME_CUM"
        if unit == "no":
            return "MS_DOOR_FRAME_NO"
        if re.search(r"upvc|frame|chowkhat|chaukhat", text):
            return "9.117.1"
    if pkg == "PLUMBING_ROUGHIN":
        if unit in {"no", "set"}:
            return "PLUMBING_FITTING_NO"
        if unit == "m" and re.search(r"\b(?:soil|waste|swr|drain|sewer)\b", text):
            return "17.35.1.1"
        if re.search(r"pipe|piping|cpvc|pvc|swr|gi", text) or unit == "m":
            return "18.7.1"
    if pkg == "SANITARY_FIXTURES":
        if re.search(r"\b(?:cock|valve|tap|shower|mixer|spindle|jet)\b", text):
            return "SANITARY_COCK_VALVE_NO"
        if re.search(r"water closet|\bwc\b|squatting pan", text):
            return "17.1.1"
        if re.search(r"basin|sink|urinal|cistern|closet", text):
            return "17.4.1"
        if unit in {"no", "set"}:
            return "SANITARY_FIXTURE_CSR_NO"
    if pkg == "ELECTRICAL_FIXTURES":
        if re.search(r"distribution board|panel|\bdb\b", text):
            return "ELECTRICAL_DB_NO"
        if unit == "point":
            return "ELECTRICAL_POINT_WIRING"
        if unit in {"no", "set"}:
            return "ELECTRICAL_FIXTURE_NO"
    if pkg == "ELECTRICAL_ROUGHIN":
        if unit == "m":
            return "ELECTRICAL_CONDUIT_M"
        if unit == "point":
            return "ELECTRICAL_POINT_WIRING"
        if unit in {"no", "set"}:
            return "ELECTRICAL_FIXTURE_NO"
    if pkg == "RAILINGS_METALWORK":
        if unit == "kg":
            return "10.28"
        if unit == "m":
            return "RAILING_LINEAR_M"
        if re.search(r"grill|grille|railing|handrail", text):
            return "9.48.1"
    if pkg == "EXTERNAL_WORKS_SEPTIC":
        if unit == "no" and re.search(r"manhole|chamber|septic", text):
            return "MANHOLE_NO"
        if unit == "m2" and re.search(r"paving|paver|driveway|sidewalk", text):
            return "EXTERNAL_PAVING_SQM"
    if pkg == "DEWATERING_SHORING" and unit == "m2":
        return "SHORING_TIMBERING_SQM"
    if pkg == "LINTELS_CHAJJAS":
        if unit == "m2" and re.search(
            r"soffit|shutter|centering|chajja|cantilever", text
        ):
            return "SHUTTERING_SLAB_BEAM"
        if unit == "m":
            return "LINTEL_LINEAR_M"
        if unit == "m3":
            return "RCC_SUPERSTRUCTURE"
    return {
        "BACKFILL_COMPACTION": "BACKFILLING",
        "PCC_BLINDING": "PCC_LEAN",
        "REINFORCEMENT": "STEEL_REINFORCEMENT",
        "RCC_COLUMNS": "RCC_SUPERSTRUCTURE",
        "RCC_BEAMS_SLABS": "RCC_SUPERSTRUCTURE",
        "RCC_STAIRCASE": "RCC_SUPERSTRUCTURE",
    }.get(pkg)


PERT_FACTORS = {
    0: (Decimal("0.90"), Decimal("1.15")),
    1: (Decimal("0.85"), Decimal("1.25")),
    2: (Decimal("0.80"), Decimal("1.40")),
    3: (Decimal("0.65"), Decimal("1.65")),
}
_STRUCTURAL_RATIOS = {
    "REINFORCEMENT": [
        ("FOUNDATION_RCC_MASONRY", Decimal(75), "SUBSTRUCTURE", "footing"),
        ("PLINTH_BEAM_DPC", Decimal(100), "PLINTH", "beam/slab"),
        ("RCC_COLUMNS", Decimal(150), "SUPERSTRUCTURE", "column"),
        ("RCC_BEAMS_SLABS", Decimal(95), "SUPERSTRUCTURE", "beam/slab"),
    ],
    "FORMWORK": [
        ("FOUNDATION_RCC_MASONRY", Decimal("2.5"), "SUBSTRUCTURE", "footing"),
        ("PLINTH_BEAM_DPC", Decimal("8.0"), "PLINTH", "beam/slab"),
        ("RCC_COLUMNS", Decimal("11.0"), "SUPERSTRUCTURE", "column"),
        ("RCC_BEAMS_SLABS", Decimal("7.5"), "SUPERSTRUCTURE", "beam/slab"),
    ],
}


def _assign_pert_bounds(group):
    d = group.get("duration")
    if not d:
        group["pert_optimistic"] = None
        group["pert_pessimistic"] = None
        return
    lo, hi = PERT_FACTORS.get(group.get("uncertainty_tier", 1), PERT_FACTORS[1])
    group["pert_optimistic"] = max(1, math.floor(Decimal(d) * lo))
    group["pert_pessimistic"] = max(d, math.ceil(Decimal(d) * hi))


def _critical_pert_summary(groups, edges, graph):
    nodes = graph.get("nodes") or {}
    if not nodes or not graph.get("solved"):
        return dict(pert_mean=None, pert_sigma=None, p50_span=None, p80_span=None)
    by_id = {g["id"]: g for g in groups}
    span = max(float(n["ef"]) for n in nodes.values())
    cur = max(
        (gid for gid, n in nodes.items() if abs(float(n["ef"]) - span) < 1e-6),
        key=lambda gid: float(nodes[gid]["ef"]),
    )
    incoming = defaultdict(list)
    for e in edges:
        if e["p"] in nodes and e["s"] in nodes:
            incoming[e["s"]].append(e)
    cp, seen = [cur], {cur}
    while True:
        cur_es = float(nodes[cur]["es"])
        cur_dur = float(nodes[cur]["duration"])
        prev = None
        for e in incoming[cur]:
            p = e["p"]
            if p in seen or not nodes[p].get("critical"):
                continue
            pdur = float(nodes[p]["duration"])
            wt = {
                "FS": pdur,
                "SS": 0.0,
                "FF": pdur - cur_dur,
                "SF": -cur_dur,
            }[e["rel"]] + float(e["lag"])
            if abs(float(nodes[p]["es"]) + wt - cur_es) < 1e-5:
                prev = p
                break
        if prev is None:
            break
        cp.append(prev)
        seen.add(prev)
        cur = prev
    skew_shift = 0.0
    var_sum = 0.0
    for gid in cp:
        g = by_id[gid]
        m = float(g["duration"])
        o = float(g.get("pert_optimistic") or m)
        p = float(g.get("pert_pessimistic") or m)
        mu = (o + 4.0 * m + p) / 6.0
        sigma = (p - o) / 6.0
        skew_shift += mu - m
        var_sum += sigma * sigma
    pert_mean = round(span + skew_shift, 1)
    pert_sigma = round(math.sqrt(var_sum), 2)
    p80_span = round(pert_mean + 0.84162 * pert_sigma, 1)
    return dict(
        pert_mean=pert_mean,
        pert_sigma=pert_sigma,
        p50_span=pert_mean,
        p80_span=max(pert_mean, p80_span),
    )


def _auto_structural_parts(
    effective_pkg, zone, element, qty, rcc_vols, explicit_elems, has_masonry
):
    """Split monolithic unsplit structural lines into phase/element parts via RCC ratios."""
    if (
        effective_pkg not in _STRUCTURAL_RATIOS
        or zone != "UNSPECIFIED"
        or element is not None
        or qty is None
        or qty <= 0
        or explicit_elems.get(effective_pkg)
    ):
        return None, None
    weighted = [
        (rcc_vols[tp] * coeff, z, el)
        for tp, coeff, z, el in _STRUCTURAL_RATIOS[effective_pkg]
        if rcc_vols.get(tp, Decimal(0)) > 0
    ]
    if len(weighted) >= 2:
        shares = split_value(qty, [w for w, _, _ in weighted])
        parts = [
            (share, z, el, "")
            for share, (_, z, el) in zip(shares, weighted)
            if share > 0
        ]
        if len(parts) >= 2:
            return parts, "Auto-split by RCC volume ratio (verify structural drawings)"
    if effective_pkg == "FORMWORK" and has_masonry:
        shares = split_value(qty, [Decimal(25), Decimal(75)])
        parts = [
            (share, "SUPERSTRUCTURE", el, "")
            for share, el in zip(shares, ("column", "beam/slab"))
            if share > 0
        ]
        if len(parts) >= 2:
            return parts, "Auto-split 25/75 col/slab shuttering (CPWD residential ratio)"
    return None, None


BULK_EXCAVATION_M3 = 100
GANG_CAP = {
    "PLASTERING": 6,
    "INTERNAL_PLASTER": 6,
    "EXTERNAL_PLASTER": 6,
    "FORMWORK": 4,
    "MASONRY_WALLS": 4,
    "FLOORING_TILING": 4,
    "PAINTING_PUTTY": 4,
    "ELECTRICAL_ROUGHIN": 4,
    "ELECTRICAL_FIXTURES": 4,
    "PLUMBING_ROUGHIN": 4,
    "SANITARY_FIXTURES": 4,
    "DOORS_WINDOWS": 4,
}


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
    # Site and substructure work (or the earliest stage present) may open the
    # project. Later work without a predecessor has no sequence evidence.
    rank = {r["id"]: STAGE_RANK.get(r.get("package"), 9) for r in groups}
    opening = max(1, min(rank.values(), default=0))
    unsequenced = [
        r["id"] for r in groups if not predecessors[r["id"]] and rank[r["id"]] > opening
    ]
    while sorter.is_active():
        batch = sorter.get_ready()
        for i in batch:
            if (
                i not in blocked
                and i not in unsequenced
                and by_id[i]["duration"]
                and predecessors[i] <= eligible
            ):
                eligible.add(i)
        sorter.done(*batch)
    kept_edges = [e for e in edges if e["p"] in eligible and e["s"] in eligible]
    graph = network([r for r in groups if r["id"] in eligible], kept_edges)
    graph["cycle"] = cycle
    graph["unsequenced"] = unsequenced
    graph.update(_critical_pert_summary(groups, kept_edges, graph))
    return graph


class SelectBuilding(ValueError):
    def __init__(self, choices):
        super().__init__("Choose a building and reattach the original workbook.")
        self.choices = choices


FINISH_PACKAGES = {
    "PLASTERING",
    "INTERNAL_PLASTER",
    "EXTERNAL_PLASTER",
    "FLOORING_TILING",
    "PAINTING_PUTTY",
    "FALSE_CEILING",
    "DOORS_WINDOWS",
    "DOOR_WINDOW_SHUTTERS_GLAZING",
    "SANITARY_FIXTURES",
    "ELECTRICAL_FIXTURES",
}
SHELL_PACKAGES = {
    "FOUNDATION_RCC_MASONRY",
    "PLINTH_BEAM_DPC",
    "RCC_COLUMNS",
    "RCC_BEAMS_SLABS",
    "MASONRY_WALLS",
    "ROOF_TRUSS_COVERING",
}


def inject_standard_gates(activities):
    """Append universal non-BOQ construction gates (site prep, IS 456 slab curing, handover)."""
    if not activities:
        return activities
    pkgs = {g["package"] for g in activities}
    has_floor_groups = any(g["zone"].startswith("FLOOR_") for g in activities)

    def gate(package, zone, duration, basis):
        idx = len(activities) + 1
        g = dict(
            id=f"P{idx}",
            package=package,
            zone=zone,
            name=" · ".join((package.replace("_", " ").title(), zone)),
            area="",
            allocation_element=None,
            source_rows=[],
            quantities={},
            amount=Decimal(0),
            missing_prices=0,
            basis=basis,
            elements=set(),
            known_effort=Decimal(duration),
            pending_effort_rows=[],
            duration=duration,
            uncertainty_tier=0,
            summary=False,
            assumed=True,
            provisional=False,
        )
        _assign_pert_bounds(g)
        return g

    if pkgs & {"EXCAVATION", "PILING"} and "SITE_PREP" not in pkgs:
        activities.append(
            gate(
                "SITE_PREP",
                "PRECON",
                2,
                "Assumed standard gate · site mobilization & setting-out (not in BOQ)",
            )
        )
    if (
        "RCC_BEAMS_SLABS" in pkgs
        and pkgs & FINISH_PACKAGES
        and "SLAB_CURING" not in pkgs
        and not has_floor_groups
    ):
        slab_zones = {
            g["zone"] for g in activities if g["package"] == "RCC_BEAMS_SLABS"
        }
        curing_zone = (
            "ROOF_TERRACE" if slab_zones == {"ROOF_TERRACE"} else "SUPERSTRUCTURE"
        )
        activities.append(
            gate(
                "SLAB_CURING",
                curing_zone,
                14,
                "Assumed standard gate · IS 456 Cl. 11.3.1 / 13.5 slab curing & stripping (not in BOQ)",
            )
        )
    if (
        pkgs & SHELL_PACKAGES
        and len(pkgs & FINISH_PACKAGES) >= 2
        and "HANDOVER" not in pkgs
    ):
        activities.append(
            gate(
                "HANDOVER",
                "UNSPECIFIED",
                2,
                "Assumed standard gate · final inspection & handover (not in BOQ)",
            )
        )
    return activities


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
    reference_pool=None,
    standard_gates=True,
    dsr_defaults=False,
):
    files = catalogue(root, "mixed")
    identity = hashlib.sha256(content).hexdigest()
    outputs, splits = outputs or {}, splits or {}
    if (overrides or outputs or splits) and identity != fingerprint:
        raise ValueError("Review decisions belong to a different BOQ")
    same = next((n for n, (p, _) in files.items() if p.read_bytes() == content), None)
    charts, index = reference_pool if reference_pool is not None else references(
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
    staged = []
    rcc_vols = defaultdict(Decimal)
    explicit_elems = defaultdict(set)
    has_masonry = False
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
        seq = None
        if not pkg:
            review.append(r)
            seq = sequence_fallback(desc, context, item["unit"])
            if not seq:
                continue
            r["sequence_package"] = seq["package"]
            r["sequence_reason"] = seq["reason"]
        if pkg in NONWORK:
            nonscheduled.append(r)
            continue
        approved_output = decimal_value(outputs[rid]) if rid in outputs else None
        if rid in outputs and (approved_output is None or approved_output <= 0):
            raise ValueError(f"{rid}: crew output must be positive.")
        effective_pkg = seq["package"] if seq else pkg
        base, factor = CONVERSIONS.get(unit, (unit, 1))
        if effective_pkg in {
            "FOUNDATION_RCC_MASONRY",
            "PLINTH_BEAM_DPC",
            "RCC_COLUMNS",
            "RCC_BEAMS_SLABS",
        } and base == "m3" and qty is not None and qty > 0:
            rcc_vols[effective_pkg] += qty * factor
        if effective_pkg in {"FORMWORK", "REINFORCEMENT"} and r.get("element"):
            explicit_elems[effective_pkg].add(r["element"])
        if effective_pkg == "MASONRY_WALLS":
            has_masonry = True
        staged.append((r, seq, rid, approved_output))

    if (set(overrides or {}) | set(splits) | set(outputs)) - {r["id"] for r in rows}:
        raise ValueError("Unknown source row in review decisions")

    for r, seq, rid, approved_output in staged:
        desc, context = r["name"], r["context"]
        unit, zone, qty, amount = r["unit"], r["zone"], r["quantity"], r["amount"]
        effective_pkg = seq["package"] if seq else r["package"]
        base_zone = seq["zone"] if seq else zone
        auto_split_note = None
        if rid in splits:
            parts = allocations(splits[rid], qty, rid)
        elif dsr_defaults:
            auto_parts, auto_split_note = _auto_structural_parts(
                effective_pkg,
                base_zone,
                r.get("element"),
                qty,
                rcc_vols,
                explicit_elems,
                has_masonry,
            )
            parts = auto_parts or [(qty, base_zone, r.get("element"), "")]
        else:
            parts = [(qty, base_zone, r.get("element"), "")]
        r["parts"] = []
        for (qty, zone, element, area), amount in zip(
            parts, split_value(amount, [p[0] for p in parts])
        ):
            key = (
                effective_pkg,
                zone,
                (
                    element
                    if effective_pkg in {"FORMWORK", "REINFORCEMENT"}
                    or area
                    or rid in splits
                    or bool(auto_split_note)
                    else None
                ),
                area,
            )
            if key not in groups:
                groups[key] = dict(
                    id=f"P{len(groups) + 1}",
                    package=effective_pkg,
                    zone=zone,
                    name=" · ".join(
                        filter(
                            None,
                            (
                                effective_pkg.replace("_", " ").title(),
                                zone,
                                key[2],
                                area,
                            ),
                        )
                    ),
                    area=area,
                    allocation_element=key[2],
                    source_rows=[],
                    quantities=defaultdict(Decimal),
                    amount=Decimal(0),
                    missing_prices=0,
                    currencies=set(),
                    bases=set(),
                    elements=set(),
                    known_effort=Decimal(0),
                    pending_effort_rows=[],
                    pending_items=[],
                    used_single=False,
                    used_non_single=False,
                    has_custom_output=False,
                    duration_assumed=False,
                    auto_split=bool(auto_split_note),
                    uncertainty_tier=2 if auto_split_note else 1,
                    crews=1,
                    duration=None,
                    summary=False,
                    provisional=bool(seq),
                    assumed=False,
                )
            group = groups[key]
            if seq:
                group["provisional"] = True
            if auto_split_note:
                group["auto_split"] = True
                group["uncertainty_tier"] = max(group["uncertainty_tier"], 2)
                group["bases"].add(auto_split_note)
            group["source_rows"].append(rid)
            r["activity"] = group["id"]
            group["amount"] += amount or 0
            group["missing_prices"] += amount is None
            if r["currency"]:
                group["currencies"].add(r["currency"])
            base, factor = CONVERSIONS.get(unit, (unit, 1))
            if effective_pkg in {"FORMWORK", "REINFORCEMENT"}:
                group["elements"].add(element)
            if qty is not None and base:
                group["quantities"][base] += qty * factor
            if seq:
                r.update(norm_code=None, effort=None)
                group["pending_effort_rows"].append(rid)
                group["pending_items"].append(
                    dict(
                        base=base,
                        qty_base=qty * factor if (qty is not None and base) else None,
                        text=clean(" ".join((desc, context))),
                    )
                )
                group["bases"].add(seq["reason"])
            else:
                code = norm_for(
                    effective_pkg,
                    clean(" ".join((desc, context, element or ""))),
                    zone,
                    unit=base,
                )
                norm = norms().get(code)
                r.update(norm_code=None, effort=None)
                if approved_output is not None:
                    effort = qty / approved_output
                    group["known_effort"] += effort
                    group["has_custom_output"] = True
                    group["used_non_single"] = True
                    group["uncertainty_tier"] = 0
                    r.update(norm_code="Planner output", effort=effort)
                    group["bases"].add(
                        f"Planner output · {approved_output} {unit}/gang-day"
                    )
                elif norm and qty is not None and qty > 0 and base == unit_of(norm["unit"]):
                    measured = qty * factor
                    effort = _effort_for_norm(norm, measured, balanced=dsr_defaults)
                    r.update(norm_code=code, effort=effort)
                    group["known_effort"] += effort
                    if norm.get("single_artisan"):
                        group["used_single"] = True
                    else:
                        group["used_non_single"] = True
                    if (
                        dsr_defaults
                        and "balanced_days" in norm
                        and norm["balanced_days"] != norm["limiting_days"]
                    ):
                        group["uncertainty_tier"] = max(group["uncertainty_tier"], 2)
                    basis = _norm_basis_text(norm, balanced=dsr_defaults)
                    if effective_pkg == "EXCAVATION":
                        basis += " · mechanised crew assumed"
                    group["bases"].add(basis)
                else:
                    group["pending_effort_rows"].append(rid)
                    group["pending_items"].append(
                        dict(
                            base=base,
                            qty_base=qty * factor
                            if (qty is not None and base)
                            else None,
                            text=clean(" ".join((desc, context))),
                        )
                    )
            r["parts"].append(
                dict(activity=group["id"], quantity=qty, effort=r["effort"])
            )
        if len(parts) > 1:
            r["activity"] = ", ".join(p["activity"] for p in r["parts"])
            efforts = [p["effort"] for p in r["parts"]]
            r["effort"] = sum(efforts) if all(e is not None for e in efforts) else None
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
    proj_slab_m3 = sum(
        (
            g["quantities"].get("m3", Decimal(0))
            for g in groups.values()
            if g["package"] == "RCC_BEAMS_SLABS"
        ),
        Decimal(0),
    )
    proj_flr_m2 = sum(
        (
            g["quantities"].get("m2", Decimal(0))
            for g in groups.values()
            if g["package"] == "FLOORING_TILING"
        ),
        Decimal(0),
    )
    workfront_scale = (
        1
        if proj_flr_m2 <= 500
        else min(5, max(1, round(math.sqrt(float(proj_flr_m2) / 500.0))))
    )
    domestic_file = bool(
        same
        and same.startswith(
            ("RGMCET ", "houseyog_", "dwss_", "IIT Kanpur ", "Govt Staff Quarters - Mamit", "pcbassam_")
        )
    )
    for group in groups.values():
        bases = set(group.pop("bases"))
        pending_items = group.pop("pending_items")
        used_single = group.pop("used_single")
        used_non_single = group.pop("used_non_single")
        has_custom_output = group.pop("has_custom_output")
        currencies = group.pop("currencies")

        fw_m2 = group["quantities"].get("m2", Decimal(0))
        is_outlier = (
            group["package"] == "FORMWORK"
            and not has_custom_output
            and proj_slab_m3 > 0
            and proj_flr_m2 > 0
            and fw_m2 > 30 * proj_slab_m3
            and fw_m2 > 10 * proj_flr_m2
        )
        force_review_outlier = False
        if is_outlier:
            if dsr_defaults:
                capped_m2 = Decimal(10) * proj_slab_m3
                fb_norm = norms().get("SHUTTERING_SLAB_BEAM")
                group["known_effort"] = _effort_for_norm(fb_norm, capped_m2)
                group["pending_effort_rows"] = []
                group["duration_assumed"] = True
                group["uncertainty_tier"] = 3
                used_single, used_non_single = False, True
                bases.add(_norm_basis_text(fb_norm, balanced=True))
                bases.add("Formwork outlier capped at 10 m²/m³ RCC (verify source BOQ)")
            else:
                force_review_outlier = True
                bases.add(
                    "Formwork m² exceeds 30× slab RCC m³ and 10× floor area — verify source quantity"
                )

        if dsr_defaults and not is_outlier and pending_items:
            joined_text = " ".join(it["text"] for it in pending_items)
            resolved_phys = []
            unresolved = []
            for it in pending_items:
                fb_code = _dsr_fallback_code(group["package"], it["base"], joined_text)
                # Bulk digging with no stated method is machine work on Indian sites.
                if (
                    fb_code == "EXCAVATION_MANUAL_DSR"
                    and it["qty_base"] is not None
                    and it["qty_base"] >= BULK_EXCAVATION_M3
                ):
                    fb_code = "EXCAVATION_MECHANICAL"
                    bases.add(
                        f"Method not stated · backhoe assumed for {BULK_EXCAVATION_M3} m3 or more"
                    )
                fb_norm = norms().get(fb_code) if fb_code else None
                if (
                    fb_norm
                    and it["qty_base"] is not None
                    and it["qty_base"] > 0
                    and it["base"] == unit_of(fb_norm["unit"])
                ):
                    resolved_phys.append(
                        (fb_norm, _effort_for_norm(fb_norm, it["qty_base"], balanced=True))
                    )
                else:
                    unresolved.append(it)
            for fb_norm, eff in resolved_phys:
                group["known_effort"] += eff
                if fb_norm.get("single_artisan"):
                    used_single = True
                else:
                    used_non_single = True
                bases.add(_norm_basis_text(fb_norm, balanced=True))
                group["uncertainty_tier"] = max(group["uncertainty_tier"], 2)
                group["duration_assumed"] = True
            if not unresolved:
                group["pending_effort_rows"] = []
            elif group["known_effort"] > 0 and all(
                it["base"] in {"", "ls"}
                or (group["package"] == "DEMOLITION" and it["base"] == "no")
                for it in unresolved
            ):
                group["known_effort"] += Decimal(min(2, len(unresolved)))
                group["pending_effort_rows"] = []
                group["duration_assumed"] = True
                group["uncertainty_tier"] = 3
                bases.add(
                    "Measured physical work timed (+ancillary allowance for ls/unmeasured line)"
                )
            elif (
                group["known_effort"] == 0
                and all(it["base"] == "ls" for it in unresolved)
                and proj_flr_m2 > 0
            ):
                bua_mep = {
                    "ELECTRICAL_ROUGHIN",
                    "PLUMBING_ROUGHIN",
                    "FIRE_HVAC_ROUGHIN",
                    "ELECTRICAL_FIXTURES",
                    "SANITARY_FIXTURES",
                }
                is_inr = bool(
                    (currencies and currencies <= {"INR", "₹"})
                    or (not currencies and (domestic_file or scope == "india"))
                )
                if group["package"] in bua_mep:
                    group["known_effort"] = proj_flr_m2 / Decimal(20)
                    used_single = True
                    group["pending_effort_rows"] = []
                    group["duration_assumed"] = True
                    group["uncertainty_tier"] = 3
                    bases.add(
                        f"Parametric BUA fallback · {proj_flr_m2:.0f} m² ÷ 20 m²/gang-day (verify MEP sub)"
                    )
                elif group["package"] == "EXTERNAL_WORKS_SEPTIC":
                    septic = norms().get("SEPTIC_TANK_LS")
                    group["known_effort"] = (
                        Decimal(1) / Decimal(str(septic["output_per_gang_day"]))
                        if septic
                        else Decimal(6)
                    )
                    group["pending_effort_rows"] = []
                    group["duration_assumed"] = True
                    group["uncertainty_tier"] = 3
                    bases.add(
                        "State PWD CSR parametric · residential septic tank & soak pit (6 d)"
                    )
                elif group["amount"] and group["amount"] > 0 and is_inr:
                    group["known_effort"] = max(
                        Decimal(1),
                        min(Decimal(45), group["amount"] * Decimal("0.35") / Decimal("2500")),
                    )
                    group["pending_effort_rows"] = []
                    group["duration_assumed"] = True
                    group["uncertainty_tier"] = 3
                    bases.add(
                        "INR cost-to-man-day fallback (35% labour @ ₹2,500/gang-day)"
                    )

        missing = len(group["pending_effort_rows"])
        bases_list = sorted(bases)
        if force_review_outlier:
            group["duration"] = None
        elif missing:
            bases_list.append(
                f"{missing} work row(s) need quantity, unit or norm review"
            )
        else:
            eff = group["known_effort"]
            if dsr_defaults and used_single and not used_non_single and eff > 8:
                base_cap = GANG_CAP.get(group["package"], 2)
                scaled_cap = base_cap * workfront_scale
                if (
                    proj_flr_m2 == 0
                    and eff > 80
                    and group["package"]
                    in {
                        "ELECTRICAL_ROUGHIN",
                        "ELECTRICAL_FIXTURES",
                        "PLUMBING_ROUGHIN",
                        "SANITARY_FIXTURES",
                    }
                ):
                    scaled_cap = min(8, base_cap * 2)
                crews = min(scaled_cap, max(1, round(math.sqrt(float(eff) / 8.0))))
                eff = eff / Decimal(crews)
                group["crews"] = crews
                if crews > 1:
                    bases_list.append(f"{crews} trade gangs assumed (CPWD/DSR)")
            elif (
                dsr_defaults
                and workfront_scale > 1
                and not used_single
                and eff > 40
            ):
                crews = min(workfront_scale, max(1, round(math.sqrt(float(eff) / 40.0))))
                eff = eff / Decimal(crews)
                group["crews"] = crews
                if crews > 1:
                    bases_list.append(f"{crews} parallel work fronts assumed (BUA scale)")
            elif dsr_defaults and not used_single and eff > 8:
                # Multi-crew norms state one gang's output; large quantities get
                # more gangs by the same square-root rule and trade caps.
                crews = min(
                    GANG_CAP.get(group["package"], 2),
                    max(1, round(math.sqrt(float(eff) / 8.0))),
                )
                eff = eff / Decimal(crews)
                group["crews"] = crews
                if crews > 1:
                    bases_list.append(f"{crews} gangs assumed for the quantity (CPWD/DSR)")
            group["duration"] = max(1, math.ceil(eff - Decimal("1e-12")))
        _assign_pert_bounds(group)
        group["basis"] = " / ".join(bases_list)
    activities = list(groups.values())
    if standard_gates:
        activities = inject_standard_gates(activities)
    reference_skips = {}
    edges, issues, blocked = transfer(
        activities,
        charts,
        None if rules_only else index,
        reference_skips=reference_skips,
        resolve_lags=dsr_defaults,
    )
    edges, issues, blocked = augment_with_construction_priors(
        activities, edges, issues, blocked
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
            bool(r.get("package"))
            and r["package"] not in NONWORK
            and bool(r.get("activity"))
            for r in rows
        ),
        sequence_matched=sum(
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
