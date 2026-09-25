"""Source-first, item-level BOQ handoff for downstream duration and CPM work."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .models import BOQItem
from .normalization_source import decimal_value
from .taxonomy import classify_item, infer_track


SCHEMA_VERSION = "buildflow.activity-handoff.v1"
RULE_VERSION = "midsem-rules.v6"
PROJECT_TYPES = {"STP", "MEP", "RWH"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
FIELDS = {
    "item": {"item", "item no", "item number", "sl no", "s no", "serial no", "sr no"},
    "description": {"description", "item description", "particulars", "description of item", "work description"},
    "quantity": {"quantity", "qty", "estimated quantity", "total qty"},
    "unit": {"unit", "uom", "units"},
    "rate": {"rate", "unit rate", "quoted rate", "rate in rs", "rate rs", "cpwd rate rs",
             "cpwd dsr rate rs", "cpwd dar rate rs"},
    "amount": {"amount", "total amount", "value", "total", "amount in rs", "amount rs",
               "cpwd amount rs", "cpwd dsr amount rs", "cpwd dar amount rs"},
}
CLASS_BY_PACKAGE = {
    "preliminaries": "PRELIMINARIES", "earthwork": "EXCAVATION",
    "dewatering_shoring": "DEWATERING_SHORING", "pcc": "PCC", "rcc": "RCC",
    "reinforcement": "REINFORCEMENT", "formwork": "FORMWORK",
    "masonry": "MASONRY", "waterproofing": "WATERPROOFING",
    "sewer_pipe": "SEWER_PIPE", "storm_pipe": "STORM_PIPE",
    "pressure_pipe": "PRESSURE_PIPE", "internal_drainage": "INTERNAL_DRAINAGE",
    "manhole": "MANHOLE", "borewell": "BOREWELL", "plumbing": "PLUMBING",
    "electrical": "ELECTRICAL", "mechanical_equipment": "EQUIPMENT",
    "finishes": "FINISHES", "backfill": "BACKFILL",
    "road_reinstatement": "ROAD_REINSTATEMENT", "testing": "TESTING",
}
VALID_CLASSES = set(CLASS_BY_PACKAGE.values()) | {
    "COST_ONLY", "BOREWELL_DRILLING", "BOREWELL_COMPLETION", "FILTER_MEDIA", "ACCESSORY",
    "EXCAVATION_EXTRA_LIFT", "TRENCH_EXCAVATION", "TRENCH_EXTRA_DEPTH", "BEDDING",
    "PIPE_HAUNCHING", "MANHOLE_EXTRA_DEPTH", "STRUCTURAL_STEEL", "GROUTING",
}
ALLOWED_BY_PROJECT = {
    "STP": {"PRELIMINARIES", "EXCAVATION", "EXCAVATION_EXTRA_LIFT", "DEWATERING_SHORING",
            "PCC", "RCC", "REINFORCEMENT", "FORMWORK", "MASONRY", "STRUCTURAL_STEEL",
            "WATERPROOFING", "GROUTING", "PLUMBING", "ELECTRICAL", "EQUIPMENT",
            "FINISHES", "BACKFILL", "TESTING", "ACCESSORY", "COST_ONLY"},
    "MEP": {"PRELIMINARIES", "EXCAVATION", "TRENCH_EXCAVATION", "TRENCH_EXTRA_DEPTH",
            "BEDDING", "PCC", "PIPE_HAUNCHING", "SEWER_PIPE", "STORM_PIPE", "PRESSURE_PIPE",
            "INTERNAL_DRAINAGE", "MANHOLE", "MANHOLE_EXTRA_DEPTH", "ACCESSORY", "BACKFILL",
            "ROAD_REINSTATEMENT", "TESTING", "COST_ONLY"},
    "RWH": {"PRELIMINARIES", "EXCAVATION", "PCC", "RCC", "REINFORCEMENT", "FORMWORK",
            "WATERPROOFING", "BACKFILL", "BOREWELL", "BOREWELL_DRILLING", "BOREWELL_COMPLETION",
            "PLUMBING", "MANHOLE", "ACCESSORY", "FILTER_MEDIA", "TESTING", "FINISHES", "COST_ONLY"},
}
LOCATIONS_BY_PROJECT = {
    "STP": ["TANK", "FOUNDATION", "PLANT_ROOM"],
    "MEP": ["SEWER", "STORM", "PRESSURE", "INTERNAL", "GENERAL"],
    "RWH": ["TANK", "FOUNDATION", "BOREWELL"],
}
UNITS_BY_CLASS = {
    "EXCAVATION": {"m3"}, "PCC": {"m3"}, "RCC": {"m3"},
    "REINFORCEMENT": {"kg", "t"}, "FORMWORK": {"m2", "ft2"},
    "WATERPROOFING": {"m2", "ft2"}, "BACKFILL": {"m3"},
    "SEWER_PIPE": {"m"}, "STORM_PIPE": {"m"}, "PRESSURE_PIPE": {"m"},
    "INTERNAL_DRAINAGE": {"m", "no", "point"}, "MANHOLE": {"no"},
    "BOREWELL": {"m"}, "BOREWELL_DRILLING": {"m"}, "BOREWELL_COMPLETION": {"m", "m3", "h"},
    "FILTER_MEDIA": {"m3"}, "ACCESSORY": {"no", "set"},
    "ROAD_REINSTATEMENT": {"m2", "m"},
    "MASONRY": {"m3", "m2"}, "FINISHES": {"m2", "ft2", "no"},
    "PLUMBING": {"m", "no", "point", "set"},
    "ELECTRICAL": {"m", "no", "point", "set"}, "EQUIPMENT": {"no", "set"},
    "TESTING": {"no", "set", "ls", "day", "h"},
    "PRELIMINARIES": {"ls", "set", "no"}, "DEWATERING_SHORING": {"day", "h", "ls", "no", "m2"},
    "EXCAVATION_EXTRA_LIFT": {"m3"}, "TRENCH_EXCAVATION": {"m"},
    "TRENCH_EXTRA_DEPTH": {"m"}, "BEDDING": {"m3"}, "PIPE_HAUNCHING": {"m"},
    "MANHOLE_EXTRA_DEPTH": {"m"}, "STRUCTURAL_STEEL": {"kg", "t"},
    "GROUTING": {"no", "m", "m2", "m3"},
}
UNIT_MAP = {
    "cum": "m3", "m3": "m3", "cubicmetre": "m3", "cubicmeter": "m3",
    "sqm": "m2", "m2": "m2", "sqft": "ft2", "ft2": "ft2",
    "kg": "kg", "kilogram": "kg", "tonne": "t", "ton": "t", "mt": "t", "t": "t",
    "m": "m", "metre": "m", "meter": "m", "rm": "m", "rmt": "m",
    "no": "no", "nos": "no", "number": "no", "each": "no", "ea": "no",
    "set": "set", "sets": "set", "ls": "ls", "lumpsum": "ls",
    "h": "h", "hr": "h", "hrs": "h", "hour": "h", "hours": "h",
    "day": "day", "days": "day", "point": "point", "points": "point",
}
EDITABLE = {"normalized_description", "activity_class", "location", "quantity", "unit", "rate", "amount", "predecessors"}


def _header_name(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _columns(row: list[object]) -> dict[str, int]:
    found = {}
    for index, value in enumerate(row):
        name = _header_name(value)
        for field, aliases in FIELDS.items():
            qualified_quantity = field == "quantity" and bool(re.fullmatch(
                r"(?:qty|quantity|estimated quantity|total qty) x\d+ tanks?", name))
            if (name in aliases or qualified_quantity) and field not in found:
                found[field] = index
    return found


def _value(row: list[object], columns: dict[str, int], field: str):
    index = columns.get(field)
    return row[index] if index is not None and index < len(row) else None


def _child_item_id(parent: str, child: str) -> bool:
    return bool(re.fullmatch(re.escape(parent) + r"(?:[A-Za-z]|[.\-/].+)", child))


def _simple_child_id(value: str) -> bool:
    return bool(re.fullmatch(r"(?:[A-Za-z]|[ivxlcdm]+)\)?", value.strip(), re.I))


def _variant_leaf_description(value: object) -> bool:
    return bool(re.match(r"^\s*\d+(?:\.\d+)?\s*(?:mm|od|dia)\b", str(value or ""), re.I))


def _source_rows(content: bytes, filename: str):
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        decoded = content.decode("utf-8-sig")
        try:
            dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(decoded), dialect))
        yield Path(filename).stem, rows, rows
    elif suffix in {".xlsx", ".xlsm"}:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 50 * 1024 * 1024:
                    raise ValueError("Expanded workbook exceeds 50 MB")
            book = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
            formulas = load_workbook(io.BytesIO(content), data_only=False, read_only=True)
            for sheet in list(book) + list(formulas):
                if sheet.max_row is None or sheet.max_column is None:
                    sheet.calculate_dimension(force=True)
            if len(book.worksheets) > 100 or sum(s.max_row * s.max_column for s in book) > 250_000:
                raise ValueError("Workbook exceeds the review sheet or cell limit")
            for sheet in book:
                yield sheet.title, [list(row) for row in sheet.iter_rows(values_only=True)], [
                    list(row) for row in formulas[sheet.title].iter_rows(values_only=True)]
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise ValueError("Could not read Excel BOQ") from exc
    else:
        raise ValueError("Supported BOQ formats are .csv, .xlsx and .xlsm")


def _extract(content: bytes, filename: str) -> list[dict]:
    result = []
    for sheet, rows, formula_rows in _source_rows(content, filename):
        match = next(((index, _columns(row)) for index, row in enumerate(rows[:40])
                      if {"description", "quantity"} <= _columns(row).keys()), None)
        if match is None:
            continue
        header_index, columns = match
        data_start = header_index + 1
        if "rate" not in columns and "amount" not in columns:
            # Comparative statements often put bidder names above repeated Rate/Amount pairs.
            for candidate in range(header_index + 1, min(header_index + 3, len(rows))):
                names = [_header_name(value) for value in rows[candidate]]
                pairs = [(i, i + 1) for i, name in enumerate(names[:-1])
                         if name.startswith("rate") and names[i + 1].startswith("amount")]
                if pairs:
                    reference_pairs = [pair for pair in pairs if re.search(
                        r"\b(?:cpwd|dsr|dar)\b", " ".join(str(value or "") for value in
                            rows[header_index][pair[0]:pair[1] + 1]), re.I)]
                    columns["rate"], columns["amount"] = (reference_pairs or pairs)[-1]
                    data_start = candidate + 1
                    break
        section_id = ""
        section_headings: list[dict] = []
        parent_id = ""
        parent_headings: list[dict] = []
        headings: list[dict] = []
        last_was_item = False
        for row_number, row in enumerate(rows[data_start:], data_start + 1):
            formula_row = formula_rows[row_number - 1] if row_number <= len(formula_rows) else []
            description = str(_value(row, columns, "description") or "").strip()
            raw = {field: _value(row, columns, field) for field in FIELDS}
            formula_values = {field: _value(formula_row, columns, field) for field in FIELDS}
            uncached = {field: value for field, value in formula_values.items()
                        if isinstance(value, str) and value.startswith("=") and raw[field] is None}
            if description and re.match(r"^(?:grand total|sub[ -]?total|total|discount amount|time\s*line for completion)\b", description, re.I):
                continue
            if not description and raw["quantity"] in (None, "") and raw["unit"] in (None, "") and re.match(
                r"^(?:grand total|sub[ -]?total|total|final amount)$", str(raw["item"] or "").strip(), re.I):
                continue
            item_id = str(raw["item"] if raw["item"] not in (None, "") else "").strip()
            measured = any(raw[field] not in (None, "") or field in uncached
                           for field in ("quantity", "unit", "amount")) or bool(item_id and (
                               raw["rate"] not in (None, "") or "rate" in uncached))
            heading = {"text": description, "row": row_number,
                       "cell": f"{get_column_letter(columns['description'] + 1)}{row_number}"}
            part = re.match(r"^part\s+([A-Z])\b", description, re.I)
            if part and not measured:
                section_id, section_headings = part.group(1).upper(), [heading]
                parent_id, parent_headings, headings = "", [], []
                last_was_item = False
                continue
            if re.fullmatch(r"[A-Z]", item_id) and not measured and description:
                section_id, section_headings = item_id, [heading]
                parent_id, parent_headings, headings = "", [], []
                last_was_item = False
                continue
            if item_id and not measured and description:
                following = rows[row_number:]
                next_detail = next((next_row for next_row in following
                                    if _value(next_row, columns, "item") not in (None, "")
                                    or _value(next_row, columns, "quantity") not in (None, "")), None)
                next_value = _value(next_detail, columns, "item") if next_detail else None
                next_id = str(next_value if next_value not in (None, "") else "").strip()
                if next_detail and (_child_item_id(item_id, next_id) or _simple_child_id(next_id)
                                    or _variant_leaf_description(_value(next_detail, columns, "description"))
                                    or not next_id and _value(next_detail, columns, "quantity") not in (None, "")):
                    nested = bool(parent_id and (_child_item_id(parent_id, item_id) or _simple_child_id(item_id)))
                    parent_id = item_id
                    parent_headings = ((parent_headings if nested else headings[-3:]) + [heading])[-4:]
                    headings = []
                    last_was_item = False
                    continue
            if not item_id and not measured:
                if description:
                    if parent_id:
                        parent_headings.append(heading)
                    elif last_was_item and description.startswith(("(", "[")) and result:
                        result[-1]["description"] += " " + description
                        result[-1].setdefault("continuations", []).append(heading)
                    else:
                        if last_was_item:
                            headings = []
                        headings.append(heading)
                        headings = headings[-3:]
                    last_was_item = False
                continue
            if (parent_id and not item_id and measured and "item" not in uncached
                    and row_number > parent_headings[-1]["row"] + 1):
                parent_id, parent_headings = "", []
            if (parent_id and item_id and item_id != parent_id
                    and not (_child_item_id(parent_id, item_id) or _simple_child_id(item_id)
                             or _variant_leaf_description(description))):
                parent_id, parent_headings = "", []
            source_values = {field: uncached.get(field, raw[field]) for field in FIELDS}
            cells = {field: f"{get_column_letter(index + 1)}{row_number}" for field, index in columns.items()}
            scoped_id = item_id or parent_id
            if item_id and _simple_child_id(item_id) and parent_headings:
                scoped_id = f"R{parent_headings[-1]['row']}-{item_id}"
            elif item_id and _simple_child_id(item_id) and headings:
                scoped_id = f"R{headings[-1]['row']}-{item_id}"
            elif not scoped_id:
                scoped_id = f"R{row_number}"
            if section_id and scoped_id:
                scoped_id = f"{section_id}-{scoped_id}"
            result.append({"sheet": sheet, "row": row_number,
                           "headings": (section_headings + parent_headings + headings).copy(),
                           "scoped_item_id": scoped_id,
                           "source_values": source_values, "cells": cells, "uncached": uncached, **raw})
            last_was_item = True
    if not result:
        raise ValueError("No BOQ item rows found under a Description and Quantity header")
    return result


def _number(value, activity_id: str, field: str, issues: list[dict]):
    if isinstance(value, str) and re.sub(r"[^a-z]", "", value.lower()) in {"ro", "rateonly"}:
        return None
    try:
        number = decimal_value(value)
    except ValueError:
        issues.append({"activity_id": activity_id, "code": "INVALID_NUMBER", "field": field,
                       "message": f"Review the {field} source cell"})
        return None
    return float(number) if number is not None else None


def _unit(value: object) -> str:
    text = re.sub(r"[\s.]", "", str(value or "").lower())
    return UNIT_MAP.get(text, "")


def _location(text: str, project_type: str, activity_class: str, original: str = "") -> str:
    lower = text.lower()
    if project_type == "MEP":
        fixed = {"SEWER_PIPE": "SEWER", "STORM_PIPE": "STORM",
                 "PRESSURE_PIPE": "PRESSURE", "INTERNAL_DRAINAGE": "INTERNAL"}
        if activity_class in fixed:
            return fixed[activity_class]
        track = infer_track(lower, "")
        return {"sewer": "SEWER", "storm": "STORM", "pressure": "PRESSURE",
                "internal": "INTERNAL"}.get(track, "GENERAL")
    if project_type == "RWH":
        if activity_class == "RCC" and re.search(r"\b(?:foundation|footing)\b", original, re.I):
            return "FOUNDATION"
        if activity_class in {"MANHOLE", "ACCESSORY"}:
            return "BOREWELL" if re.search(r"\bbore\s*-?\s*well\b", original, re.I) else "TANK"
        if activity_class == "PLUMBING" and re.search(r"\bvent pipe\b", original, re.I):
            return "BOREWELL"
        return "BOREWELL" if activity_class.startswith("BOREWELL") or re.search(
            r"bore\s*-?\s*well", lower) else "TANK"
    if activity_class == "RCC" and re.search(r"\b(?:walls?|roof|slabs?|staircase)\b", lower):
        return "TANK"
    if "plant room" in lower:
        return "PLANT_ROOM"
    if "foundation" in lower:
        return "FOUNDATION"
    return "TANK"


def _mep_pipe_class(text: str) -> str | None:
    lower = text.lower()
    if not re.search(r"\bpipes?\b", lower):
        return None
    if re.search(r"\b(?:hdpe|polyeth?elene|pressure pipes?|domestic\s+water)\b", lower):
        return "PRESSURE_PIPE"
    return {
        "sewer": "SEWER_PIPE",
        "storm": "STORM_PIPE",
        "pressure": "PRESSURE_PIPE",
        "internal": "INTERNAL_DRAINAGE",
    }.get(infer_track(lower, ""))


def _classify(text: str, unit: str, activity_id: str, issues: list[dict], project_type: str) -> str:
    lower = text.lower()
    if "surcharge" in lower:
        return "COST_ONLY"
    if project_type == "STP" and "extra lift" in lower:
        return "EXCAVATION_EXTRA_LIFT"
    if "extra lift" in lower:
        return "COST_ONLY"
    if re.search(r"\bfoot\s*rest\b", text, re.I):
        return "ACCESSORY"
    if project_type == "MEP" and re.search(r"\bextra depth\b", lower) and re.search(r"\bman\s*holes?\b", lower):
        return "MANHOLE_EXTRA_DEPTH"
    if re.search(r"\b(?:man\s*holes?|manholes?)\b", text, re.I):
        return "MANHOLE"
    if re.search(r"\b(?:backfill\w*|back\s+fill\w*|refill\w*|filling (?:available )?excavated earth)\b", text, re.I):
        return "BACKFILL"
    if project_type == "MEP" and re.search(r"\bextra\b.*\b(?:excavat|depth)", lower):
        return "TRENCH_EXTRA_DEPTH"
    if (project_type == "MEP" and unit == "m" and re.search(r"\bexcavat\w*\b", text, re.I)
            and re.search(r"\btrench(?:es)?\b", text, re.I)):
        return "TRENCH_EXCAVATION"
    if (project_type == "MEP" and re.search(r"\bhaunch(?:es|ing)?\b", lower)
            and re.search(r"\b(?:cement concrete|bed concrete)\b", lower)):
        return "PIPE_HAUNCHING"
    if project_type == "MEP" and re.search(r"\b(?:filling sand|graded stone aggregate|\bgsb\b)", lower):
        return "BEDDING"
    if project_type == "MEP":
        pipe_class = _mep_pipe_class(text)
        if pipe_class:
            return pipe_class
    if project_type == "STP" and re.search(r"\b(?:steel work|m\.?s\.? tube|gratings?|guard bar|railings?|brackets?|gates?)\b", lower):
        return "STRUCTURAL_STEEL"
    if project_type == "STP" and re.search(r"\binjection grouting\b", lower):
        return "GROUTING"
    if project_type == "STP" and re.search(r"\bpuddle flang", lower):
        return "PLUMBING"
    if project_type == "STP" and re.search(r"\b(?:tapecrete|fastflex|coal tar epoxy)\b", lower):
        return "WATERPROOFING"
    if project_type == "STP" and re.search(r"\b(?:flooring|distemper\w*|paint\w*|plaster\w*|putty|tiles?|kota stone)\b", lower):
        return "FINISHES"
    if project_type == "STP" and unit in {"kg", "t"} and re.search(r"\b(?:reinforcement|tmt|bars?)\b", lower):
        return "REINFORCEMENT"
    if re.search(r"\b(?:drill\w*|boring)\b", text, re.I) and re.search(r"\b(?:bore\s*-?\s*well|bore\s*hole|drill)\w*\b", text, re.I):
        return "BOREWELL_DRILLING"
    if project_type == "RWH" and re.search(r"\b(?:screen|slotted)\b", text, re.I) and re.search(r"\bpipe\b", text, re.I):
        return "BOREWELL_COMPLETION"
    if re.search(r"\b(?:slotted|screen\s*pipe|packing|cleaning)\b", text, re.I) and re.search(
        r"\b(?:bore\s*-?\s*well|bore\s*hole|bore\s*assembly|pipe assembly)\b", text, re.I):
        return "BOREWELL_COMPLETION"
    if re.search(r"\b(?:boulders|gravels?|coarse sand)\b", text, re.I) and re.search(
        r"\b(?:recharge pit|gravels filling work)\b", text, re.I):
        return "FILTER_MEDIA"
    if re.search(r"\bvent pipe\b", text, re.I):
        return "PLUMBING"
    if re.search(r"\b(?:backfill\w*|back\s+fill\w*|refill\w*|filling (?:available )?excavated earth)\b", text, re.I):
        return "BACKFILL"
    if (project_type == "MEP" and unit == "m" and re.search(r"\bexcavat\w*\b", text, re.I)
            and re.search(r"\btrench(?:es)?\b", text, re.I)):
        return "TRENCH_EXCAVATION"
    if re.search(r"\b(?:excavat\w*|earth\s*work)\b", text, re.I):
        return "EXCAVATION"
    if project_type == "STP" and re.search(r"\b(?:brick work|brick masonry|cement mortar)\b", text, re.I):
        return "MASONRY"
    if unit == "m3" and re.search(r"\b(?:M\s*\d\d|RCC|ready.mixed concrete)\b", text, re.I):
        return "RCC"
    if unit == "m3" and re.search(r"\b(?:cement concrete|concrete\s+1\s*:\s*4\s*:\s*8)\b", text, re.I) and not re.search(r"\b(?:M\s*\d\d|reinforced|RCC)\b", text, re.I):
        return "PCC"
    if re.search(r"\b(?:borewell|bore\s+well)\b", text, re.I):
        if re.search(r"\bdrill\w*\b", text, re.I):
            return "BOREWELL_DRILLING"
        if re.search(r"\b(?:completion|slotted|screen|packing)\b", text, re.I):
            return "BOREWELL_COMPLETION"
    if re.search(r"\b(?:np3|np4|storm)\b", text, re.I) and re.search(r"\bpipes?\b", text, re.I):
        return "STORM_PIPE"
    if re.search(r"\b(?:dwc|sewer)\b", text, re.I) and re.search(r"\bpipes?\b", text, re.I):
        return "SEWER_PIPE"
    if re.search(r"\b(?:hdpe|pressure)\b", text, re.I) and re.search(r"\bpipes?\b", text, re.I):
        return "PRESSURE_PIPE"
    if re.search(r"\brecharge\b", text, re.I) and not re.search(r"\b(?:bore|well|drill)\w*\b", text, re.I):
        return "UNKNOWN"
    item = BOQItem(activity_id, text, unit, 1, 0, 0)
    classify_item(item)
    activity_class = CLASS_BY_PACKAGE.get(item.work_package, "UNKNOWN")
    return "UNKNOWN" if item.confidence is not None and item.confidence < 0.68 else activity_class


def _ids(rows: list[dict], classes: set[str], location: str | None = None) -> list[str]:
    return [row["activity_id"] for row in rows if row["schedulable"]
            and row["activity_class"] in classes
            and (location is None or row["location"] == location)]


def _first_available(rows: list[dict], groups: list[set[str]], location: str | None = None) -> list[str]:
    for group in groups:
        found = _ids(rows, group, location)
        if found:
            return found
    return []


def _rwh_tank_borewell_context(row: dict) -> bool:
    return bool(re.search(r"bore\s*-?\s*well.*\bin each tank\b", row["normalized_description"], re.I))


def _predecessors(row: dict, rows: list[dict], project_type: str) -> list[str]:
    cls, loc = row["activity_class"], row["location"]
    if not row["schedulable"]:
        return []
    if cls in {"EXCAVATION", "BOREWELL", "BOREWELL_DRILLING", "DEWATERING_SHORING"}:
        if cls == "EXCAVATION" and project_type == "STP":
            shoring = _ids(rows, {"DEWATERING_SHORING"})
            if shoring:
                return shoring
        if cls == "BOREWELL_DRILLING" and project_type == "RWH" and _rwh_tank_borewell_context(row):
            tank_pcc = _ids(rows, {"PCC"}, "TANK") or _ids(rows, {"PCC"}, "FOUNDATION")
            if tank_pcc:
                return tank_pcc
        return _ids(rows, {"PRELIMINARIES"})
    if project_type in {"STP", "RWH"}:
        earlier = rows[:rows.index(row)]

        def structural(groups: list[set[str]]) -> list[str]:
            if project_type == "RWH" and loc in {"FOUNDATION", "TANK"}:
                other = "TANK" if loc == "FOUNDATION" else "FOUNDATION"
                for group in groups:
                    found = _ids(rows, group, loc) or _ids(rows, group, other)
                    if found:
                        return found
                return []
            local = _first_available(rows, groups, loc)
            if local:
                return local
            return _first_available(rows, groups) if project_type == "STP" else []

        if cls == "BOREWELL_COMPLETION":
            preceding = _ids(earlier, {"BOREWELL_COMPLETION"}, "BOREWELL")
            return preceding[-1:] or _ids(rows, {"BOREWELL_DRILLING"}, "BOREWELL")
        if cls == "FILTER_MEDIA":
            preceding = _ids(earlier, {"FILTER_MEDIA"}, loc)
            return preceding[-1:] or structural([{"RCC"}, {"PCC"}, {"EXCAVATION"}])
        if cls in {"MANHOLE", "ACCESSORY"}:
            if project_type == "RWH" and loc == "BOREWELL":
                return _first_available(earlier, [{"BOREWELL_COMPLETION"}, {"BOREWELL_DRILLING"}], loc)[-1:]
            return structural([{"RCC"}, {"PCC"}])
        if cls == "PCC":
            return structural([{"EXCAVATION"}])
        if cls in {"REINFORCEMENT", "FORMWORK"}:
            return structural([{"PCC"}, {"EXCAVATION"}])
        if cls == "RCC":
            if project_type == "RWH" and loc == "TANK":
                foundation = _ids(earlier, {"RCC"}, "FOUNDATION")
                if foundation:
                    return foundation
            return structural([{"REINFORCEMENT", "FORMWORK"}, {"PCC"}, {"EXCAVATION"}])
        if cls == "WATERPROOFING":
            return structural([{"RCC"}])
        if cls == "BACKFILL":
            return structural([{"WATERPROOFING"}, {"RCC"}])
        if cls == "FINISHES":
            return _first_available(rows, [{"MASONRY"}, {"RCC"}, {"PCC"}])
        if cls in {"EQUIPMENT", "ELECTRICAL", "PLUMBING", "MASONRY"}:
            if project_type == "STP" and loc == "PLANT_ROOM":
                return _first_available(rows, [{"RCC"}, {"PCC"}])
            if project_type == "RWH" and loc == "BOREWELL":
                if cls == "PLUMBING" and re.search(r"\bvent pipe\b", row["original_description"], re.I) and _rwh_tank_borewell_context(row):
                    tank_structure = _ids(rows, {"RCC"}, "TANK")
                    if tank_structure:
                        return tank_structure
                return _first_available(earlier, [{"BOREWELL_COMPLETION"}, {"BOREWELL_DRILLING"}], loc)[-1:]
            return _first_available(rows, [{"RCC"}, {"PCC"}], loc)
        if cls == "TESTING":
            terminal = {"BACKFILL", "WATERPROOFING", "EQUIPMENT", "ELECTRICAL", "PLUMBING", "FINISHES", "FILTER_MEDIA", "MANHOLE", "ACCESSORY"}
            found = _ids(rows, terminal)
            bore = _first_available(rows, [{"BOREWELL_COMPLETION"}, {"BOREWELL_DRILLING", "BOREWELL"}], "BOREWELL")
            tank = _first_available(rows, [{"RCC"}, {"PCC"}, {"EXCAVATION"}], "TANK") if project_type == "RWH" else []
            result = sorted(set(found + bore + tank))
            return result or _ids(rows, {"RCC", "PCC", "EXCAVATION"})
        return []
    if cls in {"SEWER_PIPE", "STORM_PIPE", "PRESSURE_PIPE", "INTERNAL_DRAINAGE"}:
        preparation = (_ids(rows, {"BEDDING", "PCC"}, loc)
                       + _ids(rows, {"TRENCH_EXTRA_DEPTH"}, loc))
        return sorted(set(preparation)) or _ids(rows, {"TRENCH_EXCAVATION", "EXCAVATION"}, loc)
    if cls in {"BEDDING", "PCC", "TRENCH_EXTRA_DEPTH"}:
        return _ids(rows, {"TRENCH_EXCAVATION", "EXCAVATION"}, loc)
    if cls == "PIPE_HAUNCHING":
        return _first_available(rows, [{"SEWER_PIPE", "STORM_PIPE", "PRESSURE_PIPE"},
                                       {"TRENCH_EXTRA_DEPTH"}, {"TRENCH_EXCAVATION", "EXCAVATION"}], loc)
    if cls == "MANHOLE":
        return _first_available(rows, [{"SEWER_PIPE", "STORM_PIPE"},
                                       {"TRENCH_EXCAVATION", "EXCAVATION"}], loc)
    if cls == "MANHOLE_EXTRA_DEPTH":
        return _ids(rows, {"MANHOLE"}, loc)
    if cls == "ACCESSORY":
        return _ids(rows, {"MANHOLE"}, loc)
    if cls == "BACKFILL":
        return _first_available(rows, [{"MANHOLE"}, {"SEWER_PIPE", "STORM_PIPE", "PRESSURE_PIPE"}, {"EXCAVATION"}], loc)
    if cls == "ROAD_REINSTATEMENT":
        return _first_available(rows, [{"BACKFILL"}, {"MANHOLE", "SEWER_PIPE", "STORM_PIPE", "PRESSURE_PIPE"}])
    if cls == "TESTING":
        return _first_available(rows, [{"ROAD_REINSTATEMENT", "INTERNAL_DRAINAGE"}, {"BACKFILL"}])
    return []


def _validate_graph(rows: list[dict], issues: list[dict]):
    by_id = {row["activity_id"]: row for row in rows}
    if len(by_id) != len(rows):
        issues.append({"activity_id": None, "code": "DUPLICATE_ACTIVITY_ID", "message": "Activity IDs must be unique"})
        return
    if any(not row["schedulable"] and row["predecessors"] for row in rows):
        raise ValueError("Cost-only or zero-quantity rows cannot have predecessors")
    visiting, visited = set(), set()

    def visit(activity_id: str):
        if activity_id in visiting:
            raise ValueError("Activity predecessor cycle detected")
        if activity_id in visited:
            return
        visiting.add(activity_id)
        for pred in by_id[activity_id]["predecessors"]:
            if pred not in by_id or not by_id[pred]["schedulable"]:
                raise ValueError(f"Invalid predecessor {pred} for {activity_id}")
            visit(pred)
        visiting.remove(activity_id)
        visited.add(activity_id)

    for row in rows:
        visit(row["activity_id"])


def build_handoff(content: bytes, filename: str, project_type: str, *, decisions: list[dict] | None = None) -> dict:
    project_type = project_type.upper().strip()
    if project_type not in PROJECT_TYPES:
        raise ValueError("Project type must be STP, MEP or RWH")
    if not filename or Path(filename).name != filename or "\\" in filename:
        raise ValueError("A source filename, not a path, is required")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("BOQ exceeds the 20 MB limit")
    source_rows = _extract(content, filename)
    issues: list[dict] = []
    activities = []
    for index, source in enumerate(source_rows, 1):
        activity_id = f"A{index:03d}"
        original = str(source["description"] or "").strip()
        combined = " — ".join(part for part in ([heading["text"] for heading in source["headings"]] + [original]) if part)
        unit = _unit(source["unit"])
        quantity_marker = re.sub(r"[^a-z]", "", str(source["quantity"] or "").lower())
        exclusion_reason = "RATE_ONLY" if quantity_marker in {"ro", "rateonly"} else None
        quantity = _number(source["quantity"], activity_id, "quantity", issues)
        rate = _number(source["rate"], activity_id, "rate", issues)
        amount = _number(source["amount"], activity_id, "amount", issues)
        amount_formula = str(source["uncached"].get("amount", ""))
        compact_formula = re.sub(r"[\s$]", "", amount_formula).upper()
        quantity_cell = source["cells"].get("quantity", "").upper()
        rate_cell = source["cells"].get("rate", "").upper()
        simple_amount_formula = compact_formula in {
            f"={quantity_cell}*{rate_cell}", f"={rate_cell}*{quantity_cell}"
        }
        if amount is None and quantity is not None and rate is not None and (
                "amount" not in source["uncached"] or simple_amount_formula):
            amount = float(Decimal(str(quantity)) * Decimal(str(rate)))
        for field in source["uncached"]:
            if field == "amount" and simple_amount_formula:
                continue
            issues.append({"activity_id": activity_id, "code": "UNCACHED_FORMULA", "field": field,
                           "message": f"The {field} formula has no stored value; enter a reviewed value"})
        activity_class = _classify(combined, unit, activity_id, issues, project_type)
        row = {
            "activity_id": activity_id,
            "boq_item_id": source["scoped_item_id"] or f"{source['sheet']}:{source['row']}",
            "original_description": original,
            "normalized_description": combined,
            "activity_class": activity_class,
            "location": _location(combined, project_type, activity_class, original),
            "quantity": quantity, "unit": unit, "rate": rate, "amount": amount,
            "predecessors": [],
            "schedulable": not exclusion_reason and activity_class != "COST_ONLY" and quantity is not None and quantity > 0,
            "exclusion_reason": exclusion_reason,
            "source": {"file": filename, "sheet": source["sheet"], "row": source["row"],
                       "cells": source["cells"], "headings": source["headings"],
                       "continuations": source.get("continuations", [])},
            "source_values": {field: value if value is None or isinstance(value, (str, int, float, bool)) else str(value)
                              for field, value in source["source_values"].items()},
        }
        activities.append(row)
        if not original:
            issues.append({"activity_id": activity_id, "code": "MISSING_DESCRIPTION", "field": "original_description", "message": "Source item needs a description"})
        if quantity is None and not exclusion_reason:
            issues.append({"activity_id": activity_id, "code": "MISSING_QUANTITY", "field": "quantity", "message": "Enter or confirm the project quantity"})
        if not unit:
            issues.append({"activity_id": activity_id, "code": "UNKNOWN_UNIT", "field": "unit", "message": "Confirm the source unit"})

    applied = []
    used = set()
    dependency_overrides = {}
    for decision in decisions or []:
        if not isinstance(decision, dict) or set(decision) - (EDITABLE | {"activity_id", "reviewer", "reason"}):
            raise ValueError("Invalid review decision fields")
        activity_id = decision.get("activity_id")
        if activity_id in used or activity_id not in {row["activity_id"] for row in activities}:
            raise ValueError("Duplicate or unknown decision activity ID")
        if not decision.get("reviewer", "").strip() or not set(decision).intersection(EDITABLE):
            raise ValueError("A reviewer and at least one edited field are required")
        used.add(activity_id)
        row = next(row for row in activities if row["activity_id"] == activity_id)
        for field in EDITABLE & decision.keys():
            value = decision[field]
            if field == "activity_class" and value not in VALID_CLASSES:
                raise ValueError("Unknown activity class")
            if field in {"quantity", "rate", "amount"}:
                value = _number(value, activity_id, field, issues)
                if value is not None and value < 0:
                    raise ValueError(f"{field} cannot be negative")
            if field == "unit":
                value = _unit(value)
            if field == "predecessors":
                if not isinstance(value, list) or any(not isinstance(pred, str) or not pred.strip() for pred in value):
                    raise ValueError("Predecessors must be a list of activity IDs")
                value = sorted(set(value))
                dependency_overrides[activity_id] = value
            if field in {"location", "normalized_description"}:
                value = str(value).strip()
                if not value:
                    raise ValueError(f"{field} cannot be blank")
            row[field] = value
        row["schedulable"] = (not row.get("exclusion_reason") and row["activity_class"] != "COST_ONLY"
                              and row["quantity"] is not None and row["quantity"] > 0)
        applied.append({"activity_id": activity_id, "reviewer": decision["reviewer"].strip(),
                        "reason": str(decision.get("reason", "")).strip(),
                        "changes": {field: row[field] for field in EDITABLE & decision.keys()}})

    # Recompute review blockers from effective values; source evidence stays immutable.
    edited_fields = {(decision["activity_id"], field) for decision in applied for field in decision["changes"]}
    issues = [issue for issue in issues if issue["code"] in {"INVALID_NUMBER", "UNCACHED_FORMULA"}
              and (issue["activity_id"], issue["field"]) not in edited_fields]
    item_groups: dict[tuple[str, str], list[dict]] = {}
    for row in activities:
        item_groups.setdefault((row["source"]["sheet"], row["boq_item_id"]), []).append(row)
    for group in item_groups.values():
        if len(group) > 1 and all(row["source"]["headings"] for row in group):
            for row in group:
                scope_row = row["source"]["headings"][-1]["row"]
                row["boq_item_id"] = f"{row['boq_item_id']}@R{scope_row}"
    seen_items = set()
    for row in activities:
        source_key = (row["source"]["sheet"], row["boq_item_id"])
        if source_key in seen_items:
            issues.append({"activity_id": row["activity_id"], "code": "DUPLICATE_BOQ_ITEM_ID",
                           "field": "boq_item_id", "message": "Item number repeats on this sheet; verify source scope"})
        seen_items.add(source_key)
    for row in activities:
        aid = row["activity_id"]
        if row.get("exclusion_reason"):
            continue
        if row["activity_class"] == "UNKNOWN":
            issues.append({"activity_id": aid, "code": "REVIEW_CLASS", "field": "activity_class", "message": "Choose an activity class"})
        if not row["original_description"]:
            issues.append({"activity_id": aid, "code": "MISSING_DESCRIPTION", "message": "Source description is missing"})
        if row["quantity"] is None:
            issues.append({"activity_id": aid, "code": "MISSING_QUANTITY", "field": "quantity", "message": "Confirm the quantity"})
        for field in ("quantity", "rate", "amount"):
            if row[field] is not None and row[field] < 0:
                issues.append({"activity_id": aid, "code": "NEGATIVE_VALUE", "field": field,
                               "message": f"{field} cannot be negative"})
        if not row["unit"]:
            issues.append({"activity_id": aid, "code": "UNKNOWN_UNIT", "field": "unit", "message": "Confirm the unit"})
        cls = row["activity_class"]
        if cls != "UNKNOWN" and cls not in ALLOWED_BY_PROJECT[project_type]:
            issues.append({"activity_id": aid, "code": "UNSUPPORTED_CLASS", "field": "activity_class",
                           "message": f"{cls} has no {project_type} dependency rule"})
        if cls in UNITS_BY_CLASS and row["unit"] and row["unit"] not in UNITS_BY_CLASS[cls]:
            issues.append({"activity_id": aid, "code": "INCOMPATIBLE_UNIT", "field": "unit",
                           "message": f"{row['unit']} is not a supported unit for {cls}"})
        if row["location"] not in LOCATIONS_BY_PROJECT[project_type]:
            issues.append({"activity_id": aid, "code": "REVIEW_LOCATION", "field": "location",
                           "message": "Choose a supported project location"})
        if project_type == "MEP":
            required = {"SEWER_PIPE": "SEWER", "STORM_PIPE": "STORM", "PRESSURE_PIPE": "PRESSURE",
                        "INTERNAL_DRAINAGE": "INTERNAL"}.get(cls)
            wrong_pipe_track = bool(required and row["location"] != required)
            missing_work_track = cls in {"EXCAVATION", "BACKFILL", "MANHOLE"} and row["location"] not in {"SEWER", "STORM", "PRESSURE", "INTERNAL"}
            if (wrong_pipe_track or missing_work_track) and row["location"] in LOCATIONS_BY_PROJECT[project_type]:
                issues.append({"activity_id": aid, "code": "REVIEW_LOCATION", "field": "location", "message": "Confirm the matching MEP network track"})
        if row["quantity"] is not None and row["rate"] is not None and row["amount"] is not None:
            expected = Decimal(str(row["quantity"])) * Decimal(str(row["rate"]))
            if abs(expected - Decimal(str(row["amount"]))) > Decimal("0.01"):
                issues.append({"activity_id": aid, "code": "AMOUNT_MISMATCH", "field": "amount", "message": "Amount differs from quantity × rate"})
    for row in activities:
        row["predecessors"] = sorted(set(_predecessors(row, activities, project_type)))
        if row["activity_id"] in dependency_overrides:
            row["predecessors"] = dependency_overrides[row["activity_id"]]
    _validate_graph(activities, issues)
    return {
        "schema_version": SCHEMA_VERSION, "rule_version": RULE_VERSION,
        "project_type": project_type, "source_sha256": hashlib.sha256(content).hexdigest(),
        "status": "needs_review" if issues else "ready", "activities": activities,
        "issues": issues, "decisions": applied,
        "allowed_classes": sorted(ALLOWED_BY_PROJECT[project_type]),
        "allowed_locations": LOCATIONS_BY_PROJECT[project_type],
    }


def handoff_csv(document: dict) -> str:
    metadata = ("schema_version", "rule_version", "project_type", "source_sha256")
    fields = list(metadata) + list(document["activities"][0])
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fields)
    writer.writeheader()
    for activity in document["activities"]:
        row = {key: document[key] for key in metadata}
        row.update(activity)
        writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                         for key, value in row.items()})
    return stream.getvalue()


RWH_SCHEDULER_ORDER = (
    "EXCAVATION_MECHANICAL", "PCC_LEAN", "STEEL_REINFORCEMENT", "SHUTTERING_FOUNDATION",
    "RCC_FOOTING", "RCC_SUPERSTRUCTURE", "BACKFILLING",
    "GRAVEL_FILL_BOULDER", "GRAVEL_FILL_GRAVEL", "GRAVEL_FILL_SAND",
    "BOREWELL_DRILLING", "BOREWELL_PVC_SCREEN", "BOREWELL_PEA_GRAVEL", "BOREWELL_CLEANING",
    "STEEL_FOOTREST", "VENT_PIPE", "MANHOLE_RCC", "MANHOLE_MS",
)

SCHEDULER_PROJECT_TYPES = {
    "RWH": "RAIN_WATER_HARVESTING",
    "STP": "SEWAGE_TREATMENT_PLANT",
    "MEP": "MEP_NETWORKS",
}


def _rwh_scheduler_class(row: dict) -> str | None:
    cls = row["activity_class"]
    leaf = row["original_description"].lower()
    full = row["normalized_description"].lower()
    fixed = {
        "BACKFILL": "BACKFILLING", "REINFORCEMENT": "STEEL_REINFORCEMENT",
        "FORMWORK": "SHUTTERING_FOUNDATION", "BOREWELL_DRILLING": "BOREWELL_DRILLING",
    }
    if cls in fixed:
        return fixed[cls]
    if cls == "EXCAVATION" and "mechanical" in full:
        return "EXCAVATION_MECHANICAL"
    if cls == "PCC" and "1:4:8" in full:
        return "PCC_LEAN"
    if cls == "RCC":
        return "RCC_FOOTING" if row["location"] == "FOUNDATION" else "RCC_SUPERSTRUCTURE"
    if cls == "FILTER_MEDIA":
        if "coarse sand" in leaf:
            return "GRAVEL_FILL_SAND"
        if "gravel" in leaf:
            return "GRAVEL_FILL_GRAVEL"
        if "boulder" in leaf:
            return "GRAVEL_FILL_BOULDER"
    if cls == "BOREWELL_COMPLETION":
        if "screen" in leaf or "slotted" in leaf:
            return "BOREWELL_PVC_SCREEN"
        if "pea gravel" in leaf or "packing" in leaf:
            return "BOREWELL_PEA_GRAVEL"
        if "cleaning" in leaf:
            return "BOREWELL_CLEANING"
    if cls == "ACCESSORY" and re.search(r"\bfoot\s*rest\b", leaf):
        return "STEEL_FOOTREST"
    if cls == "PLUMBING" and "vent pipe" in leaf:
        return "VENT_PIPE"
    if cls == "MANHOLE":
        if re.search(r"\b(?:m\.?s\.?|steel)\b", leaf):
            return "MANHOLE_MS"
        if "rcc" in leaf:
            return "MANHOLE_RCC"
    return None


def _terminal_activity_ids(activities: list[dict]) -> list[str]:
    used = {pred for row in activities for pred in row.get("predecessors", [])}
    return [row["activity_id"] for row in activities if row["activity_id"] not in used]


def _generated_fixed_activity(activity_id: str, activity_class: str, description: str,
                              fixed_days: int, predecessors: list[str], location: str) -> dict:
    return {
        "activity_id": activity_id,
        "activity_class": activity_class,
        "description": description,
        "quantity": 1,
        "unit": "ls",
        "rate": 0,
        "location": location,
        "predecessors": sorted(set(predecessors)),
        "fixed_days": fixed_days,
        "generated_by_rule": RULE_VERSION,
    }


def _add_project_milestones(activities: list[dict], project_type: str) -> list[dict]:
    activities = [dict(row) for row in activities]
    next_number = len(activities) + 1
    if project_type == "STP":
        rcc = [row["activity_id"] for row in activities if row["activity_class"] == "RCC"]
        if rcc:
            curing_id = f"A{next_number:02d}"
            next_number += 1
            for row in activities:
                if row["activity_class"] == "WATERPROOFING" and any(
                        pred in rcc for pred in row["predecessors"]):
                    row["predecessors"] = sorted(
                        {curing_id if pred in rcc else pred for pred in row["predecessors"]})
            activities.append(_generated_fixed_activity(
                curing_id, "CURING_WAIT", "RCC curing hold point", 7, rcc, "TANK"))
        testing_id = f"A{next_number:02d}"
        activities.append(_generated_fixed_activity(
            testing_id, "TESTING_COMMISSIONING", "STP testing and commissioning", 7,
            _terminal_activity_ids(activities), "GENERAL"))
    elif project_type == "MEP":
        testing_id = f"A{next_number:02d}"
        activities.append(_generated_fixed_activity(
            testing_id, "TESTING_COMMISSIONING", "Integrated MEP testing and handover", 3,
            _terminal_activity_ids(activities), "GENERAL"))
    return activities


def scheduler_handoff(document: dict) -> dict:
    """Translate a reviewed handoff into the item-level duration/CPM contract."""
    project_type = document["project_type"]
    if project_type not in SCHEDULER_PROJECT_TYPES or document["status"] != "ready":
        raise ValueError("Scheduler export requires a ready STP, MEP or RWH handoff")
    included = [row for row in document["activities"] if row["schedulable"]]
    if not included:
        raise ValueError("Scheduler export requires at least one schedulable BOQ row")
    classified = [(row, _rwh_scheduler_class(row) if project_type == "RWH" else row["activity_class"])
                  for row in included]
    unmapped = [row["activity_id"] for row, cls in classified if cls is None]
    if unmapped:
        raise ValueError("No teammate activity class for " + ", ".join(unmapped))
    if project_type == "RWH":
        priority = {cls: index for index, cls in enumerate(RWH_SCHEDULER_ORDER)}
        classified.sort(key=lambda pair: priority[pair[1]])
    ids = {row["activity_id"]: f"A{index:02d}" for index, (row, _) in enumerate(classified, 1)}
    units = {"m3": "cum", "m2": "sqm", "h": "hr"}
    activities = [{
        "activity_id": ids[row["activity_id"]], "activity_class": cls,
        "description": row["normalized_description"],
        "quantity": row["quantity"], "unit": units.get(row["unit"], row["unit"]),
        "rate": row["rate"], "location": row["location"],
        "predecessors": sorted(ids[pred] for pred in row["predecessors"] if pred in ids),
    } for row, cls in classified]
    activities = _add_project_milestones(activities, project_type)
    return {
        "project": Path(document["activities"][0]["source"]["file"]).stem,
        "project_type": SCHEDULER_PROJECT_TYPES[project_type],
        "_note": "Rates are source workbook benchmarks, not awarded rates; unpriced BOQ lines have null rates.",
        "_excluded_activities": [{
            "activity_id": row["activity_id"], "boq_item_id": row["boq_item_id"],
            "reason": row.get("exclusion_reason") or "NOT_SCHEDULABLE",
        } for row in document["activities"] if not row["schedulable"]],
        "activities": activities,
    }
