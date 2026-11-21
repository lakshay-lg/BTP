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
        "kgs": "kg",
        "tonnes": "t",
        "sft": "ft2",
        "cft": "ft3",
        "ft3": "ft3",
        "sq ft": "ft2",
        "numbers": "no",
        "unit": "no",
        "running metre": "m",
    }.get(raw, "")


def compatible(package, unit):
    return {"ft2": "m2", "ft3": "m3", "qtl": "kg"}.get(unit, unit) in PACKAGES[package][
        0
    ]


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
            (r"terrace|parapet|roof level", "ROOF_TERRACE"),
            (r"foundation|footing|basement|below plinth|below gl|below ground level|substructure", "SUBSTRUCTURE"),
            (r"superstructure|above plinth", "SUPERSTRUCTURE"),
            (r"plinth", "PLINTH"),
            (r"external works|site drainage", "EXTERNAL"),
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
    elements = {
        kind
        for kind, pattern in (
            ("column", r"\b(?:columns?|pillars?|piers?|posts?)\b"),
            ("beam/slab", r"\b(?:slabs?|beams?|girders?|lintels?)\b"),
            ("footing", r"\b(?:footings?|rafts?|foundation)\b"),
            ("wall", r"\bwalls?\b"),
            ("stairs", r"\bstair(?:s|cases?)?\b"),
        )
        if re.search(pattern, text)
    }
    return elements.pop() if len(elements) == 1 else None


def classify(
    description, context="", raw_unit="", *, resource="", schedule=False, index=None
):
    t, ctx, unit = clean(description), clean(context), unit_of(raw_unit)
    zone = zone_of(description, context)

    def result(package, reason, score=0):
        return dict(
            package=package,
            zone=zone,
            reason=reason,
            score=round(score, 3),
            unit=unit,
            element=structural_element(t)
            if package in {"FORMWORK", "REINFORCEMENT"}
            else None,
        )

    if clean(resource) in {"material", "work", "labor", "labour", "equipment", "cost"}:
        return result("RESOURCE_ONLY", "Resource line in the source BOQ", 1)
    if SURCHARGE.search(t):
        return result("COST_ONLY_SURCHARGE", "Add-on charge", 1)

    # Exclusions in tender specifications often name other trades as explicitly excluded.
    operation = re.split(
        r"\b(?:excluding|exclusive of|except for|without)\b", t, maxsplit=1
    )[0]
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
        r"\b(?:reinforced (?:cement )?concrete|r c c|rcc|rc)\b", ctx + " " + operation
    )
    if concrete and (schedule or unit in {"m3", "ft3"}):
        for element, pkg in [
            (r"columns?", "RCC_COLUMNS"),
            (r"beams?|slabs?", "RCC_BEAMS_SLABS"),
            (r"stairs?|staircase", "RCC_STAIRCASE"),
        ]:
            if re.search(r"\b(?:" + element + r")\b", operation):
                scores[pkg] = (0.87, "RCC section and " + pkg.lower())
    for package, pattern in PATTERNS.items():
        search_text = operation
        if package == "WATERPROOFING":
            search_text = re.sub(r"\bwater ?proofing cement paint\b", "", operation)
        match = pattern.search(search_text)
        parent = pattern.search(ctx)
        if match or parent:
            word = (match or parent)[0]
            score = (0.86 if match else 0.68) + 0.025 * min(3, len(word.split()) - 1)
            if match and parent:
                score += 0.06
            scores[package] = (min(1, score), word)
    # Item operation outranks the element on which the operation is performed.
    for pkg in (
        "FORMWORK",
        "REINFORCEMENT",
        "EXCAVATION",
        "BACKFILL_COMPACTION",
        "PCC_BLINDING",
    ):
        hit = PATTERNS[pkg].search(operation)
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
            if missing_unit and score >= 0.86 and PATTERNS[best].search(operation):
                return result(best, "Rule · " + why + " · unit missing", score)
            return result(None, "Review unit for " + best)
    if index:
        retrieved = index.retrieve(operation, unit, schedule)
        ordered = sorted(retrieved, key=lambda p: -retrieved[p][0])
        if ordered and (
            len(ordered) == 1
            or retrieved[ordered[0]][0] - retrieved[ordered[1]][0] >= 0.10
        ):
            best = ordered[0]
            score, source = retrieved[best]
            return result(best, "Reference phrase · " + source, score)
    return result(
        None, "Ambiguous packages" if ranked else "No supported operation or element"
    )
