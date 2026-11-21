"""Monthly INR cash flow for the dated, priced portion of a residential BOQ."""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .boq_source import decimal_value
from .planner_review import split_value


ZERO = Decimal(0)
PAISA = Decimal("0.01")
DAY = timedelta(days=1)


def money(value):
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Terms:
    start: date
    week: int
    lag: int
    retention: Decimal
    release: date | None
    cost: Decimal | None

    @classmethod
    def read(cls, fields):
        start = date.fromisoformat(fields["start"])
        week = int(fields["week"])
        lag = int(fields["lag"])
        retention = decimal_value(fields["retention"])
        cost = decimal_value(fields.get("cost"))
        release = (
            date.fromisoformat(fields["release"]) if fields.get("release") else None
        )
        if week not in (5, 6, 7) or lag < 0:
            raise ValueError(
                "Choose a 5, 6 or 7 day week and a nonnegative payment delay."
            )
        if (
            retention is None
            or not ZERO <= retention <= 100
            or cost is not None
            and cost < 0
        ):
            raise ValueError(
                "Retention must be between 0 and 100%. Cost must be nonnegative."
            )
        if release and release < start:
            raise ValueError("Retention release precedes project start.")
        return cls(start, week, lag, retention, release, cost)


def working_date(start, offset, week):
    while start.weekday() >= week:
        start += DAY
    weeks, remainder = divmod(start.weekday() + offset, week)
    return start + timedelta(days=weeks * 7 + remainder - start.weekday())


def month_end(day):
    return day.replace(day=monthrange(day.year, day.month)[1])


def month_shares(start, finish, duration, value, week):
    """Round cumulative earned value so monthly shares sum to the priced package."""
    spent_days = 0
    previous = ZERO
    cursor = start
    while cursor <= finish:
        last = min(month_end(cursor), finish)
        weeks, remainder = divmod((last - cursor).days + 1, 7)
        spent_days += weeks * week + sum(
            (cursor.weekday() + i) % 7 < week for i in range(remainder)
        )
        cumulative = money(value * spent_days / duration)
        yield cursor.replace(day=1), cumulative - previous
        previous = cumulative
        if last == finish:
            break
        cursor = last + DAY


def forecast(result, terms, *, source_inr, rates=None):
    """Each priced input row enters the monthly ledger or the undated balance once."""
    rates = rates or {}
    if set(rates) - {row["id"] for row in result["rows"]}:
        raise ValueError("An INR rate refers to an unknown source row.")
    amounts = defaultdict(Decimal)
    totals = {"dated": ZERO, "undated": ZERO, "unpriced": 0}
    nodes = result["graph"]["nodes"]
    valuation = {}
    for row in result["rows"]:
        rid = row["id"]
        amount = None
        basis = "INR price needed"
        if rid in rates:
            rate = decimal_value(rates[rid])
            if rate is None or rate < 0 or row["quantity"] is None:
                raise ValueError(
                    f"{rid} needs a valid quantity and a nonnegative INR rate."
                )
            amount = rate * row["quantity"]
            basis = "Entered INR rate × source quantity"
        elif source_inr and row.get("currency", "") in ("", "INR", "₹"):
            amount = row["amount"]
            if amount is not None:
                basis = "BOQ value"
        if amount is None:
            totals["unpriced"] += 1
            timing = "Unpriced"
        else:
            amount = money(amount)
            parts = row.get("parts") or [dict(activity=row.get("activity"), quantity=1)]
            shares = split_value(amount, [p["quantity"] for p in parts])
            labels = []
            for part, share in zip(parts, shares):
                activity = part["activity"]
                if activity in nodes:
                    amounts[activity] += share
                    totals["dated"] += share
                    labels.append(activity)
                else:
                    totals["undated"] += share
                    labels.append("Awaiting schedule or allocation")
            timing = ", ".join(dict.fromkeys(labels))
        valuation[rid] = dict(amount=amount, basis=basis, timing=timing)

    ledger = defaultdict(
        lambda: dict(work=ZERO, receipts=ZERO, held=ZERO, released=ZERO)
    )
    for aid, amount in amounts.items():
        node = nodes[aid]
        start = working_date(terms.start, int(node["es"]), terms.week)
        finish = working_date(terms.start, int(node["ef"]) - 1, terms.week)
        for month, value in month_shares(
            start, finish, node["duration"], amount, terms.week
        ):
            ledger[month]["work"] += value

    retained = ZERO
    last_payment = None
    for month, entry in sorted(ledger.items()):
        payment = month_end(month) + timedelta(days=terms.lag)
        held = money(entry["work"] * terms.retention / 100)
        entry["held"] = held
        retained += held
        ledger[payment.replace(day=1)]["receipts"] += entry["work"] - held
        last_payment = payment
    if retained and terms.release:
        if terms.release < last_payment:
            raise ValueError(
                f"Choose a retention release date on or after the last payment ({last_payment})."
            )
        release = ledger[terms.release.replace(day=1)]
        release["receipts"] += retained
        release["released"] += retained
        retained = ZERO

    months = []
    receipts = balance = funding = cost_total = cumulative_work = ZERO
    if ledger:
        month, last = terms.start.replace(day=1), max(ledger)
        while month <= last:
            entry = ledger[month]
            receipts += entry["receipts"]
            cumulative_work += entry["work"]
            cost = net = None
            if terms.cost is not None:
                # Round cumulative cost to avoid drift across monthly certificates.
                new_cost = money(cumulative_work * terms.cost / 100)
                cost = new_cost - cost_total
                cost_total = new_cost
                net = entry["receipts"] - cost
                balance += net
                funding = max(funding, -balance)
            months.append(
                dict(
                    **entry,
                    month=month,
                    cost=cost,
                    net=net,
                    balance=balance if net is not None else None,
                )
            )
            if month == last:
                break
            month = month_end(month) + DAY
    chart_max = max(
        (
            abs(r[k])
            for r in months
            for k in ("work", "receipts", "cost")
            if r[k] is not None
        ),
        default=ZERO,
    ) or Decimal(1)
    return dict(
        **totals,
        known=totals["dated"] + totals["undated"],
        months=months,
        receipts=receipts,
        retained=retained,
        funding=funding if terms.cost is not None else None,
        valuation=valuation,
        chart_max=chart_max,
    )
