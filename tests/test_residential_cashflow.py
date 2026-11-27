from datetime import date
from decimal import Decimal as D
from hashlib import sha256
from io import BytesIO

from openpyxl import Workbook
import pytest

from buildflow.residential_cashflow import Terms, forecast
from buildflow.web import create_app, ROOT
from buildflow.boq_source import extract_rows


def terms(**kwargs):
    return Terms.read(
        dict(
            start="2026-01-30",
            week="5",
            retention="10",
            lag="30",
            cost="80",
            release="",
            **kwargs,
        )
    )


def ledger():
    return dict(
        graph=dict(nodes={"P1": dict(es=0, ef=3, duration=3)}),
        rows=[
            dict(id="1", activity="P1", amount=D("90"), quantity=D("3")),
            dict(id="2", activity="P1", amount=D("10.01"), quantity=D("1")),
            dict(id="3", activity="P2", amount=D("10"), quantity=D("2")),
            dict(id="4", amount=None, quantity=None),
        ],
    )


def test_month_boundaries_cash_lag_retention_spend_and_reconciliation():
    r = forecast(ledger(), terms(), source_inr=True)
    assert (r["dated"], r["undated"], r["known"], r["unpriced"]) == (
        D("100.01"),
        10,
        D("110.01"),
        1,
    )
    jan, feb, mar = r["months"]
    assert [m["month"] for m in r["months"]] == [date(2026, k, 1) for k in (1, 2, 3)]
    assert [m["work"] for m in r["months"]] == [D("33.34"), D("66.67"), 0]
    assert jan["receipts"] == feb["receipts"] == 0 and mar["receipts"] == D("90.01")
    assert r["retained"] == 10 and r["receipts"] + r["retained"] == r["dated"]
    assert r["funding"] == D("80.01") and mar["balance"] == 10


def test_release_only_in_selected_month_and_optional_cost():
    cfg = Terms(date(2026, 1, 31), 7, 0, D("10"), date(2026, 5, 1), None)
    r = forecast(ledger(), cfg, source_inr=True)
    assert len(r["months"]) == 5 and r["months"][-1]["released"] == 10
    assert r["retained"] == 0 and r["receipts"] == r["dated"]
    assert r["funding"] is None and all(m["cost"] is None for m in r["months"])
    with pytest.raises(ValueError, match="last payment"):
        forecast(
            ledger(), Terms(cfg.start, 7, 0, D("10"), cfg.start, None), source_inr=True
        )


def test_only_indian_valuations_and_explicit_local_rates_enter_the_forecast():
    doc = ledger()
    doc["rows"][0]["currency"] = "USD"
    r = forecast(doc, terms(), source_inr=True)
    assert r["dated"] == D("10.01") and r["unpriced"] == 2
    r = forecast(doc, terms(), source_inr=False, rates={"1": "12.34"})
    assert r["dated"] == D("37.02") and r["unpriced"] == 3
    r = forecast(doc, terms(), source_inr=False)
    assert r["months"] == [] and r["unpriced"] == 4
    with pytest.raises(ValueError):
        forecast(doc, terms(), source_inr=True, rates={"4": "100"})


def test_forecast_after_package_and_rate_review_via_http():
    app = create_app().test_client()
    data = b"Description,Quantity,Unit,Amount\nSpecial steel,500,kg,700\n"

    def post(**fields):
        return app.post(
            "/residential/cash-flow",
            data=dict(file=(BytesIO(data), "house.csv"), scope="mixed", **fields),
        )

    base = {
        "fingerprint": sha256(data).hexdigest(),
        "review:house:2": "REINFORCEMENT",
        "rate:house:2": "30",
    }
    response = post(**base)
    assert response.status_code == 200
    assert "₹15,000.00" in response.text and "Entered INR rate" in response.text
    assert post(**{**base, "fingerprint": "different"}).status_code == 422
    assert post(**{**base, "week": "0"}).status_code == 422
    assert app.get("/boq").location.endswith("/residential/predict")
    assert app.get("/schedule").location.endswith("/residential/cash-flow")
    assert app.post("/api/handoff/preview").status_code == 404
    assert app.get("/workbench").status_code == 404


def test_foreign_library_upload_recognised_even_in_india_pool():
    path = ROOT / "datasets/residential_boqs/processed/Brickly 140m2 House and Garage BOQ.csv"
    response = (
        create_app()
        .test_client()
        .post(
            "/residential/cash-flow",
            data={
                "file": (BytesIO(path.read_bytes()), "renamed.csv"),
                "scope": "india",
                "source_inr": "on",
            },
        )
    )
    assert response.status_code == 200
    assert (
        "INR price needed" in response.text
        and "Monthly amounts become available" in response.text
    )


def test_excel_reader_preserves_sheet_identity_currency_and_uncached_amount():
    book = Workbook()
    for s in (book.active, book.create_sheet("Upper")):
        s.append(["Item", "Description", "Quantity", "Unit", "Amount", "Currency"])
        s.append([1, "Steel reinforcement", 100, "kg", "=100*2", "INR"])
    buf = BytesIO()
    book.save(buf)
    rows = extract_rows(buf.getvalue(), "example.xlsx")
    assert [(r["sheet"], r["row"]) for r in rows] == [("Sheet", 2), ("Upper", 2)]
    assert all(
        r["uncached"]["amount"] == "=100*2" and r["context"]["currency"] == "INR"
        for r in rows
    )


def test_csv_escaped_quotes_beyond_sniffer_sample_keep_the_price_columns():
    import csv
    from io import StringIO

    source = StringIO()
    writer = csv.writer(source)
    writer.writerow(["Description", "Quantity", "Unit", "Amount"])
    for _ in range(120):
        writer.writerow(["Ordinary item, supplied and fixed", 1, "no", 2])
    writer.writerow(['Extra for "stone", polished edges', 3, "m", "4,500.00"])
    last = extract_rows(source.getvalue().encode(), "priced.csv")[-1]
    assert (last["description"], last["quantity"], last["amount"]) == (
        'Extra for "stone", polished edges',
        "3",
        "4,500.00",
    )
