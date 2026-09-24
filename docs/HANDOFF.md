# BOQ activity handoff

## Mid-semester scope

Select `STP`, `MEP` or `RWH`; upload `.csv`, `.xlsx` or `.xlsm`; review extracted rows; export item-level activities for the scheduling teammate. One BOQ item becomes one record, including cost-only and zero-quantity items. A `schedulable: false` record remains in the inventory but must not receive a physical duration.

The compact partner JSON is the integration boundary between reviewed BOQ preprocessing and the RWH scheduling/cash-flow pipeline. Both halves now run in the same application: the handoff creates the execution contract, then the pipeline attaches productivity, computes durations and CPM, assigns calendar dates, and allocates priced work into monthly cash flow. The older aggregate planning workbench remains available at `/workbench`. Chat normalization and external AI fallback require `BUILDFLOW_RESEARCH_MODE=1` and are outside this main workflow.

## Contract

`schema_version` is `buildflow.activity-handoff.v1`. The document records `rule_version`, `project_type`, SHA-256 of the uploaded source, `status`, `issues`, reviewer `decisions`, and `activities`. Each activity has:

| Field | Meaning |
|---|---|
| `activity_id`, `boq_item_id` | Stable ID for this exact source and the source's item number; blank item numbers use sheet/row. |
| `original_description`, `normalized_description` | Original leaf text and heading plus leaf text. |
| `activity_class`, `location` | Local rule result, reviewable before export. |
| `quantity`, `unit`, `rate`, `amount` | Canonical unit and numeric values; missing price fields are `null`, never zero. |
| `predecessors` | Activity IDs generated from project-specific, item-level rules. The graph is checked for missing references and cycles. |
| `schedulable` | `false` for cost-only or explicit zero-quantity rows. |
| `source`, `source_values` | Filename, sheet, row and cell references, plus original source values or unresolved formulas. |

The CSV repeats document metadata on each row. Its `predecessors`, `source` and `source_values` cells contain JSON arrays or objects.

Units use a common vocabulary such as `m3`, `m2`, `m`, `kg`, `t`, `no`, `set`, `ls`, `day` and `h`. An amount absent from the source is derived only when both quantity and rate are present and no unresolved amount formula exists. Source amount conflicts, unsupported class/unit pairs, uncertain classes or locations, duplicate item numbers on the same sheet, and uncached formulas keep the document in `needs_review` state. A reviewer may correct effective fields; the source evidence stays in the export.

Comparative statements with a second header row select the Rate/Amount pair labelled CPWD/DSR/DAR; otherwise the rightmost pair is used. Read-only Excel sheets without dimension metadata are measured before row limits are checked. Section letters scope repeated item numbers (for example `A-1a`, `B-1a`). Parent descriptions and continuation lines are attached to their measured leaf item rather than becoming separate activities. Check the selected price columns and section scope during review when a workbook has a different layout. The RWH rules include recharge filter media, borewell completion measured by length, volume or hours, vent pipe, and tank accessories.

`midsem-rules.v5` also accepts qualified quantity headers such as `Qty (x2 tanks)` and same-row `Rate (Rs)` / `Amount (Rs)` headers. It excludes a summary row labelled `TOTAL` from activity and amount sums and recognizes shortened RWH screen-pipe, bore-packing, and excavated-earth filling descriptions. Extra `Days` and `Crew` columns in an uploaded workbook are ignored by this item-level handoff. Quantities already marked `x2` are read as given; BuildFlow does not multiply them again. A workbook-level note about scope or price assumptions still needs human review.

The dependency rules encode typical order within each supported typology. MEP sewer, storm and pressure tracks are independent until reinstatement. RWH footing RCC (`FOUNDATION`) precedes wall/slab RCC (`TANK`); borewell completion follows drilling. Under the `midsem-rules.v4` RWH seed rule, a BOQ section explicitly saying the borewells are "in each Tank" makes drilling follow tank PCC and vent-pipe installation follow wall/slab RCC. Other RWH borewell descriptions retain the independent drilling branch. These two seed links are planning assumptions that a reviewer can override; further BOQs and method statements should refine them. STP civil work, plant-room finishes and equipment use separate branches. A BOQ row covering several physical stages remains one handoff activity; the scheduling teammate must decide whether a more detailed activity split is needed.

## Use

Browser: `GET /`, then choose project type, upload, edit if necessary, and click **Recheck changes**. For a ready RWH handoff, **Continue to schedule & cash flow** transfers the compact contract to `/schedule`, where the start date, workweek and cash-flow settings can be changed. The Gantt, monthly allocation, S-curve, cash-flow charts and activity table are recalculated together. The page re-sends the original file and source hash on recheck; changed source bytes require a fresh review.

CLI:

```bash
python3 -m buildflow.cli handoff data/samples/mep_boq.csv --project-type MEP --output mep_activities.json
python3 -m buildflow.cli handoff data/samples/mep_boq.csv --project-type MEP --output mep_activities.csv
python3 -m buildflow.cli handoff /path/to/rwh.xlsx --project-type RWH --teammate-format --output rwh_teammate.json
python3 -m buildflow.cli schedule-handoff rwh_activities.json --start 2026-09-28 --workweek-days 6 --output rwh_schedule.json
```

For reviewed CLI input, pass `--decisions decisions.json`, containing an array of objects with `activity_id`, `reviewer`, and one or more effective fields (`activity_class`, `location`, `normalized_description`, `quantity`, `unit`, `rate`, `amount`, `predecessors`). A predecessor edit is a JSON array of activity IDs. Missing IDs and cycles are rejected. A handoff with blockers exits without writing an output and lists issues on stderr.

`schedule-handoff` consumes the **primary reviewed RWH JSON** from `handoff`, translates it to the compact class vocabulary, and runs the partner pipeline. The output contains productivity evidence, duration basis, CPM offsets and float, dates, activity costs, monthly allocation, S-curve and cash-flow rows. Audit linkage is retained under `_handoff`. Optional `--overrides overrides.json` accepts the partner pipeline's `defaults`, `by_class` and `by_activity` gang/fixed-day settings; `--cashflow` accepts a JSON object with retention, payment lag, mobilisation advance and indirect percentages.

HTTP endpoints use multipart form fields `project_type`, `file`, optional JSON array `decisions`, and optional `source_sha256`: `POST /api/handoff/preview` returns a draft or ready document; `POST /api/handoff/export.json` and `/api/handoff/export.csv` return attachments only when ready. `POST /api/handoff/schedule` takes the same fields plus `start_date`, `workweek_days`, and optional JSON objects `overrides` and `cashflow`; it runs the compact RWH contract through the combined partner pipeline and returns chart-ready schedule/cash-flow JSON.

For a ready RWH handoff, `POST /api/handoff/export.teammate.json` or the browser's **Download scheduler input JSON** button translates to the execution contract used by `/home/lakshay/Downloads/rwh_activities.json`: project name, `RAIN_WATER_HARVESTING`, `A01`-style IDs, detailed activity classes, descriptions, quantities, partner units, source rates and predecessor IDs. This compact file is the input to the scheduling and cash-flow half. It omits the primary file's audit metadata, which remains available in the primary JSON. Unsupported RWH activity classes block this export.

Against the DSR 2021 pilot workbook, the compact export matches the reference on all 18 activity IDs, classes, quantities, units and predecessor lists. Rates intentionally follow the uploaded source rather than the reference file's DAR 2023 values. `A11`, `A16`, `A17` and `A18` have `rate: null` in the DSR export. The partner can still schedule those activities if duration logic depends on class and quantity, but complete cash flow requires reviewed numeric rates for all four.

The teammate export also blocks when the source wording cannot support a required detailed class. For example, `Excavation - all kinds of soil` supports the generic `EXCAVATION` class, but does not establish `EXCAVATION_MECHANICAL`. The primary JSON can still be ready; use the original description or a reviewed mapping before claiming the more specific class.

## Presentation checks

Use one original BOQ per typology. Show the source row inventory, a parent-heading description, an uncertain or incomplete row and its review path, the dependency graph references, a cost-only row where present, and the downloadable handoff. Compare the exported rows with the original BOQ and have the scheduling teammate parse the JSON before freezing the contract. Demonstration CSVs under `data/samples/` are synthetic and are not validation ground truth.
