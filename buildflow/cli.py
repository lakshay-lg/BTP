from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .agent import ProjectAgent
from .exporter import export_xlsx
from .handoff import build_handoff, handoff_csv, scheduler_handoff
from .ingestion import read_boq
from .models import ProjectConfig
from .pipeline import run_pipeline


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "schedule-handoff":
        schedule_handoff_main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "handoff":
        handoff_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(prog="buildflow", description="Auditable BOQ-to-schedule/cash-flow prototype")
    parser.add_argument("boq", help="Path to .csv or .xlsx BOQ")
    parser.add_argument("--name", default="BOQ analysis")
    parser.add_argument("--typology", choices=["auto", "building", "stp_tank", "linear_mep", "rwh"], default="auto")
    parser.add_argument("--start", default="2026-04-25")
    parser.add_argument("--contract-days", type=int)
    parser.add_argument("--structures", type=int, default=1)
    parser.add_argument("--classifier", choices=["rules", "retrieval", "hybrid"], default="hybrid")
    parser.add_argument("--llm", action="store_true", help="Opt in to sending ambiguous descriptions to the Groq API (needs GROQ_API_KEY)")
    parser.add_argument("--llm-model", help="Groq model id (default: $BUILDFLOW_LLM_MODEL or openai/gpt-oss-120b)")
    parser.add_argument("--output", default="buildflow_analysis.xlsx")
    parser.add_argument("--json", action="store_true", help="Also print result JSON")
    args = parser.parse_args()
    if args.llm and os.getenv("BUILDFLOW_RESEARCH_MODE", "").lower() not in {"1", "true", "yes", "on"}:
        parser.error("External AI requires BUILDFLOW_RESEARCH_MODE=1")
    config = ProjectConfig(
        name=args.name,
        typology=args.typology,
        start_date=args.start,
        contract_duration_days=args.contract_days,
        structure_count=args.structures,
        classifier_mode=args.classifier,
        use_llm_fallback=args.llm,
        **({"llm_model": args.llm_model} if args.llm_model else {}),
    )
    result = ProjectAgent().run(read_boq(args.boq), config)
    Path(args.output).write_bytes(export_xlsx(result))
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    print(f"Created {args.output}: {result.metrics['item_count']} BOQ rows, {result.metrics['duration_working_days']} working days")


def handoff_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="buildflow handoff", description="Export item-level activities for CPM handoff")
    parser.add_argument("boq", help="Original .csv, .xlsx or .xlsm BOQ")
    parser.add_argument("--project-type", choices=["STP", "MEP", "RWH"], required=True)
    parser.add_argument("--decisions", help="JSON array of reviewed item decisions")
    parser.add_argument("--teammate-format", action="store_true", help="Export activities in the compact scheduler JSON shape")
    parser.add_argument("--output", default="activities.json", help="Output .json or .csv path")
    args = parser.parse_args(argv)
    source = Path(args.boq)
    decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8")) if args.decisions else []
    result = build_handoff(source.read_bytes(), source.name, args.project_type, decisions=decisions)
    if result["status"] != "ready":
        for issue in result["issues"]:
            print(f"{issue['activity_id']}: {issue['code']}: {issue['message']}", file=sys.stderr)
        parser.exit(2, "Resolve review issues before exporting\n")
    output = Path(args.output)
    if output.suffix.lower() == ".json":
        try:
            payload = scheduler_handoff(result) if args.teammate_format else result
        except ValueError as exc:
            parser.error(str(exc))
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif output.suffix.lower() == ".csv":
        if args.teammate_format:
            parser.error("Teammate format requires a .json output")
        output.write_text(handoff_csv(result), encoding="utf-8-sig")
    else:
        parser.error("Output must end in .json or .csv")
    print(f"Created {output}: {len(result['activities'])} BOQ item activities")


def schedule_handoff_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="buildflow schedule-handoff",
                                     description="Run scheduling and cash flow from a reviewed STP, MEP or RWH handoff JSON")
    parser.add_argument("handoff", help="Primary activities.json from the handoff workflow")
    parser.add_argument("--start", required=True, help="Project start date, YYYY-MM-DD")
    parser.add_argument("--workweek-days", type=int, default=6)
    parser.add_argument("--overrides", help="Partner pipeline gang/fixed-day override JSON")
    parser.add_argument("--cashflow", help="Cash-flow settings JSON object")
    parser.add_argument("--output", default="schedule.json")
    args = parser.parse_args(argv)
    try:
        document = json.loads(Path(args.handoff).read_text(encoding="utf-8-sig"))
        compact = scheduler_handoff(document)
        overrides = (json.loads(Path(args.overrides).read_text(encoding="utf-8"))
                     if args.overrides else {})
        cashflow = json.loads(args.cashflow) if args.cashflow else None
        result, reports = run_pipeline(compact, args.start, overrides=overrides,
                                       workweek_days=args.workweek_days, cashflow=cashflow)
        result["_reports"] = reports
        result["_handoff"] = {key: document.get(key) for key in (
            "schema_version", "rule_version", "source_sha256", "decisions")}
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Created {args.output}: {result['project_duration_days']} working days, finish {result['project_end_date']}")


if __name__ == "__main__":
    main()
