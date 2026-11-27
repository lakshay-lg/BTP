"""Read paired residential source schedules for the published timeline view."""
import csv
from collections import Counter
from datetime import date, datetime


# Keys select trusted local files and their printed date conventions.
PROJECTS = {
    "cumbum": ("Cumbum G+2 house", "ijarcset_cumbum_g2_residential_msp_schedule.csv", "%Y-%m-%d", "Tamil Nadu"),
    "rgmcet": ("RGMCET G+2 house", "rgmcet_g2_primavera_schedule.csv", "%Y-%m-%d", "Andhra Pradesh"),
    "amravati": ("Amravati bungalow", "ijcrt_amravati_g1_bungalow_schedule.csv", "%Y-%m-%d", "Maharashtra"),
    "chickballapur": ("Chickballapur G+3 duplex", "ijirt_chickballapur_g3_residential_msp_schedule.csv", "%a %d-%m-%y", "Karnataka"),
    "indraprastha": ("Indraprastha Greens, Block E", "ijariit_indraprastha_g7_apartment_msp_schedule.csv", "%a %m/%d/%y", "Gujarat"),
}

INDIAN = frozenset(PROJECTS)
for key, title, country, filename in [
    ("brickly-house", "Brickly house and garage", "Poland", "brickly_140m2_house"),
    ("brickly-flat", "Brickly apartment renovation", "Poland", "brickly_55m2_apartment_renovation"),
    ("malang", "Malang Type 36 house", "Indonesia", "ub_malang_batako_house_t36"),
    ("bali", "Bali Ananti apartment", "Indonesia", "uajy_bali_ananti_apartment"),
    ("pathuk", "Pathuk flats", "Indonesia", "uajy_yogyakarta_rusun_pathuk_4f"),
    ("morada", "Forest Residence (5-storey)", "Brazil", "ufsc_florianopolis_morada_bosque"),
    ("araguari", "16-Unit Condominium, Araguari", "Brazil", "ufu_araguari_16unit_condo"),
]:
    PROJECTS[key] = (title, filename + "_schedule.csv", "%Y-%m-%d", country)


def selected_projects(scope):
    if scope not in {"india", "mixed"}:
        raise ValueError("Choose India only or Mixed")
    return {k: v for k, v in PROJECTS.items() if scope == "mixed" or k in INDIAN}



def published_schedule(directory, project):
    title, filename, date_format, state = PROJECTS[project]

    def read_date(raw):
        return datetime.strptime(raw, date_format).date() if raw else None

    rows = []
    dates = []
    with (directory / filename).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        has_links = "Predecessors" in (reader.fieldnames or ())
        for record in reader:
            start = read_date(record.get("Start_Date"))
            finish = read_date(record.get("Finish_Date"))
            dates.extend(day for day in (start, finish) if day)
            rows.append(dict(
                id=record.get("Task_ID") or record.get("Activity_ID") or record["Stage_ID"],
                name=record.get("Task_Name") or record.get("Activity_Name") or record["Stage_Name_EN"],
                phase=record.get("WBS_Section") or record.get("WBS_Phase") or record.get("WBS") or record.get("Section") or record.get("WBS_Stage") or record.get("WBS_Discipline"),
                duration=record.get("Duration_Days") or record.get("Planned_Duration_Days") or record.get("Duration_Workdays"),
                relation=record.get("Relationship_Type"), stage_lag=record.get("Lag_After_Days"),
                work_item=record.get("Work_Item_No"),
                start=start, finish=finish, predecessors=record.get("Predecessors"),
                milestone=record.get("Row_Type") == "Milestone" or record.get("Is_Milestone") == "True",
                summary="summary" in record.get("Row_Type", "").lower(),
            ))

    ticks = []
    monthly_starts = []
    if dates:
        first, last = min(dates), max(dates)
        origin = first.replace(day=1)
        months = (last.year-origin.year)*12 + last.month-origin.month + 1
        def boundary(i):
            index = origin.month - 1 + i
            return date(origin.year + index // 12, index % 12 + 1, 1)

        days = (boundary(months) - origin).days
        starts = Counter(row["start"].replace(day=1) for row in rows
                         if row["start"] and not row["summary"] and not row["milestone"])
        monthly_starts = [(boundary(i), starts[boundary(i)]) for i in range(months)]
        stride = max(1, (months + 7) // 8)
        ticks = [(boundary(i).strftime("%b %Y"), 100*(boundary(i)-origin).days/days)
                 for i in range(0, months, stride)]
        for row in rows:
            day = row["start"] or row["finish"]
            if day:
                row["left"] = 100 * (day - origin).days / days
            if row["start"] and row["finish"]:
                row["width"] = 100 * ((row["finish"] - row["start"]).days + 1) / days

    return dict(title=title, filename=filename, state=state, rows=rows, ticks=ticks, has_links=has_links,
                months=monthly_starts, peak=max((n for _, n in monthly_starts), default=0),
                first=min(dates, default=None), last=max(dates, default=None),
                partial=any(not (r["start"] and r["finish"]) and not r["milestone"] for r in rows))
