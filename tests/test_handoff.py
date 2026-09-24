import csv
import io
import json
import re
import subprocess
import sys
import zipfile

import pytest
from openpyxl import Workbook

from buildflow.handoff import build_handoff, handoff_csv, scheduler_handoff
from buildflow.web import create_app


def workbook_bytes():
    book = Workbook()
    cover = book.active
    cover.title = "Cover"
    cover.append(["Tender notes"])
    sheet = book.create_sheet("Civil")
    sheet.append(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"])
    sheet.append([None, "Foundation works", None, None, None, None])
    sheet.append(["1", "Earth work excavation", "cum", 10, 20, 200])
    sheet.append(["2", "Providing PCC", "cum", 2, None, None])
    other = book.create_sheet("Services")
    other.append(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"])
    other.append(["3", "Testing and commissioning", "no", 1, 50, 50])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def test_multisheet_extraction_keeps_heading_and_missing_price():
    result = build_handoff(workbook_bytes(), "tender.xlsx", "STP")
    rows = result["activities"]
    assert [row["boq_item_id"] for row in rows] == ["1", "2", "3"]
    assert rows[0]["normalized_description"] == "Foundation works — Earth work excavation"
    assert {key: rows[0]["source"][key] for key in ("file", "sheet", "row")} == {
        "file": "tender.xlsx", "sheet": "Civil", "row": 3}
    assert rows[0]["source"]["cells"]["quantity"] == "D3"
    assert rows[1]["rate"] is None
    assert rows[1]["amount"] is None
    assert rows[0]["activity_class"] == "EXCAVATION"
    assert rows[1]["predecessors"] == ["A001"]


def test_comparative_statement_uses_priced_leaf_rows_and_scoped_item_numbers():
    book = Workbook()
    sheet = book.active
    sheet.title = "CS for RWH"
    sheet.append(["S. No.", "Description", "Unit", "Qty", "Bidder", None, "CPWD DAR 2021"])
    sheet.append([None, None, None, None, "Rate (Rs)", "Amount (Rs)", "Rate (Rs)", "Amount (Rs)"])
    sheet.append(["A", "Earth Work"])
    sheet.append(["1", "Earth work in excavation by mechanical means"])
    sheet.append(["1a", "All kinds of soil", "Cum", 10, None, None, 20, 200])
    sheet.append(["2", "Filling available excavated earth in trenches", "Cum", 2, None, None, 3, 6])
    sheet.append(["B", "Concreting Work"])
    sheet.append(["1", "Providing cement concrete excluding cost of centering"])
    sheet.append(["1a", "Concrete 1:4:8 in foundations", "Cum", 3, None, None, 5, 15])
    stream = io.BytesIO()
    book.save(stream)

    result = build_handoff(stream.getvalue(), "comparative.xlsx", "RWH")
    rows = result["activities"]
    assert len(rows) == 3
    assert [row["boq_item_id"] for row in rows] == ["A-1a", "A-2", "B-1a"]
    assert rows[0]["normalized_description"] == (
        "Earth Work — Earth work in excavation by mechanical means — All kinds of soil")
    assert rows[0]["source"]["cells"]["rate"] == "G5"
    assert (rows[0]["rate"], rows[0]["amount"]) == (20, 200)
    assert [row["activity_class"] for row in rows] == ["EXCAVATION", "BACKFILL", "PCC"]
    assert not any(issue["code"] == "DUPLICATE_BOQ_ITEM_ID" for issue in result["issues"])


def test_comparative_statement_uses_leftmost_cpwd_benchmark_without_sheet_dimensions():
    book = Workbook()
    sheet = book.active
    sheet.title = "CS for RWH"
    sheet.append(["S. No.", "Description", "Unit", "Qty", "CPWD DSR 2021 Benchmark", None,
                  "Bidder 1", None, "Bidder 2"])
    sheet.append([None, None, None, None, "Rate (Rs)", "Amount (Rs)",
                  "Rate (Rs)", "Amount (Rs)", "Rate (Rs)", "Amount (Rs)"])
    sheet.append([1, "Earth work excavation", "Cum", 10, 205.45, 2054.5, None, None, None, None])
    stream = io.BytesIO()
    book.save(stream)
    undimensioned = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as original, zipfile.ZipFile(undimensioned, "w") as rebuilt:
        for entry in original.infolist():
            payload = original.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                payload = re.sub(rb"<dimension[^>]*/>", b"", payload)
            rebuilt.writestr(entry, payload)

    result = build_handoff(undimensioned.getvalue(), "dsr.xlsx", "RWH")
    assert result["status"] == "ready"
    assert len(result["activities"]) == 1
    assert result["activities"][0]["rate"] == 205.45
    assert result["activities"][0]["amount"] == 2054.5
    assert result["activities"][0]["source"]["cells"]["rate"] == "E3"


def test_priced_boq_with_two_tank_quantity_header_is_read_once():
    content = ("S.No.,Description,Unit,Qty (x2 tanks),Rate (Rs),Amount (Rs),Days,Crew\n"
               "A.1a,Excavation - all kinds of soil,Cum,2055.2,180,369936,12,4\n"
               "E.1,RCC M30 - foundation/footing,Cum,100,6500,650000,4,3\n"
               "E.1a,RCC M30 - wall/column/beam/slab,Cum,209.06,6500,1358890,9,4\n").encode()
    result = build_handoff(content, "priced.csv", "RWH")
    assert result["status"] == "ready"
    rows = result["activities"]
    assert [row["boq_item_id"] for row in rows] == ["A.1a", "E.1", "E.1a"]
    assert rows[0]["quantity"] == 2055.2
    assert rows[0]["rate"] == 180
    assert rows[0]["amount"] == 369936
    assert rows[0]["source"]["cells"]["quantity"] == "D2"
    assert rows[1]["location"] == "FOUNDATION"
    assert rows[2]["predecessors"] == ["A002"]


def test_priced_rwh_summary_is_not_an_activity_and_short_borewell_labels_classify():
    content = ("S.No.,Description,Unit,Qty (x2 tanks),Rate (Rs),Amount (Rs),Days,Crew\n"
               "A.1a,Excavation - all kinds of soil,Cum,10,2,20,2,3\n"
               "A.2,Filling excavated earth in layers,Cum,2,3,6,1,3\n"
               "G.1,Borewell drilling 400mm dia,meter,10,4,40,2,3\n"
               "G.2,PVC screen/slotted pipe 200mm dia,meter,10,5,50,1,3\n"
               "G.4,Pea gravel packing around bore assembly,cum,1,6,6,1,2\n"
               "TOTAL,,,,,122,,\n").encode()
    result = build_handoff(content, "priced.csv", "RWH")
    assert result["status"] == "ready"
    rows = result["activities"]
    assert len(rows) == 5
    assert [row["activity_class"] for row in rows] == [
        "EXCAVATION", "BACKFILL", "BOREWELL_DRILLING", "BOREWELL_COMPLETION", "BOREWELL_COMPLETION"]
    assert rows[3]["predecessors"] == ["A003"]
    assert rows[4]["predecessors"] == ["A004"]
    assert sum(row["amount"] for row in rows) == 122


def test_rwh_recharge_media_and_borewell_completion_keep_distinct_work_order():
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation for recharge tank,cum,100,1,100\n"
               "2,RCC M30 tank foundation,cum,10,1,10\n"
               "3,Stone boulders filling in recharge pit,cum,5,1,5\n"
               "4,Gravel filling in recharge pit,cum,5,1,5\n"
               "5,Coarse sand filling in recharge pit,cum,5,1,5\n"
               "6,Drilling 400 mm bore hole,m,30,1,30\n"
               "7,Lowering slotted borewell screen pipe,m,30,1,30\n"
               "8,Pea gravel packing around borewell pipe,cum,2,1,2\n"
               "9,Borewell cleaning with air compressor,h,8,1,8\n"
               "10,PVC vent pipe with fittings,m,10,1,10\n"
               "11,Man hole cover with frame,no,1,1,1\n"
               "12,PVC coated steel foot rest,no,1,1,1\n").encode()
    result = build_handoff(content, "rwh.csv", "RWH")
    rows = result["activities"]
    assert result["status"] == "ready"
    assert [row["activity_class"] for row in rows[2:5]] == ["FILTER_MEDIA"] * 3
    assert [row["predecessors"] for row in rows[2:5]] == [["A002"], ["A003"], ["A004"]]
    assert [row["activity_class"] for row in rows[5:9]] == [
        "BOREWELL_DRILLING", "BOREWELL_COMPLETION", "BOREWELL_COMPLETION", "BOREWELL_COMPLETION"]
    assert [row["predecessors"] for row in rows[6:9]] == [["A006"], ["A007"], ["A008"]]
    assert rows[9]["activity_class"] == "PLUMBING"
    assert rows[10]["activity_class"] == "MANHOLE"
    assert rows[11]["activity_class"] == "ACCESSORY"


def test_rwh_footing_precedes_walls_and_tank_accessories():
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation for tank,cum,100,1,100\n"
               "2,Plain cement concrete up to plinth,cum,10,1,10\n"
               "3,Steel reinforcement for RCC walls and footing,kg,100,1,100\n"
               "4,Centering and shuttering for footing and walls,sqm,30,1,30\n"
               ",RCC M30 concrete in foundation and wall,,,,\n"
               "5,In foundation/Footing,cum,5,1,5\n"
               "5a,In Wall/Columns/Beams/Slab,cum,7,1,7\n"
               "G,Bore - Well (2 in each Tank),,,,\n"
               "1,Drilling borewell,m,30,1,30\n"
               "2,Lowering borewell slotted screen pipe,m,30,1,30\n"
               "3,PVC coated steel foot rest,no,2,1,2\n"
               "4,Pea gravel packing around borewell pipe,cum,2,1,2\n"
               "5,SITC of vent pipe with fittings,m,10,1,10\n"
               "6,Man hole cover with frame,no,1,1,1\n").encode()
    result = build_handoff(content, "rwh.csv", "RWH")
    rows = result["activities"]
    assert result["status"] == "ready"
    assert rows[4]["activity_class"] == rows[5]["activity_class"] == "RCC"
    assert rows[4]["location"] == "FOUNDATION"
    assert rows[5]["location"] == "TANK"
    assert rows[4]["predecessors"] == ["A003", "A004"]
    assert rows[5]["predecessors"] == ["A005"]
    assert rows[6]["predecessors"] == ["A002"]
    assert rows[8]["activity_class"] == "ACCESSORY"
    assert rows[8]["location"] == "TANK"
    assert rows[8]["predecessors"] == ["A006"]
    assert rows[10]["location"] == "BOREWELL"
    assert rows[10]["predecessors"] == ["A006"]
    assert rows[11]["location"] == "TANK"
    assert rows[11]["predecessors"] == ["A006"]


def test_scheduler_export_uses_arpit_classes_ids_and_source_rates():
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Filling available excavated earth in trenches,cum,2,3,6\n"
               "2,Earth work excavation by mechanical means,cum,10,,\n"
               "3,Providing PCC 1:4:8,cum,2,5,10\n"
               "4,RCC M30 in foundation/footing,cum,2,7,14\n"
               "5,RCC M30 in walls/columns/beams/slab,cum,3,8,24\n").encode()
    document = build_handoff(content, "dsr.csv", "RWH")
    teammate = scheduler_handoff(document)
    rows = teammate["activities"]
    assert teammate["project_type"] == "RAIN_WATER_HARVESTING"
    assert [row["activity_id"] for row in rows] == ["A01", "A02", "A03", "A04", "A05"]
    assert [row["activity_class"] for row in rows] == [
        "EXCAVATION_MECHANICAL", "PCC_LEAN", "RCC_FOOTING", "RCC_SUPERSTRUCTURE", "BACKFILLING"]
    assert rows[0]["rate"] is None
    assert rows[2]["rate"] == 7
    assert rows[3]["predecessors"] == ["A03"]
    assert rows[4]["predecessors"] == ["A04"]
    assert rows[0]["unit"] == "cum"


def test_scheduler_export_distinguishes_gravel_placed_over_boulders():
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Stone boulders in recharge pit,cum,5,1,5\n"
               "2,Gravels in recharge pit over boulders,cum,5,1,5\n"
               "3,Coarse sand in recharge pit over gravel,cum,5,1,5\n").encode()
    rows = scheduler_handoff(build_handoff(content, "rwh.csv", "RWH"))["activities"]
    assert [row["activity_class"] for row in rows] == [
        "GRAVEL_FILL_BOULDER", "GRAVEL_FILL_GRAVEL", "GRAVEL_FILL_SAND"]


def test_scheduler_export_rejects_unmapped_rwh_work_instead_of_guessing():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Testing and commissioning of RWH,no,1,2,2\n"
    document = build_handoff(content, "rwh.csv", "RWH")
    assert document["status"] == "ready"
    with pytest.raises(ValueError, match="No teammate activity class for A001"):
        scheduler_handoff(document)


def test_rwh_accessories_do_not_wait_for_later_borewell_work():
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Drilling borewell,m,30,1,30\n"
               "2,Slotted borewell screen pipe,m,30,1,30\n"
               "3,Borewell man hole cover,no,1,1,1\n"
               "4,Pea gravel packing around borewell pipe,cum,2,1,2\n"
               "5,Borewell vent pipe,m,10,1,10\n"
               "6,Borewell cleaning with air compressor,h,8,1,8\n").encode()
    rows = build_handoff(content, "rwh.csv", "RWH")["activities"]
    assert rows[2]["predecessors"] == ["A002"]
    assert rows[4]["predecessors"] == ["A004"]


def test_consecutive_parent_headings_are_preserved():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n,Water retaining tank,,,,\n,Foundation civil work,,,,\n1,Earth work excavation,cum,10,2,20\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert result["activities"][0]["normalized_description"] == (
        "Water retaining tank — Foundation civil work — Earth work excavation")


def test_mep_dependency_tracks_are_parallel():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Excavation of sewer trench,cum,10,2,20\n2,Laying DWC sewer pipe,m,10,3,30\n3,Excavation of storm water trench,cum,10,2,20\n4,Laying RCC NP3 storm pipe,m,10,3,30\n5,Road reinstatement after trenching,sqm,10,5,50\n"
    result = build_handoff(content, "mep.csv", "MEP")
    rows = result["activities"]
    assert rows[1]["predecessors"] == ["A001"]
    assert rows[3]["predecessors"] == ["A003"]
    assert rows[4]["predecessors"] == ["A002", "A004"]
    assert result["status"] == "ready"


def test_mep_backfill_beats_pipe_context_and_reinstatement_waits_for_every_track():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Excavation of sewer trench,cum,10,2,20\n2,Laying DWC sewer pipe,m,10,3,30\n3,Backfilling of sewer pipe trench,cum,10,2,20\n4,Excavation of HDPE pressure pipeline,cum,10,2,20\n5,Laying HDPE pressure pipe,m,10,3,30\n6,Backfilling of HDPE pressure pipe trench,cum,10,2,20\n7,Road reinstatement,sqm,10,5,50\n"
    rows = build_handoff(content, "mep.csv", "MEP")["activities"]
    assert rows[2]["activity_class"] == rows[5]["activity_class"] == "BACKFILL"
    assert rows[2]["predecessors"] == ["A002"]
    assert rows[5]["predecessors"] == ["A005"]
    assert rows[6]["predecessors"] == ["A003", "A006"]


def test_stp_plant_room_finishes_follow_structure_and_masonry():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation for tank,cum,10,2,20\n2,PCC below raft,cum,2,3,6\n3,RCC tank wall,cum,2,4,8\n4,Brick work in plant room,cum,2,5,10\n5,Painting of plant room,sqm,5,2,10\n"
    rows = build_handoff(content, "stp.csv", "STP")["activities"]
    assert rows[3]["predecessors"] == ["A003"]
    assert rows[4]["predecessors"] == ["A004"]


def test_stp_tank_structure_follows_foundation_pcc():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Excavation in foundation,cum,10,2,20\n2,PCC in foundation,cum,2,3,6\n3,RCC tank walls,cum,2,4,8\n"
    rows = build_handoff(content, "stp.csv", "STP")["activities"]
    assert rows[1]["predecessors"] == ["A001"]
    assert rows[2]["predecessors"] == ["A002"]


def test_rwh_borewell_is_independent_of_tank_chain():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation for tank,cum,10,2,20\n2,Plain cement concrete tank base,cum,2,3,6\n3,Borewell drilling,m,30,10,300\n4,Testing and commissioning of RWH,no,1,5,5\n"
    rows = build_handoff(content, "rwh.csv", "RWH")["activities"]
    assert rows[2]["predecessors"] == []
    assert rows[3]["predecessors"] == ["A002", "A003"]


def test_rwh_borewell_completion_waits_for_drilling():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Borewell drilling to 30 m depth,m,30,10,300\n2,Slotted pipe and borewell completion,m,30,5,150\n3,Testing and commissioning of RWH,no,1,5,5\n"
    rows = build_handoff(content, "rwh.csv", "RWH")["activities"]
    assert rows[0]["activity_class"] == "BOREWELL_DRILLING"
    assert rows[1]["activity_class"] == "BOREWELL_COMPLETION"
    assert rows[1]["predecessors"] == ["A001"]
    assert rows[2]["predecessors"] == ["A002"]


def test_mobilisation_precedes_independent_work_fronts():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Site mobilisation,ls,1,10,10\n2,Earth work excavation for tank,cum,10,2,20\n3,Borewell drilling,m,30,10,300\n"
    rows = build_handoff(content, "rwh.csv", "RWH")["activities"]
    assert rows[1]["predecessors"] == ["A001"]
    assert rows[2]["predecessors"] == ["A001"]


def test_duplicate_item_number_is_reviewed_without_dropping_rows():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n1,PCC foundation,cum,2,3,6\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert len(result["activities"]) == 2
    assert "DUPLICATE_BOQ_ITEM_ID" in {issue["code"] for issue in result["issues"]}


def test_zero_quantity_is_retained_but_not_scheduled():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,0,2,0\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert result["activities"][0]["quantity"] == 0
    assert result["activities"][0]["schedulable"] is False
    assert result["status"] == "ready"


def test_zero_item_number_remains_a_source_id():
    book = Workbook()
    sheet = book.active
    sheet.append(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"])
    sheet.append([0, "Earth work excavation", "cum", 10, 2, 20])
    stream = io.BytesIO()
    book.save(stream)
    result = build_handoff(stream.getvalue(), "stp.xlsx", "STP")
    assert result["activities"][0]["boq_item_id"] == "0"


def test_uncached_excel_amount_formula_requires_explicit_review():
    book = Workbook()
    sheet = book.active
    sheet.append(["Item", "Description", "Unit", "Quantity", "Rate", "Amount"])
    sheet.append([1, "Earth work excavation", "cum", 10, 2, "=D2*E2"])
    stream = io.BytesIO()
    book.save(stream)
    content = stream.getvalue()
    initial = build_handoff(content, "formula.xlsx", "STP")
    assert initial["status"] == "needs_review"
    assert initial["activities"][0]["source_values"]["amount"] == "=D2*E2"
    assert initial["activities"][0]["source"]["cells"]["quantity"] == "D2"
    assert "UNCACHED_FORMULA" in {issue["code"] for issue in initial["issues"]}
    fixed = build_handoff(content, "formula.xlsx", "STP", decisions=[{
        "activity_id": "A001", "amount": 20, "reviewer": "Planner"
    }])
    assert fixed["status"] == "ready"


def test_negative_source_quantity_blocks_handoff():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,-10,2,-20\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert result["status"] == "needs_review"
    assert "NEGATIVE_VALUE" in {issue["code"] for issue in result["issues"]}


def test_cost_only_surcharge_is_not_scheduled_and_value_is_preserved():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n2,Extra lift surcharge for excavation,cum,10,1,10\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert result["status"] == "ready"
    assert result["activities"][1]["activity_class"] == "COST_ONLY"
    assert result["activities"][1]["schedulable"] is False
    assert result["activities"][1]["amount"] == 10


def test_missing_quantity_is_visible_and_blocks_ready_export():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,,2,\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert len(result["activities"]) == 1
    assert result["status"] == "needs_review"
    assert result["activities"][0]["schedulable"] is False
    assert "MISSING_QUANTITY" in [issue["code"] for issue in result["issues"]]


def test_numbered_row_with_all_numeric_cells_blank_is_not_lost():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,,,,\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert len(result["activities"]) == 1
    assert result["activities"][0]["boq_item_id"] == "1"
    assert result["status"] == "needs_review"


def test_item_ten_does_not_turn_unpriced_item_one_into_a_parent():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,,,,\n10,PCC foundation,cum,2,3,6\n"
    result = build_handoff(content, "stp.csv", "STP")
    assert [row["boq_item_id"] for row in result["activities"]] == ["1", "10"]


def test_override_resolves_unknown_class_without_changing_source_description():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Install custom recharge assembly,no,1,10,10\n"
    initial = build_handoff(content, "rwh.csv", "RWH")
    assert initial["status"] == "needs_review"
    assert "PLUMBING" in initial["allowed_classes"]
    assert "SEWER_PIPE" not in initial["allowed_classes"]
    corrected = build_handoff(content, "rwh.csv", "RWH", decisions=[{
        "activity_id": "A001", "activity_class": "PLUMBING", "reviewer": "Planner"
    }])
    assert corrected["status"] == "ready"
    assert corrected["activities"][0]["original_description"] == "Install custom recharge assembly"
    assert corrected["activities"][0]["activity_class"] == "PLUMBING"
    assert corrected["decisions"][0]["reviewer"] == "Planner"


def test_numeric_source_error_can_be_corrected_but_original_stays_auditable():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,unknown,2,\n"
    initial = build_handoff(content, "stp.csv", "STP")
    assert initial["status"] == "needs_review"
    fixed = build_handoff(content, "stp.csv", "STP", decisions=[{
        "activity_id": "A001", "quantity": 10, "reviewer": "Planner"
    }])
    assert fixed["status"] == "ready"
    assert fixed["activities"][0]["quantity"] == 10
    assert fixed["activities"][0]["source_values"]["quantity"] == "unknown"


def test_incompatible_unit_and_project_class_block_ready_export():
    bad_unit = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,sqm,10,2,20\n"
    result = build_handoff(bad_unit, "stp.csv", "STP")
    assert "INCOMPATIBLE_UNIT" in {issue["code"] for issue in result["issues"]}
    wrong_type = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Laying DWC sewer pipe,m,10,2,20\n"
    result = build_handoff(wrong_type, "rwh.csv", "RWH")
    assert "UNSUPPORTED_CLASS" in {issue["code"] for issue in result["issues"]}


def test_mep_pipe_requires_matching_track():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Laying DWC sewer pipe,m,10,2,20\n"
    result = build_handoff(content, "mep.csv", "MEP", decisions=[{
        "activity_id": "A001", "location": "STORM", "reviewer": "Planner"
    }])
    assert result["status"] == "needs_review"
    assert "REVIEW_LOCATION" in {issue["code"] for issue in result["issues"]}


def test_unknown_location_does_not_silently_drop_dependencies():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n2,PCC tank base,cum,2,3,6\n"
    result = build_handoff(content, "stp.csv", "STP", decisions=[{
        "activity_id": "A002", "location": "MOON", "reviewer": "Planner"
    }])
    assert result["status"] == "needs_review"
    assert "REVIEW_LOCATION" in {issue["code"] for issue in result["issues"]}


def test_reviewer_can_attach_predecessor_without_changing_source():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n2,PCC tank base,cum,2,3,6\n"
    result = build_handoff(content, "stp.csv", "STP", decisions=[{
        "activity_id": "A002", "predecessors": [], "reviewer": "Planner", "reason": "Separate work front"
    }])
    assert result["status"] == "ready"
    assert result["activities"][1]["predecessors"] == []
    assert result["decisions"][0]["changes"]["predecessors"] == []


def test_predecessor_override_rejects_unknown_ids_and_cycles():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n2,PCC tank base,cum,2,3,6\n"
    for predecessors, message in [(["MISSING"], "Invalid predecessor"), (["A002"], "cycle")]:
        with pytest.raises(ValueError, match=message):
            build_handoff(content, "stp.csv", "STP", decisions=[{
                "activity_id": "A001", "predecessors": predecessors, "reviewer": "Planner"
            }])


def test_cost_only_row_cannot_receive_a_predecessor():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n2,Extra lift surcharge,cum,10,1,10\n"
    with pytest.raises(ValueError, match="Cost-only"):
        build_handoff(content, "stp.csv", "STP", decisions=[{
            "activity_id": "A002", "predecessors": ["A001"], "reviewer": "Planner"
        }])


def test_csv_export_matches_json_activity_fields():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n"
    result = build_handoff(content, "stp.csv", "STP")
    csv_rows = list(csv.DictReader(io.StringIO(handoff_csv(result))))
    assert csv_rows[0]["project_type"] == "STP"
    assert csv_rows[0]["activity_id"] == result["activities"][0]["activity_id"]
    assert json.loads(csv_rows[0]["predecessors"]) == []


def test_same_source_and_rules_produce_identical_handoff():
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n"
    first = build_handoff(content, "stp.csv", "STP")
    second = build_handoff(content, "stp.csv", "STP")
    assert first == second


def test_web_handoff_preview_and_research_gate(monkeypatch):
    monkeypatch.delenv("BUILDFLOW_RESEARCH_MODE", raising=False)
    client = create_app().test_client()
    response = client.post("/api/handoff/preview", data={
        "project_type": "STP", "file": (io.BytesIO(workbook_bytes()), "tender.xlsx")
    })
    assert response.status_code == 200
    assert response.json["project_type"] == "STP"
    assert client.get("/").status_code == 200
    assert b"BOQ activity handoff" in client.get("/").data
    assert client.get("/normalize").status_code == 404


def test_default_workbench_cannot_enable_external_ai(monkeypatch):
    monkeypatch.delenv("BUILDFLOW_RESEARCH_MODE", raising=False)
    client = create_app().test_client()
    response = client.post("/api/analyze", data={"sample_id": "stp", "use_llm_fallback": "true"})
    assert response.status_code == 200
    assert response.json["project"]["use_llm_fallback"] is False
    assert next(event for event in response.json["trace"] if event["tool"] == "llm_reader")["status"] == "skipped"


def test_web_export_requires_ready_handoff():
    client = create_app().test_client()
    bad = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Unclear work,no,1,2,2\n"
    blocked = client.post("/api/handoff/export.json", data={
        "project_type": "STP", "file": (io.BytesIO(bad), "bad.csv")
    })
    assert blocked.status_code == 422
    good = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,1,2,2\n"
    exported = client.post("/api/handoff/export.csv", data={
        "project_type": "STP", "file": (io.BytesIO(good), "good.csv")
    })
    assert exported.status_code == 200
    assert "A001" in exported.get_data(as_text=True)


def test_web_scheduler_export_matches_teammate_shape():
    client = create_app().test_client()
    assert b"Download scheduler input JSON" in client.get("/").data
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation by mechanical means,cum,10,,\n"
               "2,Providing PCC 1:4:8,cum,2,5,10\n").encode()
    response = client.post("/api/handoff/export.teammate.json", data={
        "project_type": "RWH", "file": (io.BytesIO(content), "rwh.csv")
    })
    assert response.status_code == 200
    document = response.get_json()
    assert document["project_type"] == "RAIN_WATER_HARVESTING"
    assert [row["activity_id"] for row in document["activities"]] == ["A01", "A02"]
    assert [row["activity_class"] for row in document["activities"]] == [
        "EXCAVATION_MECHANICAL", "PCC_LEAN"]
    assert document["activities"][0]["rate"] is None


def test_reviewed_rwh_boq_runs_partner_schedule_and_cashflow_pipeline():
    client = create_app().test_client()
    page = client.get("/")
    assert b"Continue to schedule &amp; cash flow" in page.data
    content = ("Item,Description,Unit,Quantity,Rate,Amount\n"
               "1,Earth work excavation by mechanical means,cum,10,2,20\n"
               "2,Providing PCC 1:4:8,cum,2,5,10\n").encode()
    response = client.post("/api/handoff/schedule", data={
        "project_type": "RWH", "file": (io.BytesIO(content), "rwh.csv"),
        "start_date": "2026-09-28", "workweek_days": "6",
        "cashflow": json.dumps({"retention_pct": 5, "payment_lag_months": 1}),
    })
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert result["project_type"] == "RAIN_WATER_HARVESTING"
    assert [row["activity_class"] for row in result["activities"]] == [
        "EXCAVATION_MECHANICAL", "PCC_LEAN"]
    assert result["activities"][1]["predecessors"] == ["A01"]
    assert result["cost_summary"]["total_work_value"] == 30
    assert result["monthly"]
    assert result["_handoff"]["source_sha256"]
    assert result["_reports"]["costs"]["priced"] == 2


def test_review_decision_is_bound_to_uploaded_source_hash():
    client = create_app().test_client()
    content = b"Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n"
    response = client.post("/api/handoff/preview", data={
        "project_type": "STP", "file": (io.BytesIO(content), "stp.csv"),
        "source_sha256": "0" * 64,
        "decisions": json.dumps([{"activity_id": "A001", "quantity": 20,
                                  "amount": 40, "reviewer": "Planner"}]),
    })
    assert response.status_code == 400
    assert "source" in response.json["error"].lower()


def test_cli_handoff_writes_same_json_contract(tmp_path):
    source = tmp_path / "boq.csv"
    source.write_text("Item,Description,Unit,Quantity,Rate,Amount\n1,Earth work excavation,cum,10,2,20\n")
    output = tmp_path / "activities.json"
    done = subprocess.run([sys.executable, "-m", "buildflow.cli", "handoff", str(source),
                           "--project-type", "STP", "--output", str(output)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    document = json.loads(output.read_text())
    assert document["status"] == "ready"
    assert document["activities"][0]["activity_id"] == "A001"


def test_cli_scheduler_format_writes_teammate_json(tmp_path):
    source = tmp_path / "rwh.csv"
    source.write_text("Item,Description,Unit,Quantity,Rate,Amount\n"
                      "1,Earth work excavation by mechanical means,cum,10,,\n"
                      "2,Providing PCC 1:4:8,cum,2,5,10\n")
    output = tmp_path / "teammate.json"
    done = subprocess.run([sys.executable, "-m", "buildflow.cli", "handoff", str(source),
                           "--project-type", "RWH", "--teammate-format", "--output", str(output)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    document = json.loads(output.read_text())
    assert document["activities"][1]["predecessors"] == ["A01"]
