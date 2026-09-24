# BuildFlow implementation record

This is the presentation record for the BOQ-to-activity handoff. **Implemented** means the behavior exists in this repository. **Planned** means it is a next step, not a feature claim. The main workflow runs locally with deterministic rules; the older AI reader remains an optional research comparison.

## Why the approach changed

The mid-semester objective is to turn an original bill of quantities (BOQ) into a consistent, traceable activity input for duration calculation and CPM. The user chooses STP, linear MEP, or rainwater harvesting (RWH), uploads the BOQ, reviews uncertain values, and exports activities. A direct AI prompt may suggest a schedule, but it does not by itself provide repeatable extraction, source-cell evidence, validated predecessor references, or a record of human corrections. These are the parts implemented manually here.

## Implemented in the main handoff

| Work | Manual design and implementation | Evidence in repository |
|---|---|---|
| Source extraction | Read CSV/XLSX/XLSM, find item/description/quantity headers, preserve sheet/row/cell coordinates and raw source values, combine parent descriptions with priced leaf rows, and retain missing-price items. Handle Excel sheets whose dimensions are absent. | `buildflow/handoff.py`, `tests/test_handoff.py` |
| Comparative statements | Find Rate/Amount pairs on a second header row and choose the pair labelled CPWD/DSR/DAR rather than a bidder pair. Scope repeated item numbers by section (`A-1a`, `B-1a`). Ignore section titles, totals, and pricing notes as activities. | `buildflow/handoff.py`, comparative-statement tests |
| Normalization | Convert common BOQ units to `m3`, `m2`, `m`, `kg`, `no`, `h`, etc.; parse quantities and prices; keep absent prices as `null`; derive an absent amount only when quantity and rate are known. | `buildflow/handoff.py` |
| Activity mapping | Apply explicit action and project rules for excavation, PCC, reinforcement, formwork, RCC, backfill, filter media, borewell drilling/completion, vent pipe, manhole, and foot-rest accessory work. Uncertain classes remain review issues. | `buildflow/handoff.py`, typology tests |
| Dependencies | Generate project-specific predecessor IDs, validate that they exist and form no cycle, and allow named reviewer overrides. MEP network tracks remain separate; RWH tank and borewell work use separate branches. | `buildflow/handoff.py`, dependency tests |
| Human review | Block export on unresolved issues; record reviewer edits and reasons while retaining original source values and the uploaded file hash. | `buildflow/handoff.py`, `static/handoff.js`, `templates/handoff.html` |
| Delivery | Browser preview/recheck and JSON/CSV download; equivalent CLI handoff. The primary JSON includes source evidence, rule version, and review decisions. | `buildflow/web.py`, `buildflow/cli.py`, `docs/HANDOFF.md` |
| Partner JSON adapter | Translate the audited handoff into the compact contract used by the partner's RWH scheduling and cash-flow model: `RAIN_WATER_HARVESTING`, `A01` IDs, detailed classes, quantity, partner units, rate and predecessor IDs. The DSR pilot matches the reference on all 18 IDs, classes, quantities, units and predecessor lists. | `buildflow/handoff.py` (`scheduler_handoff`), partner-format tests in `tests/test_handoff.py` |
| Local CPM preview | Feed the reviewed activity IDs and predecessor graph into BuildFlow's existing `calculate_cpm` engine as a local validation preview. Apply explicit class/unit productivity assumptions, omit cost-only or zero-quantity rows from physical work, retain them in the schedule export, and preserve source evidence. The partner's downstream model remains the intended owner of final scheduling and cash flow. | `buildflow/handoff_schedule.py`, `buildflow/scheduling.py`, `static/handoff.js`, `tests/test_handoff_schedule.py` |
| Preview duration correction | Allow a named reviewer to override working-day duration in the local preview, then recalculate CPM and record the change. Reject zero/negative durations, unknown IDs and unsupported productivity mappings. | `buildflow/handoff_schedule.py`, `buildflow/web.py`, `buildflow/cli.py` |

## Real RWH workbook iterations

| Pilot | What the manual review found | Result after rule changes |
|---|---|---|
| `BOQ_RWH_CPWD_DAR2021_rates.xlsx` | A two-row comparative header, section letters, parent item descriptions, and CPWD reference rates in the rightmost Rate/Amount pair initially caused 30 apparent activities and 55 review issues. | 18 BOQ activities, 12 reference-priced lines, six unpriced lines; the priced partial total matches the workbook: ₹18,98,242.132. |
| `BOQ_RWH_CPWD_DSR_2021_Rates.xlsx` | This workbook omits worksheet dimension metadata and places the CPWD DSR benchmark in the leftmost Rate/Amount pair. Those differences caused the upload error and could have selected blank bidder prices. | Upload succeeds; 18 activities, 14 benchmark-priced lines, four unpriced lines; the priced partial total matches the workbook: ₹38,30,140.226. |
| `RWH_BOQ_Schedule_CashFlow (1).xlsx` | A derived priced BOQ with `Qty (x2 tanks)`, same-row rate and amount headings, and added `Days`/`Crew` columns. The first reader rejected the qualified quantity header; after recognizing it, the `TOTAL` line and shortened descriptions needed separate handling. | Main handoff reads 18 activities and excludes the summary row; item amounts sum to the workbook's ₹58,36,097.52. Values are read as given, with no further quantity multiplier. Against the DSR workbook, 10 civil/filter quantities are exactly 2× while eight borewell quantities are unchanged; the scope needs confirmation. The specific Arpit class `EXCAVATION_MECHANICAL` is not inferred from this shortened file's generic excavation wording, so its teammate export needs review. |

The DSR and DAR figures are **reference benchmarks**, not awarded rates. The DSR justification sheet also labels several matches as proxies. The totals above are partial; unpriced lines must be priced from a supportable source before using either total as a complete project cost.

## RWH scheduling refinements made after comparing with Arpit's draft

- The two M30 RCC BOQ lines remain separate. The footing line is `RCC` at `FOUNDATION`; the wall/column/beam/slab line is `RCC` at `TANK` and follows the footing line. Reinforcement and formwork remain separate predecessors of the footing line.
- Tank backfill and the first recharge filter layer follow wall/slab concrete. Boulder, gravel, and sand layers follow one another. Borewell screen, pea-gravel packing, and cleaning follow the drilling branch in order.
- The foot rest has an `ACCESSORY` class rather than being called a manhole. Tank foot rests and covers follow the tank structure; vent pipe follows preceding borewell completion work. A description that explicitly names a borewell manhole is kept on the borewell branch.
- `midsem-rules.v3` introduced these deterministic stage and accessory rules. A reviewer can still change a class, location, or predecessor when the project method statement provides better evidence.
- A separate **teammate JSON** export follows Arpit's example shape: `RAIN_WATER_HARVESTING`, `A01`-style IDs, detailed classes such as `RCC_FOOTING` and `RCC_SUPERSTRUCTURE`, original quantities, source benchmark rates, and translated predecessor IDs. Its four unpriced DSR rows carry `rate: null`. The primary BuildFlow JSON remains the audit record.

On the DSR workbook, the teammate export matches Arpit's example on all 18 activity IDs, detailed classes, quantities, and units. `midsem-rules.v4` adds two **seed scheduling assumptions** for the section labelled "Bore - Well (2 in each Tank)": `A11` drilling follows `A02` PCC, and `A16` vent pipe follows `A06` wall/slab RCC. This makes all 18 predecessor lists match Arpit's draft. The rule checks the section wording and activity classes, not those activity ID strings. Another RWH BOQ without that wording keeps independent drilling and a borewell-completion predecessor for its vent pipe. A planner should confirm these two links against the site method before treating the CPM result as a baseline. The exported rates are source benchmarks where present, while Arpit's example labels its rates as placeholders.

The later `/home/lakshay/Downloads/rwh_activities.json` keeps that same 18-activity execution contract and replaces most placeholder rates with DAR 2023 references plus rate-provenance fields. Those provenance fields are optional for the partner's core input. From the DSR 2021 workbook, BuildFlow deliberately exports DSR source rates instead of copying the DAR 2023 values. Activities `A11`, `A16`, `A17` and `A18` remain `rate: null` because that workbook does not price them. This does not prevent dependency scheduling, but it prevents a complete cash-flow total until reviewed rates are supplied.

The BOQ has a single formwork line and a single reinforcement line covering multiple parts of the tank. The item-level handoff cannot prove separate footing and wall crews or exact construction lags from those combined quantities. The two seed borewell-to-tank links are provisional and remain reviewer-editable.

## Planned next improvements

1. **Planner validation:** Review the 18 RWH classes and dependency edges against drawings and the site method. Record approved corrections as reviewer decisions and retain the source evidence.
2. **Downstream code integration:** Connect the partner JSON response to the partner's actual scheduling/cash-flow code once its repository or API entry point is available. The input contract is matched; the cited JSON file contains data rather than the consumer code. Confirm how that consumer reports `null` rates and whether it rejects incomplete cash-flow input.
3. **Better granularity:** Where drawings or work breakdown data permit, split combined reinforcement and formwork BOQ lines across footing and wall stages while preserving a one-to-many link back to the original BOQ quantity and cost.
4. **Price completion:** Replace missing and proxy benchmark rates with documented awarded, supplier, or approved estimate rates; keep DSR/DAR benchmark and final contract price as separate fields.
5. **Broader evidence:** Pilot additional original STP, MEP, and RWH BOQs; measure row coverage, class accuracy, reviewer effort, and predecessor corrections instead of relying on the sanitized demo CSVs.
6. **Iterative improvement:** Store approved mappings and corrections from consequent BOQs as versioned, testable rules; compare each new version against a held-out set before adopting it.

## Presentation demonstration

Select **Rainwater harvesting** and upload `BOQ_RWH_CPWD_DSR_2021_Rates.xlsx`. Show the 18 source items, the `E-1` footing → `E-1a` wall/slab dependency, the selected CPWD rate cells and the four `null` rates. Download the primary JSON to demonstrate provenance, then download **teammate JSON** to demonstrate the exact compact input expected by the partner's scheduling and cash-flow model. Explain that all 18 IDs, detailed classes, quantities, units and predecessor lists match `rwh_activities.json`; the rates come from the uploaded DSR workbook, so four unpriced lines must be completed before presenting a full cash flow. The local **Calculate schedule** result is a validation preview, not the partner's final second-half output.
