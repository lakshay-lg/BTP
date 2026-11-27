"""Collect project-local precedence witnesses before combining independent observations."""

from collections import defaultdict, deque

from .residential_network import source_edges
from .residential_taxonomy import classify, NONWORK
from .residential_view import INDIAN

ROOF_FRAME = {"FORMWORK", "REINFORCEMENT", "RCC_BEAMS_SLABS"}
BUILDING_WIDE = {"SUPERSTRUCTURE", "UNSPECIFIED", "MULTIPLE"}
FINISH_TRANSFER = {
    "PLASTERING",
    "INTERNAL_PLASTER",
    "EXTERNAL_PLASTER",
    "FLOORING_TILING",
    "PAINTING_PUTTY",
    "FALSE_CEILING",
    "DOORS_WINDOWS",
    "DOOR_WINDOW_SHUTTERS_GLAZING",
}
STAGE_RANK = {
    "SITE_PREP": 0,
    "DEMOLITION": 0,
    "EXCAVATION": 1,
    "DEWATERING_SHORING": 1,
    "PILING": 1,
    "PCC_BLINDING": 1,
    "FOUNDATION_RCC_MASONRY": 1,
    "BACKFILL_COMPACTION": 1,
    "PLINTH_BEAM_DPC": 1,
    "FORMWORK": 2,
    "REINFORCEMENT": 2,
    "RCC_COLUMNS": 2,
    "RCC_BEAMS_SLABS": 2,
    "RCC_STAIRCASE": 2,
    "ROOF_TRUSS_COVERING": 2,
    "SLAB_CURING": 2,
    "MASONRY_WALLS": 3,
    "LINTELS_CHAJJAS": 3,
    "DOOR_WINDOW_FRAMES": 3,
    "WATERPROOFING": 3,
    "PLUMBING_ROUGHIN": 3,
    "ELECTRICAL_ROUGHIN": 3,
    "FIRE_HVAC_ROUGHIN": 3,
    "PLASTERING": 4,
    "INTERNAL_PLASTER": 4,
    "EXTERNAL_PLASTER": 4,
    "FALSE_CEILING": 4,
    "FLOORING_TILING": 4,
    "DOORS_WINDOWS": 5,
    "DOOR_WINDOW_SHUTTERS_GLAZING": 5,
    "PAINTING_PUTTY": 5,
    "SANITARY_FIXTURES": 5,
    "ELECTRICAL_FIXTURES": 5,
    "RAILINGS_METALWORK": 5,
    "EXTERNAL_WORKS_SEPTIC": 6,
    "HANDOVER": 6,
}
SUBSTRUCTURE_ORDER = {
    "EXCAVATION": 0,
    "PCC_BLINDING": 1,
    "FOUNDATION_RCC_MASONRY": 2,
    "BACKFILL_COMPACTION": 3,
    "PLINTH_BEAM_DPC": 4,
}


def _target_packages_for(src_pkg, by_package):
    matches = []
    if src_pkg in by_package:
        matches.append(src_pkg)
    if src_pkg in {"INTERNAL_PLASTER", "EXTERNAL_PLASTER"} and "PLASTERING" in by_package:
        matches.append("PLASTERING")
    elif src_pkg == "PLASTERING":
        has_int = "INTERNAL_PLASTER" in by_package
        has_ext = "EXTERNAL_PLASTER" in by_package
        if has_int ^ has_ext:
            matches.append("INTERNAL_PLASTER" if has_int else "EXTERNAL_PLASTER")
    if src_pkg == "DOOR_WINDOW_SHUTTERS_GLAZING" and "DOORS_WINDOWS" in by_package:
        matches.append("DOORS_WINDOWS")
    elif (
        src_pkg == "DOORS_WINDOWS"
        and "DOOR_WINDOW_SHUTTERS_GLAZING" in by_package
        and "DOORS_WINDOWS" not in by_package
        and "DOOR_WINDOW_FRAMES" not in by_package
    ):
        matches.append("DOOR_WINDOW_SHUTTERS_GLAZING")
    return matches


def endpoints(a, b, target_pkg_a, target_pkg_b=None, by_package=None, *, has_floor_groups=False):
    """Yield (pred_id, succ_id, exact_zone) pairs matching reference tasks a → b."""
    # Support legacy 3-argument call endpoints(a, b, by_package) for external callers/tests.
    if by_package is None and isinstance(target_pkg_a, dict):
        by_package = target_pkg_a
        target_pkg_a, target_pkg_b = a["package"], b["package"]
    left, right = by_package[target_pkg_a], by_package[target_pkg_b]
    for (z, pe, pa), pred in left.items():
        for (w, se, sa), succ in right.items():
            if (
                pa != sa
                or (pe and a.get("element") and pe != a["element"])
                or (se and b.get("element") and se != b["element"])
            ):
                continue
            if pe and se and pe != se and not (a.get("element") and b.get("element")):
                continue
            if any(
                element
                and not witness.get("element")
                and sum(k[0] == zone and k[2] == area for k in choices) > 1
                for element, witness, zone, area, choices in (
                    (pe, a, z, pa, left),
                    (se, b, w, sa, right),
                )
            ):
                continue
            az, bz = a["zone"], b["zone"]
            if pred == succ or "MULTIPLE" in {az, bz}:
                continue
            if has_floor_groups and "MULTIPLE" in {z, w}:
                continue
            # When predicting for a building-wide target without per-floor zones,
            # cross-cycle "slab/beam -> column" edges from multi-storey charts
            # represent floor k slab -> floor k+1 column, not same-storey sequence.
            a_is_slab = (
                a.get("element") == "beam/slab"
                or pe == "beam/slab"
                or target_pkg_a == "RCC_BEAMS_SLABS"
            )
            b_is_col = (
                b.get("element") == "column"
                or se == "column"
                or target_pkg_b == "RCC_COLUMNS"
            )
            if (
                not has_floor_groups
                and not z.startswith("FLOOR_")
                and not w.startswith("FLOOR_")
                and not (az.startswith("FLOOR_") and bz.startswith("FLOOR_") and az != bz)
                and a_is_slab
                and b_is_col
            ):
                continue
            exact_zone = False
            left_elems_ok = len(
                [k for k in left if not a.get("element") or k[1] == a["element"]]
            ) == 1
            right_elems_ok = len(
                [k for k in right if not b.get("element") or k[1] == b["element"]]
            ) == 1
            if az == bz == "UNSPECIFIED":
                if z == w:
                    valid, exact_zone = True, (z == "UNSPECIFIED")
                elif (
                    not has_floor_groups
                    and z in BUILDING_WIDE
                    and w in BUILDING_WIDE
                    and left_elems_ok
                    and right_elems_ok
                ):
                    valid, exact_zone = True, False
                else:
                    valid = False
            elif all(v.startswith("FLOOR_") for v in (az, bz, z, w)):
                valid = int(bz[6:]) - int(az[6:]) == int(w[6:]) - int(z[6:])
                exact_zone = valid
            elif not has_floor_groups and az == bz and az.startswith("FLOOR_"):
                left_ok = z in BUILDING_WIDE and left_elems_ok
                right_ok = (
                    w in BUILDING_WIDE
                    and right_elems_ok
                    or target_pkg_b in ROOF_FRAME
                    and w == "ROOF_TERRACE"
                    and all(k[0] != "SUPERSTRUCTURE" for k in right)
                )
                valid, exact_zone = left_ok and right_ok, False
            elif not has_floor_groups and az == "PLINTH" and bz == "FLOOR_0":
                valid = (
                    z == "PLINTH"
                    and w in {"SUPERSTRUCTURE", "MULTIPLE"}
                    and right_elems_ok
                )
                exact_zone = False
            else:

                def aligned(source, target, choices, package, successor):
                    return (
                        source == target
                        or not has_floor_groups
                        and target == "MULTIPLE"
                        and source in {"SUPERSTRUCTURE", "UNSPECIFIED"}
                        and len(choices) == 1
                        or source == "UNSPECIFIED"
                        and len(choices) == 1
                        # A roof slab is part of the superstructure frame, and BOQs
                        # often label only its concrete by roof or terrace. It tops
                        # the frame, so it may receive frame links but not lead them.
                        or successor
                        and package in ROOF_FRAME
                        and (source, target) == ("SUPERSTRUCTURE", "ROOF_TERRACE")
                        and all(k[0] != source for k in choices)
                    )

                valid = aligned(az, z, left, target_pkg_a, False) and aligned(
                    bz, w, right, target_pkg_b, True
                )
                exact_zone = valid and z == az and w == bz
            if valid:
                yield pred, succ, exact_zone


def _family(chart_key):
    return chart_key.split("-")[0]


def transitive_reduce(edges):
    """Prune zero-lag or assumed-lag FS edges already implied by a length >= 2 non-pending FS chain."""
    fs_adj = defaultdict(set)
    for e in edges:
        if not e.get("pending") and e["rel"] == "FS" and e["lag"] >= 0:
            fs_adj[e["p"]].add(e["s"])
    reduced = []
    for e in edges:
        if e["rel"] == "FS" and (e["lag"] == 0 or e.get("lag_assumed")):
            p, s = e["p"], e["s"]
            seen = {p}
            q = deque(n for n in fs_adj[p] if n != s)
            implied = False
            while q:
                cur = q.popleft()
                if cur == s:
                    implied = True
                    break
                if cur not in seen:
                    seen.add(cur)
                    q.extend(fs_adj[cur])
            if implied:
                continue
        reduced.append(e)
    return reduced


def _find_cycle_edges(edges):
    adj = defaultdict(list)
    for e in edges:
        adj[e["p"]].append(e)
    state = {}
    parent_edge = {}

    def dfs(u):
        state[u] = 1
        for e in adj.get(u, ()):
            v = e["s"]
            st = state.get(v, 0)
            if st == 1:
                cyc = [e]
                cur = u
                while cur != v:
                    pe = parent_edge[cur]
                    cyc.append(pe)
                    cur = pe["p"]
                cyc.reverse()
                return cyc
            if st == 0:
                parent_edge[v] = e
                found = dfs(v)
                if found:
                    return found
        state[u] = 2
        return None

    for u in sorted(adj):
        if state.get(u, 0) == 0:
            found = dfs(u)
            if found:
                return found
    return None


def _resolve_cycles(edges, edge_exact, issues, blocked):
    """Break directed cycles by preferring exact-zone edges or multi-family consensus."""
    edges = list(edges)
    issues = list(issues)
    blocked = set(blocked)
    for _ in range(len(edges) + 1):
        cyc_edges = _find_cycle_edges(edges)
        if not cyc_edges:
            break
        exact_vals = {edge_exact.get((e["p"], e["s"]), False) for e in cyc_edges}
        if exact_vals == {True, False}:
            drop = {
                (e["p"], e["s"])
                for e in cyc_edges
                if not edge_exact.get((e["p"], e["s"]), False)
            }
            edges = [e for e in edges if (e["p"], e["s"]) not in drop]
            continue
        min_f = min(len(e["families"]) for e in cyc_edges)
        max_f = max(len(e["families"]) for e in cyc_edges)
        weak = [e for e in cyc_edges if len(e["families"]) == min_f]
        drop = {(e["p"], e["s"]) for e in weak}
        if not (max_f >= 2 and max_f >= 2 * min_f):
            for e in weak:
                issues.append(
                    f"{e['p']} → {e['s']} · conflicting direction or relationship"
                )
                blocked.add(e["p"])
                blocked.add(e["s"])
        edges = [e for e in edges if (e["p"], e["s"]) not in drop]
    return edges, issues, blocked


def _reachable(edges, start, target):
    if start == target:
        return True
    adj = defaultdict(list)
    for e in edges:
        adj[e["p"]].append(e["s"])
    seen, q = {start}, deque([start])
    while q:
        cur = q.popleft()
        for nxt in adj[cur]:
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                q.append(nxt)
    return False


def augment_with_construction_priors(groups, edges, issues, blocked):
    """Fill unambiguous construction-logic links and resolve non-renovation ties."""
    # Roof-level work such as a parapet stands on the roof frame, so reference
    # orders that put it before that frame came from walls below the roof.
    by_id = {g["id"]: g for g in groups}
    roof_frame = {"RCC_BEAMS_SLABS", "FORMWORK", "REINFORCEMENT"}

    def on_roof(gid, frame):
        g = by_id.get(gid)
        return bool(g) and g["zone"] == "ROOF_TERRACE" and (g["package"] in roof_frame) == frame

    edges = [e for e in edges if not (on_roof(e["p"], False) and on_roof(e["s"], True))]
    issues = list(issues)
    has_floor_groups = any(g["zone"].startswith("FLOOR_") for g in groups)
    has_demolition = any(g["package"] == "DEMOLITION" for g in groups)
    by_pkg = defaultdict(list)
    for g in groups:
        by_pkg[g["package"]].append(g)

    def pick_unique(pkg, zones=None):
        cands = [
            g["id"]
            for g in by_pkg.get(pkg, [])
            if zones is None or g["zone"] in zones
        ]
        return cands[0] if len(cands) == 1 else None

    def pick_elem(pkg, element, zones=None):
        cands = [
            g["id"]
            for g in by_pkg.get(pkg, [])
            if (zones is None or g["zone"] in zones)
            and (
                g.get("allocation_element") == element
                or g.get("elements") == {element}
            )
        ]
        return cands[0] if len(cands) == 1 else None

    existing = {(e["p"], e["s"]) for e in edges}

    def connect(p, s, evidence, lag=0):
        if not p or not s or p == s or (p, s) in existing or _reachable(edges, s, p):
            return
        edges.append(
            dict(
                p=p,
                s=s,
                rel="FS",
                lag=lag,
                pending=False,
                evidence=evidence,
                families=["prior"],
            )
        )
        existing.add((p, s))
        nonlocal issues
        issues = [
            msg
            for msg in issues
            if not msg.startswith(
                (f"{p} → {s} · conflicting", f"{s} → {p} · conflicting")
            )
        ]

    def link_chain(seq, evidence):
        present = [gid for gid in seq if gid]
        for a, b in zip(present, present[1:]):
            connect(a, b, evidence)

    def has_conflict(a, b):
        return bool(
            a
            and b
            and any(
                msg.startswith((f"{a} → {b} · conflicting", f"{b} → {a} · conflicting"))
                for msg in issues
            )
        )

    # 1. Universal construction gates & substructure tying (work in both flat and mixed-floor BOQs).
    site_prep = pick_unique("SITE_PREP")
    sub_start = (
        pick_unique("EXCAVATION", {"SUBSTRUCTURE", "UNSPECIFIED"})
        or pick_unique("PILING", {"SUBSTRUCTURE", "UNSPECIFIED"})
        or pick_unique("FOUNDATION_RCC_MASONRY", {"SUBSTRUCTURE", "UNSPECIFIED"})
        or pick_unique("PCC_BLINDING", {"SUBSTRUCTURE", "UNSPECIFIED"})
    )
    if site_prep and sub_start:
        connect(site_prep, sub_start, "Construction prior · site prep before excavation")

    fnd_sub = pick_unique("FOUNDATION_RCC_MASONRY", {"SUBSTRUCTURE"}) or pick_unique(
        "FOUNDATION_RCC_MASONRY", {"SUBSTRUCTURE", "UNSPECIFIED"}
    )
    fw_sub = (
        pick_elem("FORMWORK", None, {"SUBSTRUCTURE"})
        or pick_unique("FORMWORK", {"SUBSTRUCTURE"})
        or pick_elem("FORMWORK", "footing", {"SUBSTRUCTURE"})
    )
    rb_sub = pick_unique("REINFORCEMENT", {"SUBSTRUCTURE"}) or pick_elem(
        "REINFORCEMENT", "footing", {"SUBSTRUCTURE"}
    )
    if fw_sub and fnd_sub:
        connect(
            fw_sub,
            fnd_sub,
            "Construction prior · foundation formwork before foundation concrete",
        )
    if rb_sub and fnd_sub:
        connect(
            rb_sub,
            fnd_sub,
            "Construction prior · foundation rebar before foundation concrete",
        )
    mw_sub = pick_unique("MASONRY_WALLS", {"SUBSTRUCTURE"})
    if has_conflict(fw_sub, mw_sub):
        connect(
            fw_sub,
            mw_sub,
            "Construction prior · substructure formwork before substructure masonry",
        )
    rb_sup_gen = pick_elem("REINFORCEMENT", None, {"SUPERSTRUCTURE"})
    rb_sup_slab = pick_elem("REINFORCEMENT", "beam/slab", {"SUPERSTRUCTURE"})
    if has_conflict(rb_sup_gen, rb_sup_slab):
        connect(
            rb_sup_gen,
            rb_sup_slab,
            "Construction prior · column/general superstructure rebar before slab/beam rebar",
        )
    site_sub = pick_unique("SITE_PREP", {"SUBSTRUCTURE"})
    pcc_sub = pick_unique("PCC_BLINDING", {"SUBSTRUCTURE", "UNSPECIFIED"})
    if has_conflict(site_sub, pcc_sub):
        connect(
            site_sub,
            pcc_sub,
            "Construction prior · pre-construction soil treatment before PCC blinding",
        )
    mw_sup = pick_unique("MASONRY_WALLS", {"SUPERSTRUCTURE"})
    rc_col_sup = pick_unique("RCC_COLUMNS", {"SUPERSTRUCTURE"})
    if has_conflict(rb_sup_gen, mw_sup) and rc_col_sup and _reachable(edges, rb_sup_gen, rc_col_sup):
        connect(
            rb_sup_gen,
            mw_sup,
            "Construction prior · RCC frame reinforcement before superstructure infill masonry",
        )
    fw_unspec_gen = pick_elem("FORMWORK", None, {"UNSPECIFIED"})
    fw_unspec_col = pick_elem("FORMWORK", "column", {"UNSPECIFIED"})
    mw_unspec = pick_unique("MASONRY_WALLS", {"UNSPECIFIED"})
    if (
        has_conflict(fw_unspec_gen, mw_unspec)
        and fw_unspec_col
        and rc_col_sup
        and _reachable(edges, rc_col_sup, fw_unspec_gen)
    ):
        connect(
            fw_unspec_gen,
            mw_unspec,
            "Construction prior · deck/slab formwork before rough-wall/infill masonry",
        )

    if not has_floor_groups:
        sub_zones = {"SUBSTRUCTURE", "PLINTH", "UNSPECIFIED", "MULTIPLE"}
        link_chain(
            [
                pick_unique("EXCAVATION", sub_zones),
                pick_unique("PCC_BLINDING", sub_zones),
                pick_unique("FOUNDATION_RCC_MASONRY", sub_zones),
                pick_unique("BACKFILL_COMPACTION", sub_zones),
                pick_unique("PLINTH_BEAM_DPC", sub_zones),
            ],
            "Construction prior · substructure gravity sequence",
        )
        plinth = pick_unique("PLINTH_BEAM_DPC", {"PLINTH", "UNSPECIFIED", "SUBSTRUCTURE"})
        super_zones = {"SUPERSTRUCTURE", "UNSPECIFIED", "MULTIPLE"}
        fw_col = pick_elem("FORMWORK", "column", super_zones)
        rb_col = pick_elem("REINFORCEMENT", "column", super_zones)
        rc_col = pick_unique("RCC_COLUMNS", super_zones)
        if plinth:
            if fw_col and not (rb_col and _reachable(edges, rb_col, fw_col)):
                col_start = fw_col
            else:
                col_start = rb_col or rc_col
            connect(
                plinth,
                col_start,
                "Construction prior · superstructure columns follow plinth beam",
            )
        frame_zones = {"SUPERSTRUCTURE", "ROOF_TERRACE", "UNSPECIFIED"}
        rc_slab = pick_unique("RCC_BEAMS_SLABS", frame_zones)
        link_chain(
            [
                pick_elem("FORMWORK", "beam/slab", frame_zones),
                pick_elem("REINFORCEMENT", "beam/slab", frame_zones),
                rc_slab,
            ],
            "Construction prior · slab & beam frame sequence",
        )
        plaster = (
            pick_unique("PLASTERING")
            or pick_unique("PLASTERING", {"UNSPECIFIED"})
            or pick_unique("INTERNAL_PLASTER")
            or pick_unique("INTERNAL_PLASTER", {"UNSPECIFIED"})
            or pick_unique("EXTERNAL_PLASTER")
            or pick_unique("EXTERNAL_PLASTER", {"UNSPECIFIED"})
        )
        flooring = pick_unique("FLOORING_TILING") or pick_unique(
            "FLOORING_TILING", {"UNSPECIFIED"}
        )
        doors = (
            pick_unique("DOORS_WINDOWS")
            or pick_unique("DOORS_WINDOWS", {"UNSPECIFIED"})
            or pick_unique("DOOR_WINDOW_SHUTTERS_GLAZING")
            or pick_unique("DOOR_WINDOW_SHUTTERS_GLAZING", {"UNSPECIFIED"})
        )
        painting = pick_unique("PAINTING_PUTTY") or pick_unique(
            "PAINTING_PUTTY", {"UNSPECIFIED"}
        )
        earliest_finish = plaster or flooring or doors or painting
        slab_curing = pick_unique("SLAB_CURING")
        if slab_curing and rc_slab:
            connect(
                rc_slab,
                slab_curing,
                "Construction prior · IS 456 slab curing after pour",
            )
        if slab_curing and earliest_finish:
            connect(
                slab_curing,
                earliest_finish,
                "Construction prior · interior finishes follow slab curing & stripping",
            )
        elif rc_slab and (plaster or flooring) and not has_demolition:
            connect(
                rc_slab,
                plaster or flooring,
                "Construction prior · interior finishes follow structural slab",
            )
        if not has_demolition:
            link_chain(
                [plaster, flooring, doors, painting],
                "Construction prior · residential wet-to-dry finish sequence",
            )
        handover = pick_unique("HANDOVER")
        last_finish = painting or flooring or doors or plaster
        if handover and last_finish:
            connect(
                last_finish,
                handover,
                "Construction prior · final checklist & handover after finishes",
            )
    else:
        sub_zones = {"SUBSTRUCTURE", "PLINTH", "UNSPECIFIED"}
        link_chain(
            [
                pick_unique("EXCAVATION", sub_zones),
                pick_unique("PCC_BLINDING", sub_zones),
                pick_unique("FOUNDATION_RCC_MASONRY", sub_zones),
                pick_unique("BACKFILL_COMPACTION", sub_zones),
                pick_unique("PLINTH_BEAM_DPC", sub_zones),
            ],
            "Construction prior · substructure gravity sequence",
        )
        floor_nums = sorted(
            {int(g["zone"][6:]) for g in groups if g["zone"].startswith("FLOOR_")}
        )
        # The frame rises one level at a time. BOQs name a slab either by its own
        # level or by the storey it covers, so add only links true under both.
        cols = {k: pick_unique("RCC_COLUMNS", {f"FLOOR_{k}"}) for k in floor_nums}
        slabs = {k: pick_unique("RCC_BEAMS_SLABS", {f"FLOOR_{k}"}) for k in floor_nums}
        link_chain(
            [
                pick_unique("FOUNDATION_RCC_MASONRY", sub_zones),
                pick_unique("RCC_COLUMNS", {"SUBSTRUCTURE", "PLINTH"}),
                *(cols[k] for k in floor_nums),
            ],
            "Construction prior · columns rise floor by floor",
        )
        for k in floor_nums:
            connect(
                cols[k],
                slabs.get(k + 1),
                "Construction prior · slab above rests on the columns below",
            )
            if k >= 1:
                connect(
                    slabs[k],
                    cols.get(k + 1),
                    "Construction prior · upper columns start from the slab below",
                )
        # Plaster covers finished walls: zone-matched, or every wall when building-wide.
        plaster_pkgs = ("PLASTERING", "INTERNAL_PLASTER", "EXTERNAL_PLASTER")
        for pl in (g for g in groups if g["package"] in plaster_pkgs):
            for mw in by_pkg.get("MASONRY_WALLS", []):
                if pl["zone"] in (mw["zone"], "UNSPECIFIED"):
                    connect(mw["id"], pl["id"], "Construction prior · plaster after masonry")
        for k in floor_nums:
            fz = {f"FLOOR_{k}"}
            if not has_demolition:
                link_chain(
                    [
                        pick_unique("PLASTERING", fz) or pick_unique("INTERNAL_PLASTER", fz),
                        pick_unique("FLOORING_TILING", fz),
                        pick_unique("DOORS_WINDOWS", fz)
                        or pick_unique("DOOR_WINDOW_SHUTTERS_GLAZING", fz),
                        pick_unique("PAINTING_PUTTY", fz),
                    ],
                    "Construction prior · multi-storey wet-to-dry finish sequence",
                )
        if not has_demolition:
            unspec = {"UNSPECIFIED"}
            link_chain(
                [
                    pick_unique("PLASTERING", unspec)
                    or pick_unique("INTERNAL_PLASTER", unspec),
                    pick_unique("FLOORING_TILING", unspec),
                    pick_unique("DOORS_WINDOWS", unspec)
                    or pick_unique("DOOR_WINDOW_SHUTTERS_GLAZING", unspec),
                    pick_unique("PAINTING_PUTTY", unspec),
                ],
                "Construction prior · residential wet-to-dry finish sequence",
            )
        handover = pick_unique("HANDOVER")
        painting = pick_unique("PAINTING_PUTTY") or pick_unique(
            "PAINTING_PUTTY", {"UNSPECIFIED"}
        )
        if handover and painting:
            connect(
                painting,
                handover,
                "Construction prior · final checklist & handover after finishes",
            )

    # Work with no transferred predecessor still follows what it physically needs.
    # Anything not covered here stays unsequenced and undated.
    has_pred = {e["s"] for e in edges}
    sub = {"SUBSTRUCTURE", "PLINTH", "UNSPECIFIED"}
    pcc_or_dig = pick_unique("PCC_BLINDING", sub) or pick_unique("EXCAVATION", sub)
    foundation = pick_unique("FOUNDATION_RCC_MASONRY", sub)
    sub_end = (
        pick_unique("PLINTH_BEAM_DPC", sub)
        or pick_unique("BACKFILL_COMPACTION", sub)
        or foundation
    )
    roof_slab = pick_unique("RCC_BEAMS_SLABS", {"ROOF_TERRACE"})
    col_floors = sorted(
        int(g["zone"][6:]) for g in by_pkg.get("RCC_COLUMNS", []) if g["zone"].startswith("FLOOR_")
    )
    top_cols = (
        pick_unique("RCC_COLUMNS", {f"FLOOR_{col_floors[-1]}"})
        if col_floors
        else pick_unique("RCC_COLUMNS", {"SUPERSTRUCTURE", "UNSPECIFIED"})
    )
    frame = {"FORMWORK", "REINFORCEMENT", "RCC_COLUMNS", "RCC_BEAMS_SLABS",
             "RCC_STAIRCASE", "ROOF_TRUSS_COVERING"}
    for g in groups:
        if g["id"] in has_pred:
            continue
        pkg, zone = g["package"], g["zone"]
        if STAGE_RANK.get(pkg) == 1:
            anchor = site_prep
        elif pkg in frame:
            anchor = {
                "SUBSTRUCTURE": pcc_or_dig,
                "PLINTH": foundation,
                "ROOF_TERRACE": top_cols or sub_end,
            }.get(zone, sub_end)
        elif pkg in {"ELECTRICAL_ROUGHIN", "PLUMBING_ROUGHIN", "FIRE_HVAC_ROUGHIN"}:
            # Conduits and pipes are chased into finished walls.
            walls = pick_unique("MASONRY_WALLS", {zone}) or pick_unique("MASONRY_WALLS")
            anchor = walls or sub_end
        elif pkg == "MASONRY_WALLS":
            anchor = {
                "SUBSTRUCTURE": foundation or pcc_or_dig,
                "ROOF_TERRACE": roof_slab or sub_end,
            }.get(
                zone, sub_end
            )
        else:
            continue
        connect(anchor, g["id"], "Construction prior · follows the work it rests on")

    # Handover is the final checklist, so all work with no successor precedes it.
    handover = pick_unique("HANDOVER")
    if handover:
        has_successor = {e["p"] for e in edges}
        for g in groups:
            if g["id"] != handover and g["id"] not in has_successor:
                connect(
                    g["id"],
                    handover,
                    "Construction prior · handover after all other work",
                )

    if site_prep and pcc_sub and _reachable(edges, site_prep, pcc_sub):
        issues = [
            msg
            for msg in issues
            if not msg.startswith(
                (
                    f"{site_prep} → {pcc_sub} · conflicting",
                    f"{pcc_sub} → {site_prep} · conflicting",
                )
            )
        ]

    reduced_edges = transitive_reduce(edges)
    kept_pairs = {(e["p"], e["s"]) for e in reduced_edges}
    issues = [
        msg
        for msg in issues
        if not msg.endswith("local lag unresolved")
        or (" → " in msg and tuple(msg.split(" · ", 1)[0].split(" → ", 1)) in kept_pairs)
    ]
    new_blocked = {
        msg.split(" → ", 1)[1].split(" · ", 1)[0]
        for msg in issues
        if " → " in msg
    }
    return reduced_edges, issues, new_blocked


def transfer(groups, charts, index, *, reference_skips=None, resolve_lags=False):
    has_floor_groups = any(row["zone"].startswith("FLOOR_") for row in groups)
    target_has_demolition = any(row["package"] == "DEMOLITION" for row in groups)
    present_stages = {
        STAGE_RANK[row["package"]] for row in groups if row["package"] in STAGE_RANK
    }
    by_package = defaultdict(dict)
    for row in groups:
        elements = row.get("elements", set())
        element = (
            next(iter(elements))
            if len(elements) == 1
            else row.get("allocation_element")
        )
        by_package[row["package"]][row["zone"], element, row.get("area", "")] = row[
            "id"
        ]
    elements = {row["id"]: row.get("elements", set()) for row in groups}
    observations = defaultdict(list)
    issues, blocked = [], set()
    for key, chart in charts.items():
        labels = {
            r["id"]: classify(r["name"], r["phase"], schedule=True, index=index)
            for r in chart
            if not r["summary"] and not r["milestone"]
        }
        ref_has_demolition = any(
            lab["package"] == "DEMOLITION" for lab in labels.values()
        )
        skip_finish_transfer = ref_has_demolition and not target_has_demolition
        links, unresolved = source_edges(chart)
        if unresolved and reference_skips is not None:
            reference_skips[key] = unresolved
        adj = defaultdict(list)
        for e in links:
            adj[e["p"]].append(e)
        for start, a in labels.items():
            start_targets = (
                _target_packages_for(a["package"], by_package)
                if a["package"] and a["package"] not in NONWORK
                else []
            )
            if not start_targets:
                continue
            todo = deque((e, (start,)) for e in adj[start])
            visited = set()
            while todo:
                e, path = todo.popleft()
                end = e["s"]
                b = labels.get(end)
                if not b or end in path:
                    continue
                indirect = len(path) > 1
                if indirect and (e["rel"] != "FS" or e["lag"] < 0):
                    continue
                matched_any = False
                end_targets = (
                    _target_packages_for(b["package"], by_package)
                    if b["package"] and b["package"] not in NONWORK
                    else []
                )
                for tpa in start_targets:
                    for tpb in end_targets:
                        if skip_finish_transfer and {tpa, tpb} <= FINISH_TRANSFER:
                            continue
                        for pred, succ, exact_z in endpoints(
                            a, b, tpa, tpb, by_package, has_floor_groups=has_floor_groups
                        ):
                            if {tpa, tpb} == {"FORMWORK", "REINFORCEMENT"}:
                                element = a["element"]
                                if (
                                    not element
                                    or b["element"] != element
                                    or any(elements[i] != {element} for i in (pred, succ))
                                ):
                                    continue
                            if indirect and tpa in STAGE_RANK and tpb in STAGE_RANK:
                                ra, rb = STAGE_RANK[tpa], STAGE_RANK[tpb]
                                if ra - rb > 1 or (
                                    rb - ra > 1
                                    and any(ra < st < rb for st in present_stages)
                                ):
                                    continue
                            if (
                                indirect
                                and tpa in SUBSTRUCTURE_ORDER
                                and tpb in SUBSTRUCTURE_ORDER
                                and SUBSTRUCTURE_ORDER[tpa] > SUBSTRUCTURE_ORDER[tpb]
                            ):
                                continue
                            matched_any = True
                            observations[pred, succ].append(
                                (key, e, path + (end,), indirect, exact_z)
                            )
                if (
                    not matched_any
                    and len(path) < 25
                    and e["rel"] == "FS"
                    and e["lag"] >= 0
                    and end not in visited
                ):
                    visited.add(end)
                    todo.extend((f, path + (end,)) for f in adj[end])

    # Resolve bidirectional pairs using exact-zone priority and multi-family consensus.
    resolved_obs = {}
    handled = set()
    for p, s in list(observations):
        pair = (p, s) if p < s else (s, p)
        if pair in handled:
            continue
        handled.add(pair)
        u, v = pair
        fwd = list(observations.get((u, v), ()))
        rev = list(observations.get((v, u), ()))
        if fwd and rev:
            exact_fwd = any(w[4] for w in fwd)
            exact_rev = any(w[4] for w in rev)
            if exact_fwd and not exact_rev:
                rev = []
            elif exact_rev and not exact_fwd:
                fwd = []
        if fwd and rev:
            both_keys = {w[0] for w in fwd} & {w[0] for w in rev}
            clean_fwd = [w for w in fwd if w[0] not in both_keys]
            clean_rev = [w for w in rev if w[0] not in both_keys]
            fwd_fams = {_family(w[0]) for w in clean_fwd}
            rev_fams = {_family(w[0]) for w in clean_rev}
            if len(fwd_fams) >= 2 and len(fwd_fams) >= 2 * len(rev_fams):
                resolved_obs[(u, v)] = clean_fwd
            elif len(rev_fams) >= 2 and len(rev_fams) >= 2 * len(fwd_fams):
                resolved_obs[(v, u)] = clean_rev
            else:
                issues.append(f"{u} → {v} · conflicting direction or relationship")
                issues.append(f"{v} → {u} · conflicting direction or relationship")
                blocked.add(v)
                blocked.add(u)
            continue
        if fwd:
            resolved_obs[(u, v)] = fwd
        if rev:
            resolved_obs[(v, u)] = rev

    edges = []
    edge_exact = {}
    for (p, s), witnesses in resolved_obs.items():
        types = {w[1]["rel"] for w in witnesses}
        if len(types) > 1:
            exact_types = {w[1]["rel"] for w in witnesses if w[4]}
            if len(exact_types) == 1:
                rel = next(iter(exact_types))
                witnesses = [w for w in witnesses if w[1]["rel"] == rel]
                types = {rel}
        if types == {"FS", "SS"}:
            fs_fams = {_family(w[0]) for w in witnesses if w[1]["rel"] == "FS"}
            ss_fams = {_family(w[0]) for w in witnesses if w[1]["rel"] == "SS"}
            if len(fs_fams) >= len(ss_fams) or (
                not has_floor_groups
                and any(w[0] in INDIAN and w[1]["rel"] == "FS" for w in witnesses)
            ):
                witnesses = [w for w in witnesses if w[1]["rel"] == "FS"]
                types = {"FS"}
        if len(types) != 1:
            issues.append(f"{p} → {s} · conflicting direction or relationship")
            blocked.add(s)
            continue
        local = {
            e["lag"] for k, e, _, indirect, _ in witnesses if k in INDIAN and not indirect
        }
        obs_lags = sorted(
            e["lag"] for _, e, _, indirect, _ in witnesses if not indirect
        )
        pending = (
            len(local) > 1
            or not local
            and any(e["lag"] for _, e, _, i, _ in witnesses if not i)
        )
        lag_val = next(iter(local)) if len(local) == 1 else 0
        lag_assumed = False
        assumed_lag_note = ""
        if pending and resolve_lags:
            lag_val = max(0, obs_lags[len(obs_lags) // 2]) if obs_lags else 0
            pending = False
            lag_assumed = True
            assumed_lag_note = " (assumed median lag)"
        elif pending:
            blocked.add(s)
            issues.append(f"{p} → {s} · local lag unresolved")
        evidence = sorted(
            {
                k + " " + " → ".join(path) + (" (order only)" if i else "")
                for k, _, path, i, _ in witnesses
            }
        )
        edge_exact[(p, s)] = any(w[4] for w in witnesses)
        edges.append(
            dict(
                p=p,
                s=s,
                rel=types.pop(),
                lag=lag_val,
                pending=pending,
                lag_assumed=lag_assumed,
                evidence=" / ".join(evidence) + assumed_lag_note,
                families=sorted({_family(k) for k, _, _, _, _ in witnesses}),
            )
        )
    edges, issues, blocked = _resolve_cycles(edges, edge_exact, issues, blocked)
    return transitive_reduce(edges), issues, blocked
