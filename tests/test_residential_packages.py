from decimal import Decimal
from pathlib import Path

import pytest

from buildflow.boq_learning import predict, solve_partial
from buildflow.residential_evidence import transfer
from buildflow.residential_taxonomy import SeedIndex, classify
from buildflow.web import create_app

ROOT = Path(__file__).resolve().parents[1] / "datasets"


def test_rules_context_unit_and_retrieval():
    assert (
        classify(
            "Ground floor brick work with mortar " + "as specified " * 30,
            raw_unit="cum",
        )["package"]
        == "MASONRY_WALLS"
    )
    assert (
        classify("Footings and bases of columns", "Timber shuttering", "sqm")["package"]
        == "FORMWORK"
    )
    assert classify("TMT steel reinforcement", raw_unit="sqm")["package"] is None
    assert classify("15 mm dia", "CPVC pipes", "m")["package"] == "PLUMBING_ROUGHIN"
    bank = SeedIndex([("MASONRY_WALLS", "bonded walling units", "verified seed")])
    assert (
        classify(
            "install bonded walling units with mortar and bond ties",
            raw_unit="cum",
            index=bank,
        )["package"]
        == "MASONRY_WALLS"
    )


def task(i, name, pred=""):
    return dict(
        id=i,
        name=name,
        phase="Ground floor",
        predecessors=pred,
        summary=False,
        milestone=False,
    )


def test_only_supported_paths_and_storeys_transfer():
    ref = [task("1", "Excavation"), task("2", "PCC", "1"), task("3", "Brick work", "2")]
    groups = [
        dict(id="A", package="EXCAVATION", zone="FLOOR_2"),
        dict(id="C", package="MASONRY_WALLS", zone="FLOOR_2"),
        dict(id="D", package="MASONRY_WALLS", zone="FLOOR_3"),
    ]
    edges, _, _ = transfer(groups, {"rgmcet": ref}, None)
    assert [(e["p"], e["s"]) for e in edges] == [("A", "C")]
    assert "1 → 2 → 3 (order only)" in edges[0]["evidence"]
    ref[-1]["predecessors"] = "2SS"
    assert not transfer(groups, {"rgmcet": ref}, None)[0]


def assert_undated_explained(res):
    """Every undated package lacks a duration, is unsequenced or blocked, or waits on one."""
    dated, graph = set(res["graph"]["nodes"]), res["graph"]
    preds = {}
    for e in res["edges"]:
        preds.setdefault(e["s"], set()).add(e["p"])
    for g in res["groups"]:
        gid = g["id"]
        if gid in dated:
            continue
        assert (
            not g["duration"]
            or gid in graph["unsequenced"]
            or any(f"→ {gid} ·" in msg for msg in res["issues"])
            or preds.get(gid, set()) - dated
        ), f"{gid} {g['package']} is undated without a reason"


def test_partial_cpm_contains_only_eligible_predecessor_chains():
    rows = [
        dict(id=i, summary=False, duration=None if i == "B" else 3) for i in "ABCDE"
    ]
    edges = [
        dict(p=a, s=b, rel="FS", lag=0)
        for a, b in [("A", "B"), ("B", "C"), ("D", "E"), ("E", "D")]
    ]
    g = solve_partial(rows, edges, set())
    assert g["solved"] and list(g["nodes"]) == ["A"]


def test_model_reconciles_source_cost_and_units_and_recomputes_review():
    text = (
        b"Section,Description,Quantity,Unit,Amount\nFirst floor,TMT reinforcement,1,t,50000\n"
        b"First floor,Reinforcement,300,kg,15000\nFirst floor,Extra for lift of reinforcement,2,kg,70\n"
        b"First floor,Mystery,1,kg,20\n"
    )
    r = predict(text, "test.csv", ROOT, "india")
    assert r["matched"] == 2 and len(r["review"]) == 1
    (g,) = r["groups"]
    assert g["quantities"] == {"kg": Decimal(1300)} and g["duration"] == 3
    assert g["amount"] == 65070 and r["known_amount"] == 65090
    assert r["graph"]["solved"]
    rid = r["review"][0]["id"]
    with pytest.raises(ValueError, match="different BOQ"):
        predict(text, "test.csv", ROOT, "india", overrides={rid: "REINFORCEMENT"})
    fixed = predict(
        text,
        "test.csv",
        ROOT,
        "india",
        overrides={rid: "REINFORCEMENT"},
        fingerprint=r["fingerprint"],
    )
    assert fixed["matched"] == 3 and fixed["groups"][0]["amount"] == 65090


def test_general_boq_above_old_limit_and_library_web_route():
    text = b"Description,Quantity,Unit\n" + b"TMT reinforcement,1,kg\n" * 501
    r = predict(text, "large.csv", ROOT, "mixed")
    assert (
        r["matched"] == 501
        and len(r["groups"]) == 1
        and r["groups"][0]["duration"] == 2
    )
    web = create_app().test_client()
    response = web.post(
        "/residential/predict",
        data={"scope": "india", "boq": "sitesetu_g1_house_boq.csv"},
    )
    assert response.status_code == 200 and b"Package schedule" in response.data


def test_unreadable_reference_and_unspecified_level_projection():
    rows = [
        task("1", "Brick work", "wrapped title"),
        task("2", "Internal plaster", "1"),
    ]
    for row in rows:
        row["phase"] = ""
    groups = [
        dict(id=f"{pkg}{n}", package=pkg, zone=f"FLOOR_{n}")
        for pkg in ("MASONRY_WALLS", "INTERNAL_PLASTER")
        for n in (0, 1)
    ]
    audit = {}
    edges, issues, blocked = transfer(
        groups, {"bali": rows}, None, reference_skips=audit
    )
    assert len(audit["bali"]) == 1 and not issues and not blocked
    assert {(e["p"], e["s"]) for e in edges} == {
        ("MASONRY_WALLS0", "INTERNAL_PLASTER0"),
        ("MASONRY_WALLS1", "INTERNAL_PLASTER1"),
    }


@pytest.mark.parametrize(
    ("text", "unit", "pkg"),
    [
        ("Brickwork", "", "MASONRY_WALLS"),
        ("Brickwork", "unrecognized", None),
        ("15 mm dia", "", None),
        ("TMT bars", "Qtl.", "REINFORCEMENT"),
        ("SWRPVC socket", "each", "PLUMBING_ROUGHIN"),
        ("Cement primer", "sqm", "PAINTING_PUTTY"),
        ("Water proofing cement paint", "sqm", "PAINTING_PUTTY"),
        ("Tower bolts", "each", "DOOR_WINDOW_SHUTTERS_GLAZING"),
        ("Kota stone slabs laid on steps", "sqm", "FLOORING_TILING"),
    ],
)
def test_unit_and_phrase_regressions(text, unit, pkg):
    assert classify(text, raw_unit=unit)["package"] == pkg


def test_row_effort_converts_sums_before_rounding_and_preserves_partial_work():
    data = (
        b"Description,Unit,Quantity\nCement based putty,sqm,1\n"
        b"Acrylic distemper with primer,sqm,1\nTMT reinforcement,quintal,5\n"
        b"Brickwork,,10\n"
    )

    def groups(content):
        return {
            g["package"]: g
            for g in predict(content, "effort.csv", ROOT, "india")["groups"]
        }

    g = groups(data)
    assert g["PAINTING_PUTTY"]["duration"] == 1
    assert g["REINFORCEMENT"]["quantities"] == {"kg": 500}
    assert g["REINFORCEMENT"]["duration"] == 1
    assert (
        g["MASONRY_WALLS"]["duration"] is None and not g["MASONRY_WALLS"]["quantities"]
    )
    paint = groups(data + b"Painting walls,sqm,20\n")["PAINTING_PUTTY"]
    assert paint["duration"] is None
    assert 0 < paint["known_effort"] < 1 and len(paint["pending_effort_rows"]) == 1


def test_indian_norms_use_method_and_structural_element():
    data = (
        b"Description,Unit,Quantity\nEarthwork excavation by mechanical / manual means over areas,cum,3858\n"
        b"Column formwork,sqm,53.76\nEarthwork excavation by manual means in foundation,cum,400\n"
    )
    r = predict(data, "example.csv", ROOT, "india")
    a, b, c = r["rows"]
    assert a["norm_code"] == "EXCAVATION_MECHANICAL" and a["effort"] == Decimal(
        "30.864"
    )
    assert b["norm_code"] == "5.9.6" and 23 < b["effort"] < 24
    assert c["effort"] is None


def test_rebar_formwork_order_requires_matching_structural_elements():
    chart = [task("1", "Column formwork"), task("2", "Column reinforcement", "1")]
    groups = [
        dict(id="a", zone="FLOOR_0", package="FORMWORK", elements={"column"}),
        dict(id="b", zone="FLOOR_0", package="REINFORCEMENT", elements={"column"}),
    ]
    assert [(e["p"], e["s"]) for e in transfer(groups, {"rgmcet": chart}, None)[0]] == [
        ("a", "b")
    ]
    groups[1]["elements"].add("beam/slab")
    assert not transfer(groups, {"rgmcet": chart}, None)[0]


def test_reference_conflict_still_blocks_target():
    first = [task("1", "Brickwork"), task("2", "Internal plaster", "1")]
    second = [task("3", "Internal plaster"), task("4", "Brickwork", "3")]
    groups = [
        dict(id="wall", package="MASONRY_WALLS", zone="FLOOR_0"),
        dict(id="finish", package="INTERNAL_PLASTER", zone="FLOOR_0"),
    ]
    edges, issues, blocked = transfer(groups, {"one": first, "two": second}, None)
    assert not edges and len(issues) == 2 and blocked == {"wall", "finish"}


def test_floor_beam_and_lintel_reinforcement_keep_their_published_orders():
    chart = [
        task("1", "Slab and beam shuttering"),
        task("2", "Slab and beam reinforcement", "1"),
        task("3", "Lintel beam reinforcement"),
        task("4", "Lintel beam shuttering", "3"),
    ]
    groups = [
        dict(id=package + element, package=package, zone="FLOOR_0", elements={element})
        for package in ("FORMWORK", "REINFORCEMENT")
        for element in ("beam/slab", "lintel")
    ]
    edges, issues, blocked = transfer(groups, {"source": chart}, None)
    assert {(e["p"], e["s"]) for e in edges} == {
        ("FORMWORKbeam/slab", "REINFORCEMENTbeam/slab"),
        ("REINFORCEMENTlintel", "FORMWORKlintel"),
    }
    assert not issues and not blocked


def test_concrete_placement_reference_keeps_its_published_predecessor():
    chart = [
        task("1", "Assembly and installation of column reinforcement"),
        task("2", "Placing and vibrating ready-mix concrete for previous floor columns", "1"),
    ]
    groups = [
        dict(id="steel", package="REINFORCEMENT", zone="FLOOR_0", elements={"column"}),
        dict(id="cast", package="RCC_COLUMNS", zone="FLOOR_0"),
    ]
    edges, _, _ = transfer(groups, {"source": chart}, None)
    assert [(e["p"], e["s"], e["rel"]) for e in edges] == [("steel", "cast", "FS")]
    chart[1]["name"] = "Placing and vibrating ready-mix concrete for stairs and beams"
    assert not transfer(groups, {"source": chart}, None)[0]


def frame_task(i, name, pred=""):
    return task(i, name, pred) | dict(phase="Superstructure")


def test_roof_slab_concrete_accepts_superstructure_frame_evidence():
    chart = [
        frame_task("1", "Slab and beam reinforcement"),
        frame_task("2", "Roof slab concreting", "1"),
    ]
    groups = [
        dict(id="steel", package="REINFORCEMENT", zone="SUPERSTRUCTURE", elements={"beam/slab"}),
        dict(id="roof", package="RCC_BEAMS_SLABS", zone="ROOF_TERRACE"),
    ]
    edges, _, _ = transfer(groups, {"source": chart}, None)
    assert [(e["p"], e["s"], e["rel"]) for e in edges] == [("steel", "roof", "FS")]
    # An exact superstructure slab group takes the evidence instead of the roof group.
    groups.append(dict(id="floor", package="RCC_BEAMS_SLABS", zone="SUPERSTRUCTURE"))
    edges, _, _ = transfer(groups, {"source": chart}, None)
    assert [(e["p"], e["s"]) for e in edges] == [("steel", "floor")]


def test_roof_relaxation_is_limited_to_structural_frame_packages():
    chart = [
        frame_task("1", "Roof slab concreting"),
        frame_task("2", "Waterproofing treatment", "1"),
    ]
    groups = [
        dict(id="slab", package="RCC_BEAMS_SLABS", zone="SUPERSTRUCTURE"),
        dict(id="proof", package="WATERPROOFING", zone="ROOF_TERRACE"),
    ]
    assert not transfer(groups, {"source": chart}, None)[0]


def test_roof_slab_never_precedes_superstructure_frame_work():
    # Multi-storey charts cast a floor slab before the next floor's columns.
    chart = [
        frame_task("1", "Roof slab concreting"),
        frame_task("2", "Column formwork", "1"),
    ]
    groups = [
        dict(id="roof", package="RCC_BEAMS_SLABS", zone="ROOF_TERRACE"),
        dict(id="shutter", package="FORMWORK", zone="SUPERSTRUCTURE", elements={"column"}),
    ]
    assert not transfer(groups, {"source": chart}, None)[0]


def test_schedule_stripping_curing_and_marking_classification():
    assert classify("De-shuttering - GF", "Ground Floor", schedule=True)["package"] is None
    assert classify("Sides opening", "Column", schedule=True)["package"] is None
    assert classify("Curing", "Column", schedule=True)["package"] is None
    assert classify("Column Concrete Work With Curing", "Superstructure", schedule=True)["package"] == "RCC_COLUMNS"
    assert classify("Surveying & Footing marking", "PRE-Construction", schedule=True)["package"] == "SITE_PREP"


def test_foreign_physical_units_and_external_landscaping_zone():
    from buildflow.residential_taxonomy import unit_of, zone_of

    for raw, expected in [
        ("unid", "no"),
        ("Unid", "no"),
        ("szt.", "no"),
        ("bh", "no"),
        ("pcs", "no"),
        ("mb", "m"),
        ("m'", "m"),
        ("kpl", ""),
    ]:
        assert unit_of(raw) == expected
    assert zone_of("Site grading", "External Landscaping (Fencing, Paving Driveway, Terrace, Lawn)") == "EXTERNAL"


def test_portuguese_diasd_lag_parses_in_source_edges():
    from buildflow.residential_network import source_edges

    rows = [
        task("14", "Concreting"),
        task("17", "Formwork", "14TI+7 diasd"),
    ]
    edges, issues = source_edges(rows)
    assert not issues
    assert edges == [dict(p="14", s="17", rel="FS", lag=7)]


def test_gemini_review_accepts_ceiling_plaster_for_internal_plaster(monkeypatch):
    import io
    import json
    from buildflow import gemini_review

    class DummyResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    payload = {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "package": "INTERNAL_PLASTER",
                                    "quote": "Ceiling spatterdash key coat",
                                    "question": "",
                                }
                            )
                        }
                    ]
                },
            }
        ]
    }
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        gemini_review,
        "urlopen",
        lambda req, timeout=40: DummyResponse(json.dumps(payload).encode()),
    )
    out = gemini_review.suggest("Ceiling spatterdash key coat with 1:3 mortar", "Ceilings", "m2")
    assert out == {"package": "INTERNAL_PLASTER", "quote": "Ceiling spatterdash key coat"}


def test_verified_dar_norms_and_conservative_boundaries():
    data = (
        b"Section,Description,Unit,Quantity\n"
        b"Substructure,Mechanized trench excavation in Class 1 soil,cum,100\n"
        b"Finishes,Ceramic glazed floor tiles,sqm,25\n"
        b"Finishes,Cement plastering 20mm thick CM (1:6) internal wall,sqm,38.75\n"
        b"Masonry,Half brick masonry wall,sqm,30.4\n"
        b"Finishes,Acrylic emulsion paint 2-coat,sqm,50\n"
        b"Finishes,Painting walls,sqm,20\n"
        b"Finishes,Flooring work,sqm,20\n"
        b"Substructure,Earthwork excavation by manual means in foundation,cum,40\n"
    )
    rows = predict(data, "dar.csv", ROOT, "mixed")["rows"]
    by_desc = {r["name"]: r for r in rows}
    assert by_desc["Mechanized trench excavation in Class 1 soil"]["norm_code"] == "2.8.1"
    assert by_desc["Ceramic glazed floor tiles"]["norm_code"] == "11.37"
    assert by_desc["Cement plastering 20mm thick CM (1:6) internal wall"]["norm_code"] == "13.9.2"
    assert by_desc["Half brick masonry wall"]["norm_code"] == "6.13.1"
    assert by_desc["Acrylic emulsion paint 2-coat"]["norm_code"] == "13.46.1"
    assert by_desc["Painting walls"]["norm_code"] is None
    assert by_desc["Flooring work"]["norm_code"] is None
    assert by_desc["Earthwork excavation by manual means in foundation"]["norm_code"] is None


def test_summary_leaf_expansion_and_bfs_unclassified_passthrough():
    from buildflow.residential_network import source_edges

    rows = [
        dict(id="65", name="Curing", phase="Super-Structure", predecessors="", summary=False, milestone=False),
        dict(id="66", name="F/F STAIR CASE", phase="F/F STAIR CASE", predecessors="65", summary=True, milestone=False),
        dict(id="67", name="F/F Staircase Shuttering", phase="F/F STAIR CASE", predecessors="", summary=False, milestone=False),
        dict(id="70", name="De Shuttering", phase="F/F STAIR CASE", predecessors="67", summary=False, milestone=False),
        dict(id="71", name="Curing", phase="F/F STAIR CASE", predecessors="70", summary=False, milestone=False),
        dict(id="79", name="F/F block work above Lintel", phase="Super-Structure", predecessors="66", summary=False, milestone=False),
        dict(id="80", name="F/F slab and beam shuttering", phase="Super-Structure", predecessors="79", summary=False, milestone=False),
    ]
    links, issues = source_edges(rows)
    assert not issues
    assert ("65", "67") in {(e["p"], e["s"]) for e in links}
    assert ("71", "79") in {(e["p"], e["s"]) for e in links}

    chart = [
        task("10", "Excavation"),
        task("11", "De-shuttering", "10"),
        task("12", "Curing", "11"),
        task("13", "Footing rebar", "12"),
        task("14", "RCC footing concrete", "13"),
    ]
    for r in chart:
        r["phase"] = "Substructure"
    groups = [
        dict(id="exc", package="EXCAVATION", zone="SUBSTRUCTURE"),
        dict(id="rb", package="REINFORCEMENT", zone="SUPERSTRUCTURE", elements={"beam/slab"}),
        dict(id="fnd", package="FOUNDATION_RCC_MASONRY", zone="SUBSTRUCTURE"),
    ]
    edges, _, _ = transfer(groups, {"ref": chart}, None)
    assert [(e["p"], e["s"]) for e in edges] == [("exc", "fnd")]


def test_building_wide_projection_exact_zone_precedence_and_transitive_reduction():
    from buildflow.residential_evidence import transitive_reduce

    chart_exact = [
        frame_task("1", "Column formwork"),
        frame_task("2", "Column reinforcement", "1"),
    ]
    chart_proj = [
        dict(id="3", name="Column reinforcement", phase="Floor 1", predecessors="", summary=False, milestone=False),
        dict(id="4", name="Column formwork", phase="Floor 1", predecessors="3", summary=False, milestone=False),
    ]
    groups = [
        dict(id="fw", package="FORMWORK", zone="SUPERSTRUCTURE", elements={"column"}),
        dict(id="rb", package="REINFORCEMENT", zone="SUPERSTRUCTURE", elements={"column"}),
    ]
    edges, issues, _ = transfer(groups, {"exact": chart_exact, "proj": chart_proj}, None)
    assert not issues and [(e["p"], e["s"]) for e in edges] == [("fw", "rb")]

    groups_bw = [
        dict(id="pl", package="PLASTERING", zone="MULTIPLE"),
        dict(id="fl", package="FLOORING_TILING", zone="MULTIPLE"),
    ]
    gt_like = [
        dict(id="10", name="Internal Plastering - F1", phase="Floor 1", predecessors="", summary=False, milestone=False),
        dict(id="11", name="Flooring - F1", phase="Floor 1", predecessors="10", summary=False, milestone=False),
    ]
    edges_bw, _, _ = transfer(groups_bw, {"gt": gt_like}, None)
    assert [(e["p"], e["s"]) for e in edges_bw] == [("pl", "fl")]

    reduced = transitive_reduce(
        [
            dict(p="A", s="B", rel="FS", lag=0, pending=False),
            dict(p="B", s="C", rel="FS", lag=0, pending=False),
            dict(p="A", s="C", rel="FS", lag=0, pending=False),
            dict(p="A", s="D", rel="FS", lag=7, pending=False),
            dict(p="D", s="E", rel="FS", lag=0, pending=False),
            dict(p="A", s="E", rel="FS", lag=0, pending=False),
        ]
    )
    assert {(e["p"], e["s"]) for e in reduced} == {("A", "B"), ("B", "C"), ("A", "D"), ("D", "E")}


def test_elevation_marker_stripping_plinth_casting_and_provisional_sequence():
    m = classify("F/F block work above Lintel", "Super-Structure", schedule=True)
    assert m["package"] == "MASONRY_WALLS"
    assert classify("Masonry upto lintel", "4TH FLOOR", schedule=True)["package"] == "MASONRY_WALLS"
    assert classify("column upto lintel level", "GROUND FLOOR", schedule=True)["package"] is None
    assert classify("Plinth Beam Reinforcement & Casting", "Foundation", schedule=True)["package"] == "PLINTH_BEAM_DPC"

    data = (
        b"Section,Description,Unit,Quantity\n"
        b"Substructure,Earthwork excavation in foundation,cum,50\n"
        b"Substructure,Foundation masonry / C.C. bed (1:4:8) and trapezoidal RCC footing,cum,22\n"
        b"Superstructure,Plinth beam / sand filling in plinth,cum,30\n"
        b"Finishes,Cement plastering 20mm thick CM (1:6) on walls and ceilings,sqm,100\n"
        b"Finishes,Window & door fixing,sqm,9\n"
    )
    r = predict(data, "seq.csv", ROOT, "india", standard_gates=False)
    by_desc = {row["name"]: row for row in r["rows"]}
    for bundled in (
        "Foundation masonry / C.C. bed (1:4:8) and trapezoidal RCC footing",
        "Plinth beam / sand filling in plinth",
        "Cement plastering 20mm thick CM (1:6) on walls and ceilings",
        "Window & door fixing",
    ):
        assert by_desc[bundled]["package"] is None
        assert by_desc[bundled]["sequence_package"] is not None
        assert by_desc[bundled]["effort"] is None
    assert all(g["duration"] is None for g in r["groups"])
    edge_pkgs = {
        (next(g["package"] for g in r["groups"] if g["id"] == e["p"]),
         next(g["package"] for g in r["groups"] if g["id"] == e["s"]))
        for e in r["edges"]
    }
    assert ("EXCAVATION", "FOUNDATION_RCC_MASONRY") in edge_pkgs
    assert ("FOUNDATION_RCC_MASONRY", "PLINTH_BEAM_DPC") in edge_pkgs


def test_standard_gates_trigger_selectively_and_rgmcet_recall_exceeds_50_percent():
    from datetime import date
    from buildflow.residential_cashflow import Terms, forecast
    from scripts.residential_holdout import evaluate

    reno = (
        b"Section,Description,Unit,Quantity\n"
        b"Prep,Demolition of old flooring,sqm,40\n"
        b"Walls,Brickwork,m2,10\n"
        b"Finishes,Ceramic floor tiles,sqm,40\n"
        b"Finishes,Acrylic emulsion paint 2-coat,sqm,100\n"
    )
    r_reno = predict(reno, "reno.csv", ROOT, "mixed", standard_gates=True)
    reno_pkgs = {g["package"] for g in r_reno["groups"]}
    assert "SITE_PREP" not in reno_pkgs and "SLAB_CURING" not in reno_pkgs

    rgmcet_boq = ROOT / "residential_boqs/processed/RGMCET G+2 House (Andhra Pradesh) BOQ.csv"
    s_boq_only, _, _ = evaluate(rgmcet_boq, "rgmcet", standard_gates=False)
    s_with_gates, _, _ = evaluate(rgmcet_boq, "rgmcet", standard_gates=True)
    assert s_boq_only["id_hits"] >= 9 and s_boq_only["id_hits"] / 16 > 0.50
    assert s_boq_only["id_hits"] / s_boq_only["id_pred"] >= 0.75
    assert s_with_gates["id_hits"] >= 12 and s_with_gates["id_hits"] / 16 >= 0.75
    assert s_with_gates["order_correct"] == s_with_gates["order_asserted"]

    priced_rcc = (
        b"Section,Description,Unit,Quantity,Amount\n"
        b"Substructure,Earthwork excavation in foundation,cum,50,5000\n"
        b"Frame,Slab & beam concrete,cum,10,20000\n"
        b"Finishes,Ceramic floor tiles,sqm,40,12000\n"
        b"Finishes,Acrylic emulsion paint 2-coat,sqm,100,15000\n"
    )
    res_gates = predict(priced_rcc, "rcc.csv", ROOT, "india", standard_gates=True)
    gate_groups = {g["package"]: g for g in res_gates["groups"] if g.get("assumed")}
    assert set(gate_groups) == {"SITE_PREP", "SLAB_CURING", "HANDOVER"}
    assert all(g["amount"] == 0 for g in gate_groups.values())
    cash = forecast(
        res_gates,
        Terms(date(2026, 1, 1), 6, 30, Decimal(0), None, None),
        source_inr=True,
    )
    assert cash["known"] == Decimal("52000.00")


def test_unsplit_formwork_and_multistorey_cycle_resolution():
    from buildflow.boq_learning import catalogue
    from buildflow.residential_evidence import _find_cycle_edges

    # 1. Unsplit FORMWORK breaks element-mixing cycles cleanly without leaving cycles.
    rgmcet_like = [
        dict(id="1", name="Column formwork", phase="", predecessors="", summary=False, milestone=False),
        dict(id="2", name="Column reinforcement", phase="", predecessors="1", summary=False, milestone=False),
        dict(id="3", name="RCC columns", phase="", predecessors="2", summary=False, milestone=False),
        dict(id="4", name="Brickwork", phase="", predecessors="3", summary=False, milestone=False),
        dict(id="5", name="Slab formwork", phase="", predecessors="4", summary=False, milestone=False),
    ]
    unsplit_groups = [
        dict(id="fw", package="FORMWORK", zone="UNSPECIFIED", elements=set()),
        dict(id="col", package="RCC_COLUMNS", zone="UNSPECIFIED"),
        dict(id="wall", package="MASONRY_WALLS", zone="UNSPECIFIED"),
    ]
    edges, issues_fw, _ = transfer(unsplit_groups, {"rg": rgmcet_like}, None)
    assert _find_cycle_edges(edges) is None and issues_fw

    # 2. Multi-storey exact-zone chain must defeat projected UNSPECIFIED edges instead of cycling.
    gt_like = [
        dict(id="f1_fw", name="Slab formwork", phase="Floor 1", predecessors="", summary=False, milestone=False),
        dict(id="f1_rb", name="Slab reinforcement", phase="Floor 1", predecessors="f1_fw", summary=False, milestone=False),
        dict(id="f1_wall", name="Brickwork", phase="Floor 1", predecessors="f1_rb", summary=False, milestone=False),
    ]
    rg_wall_before_fw = [
        dict(id="r1", name="Brickwork", phase="", predecessors="", summary=False, milestone=False),
        dict(id="r2", name="Slab formwork", phase="", predecessors="r1", summary=False, milestone=False),
    ]
    floor_groups = [
        dict(id="fw1", package="FORMWORK", zone="FLOOR_1", elements={"beam/slab"}),
        dict(id="rb1", package="REINFORCEMENT", zone="FLOOR_1", elements={"beam/slab"}),
        dict(id="w1", package="MASONRY_WALLS", zone="FLOOR_1"),
    ]
    edges_ms, issues_ms, _ = transfer(floor_groups, {"gt": gt_like, "rg": rg_wall_before_fw}, None)
    assert not issues_ms
    assert {(e["p"], e["s"]) for e in edges_ms} == {("fw1", "rb1"), ("rb1", "w1")}

    # 3. Every BOQ in the 22-file catalogue must be cycle-free with and without standard gates.
    files = catalogue(ROOT, "mixed")
    assert len(files) >= 22
    for name, (path, key) in sorted(files.items()):
        raw = path.read_bytes()
        for sg in (False, True):
            res = predict(raw, name, ROOT, "mixed", key, standard_gates=sg)
            assert not res["graph"]["cycle"], f"{name} (standard_gates={sg}) cycle: {res['graph']['cycle']}"


def test_cpwd_dsr_norms_schedule_coverage_and_general_precedence():
    from buildflow.boq_learning import catalogue
    from scripts.residential_holdout import evaluate

    # 1. Tier-1 CPWD E&M DAR & State DSR norms time electrical, sanitary, slab formwork, masonry, internal plaster, DPC.
    data = (
        b"Section,Description,Unit,Quantity\n"
        b"Elec,Supply and fixing LED luminaire,no,20\n"
        b"Elec,PVC electrical conduit laying,m,100\n"
        b"Sanitary,Providing and fixing CP brass bib cock 15mm,no,16\n"
        b"Frame,Slab and beam shuttering,sqm,90\n"
        b"Masonry,Brickwork in CM 1:6,cum,27\n"
        b"Finishes,Internal plaster,sqm,100\n"
        b"Substructure,Providing and laying damp-proof course 40mm thick,sqm,50\n"
    )
    r_tier1 = predict(data, "norms.csv", ROOT, "mixed")
    by_desc = {row["name"]: row for row in r_tier1["rows"]}
    assert by_desc["Supply and fixing LED luminaire"]["norm_code"] == "ELECTRICAL_FIXTURE_NO"
    assert by_desc["PVC electrical conduit laying"]["norm_code"] == "ELECTRICAL_CONDUIT_M"
    assert by_desc["Providing and fixing CP brass bib cock 15mm"]["norm_code"] == "SANITARY_COCK_VALVE_NO"
    assert by_desc["Slab and beam shuttering"]["norm_code"] == "SHUTTERING_SLAB_BEAM"
    assert by_desc["Brickwork in CM 1:6"]["norm_code"] == "6.4.2"
    assert by_desc["Internal plaster"]["norm_code"] == "13.9.1"
    assert by_desc["Providing and laying damp-proof course 40mm thick"]["norm_code"] == "4.10"

    # 2. RGMCET with dsr_defaults=True unlocks full schedule coverage without cycle/MAE blowup.
    rgmcet_boq = ROOT / "residential_boqs/processed/RGMCET G+2 House (Andhra Pradesh) BOQ.csv"
    s_t, det_t, _ = evaluate(rgmcet_boq, "rgmcet", standard_gates=True, dsr_defaults=True)
    assert s_t["id_hits"] == 16 and s_t["id_pred"] == 16
    assert s_t["order_correct"] == s_t["order_asserted"] == 136
    assert s_t["dated"] >= 15
    durs_t = [
        abs(float(d["predicted_days"]) - float(d["source_duration"]))
        for d in det_t
        if d["predicted_days"] is not None and d["source_duration"] and "|" not in d["published_ids"]
    ]
    assert durs_t and (sum(durs_t) / len(durs_t)) < 12.0

    # 3. RGMCET BOQ-only with dsr_defaults=True preserves 12/13 links and dates all 14 BOQ tasks.
    s_f, _, _ = evaluate(rgmcet_boq, "rgmcet", standard_gates=False, dsr_defaults=True)
    assert s_f["id_hits"] == 12 and s_f["id_pred"] == 13 and s_f["dated"] == 14

    # 4. Araguari LS sequencing & brickly-house MEP context isolation.
    files = catalogue(ROOT, "mixed")
    ar_path, ar_key = files["16-Unit Residential Condominium - Araguari (Brazil) BOQ.csv"]
    res_ar = predict(ar_path.read_bytes(), ar_path.name, ROOT, "mixed", ar_key, dsr_defaults=True)
    assert res_ar["sequence_matched"] >= 20
    bh_path, bh_key = files["Brickly 140m2 House and Garage BOQ.csv"]
    res_bh = predict(bh_path.read_bytes(), bh_path.name, ROOT, "mixed", bh_key, dsr_defaults=True)
    elec_row = next(r for r in res_bh["rows"] if "Electrical installation with distribution board" in r["name"])
    assert elec_row.get("sequence_package") == "ELECTRICAL_ROUGHIN"

    # 5. All 22 catalogue BOQs remain cycle-free with dsr_defaults=True & standard_gates=True.
    for name, (path, key) in sorted(files.items()):
        res = predict(path.read_bytes(), name, ROOT, "mixed", key, standard_gates=True, dsr_defaults=True)
        assert not res["graph"]["cycle"], f"{name} (dsr_defaults=True) cycle: {res['graph']['cycle']}"

    # 6. Balanced DAR crews lower RGMCET all-group MAE < 9.0 d at 17/17 dated; unit fallbacks boost Bali & Mizoram.
    assert s_t["dated"] == 17 and (sum(durs_t) / len(durs_t)) < 9.0
    ba_path, ba_key = files["Bali Ananti Apartment (Indonesia) BOQ.csv"]
    res_ba = predict(ba_path.read_bytes(), ba_path.name, ROOT, "mixed", ba_key, standard_gates=True, dsr_defaults=True)
    # Orphan fixtures, railings and septic work stay undated without sequence evidence.
    assert len(res_ba["groups"]) == 9 and len(res_ba["graph"]["nodes"]) >= 3
    assert_undated_explained(res_ba)
    mz_path, mz_key = files["Govt Staff Quarters - Mamit (Mizoram) BOQ.csv"]
    res_mz = predict(mz_path.read_bytes(), mz_path.name, ROOT, "mixed", mz_key, standard_gates=True, dsr_defaults=True)
    assert len(res_mz["groups"]) == 15 and len(res_mz["graph"]["nodes"]) >= 5
    assert_undated_explained(res_mz)


def test_industrial_planner_integrations_splits_imperial_bua_crews_and_pert():
    from buildflow.boq_learning import catalogue
    from scripts.residential_holdout import evaluate

    files = catalogue(ROOT, "mixed")

    # 1. Imperial units (cu yd, lf, lot) + BUA fallback unlock Hyvoid (expanding mapped groups from 9 to 12).
    hy_path, hy_key = files["hyvoid_riverside_residence_boq.csv"]
    res_hy = predict(hy_path.read_bytes(), hy_path.name, ROOT, "mixed", hy_key, standard_gates=True, dsr_defaults=True)
    assert len(res_hy["graph"]["nodes"]) >= 6 and len(res_hy["groups"]) == 12
    assert_undated_explained(res_hy)

    # 2. Structural auto-decomposition & BUA/septic fallback unlock HouseYog with exact qty/INR reconciliation & PERT.
    ho_path, ho_key = files["houseyog_1200sqft_house_boq.csv"]
    res_ho = predict(ho_path.read_bytes(), ho_path.name, ROOT, "mixed", ho_key, standard_gates=True, dsr_defaults=True)
    assert not any("conflicting" in iss for iss in res_ho["issues"])
    assert len(res_ho["graph"]["nodes"]) >= 18
    assert_undated_explained(res_ho)
    assert res_ho["graph"]["p80_span"] >= res_ho["graph"]["p50_span"] > 0
    rebar_row = next(r for r in res_ho["rows"] if r["package"] == "REINFORCEMENT")
    assert len(rebar_row["parts"]) >= 2 and sum(p["quantity"] for p in rebar_row["parts"]) == rebar_row["quantity"]
    assert sum(g["amount"] for g in res_ho["groups"]) == Decimal(str(res_ho["known_amount"]))

    # 3. DWSS structural shuttering split & median reference lag resolve conflicts/lag blocks.
    dw_path, dw_key = files["dwss_office_staff_quarter_boq.csv"]
    res_dw = predict(dw_path.read_bytes(), dw_path.name, ROOT, "mixed", dw_key, standard_gates=True, dsr_defaults=True)
    assert not res_dw["issues"] and len(res_dw["graph"]["nodes"]) >= 15

    # 4. Mixed-zone priors & median lag unblock PCB Assam and Morada.
    pc_path, pc_key = files["pcbassam_nagaon_gr4_quarters_boq.csv"]
    res_pc = predict(pc_path.read_bytes(), pc_path.name, ROOT, "mixed", pc_key, standard_gates=True, dsr_defaults=True)
    assert len(res_pc["groups"]) == 28 and len(res_pc["graph"]["nodes"]) >= 22
    assert_undated_explained(res_pc)
    mo_path, mo_key = files["Forest Residence - 5-Storey Building (Brazil) BOQ.csv"]
    res_mo = predict(mo_path.read_bytes(), mo_path.name, ROOT, "mixed", mo_key, standard_gates=True, dsr_defaults=True)
    assert len(res_mo["groups"]) == 26 and len(res_mo["graph"]["nodes"]) >= 17
    assert_undated_explained(res_mo)

    # 5. Dominant physical work rule unblocks Brickly 140m2 finishes.
    bh_path, bh_key = files["Brickly 140m2 House and Garage BOQ.csv"]
    res_bh = predict(bh_path.read_bytes(), bh_path.name, ROOT, "mixed", bh_key, standard_gates=True, dsr_defaults=True)
    # Its site-preparation package has no duration, so nothing after it is dated.
    assert len(res_bh["groups"]) == 18
    assert_undated_explained(res_bh)

    # 6. Dynamic BUA work-front crew scaling prevents multi-year serial spans on IITK Electrical & unblocks IITK Civil.
    ie_path, ie_key = files["IIT Kanpur G+10 Apartments - Electrical BOQ.csv"]
    res_ie = predict(ie_path.read_bytes(), ie_path.name, ROOT, "mixed", ie_key, standard_gates=True, dsr_defaults=True)
    ie_span = max(n["ef"] for n in res_ie["graph"]["nodes"].values())
    assert ie_span < 400
    ic_path, ic_key = files["IIT Kanpur G+10 Apartments - Civil BOQ.csv"]
    res_ic = predict(ic_path.read_bytes(), ic_path.name, ROOT, "mixed", ic_key, standard_gates=True, dsr_defaults=True)
    assert len(res_ic["groups"]) == 36 and len(res_ic["graph"]["nodes"]) >= 20
    assert_undated_explained(res_ic)

    # 7. RGMCET exact benchmarks preserved + PERT bounds + 0 cycles across all 22 BOQs (both modes).
    rg_boq = ROOT / "residential_boqs/processed/RGMCET G+2 House (Andhra Pradesh) BOQ.csv"
    s_rg, det_rg, _ = evaluate(rg_boq, "rgmcet", standard_gates=True, dsr_defaults=True)
    assert s_rg["id_hits"] == 16 and s_rg["id_pred"] == 16 and s_rg["dated"] == 17
    durs_rg = [abs(float(d["predicted_days"]) - float(d["source_duration"])) for d in det_rg if d["predicted_days"] and d["source_duration"]]
    assert sum(durs_rg) / len(durs_rg) < 8.5
    res_rg = predict(rg_boq.read_bytes(), rg_boq.name, ROOT, "mixed", "rgmcet", standard_gates=True, dsr_defaults=True)
    assert res_rg["graph"]["p80_span"] >= res_rg["graph"]["p50_span"] >= 178.0
    for name, (path, key) in sorted(files.items()):
        raw = path.read_bytes()
        for dsr in (False, True):
            res = predict(raw, name, ROOT, "mixed", key, standard_gates=True, dsr_defaults=dsr)
            assert not res["graph"]["cycle"], f"{name} (dsr={dsr}) cycle: {res['graph']['cycle']}"
