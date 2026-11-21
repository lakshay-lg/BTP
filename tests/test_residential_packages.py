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
