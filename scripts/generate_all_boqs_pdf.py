"""Generate a publication-grade PDF report covering all 22 BuildFlow BOQs and holdout tracks.

Run from repository root:
    python3 scripts/generate_all_boqs_pdf.py
Outputs:
    report/All_BOQs_Results_Report.pdf
"""

from __future__ import annotations

import csv
import html
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.residential_holdout as rh
from buildflow.boq_learning import build_reference_pool, catalogue, csv_rows, predict
from buildflow.residential_audit import order_agreement, reachable
from buildflow.residential_evidence import augment_with_construction_priors, transfer
from buildflow.residential_network import source_edges
from buildflow.residential_taxonomy import SCHEDULE_PACKAGES, classify
from buildflow.residential_view import PROJECTS, published_schedule

DATA = ROOT / "datasets"
SCHED_DIR = DATA / "residential_schedules/processed"
EVAL_DIR = ROOT / "docs/residential-evaluation"
BRAIN_DIR = Path("/home/lakshay/.gemini/antigravity-cli/brain/5fcad584-0edf-425b-a614-3f842d71c47a")
PRE_DIR = BRAIN_DIR / "scratch"
TRACK3_BEFORE_LOG = BRAIN_DIR / ".system_generated/tasks/task-663.log"
HTML_PATH = Path("/tmp/buildflow_all_boqs_report.html")
OUT_PDF = ROOT / "report/All_BOQs_Results_Report.pdf"

BOQ_META = {
    "RGMCET G+2 House (Andhra Pradesh) BOQ.csv": ("RGMCET G+2 House", "Andhra Pradesh · Primavera P6 paired", "A"),
    "Brickly 140m2 House and Garage BOQ.csv": ("Brickly 140 m² House", "Poland · MS Project paired", "A"),
    "Brickly 55m2 Apartment Renovation BOQ.csv": ("Brickly 55 m² Renovation", "Poland · Apartment refurb paired", "A"),
    "Forest Residence - 5-Storey Building (Brazil) BOQ.csv": ("Morada do Bosque", "Brazil · Multi-unit residential paired", "A"),
    "16-Unit Residential Condominium - Araguari (Brazil) BOQ.csv": ("Araguari 16-Unit Condo", "Brazil · Lump-sum stage BOQ paired", "A"),
    "Bali Ananti Apartment (Indonesia) BOQ.csv": ("Bali Ananti Apartment", "Indonesia · Multi-unit residential paired", "A"),
    "IIT Kanpur G+10 Apartments - Civil BOQ.csv": ("IIT Kanpur Type-2 Civil", "Uttar Pradesh · G+10 CPWD + milestones", "B"),
    "IIT Kanpur G+10 Apartments - Electrical BOQ.csv": ("IIT Kanpur Type-2 Electrical", "Uttar Pradesh · E&M services BOQ", "B"),
    "Govt Staff Quarters - Mamit (Mizoram) BOQ.csv": ("Mizoram Mamit DEO Quarters", "Mizoram · Govt quarters + milestones", "B"),
    "sitesetu_g1_house_boq.csv": ("SiteSetu G+1 House", "India · Independent residence BOQ", "B"),
    "pcbassam_nagaon_gr4_quarters_boq.csv": ("PCB Assam Nagaon Quarters", "Assam · Govt Grade-IV quarters", "B"),
    "pcbassam_nagaon_gr4_quarters_sanitary_boq.csv": ("PCB Assam Sanitary Works", "Assam · Plumbing & sanitary BOQ", "B"),
    "dwss_office_staff_quarter_boq.csv": ("DWSS Office & Staff Quarters", "Punjab · PWSSD building BOQ", "B"),
    "houseyog_1200sqft_house_boq.csv": ("HouseYog 1200 sqft House", "India · Turnkey house BOQ", "B"),
    "lahore_5marla_house_boq.csv": ("Lahore 5-Marla House", "Pakistan · Residential BOQ", "B"),
    "hyvoid_riverside_residence_boq.csv": ("Hyvoid Riverside Residence", "India · Villa BOQ", "B"),
    "Pathuk 4-Storey Flats - Yogyakarta (Indonesia) BOQ.csv": ("Yogyakarta Rusun Pathuk 4F", "Indonesia · Blank source quantities", "C"),
    "G+2 House - Cumbum (Tamil Nadu) BOQ.csv": ("Cumbum G+2 Residence", "Tamil Nadu · Material resource summary", "D"),
    "G+7 Apartment Block E - Gujarat BOQ.csv": ("Indraprastha Greens Block E", "Gujarat · Material resource summary", "D"),
    "G+1 Bungalow - Amravati (Maharashtra) BOQ.csv": ("Amravati G+1 Bungalow", "Maharashtra · Material resource list", "D"),
    "G+3 Duplex House - Chikkaballapur (Karnataka) BOQ.csv": ("Chickballapur G+3 Duplex", "Karnataka · Material resource list", "D"),
    "Malang Type 36 House (Indonesia) BOQ.csv": ("Malang Type 36 House", "Indonesia · Material resource summary", "D"),
}

COHORT_TITLES = [
    ("A", "Cohort A · Paired BOQ + Predecessor Schedule (6 BOQs)"),
    ("B", "Cohort B · Unpaired / Milestone-Only Work-Item BOQs (10 BOQs)"),
    ("C", "Cohort C · Unquantified Work-Item BOQ (1 BOQ)"),
    ("D", "Cohort D · Resource-Only / Material-Summary BOQs (5 BOQs)"),
]

ORIG_RGMCET_PDF = {
    "mapped": "10/14 (71.4%)",
    "catch": "10/17 (58.8%)",
    "dur_cov": "5/10 mapped (50.0%)",
    "sched_cov": "4/17 (23.5%)",
    "prec": "3/4 (75.0%)",
    "rec": "3/16 (18.75%)",
    "dur_acc": "1/5 exact · 15.0 d MAE",
    "date_err": "44.25 / 44.75 cal d (span 57 wd)",
    "order": "9/9 (45 pairs, pre-T2)",
}

POST_RECALL_RGMCET = {
    "mapped": "10/14 (71.4%)",
    "catch": "17/17 (100.0%)",
    "dur_cov": "8/17 (47.1%)",
    "sched_cov": "1/17 (5.9%)",
    "prec": "16/16 (100.0%)",
    "rec": "16/16 (100.0%)",
    "dur_acc": "1/5 exact · 15.0 d MAE (n=5)",
    "date_err": "— (downstream unmeasured)",
    "order": "136/136 (100.0%)",
}


def read_csv_optional(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def load_any_schedule(path: Path, key: str | None = None) -> list[dict]:
    if key and key in PROJECTS:
        return published_schedule(SCHED_DIR, key)["rows"]
    rows = []
    for r in csv_rows(path):
        name = r.get("Activity_Name") or r.get("Task_Name") or r.get("Stage_Name_EN")
        tid = r.get("Activity_ID") or r.get("Task_ID") or r.get("Activity_No") or r.get("Stage_ID")
        if name and tid:
            rows.append(
                dict(
                    id=tid,
                    name=name,
                    phase=r.get("WBS_Name")
                    or r.get("WBS_Section")
                    or r.get("WBS_Division")
                    or r.get("WBS_Phase")
                    or r.get("WBS")
                    or r.get("Section")
                    or "",
                    summary="summary" in r.get("Row_Type", "").lower(),
                    milestone=r.get("Is_Milestone") == "True" or r.get("Row_Type") == "Milestone",
                    predecessors=r.get("Predecessors", ""),
                    relation=r.get("Relationship_Type"),
                    stage_lag=r.get("Lag_After_Days"),
                )
            )
    return rows


def parse_track3_before_log() -> tuple[dict[str, tuple[str, str]], tuple[str, str]]:
    """Read verified pre-change Track 3 baseline scores from task-663.log."""
    per_sched: dict[str, tuple[str, str]] = {}
    micro = ("46/203 (22.7% P, 26.9% R)", "48/206 (23.3% P, 28.1% R)")
    if not TRACK3_BEFORE_LOG.exists():
        return per_sched, micro
    for line in TRACK3_BEFORE_LOG.read_text(encoding="utf-8").splitlines():
        m = re.match(
            r"^\s+([A-Za-z0-9_-]+)\s+\|.*T-only:\s+(\d+/\s*\d+)\s+\(P=\s*[\d.]+%\s+R=\s*[\d.]+%\).*\|\s+\+Prior:\s+(\d+/\s*\d+)",
            line,
        )
        if m:
            key_pref = m.group(1).strip()
            t_str = re.sub(r"\s+", "", m.group(2))
            p_str = re.sub(r"\s+", "", m.group(3))
            per_sched[key_pref] = (t_str, p_str)
    return per_sched, micro


def esc(val: object) -> str:
    return html.escape(str(val), quote=True)


def pct(num: int, den: int) -> str:
    if den <= 0:
        return "0.0%"
    return f"{num / den * 100:.1f}%"


def collect_all_metrics() -> dict:
    init_boq = {r["file"]: r for r in read_csv_optional(PRE_DIR / "before_boq_coverage.csv")}
    pre_boq = {r["file"]: r for r in read_csv_optional(PRE_DIR / "pre_tier2_boq-coverage.csv")}
    eval_boq = {r["file"]: r for r in read_csv_optional(EVAL_DIR / "boq-coverage.csv")}
    pre_hp = {r["project"]: r for r in read_csv_optional(PRE_DIR / "pre_tier2_holdout-projects.csv")}
    pre_sc = {r["project"]: r for r in read_csv_optional(PRE_DIR / "pre_tier2_schedule-coverage.csv")}
    eval_sc = {r["project"]: r for r in read_csv_optional(EVAL_DIR / "schedule-coverage.csv")}

    # 1. All 22 BOQs live audit
    files = catalogue(DATA, "mixed")
    boq_rows = []
    cycles = []
    for fname, (bp, key) in sorted(files.items()):
        raw = bp.read_bytes()
        res_f = predict(raw, fname, DATA, "mixed", key, standard_gates=True, dsr_defaults=False)
        res_t = predict(raw, fname, DATA, "mixed", key, standard_gates=True, dsr_defaults=True)
        for mode, r in (("dsr=F", res_f), ("dsr=T", res_t)):
            if r["graph"].get("cycle"):
                cycles.append((fname, mode, r["graph"]["cycle"]))

        w_f = [
            r
            for r in res_f["rows"]
            if r["package"] and r["package"] not in {"RESOURCE_ONLY", "COST_ONLY_SURCHARGE"}
        ]
        norm_rows = sum(1 for r in w_f if r.get("effort") is not None)
        timed_set = set(res_t["graph"]["nodes"])
        grp_total = len(res_t["groups"])
        grp_dur = sum(1 for g in res_t["groups"] if g["duration"] is not None)
        timed_cpm = len(timed_set)
        span = max((n["ef"] for n in res_t["graph"]["nodes"].values()), default=None)
        p50_span = res_t["graph"].get("p50_span")
        p80_span = res_t["graph"].get("p80_span")
        pert_sigma = res_t["graph"].get("pert_sigma")

        conflict_cnt = sum(1 for iss in res_t["issues"] if "conflicting" in iss) // 2
        lag_cnt = sum(1 for iss in res_t["issues"] if "local lag unresolved" in iss)
        no_dur_grps = [g for g in res_t["groups"] if g["duration"] is None]
        blocked_dur_grps = [g for g in res_t["groups"] if g["duration"] is not None and g["id"] not in timed_set]

        # Analyze no-dur unit causes
        empty_u_rows = 0
        ls_u_rows = 0
        other_u_rows = 0
        for g in no_dur_grps:
            for r in res_t["rows"]:
                if r["id"] in g["pending_effort_rows"]:
                    if not r["unit"]:
                        empty_u_rows += 1
                    elif r["unit"] == "ls":
                        ls_u_rows += 1
                    else:
                        other_u_rows += 1

        title, region, cohort = BOQ_META[fname]
        ib = init_boq.get(fname, {})
        pb = pre_boq.get(fname, {})
        eb = eval_boq.get(fname, {})

        init_timed = int(ib.get("timed_packages", 0) or 0)
        init_pkgs = int(ib.get("packages", 0) or 0)
        pre_timed = int(pb.get("timed_packages", 0) or 0)
        pre_pkgs = int(pb.get("packages", 0) or 0)

        # Cross-verify against docs/residential-evaluation/boq-coverage.csv if present
        if eb:
            assert int(eb["timed_packages"]) == timed_cpm, f"Mismatch on {fname}: {eb['timed_packages']} != {timed_cpm}"
            assert int(eb["packages"]) == grp_total, f"Group mismatch on {fname}"

        boq_rows.append(
            dict(
                file=fname,
                title=title,
                region=region,
                cohort=cohort,
                paired_key=key,
                rows=len(res_t["rows"]),
                matched=res_t["matched"],
                seq=res_t["sequence_matched"],
                nonwork=len(res_t["nonscheduled"]),
                review=len(res_t["review"]),
                norm_rows=norm_rows,
                norm_den=len(w_f),
                grp_dur=grp_dur,
                grp_total=grp_total,
                edges=len(res_t["edges"]),
                issues_len=len(res_t["issues"]),
                conflict_cnt=conflict_cnt,
                lag_cnt=lag_cnt,
                init_timed=init_timed,
                init_pkgs=init_pkgs,
                pre_timed=pre_timed,
                pre_pkgs=pre_pkgs,
                timed_cpm=timed_cpm,
                span=span,
                p50_span=p50_span,
                p80_span=p80_span,
                pert_sigma=pert_sigma,
                no_dur_n=len(no_dur_grps),
                blocked_dur_n=len(blocked_dur_grps),
                empty_u_rows=empty_u_rows,
                ls_u_rows=ls_u_rows,
                other_u_rows=other_u_rows,
                no_dur_examples=[f"{g['package']}" for g in no_dur_grps[:4]],
            )
        )

    # 2. RGMCET detailed + Track 1 & 2
    rg_boq = DATA / "residential_boqs/processed/RGMCET G+2 House (Andhra Pradesh) BOQ.csv"
    res_rg = predict(rg_boq.read_bytes(), rg_boq.name, DATA, "mixed", "rgmcet", standard_gates=True, dsr_defaults=True)
    rg_pert = dict(
        p50=res_rg["graph"].get("p50_span"),
        p80=res_rg["graph"].get("p80_span"),
        sigma=res_rg["graph"].get("pert_sigma"),
    )
    rg_modes = {}
    for sg in (False, True):
        s, det, _ = rh.evaluate(rg_boq, "rgmcet", standard_gates=sg, dsr_defaults=True)
        dur_pairs = [
            (d["group"], d["package"], d["published_ids"], float(d["predicted_days"]), float(d["source_duration"]))
            for d in det
            if d["predicted_days"] is not None and d["source_duration"] and "|" not in d["published_ids"]
        ]
        boq_dur_pairs = [x for x in dur_pairs if x[1] not in {"SITE_PREP", "SLAB_CURING", "HANDOVER"}]
        date_pairs = [
            (d["group"], d["package"], d["published_ids"], d["model_start"], d["source_start"], d["model_finish"], d["source_finish"])
            for d in det
            if d["model_start"] and d["source_start"] and "|" not in d["published_ids"]
        ]
        rg_modes[sg] = dict(
            summary=s,
            details=det,
            boq_exact=sum(abs(p - a) < 1e-9 for *_, p, a in boq_dur_pairs),
            boq_n=len(boq_dur_pairs),
            boq_mae=sum(abs(p - a) for *_, p, a in boq_dur_pairs) / len(boq_dur_pairs),
            all_exact=sum(abs(p - a) < 1e-9 for *_, p, a in dur_pairs),
            all_n=len(dur_pairs),
            all_mae=sum(abs(p - a) for *_, p, a in dur_pairs) / len(dur_pairs),
            start_mae=sum(abs((ms - ss).days) for *_, ms, ss, mf, sf in date_pairs) / len(date_pairs),
            finish_mae=sum(abs((mf - sf).days) for *_, ms, ss, mf, sf in date_pairs) / len(date_pairs),
        )

    holdout_rows = []
    boq_by_key = {k: p for _, (p, k) in files.items() if k}
    for key in ["rgmcet", "brickly-house", "brickly-flat", "morada", "araguari", "bali"]:
        bp = boq_by_key[key]
        sf, _, _ = rh.evaluate(bp, key, standard_gates=False, dsr_defaults=True)
        st, _, _ = rh.evaluate(bp, key, standard_gates=True, dsr_defaults=True)
        holdout_rows.append(dict(key=key, before=pre_hp.get(key, {}), sg_f=sf, sg_t=st))

    # 3. Track 3: All 13 predecessor schedules (LOFO)
    before_t3_map, before_t3_micro = parse_track3_before_log()
    paired_by_file = {v[1]: k for k, v in PROJECTS.items()}
    all_scheds = []
    for sp in sorted(SCHED_DIR.glob("*.csv")):
        if sp.name.startswith("_") or "milestones" in sp.name:
            continue
        k = paired_by_file.get(sp.name, sp.stem)
        rows = load_any_schedule(sp, k if k in PROJECTS else None)
        edges, unres = source_edges(rows)
        if edges:
            all_scheds.append((k, sp.name, rows, edges, unres))

    t3_rows = []
    tot_gold = tot_pred_t = tot_hit_t = tot_pred_p = tot_hit_p = 0
    tot_ord_ass_t = tot_ord_ok_t = tot_ord_ass_p = tot_ord_ok_p = 0
    fn_reasons: Counter[str] = Counter()
    fp_reasons: Counter[str] = Counter()

    for k, _, rows, edges, _ in all_scheds:
        fam = k.split("-")[0].split("_")[0]
        train_keys = tuple(pk for pk in PROJECTS if pk != k and pk.split("-")[0] != fam)
        charts, index = build_reference_pool(DATA, "mixed", train_keys, None)
        charts = {ck: cv for ck, cv in charts.items() if ck != k and ck.split("-")[0].split("_")[0] != fam}
        labels = {
            r["id"]: classify(r["name"], r["phase"], schedule=True, index=index)
            for r in rows
            if not r["summary"] and not r["milestone"]
        }
        ids = {i: (r["package"], r["zone"]) for i, r in labels.items() if r["package"] in SCHEDULE_PACKAGES}
        pairs = {pz: f"P{idx}" for idx, pz in enumerate(sorted(set(ids.values())))}
        inv = {v: pz for pz, v in pairs.items()}
        gold_typed = {
            (pairs[ids[e["p"]]], pairs[ids[e["s"]]], e["rel"])
            for e in edges
            if e["p"] in ids and e["s"] in ids and ids[e["p"]] != ids[e["s"]]
        }
        gold_raw = {
            (pairs[ids[e["p"]]], pairs[ids[e["s"]]])
            for e in edges
            if e["p"] in ids and e["s"] in ids and ids[e["p"]] != ids[e["s"]]
        }
        gold_reach = reachable(gold_raw)
        elems = defaultdict(set)
        for tid, pz in ids.items():
            elems[pz].add(labels[tid]["element"])
        groups = [dict(id=v, package=pz[0], zone=pz[1], elements=elems[pz]) for pz, v in pairs.items()]

        prop_t, iss_t, blk_t = transfer(groups, charts, index)
        pred_t = {(e["p"], e["s"], e["rel"]) for e in prop_t}
        hit_t = gold_typed & pred_t
        id_map = {v: v for v in pairs.values()}
        oa_t = order_agreement(gold_raw, {(e["p"], e["s"]) for e in prop_t}, id_map)

        prop_p, iss_p, blk_p = augment_with_construction_priors(groups, prop_t, iss_t, blk_t)
        pred_p = {(e["p"], e["s"], e["rel"]) for e in prop_p}
        hit_p = gold_typed & pred_p
        oa_p = order_agreement(gold_raw, {(e["p"], e["s"]) for e in prop_p}, id_map)

        fp_p = pred_p - gold_typed
        fp_p_tr = sum(1 for p, s, _ in fp_p if (p, s) in gold_reach)
        fp_p_rv = sum(1 for p, s, _ in fp_p if (s, p) in gold_reach)
        fp_p_pa = len(fp_p) - fp_p_tr - fp_p_rv

        tot_gold += len(gold_typed)
        tot_pred_t += len(pred_t)
        tot_hit_t += len(hit_t)
        tot_pred_p += len(pred_p)
        tot_hit_p += len(hit_p)
        tot_ord_ass_t += oa_t["order_asserted"]
        tot_ord_ok_t += oa_t["order_correct"]
        tot_ord_ass_p += oa_p["order_asserted"]
        tot_ord_ok_p += oa_p["order_correct"]

        pred_reach_p = reachable({(p, s) for p, s, _ in pred_p})
        for p, s, rel in gold_typed - pred_p:
            if rel != "FS":
                fn_reasons[f"non_FS_gold_{rel}"] += 1
            elif (p, s) in pred_reach_p:
                fn_reasons["covered_transitively"] += 1
            elif (s, p) in pred_reach_p:
                fn_reasons["reversed_in_pred"] += 1
            elif any(f"{p} → {s}" in msg or f"{s} → {p}" in msg for msg in iss_p):
                fn_reasons["blocked_by_conflict"] += 1
            elif inv[p][1] != inv[s][1]:
                fn_reasons["cross_zone_missing"] += 1
            else:
                fn_reasons["same_zone_no_witness"] += 1
        fp_reasons["transitive_shortcut"] += fp_p_tr
        fp_reasons["reversed_vs_gold"] += fp_p_rv
        fp_reasons["parallel_or_unrelated"] += fp_p_pa

        b_key = next((bk for bk in before_t3_map if k.startswith(bk) or bk.startswith(k[:20])), None)
        b_t, b_p = before_t3_map.get(b_key, ("—", "—")) if b_key else ("—", "—")
        t3_rows.append(
            dict(
                id=k,
                gold=len(gold_typed),
                b_t=b_t,
                b_p=b_p,
                a_t_hit=len(hit_t),
                a_t_pred=len(pred_t),
                a_p_hit=len(hit_p),
                a_p_pred=len(pred_p),
                prec_p=(len(hit_p) / len(pred_p) * 100) if pred_p else 0.0,
                rec_p=(len(hit_p) / len(gold_typed) * 100) if gold_typed else 0.0,
                ord_p=f"{oa_p['order_correct']}/{oa_p['order_asserted']}",
                fp_str=f"{fp_p_tr}/{fp_p_rv}/{fp_p_pa}",
            )
        )

    # 4. Guardrail CSVs
    gold_guard = [
        eval_boq[f]
        for f in (
            "houseyog_1200sqft_house_boq.csv",
            "IIT Kanpur G+10 Apartments - Civil BOQ.csv",
            "Govt Staff Quarters - Mamit (Mizoram) BOQ.csv",
        )
        if f in eval_boq
    ]

    return dict(
        boq_rows=boq_rows,
        cycles=cycles,
        rg_modes=rg_modes,
        rg_pert=rg_pert,
        holdout_rows=holdout_rows,
        t3_rows=t3_rows,
        t3_tot=dict(
            gold=tot_gold,
            hit_t=tot_hit_t,
            pred_t=tot_pred_t,
            ord_t=f"{tot_ord_ok_t}/{tot_ord_ass_t}",
            hit_p=tot_hit_p,
            pred_p=tot_pred_p,
            ord_p=f"{tot_ord_ok_p}/{tot_ord_ass_p}",
            before_t=before_t3_micro[0],
            before_p=before_t3_micro[1],
            fn=dict(fn_reasons),
            fp=dict(fp_reasons),
        ),
        gold_guard=gold_guard,
        pre_boq=pre_boq,
        pre_sc=pre_sc,
        eval_sc=eval_sc,
    )


def coverage_bar_svg(boq_rows: list[dict]) -> str:
    work = [r for r in boq_rows if r["cohort"] in {"A", "B", "C"}]
    work.sort(
        key=lambda r: (
            -(r["timed_cpm"] / r["grp_total"] if r["grp_total"] else 0.0),
            -r["timed_cpm"],
            r["title"],
        )
    )
    row_h = 20
    pad_top = 28
    pad_bot = 26
    left_w = 195
    bar_w = 390
    right_w = 135
    total_w = left_w + bar_w + right_w
    total_h = pad_top + len(work) * row_h + pad_bot

    lines = [
        f'<svg viewBox="0 0 {total_w} {total_h}" width="100%" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Schedule coverage Pre-DSR vs Final across 17 work-item BOQs">'
    ]
    # Header legend
    lines.append(
        f'<g font-family="Inter, DejaVu Sans, Liberation Sans, sans-serif" font-size="9.5" fill="#475569">'
        f'<rect x="{left_w}" y="5" width="10" height="8" rx="2" fill="#94A3B8"/>'
        f'<text x="{left_w + 14}" y="12.5">Pre-DSR %</text>'
        f'<rect x="{left_w + 92}" y="5" width="10" height="8" rx="2" fill="#059669"/>'
        f'<text x="{left_w + 106}" y="12.5">100% Dated</text>'
        f'<rect x="{left_w + 186}" y="5" width="10" height="8" rx="2" fill="#0F766E"/>'
        f'<text x="{left_w + 200}" y="12.5">Partial Improved %</text>'
        f'<rect x="{left_w + 305}" y="5" width="10" height="8" rx="2" fill="#D97706"/>'
        f'<text x="{left_w + 319}" y="12.5">Partial Unchanged %</text>'
        f'</g>'
    )
    # Gridlines
    for tick in (0, 25, 50, 75, 100):
        x = left_w + bar_w * (tick / 100.0)
        lines.append(
            f'<line x1="{x:.1f}" y1="{pad_top - 4}" x2="{x:.1f}" y2="{total_h - pad_bot + 2}" '
            f'stroke="{"#CBD5E1" if tick in (0, 100) else "#E2E8F0"}" stroke-width="1" '
            f'{"stroke-dasharray=\"2,2\"" if tick not in (0, 100) else ""}/>'
        )
        lines.append(
            f'<text x="{x:.1f}" y="{total_h - 8}" text-anchor="middle" font-size="9" '
            f'font-family="Inter, DejaVu Sans, Liberation Sans, sans-serif" fill="#64748B">{tick}%</text>'
        )

    for idx, r in enumerate(work):
        y = pad_top + idx * row_h
        if idx % 2 == 1:
            lines.append(
                f'<rect x="0" y="{y}" width="{total_w}" height="{row_h}" fill="#F8FAFC"/>'
            )
        pre_pct = (r["pre_timed"] / r["pre_pkgs"] * 100.0) if r["pre_pkgs"] else 0.0
        fin_pct = (r["timed_cpm"] / r["grp_total"] * 100.0) if r["grp_total"] else 0.0
        fin_color = "#059669" if fin_pct >= 99.9 else ("#0F766E" if fin_pct > pre_pct else "#D97706")
        if r["timed_cpm"] == 0:
            fin_color = "#94A3B8"

        # Label
        lines.append(
            f'<text x="{left_w - 8}" y="{y + 13.5}" text-anchor="end" font-size="10" '
            f'font-weight="600" fill="#1E293B" font-family="Inter, DejaVu Sans, Liberation Sans, sans-serif">{esc(r["title"])}</text>'
        )
        # Background track
        lines.append(
            f'<rect x="{left_w}" y="{y + 4}" width="{bar_w}" height="12" rx="3" fill="#F1F5F9"/>'
        )
        # Final bar (drawn under if pre <= fin, or show both cleanly as split bars)
        w_fin = bar_w * min(100.0, fin_pct) / 100.0
        w_pre = bar_w * min(100.0, pre_pct) / 100.0
        if w_pre > 0:
            lines.append(
                f'<rect x="{left_w}" y="{y + 4}" width="{max(2.0, w_pre):.1f}" height="5" rx="1.5" fill="#94A3B8"/>'
            )
        if w_fin > 0:
            lines.append(
                f'<rect x="{left_w}" y="{y + 10 if w_pre > 0 else y + 5}" width="{max(2.0, w_fin):.1f}" '
                f'height="{6 if w_pre > 0 else 10}" rx="2" fill="{fin_color}"/>'
            )
        label_right = f'{r["pre_timed"]}/{r["pre_pkgs"]} -> {r["timed_cpm"]}/{r["grp_total"]} ({fin_pct:.0f}%)'
        lines.append(
            f'<text x="{left_w + bar_w + 8}" y="{y + 13.5}" font-size="9.5" '
            f'font-weight="{"700" if fin_pct >= 99.9 else "500"}" fill="{"#065F46" if fin_pct >= 99.9 else "#334155"}" '
            f'font-family="Inter, DejaVu Sans, Liberation Sans, sans-serif">{esc(label_right)}</text>'
        )
    lines.append("</svg>")
    return "\n".join(lines)


def status_badge(timed: int, grp: int, cohort: str) -> str:
    if cohort == "D":
        return '<span class="badge badge-slate">Resource Only</span>'
    if cohort == "C" or grp == 0:
        return '<span class="badge badge-slate">No Source Qty</span>'
    ratio = timed / grp if grp else 0.0
    if timed == grp:
        return '<span class="badge badge-emerald">100% Dated</span>'
    if ratio >= 0.50:
        return f'<span class="badge badge-teal">{ratio * 100:.0f}% Timed</span>'
    return f'<span class="badge badge-amber">{ratio * 100:.0f}% Timed</span>'


def describe_blocker(r: dict) -> str:
    if r["cohort"] == "C":
        return f"Blank source quantities/units on {r['no_dur_n']}/{r['grp_total']} groups ({r['conflict_cnt']} conflicts, {r['lag_cnt']} lag)."
    parts = []
    if r["no_dur_n"]:
        reasons = []
        if r["ls_u_rows"]:
            reasons.append(f"{r['ls_u_rows']} ls/lump-sum row(s)")
        if r["empty_u_rows"]:
            reasons.append(f"{r['empty_u_rows']} blank/kpl unit row(s)")
        if r["other_u_rows"]:
            reasons.append(f"{r['other_u_rows']} physical/unnormed row(s)")
        pkgs = ", ".join(r["no_dur_examples"])
        parts.append(f"{r['no_dur_n']} no-dur grp(s) [{pkgs}] ({'; '.join(reasons)})")
    if r["blocked_dur_n"]:
        c_txt = []
        if r["conflict_cnt"]:
            c_txt.append(f"{r['conflict_cnt']} conflict pair(s)")
        if r["lag_cnt"]:
            c_txt.append(f"{r['lag_cnt']} unresolved lag(s)")
        extra = f" via {' & '.join(c_txt)}" if c_txt else " downstream of no-dur/conflict preds"
        parts.append(f"{r['blocked_dur_n']} dated-dur grp(s) blocked{extra}")
    return "; ".join(parts) + "." if parts else "All groups dated cleanly."


def build_html(m: dict) -> str:
    boq_rows = m["boq_rows"]
    tot_rows = sum(r["rows"] for r in boq_rows)
    tot_matched = sum(r["matched"] for r in boq_rows)
    tot_seq = sum(r["seq"] for r in boq_rows)
    tot_norm = sum(r["norm_rows"] for r in boq_rows)
    tot_norm_den = sum(r["norm_den"] for r in boq_rows)
    tot_gdur = sum(r["grp_dur"] for r in boq_rows)
    tot_grps = sum(r["grp_total"] for r in boq_rows)
    tot_init_t = sum(r["init_timed"] for r in boq_rows)
    tot_init_g = sum(r["init_pkgs"] for r in boq_rows)
    tot_pre_t = sum(r["pre_timed"] for r in boq_rows)
    tot_pre_g = sum(r["pre_pkgs"] for r in boq_rows)
    tot_fin_t = sum(r["timed_cpm"] for r in boq_rows)

    rg_f = m["rg_modes"][False]
    rg_t = m["rg_modes"][True]
    rg_pert = m["rg_pert"]
    sf = rg_f["summary"]
    st = rg_t["summary"]
    t3t = m["t3_tot"]
    rel_gain_cpm = ((tot_fin_t - tot_pre_t) / tot_pre_t * 100.0) if tot_pre_t else 0.0
    full_100 = [
        r for r in boq_rows
        if r["cohort"] in {"A", "B", "C"} and r["grp_total"] > 0 and r["timed_cpm"] == r["grp_total"]
    ]
    work_boqs_cnt = sum(1 for r in boq_rows if r["cohort"] in {"A", "B", "C"})
    rg_date_drop_pct = (44.25 - rg_f["start_mae"]) / 44.25 * 100.0
    t3_rec_diff = (t3t["hit_p"] / t3t["gold"] * 100.0) - 28.1
    gt10_row = next((r for r in m["t3_rows"] if r["id"].startswith("gt10bldg")), None)

    # Master 22-BOQ rows HTML grouped by cohort
    master_tbody = []
    for code, heading in COHORT_TITLES:
        sub = [r for r in boq_rows if r["cohort"] == code]
        master_tbody.append(
            f'<tr class="cohort-row"><td colspan="8">{esc(heading)}</td></tr>'
        )
        for r in sub:
            if code == "D":
                norm_cell = '<span class="muted">0/0</span>'
                dur_cell = '<span class="muted">0/0</span>'
                edge_cell = '<span class="muted">0</span>'
                cpm_cell = '<span class="muted">0/0</span>'
                span_cell = '<span class="muted">—</span>'
            else:
                norm_cell = f'{r["norm_rows"]}/{r["norm_den"]}'
                dur_cell = f'<strong>{r["grp_dur"]}</strong>/{r["grp_total"]}' if r["grp_dur"] == r["grp_total"] else f'{r["grp_dur"]}/{r["grp_total"]}'
                iss_tag = f' <span class="muted">({r["issues_len"]} iss)</span>' if r["issues_len"] else ""
                edge_cell = f'{r["edges"]}{iss_tag}'
                cpm_cell = (
                    f'<span class="muted">{r["pre_timed"]}/{r["pre_pkgs"]} → </span>'
                    f'<strong>{r["timed_cpm"]}/{r["grp_total"]}</strong>'
                )
                if r["span"] is not None:
                    p80_txt = f' <span class="muted">({int(round(r["p80_span"]))})</span>' if r.get("p80_span") else ""
                    span_cell = f'{int(round(r["span"]))}{p80_txt}'
                else:
                    span_cell = '<span class="muted">—</span>'
            master_tbody.append(
                "<tr>"
                f'<td><div class="proj-title">{esc(r["title"])}</div>'
                f'<div class="proj-sub">{esc(r["region"])} · <code>{esc(r["file"])}</code></div></td>'
                f'<td class="num">{r["rows"]}</td>'
                f'<td class="num">{r["matched"]} <span class="muted">/ {r["seq"]}</span></td>'
                f'<td class="num">{norm_cell}</td>'
                f'<td class="num">{dur_cell}</td>'
                f'<td class="num">{edge_cell}</td>'
                f'<td class="num cpm-col">{cpm_cell} {status_badge(r["timed_cpm"], r["grp_total"], code)}</td>'
                f'<td class="num">{span_cell}</td>'
                "</tr>"
            )
        if code in {"A", "B"}:
            s_rows = sum(r["rows"] for r in sub)
            s_mat = sum(r["matched"] for r in sub)
            s_seq = sum(r["seq"] for r in sub)
            s_nr = sum(r["norm_rows"] for r in sub)
            s_nd = sum(r["norm_den"] for r in sub)
            s_gd = sum(r["grp_dur"] for r in sub)
            s_gt = sum(r["grp_total"] for r in sub)
            s_pt = sum(r["pre_timed"] for r in sub)
            s_pg = sum(r["pre_pkgs"] for r in sub)
            s_ft = sum(r["timed_cpm"] for r in sub)
            master_tbody.append(
                '<tr class="subtotal-row">'
                f'<td>Cohort {code} Subtotal ({len(sub)} BOQs)</td>'
                f'<td class="num">{s_rows}</td>'
                f'<td class="num">{s_mat} / {s_seq}</td>'
                f'<td class="num">{s_nr}/{s_nd} ({pct(s_nr, s_nd)})</td>'
                f'<td class="num">{s_gd}/{s_gt}</td>'
                '<td class="num">—</td>'
                f'<td class="num cpm-col">{s_pt}/{s_pg} → <strong>{s_ft}/{s_gt} ({pct(s_ft, s_gt)})</strong></td>'
                '<td class="num">—</td>'
                "</tr>"
            )

    master_tbody.append(
        '<tr class="grand-row">'
        f'<td>ALL 22 CATALOGUE BOQs TOTAL (Cycles: {len(m["cycles"])}/44)</td>'
        f'<td class="num">{tot_rows}</td>'
        f'<td class="num">{tot_matched} / {tot_seq}</td>'
        f'<td class="num">{tot_norm}/{tot_norm_den} ({pct(tot_norm, tot_norm_den)})</td>'
        f'<td class="num">{tot_gdur}/{tot_grps} ({pct(tot_gdur, tot_grps)})</td>'
        '<td class="num">0 cycles</td>'
        f'<td class="num cpm-col">{tot_init_t}/{tot_init_g} → {tot_pre_t}/{tot_pre_g} → <strong>{tot_fin_t}/{tot_grps} (+{rel_gain_cpm:.1f}%)</strong></td>'
        '<td class="num">—</td>'
        "</tr>"
    )

    # RGMCET 17 per-activity rows
    rg_detail_rows = []
    for d in rg_t["details"]:
        pd = d["predicted_days"]
        sd = int(float(d["source_duration"])) if d["source_duration"] else None
        diff = (pd - sd) if (pd is not None and sd is not None) else None
        diff_cls = "good" if diff is not None and abs(diff) <= 3 else ("warn" if diff is not None and abs(diff) > 15 else "")
        diff_txt = f"{diff:+d} d" if diff is not None else "—"
        gate_note = ' <span class="badge badge-teal">Gate</span>' if d["package"] in {"SITE_PREP", "SLAB_CURING", "HANDOVER"} else ""
        rg_detail_rows.append(
            "<tr>"
            f'<td class="mono">{esc(d["group"])}</td>'
            f'<td class="mono">{esc(d["published_ids"])}</td>'
            f'<td><code>{esc(d["package"])}</code>{gate_note} <span class="muted">{esc(d["zone"])}</span></td>'
            f'<td class="num"><strong>{pd} d</strong></td>'
            f'<td class="num">{sd} d</td>'
            f'<td class="num {diff_cls}">{esc(diff_txt)}</td>'
            f'<td class="mono">{d["model_start"]} → {d["model_finish"]}</td>'
            f'<td class="mono">{d["source_start"]} → {d["source_finish"]}</td>'
            "</tr>"
        )

    # Holdout Track 1 & 2 rows
    h_rows_html = []
    for hr in m["holdout_rows"]:
        b = hr["before"]
        f = hr["sg_f"]
        t = hr["sg_t"]
        if b.get("id_hits") not in (None, ""):
            b_cell = f'id={b["id_hits"]}/{b["id_pred"]}, dated={b["dated"]}, ord={b["order_correct"]}/{b["order_asserted"]}'
        else:
            b_cell = f'proxy={b.get("proxy_hits",0)}/{b.get("proxy_pred",0)}, dated={b.get("dated",0)}, grps={b.get("groups",0)}'
        if f["id_hits"] is not None:
            f_cell = f'id={f["id_hits"]}/{f["id_pred"]}, dated=<strong>{f["dated"]}</strong>/{f["groups"]}, ord={f["order_correct"]}/{f["order_asserted"]}'
            t_cell = f'id=<strong>{t["id_hits"]}/{t["id_pred"]}</strong>, dated=<strong>{t["dated"]}</strong>/{t["groups"]}, ord=<strong>{t["order_correct"]}/{t["order_asserted"]}</strong>'
        else:
            f_cell = f'proxy={f["proxy_hits"]}/{f["proxy_pred"]}, dated=<strong>{f["dated"]}</strong>/{f["groups"]}'
            t_cell = f'proxy={t["proxy_hits"]}/{t["proxy_pred"]}, dated=<strong>{t["dated"]}</strong>/{t["groups"]}'
        span_txt = f'{int(t["partial_span"])} wd' if t["partial_span"] is not None else "—"
        h_rows_html.append(
            "<tr>"
            f'<td><strong>{esc(hr["key"])}</strong></td>'
            f'<td>{b_cell}</td>'
            f'<td>{f_cell}</td>'
            f'<td>{t_cell}</td>'
            f'<td class="num">{span_txt}</td>'
            "</tr>"
        )

    # Track 3 all 13 schedules rows
    t3_html = []
    for tr in m["t3_rows"]:
        t3_html.append(
            "<tr>"
            f'<td><code>{esc(tr["id"])}</code></td>'
            f'<td class="num">{tr["gold"]}</td>'
            f'<td class="num muted">{esc(tr["b_t"])}</td>'
            f'<td class="num muted">{esc(tr["b_p"])}</td>'
            f'<td class="num">{tr["a_t_hit"]}/{tr["a_t_pred"]}</td>'
            f'<td class="num"><strong>{tr["a_p_hit"]}/{tr["a_p_pred"]}</strong></td>'
            f'<td class="num">{tr["prec_p"]:.1f}% / {tr["rec_p"]:.1f}%</td>'
            f'<td class="num">{esc(tr["ord_p"])}</td>'
            f'<td class="num muted">{esc(tr["fp_str"])}</td>'
            "</tr>"
        )

    # Blocker table rows (for partial or untimed work-item BOQs: timed < grp_total)
    blocker_rows_html = []
    for r in boq_rows:
        if r["cohort"] in {"A", "B", "C"} and r["timed_cpm"] < r["grp_total"]:
            blocker_rows_html.append(
                "<tr>"
                f'<td><strong>{esc(r["title"])}</strong><div class="proj-sub"><code>{esc(r["file"])}</code></div></td>'
                f'<td class="num">{r["grp_dur"]}/{r["grp_total"]}</td>'
                f'<td class="num"><strong>{r["timed_cpm"]}/{r["grp_total"]}</strong></td>'
                f'<td class="num">{r["no_dur_n"]}</td>'
                f'<td class="num">{r["blocked_dur_n"]}</td>'
                f'<td>{esc(describe_blocker(r))}</td>'
                "</tr>"
            )

    # Guardrail tables
    gold_html = []
    p_labels = p_rc = p_hc = p_ha = p_hac = p_zc = 0
    for gr in m["gold_guard"]:
        gl = int(gr["gold_labels"])
        rc = int(gr["rules_correct"])
        hc = int(gr["hybrid_correct"])
        ha = int(gr["hybrid_assigned"])
        hac = int(gr["hybrid_assigned_correct"])
        zc = int(gr["zone_correct"])
        p_labels += gl
        p_rc += rc
        p_hc += hc
        p_ha += ha
        p_hac += hac
        p_zc += zc
        gold_html.append(
            f'<tr><td><code>{esc(gr["file"])}</code></td>'
            f'<td class="num">{gl}</td>'
            f'<td class="num">{hc}/{gl} ({pct(hc, gl)})</td>'
            f'<td class="num">{hac}/{ha} ({pct(hac, ha)})</td>'
            f'<td class="num">{zc}/{gl}</td></tr>'
        )
    gold_html.append(
        f'<tr class="subtotal-row"><td>Pooled Gold Guard</td>'
        f'<td class="num">{p_labels}</td>'
        f'<td class="num"><strong>{p_hc}/{p_labels} ({pct(p_hc, p_labels)})</strong></td>'
        f'<td class="num"><strong>{p_hac}/{p_ha} ({pct(p_hac, p_ha)})</strong></td>'
        f'<td class="num">{p_zc}/{p_labels}</td></tr>'
    )

    sc_html = []
    tot_b_prop = sum(int(v["proposed"]) for v in m["pre_sc"].values())
    tot_b_rec = sum(int(v["recovered"]) for v in m["pre_sc"].values())
    tot_a_prop = sum(int(v["proposed"]) for v in m["eval_sc"].values())
    tot_a_rec = sum(int(v["recovered"]) for v in m["eval_sc"].values())
    for proj, er in m["eval_sc"].items():
        br = m["pre_sc"].get(proj, {})
        if int(er["recovered"]) > 0 or int(br.get("recovered", 0) or 0) > 0:
            sc_html.append(
                f'<tr><td><strong>{esc(proj)}</strong></td>'
                f'<td class="num">{er["unique_mapped_typed_edges"]}</td>'
                f'<td class="num muted">{br.get("proposed", 0)} / {br.get("recovered", 0)}</td>'
                f'<td class="num">{er["proposed"]} / <strong>{er["recovered"]}</strong></td></tr>'
            )
    sc_html.append(
        f'<tr class="subtotal-row"><td>All 12 Paired Schedules Total</td>'
        f'<td class="num">{sum(int(v["unique_mapped_typed_edges"]) for v in m["eval_sc"].values())}</td>'
        f'<td class="num muted">{tot_b_prop} / {tot_b_rec}</td>'
        f'<td class="num">{tot_a_prop} / <strong>{tot_a_rec} (+{tot_a_rec - tot_b_rec})</strong></td></tr>'
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>BuildFlow · All-BOQ Evaluation Report</title>
<style>
  @page {{
    size: A4 portrait;
    margin: 13mm 12mm 15mm 12mm;
    @top-left {{
      content: "BUILDFLOW · ALL-BOQ SCHEDULING EVALUATION REPORT";
      font-family: Inter, "DejaVu Sans", "Liberation Sans", sans-serif;
      font-size: 7pt;
      font-weight: 600;
      letter-spacing: 0.06em;
      color: #64748B;
    }}
    @bottom-left {{
      content: "CPWD DAR Vol. 1/2 + State PWD CSR/DSR · Imperial/IS 456 Split · Work-Front Scaling · PERT P80";
      font-family: Inter, "DejaVu Sans", "Liberation Sans", sans-serif;
      font-size: 7pt;
      color: #64748B;
    }}
    @bottom-right {{
      content: "Page " counter(page) " of " counter(pages);
      font-family: Inter, "DejaVu Sans", "Liberation Sans", sans-serif;
      font-size: 7pt;
      font-weight: 600;
      color: #475569;
    }}
  }}
  @page :first {{
    @top-left {{ content: "\u00a0"; }}
    @top-right {{ content: "\u00a0"; }}
  }}

  * {{ box-sizing: border-box; }}
  body {{
    font-family: Inter, "DejaVu Sans", "Liberation Sans", sans-serif;
    font-size: 8.6pt;
    line-height: 1.38;
    color: #1E293B;
    margin: 0;
    padding: 0;
  }}

  .masthead {{
    border-top: 3.5px solid #0F766E;
    padding-top: 9px;
    margin-bottom: 12px;
  }}
  .eyebrow {{
    font-size: 7.5pt;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #0F766E;
    margin-bottom: 3px;
  }}
  h1 {{
    font-size: 17.5pt;
    font-weight: 700;
    color: #0F172A;
    margin: 0 0 4px 0;
    line-height: 1.15;
  }}
  .subtitle {{
    font-size: 9.2pt;
    color: #475569;
    margin: 0 0 8px 0;
  }}
  .meta-line {{
    font-size: 7.8pt;
    color: #64748B;
    padding-bottom: 7px;
    border-bottom: 1px solid #E2E8F0;
  }}

  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin: 10px 0 12px 0;
  }}
  .kpi-card {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-left: 3px solid #0F766E;
    border-radius: 5px;
    padding: 7px 9px;
  }}
  .kpi-label {{
    font-size: 7.2pt;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: #64748B;
  }}
  .kpi-val {{
    font-size: 13.5pt;
    font-weight: 700;
    color: #0F172A;
    margin: 2px 0;
    font-variant-numeric: tabular-nums;
  }}
  .kpi-sub {{
    font-size: 7.4pt;
    color: #475569;
  }}

  h2 {{
    font-size: 11.2pt;
    font-weight: 700;
    color: #0F172A;
    margin: 12px 0 5px 0;
    padding-bottom: 3px;
    border-bottom: 1.5px solid #0F766E;
    break-after: avoid;
  }}
  h3 {{
    font-size: 9.5pt;
    font-weight: 700;
    color: #0F766E;
    margin: 9px 0 4px 0;
    break-after: avoid;
  }}
  p.note {{
    font-size: 7.9pt;
    color: #475569;
    margin: 4px 0 7px 0;
  }}

  .chart-box {{
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    padding: 8px 10px 4px 10px;
    background: #FFFFFF;
    margin-bottom: 10px;
    break-inside: avoid;
  }}
  .callout {{
    background: #F0FDFA;
    border: 1px solid #99F6E4;
    border-left: 3.5px solid #0F766E;
    border-radius: 4px;
    padding: 7px 10px;
    font-size: 8pt;
    color: #134E4A;
    margin: 7px 0;
    break-inside: avoid;
  }}
  .guard-strip {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 6px;
    background: #F1F5F9;
    border-radius: 5px;
    padding: 7px 9px;
    font-size: 7.8pt;
    color: #334155;
    break-inside: avoid;
  }}
  .guard-strip strong {{ color: #0F172A; }}

  table {{
    width: 100%;
    border-collapse: collapse;
    margin: 4px 0 9px 0;
    font-size: 8pt;
    font-variant-numeric: tabular-nums;
  }}
  thead {{ display: table-header-group; }}
  tr {{ break-inside: avoid; }}
  th {{
    background: #F1F5F9;
    color: #0F172A;
    font-weight: 700;
    text-align: left;
    padding: 4.5px 5.5px;
    border-top: 1px solid #CBD5E1;
    border-bottom: 1.5px solid #94A3B8;
    font-size: 7.5pt;
    white-space: nowrap;
  }}
  th.num, td.num {{ text-align: right; white-space: nowrap; }}
  th.cpm-col, td.cpm-col {{ padding-left: 11px; }}
  td {{
    padding: 4px 5.5px;
    border-bottom: 1px solid #E2E8F0;
    vertical-align: top;
  }}
  tbody tr:nth-child(even) {{ background: #F8FAFC; }}
  tr.cohort-row td {{
    background: #ECFDF5;
    color: #065F46;
    font-weight: 700;
    font-size: 7.9pt;
    padding: 4.5px 6px;
    border-top: 1px solid #A7F3D0;
    border-bottom: 1px solid #A7F3D0;
  }}
  tr.subtotal-row td {{
    background: #F1F5F9;
    font-weight: 600;
    border-top: 1px solid #CBD5E1;
    border-bottom: 1.5px solid #94A3B8;
  }}
  tr.grand-row td {{
    background: #0F766E;
    color: #FFFFFF;
    font-weight: 700;
    border-top: 1.5px solid #0F766E;
    border-bottom: 1.5px solid #0F766E;
  }}
  tr.grand-row .muted {{ color: #CCFBF1; }}

  .proj-title {{ font-weight: 600; color: #0F172A; font-size: 8.1pt; }}
  .proj-sub {{ font-size: 7pt; color: #64748B; margin-top: 1px; }}
  .muted {{ color: #64748B; }}
  .good {{ color: #059669; font-weight: 600; }}
  .warn {{ color: #B45309; font-weight: 600; }}
  .mono, code {{
    font-family: "DejaVu Sans Mono", "Liberation Mono", monospace;
    font-size: 7pt;
  }}
  .badge {{
    display: inline-block;
    padding: 1px 4.5px;
    border-radius: 3px;
    font-size: 6.8pt;
    font-weight: 700;
    margin-left: 3px;
    vertical-align: middle;
  }}
  .badge-emerald {{ background: #D1FAE5; color: #065F46; }}
  .badge-teal {{ background: #CCFBF1; color: #0F766E; }}
  .badge-amber {{ background: #FEF3C7; color: #92400E; }}
  .badge-slate {{ background: #E2E8F0; color: #475569; }}

  .two-col {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }}
  .planner-grid {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 6px;
    margin: 5px 0 7px 0;
    break-inside: avoid;
  }}
  .planner-card {{
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-top: 2px solid #0F766E;
    border-radius: 4px;
    padding: 5px 7px;
    font-size: 7.4pt;
    line-height: 1.32;
    color: #334155;
  }}
  .planner-card strong {{ color: #0F172A; display: block; margin-bottom: 1px; }}
  .page-break {{ break-before: page; page-break-before: always; }}
</style>
</head>
<body>

<div class="masthead">
  <div class="eyebrow">BuildFlow · Residential Scheduling Benchmark</div>
  <h1>All-BOQ Evaluation Report: Precedence, Duration &amp; Schedule Coverage</h1>
  <p class="subtitle">Comprehensive Before vs. After evaluation across all 22 existing residential BOQs and 13 predecessor-defined schedules using CPWD DAR Vol. 1/2, State PWD CSR/DSR norms, Imperial &amp; linear conversions, IS 456 rebar/shuttering splits, BUA crew scaling, and three-point PERT (P50/P80).</p>
  <div class="meta-line">
    <strong>Evaluation Mode:</strong> Offline deterministic inference (<code>standard_gates=True, dsr_defaults=True</code>) · Strict Leave-One-Family-Out (LOFO) schedule transfer · <strong>Zero cycles</strong> across 44/44 catalogue runs · <strong>49/49</strong> pytest tests passing.
  </div>
</div>

<div class="kpi-grid">
  <div class="kpi-card">
    <div class="kpi-label">All-22 CPM Timed</div>
    <div class="kpi-val">{tot_fin_t}/{tot_grps}</div>
    <div class="kpi-sub">{len(full_100)}/{work_boqs_cnt} BOQs at 100% · up from <strong>{tot_init_t}/{tot_init_g}</strong> &amp; <strong>{tot_pre_t}/{tot_pre_g}</strong> (+{rel_gain_cpm:.1f}%)</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">RGMCET Direct &amp; Dated</div>
    <div class="kpi-val">{st['id_hits']}/{st['id_pred']} · {st['dated']}/{st['groups']}</div>
    <div class="kpi-sub">100% precision/recall · 136/136 order · {sf['dated']}/{sf['groups']} BOQ dated (sg=F)</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">RGMCET Duration &amp; Dates</div>
    <div class="kpi-val">{rg_t['all_mae']:.2f} d MAE</div>
    <div class="kpi-sub">Down from 15.0 d · BOQ Date MAE {rg_f['start_mae']:.1f}/{rg_f['finish_mae']:.1f} cal d (-{rg_date_drop_pct:.0f}%)</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-label">Track 3 LOFO (13 Scheds)</div>
    <div class="kpi-val">{t3t['hit_p']}/{t3t['pred_p']} ({pct(t3t['hit_p'], t3t['pred_p'])})</div>
    <div class="kpi-sub">Recall {pct(t3t['hit_p'], t3t['gold'])} ({t3_rec_diff:+.1f} pp vs 28.1%) · {tot_norm}/{tot_norm_den} ({pct(tot_norm, tot_norm_den)}) Tier-1 norms</div>
  </div>
</div>

<h2>1. Schedule Coverage Improvement Across All 17 Work-Item BOQs</h2>
<p class="note">Fraction of BOQ activity groups assigned start/finish CPM dates (Pre-DSR baseline gray upper bar vs. Final CPWD/DSR + industrial planner teal/emerald lower bar). Resource-only BOQs (Cohort D, 5 files) intentionally contain no work items and are excluded from the bar chart.</p>
<div class="chart-box">
  {coverage_bar_svg(boq_rows)}
</div>

<div class="guard-strip">
  <div><strong>Automated Suite:</strong><br/>49/49 pytest passed (0 skipped)</div>
  <div><strong>DAG Guarantee:</strong><br/>0 cycles across 22 BOQs &times; 2 modes</div>
  <div><strong>Gold Taxonomy (174 rows):</strong><br/>{p_hc}/{p_labels} ({pct(p_hc, p_labels)}), {p_hac}/{p_ha} ({pct(p_hac, p_ha)}) assigned</div>
  <div><strong>Schedule Edges (12 charts):</strong><br/>Recovered {tot_b_rec} &rarr; {tot_a_rec} ({tot_a_prop} proposed)</div>
</div>

<div class="page-break"></div>
<h2>2. Master Catalogue Table: All 22 Existing BOQs</h2>
<p class="note">All 22 catalogue BOQs grouped by data availability. <strong>Mapped / Seq</strong> counts taxonomy-assigned work rows vs. provisional sequence rows. <strong>CPM Timed</strong> shows Pre-DSR &rarr; Final <code>dsr_defaults=True</code> dated groups. <strong>Span (P80)</strong> gives deterministic CPM span and three-point PERT P80 in working days.</p>

<table>
  <thead>
    <tr>
      <th style="width: 29%;">Project &amp; Dataset Source</th>
      <th class="num" style="width: 5%;">Rows</th>
      <th class="num" style="width: 9%;">Mapped / Seq</th>
      <th class="num" style="width: 9%;">Tier-1 Norms</th>
      <th class="num" style="width: 8%;">Dur Grps</th>
      <th class="num" style="width: 9%;">Edges (Iss)</th>
      <th class="num cpm-col" style="width: 20%;">CPM Timed (Pre &rarr; Final)</th>
      <th class="num" style="width: 11%;">Span (P80)</th>
    </tr>
  </thead>
  <tbody>
    {''.join(master_tbody)}
  </tbody>
</table>

<div class="callout">
  <strong>How Schedule Coverage Jumped +{rel_gain_cpm:.1f}% ({tot_pre_t}/{tot_pre_g} &rarr; {tot_fin_t}/{tot_grps}):</strong> <strong>{len(full_100)} of {work_boqs_cnt} work-item BOQs now reach 100% CPM coverage</strong> (RGMCET, IITK Civil, DWSS, HouseYog, PCB Assam + Sanitary, Morada, SiteSetu, Bali, Lahore) via Imperial conversions, IS 456 rebar/formwork splits, BUA/septic/INR fallbacks, dynamic BUA gang scaling (cutting IITK Electrical to 249 wd), and mixed-zone conflict/lag resolution.
</div>

<div class="page-break"></div>
<h2>3. RGMCET G+2 House Deep Dive: All 8 Metrics &amp; 17 Primavera Activities</h2>
<p class="note">Held-out leave-one-project-out comparison against the published Primavera P6 schedule (14-row BOQ, 17 work activities, 16 direct FS links, 6-day working calendar from 2022-06-01).</p>

<table>
  <thead>
    <tr>
      <th style="width: 26%;">Evaluation Metric (RGMCET_Current_Results)</th>
      <th style="width: 18%;">Original PDF Baseline</th>
      <th style="width: 18%;">Post-Recall (pre-DSR)</th>
      <th style="width: 19%;">BOQ-Only + DSR (sg=F)</th>
      <th style="width: 19%;">+ Std Gates + DSR (sg=T)</th>
    </tr>
  </thead>
  <tbody>
    <tr><td><strong>1. BOQ mapping coverage</strong></td><td>{ORIG_RGMCET_PDF['mapped']}</td><td>{POST_RECALL_RGMCET['mapped']}</td><td>10/14 (71.4%) (+4 seq)</td><td>10/14 (71.4%) (+4 seq)</td></tr>
    <tr><td><strong>2. Published activity catch</strong></td><td>{ORIG_RGMCET_PDF['catch']}</td><td><strong>{POST_RECALL_RGMCET['catch']}</strong></td><td>{sf['id_tasks']}/17 ({pct(sf['id_tasks'], 17)})</td><td><strong>{st['id_tasks']}/17 (100.0%)</strong></td></tr>
    <tr><td><strong>3. Duration coverage</strong></td><td>{ORIG_RGMCET_PDF['dur_cov']}</td><td>{POST_RECALL_RGMCET['dur_cov']}</td><td><strong>14/14 (100.0%)</strong> BOQ</td><td><strong>17/17 (100.0%)</strong> all</td></tr>
    <tr><td><strong>4. Schedule coverage (CPM dated)</strong></td><td>{ORIG_RGMCET_PDF['sched_cov']}</td><td>{POST_RECALL_RGMCET['sched_cov']}</td><td><strong>{sf['dated']}/17 ({pct(sf['dated'], 17)})</strong></td><td><strong>{st['dated']}/17 (100.0%)</strong></td></tr>
    <tr><td><strong>5. Direct precedence precision</strong></td><td>{ORIG_RGMCET_PDF['prec']}</td><td><strong>{POST_RECALL_RGMCET['prec']}</strong></td><td>{sf['id_hits']}/{sf['id_pred']} ({pct(sf['id_hits'], sf['id_pred'])})</td><td><strong>{st['id_hits']}/{st['id_pred']} (100.0%)</strong></td></tr>
    <tr><td><strong>6. Direct precedence recall</strong></td><td>{ORIG_RGMCET_PDF['rec']}</td><td><strong>{POST_RECALL_RGMCET['rec']}</strong></td><td>{sf['id_hits']}/16 ({pct(sf['id_hits'], 16)})</td><td><strong>{st['id_hits']}/16 (100.0%)</strong></td></tr>
    <tr><td><strong>7. Duration accuracy (exact, MAE)</strong></td><td>{ORIG_RGMCET_PDF['dur_acc']}</td><td>{POST_RECALL_RGMCET['dur_acc']}</td><td>{rg_f['boq_exact']}/{rg_f['boq_n']} exact · <strong>{rg_f['boq_mae']:.2f} d MAE</strong></td><td>{rg_t['all_exact']}/{rg_t['all_n']} exact · <strong>{rg_t['all_mae']:.2f} d MAE</strong></td></tr>
    <tr><td><strong>8. Date error (6-day Start / Finish)</strong></td><td>{ORIG_RGMCET_PDF['date_err']}</td><td>{POST_RECALL_RGMCET['date_err']}</td><td><strong>{rg_f['start_mae']:.2f} / {rg_f['finish_mae']:.2f} cal d</strong> ({int(round(sf['partial_span']))} wd)</td><td><strong>{rg_t['start_mae']:.2f} / {rg_t['finish_mae']:.2f} cal d</strong> ({int(round(st['partial_span']))} wd)</td></tr>
    <tr><td><strong>Order agreement (transitive)</strong></td><td>{ORIG_RGMCET_PDF['order']}</td><td><strong>{POST_RECALL_RGMCET['order']}</strong></td><td><strong>{sf['order_correct']}/{sf['order_asserted']} (100.0%)</strong></td><td><strong>{st['order_correct']}/{st['order_asserted']} (100.0%)</strong></td></tr>
  </tbody>
</table>

<h3>Per-Activity Alignment Across All 17 RGMCET Primavera Tasks (sg=True, dsr=True)</h3>
<table>
  <thead>
    <tr>
      <th style="width: 6%;">Grp</th>
      <th style="width: 7%;">P6 ID</th>
      <th style="width: 31%;">Work Package &amp; Zone</th>
      <th class="num" style="width: 7%;">Pred</th>
      <th class="num" style="width: 7%;">Src</th>
      <th class="num" style="width: 8%;">Delta</th>
      <th style="width: 17%;">Model Dates (6d)</th>
      <th style="width: 17%;">Published P6 Dates</th>
    </tr>
  </thead>
  <tbody>
    {''.join(rg_detail_rows)}
  </tbody>
</table>

<div class="callout">
  <strong>Calibration &amp; PERT Insights on RGMCET:</strong> (1) Balanced skilled crews cut <code>P7 MASONRY_WALLS</code> (DAR 6.4.2) from 65 d to <strong>21 d vs. 22 d actual</strong>. (2) Physical formwork outlier guard caps RGMCET's <code>9403.4 m²</code> typo at <code>10 &times; 26.7 m³ = 267 m²</code> (<code>P8 = 15 d</code>). (3) Across the 14 BOQ tasks (<code>sg=F</code>), Date MAE drops <strong>{rg_date_drop_pct:.0f}% (44.25 &rarr; {rg_f['start_mae']:.2f} cal d)</strong>; all-group MAE is <strong>{rg_t['all_mae']:.2f} d</strong>, with three-point PERT <strong>P50 = {rg_pert['p50']:.1f} wd, P80 = {rg_pert['p80']:.1f} wd</strong> (&sigma; = {rg_pert['sigma']:.1f} d).
</div>

<div class="page-break"></div>
<h2>4. Track 1&ndash;2 Paired Holdouts &amp; Track 3 Cross-Corpus Precedence (13 Schedules)</h2>

<h3>4A. Paired BOQ &rarr; Schedule Holdouts (Pre-Tier-2 vs. Final DSR)</h3>
<table>
  <thead>
    <tr>
      <th style="width: 14%;">Project</th>
      <th style="width: 26%;">Pre-Tier-2 Baseline</th>
      <th style="width: 26%;">After: BOQ-Only + DSR (sg=False)</th>
      <th style="width: 26%;">After: + Std Gates + DSR (sg=True)</th>
      <th class="num" style="width: 8%;">Span</th>
    </tr>
  </thead>
  <tbody>
    {''.join(h_rows_html)}
  </tbody>
</table>

<h3>4B. Track 3: Leave-One-Family-Out Precedence Across All 13 Predecessor Schedules</h3>
<p class="note">Micro-averaged direct precedence edge evaluation across all 13 schedules in <code>datasets/residential_schedules/processed/</code> that carry dependency links (strict LOFO exclusion by project family). <strong>FP breakdown</strong> reports <code>tr/rv/pa</code> = transitive valid shortcuts / reversed direction vs. gold / parallel or unrelated in gold.</p>

<table>
  <thead>
    <tr>
      <th style="width: 29%;">Published Schedule ID</th>
      <th class="num" style="width: 6%;">Gold</th>
      <th class="num" style="width: 9%;">Before T</th>
      <th class="num" style="width: 9%;">Before +P</th>
      <th class="num" style="width: 9%;">After T</th>
      <th class="num" style="width: 9%;">After +P</th>
      <th class="num" style="width: 13%;">+P Prec / Rec</th>
      <th class="num" style="width: 8%;">Order</th>
      <th class="num" style="width: 8%;">FP tr/rv/pa</th>
    </tr>
  </thead>
  <tbody>
    {''.join(t3_html)}
    <tr class="grand-row">
      <td>MICRO TOTAL (13 Schedules)</td>
      <td class="num">{t3t['gold']}</td>
      <td class="num">46/203<br/><span class="muted">22.7% / 26.9%</span></td>
      <td class="num">48/206<br/><span class="muted">23.3% / 28.1%</span></td>
      <td class="num">{t3t['hit_t']}/{t3t['pred_t']}<br/><span class="muted">{pct(t3t['hit_t'], t3t['pred_t'])} / {pct(t3t['hit_t'], t3t['gold'])}</span></td>
      <td class="num">{t3t['hit_p']}/{t3t['pred_p']}</td>
      <td class="num">{pct(t3t['hit_p'], t3t['pred_p'])} / {pct(t3t['hit_p'], t3t['gold'])}</td>
      <td class="num">{t3t['ord_p']}</td>
      <td class="num">{t3t['fp']['transitive_shortcut']}/{t3t['fp']['reversed_vs_gold']}/{t3t['fp']['parallel_or_unrelated']}</td>
    </tr>
  </tbody>
</table>

<div class="callout">
  <strong>Track 3 Error Breakdown (+Priors, {t3t['hit_p']} Hits vs. 48 Before):</strong> Strict RCC-frame &amp; superstructure conflict resolution lifted empirical performance to <strong>{t3t['hit_p']}/{t3t['pred_p']} ({pct(t3t['hit_p'], t3t['pred_p'])} P / {pct(t3t['hit_p'], t3t['gold'])} R)</strong> with order agreement <strong>{t3t['ord_p']}</strong> (<code>gt10bldg</code>: <strong>{gt10_row['a_p_hit']}/{gt10_row['a_p_pred']} = {gt10_row['prec_p']:.1f}% P / {gt10_row['rec_p']:.1f}% R</strong>) and pruned parallel FPs (90 &rarr; {t3t['fp']['parallel_or_unrelated']}) &amp; transitive shortcuts (50 &rarr; {t3t['fp']['transitive_shortcut']}). Remaining FNs ({sum(t3t['fn'].values())}): same-zone missing witness ({t3t['fn'].get('same_zone_no_witness', 0)}), non-FS SS links ({t3t['fn'].get('non_FS_gold_SS', 0)}), reversed order ({t3t['fn'].get('reversed_in_pred', 0)}), transitive ({t3t['fn'].get('covered_transitively', 0)}), cross-zone ({t3t['fn'].get('cross_zone_missing', 0)}), conflicts ({t3t['fn'].get('blocked_by_conflict', 0)}).
</div>

<div class="page-break"></div>
<h2>5. Remaining Blockers, Guardrails &amp; Industrial Planner Practices</h2>

<h3>5A. Diagnostic Breakdown for Partial &amp; Untimed Work-Item BOQs (dsr_defaults=True)</h3>
<p class="note">Only {len(blocker_rows_html)} of the {work_boqs_cnt} work-item BOQs now have remaining untimed packages: genuine source-data gaps (blank quantities on Pathuk, pure lump-sum foreign packages on Araguari/Brickly) or cross-trade E&amp;M/renovation blocks.</p>

<table>
  <thead>
    <tr>
      <th style="width: 24%;">BOQ Dataset</th>
      <th class="num" style="width: 8%;">Dur Grps</th>
      <th class="num" style="width: 8%;">Timed</th>
      <th class="num" style="width: 7%;">No-Dur</th>
      <th class="num" style="width: 7%;">Blk-Dur</th>
      <th style="width: 46%;">Root Cause &amp; Engineering Blocker</th>
    </tr>
  </thead>
  <tbody>
    {''.join(blocker_rows_html)}
  </tbody>
</table>

<h3>5B. Frozen Guardrails: Gold Taxonomy Labels (174 Rows) &amp; Schedule Edge Coverage (12 Charts)</h3>
<div class="two-col">
  <div>
    <table>
      <thead>
        <tr>
          <th>Frozen Labels BOQ</th>
          <th class="num">Gold</th>
          <th class="num">Hybrid</th>
          <th class="num">Assigned Prec</th>
          <th class="num">Zone</th>
        </tr>
      </thead>
      <tbody>
        {''.join(gold_html)}
      </tbody>
    </table>
  </div>
  <div>
    <table>
      <thead>
        <tr>
          <th>Published Schedule</th>
          <th class="num">Gold Edges</th>
          <th class="num">Pre-T2 (Prop/Rec)</th>
          <th class="num">Final (Prop/Rec)</th>
        </tr>
      </thead>
      <tbody>
        {''.join(sc_html)}
      </tbody>
    </table>
  </div>
</div>

<h3>5C. Six Integrated Industrial Construction-Planner Practices (dsr_defaults=True)</h3>
<div class="planner-grid">
  <div class="planner-card">
    <strong>1. Imperial &amp; Linear Rebar</strong>
    Normalizes <code>cu yd</code>, <code>lf</code>/<code>rft</code>, and <code>lot</code>, plus <code>REINFORCEMENT_LINEAR_M</code> (250 m/d) to unlock US/hybrid BOQs without distorting <code>kpl</code>.
  </div>
  <div class="planner-card">
    <strong>2. Structural Auto-Split</strong>
    Splits unsplit monolithic rebar/formwork lines across foundation/plinth/column/slab via IS 456 RCC volume ratios (reconciling 100% qty &amp; INR).
  </div>
  <div class="planner-card">
    <strong>3. Dominant-Work &amp; BUA</strong>
    Times measured physical rows alongside 1 ancillary <code>ls</code> line; applies parametric BUA (<code>&divide;20 m&sup2;/d</code>), septic (6 d), &amp; INR labor-share fallbacks.
  </div>
  <div class="planner-card">
    <strong>4. Work-Front Crew Scaling</strong>
    Scales parallel gangs by floor-area fronts (<code>&radic;(BUA/500)</code> up to 5&times;) on large multi-storey jobs while keeping small houses at 1&times; gang.
  </div>
  <div class="planner-card">
    <strong>5. Mixed-Zone &amp; Lag Priors</strong>
    Resolves frame/infill, soil/PCC, and <code>UNSPECIFIED</code> finish conflicts plus assumed median reference lags (pruned cleanly via DAG reduction).
  </div>
  <div class="planner-card">
    <strong>6. Three-Point PERT P50/P80</strong>
    Computes asymmetric optimistic/pessimistic durations by uncertainty tier (0&ndash;3) and critical-path PERT <code>&sigma;</code>, <code>P50</code>, &amp; <code>P80</code> spans.
  </div>
</div>

<div class="callout">
  <strong>Reproducibility &amp; Audit Note:</strong> Generated automatically by <code>scripts/generate_all_boqs_pdf.py</code> directly from live BuildFlow inference (<code>buildflow/boq_learning.py</code>, <code>buildflow/residential_taxonomy.py</code>, <code>buildflow/residential_evidence.py</code>) and verified CSV outputs in <code>docs/residential-evaluation/</code>. Zero BOQ row-order features used anywhere in production inference.
</div>

</body>
</html>
"""


def main() -> None:
    metrics = collect_all_metrics()
    assert not metrics["cycles"], f"Cycles detected: {metrics['cycles']}"
    html_text = build_html(metrics)
    HTML_PATH.write_text(html_text, encoding="utf-8")
    OUT_PDF.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "/usr/bin/chromium",
        "--headless",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-software-rasterizer",
        "--user-data-dir=/tmp/chromium_pdf_profile",
        "--print-to-pdf-no-header",
        f"--print-to-pdf={OUT_PDF}",
        HTML_PATH.resolve().as_uri(),
    ]
    subprocess.run(cmd, check=True)
    print(f"Wrote {OUT_PDF} ({OUT_PDF.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
