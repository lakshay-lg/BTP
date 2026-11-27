"""Regressions found by scheduling the unpaired SiteSetu G+1 house BOQ."""

from buildflow.residential_evidence import _reachable, augment_with_construction_priors
from buildflow.residential_taxonomy import classify


def group(gid, package, zone, element=None):
    return dict(
        id=gid,
        package=package,
        zone=zone,
        allocation_element=element,
        elements={element} if element else set(),
    )


def links(groups):
    edges, _, _ = augment_with_construction_priors(groups, [], [], set())
    return edges


def test_wall_rows_under_a_masonry_section_are_masonry():
    assert classify("Walls — Ground floor", "4. Masonry walls", "m³")["package"] == "MASONRY_WALLS"
    assert classify("Walls — Roof", "4. Masonry walls", "m³")["package"] == "MASONRY_WALLS"
    # A plaster quantity under the same heading is not wall construction.
    assert (
        classify("Wall plaster area, both faces (gross)", "4. Masonry walls", "m²")["package"]
        != "MASONRY_WALLS"
    )


def test_trimming_and_dressing_for_footings_is_excavation_work():
    label = classify(
        "Trimming& Dressing for Footings",
        "Sub-Structure Shuttering, Reinforcement and concreat",
        schedule=True,
    )
    assert label["package"] == "EXCAVATION"


def test_multistorey_frame_rises_floor_by_floor():
    groups = [
        group("F", "FOUNDATION_RCC_MASONRY", "UNSPECIFIED"),
        group("C_SUB", "RCC_COLUMNS", "SUBSTRUCTURE"),
        group("C0", "RCC_COLUMNS", "FLOOR_0"),
        group("C1", "RCC_COLUMNS", "FLOOR_1"),
        group("S1", "RCC_BEAMS_SLABS", "FLOOR_1"),
        group("C2", "RCC_COLUMNS", "FLOOR_2"),
    ]
    edges = links(groups)
    for p, s in [("F", "C_SUB"), ("C_SUB", "C0"), ("C0", "C1"), ("C1", "C2"), ("C0", "S1"), ("S1", "C2")]:
        assert _reachable(edges, p, s), f"{p} should precede {s}"
    # A slab named by its own level must not be forced after that level's columns.
    assert not _reachable(edges, "C1", "S1")


def test_handover_follows_every_package_without_a_successor():
    groups = [
        group("E", "EXCAVATION", "UNSPECIFIED"),
        group("C0", "RCC_COLUMNS", "FLOOR_0"),
        group("PL", "PLASTERING", "UNSPECIFIED"),
        group("DW", "DOORS_WINDOWS", "UNSPECIFIED"),
        group("RL", "RAILINGS_METALWORK", "UNSPECIFIED"),
        group("H", "HANDOVER", "UNSPECIFIED"),
    ]
    edges = links(groups)
    for p in ("E", "C0", "PL", "DW", "RL"):
        assert _reachable(edges, p, "H"), f"handover should follow {p}"
    assert not any(e["p"] == "H" for e in edges)


def test_plaster_follows_the_masonry_it_covers():
    groups = [
        group("C0", "RCC_COLUMNS", "FLOOR_0"),
        group("M0", "MASONRY_WALLS", "FLOOR_0"),
        group("M1", "MASONRY_WALLS", "FLOOR_1"),
        group("MR", "MASONRY_WALLS", "ROOF_TERRACE"),
        group("P0", "INTERNAL_PLASTER", "FLOOR_0"),
        group("PL", "PLASTERING", "UNSPECIFIED"),
    ]
    edges = links(groups)
    assert _reachable(edges, "M0", "P0")
    assert not _reachable(edges, "M1", "P0")
    # Building-wide plaster covers every wall.
    for m in ("M0", "M1", "MR"):
        assert _reachable(edges, m, "PL")


def test_takeoff_rows_labelled_roof_are_in_the_roof_zone():
    for text in ("Slab — Roof", "Walls — Roof", "Roof beams 200x300"):
        assert classify(text, "2. Reinforced concrete", "m³")["zone"] == "ROOF_TERRACE", text
    assert classify("Slab — Ground floor", "2. Reinforced concrete", "m³")["zone"] == "FLOOR_0"


def test_work_without_sequence_evidence_stays_undated():
    from buildflow.boq_learning import solve_partial

    rows = [
        dict(id="E", package="EXCAVATION", summary=False, duration=3),
        dict(id="F", package="FOUNDATION_RCC_MASONRY", summary=False, duration=4),
        dict(id="S", package="RCC_STAIRCASE", summary=False, duration=2),
        dict(id="R", package="RAILINGS_METALWORK", summary=False, duration=2),
    ]
    edges = [dict(p="E", s="F", rel="FS", lag=0), dict(p="S", s="R", rel="FS", lag=0)]
    g = solve_partial(rows, edges, set())
    # Earliest-stage work may open the project; a staircase with no evidence may not.
    assert set(g["nodes"]) == {"E", "F"}
    assert g["unsequenced"] == ["S"]


def test_site_prep_opens_every_substructure_start():
    groups = [
        group("SP", "SITE_PREP", "PRECON"),
        group("E1", "EXCAVATION", "SUBSTRUCTURE"),
        group("E2", "EXCAVATION", "UNSPECIFIED"),
        group("PI", "PILING", "SUBSTRUCTURE"),
    ]
    edges = links(groups)
    for s in ("E1", "E2", "PI"):
        assert _reachable(edges, "SP", s), s


def test_unlinked_frame_work_follows_the_substructure():
    groups = [
        group("E", "EXCAVATION", "UNSPECIFIED"),
        group("PCC", "PCC_BLINDING", "UNSPECIFIED"),
        group("F", "FOUNDATION_RCC_MASONRY", "UNSPECIFIED"),
        group("B", "BACKFILL_COMPACTION", "UNSPECIFIED"),
        group("FWC", "FORMWORK", "SUPERSTRUCTURE", "column"),
        group("ST", "RCC_STAIRCASE", "UNSPECIFIED"),
        group("FWF", "FORMWORK", "SUBSTRUCTURE", "footing"),
    ]
    edges = links(groups)
    assert _reachable(edges, "B", "FWC") and _reachable(edges, "B", "ST")
    # Footing forms belong to the substructure: after blinding, before concrete.
    assert _reachable(edges, "PCC", "FWF") and _reachable(edges, "FWF", "F")


def test_unlinked_masonry_follows_what_it_stands_on():
    groups = [
        group("F", "FOUNDATION_RCC_MASONRY", "UNSPECIFIED"),
        group("PB", "PLINTH_BEAM_DPC", "PLINTH"),
        group("MW", "MASONRY_WALLS", "UNSPECIFIED"),
        group("MS", "MASONRY_WALLS", "SUBSTRUCTURE"),
        group("RS", "RCC_BEAMS_SLABS", "ROOF_TERRACE"),
        group("MR", "MASONRY_WALLS", "ROOF_TERRACE"),
    ]
    edges = links(groups)
    assert _reachable(edges, "PB", "MW")
    assert _reachable(edges, "F", "MS")
    assert _reachable(edges, "RS", "MR")


def test_substructure_work_may_open_the_project_beside_site_prep():
    from buildflow.boq_learning import solve_partial

    rows = [
        dict(id="SP", package="SITE_PREP", summary=False, duration=2),
        dict(id="E", package="EXCAVATION", summary=False, duration=3),
        dict(id="AT", package="SITE_PREP", summary=False, duration=1),
    ]
    # Anti-termite treatment (a site-prep package) follows excavation.
    g = solve_partial(rows, [dict(p="E", s="AT", rel="FS", lag=0)], set())
    assert set(g["nodes"]) == {"SP", "E", "AT"} and g["unsequenced"] == []


def test_brick_foundation_walls_follow_the_excavation():
    groups = [
        group("E", "EXCAVATION", "UNSPECIFIED"),
        group("MS", "MASONRY_WALLS", "SUBSTRUCTURE"),
    ]
    assert _reachable(links(groups), "E", "MS")


def test_roof_level_walls_never_precede_the_roof_slab():
    groups = [
        group("RS", "RCC_BEAMS_SLABS", "ROOF_TERRACE"),
        group("MR", "MASONRY_WALLS", "ROOF_TERRACE"),
    ]
    # Reference walls below a roof precede its slab; a parapet stands on it.
    wrong = dict(p="MR", s="RS", rel="FS", lag=0, pending=False, evidence="ref", families=["x"])
    edges, _, _ = augment_with_construction_priors(groups, [wrong], [], set())
    assert _reachable(edges, "RS", "MR") and not _reachable(edges, "MR", "RS")


def test_unlinked_roof_frame_follows_the_top_floor_columns():
    groups = [
        group("F", "FOUNDATION_RCC_MASONRY", "UNSPECIFIED"),
        group("C0", "RCC_COLUMNS", "FLOOR_0"),
        group("C1", "RCC_COLUMNS", "FLOOR_1"),
        group("RS", "RCC_BEAMS_SLABS", "ROOF_TERRACE"),
    ]
    assert _reachable(links(groups), "C1", "RS")


def _predict_csv(body):
    from pathlib import Path

    from buildflow.boq_learning import predict

    root = Path(__file__).resolve().parents[1] / "datasets"
    data = ("Section,Description,Unit,Quantity\n" + body).encode()
    return predict(data, "quantities.csv", root, "mixed", dsr_defaults=True)


def _group(res, package):
    return next(g for g in res["groups"] if g["package"] == package)


def test_bulk_excavation_without_a_method_assumes_a_machine():
    big = _group(_predict_csv("Earthwork,Excavation in pits for footings,m3,314\n"), "EXCAVATION")
    assert "DAR V1 2.6.1" in big["basis"] and big["duration"] <= 3
    small = _group(_predict_csv("Earthwork,Excavation in pits for footings,m3,40\n"), "EXCAVATION")
    assert "16.25 cum/gang-day" in small["basis"]


def test_large_multi_crew_quantities_get_more_gangs():
    big = _group(_predict_csv("Frame,Slab and beam shuttering,sqm,1400\n"), "FORMWORK")
    assert big["crews"] > 1 and big["duration"] <= 30
    small = _group(_predict_csv("Frame,Slab and beam shuttering,sqm,90\n"), "FORMWORK")
    assert small["crews"] == 1


def test_unlinked_roughin_follows_the_walls_it_is_chased_into():
    groups = [
        group("M", "MASONRY_WALLS", "UNSPECIFIED"),
        group("E", "ELECTRICAL_ROUGHIN", "UNSPECIFIED"),
        group("P", "PLUMBING_ROUGHIN", "UNSPECIFIED"),
    ]
    edges = links(groups)
    assert _reachable(edges, "M", "E") and _reachable(edges, "M", "P")
    no_walls = [
        group("F", "FOUNDATION_RCC_MASONRY", "UNSPECIFIED"),
        group("E", "ELECTRICAL_ROUGHIN", "UNSPECIFIED"),
    ]
    assert _reachable(links(no_walls), "F", "E")
