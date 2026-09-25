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
| Scheduler JSON adapter | Translate audited STP, MEP and RWH handoffs into one compact item-level contract with `A01` IDs, project classes, quantity, units, rates and predecessor IDs. Preserve excluded source rows in adapter metadata and add visible fixed-duration engineering milestones. | `buildflow/handoff.py` (`scheduler_handoff`), partner-format and integration tests |
| Combined schedule pipeline | Select a project-specific productivity library, compute quantity/gang durations, CPM, working dates, activity cost, monthly allocation, S-curve and cash flow. Keep source hash, rule version and reviewer decisions with the result. | `data/productivity*.json`, `buildflow/pipeline.py`, `productivity.py`, `durations.py`, `cpm.py`, `dates.py`, `costs.py` |
| Connected browser flow | Transfer any ready STP, MEP or RWH contract into `/schedule` without downloading and re-uploading it. Display the Gantt, monthly allocation, S-curve, cash flow and activity table; report proxy productivity and missing prices. | `static/handoff-state.js`, `static/handoff.js`, `static/schedule.js`, templates and browser/API tests |

## Real STP and MEP benchmark incorporation

| Pilot | Normalization work implemented | Verified result |
|---|---|---|
| `BOQ_STP_CPWD_DSR_2021_Benchmark (1).xlsx` | Recognize `CPWD rate (Rs)` and amount headers; derive simple uncached `Qty × Rate` formulas; keep nested reinforcement/concrete headings; classify deep-lift excavation, shoring, PCC, formwork, reinforcement, combined RCC, masonry, structural steel, puddle flanges, waterproofing, grouting and finishes. Add a seven-day RCC curing hold and seven-day testing/commissioning milestone. | 39 normalized source activities with zero review issues; 38 scheduled and one zero-quantity source row retained; all 38 have productivity and durations. 18 priced rows total ₹1,08,41,292.1034, matching the workbook's calculable benchmark subtotal. |
| `BOQ_MEP_CPWD_DSR_2021_Benchmark (1).xlsx` | Persist Part A/B/C scope, including the source's `Sewarage` spelling; separate sewer, storm, pressure and internal networks; distinguish trench excavation, extra depth, bedding, pipe installation, haunching, manholes, manhole depth and accessories. Preserve every `R/O` row as `RATE_ONLY`. Add a three-day integrated testing milestone. | 54 normalized source activities with zero review issues; 36 scheduled and 18 `R/O` rows retained but excluded from CPM. All 36 scheduled source rows have productivity and durations. Four priced rows total ₹11,44,039.6592, matching the workbook's calculable benchmark subtotal. |

The STP and MEP productivity files deliberately label every entry as a **proxy**. They reuse transparent planning defaults and conservative trade assumptions; they are scheduling inputs to be calibrated, not CPWD-published productivity claims. Missing source rates remain `null`, so both financial curves are partial even though their dependency schedules run end to end.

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
2. **Price-completeness gate:** Decide whether presentation mode should block cash-flow charts when rates are missing or show the current explicitly labelled partial curve. Scheduling remains available without prices.
3. **Better granularity:** Where drawings or work breakdown data permit, split combined reinforcement and formwork BOQ lines across footing and wall stages while preserving a one-to-many link back to the original BOQ quantity and cost.
4. **Price completion:** Replace missing and proxy benchmark rates with documented awarded, supplier, or approved estimate rates; keep DSR/DAR benchmark and final contract price as separate fields.
5. **Broader evidence:** Pilot additional held-out STP, MEP, and RWH BOQs beyond the three accepted layout families; measure row coverage, class accuracy, reviewer effort, and predecessor corrections.
6. **Iterative improvement:** Store approved mappings and corrections from consequent BOQs as versioned, testable rules; compare each new version against a held-out set before adopting it.

## Presentation demonstration

Select **Rainwater harvesting** and upload `BOQ_RWH_CPWD_DSR_2021_Rates.xlsx`. Show the 18 source items, the `E-1` footing → `E-1a` wall/slab dependency, the selected CPWD rate cells and the four `null` rates. Click **Continue to schedule & cash flow** to demonstrate the actual combined pipeline: detailed partner classes, productivity evidence, durations, CPM, Gantt, monthly allocation and cash flow. Explain that all 18 IDs, classes, quantities, units and predecessors match `rwh_activities.json`; the four missing DSR rates are named in the warning banner, so the displayed cash flow is partial until those rates are reviewed.
