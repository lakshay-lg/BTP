"""Collect project-local precedence witnesses before combining independent observations."""

from collections import defaultdict, deque

from .residential_network import source_edges
from .residential_taxonomy import classify, NONWORK
from .residential_view import INDIAN


def endpoints(a, b, by_package):
    left, right = by_package[a["package"]], by_package[b["package"]]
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
            if pred == succ or "MULTIPLE" in {az, bz, z, w}:
                continue
            if az == bz == "UNSPECIFIED":
                valid = z == w
            elif all(v.startswith("FLOOR_") for v in (az, bz, z, w)):
                valid = int(bz[6:]) - int(az[6:]) == int(w[6:]) - int(z[6:])
            else:

                def aligned(source, target, choices):
                    return (
                        source == target
                        or source == "UNSPECIFIED"
                        and len(choices) == 1
                    )

                valid = aligned(az, z, left) and aligned(bz, w, right)
            if valid:
                yield pred, succ


def transfer(groups, charts, index, *, reference_skips=None):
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
        links, unresolved = source_edges(chart)
        if unresolved and reference_skips is not None:
            reference_skips[key] = unresolved
        adj = defaultdict(list)
        for e in links:
            adj[e["p"]].append(e)
        for start, a in labels.items():
            if a["package"] not in by_package:
                continue
            todo = deque((e, (start,)) for e in adj[start])
            visited = set()
            while todo:
                e, path = todo.popleft()
                end = e["s"]
                b = labels.get(end)
                if not b or not b["package"] or b["package"] in NONWORK or end in path:
                    continue
                indirect = len(path) > 1
                if indirect and (e["rel"] != "FS" or e["lag"] < 0):
                    continue
                if b["package"] in by_package:
                    for pair in endpoints(a, b, by_package):
                        if {a["package"], b["package"]} == {
                            "FORMWORK",
                            "REINFORCEMENT",
                        }:
                            element = a["element"]
                            if (
                                not element
                                or b["element"] != element
                                or any(elements[i] != {element} for i in pair)
                            ):
                                continue
                        observations[pair].append((key, e, path + (end,), indirect))
                elif e["rel"] == "FS" and e["lag"] >= 0 and end not in visited:
                    visited.add(end)
                    todo.extend((f, path + (end,)) for f in adj[end])
    edges = []
    for (p, s), witnesses in observations.items():
        types = {e["rel"] for _, e, _, _ in witnesses}
        if (s, p) in observations or len(types) != 1:
            issues.append(f"{p} → {s} · conflicting direction or relationship")
            blocked.add(s)
            continue
        local = {
            e["lag"] for k, e, _, indirect in witnesses if k in INDIAN and not indirect
        }
        pending = (
            len(local) > 1
            or not local
            and any(e["lag"] for _, e, _, i in witnesses if not i)
        )
        if pending:
            blocked.add(s)
            issues.append(f"{p} → {s} · local lag unresolved")
        evidence = sorted(
            {
                k + " " + " → ".join(path) + (" (order only)" if i else "")
                for k, _, path, i in witnesses
            }
        )
        edges.append(
            dict(
                p=p,
                s=s,
                rel=types.pop(),
                lag=next(iter(local)) if len(local) == 1 else 0,
                pending=pending,
                evidence=" / ".join(evidence),
                families=sorted({k.split("-")[0] for k, _, _, _ in witnesses}),
            )
        )
    return edges, issues, blocked
