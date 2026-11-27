"""Residential reference schedules, BOQ inference and INR cash flow."""

from datetime import date
from hashlib import sha256
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, url_for

from .boq_learning import SelectBuilding, catalogue, csv_rows, predict
from .gemini_review import suggest
from .residential_cashflow import Terms, forecast
from .residential_network import network, source_edges
from .residential_view import INDIAN, published_schedule, selected_projects

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_BOQ = "houseyog_1200sqft_house_boq.csv"
LIBRARY_TITLES = {
    "dwss_office_staff_quarter_boq.csv": "DWSS office and staff quarters",
    SAMPLE_BOQ: "HouseYog 1,200 sq ft house",
    "IIT Kanpur G+10 Apartments - Civil BOQ.csv": "IIT Kanpur G+10 apartments · Civil",
    "IIT Kanpur G+10 Apartments - Electrical BOQ.csv": "IIT Kanpur G+10 apartments · Electrical",
    "Govt Staff Quarters - Mamit (Mizoram) BOQ.csv": "Govt. Staff Quarters, Mamit (Mizoram)",
    "pcbassam_nagaon_gr4_quarters_boq.csv": "Nagaon Grade IV quarters · Civil",
    "pcbassam_nagaon_gr4_quarters_sanitary_boq.csv": "Nagaon Grade IV quarters · Sanitary",
    "sitesetu_g1_house_boq.csv": "SiteSetu G+1 house",
    "lahore_5marla_house_boq.csv": "Lahore 5-marla house",
    "hyvoid_riverside_residence_boq.csv": "Riverside residence",
    "G+2 House - Cumbum (Tamil Nadu) BOQ.csv": "G+2 House, Cumbum (Tamil Nadu)",
    "G+7 Apartment Block E - Gujarat BOQ.csv": "G+7 Apartment Block E, Gujarat",
    "G+1 Bungalow - Amravati (Maharashtra) BOQ.csv": "G+1 Bungalow, Amravati (Maharashtra)",
    "G+3 Duplex House - Chikkaballapur (Karnataka) BOQ.csv": "G+3 Duplex House, Chikkaballapur (Karnataka)",
    "Forest Residence - 5-Storey Building (Brazil) BOQ.csv": "Forest Residence · 5-Storey Building (Brazil)",
    "16-Unit Residential Condominium - Araguari (Brazil) BOQ.csv": "16-Unit Residential Condominium, Araguari (Brazil)",
}


def create_app():
    app = Flask(
        __name__,
        template_folder=str(ROOT / "templates"),
        static_folder=str(ROOT / "static"),
    )
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
    # Review and INR rate decisions can each have one field per measured item.
    app.config["MAX_FORM_PARTS"] = None

    @app.get("/boq")
    def old_boq():
        return redirect(url_for("residential_predict"))

    @app.get("/schedule")
    def old_schedule():
        return redirect(url_for("residential_cashflow"))

    @app.get("/")
    @app.get("/schedule/residential")
    def residential_page():
        scope = request.args.get("scope", "india")
        view = request.args.get("view", "timeline")
        if scope not in {"mixed", "india"} or view not in {
            "timeline",
            "network",
            "boq",
        }:
            abort(400)
        projects = selected_projects(scope)
        project = request.args.get("project", "cumbum")
        if project not in projects:
            abort(404)
        root = ROOT / "datasets"
        ctx = dict(
            projects=projects,
            project=project,
            scope=scope,
            view=view,
            domestic=project in INDIAN,
        )
        try:
            chart = published_schedule(
                root / "residential_schedules/processed", project
            )
        except FileNotFoundError:
            return render_template("residential.html", chart=None, **ctx), 503
        if view == "network":
            edges, issues = source_edges(chart["rows"])
            ctx.update(
                graph=network(
                    chart["rows"], edges, complete=bool(edges) and not issues
                ),
                issues=issues,
            )
        if view == "boq":
            files = catalogue(root, scope)
            paired = next(
                (name for name, (_, key) in files.items() if key == project), None
            )
            ctx.update(
                boq_name=paired, boq_rows=csv_rows(files[paired][0]) if paired else []
            )
        return render_template("residential.html", chart=chart, **ctx)

    @app.route(
        "/residential/cash-flow",
        methods=["GET", "POST"],
        endpoint="residential_cashflow",
    )
    @app.route("/residential/predict", methods=["GET", "POST"])
    def residential_predict():
        inputs = request.form if request.method == "POST" else request.args
        scope = inputs.get("scope", "india")
        if scope not in {"mixed", "india"}:
            abort(400)
        root = ROOT / "datasets"
        library = catalogue(root, "mixed")
        domestic_files = catalogue(root, "india")
        files = domestic_files if scope == "india" else library
        projects = selected_projects("mixed")
        sample = request.form.get("sample")
        source = "library" if sample else inputs.get("source")
        name = "" if source == "upload" else sample or inputs.get("boq", "")
        if name and (
            name not in library or request.method == "GET" and name not in files
        ):
            abort(404)
        fields = {
            key: request.form.get(key, default)
            for key, default in dict(
                start=date.today().isoformat(),
                week="6",
                lag="30",
                retention="0",
                release="",
                cost="",
            ).items()
        }
        cash_mode = request.endpoint == "residential_cashflow"
        rates = {
            key[5:]: value
            for key, value in request.form.items()
            if key.startswith("rate:") and value.strip()
        }

        def decisions(prefix):
            return {
                key[len(prefix) :]: value.strip()
                for key, value in request.form.items()
                if key.startswith(prefix) and value.strip()
            }

        outputs = decisions("output:")
        splits = decisions("split:")
        building = inputs.get("building", "")
        ctx = dict(
            scope=scope,
            outputs=outputs,
            splits=splits,
            building=building,
            testing_files={name for name, (path, _) in library.items() if path.parent.name == "testing_boqs"},
            titles={
                file: LIBRARY_TITLES.get(
                    file,
                    projects[key][0]
                    if key
                    else Path(file).stem.removesuffix("_boq").replace("_", " "),
                )
                for file, (_, key) in library.items()
            },
            domestic_files=domestic_files,
            source=source or "library",
            name=name,
            result=None,
            error=None,
            cash_mode=cash_mode,
            fields=fields,
            rates=rates,
            declared_inr=request.form.get("source_inr") == "on",
            boq_rows=csv_rows(files[name][0]) if name in files else [],
        )
        status = 200
        if request.method == "POST":
            content = None
            upload = request.files.get("file")
            try:
                if name and name not in files:
                    raise ValueError(
                        "Choose Mixed evidence to use this international BOQ."
                    )
                if source == "library":
                    upload = None
                if upload and upload.filename:
                    filename, content = upload.filename, upload.read()
                elif name:
                    filename, content = name, files[name][0].read_bytes()
                else:
                    raise ValueError(
                        "Choose a library BOQ or upload a CSV or Excel workbook"
                    )
                overrides = {
                    key[7:]: value
                    for key, value in request.form.items()
                    if key.startswith("review:") and value
                }
                fingerprint = request.form.get("fingerprint")
                result = predict(
                    content,
                    filename,
                    root,
                    scope,
                    overrides=overrides,
                    fingerprint=fingerprint,
                    building=building,
                    outputs=outputs,
                    splits=splits,
                    dsr_defaults=True,
                )
                if (rates or fingerprint) and fingerprint != result["fingerprint"]:
                    raise ValueError(
                        "Resubmit the original BOQ to apply its review decisions and INR rates."
                    )
                ctx.update(
                    result=result,
                    filename=filename,
                    needs_upload=bool(upload and upload.filename),
                )
                if ctx["needs_upload"]:
                    ctx.update(name="", boq_rows=[])
                known = result["library_boq"]
                inr = known in domestic_files if known else ctx["declared_inr"]
                ctx["cash"] = forecast(
                    result, Terms.read(fields), source_inr=inr, rates=rates
                )
                if request.form.get("intent") == "preview":
                    return jsonify(
                        dates={
                            n["name"]: [n["es"], n["ef"]]
                            for n in result["graph"]["nodes"].values()
                        }
                    )
            except SelectBuilding as exc:
                ctx.update(
                    buildings=exc.choices,
                    source="upload" if upload else source,
                    error=str(exc),
                )
                status = 422
            except (ValueError, OSError, OverflowError, ArithmeticError) as exc:
                if request.form.get("intent") == "preview":
                    return jsonify(error=str(exc)), 422
                if (
                    ctx["result"] is None
                    and content
                    and request.form.get("fingerprint") == sha256(content).hexdigest()
                ):
                    try:
                        baseline = predict(
                            content,
                            filename,
                            root,
                            scope,
                            building=building,
                            dsr_defaults=True,
                        )
                    except (ValueError, OSError, ArithmeticError):
                        pass
                    else:
                        ctx.update(
                            result=baseline,
                            filename=filename,
                            needs_upload=bool(upload),
                            draft_packages=decisions("review:"),
                        )
                ctx["error"] = str(exc)
                status = 422
        if ctx["result"] is None:
            preview = name if name in files else SAMPLE_BOQ
            ctx["preview"] = preview
            ctx["preview_rows"] = ctx["boq_rows"] or (
                csv_rows(files[preview][0]) if preview in files else []
            )
        return render_template("residential_predict.html", **ctx), status

    @app.post("/api/residential/package-suggestion")
    def package_suggestion():
        data = request.get_json()
        if not isinstance(data, dict) or not all(
            isinstance(data.get(k), str) for k in ("description", "context", "unit")
        ):
            abort(400)
        if (
            not data["description"].strip()
            or sum(len(data[k]) for k in ("description", "context", "unit")) > 24000
        ):
            return (
                jsonify(
                    error="Choose one BOQ item with a description and headings under 24,000 characters."
                ),
                400,
            )
        try:
            clarification = data.get("clarification", "")
            if not isinstance(clarification, str) or len(clarification) > 1500:
                return jsonify(error="Keep the scope clarification under 1,500 characters."), 400
            return jsonify(suggest(data["description"], data["context"], data["unit"], clarification))
        except ValueError as exc:
            return jsonify(error=str(exc)), 503

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "service": "BuildFlow", "version": "0.1.0"})

    @app.errorhandler(413)
    def too_large(_):
        return jsonify({"error": "BOQ file exceeds the 20 MB limit"}), 413

    return app
