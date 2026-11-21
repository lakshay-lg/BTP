from datetime import date
from decimal import Decimal
from hashlib import sha256

import pytest

from buildflow.boq_learning import predict
from buildflow.residential_cashflow import Terms, forecast
from buildflow.web import ROOT, create_app


def test_reconciled_pours_and_planner_output():
    data = b"Description,Quantity,Unit,Amount\nTMT steel reinforcement,10,t,101.01\n"
    rid = "test:2"
    kw = dict(
        fingerprint=sha256(data).hexdigest(),
        outputs={rid: "2"},
        splits={
            rid: "4 | SUBSTRUCTURE | footing | F1\n6 | SUBSTRUCTURE | footing | F2"
        },
    )

    def run():
        return predict(data, "test.csv", ROOT / "datasets", "india", **kw)

    r = run()
    assert sorted(g["duration"] for g in r["groups"]) == [2, 3]
    assert len(r["rows"]) == 1
    # Losing one pour's timing must only remove that pour's share from billing.
    del r["graph"]["nodes"][r["groups"][1]["id"]]
    cash = forecast(
        r, Terms(date(2026, 1, 1), 6, 30, Decimal(0), None, None), source_inr=True
    )
    assert cash["dated"] == Decimal("40.40") and cash["undated"] == Decimal("60.61")
    kw["splits"][rid] = "4 | SUBSTRUCTURE | footing | F1"
    with pytest.raises(ValueError, match="add up"):
        run()


def test_suggestion_endpoint_returns_draft_only(monkeypatch):
    monkeypatch.setattr(
        "buildflow.web.suggest", lambda *_: dict(package="FORMWORK", quote="Shuttering")
    )
    client = create_app().test_client()
    response = client.post(
        "/api/residential/package-suggestion",
        json=dict(description="Straight", context="Shuttering", unit="m2"),
    )
    assert response.json == dict(package="FORMWORK", quote="Shuttering")
    assert (
        client.post("/api/residential/package-suggestion", json={}).status_code == 400
    )
