"""Planner-entered allocations in source units and signed-off production rates."""

import re
from decimal import Decimal

from .boq_source import decimal_value

ZONES = {
    "SUBSTRUCTURE",
    "PLINTH",
    "SUPERSTRUCTURE",
    "ROOF_TERRACE",
    "EXTERNAL",
    "PRECON",
    "UNSPECIFIED",
}
ELEMENTS = {"footing", "column", "beam/slab", "lintel", "wall", "stairs"}


def allocations(text, quantity, rid):
    parts = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != 4:
            raise ValueError(
                f"{rid}: enter quantity | zone | element | work area on each line."
            )
        raw, zone, element, area = fields
        qty = decimal_value(raw)
        zone = zone.upper()
        if (
            qty is None
            or qty <= 0
            or not (zone in ZONES or re.fullmatch(r"FLOOR_(?:0|[1-9]\d*)", zone))
        ):
            raise ValueError(
                f"{rid}: each allocation needs a positive quantity and a canonical zone."
            )
        if element and element not in ELEMENTS:
            raise ValueError(f"{rid}: unknown structural element.")
        parts.append((qty, zone, element or None, area.strip().casefold()))
    if not parts or sum(p[0] for p in parts) != quantity:
        raise ValueError(
            f"{rid}: allocated quantities must add up to the source quantity {quantity}."
        )
    if len({p[1:] for p in parts}) != len(parts):
        raise ValueError(f"{rid}: combine repeated locations into one allocation.")
    return parts


def split_value(total, quantities):
    """Allocate rounded values cumulatively so the parts reconcile exactly."""
    if total is None:
        return [None] * len(quantities)
    if len(quantities) == 1:
        return [total]
    from decimal import ROUND_HALF_UP

    cumulative = previous = Decimal(0)
    shares = []
    denominator = sum(quantities)
    for q in quantities:
        cumulative += q
        value = (total * cumulative / denominator).quantize(
            Decimal(".01"), rounding=ROUND_HALF_UP
        )
        shares.append(value - previous)
        previous = value
    return shares
