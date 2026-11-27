"""Offline residential package and level classification. Scores are heuristic, not probabilities."""

import csv
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from .boq_source import unit_code

DATA = Path(__file__).resolve().parents[1] / "data"
with (DATA / "residential_packages.tsv").open() as stream:
    PACKAGES = {
        name: (set(units.split()), phrases.split("|"))
        for name, units, phrases in list(csv.reader(stream, delimiter="\t"))[1:]
    }
NONWORK = {"RESOURCE_ONLY", "COST_ONLY_SURCHARGE"}
COMPOSITE_PACKAGES = {"PLASTERING", "DOORS_WINDOWS"}
GATE_PACKAGES = {"SITE_PREP", "SLAB_CURING", "HANDOVER"}
SCHEDULE_PACKAGES = set(PACKAGES) | COMPOSITE_PACKAGES | GATE_PACKAGES


def clean(value):
    plain = unicodedata.normalize("NFKD", str(value or "").lower())
    return " ".join(re.findall("[a-z0-9]+", plain.encode("ascii", "ignore").decode()))


def unit_of(value):
    raw = str(value or "").strip().casefold().replace("²", "2").replace("³", "3")
    if raw.rstrip(".") in {"qtl", "qtls", "quintal", "quintals"}:
        return "qtl"
    return unit_code(raw) or {
        "sq m": "m2",
        "cu m": "m3",
        "cu yd": "yd3",
        "kgs": "kg",
        "tonnes": "t",
        "sft": "ft2",
        "cft": "ft3",
        "ft3": "ft3",
        "sq ft": "ft2",
        "lf": "ft",
        "rft": "ft",
        "lot": "ls",
        "numbers": "no",
        "unit": "no",
        "running metre": "m",
        "unid": "no",
        "szt.": "no",
        "szt": "no",
        "bh": "no",
        "pcs": "no",
        "mb": "m",
        "m'": "m",
    }.get(raw, "")


def compatible(package, unit):
    return {
        "ft2": "m2",
        "ft3": "m3",
        "yd3": "m3",
        "ft": "m",
        "qtl": "kg",
    }.get(unit, unit) in PACKAGES[package][0]


ORDINAL = dict(
    zip(
        "ground first second third fourth fifth sixth seventh eighth ninth tenth".split(),
        range(11),
    )
)


def zone_of(*parts):
    for part in parts:
        t = clean(part)
        floors = {int(n) for n in re.findall(r"\b(?:floor|level|storey) (\d+)\b", t)}
        floors.update(
            int(n) for n in re.findall(r"\b(\d+)(?:st|nd|rd|th)? (?:floor|storey)\b", t)
        )
        floors.update(
            ORDINAL[n]
            for n in re.findall(r"\b(" + "|".join(ORDINAL) + r") (?:floor|storey)\b", t)
        )
        if re.search(r"\bgf\b", t):
            floors.add(0)
        floors.update(int(n) for n in re.findall(r"\b(\d+)f\b", t))
        if floors:
            return (
                "FLOOR_" + str(next(iter(floors))) if len(floors) == 1 else "MULTIPLE"
            )
        for pattern, zone in [
            (r"external works|site drainage|external landscaping", "EXTERNAL"),
            # Takeoff rows label the level after the element ("Slab — Roof").
            (
                r"terrace|parapet|roof level|^roof beams?"
                r"|(?:slabs?|beams?|walls?|columns?) roof$",
                "ROOF_TERRACE",
            ),
            (r"foundation|footing|basement|below plinth|below gl|below ground level|sub ?structure", "SUBSTRUCTURE"),
            (r"super ?structure|above plinth", "SUPERSTRUCTURE"),
            (r"plinth", "PLINTH"),
            (r"preconstruction|pre construction|site preparation", "PRECON"),
        ]:
            if re.search(r"\b(?:" + pattern + r")\b", t):
                return zone
    return "UNSPECIFIED"


def item_context(item):
    ctx = item.get("context", {})
    parents = [h["text"] for h in item.get("headings", [])]
    return " ".join(
        filter(
            None,
            [
                ctx.get("section"),
                ctx.get("section heading"),
                ctx.get("wbs phase"),
                *parents,
                ctx.get("parent heading"),
                ctx.get("location"),
            ],
        )
    )


PATTERNS = {
    p: re.compile(
        r"\b(?:"
        + "|".join(re.escape(s) for s in sorted(phrases, key=len, reverse=True))
        + r")\b"
    )
    for p, (_, phrases) in PACKAGES.items()
}
SURCHARGE = re.compile(
    r"^(?:(?:extra|additional) (?:lead|lift)|(?:extra (?:for|over)|additional charge for) "
    r"(?:additional |extra )?(?:lead|lift|height|depth)|carriage (?:of|charge)|testing fee)"
)
STOP = set(
    "for and with the all work works per including providing fixing supply complete laying from shall specification required as directed unit item cement construction floor ground first second third".split()
)


def terms(s):
    return frozenset(
        w for w in clean(s).split() if len(w) > 2 and w not in STOP and not w.isdigit()
    )


class SeedIndex:
    """IDF-weighted containment of a reference phrase in the BOQ. Extra spec words cost nothing."""

    def __init__(self, examples):
        self.entries = []
        self.postings = defaultdict(list)
        freq = Counter()
        seen = set()
        for package, text, source in examples:
            words = terms(text)
            if not 2 <= len(words) <= 32 or (package, words) in seen:
                continue
            seen.add((package, words))
            index = len(self.entries)
            self.entries.append((package, words, source))
            for w in words:
                self.postings[w].append(index)
            freq.update(words)
        self.idf = {
            w: 1 + math.log((1 + len(self.entries)) / (1 + n)) for w, n in freq.items()
        }
        self.weights = [sum(self.idf[w] for w in words) for _, words, _ in self.entries]

    def retrieve(self, query, unit, schedule):
        words = terms(query)
        scores = {}
        for idx in {i for word in words for i in self.postings.get(word, ())}:
            package, seed, source = self.entries[idx]
            common = seed & words
            if len(common) < 2 or (not schedule and not compatible(package, unit)):
                continue
            score = sum(self.idf[w] for w in common) / self.weights[idx]
            if score >= 0.85 and score > scores.get(package, (0, ""))[0]:
                scores[package] = (score, source)
        return scores


def structural_element(text):
    # A lintel beam spans an opening. Its erection sequence can differ from a floor beam.
    text = re.sub(r"\blintel beams?\b", "lintel", text)
    elements = {
        kind
        for kind, pattern in (
            ("column", r"\b(?:columns?|pillars?|piers?|posts?)\b"),
            ("beam/slab", r"\b(?:slabs?|beams?|girders?)\b"),
            ("lintel", r"\blintels?\b"),
            ("footing", r"\b(?:footings?|rafts?|foundation)\b"),
            ("wall", r"\bwalls?\b"),
            ("stairs", r"\bstair(?:s|cases?)?\b"),
        )
        if re.search(pattern, text)
    }
    return elements.pop() if len(elements) == 1 else None


def canonical_gate(description, context=""):
    """Identify non-BOQ standard residential milestone gates in published schedules."""
    t = clean(description)
    full = clean(f"{description} {context}")
    if classify(description, context, schedule=True)["package"] == "SITE_PREP" or (
        re.search(
            r"\b(?:initial preparatory|site mobilization|site setup|preliminary works?)\b",
            t,
        )
        and not re.search(r"\b(?:excavat|concrete|masonry|brick|plaster|paint)\b", t)
    ):
        return "SITE_PREP"
    if (
        re.search(r"\bcuring\b", t)
        and re.search(r"\b(?:slab|beam|roof)\b", full)
        and not re.search(r"\b(?:concret|casting|pouring|brick|masonry)\b", t)
    ):
        return "SLAB_CURING"
    if re.search(
        r"\b(?:final check ?list|hand ?over|handing over|handling over|snagging|final cleaning|cleaning and hand|final inspection|as built survey|odbior)\b",
        t,
    ):
        return "HANDOVER"
    return None


def sequence_fallback(description, context="", raw_unit="", *, schedule=False):
    """Assign a provisional sequencing package when duration cannot yet be automated."""
    t = clean(description)
    unit = unit_of(raw_unit)
    if not t or SURCHARGE.search(t) or re.match(r"^extra (?:for|over)\b", t):
        return None
    if re.search(r"\b(?:dismantl|demolish|demolition|chicken wire mesh|sanding)\b", t):
        return None
    operation = re.split(
        r"\b(?:excluding|exclusive of|except for|without)\b", t, maxsplit=1
    )[0]
    if schedule and (
        re.search(
            r"\b(?:de ?shuttering|deshuttering|formwork opening|sides? opening)\b",
            operation,
        )
        or re.match(r"^curing\b", operation)
    ):
        return None
    zone = zone_of(description, context)

    # 1. Generic plastering without an interior/exterior side marker.
    if (
        re.search(r"\b(?:plaster|plastering)\b", operation)
        and not re.search(r"\b(?:paint|primer|putty|polish)\b", operation)
        and (schedule or unit in {"m2", "ft2"})
    ):
        return dict(
            package="PLASTERING",
            zone=zone,
            reason="Provisional sequencing · confirm interior/exterior plaster side",
        )

    # 2. Doors & windows assembly without a frame-only vs shutter-only split.
    multi_trade_schedule = schedule and (
        len([part for part in str(description or "").split(",") if part.strip()]) >= 3
        or bool(
            re.search(
                r"\b(?:electrical fixtures?|bathrooms?|kitchen cabinetry|appliances)\b",
                operation,
            )
        )
    )
    combined_dw = re.search(
        r"\b(?:window\s*(?:and|&)?\s*door|door\s*(?:and|&)?\s*window|doors?\s+with\s+frames?|door\s+with\s+frame)\b",
        operation,
    )
    generic_dw = re.search(
        r"\b(?:doors?|windows?)\b", operation
    ) and not re.search(
        r"\b(?:frame|frames|chowkhat|chaukhat|shutter|shutters|glazing|opening|sill|lintel|order|handle|bolt|aldrop|hinge|closer|latch|glass panes|fastener|lock)\b",
        operation,
    )
    if (
        not multi_trade_schedule
        and (combined_dw or generic_dw)
        and not re.search(
            r"\b(?:order|paint|primer|putty|polish|clean|skylight|garage|gate|screen|mesh|grille?s?|railing)\b",
            operation,
        )
        and (schedule or unit in {"m2", "ft2", "no", "m", "ls"})
    ):
        return dict(
            package="DOORS_WINDOWS",
            zone=zone,
            reason="Provisional sequencing · confirm frame vs shutter assembly scope",
        )

    # 3. Same-phase slash-bundled BOQ lines (retain primary package for links; keep duration None).
    components = re.split(r"\s+/\s+", str(description or ""))
    if not schedule and len(components) > 1:
        named = [
            {
                p
                for p, pattern in PATTERNS.items()
                if pattern.search(clean(part)) and compatible(p, unit)
            }
            for part in components
        ]
        left_pkgs = named[0]
        all_pkgs = set().union(*named)
        if len(left_pkgs) == 1:
            lead = next(iter(left_pkgs))
            if lead == "FOUNDATION_RCC_MASONRY" and all_pkgs <= {
                "FOUNDATION_RCC_MASONRY",
                "PCC_BLINDING",
                "EXCAVATION",
                "BACKFILL_COMPACTION",
            }:
                return dict(
                    package="FOUNDATION_RCC_MASONRY",
                    zone=zone,
                    reason="Provisional sequencing · bundled foundation quantity needs split before duration",
                )
            if lead == "PLINTH_BEAM_DPC" and all_pkgs <= {
                "PLINTH_BEAM_DPC",
                "BACKFILL_COMPACTION",
                "PCC_BLINDING",
                "FOUNDATION_RCC_MASONRY",
            }:
                return dict(
                    package="PLINTH_BEAM_DPC",
                    zone=zone,
                    reason="Provisional sequencing · bundled plinth quantity needs split before duration",
                )

    # 3b. Linear-bar reinforcement in feet/metres (physical weight factor inferred later under DSR defaults).
    if (
        not schedule
        and unit in {"m", "ft"}
        and re.search(r"\b(?:rebar|reinforcing|reinforcement)\b", operation)
    ):
        return dict(
            package="REINFORCEMENT",
            zone=zone,
            reason="Provisional sequencing · linear-bar reinforcement requires unit weight factor",
        )

    # 4. Lump-sum or area-billed trade lines (retain package for sequencing; keep duration None).
    if not schedule and (
        unit in {"ls", ""}
        or (
            unit == "m2"
            and re.search(
                r"\b(?:electrical|wiring|plumbing|water supply|sanitary|drainage|sewer)\b",
                operation,
            )
        )
    ):
        reason = "Provisional sequencing · lump-sum or area-billed trade needs physical qty for duration"
        if re.search(
            r"\b(?:electrical|wiring|distribution board)\b", operation
        ) and not re.search(r"\bfixtures?\b", operation):
            return dict(package="ELECTRICAL_ROUGHIN", zone=zone, reason=reason)
        if re.search(
            r"\b(?:water supply|sanitary drainage|plumbing|hydraulic|sewer)\b",
            operation,
        ):
            return dict(package="PLUMBING_ROUGHIN", zone=zone, reason=reason)
        if re.search(r"\bearthworks?\b", operation):
            return dict(package="EXCAVATION", zone=zone, reason=reason)
        if re.search(r"\bsubfloor screed\b", operation):
            return dict(package="FLOORING_TILING", zone=zone, reason=reason)
        if re.search(r"\b(?:roofing|garage roof)\b", operation):
            return dict(package="ROOF_TRUSS_COVERING", zone=zone, reason=reason)
        if re.search(r"\b(?:paving|landscaping|storm drainage)\b", operation):
            return dict(package="EXTERNAL_WORKS_SEPTIC", zone=zone, reason=reason)
        if re.search(r"\bconcreting\b", operation):
            ctx_low = clean(context)
            if re.search(r"\bfoundations?\b", ctx_low):
                return dict(
                    package="FOUNDATION_RCC_MASONRY", zone=zone, reason=reason
                )
            if re.search(
                r"\b(?:structure|super ?structure|slab|beam|column)\b", ctx_low
            ):
                return dict(package="RCC_BEAMS_SLABS", zone=zone, reason=reason)
        matched_ls = [p for p, pat in PATTERNS.items() if pat.search(operation)]
        if len(matched_ls) == 1:
            return dict(package=matched_ls[0], zone=zone, reason=reason)
    return None


def classify(
    description, context="", raw_unit="", *, resource="", schedule=False, index=None
):
    t, ctx, unit = clean(description), clean(context), unit_of(raw_unit)
    zone = zone_of(description, context)

    # Exclusions in tender specifications often name other trades as explicitly excluded.
    operation = re.split(
        r"\b(?:excluding|exclusive of|except for|without)\b", t, maxsplit=1
    )[0]
    sched_op = operation
    if schedule:
        # Strip vertical elevation limits in schedule task titles (e.g. "above Lintel",
        # "upto lintel level") so masonry and column activities are not misread as lintels.
        sched_op = re.sub(
            r"\b(?:up ?to|above|below)\s+(?:[a-z0-9]+\s+){0,2}lintel(?:\s+level)?\b",
            " ",
            operation,
        )
        if "masonry" in sched_op:
            sched_op = re.sub(r"\blintel to beam bottom\b", " ", sched_op)
        sched_op = " ".join(sched_op.split())
    op = sched_op if schedule else operation

    def result(package, reason, score=0):
        return dict(
            package=package,
            zone=zone,
            reason=reason,
            score=round(score, 3),
            unit=unit,
            element=structural_element(op if schedule else t)
            if package in {"FORMWORK", "REINFORCEMENT"}
            else None,
        )

    if clean(resource) in {"material", "work", "labor", "labour", "equipment", "cost"}:
        return result("RESOURCE_ONLY", "Resource line in the source BOQ", 1)
    if SURCHARGE.search(t):
        return result("COST_ONLY_SURCHARGE", "Add-on charge", 1)

    if schedule:
        if re.search(
            r"\b(?:de ?shuttering|deshuttering|formwork opening|sides? opening)\b",
            operation,
        ) or re.match(r"^curing\b", operation):
            return result(None, "Post-pour stripping or curing")
        if re.search(r"\b(?:surveying|marking)\b", operation) and not re.search(
            r"\b(?:excavat|concrete|casting|reinforce|shutter|masonry|brick|plaster)\b",
            operation,
        ):
            return result("SITE_PREP", "Rule · site survey/marking", 0.9)
    # Published schedules may describe the placement operation before naming its element.
    if schedule and re.match(
        r"^(?:placing|pouring|casting)(?: and vibrating)? (?:of )?"
        r"(?:ready mix(?:ed)? |reinforced |cement )*concrete (?:for|in|to) ",
        op,
    ):
        el = structural_element(op)
        package = {
            "column": "RCC_COLUMNS",
            "beam/slab": "RCC_BEAMS_SLABS",
            "stairs": "RCC_STAIRCASE",
            "footing": "FOUNDATION_RCC_MASONRY",
        }.get(el)
        if not package and re.search(r"\bpiles?\b", op):
            package = "FOUNDATION_RCC_MASONRY"
        if package:
            return result(package, "Concrete placement for one structural element", 1)

    # Slash-separated operations can be separate measured works bundled on one line.
    components = re.split(r"\s+/\s+", str(description or ""))
    if len(components) > 1:
        named = [
            {
                p
                for p, pattern in PATTERNS.items()
                if pattern.search(clean(part)) and (schedule or compatible(p, unit))
            }
            for part in components
        ]
        supported = [labels for labels in named if labels]
        if len(supported) > 1 and not set.intersection(*supported):
            return result(None, "Multiple operations share one input quantity")
        if len(supported) > 1 and any(len(labels) > 1 for labels in supported):
            return result(None, "Review quantity allocation between operations")
    missing_unit = not str(raw_unit or "").strip()
    scores = {}
    if re.match(r"^extra (?:for|over)\b", t):
        return result(None, "Review add-on scope and parent activity")
    concrete = re.search(
        r"\b(?:reinforced (?:cement )?concrete|r c c|rcc|rc)\b", ctx + " " + op
    )
    if concrete and (schedule or unit in {"m3", "ft3"}):
        for element, pkg in [
            (r"columns?", "RCC_COLUMNS"),
            (r"beams?|slabs?", "RCC_BEAMS_SLABS"),
            (r"stairs?|staircase", "RCC_STAIRCASE"),
        ]:
            if re.search(r"\b(?:" + element + r")\b", op):
                scores[pkg] = (0.87, "RCC section and " + pkg.lower())
    if schedule and re.match(r"^masonry\b", op):
        scores["MASONRY_WALLS"] = (0.9, "masonry")
    # Takeoff BOQs list bare "Walls" rows under a masonry heading.
    if re.search(r"\bmasonry\b", ctx) and re.match(r"^walls?\b(?!.*\bplaster)", op):
        scores["MASONRY_WALLS"] = (0.87, "masonry section and walls")
    for package, pattern in PATTERNS.items():
        search_text = op
        if package == "WATERPROOFING":
            search_text = re.sub(r"\bwater ?proofing cement paint\b", "", op)
        match = pattern.search(search_text)
        parent = pattern.search(ctx)
        if (
            package == "FIRE_HVAC_ROUGHIN"
            and match is None
            and re.search(
                r"\b(?:electrical|wiring|distribution board|water supply|sanitary|drainage|sewer|plumbing)\b",
                op,
            )
        ):
            continue
        if match or parent:
            word = (match or parent)[0]
            score = (0.86 if match else 0.68) + 0.025 * min(3, len(word.split()) - 1)
            if match and parent:
                score += 0.06
            scores[package] = (min(1, score), word)
    plinth_cast = bool(
        schedule
        and PATTERNS["PLINTH_BEAM_DPC"].search(op)
        and re.search(r"\b(?:cast|casting|concret|pcc)\b", op)
    )
    if plinth_cast:
        scores["PLINTH_BEAM_DPC"] = (1, PATTERNS["PLINTH_BEAM_DPC"].search(op)[0])
    # Item operation outranks the element on which the operation is performed.
    for pkg in (
        "FORMWORK",
        "REINFORCEMENT",
        "EXCAVATION",
        "BACKFILL_COMPACTION",
        "PCC_BLINDING",
    ):
        if pkg == "REINFORCEMENT" and plinth_cast:
            continue
        hit = PATTERNS[pkg].search(op)
        if hit and (schedule or compatible(pkg, unit)) and hit.start() < 35:
            if not re.search(r"\b(?:excluding|except|without)\b", t[: hit.start()]):
                scores[pkg] = (1, hit[0])
    if not schedule and unit:
        allowed = {p: v for p, v in scores.items() if compatible(p, unit)}
        if allowed:
            scores = allowed
    ranked = sorted(scores, key=lambda p: -scores[p][0])
    if ranked:
        best = ranked[0]
        score, why = scores[best]
        if len(ranked) == 1 or score - scores[ranked[1]][0] >= 0.055:
            if schedule or compatible(best, unit):
                return result(best, "Rule · " + why, score)
            if missing_unit and score >= 0.86 and PATTERNS[best].search(op):
                return result(best, "Rule · " + why + " · unit missing", score)
            return result(None, "Review unit for " + best)
    if index:
        retrieved = index.retrieve(op, unit, schedule)
        ordered = sorted(retrieved, key=lambda p: -retrieved[p][0])
        if ordered and (
            len(ordered) == 1
            or retrieved[ordered[0]][0] - retrieved[ordered[1]][0] >= 0.10
        ):
            best = ordered[0]
            score, source = retrieved[best]
            return result(best, "Reference phrase · " + source, score)
    if schedule and not ranked:
        fb = sequence_fallback(description, context, raw_unit, schedule=True)
        if fb:
            return result(fb["package"], fb["reason"], 0.85)
    return result(
        None, "Ambiguous packages" if ranked else "No supported operation or element"
    )
