# BOQ activity handoff

## Mid-semester scope

Select `STP`, `MEP` or `RWH`; upload `.csv`, `.xlsx` or `.xlsm`; review extracted rows; export item-level activities for the scheduling teammate. One BOQ item becomes one record, including cost-only and zero-quantity items. A `schedulable: false` record remains in the inventory but must not receive a physical duration.

The compact scheduler JSON is the integration boundary between reviewed BOQ preprocessing and the STP, MEP and RWH scheduling/cash-flow pipeline. Both halves run in the same application: the handoff creates the execution contract, then the pipeline selects a project library, attaches productivity, computes durations and CPM, assigns calendar dates, and allocates priced work into monthly cash flow. The older aggregate planning workbench remains available at `/workbench`. Chat normalization and external AI fallback require `BUILDFLOW_RESEARCH_MODE=1` and are outside this main workflow.

## Contract

`schema_version` is `buildflow.activity-handoff.v1`. The document records `rule_version`, `project_type`, SHA-256 of the uploaded source, `status`, `issues`, reviewer `decisions`, and `activities`. Each activity has:

| Field | Meaning |
|---|---|
| `activity_id`, `boq_item_id` | Stable ID for this exact source and the source's item number; blank item numbers use sheet/row. |
| `original_description`, `normalized_description` | Original leaf text and heading plus leaf text. |
| `activity_class`, `location` | Local rule result, reviewable before export. |
| `quantity`, `unit`, `rate`, `amount` | Canonical unit and numeric values; missing price fields are `null`, never zero. |
| `predecessors` | Activity IDs generated from project-specific, item-level rules. The graph is checked for missing references and cycles. |
| `schedulable`, `exclusion_reason` | `false` for cost-only, explicit zero-quantity or `R/O` rows. `R/O` is retained as `RATE_ONLY` instead of receiving an invented quantity. |
| `source`, `source_values` | Filename, sheet, row and cell references, plus original source values or unresolved formulas. |

The CSV repeats document metadata on each row. Its `predecessors`, `source` and `source_values` cells contain JSON arrays or objects.

Units use a common vocabulary such as `m3`, `m2`, `m`, `kg`, `t`, `no`, `set`, `ls`, `day` and `h`. An absent amount is derived when quantity and rate are known. An uncached Excel formula is also derived when it is exactly the same-row quantity multiplied by rate; more complex formulas remain review blockers. Source amount conflicts, unsupported class/unit pairs, uncertain classes or locations, unresolved duplicate item numbers, and other uncached formulas keep the document in `needs_review` state. A reviewer may correct effective fields; the source evidence stays in the export.

Comparative statements with a second header row select the Rate/Amount pair labelled CPWD/DSR/DAR; otherwise the rightmost pair is used. Read-only Excel sheets without dimension metadata are measured before row limits are checked. Section letters scope repeated item numbers (for example `A-1a`, `B-1a`). Parent descriptions and continuation lines are attached to their measured leaf item rather than becoming separate activities. Check the selected price columns and section scope during review when a workbook has a different layout. The RWH rules include recharge filter media, borewell completion measured by length, volume or hours, vent pipe, and tank accessories.

`midsem-rules.v6` accepts qualified quantity headers such as `Qty (x2 tanks)`, CPWD benchmark headers such as `CPWD rate (Rs)`, and same-row `Rate (Rs)` / `Amount (Rs)` headers. It scopes `Part A`/`Part B` and lettered sections, keeps nested parent descriptions, and disambiguates repeated child numbers by source scope. It excludes summary rows and retains `R/O` leaves as auditable non-scheduled records. Extra `Days` and `Crew` columns are ignored. Quantities already marked `x2` are read as given; BuildFlow does not multiply them again.

The dependency rules encode typical order within each supported typology. MEP sewer, storm, pressure and internal-drainage tracks remain separate; trench excavation and extra depth precede bedding and pipe installation, pipe work precedes haunching/manholes, and the tracks converge at a generated three-day testing milestone. STP follows excavation, PCC, formwork/reinforcement, RCC, a generated seven-day curing hold, waterproofing/finishes and a generated seven-day testing milestone. RWH footing RCC (`FOUNDATION`) precedes wall/slab RCC (`TANK`), and borewell completion follows drilling. Generated activities carry `generated_by_rule` and `fixed_days`, so planners can see and override the assumptions. A BOQ row covering several physical stages remains one handoff activity.

## Use

Browser: `GET /`, then choose project type, upload, edit if necessary, and click **Recheck changes**. For any ready STP, MEP or RWH handoff, **Continue to schedule & cash flow** transfers the compact contract to `/schedule`, where the start date, workweek and cash-flow settings can be changed. The Gantt, monthly allocation, S-curve, cash-flow charts and activity table are recalculated together. The page re-sends the original file and source hash on recheck; changed source bytes require a fresh review.

CLI:

```bash
python3 -m buildflow.cli handoff data/samples/mep_boq.csv --project-type MEP --output mep_activities.json
python3 -m buildflow.cli handoff data/samples/mep_boq.csv --project-type MEP --output mep_activities.csv
python3 -m buildflow.cli handoff /path/to/rwh.xlsx --project-type RWH --teammate-format --output rwh_teammate.json
python3 -m buildflow.cli schedule-handoff rwh_activities.json --start 2026-09-28 --workweek-days 6 --output rwh_schedule.json
python3 -m buildflow.cli handoff /path/to/stp.xlsx --project-type STP --output stp_activities.json
python3 -m buildflow.cli schedule-handoff stp_activities.json --start 2026-09-28 --output stp_schedule.json
```

For reviewed CLI input, pass `--decisions decisions.json`, containing an array of objects with `activity_id`, `reviewer`, and one or more effective fields (`activity_class`, `location`, `normalized_description`, `quantity`, `unit`, `rate`, `amount`, `predecessors`). A predecessor edit is a JSON array of activity IDs. Missing IDs and cycles are rejected. A handoff with blockers exits without writing an output and lists issues on stderr.

`schedule-handoff` consumes a primary reviewed STP, MEP or RWH JSON from `handoff`, translates it to the compact class vocabulary, selects the matching productivity library, and runs the pipeline. The output contains productivity evidence, duration basis, CPM offsets and float, dates, activity costs, monthly allocation, S-curve and cash-flow rows. Audit linkage is retained under `_handoff`. Optional `--overrides overrides.json` accepts `defaults`, `by_class` and `by_activity` gang/fixed-day settings; `--cashflow` accepts retention, payment lag, mobilisation advance and indirect percentages.

HTTP endpoints use multipart form fields `project_type`, `file`, optional JSON array `decisions`, and optional `source_sha256`: `POST /api/handoff/preview` returns a draft or ready document; `POST /api/handoff/export.json` and `/api/handoff/export.csv` return attachments only when ready. `POST /api/handoff/schedule` takes the same fields plus `start_date`, `workweek_days`, and optional JSON objects `overrides` and `cashflow`; it runs the compact project contract through the combined pipeline and returns chart-ready schedule/cash-flow JSON.

For a ready handoff, `POST /api/handoff/export.teammate.json` or **Download scheduler input JSON** produces the execution contract: project name, project type, `A01`-style IDs, activity classes, descriptions, quantities, scheduler units, source rates, predecessor IDs and rule-generated milestones. It omits the primary file's detailed audit metadata, which remains available in the primary JSON. Unsupported detailed RWH classes still block rather than being guessed.

Against the DSR 2021 pilot workbook, the compact export matches the reference on all 18 activity IDs, classes, quantities, units and predecessor lists. Rates intentionally follow the uploaded source rather than the reference file's DAR 2023 values. `A11`, `A16`, `A17` and `A18` have `rate: null` in the DSR export. The partner can still schedule those activities if duration logic depends on class and quantity, but complete cash flow requires reviewed numeric rates for all four.

The teammate export also blocks when the source wording cannot support a required detailed class. For example, `Excavation - all kinds of soil` supports the generic `EXCAVATION` class, but does not establish `EXCAVATION_MECHANICAL`. The primary JSON can still be ready; use the original description or a reviewed mapping before claiming the more specific class.

## Presentation checks

Use one original BOQ per typology. Show the source row inventory, a parent-heading description, an uncertain or incomplete row and its review path, the dependency graph references, a cost-only row where present, and the downloadable handoff. Compare the exported rows with the original BOQ and have the scheduling teammate parse the JSON before freezing the contract. Demonstration CSVs under `data/samples/` are synthetic and are not validation ground truth.
