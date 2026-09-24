import io
import json
import subprocess
import sys

import pytest

from buildflow.handoff import ALLOWED_BY_PROJECT, UNITS_BY_CLASS, build_handoff
from buildflow.handoff_schedule import _productivity, schedule_handoff
from buildflow.web import create_app


SOURCE = ("Item,Description,Unit,Quantity,Rate,Amount\n"
          "1,Earth work excavation for foundation,cum,240,,\n"
          "2,Providing PCC in foundation,cum,25,100,2500\n"
          "3,Extra lift surcharge for excavation,cum,240,1,240\n").encode()


def test_reviewed_items_feed_cpm_without_scheduling_cost_only_row():
    handoff = build_handoff(SOURCE, "stp.csv", "STP")
    result = schedule_handoff(handoff, start_date="2026-09-28", workweek_days=6)
    rows = {row["activity_id"]: row for row in result["activities"]}
    assert result["source_sha256"] == handoff["source_sha256"]
    assert result["rule_version"] == handoff["rule_version"]
    assert result["duration_working_days"] == 3
    assert result["finish_date"] == "2026-09-30"
    assert (rows["A001"]["duration_days"], rows["A001"]["start_day"], rows["A001"]["finish_day"]) == (2, 0, 2)
    assert (rows["A002"]["predecessors"], rows["A002"]["duration_days"], rows["A002"]["start_day"]) == (["A001"], 1, 2)
    assert rows["A001"]["amount"] is None
    assert rows["A001"]["source"]["cells"]["quantity"] == "D2"
    assert rows["A003"]["schedulable"] is False
    assert rows["A003"]["duration_days"] is None
    assert rows["A003"]["amount"] == 240


def test_planner_duration_override_recalculates_cpm_and_is_audited():
    handoff = build_handoff(SOURCE, "stp.csv", "STP")
    result = schedule_handoff(handoff, start_date="2026-09-28", duration_overrides=[
        {"activity_id": "A002", "duration_days": 4, "reviewer": "Lakshay", "reason": "Site crew"}
    ])
    rows = {row["activity_id"]: row for row in result["activities"]}
    assert result["duration_working_days"] == 6
    assert result["finish_date"] == "2026-10-03"
    assert rows["A002"]["duration_days"] == 4
    assert rows["A002"]["critical"] is True
    assert result["duration_overrides"][0]["reviewer"] == "Lakshay"


def test_schedule_rejects_unreviewed_handoff_and_bad_duration():
    blocked = build_handoff(b"Item,Description,Unit,Quantity\n1,Unclear work,no,1\n", "x.csv", "STP")
    with pytest.raises(ValueError, match="review"):
        schedule_handoff(blocked, start_date="2026-09-28")
    ready = build_handoff(SOURCE, "stp.csv", "STP")
    with pytest.raises(ValueError, match="positive"):
        schedule_handoff(ready, start_date="2026-09-28", duration_overrides=[
            {"activity_id": "A001", "duration_days": 0, "reviewer": "Lakshay"}
        ])


def test_web_schedule_uses_reviewed_graph_and_returns_exportable_json():
    client = create_app().test_client()
    response = client.post("/api/handoff/schedule", data={
        "project_type": "STP", "file": (io.BytesIO(SOURCE), "stp.csv"),
        "start_date": "2026-09-28", "workweek_days": "6",
    })
    assert response.status_code == 200
    assert response.json["duration_working_days"] == 3
    assert response.json["activities"][1]["predecessors"] == ["A001"]
    assert b"Calculate schedule" in client.get("/").data


def test_cli_schedules_downloaded_handoff_json(tmp_path):
    source = tmp_path / "activities.json"
    source.write_text(json.dumps(build_handoff(SOURCE, "stp.csv", "STP")))
    output = tmp_path / "schedule.json"
    done = subprocess.run([sys.executable, "-m", "buildflow.cli", "schedule-handoff", str(source),
                           "--start", "2026-09-28", "--output", str(output)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert json.loads(output.read_text())["finish_date"] == "2026-09-30"


def test_every_supported_handoff_class_unit_can_be_scheduled():
    for activity_class in set().union(*ALLOWED_BY_PROJECT.values()) - {"COST_ONLY"}:
        for unit in UNITS_BY_CLASS.get(activity_class, ()):
            assert _productivity(activity_class, unit) > 0


def test_rwh_footing_wall_and_borewell_branches_remain_distinct_in_cpm():
    source = ("Item,Description,Unit,Quantity,Rate,Amount\n"
              "1,Earth work excavation for tank,cum,100,1,100\n"
              "2,Plain cement concrete up to plinth,cum,10,1,10\n"
              "3,Steel reinforcement for RCC walls and footing,kg,100,1,100\n"
              "4,Centering and shuttering for footing and walls,sqm,30,1,30\n"
              "5,RCC M30 concrete in foundation footing,cum,5,1,5\n"
              "6,RCC M30 concrete in wall columns and slab,cum,7,1,7\n"
              "7,Drilling borewell,m,30,1,30\n").encode()
    result = schedule_handoff(build_handoff(source, "rwh.csv", "RWH"), start_date="2026-09-28")
    rows = {row["activity_id"]: row for row in result["activities"]}
    assert rows["A006"]["predecessors"] == ["A005"]
    assert rows["A006"]["start_day"] == rows["A005"]["finish_day"]
    assert rows["A007"]["predecessors"] == []
    assert rows["A007"]["start_day"] == 0
