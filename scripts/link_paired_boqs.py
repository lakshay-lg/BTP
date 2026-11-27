"""Reconstruct BOQ-row -> schedule-activity links for paired projects whose
authors did not publish them (Bali, Morada).

The links are rule-based and independent of the model's classifier: they use
only the BOQ section, the row wording (original language) and the schedule's
own summary hierarchy (floor > element > trade). A row may feed several
activities (for example one bar diameter used in columns and beams); all of
them are listed. Rows no rule covers stay unlinked.

Run from repository root: python -m scripts.link_paired_boqs
Writes docs/residential-evaluation/links/<key>/<original BOQ file name>.
"""
import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAIRED = ROOT / "datasets/paired_boq_and_schedules"
OUT = ROOT / "docs/residential-evaluation/links"


def boq_in(folder):
    """The folder's BOQ file, whatever its display name."""
    (path,) = [p for p in folder.glob("*.csv") if "schedule" not in p.name.lower()]
    return path


def read(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


# ---------------------------------------------------------------- Bali ----
BALI_DIR = PAIRED / "07_uajy_bali_ananti_apartment"
BALI_BOQ = boq_in(BALI_DIR)
BALI_SCHEDULE = BALI_DIR / "uajy_bali_ananti_apartment_schedule.csv"

# Schedule summaries that open a discipline block (floor context resets).
BALI_BLOCKS = {
    "Preparation and Earthworks": "prep", "Substructure Works": "sub",
    "Superstructure Works": "frame", "Wall Works": "walls",
    "Door, Window and Glazing Works": "openings", "Ceiling Works": "ceiling",
    "Floor and Wall Finishes": "finishes", "Painting Works": "painting",
    "Railing Works": "railing", "Sanitary Fixtures Works": "sanitary",
    "MEP Works": "mep", "Water Tank Works": "mep",
}
BALI_ELEMENTS = {
    "Bored Piles": "pile", "Pile Caps": "pilecap", "Tie Beams": "tiebeam",
    "Columns": "column", "Basement Walls": "wall", "Basement Floor": "slab",
    "Beams": "beam", "Floor Slab": "slab", "Roof Deck Slab": "slab",
}
BALI_SCHEDULE_TRADES = [
    (r"reinforcement", "rebar"), (r"formwork", "formwork"),
    (r"concreting", "concrete"), (r"drilling", "drilling"),
]


def bali_floor(text):
    text = text.lower()
    if "roof deck" in text or "atap dak" in text:
        return "roof"
    if "basement" in text:
        return "B"
    match = re.search(r"(?:floor|lantai) (\d)", text)
    return match.group(1) if match else None


def bali_schedule():
    """Index activities by (block, floor, element, trade) and by (block, floor, name)."""
    frame, named = {}, {}
    block = floor = element = None
    mep_trade = None
    for row in read(BALI_SCHEDULE):
        name, kind, tid = row["Task_Name"].strip(), row["Row_Type"], row["Task_ID"]
        if kind != "Activity":
            if name in BALI_BLOCKS:
                block, floor, element = BALI_BLOCKS[name], None, None
            elif name in ("Electrical Works", "Plumbing Works"):
                mep_trade = name.split()[0].lower()
            elif re.fullmatch(r"Basement|Floor \d|Roof Deck", name):
                floor, element = bali_floor(name), None
            elif re.fullmatch(r"(Basement|Floor \d) Stairs", name):
                floor, element = bali_floor(name), "stair"
            elif name in BALI_ELEMENTS:
                element = BALI_ELEMENTS[name]
            continue
        if block in ("sub", "frame"):
            trade = next(t for pat, t in BALI_SCHEDULE_TRADES if re.search(pat, name, re.I))
            el = element
            if block == "sub":
                el = {"Bored": "pile", "Pile": "pilecap", "Tie": "tiebeam"}[name.split()[0]]
            elif name.startswith("Stair"):
                el = "stair"
            elif name.startswith("Roof deck"):
                el = "slab"
            frame[(floor or "sub", el, trade)] = tid
        key_block = f"mep-{mep_trade}" if block == "mep" and name != "Water tank installation" else block
        named[(key_block, floor, name.lower())] = tid
    return frame, named


BALI_ELEMENT_WORDS = [
    (r"kolom", "column"), (r"balok|tie beam|sloof", "beam"),
    (r"pelat|plat", "slab"), (r"(?<!kolom )tangga", "stair"),
    (r"dinding", "wall"), (r"pile cap", "pilecap"), (r"bore ?pile", "pile"),
]
BALI_SECTION_TRADES = [
    (r"penulangan", "rebar"), (r"bekisting", "formwork"),
    (r"pengecoran", "concrete"), (r"pengeboran", "drilling"),
]

# (section block, wording pattern, schedule activity name). Order matters.
BALI_NAMED = [
    ("prep", r"pembersihan", "site clearing"),
    ("prep", r"penggalian", "basement excavation"),
    ("prep", r"urugan", "soil backfilling"),
    ("prep", r"bouwplank", "setting out and profile board (bouwplank) installation"),
    ("prep", r"pagar sementara", "temporary fencing installation"),
    ("walls", r"bata ringan", "lightweight block (aac) walls"),
    ("walls", r"kolom praktis", "practical (non-structural) columns"),
    ("walls", r"plesteran", "plastering"),
    ("walls", r"\bacian\b", "skim coating"),
    ("painting", r"pengecatan .*(tembok|plafond)", None),  # floor-specific name below
    ("ceiling", r"rangka langit", "ceiling framing"),
    ("ceiling", r"list gypsum", "gypsum ceiling cornice"),
    ("ceiling", r"list plafond fibercement", "fibre-cement ceiling cornice"),
    ("ceiling", r"langit-langit gypsum", "gypsum ceiling"),
    ("ceiling", r"langit-langit fibercement", "fibre-cement ceiling"),
    ("finishes", r"dinding keramik wc", "bathroom ceramic wall tiles"),
    ("finishes", r"lantai keramik wc", "bathroom ceramic floor tiles"),
    ("finishes", r"plint", "ceramic floor skirting"),
    ("finishes", r"lantai keramik", "ceramic floor tiles"),
    ("openings", r"pintu kaca double basement", "basement glass doors"),
    ("openings", r"pintu geser", "sliding doors"),
    ("openings", r"pintu kaca km", "bathroom glass doors"),
    ("openings", r"pintu kaca .*balkon", "balcony glass doors"),
    ("openings", r"pintu kayu", "timber doors"),
    ("openings", r"jendela", "windows"),
    ("openings", r"dinding kaca", "glass walls"),
    ("railing", r"railing", "railings floor 1 - floor 4"),
    ("sanitary", r"kran wastafel", "washbasin tap"),
    ("sanitary", r"kran cuci piring", "kitchen sink tap"),
    ("sanitary", r"closet duduk", "western (sitting) toilet"),
    ("sanitary", r"jetwasher", "jet washer (bidet spray)"),
    ("sanitary", r"wastafel", "washbasin"),
    ("sanitary", r"bak cuci piring", "kitchen sink"),
    ("sanitary", r"floor drain", "floor drain"),
    ("sanitary", r"shower", "shower"),
    ("mep-electrical", r"titik instalasi saklar", "switch wiring installation"),
    ("mep-electrical", r"saklar double", "double switch fitting"),
    ("mep-electrical", r"titik instalasi stop kontak", "socket outlet wiring installation"),
    ("mep-electrical", r"stop kontak", "socket outlet fitting"),
    ("mep-electrical", r"titik instalasi exhaust", "exhaust fan wiring installation fl.1-fl.2"),
    ("mep-electrical", r"outlet exausfan", "exhaust fan fitting fl.1-fl.2"),
    ("mep-electrical", r"titik (instalasi )?lampu", "lighting wiring installation"),
    ("mep-electrical", r"led strips 7", "led strip light fitting"),
    ("mep-electrical", r"lampu(rmi)? tl|downlight", None),  # floor-specific name below
    ("mep-electrical", r"\bac\b.*(wall mounted|inverter)", "air conditioner installation"),
    ("mep-electrical", r"\bmdp\b", "main distribution panel (mdp) installation"),
    ("mep-electrical", r"\bsdp\b", "sub-distribution panel (sdp) installation basement - fl.4"),
    ("mep-electrical", r"panel mcb", "mcb installation basement - fl.4"),
    ("mep-plumbing", r"roof drain", "roof drain installation"),
    ("mep-plumbing", r"pipa", "aw and d class pipe installation"),
    ("mep-plumbing", r"septic", "septic tank installation"),
    ("mep-plumbing", r"sumur resapan", "soakaway well installation"),
    ("mep", r"tangki air", "water tank installation"),
]


def bali_block(section):
    s = section.lower()
    if s.startswith("i. pekerjaan persiapan"):
        return "prep"
    if s.startswith("ii. pekerjaan struktur"):
        return "frame"
    if s.startswith("mep"):
        if "elektrikal" in s:
            return "mep-electrical"
        if "tambahan" in s:
            return "mep"
        return "mep-plumbing"
    for pat, block in [(r"penutup lantai", "finishes"), (r"dinding$", "walls"), (r"langit", "ceiling"),
                       (r"pintu", "openings"), (r"railing", "railing"), (r"sanitary", "sanitary")]:
        if re.search(pat, s):
            return block
    return None


def bali_links():
    frame, named = bali_schedule()
    by_name = {}
    for (block, floor, name), tid in named.items():
        by_name.setdefault((block, name), {})[floor] = tid
    rows = read(BALI_BOQ)
    for row in rows:
        section, text = row["Section"], row["Description"].lower()
        block, floor = bali_block(section), bali_floor(section)
        ids, rule = [], ""
        if block == "frame":
            trade = next((t for pat, t in BALI_SECTION_TRADES
                          if re.search(pat, section.lower() + " " + text)), None)
            level = floor or "sub"
            elements = {el for pat, el in BALI_ELEMENT_WORDS if re.search(pat, text)}
            if level == "sub":
                # Substructure: tie beams, pile caps and bored piles only.
                elements = {"tiebeam" if e == "beam" else e for e in elements} & {"tiebeam", "pilecap", "pile"}
            if level == "B" and "slab" in elements:
                elements.discard("slab")
                elements.add("slab")  # basement floor slab
            if level == "roof":
                elements &= {"beam", "slab"}
            if level not in ("sub", "B") and "wall" in elements:
                elements.discard("wall")
            if level == "sub" and trade == "drilling":
                elements = {"pile"}
            ids = sorted({frame[(level, el, trade)] for el in elements if (level, el, trade) in frame},
                         key=int)
            rule = f"frame · {level} · {trade} · {'+'.join(sorted(elements))}"
        elif block:
            for blk, pat, name in BALI_NAMED:
                if not re.search(pat, text):
                    continue
                if blk == "painting":
                    blk = "painting"
                    name = "interior wall painting" if floor == "B" else "interior wall, exterior wall and ceiling painting"
                elif name is None:
                    name = "tl (fluorescent) lamp fitting" if floor == "B" else "downlight and tl lamp fitting"
                if blk != block and not (blk == "painting" and block in ("walls", "ceiling")) \
                        and not (blk.startswith("mep") and block.startswith("mep")):
                    continue
                for candidate in (blk, block, "mep-electrical", "mep-plumbing", "mep"):
                    options = by_name.get((candidate, name))
                    if options:
                        tid = options.get(floor) or (next(iter(options.values())) if len(options) == 1 else None)
                        if tid:
                            ids, rule = [tid], f"{blk} · {floor or '-'} · {name}"
                        break
                break
        row["Stage_ID"] = "|".join(ids)
        row["Link_Rule"] = rule if ids else ""
    return rows


# -------------------------------------------------------------- Morada ----
MORADA_DIR = PAIRED / "09_ufsc_florianopolis_morada_bosque"
MORADA_BOQ = boq_in(MORADA_DIR)
MORADA_SCHEDULE = MORADA_DIR / "ufsc_florianopolis_morada_bosque_schedule.csv"


def morada_floor(name):
    n = name.lower()
    for pat, floor in [(r"^ground floor", "G"), (r"^(\d)(st|nd|rd|th) floor", None),
                       (r"^roof manifold", "R"), (r"^water tank", "W"), (r"^cistern", "C")]:
        match = re.match(pat, n)
        if match:
            return floor or match.group(1)
    return None


def morada_schedule():
    """Activities as (task id, stage, floor, lower-case name)."""
    out, floor = [], None
    for row in read(MORADA_SCHEDULE):
        kind = row["Row_Type"]
        if kind.startswith("Stage"):
            floor = None
        elif kind.startswith("Sub"):
            floor = morada_floor(row["Task_Name"])
        elif kind == "Activity":
            out.append((row["Task_ID"], row["WBS_Stage"], floor, row["Task_Name"].lower()))
    return out


# (BOQ section, BOQ wording, schedule stage, schedule activity wording).
# Building-wide BOQ rows link to the activity on every floor where it occurs.
MORADA_RULES = [
    ("Preliminary", r"hoarding", "Preliminary", r"hoarding"),
    ("Preliminary", r"setting out", "Preliminary", r"setting out"),
    ("Preliminary", r"water connection", "Preliminary", r"temporary water"),
    ("Preliminary", r"lighting and power", "Preliminary", r"temporary power"),
    ("Preliminary", r"topsoil", "Preliminary", r"topsoil"),
    ("Preliminary", r"site shed", "Preliminary", r"site shed"),
    ("Substructure", r"excavation", "Substructure", r"excavation"),
    ("Substructure", r"piles", "Substructure", r"drilling of 32 piles"),
    ("Substructure", r"concrete", "Substructure", r"concrete"),
    ("Substructure", r"reinforcement", "Substructure", r"reinforcement"),
    ("Substructure", r"formwork", "Substructure", r"formwork"),
    ("Masonry", r"non-load-bearing", "Masonry", r"non-load-bearing"),
    ("Masonry", r"boundary wall", "Masonry", r"boundary wall"),
    ("Doors", r"sliding galvanized steel sheet gate", "Doors", r"galvanized steel gates"),
    ("Doors", r"internal timber doors", "Doors", r"timber pivoting doors"),
    ("Doors", r"tempered glass door", "Doors", r"tempered glass door"),
    ("Doors", r"pivoting louvre door, double leaf", "Doors", r"double aluminium doors"),
    ("Doors", r"pivoting louvre door, single leaf", "Doors", r"aluminium doors \(shaft|hinged aluminium door"),
    ("Doors", r"sliding aluminium window", "Doors", r"sliding aluminium windows"),
    ("Doors", r"awning \(maxim-ar\) window", "Doors", r"awning aluminium windows"),
    ("Doors", r"balcony french door", "Doors", r"balcony french doors"),
    ("Roofing", r"roof structure", "Roofing", r"roof framing"),
    ("Roofing", r"roof sheeting", "Roofing", r"roof sheets"),
    ("Roofing", r"flashing", "Roofing", r"flashing"),
    ("Waterproofing", r"^roof", "Waterproofing", r"\(roof\)"),
    ("Waterproofing", r"^bathroom", "Waterproofing", r"bathrooms and balconies"),
    ("Ceilings", r"spatterdash", "Ceilings", r"spatterdash"),
    ("Ceilings", r"finish coat", "Ceilings", r"finish coat"),
    ("Ceilings", r"base coat", "Ceilings", r"base coat"),
    ("Ceilings", r"plasterboard", "Ceilings", r"plasterboard"),
    ("Internal Wall", r"spatterdash", "Internal Wall", r"spatterdash"),
    ("Internal Wall", r"finish coat", "Internal Wall", r"finish coat"),
    ("Internal Wall", r"base coat", "Internal Wall", r"base coat"),
    ("Internal Wall", r"azulejo", "Internal Wall", r"ceramic tile"),
    ("Internal Wall", r"grouting", "Internal Wall", r"grouting"),
    ("External Wall", r"spatterdash", "External Wall", r"spatterdash"),
    ("External Wall", r"finish coat", "External Wall", r"finish coat"),
    ("External Wall", r"base coat", "External Wall", r"base coat"),
    ("Flooring", r"subfloor", "Flooring", r"subfloor"),
    ("Flooring", r"levelling", "Flooring", r"levelling"),
    ("Flooring", r"60 cm x 60 cm", "Flooring", r"60x60"),
    ("Flooring", r"30 cm x 30 cm", "Flooring", r"30x30"),
    ("Flooring", r"grouting", "Flooring", r"grouting"),
    ("Flooring", r"skirting", "Flooring", r"skirting"),
    ("Flooring", r"window sill", "Flooring", r"window sill"),
    ("Flooring", r"threshold", "Flooring", r"threshold"),
    ("Painting", r"acrylic latex paint on external", "External Painting", r"painting"),
    ("Painting", r"external wall putty", "External Painting", r"putty"),
    ("Painting", r"pva latex paint", "Internal Painting", r"painting"),
    ("Painting", r"internal wall putty", "Internal Painting", r"putty"),
    ("Elevator", r"elevator", "Elevator", r"elevator"),
    ("Cold Water", r"flange|elbow|coupler|tee|bush|pipe|gate valve", "Cold Water", r"cold water piping"),
    ("Cold Water", r"water meter", "Cold Water", r"water meter"),
    ("Cold Water", r"storage tank", "Cold Water", r"water tanks"),
    ("Sanitary", r"floor trap|floor drain", "Sanitary", r"floor drains"),
    ("Sanitary", r"inspection chamber", "Sanitary", r"inspection chamber"),
    ("Sanitary", r"grease trap", "Sanitary", r"grease trap"),
    ("Sanitary", r"water closet|washbasin|kitchen sink|laundry|push tap|shower", "Sanitary", r"sanitary fixtures"),
    ("Sanitary", r"elbow|coupler|wye|pipe", "Sanitary", r"sanitary piping"),
    ("Electrical", r"conduit|back box|junction box", "Electrical", r"rough-in positioning"),
    ("Electrical", r"insulated cable", "Electrical", r"electrical wiring"),
    ("Electrical", r"circuit breaker|lighting distribution board", "Electrical", r"installation of distribution board"),
    ("Electrical", r"metering board", "Electrical", r"installation of metering board"),
    ("Electrical", r"pull box", "Electrical", r"pull box"),
    ("Telecom", r".", "Electrical", r"telecom network"),
    ("Fire", r"fire extinguish", "Fire", r"powder"),
    ("Fire", r"lightning protection", "Fire", r"earthing|equipotential"),
    ("Fire", r"emergency lighting", "Fire", r"emergency lighting"),
    ("Complementary", r"landscaping", "Complementary", r"landscaping"),
    ("Complementary", r"cleaning", "Complementary", r"final cleaning"),
]
# Structural blocks in the BOQ open with "<level> Concrete". The unlabelled
# sixth block sits between the 4th floor and the machine room: the roof level.
MORADA_BLOCKS = {"ground floor": "G", "1st floor": "1", "2nd floor": "2", "3rd floor": "3",
                 "4th floor": "4", "": "R", "water tank": "W", "machine room": None}
MORADA_FRAME = [
    (r"concrete", r"concrete"),
    (r"reinforcement for beams", r"reinforcement.*beam|beam.*reinforcement"),
    (r"reinforcement for general", r"reinforcement"),
    (r"formwork for beams", r"beam formwork|formwork.*beam"),
    (r"formwork", r"formwork"),
]


def morada_links():
    tasks = morada_schedule()
    rows = read(MORADA_BOQ)
    level = None
    for row in rows:
        section, text = row["Section"], row["Description"].lower()
        ids, rule = [], ""
        if section == "Superstructure":
            header = re.fullmatch(r"(.*?)\s*concrete", text)
            if header and header.group(1) in MORADA_BLOCKS:
                level = MORADA_BLOCKS[header.group(1)]
            if level:
                for boq_pat, task_pat in MORADA_FRAME:
                    if re.search(boq_pat, text):
                        ids = [t for t, stage, floor, name in tasks
                               if stage == "Superstructure" and floor == level and re.search(task_pat, name)]
                        rule = f"frame · {level} · {task_pat}"
                        break
        else:
            for sec, boq_pat, stage, task_pat in MORADA_RULES:
                if section.startswith(sec) and re.search(boq_pat, text):
                    ids = [t for t, st, _, name in tasks if st.startswith(stage) and re.search(task_pat, name)]
                    rule = f"{stage} · {task_pat}"
                    break
        row["Stage_ID"] = "|".join(ids)
        row["Link_Rule"] = rule if ids else ""
    return rows


LINKERS = {"bali": (bali_links, BALI_BOQ), "morada": (morada_links, MORADA_BOQ)}


def write(key, original, rows):
    path = OUT / key / original.name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return path


if __name__ == "__main__":
    for key, (linker, original) in LINKERS.items():
        rows = linker()
        linked = sum(1 for r in rows if r["Stage_ID"])
        print(f"{key}: {linked}/{len(rows)} rows linked ({linked / len(rows):.0%}) -> {write(key, original, rows)}")
