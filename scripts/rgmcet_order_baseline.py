"""Compare printed BOQ order with the P6 plan: python -m scripts.rgmcet_order_baseline"""
import csv
from itertools import pairwise
from pathlib import Path

from buildflow.boq_learning import csv_rows
from buildflow.residential_audit import order_agreement
from buildflow.residential_network import source_edges
from buildflow.residential_view import published_schedule

ROOT = Path(__file__).resolve().parents[1]


def predict_links(descriptions):
    """Keep every nonblank scope row as an activity, in its input order."""
    items = [i for i, description in enumerate(descriptions) if description.strip()]
    return [(a, b, "FS") for a, b in pairwise(items)]


def main():
    data = ROOT / "datasets"
    rows = csv_rows(data / "residential_boqs/processed/RGMCET G+2 House (Andhra Pradesh) BOQ.csv")
    predicted = predict_links([r["Description"] for r in rows])
    chart = published_schedule(data / "residential_schedules/processed", "rgmcet")
    tasks = {r["id"] for r in chart["rows"] if not r["summary"] and not r["milestone"]}
    edges, issues = source_edges(chart["rows"])
    assert not issues
    actual = {(e["p"], e["s"], e["rel"]) for e in edges if {e["p"], e["s"]} <= tasks}
    ids = [r["Primavera_Activity_ID"] for r in rows]
    assert len(set(ids)) == len(rows) and set(ids) <= tasks
    proposed = {(ids[a], ids[b], rel) for a, b, rel in predicted}
    hits = len(actual & proposed)
    print(f"Correct {hits}, proposed {len(proposed)}, published {len(actual)}")
    print(f"Precision {hits/len(proposed):.2%}, recall {hits/len(actual):.2%}")
    # In a uniform permutation of n unique rows, a specific directed pair
    # is consecutive with probability 1/n (treat the pair as one block).
    possible = sum(p in ids and s in ids and rel == "FS" for p, s, rel in actual)
    print(f"Expected recall after random ordering: {possible/len(ids)/len(actual):.2%}")
    order = order_agreement({(p, s) for p, s, _ in actual},
                            {(a, b) for a, b, _ in predicted},
                            {i: ids[i] for i in range(len(ids))})
    print(f"Pairwise order: {order['order_correct']} of {order['order_pairs']} published pairs, "
          f"{order['order_asserted']} asserted")
    path = ROOT / "docs/residential-evaluation/rgmcet-order-baseline.csv"
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["predecessor", "successor", "relation", "predicted", "published"])
        for edge in sorted(actual | proposed):
            writer.writerow([*edge, edge in proposed, edge in actual])


if __name__ == "__main__":
    main()
