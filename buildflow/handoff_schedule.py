"""Turn a reviewed item-level handoff into a source-linked CPM schedule."""
from __future__ import annotations

from copy import deepcopy
import math

from .calendar import next_working_day, parse_date
from .handoff import SCHEMA_VERSION as HANDOFF_SCHEMA_VERSION
from .models import Activity
from .scheduling import PRODUCTIVITY, calculate_cpm, topological_order


SCHEDULE_SCHEMA_VERSION = "buildflow.item-schedule.v1"
PACKAGE_BY_CLASS = {
    "PRELIMINARIES": "preliminaries", "EXCAVATION": "earthwork",
    "DEWATERING_SHORING": "dewatering_shoring", "PCC": "pcc", "RCC": "rcc",
    "REINFORCEMENT": "reinforcement", "FORMWORK": "formwork",
    "MASONRY": "masonry", "WATERPROOFING": "waterproofing",
    "SEWER_PIPE": "sewer_pipe", "STORM_PIPE": "storm_pipe",
    "PRESSURE_PIPE": "pressure_pipe", "INTERNAL_DRAINAGE": "internal_drainage",
    "MANHOLE": "manhole", "BOREWELL": "borewell",
    "BOREWELL_DRILLING": "borewell", "PLUMBING": "plumbing",
    "ELECTRICAL": "electrical", "EQUIPMENT": "mechanical_equipment",
    "FINISHES": "finishes", "BACKFILL": "backfill",
    "ROAD_REINSTATEMENT": "road_reinstatement", "TESTING": "testing",
}
# Pilot assumptions for handoff-only classes/units. These require planner calibration.
EXTRA_PRODUCTIVITY = {
    ("PRELIMINARIES", "ls"): 1.0, ("PRELIMINARIES", "set"): 1.0,
    ("PRELIMINARIES", "no"): 1.0,
    ("DEWATERING_SHORING", "h"): 8.0, ("DEWATERING_SHORING", "ls"): 1.0,
    ("DEWATERING_SHORING", "no"): 1.0,
    ("BOREWELL_COMPLETION", "m"): 12.0,
    ("BOREWELL_COMPLETION", "m3"): 8.0,
    ("BOREWELL_COMPLETION", "h"): 8.0,
    ("FILTER_MEDIA", "m3"): 8.0,
    ("ACCESSORY", "no"): 8.0, ("ACCESSORY", "set"): 4.0,
    ("PLUMBING", "m"): 30.0, ("PLUMBING", "set"): 1.0,
    ("ELECTRICAL", "set"): 1.0, ("ELECTRICAL", "no"): 12.0,
    ("INTERNAL_DRAINAGE", "point"): 8.0,
    ("EQUIPMENT", "set"): 1.0,
    ("FINISHES", "no"): 8.0,
    ("TESTING", "set"): 1.0, ("TESTING", "ls"): 1.0,
    ("TESTING", "day"): 1.0, ("TESTING", "h"): 8.0,
}


def _productivity(activity_class: str, unit: str) -> float:
    special = EXTRA_PRODUCTIVITY.get((activity_class, unit))
    if special is not None:
        return special
    package = PACKAGE_BY_CLASS.get(activity_class)
    value = PRODUCTIVITY.get(package, {}).get(unit)
    if value is None or value <= 0:
        raise ValueError(f"No duration productivity for {activity_class} measured in {unit}; review the activity")
    return value


def schedule_handoff(
    document: dict, *, start_date: str, workweek_days: int = 6,
    duration_overrides: list[dict] | None = None,
) -> dict:
    """Calculate CPM from the ready handoff's exact activities and predecessor IDs."""
    if not isinstance(document, dict) or document.get("schema_version") != HANDOFF_SCHEMA_VERSION:
        raise ValueError("Expected a primary BuildFlow activity handoff JSON")
    if document.get("status") != "ready" or document.get("issues"):
        raise ValueError("Resolve handoff review issues before scheduling")
    if not isinstance(workweek_days, int) or not 1 <= workweek_days <= 7:
        raise ValueError("Workweek days must be between 1 and 7")
    calendar_start = parse_date(start_date)
    rows = deepcopy(document.get("activities"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("Handoff has no activities")
    ids = [row.get("activity_id") for row in rows]
    if any(not isinstance(aid, str) or not aid for aid in ids) or len(ids) != len(set(ids)):
        raise ValueError("Activity IDs must be present and unique")
    schedulable_ids = {row["activity_id"] for row in rows if row.get("schedulable") is True}
    activities: list[Activity] = []
    for row in rows:
        aid = row["activity_id"]
        if row.get("schedulable") is not True:
            row.update(productivity_per_day=None, duration_days=None, start_day=None,
                       finish_day=None, start_date=None, finish_date=None,
                       total_float_days=None, critical=None, duration_basis="Not physical work")
            continue
        quantity, unit = row.get("quantity"), row.get("unit")
        if not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or quantity <= 0:
            raise ValueError(f"{aid} needs a positive finite quantity")
        if not isinstance(unit, str) or not unit:
            raise ValueError(f"{aid} needs a unit")
        preds = row.get("predecessors")
        if not isinstance(preds, list) or any(pred not in schedulable_ids for pred in preds):
            raise ValueError(f"{aid} has a missing or unschedulable predecessor")
        rate = _productivity(row.get("activity_class", ""), unit)
        activities.append(Activity(
            id=aid, name=row.get("normalized_description") or row.get("original_description") or aid,
            work_package=row["activity_class"], track=row.get("location", ""),
            quantity=quantity, unit=unit, productivity_per_day=rate,
            duration_days=max(1, math.ceil(quantity / rate)), predecessors=list(preds),
            cost=row.get("amount") or 0.0, boq_item_ids=[row.get("boq_item_id", "")],
            assumption=f"Pilot productivity: {rate:g} {unit} per working day; confirm crew and method",
        ))
    topological_order(activities)
    applied: list[dict] = []
    override_ids: set[str] = set()
    by_id = {activity.id: activity for activity in activities}
    for override in duration_overrides or []:
        if not isinstance(override, dict) or set(override) - {"activity_id", "duration_days", "reviewer", "reason"}:
            raise ValueError("Invalid duration override")
        aid = override.get("activity_id")
        if aid not in by_id or aid in override_ids:
            raise ValueError("Duration override has unknown or duplicate activity ID")
        days = override.get("duration_days")
        if isinstance(days, bool) or not isinstance(days, int) or days <= 0:
            raise ValueError("Duration override must be a positive whole number of working days")
        reviewer = str(override.get("reviewer", "")).strip()
        if not reviewer:
            raise ValueError("Duration override requires a reviewer")
        override_ids.add(aid)
        by_id[aid].duration_days = days
        by_id[aid].assumption = f"Planner duration override by {reviewer}"
        applied.append({"activity_id": aid, "duration_days": days, "reviewer": reviewer,
                        "reason": str(override.get("reason", "")).strip()})
    calculate_cpm(activities, calendar_start, workweek_days)
    for row in rows:
        activity = by_id.get(row["activity_id"])
        if activity is None:
            continue
        row.update(productivity_per_day=activity.productivity_per_day,
                   duration_days=activity.duration_days, start_day=activity.start_day,
                   finish_day=activity.finish_day, start_date=activity.start_date,
                   finish_date=activity.finish_date, total_float_days=activity.total_float_days,
                   critical=activity.critical, duration_basis=activity.assumption)
    finish_day = max((activity.finish_day for activity in activities), default=0)
    finish_date = (max((activity.finish_date for activity in activities), default=None)
                   if activities else None)
    return {
        "schema_version": SCHEDULE_SCHEMA_VERSION,
        "handoff_schema_version": document["schema_version"],
        "rule_version": document.get("rule_version"),
        "project_type": document.get("project_type"),
        "source_sha256": document.get("source_sha256"),
        "start_date": next_working_day(calendar_start, workweek_days).isoformat(),
        "workweek_days": workweek_days,
        "duration_working_days": finish_day,
        "finish_date": finish_date,
        "duration_overrides": applied,
        "activities": rows,
    }
