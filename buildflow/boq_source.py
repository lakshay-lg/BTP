"""Source-preserving BOQ reader shared by residential inference and evaluation."""

from __future__ import annotations
import csv
import io
import re
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

FIELDS = {
    "item": {"item", "item no", "item number", "sl no", "s no", "serial no", "sr no"},
    "description": {
        "description",
        "item description",
        "particulars",
        "description of item",
        "work description",
    },
    "quantity": {"quantity", "qty", "estimated quantity", "total quantity", "total qty"},
    "unit": {"unit", "uom", "units"},
    "rate": {
        "rate",
        "unit rate",
        "quoted rate",
        "rate in rs",
        "rate rs",
        "cpwd rate rs",
        "cpwd dsr rate rs",
        "cpwd dar rate rs",
    },
    "amount": {
        "amount",
        "total amount",
        "value",
        "total",
        "amount in rs",
        "amount rs",
        "cpwd amount rs",
        "cpwd dsr amount rs",
        "cpwd dar amount rs",
    },
}
UNIT_MAP = {
    "cum": "m3",
    "m3": "m3",
    "cubicmetre": "m3",
    "cubicmeter": "m3",
    "sqm": "m2",
    "m2": "m2",
    "sqft": "ft2",
    "ft2": "ft2",
    "cuyd": "yd3",
    "yd3": "yd3",
    "cyd": "yd3",
    "cubicyard": "yd3",
    "kg": "kg",
    "kilogram": "kg",
    "tonne": "t",
    "ton": "t",
    "mt": "t",
    "t": "t",
    "m": "m",
    "metre": "m",
    "meter": "m",
    "rm": "m",
    "rmt": "m",
    "lf": "ft",
    "ft": "ft",
    "rft": "ft",
    "no": "no",
    "nos": "no",
    "number": "no",
    "each": "no",
    "ea": "no",
    "set": "set",
    "sets": "set",
    "ls": "ls",
    "lumpsum": "ls",
    "lot": "ls",
    "lump": "ls",
    "h": "h",
    "hr": "h",
    "hrs": "h",
    "hour": "h",
    "hours": "h",
    "day": "day",
    "days": "day",
    "point": "point",
    "points": "point",
}


def _header_name(value: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _columns(row: list[object]) -> dict[str, int]:
    found = {}
    for index, value in enumerate(row):
        name = _header_name(value)
        for field, aliases in FIELDS.items():
            qualified_quantity = field == "quantity" and bool(
                re.fullmatch(
                    r"(?:qty|quantity|estimated quantity|total qty) x\d+ tanks?", name
                )
            )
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
    return bool(
        re.match(r"^\s*\d+(?:\.\d+)?\s*(?:mm|od|dia)\b", str(value or ""), re.I)
    )


def _source_rows(content: bytes, filename: str):
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        decoded = content.decode("utf-8-sig")
        try:
            dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(decoded), dialect, doublequote=True))
        yield Path(filename).stem, rows, rows
    elif suffix in {".xlsx", ".xlsm"}:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if (
                    sum(entry.file_size for entry in archive.infolist())
                    > 50 * 1024 * 1024
                ):
                    raise ValueError("Expanded workbook exceeds 50 MB")
            book = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
            formulas = load_workbook(
                io.BytesIO(content), data_only=False, read_only=True
            )
            for sheet in list(book) + list(formulas):
                if sheet.max_row is None or sheet.max_column is None:
                    sheet.calculate_dimension(force=True)
            if (
                len(book.worksheets) > 100
                or sum(s.max_row * s.max_column for s in book) > 250_000
            ):
                raise ValueError("Workbook exceeds the review sheet or cell limit")
            for sheet in book:
                yield (
                    sheet.title,
                    [list(row) for row in sheet.iter_rows(values_only=True)],
                    [
                        list(row)
                        for row in formulas[sheet.title].iter_rows(values_only=True)
                    ],
                )
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise ValueError("Could not read Excel BOQ") from exc
    else:
        raise ValueError("Supported BOQ formats are .csv, .xlsx and .xlsm")


def extract_rows(content: bytes, filename: str) -> list[dict]:
    result = []
    for sheet, rows, formula_rows in _source_rows(content, filename):
        match = next(
            (
                (index, _columns(row))
                for index, row in enumerate(rows[:40])
                if {"description", "quantity"} <= _columns(row).keys()
            ),
            None,
        )
        if match is None:
            continue
        header_index, columns = match
        context_names = {
            "section",
            "parent heading",
            "section heading",
            "location",
            "row type",
            "resource type",
            "wbs phase",
            "currency",
        }
        context_columns = {
            _header_name(cell): idx
            for idx, cell in enumerate(rows[header_index])
            if _header_name(cell) in context_names
        }
        data_start = header_index + 1
        if "rate" not in columns and "amount" not in columns:
            # Comparative statements often put bidder names above repeated Rate/Amount pairs.
            for candidate in range(header_index + 1, min(header_index + 3, len(rows))):
                names = [_header_name(value) for value in rows[candidate]]
                pairs = [
                    (i, i + 1)
                    for i, name in enumerate(names[:-1])
                    if name.startswith("rate") and names[i + 1].startswith("amount")
                ]
                if pairs:
                    reference_pairs = [
                        pair
                        for pair in pairs
                        if re.search(
                            r"\b(?:cpwd|dsr|dar)\b",
                            " ".join(
                                str(value or "")
                                for value in rows[header_index][pair[0] : pair[1] + 1]
                            ),
                            re.I,
                        )
                    ]
                    columns["rate"], columns["amount"] = (reference_pairs or pairs)[-1]
                    data_start = candidate + 1
                    break
        section_id = ""
        section_headings: list[dict] = []
        parent_id = ""
        parent_headings: list[dict] = []
        headings: list[dict] = []
        last_was_item = False
        # Some takeoffs repeat the complete column header below each building title.
        blocks = {}
        for idx in range(header_index, len(rows)):
            if idx and _columns(rows[idx]) == columns:
                title = [str(v).strip() for v in rows[idx-1] if v not in (None, "")]
                if len(title) == 1 and any(ch.isalpha() for ch in title[0]):
                    blocks[idx + 1] = title[0]
        building = blocks.get(header_index + 1, "") if len(blocks) > 1 else ""
        for row_number, row in enumerate(rows[data_start:], data_start + 1):
            if len(blocks) > 1 and (row_number in blocks or row_number + 1 in blocks):
                section_id = parent_id = ""
                section_headings, parent_headings, headings = [], [], []
                last_was_item = False
                building = blocks.get(row_number, building)
                continue
            formula_row = (
                formula_rows[row_number - 1] if row_number <= len(formula_rows) else []
            )
            description = str(_value(row, columns, "description") or "").strip()
            raw = {field: _value(row, columns, field) for field in FIELDS}
            formula_values = {
                field: _value(formula_row, columns, field) for field in FIELDS
            }
            uncached = {
                field: value
                for field, value in formula_values.items()
                if isinstance(value, str)
                and value.startswith("=")
                and raw[field] is None
            }
            if description and re.match(
                r"^(?:grand total|sub[ -]?total|total|discount amount|time\s*line for completion)\b",
                description,
                re.I,
            ):
                continue
            if (
                not description
                and raw["quantity"] in (None, "")
                and raw["unit"] in (None, "")
                and re.match(
                    r"^(?:grand total|sub[ -]?total|total|final amount)$",
                    str(raw["item"] or "").strip(),
                    re.I,
                )
            ):
                continue
            item_id = str(raw["item"] if raw["item"] not in (None, "") else "").strip()
            measured = any(
                raw[field] not in (None, "") or field in uncached
                for field in ("quantity", "unit", "amount")
            ) or bool(item_id and (raw["rate"] not in (None, "") or "rate" in uncached))
            if building and raw["quantity"] == 0 and not uncached and raw["amount"] in (None, ""):
                if not description or raw["unit"]:
                    continue
                measured = False
            heading = {
                "text": description,
                "row": row_number,
                "cell": f"{get_column_letter(columns['description'] + 1)}{row_number}",
            }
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
                next_detail = next(
                    (
                        next_row
                        for next_row in following
                        if _value(next_row, columns, "item") not in (None, "")
                        or _value(next_row, columns, "quantity") not in (None, "")
                    ),
                    None,
                )
                next_value = (
                    _value(next_detail, columns, "item") if next_detail else None
                )
                next_id = str(
                    next_value if next_value not in (None, "") else ""
                ).strip()
                if next_detail and (
                    _child_item_id(item_id, next_id)
                    or _simple_child_id(next_id)
                    or _variant_leaf_description(
                        _value(next_detail, columns, "description")
                    )
                    or not next_id
                    and _value(next_detail, columns, "quantity") not in (None, "")
                ):
                    nested = bool(
                        parent_id
                        and (
                            _child_item_id(parent_id, item_id)
                            or _simple_child_id(item_id)
                        )
                    )
                    parent_id = item_id
                    parent_headings = (
                        (parent_headings if nested else headings[-3:]) + [heading]
                    )[-4:]
                    headings = []
                    last_was_item = False
                    continue
            if not item_id and not measured:
                if description:
                    if parent_id:
                        if re.match(r"^[A-Z]\)", description):
                            parent_headings = [h for h in parent_headings if not re.match(r"^[A-Z]\)", h["text"])]
                        parent_headings.append(heading)
                    elif (
                        last_was_item and description.startswith(("(", "[")) and result
                    ):
                        result[-1]["description"] += " " + description
                        result[-1].setdefault("continuations", []).append(heading)
                    else:
                        if last_was_item:
                            headings = []
                        headings.append(heading)
                        headings = headings[-3:]
                    last_was_item = False
                continue
            if (
                parent_id
                and not item_id
                and measured
                and "item" not in uncached
                and not re.match(r"^\s*(?:[a-z]|[ivxlcdm]+)\)", description, re.I)
                and row_number > parent_headings[-1]["row"] + 1
            ):
                parent_id, parent_headings = "", []
            if (
                parent_id
                and item_id
                and item_id != parent_id
                and not (
                    _child_item_id(parent_id, item_id)
                    or _simple_child_id(item_id)
                    or _variant_leaf_description(description)
                )
            ):
                parent_id, parent_headings = "", []
            source_values = {field: uncached.get(field, raw[field]) for field in FIELDS}
            cells = {
                field: f"{get_column_letter(index + 1)}{row_number}"
                for field, index in columns.items()
            }
            scoped_id = item_id or parent_id
            if item_id and _simple_child_id(item_id) and parent_headings:
                scoped_id = f"R{parent_headings[-1]['row']}-{item_id}"
            elif item_id and _simple_child_id(item_id) and headings:
                scoped_id = f"R{headings[-1]['row']}-{item_id}"
            elif not scoped_id:
                scoped_id = f"R{row_number}"
            if section_id and scoped_id:
                scoped_id = f"{section_id}-{scoped_id}"
            result.append(
                {
                    "sheet": sheet,
                    "row": row_number,
                    "context": {
                        key: str(row[idx] or "")
                        for key, idx in context_columns.items()
                        if idx < len(row)
                    },
                    "headings": (section_headings + parent_headings + headings).copy(),
                    "scoped_item_id": scoped_id,
                    "building": building,
                    "source_values": source_values,
                    "cells": cells,
                    "uncached": uncached,
                    **raw,
                }
            )
            last_was_item = True
    if not result:
        raise ValueError(
            "No BOQ item rows found under a Description and Quantity header"
        )
    return result


def unit_code(value: object) -> str:
    text = re.sub(r"[\s.]", "", str(value or "").lower())
    return UNIT_MAP.get(text, "")


def decimal_value(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("Boolean cell is not a quantity or price")
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("Non-finite source number")
        return number
    text = re.sub(r"^(?:₹|Rs\.?|INR)\s*", "", str(value).strip(), flags=re.I)
    if not re.fullmatch(
        r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,3}(?:,\d{2})*,\d{3})(?:\.\d+)?", text
    ):
        raise ValueError(f"Unresolved numeric cell: {str(value)[:60]}")
    try:
        number = Decimal(text.replace(",", ""))
        if not number.is_finite():
            raise ValueError("Non-finite source number")
        return number
    except InvalidOperation as exc:
        raise ValueError("Unresolved numeric cell") from exc
