# BuildFlow

BuildFlow forecasts a residential construction schedule and its monthly INR cash flow from an Excel or CSV bill of quantities. Each package links back to its BOQ rows, and each proposed dependency cites a published residential schedule. The application runs locally.

## Run

Install the dependencies and start the app from the project directory.

```sh
python -m pip install -e '.[dev]'
python app.py
```

- [Reference schedules](http://127.0.0.1:5050/) displays published timelines, paired BOQs and CPM networks.
- [BOQ model](http://127.0.0.1:5050/residential/predict) groups measured work by package and zone and computes working-day offsets for eligible activities.
- [Residential cash flow](http://127.0.0.1:5050/residential/cash-flow) forecasts billing, receipts and optional contractor spend. Choose the HouseYog BOQ for a priced Indian example, or upload a workbook with Description and Quantity headers. Use **Edit assumptions and rates** to adjust dates, retention and INR rates.

In **Review inputs**, **Ask Gemini** sends one unresolved item's text, heading and unit to Gemini 3.8 Flash using the server's `GEMINI_API_KEY`. Stage a suggestion or enter a package manually. Planner assumptions accept a positive output per gang-day in the row's unit and optional quantity splits by zone, element and work area. **Preview date changes** compares the revised working-day offsets against the current report. **Apply row changes** recalculates the schedule and cash flow. Decisions travel with the report form; start a new analysis to start fresh.

Run `python -m pytest` for regression tests or `python -m buildflow.residential_audit` to regenerate the corpus coverage reports. The audit uses the local files under `datasets/` and writes results to `docs/residential-evaluation/`.

## Data

`datasets/` holds the processed residential BOQ and schedule CSVs: 12 paired BOQ and activity-schedule projects, BOQs with milestone timing, standalone schedules and testing BOQs. They were extracted from public theses, journal papers, tender documents and open-source repositories, which remain the property of their authors. Raw source files are not included. One testing BOQ from a privately shared contractor workbook is also excluded, so the app lists it only when the file is present locally.

`data/dar/` holds the CPWD Delhi Analysis of Rates extract that the model uses to convert quantities into crew durations.
