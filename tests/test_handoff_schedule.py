import io
import json
import subprocess
import sys

from buildflow.handoff import build_handoff
from buildflow.web import create_app

from tests.test_handoff import cpwd_benchmark_bytes


def test_web_schedule_uses_partner_pipeline_for_reviewed_rwh_graph():
    client = create_app().test_client()
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation by mechanical means,cum,10,2,20\n"
               "2,Providing PCC 1:4:8,cum,2,5,10\n").encode()
    response = client.post("/api/handoff/schedule", data={
        "project_type": "RWH", "file": (io.BytesIO(content), "rwh.csv"),
        "start_date": "2026-09-28", "workweek_days": "6",
    })
    assert response.status_code == 200
    assert response.json["project_duration_days"] > 0
    assert response.json["activities"][1]["predecessors"] == ["A01"]
    assert response.json["_reports"]["productivity"]["matched"] == 2
    assert b"Continue to schedule &amp; cash flow" in client.get("/").data


def test_cli_runs_partner_pipeline_from_downloaded_handoff_json(tmp_path):
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation by mechanical means,cum,10,2,20\n"
               "2,Providing PCC 1:4:8,cum,2,5,10\n").encode()
    source = tmp_path / "activities.json"
    source.write_text(json.dumps(build_handoff(content, "rwh.csv", "RWH")))
    output = tmp_path / "schedule.json"
    done = subprocess.run([sys.executable, "-m", "buildflow.cli", "schedule-handoff", str(source),
                           "--start", "2026-09-28", "--output", str(output)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    result = json.loads(output.read_text())
    assert result["project_start_date"] == "2026-09-28"
    assert result["project_duration_days"] > 0
    assert result["activities"][0]["activity_id"] == "A01"
    assert result["activities"][0]["productivity"]
    assert result["monthly"]


def test_web_schedule_runs_stp_cpwd_benchmark_through_project_library():
    response = create_app().test_client().post("/api/handoff/schedule", data={
        "project_type": "STP",
        "file": (io.BytesIO(cpwd_benchmark_bytes("STP")), "stp-benchmark.xlsx"),
        "start_date": "2026-09-28",
    })
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert result["project_type"] == "SEWAGE_TREATMENT_PLANT"
    assert result["project_duration_days"] > 0
    assert result["_reports"]["productivity"]["matched"] == 9
    assert result["_reports"]["costs"]["total_cost"] == 208377.5
    by_class = {row["activity_class"]: row for row in result["activities"]}
    assert by_class["CURING_WAIT"]["fixed_days"] == 7
    assert by_class["TESTING_COMMISSIONING"]["fixed_days"] == 7
    assert by_class["WATERPROOFING"]["predecessors"] == [by_class["CURING_WAIT"]["activity_id"]]


def test_web_schedule_runs_mep_tracks_and_excludes_rate_only_rows():
    response = create_app().test_client().post("/api/handoff/schedule", data={
        "project_type": "MEP",
        "file": (io.BytesIO(cpwd_benchmark_bytes("MEP")), "mep-benchmark.xlsx"),
        "start_date": "2026-09-28",
    })
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert result["project_type"] == "MEP_NETWORKS"
    assert result["project_duration_days"] > 0
    assert result["_reports"]["productivity"]["matched"] == 6
    assert result["_reports"]["costs"]["total_cost"] == 93859
    source_rows = [row for row in result["activities"] if not row.get("generated_by_rule")]
    assert {row["location"] for row in source_rows} == {"SEWER", "STORM"}
    final = next(row for row in result["activities"] if row["activity_class"] == "TESTING_COMMISSIONING")
    assert final["fixed_days"] == 3
