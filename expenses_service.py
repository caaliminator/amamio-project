"""Expenses: everything the business spent, by week, month or year.

Three sources are joined, each peso once:

    purchase orders   issued and not cancelled, on the day they were approved,
                      each line under its own category; freight and labor in
                      theirs, other fees under Other, tax and discount shared
                      over the lines by amount
    maintenance       the cost on the equipment maintenance log, unless its
                      parts were bought on a PO
    expenses          typed in here

Supplier payments are left out (they pay the POs), and so are the costs of
batches (the same materials being used).
"""
from datetime import date, timedelta

import db
import platform_service
import services
import uploads
from services import _to_float

RAW, PACKAGING, CLEANING, OFFICE = ("Raw materials", "Packaging",
                                    "Cleaning & production supplies", "Office supplies")
LABOR, UTILITIES, TRANSPORT = "Labor", "Utilities", "Transport & freight"
EQUIPMENT, FEES, OTHER = "Equipment & maintenance", "Marketplace fees", "Other"
CATEGORIES = [RAW, PACKAGING, CLEANING, OFFICE, LABOR, UTILITIES, TRANSPORT,
              EQUIPMENT, FEES, OTHER]
CATEGORY_HINTS = {
    RAW: "Fruit, honey, coffee bought without a PO", PACKAGING: "Jars, pouches, seals, boxes",
    CLEANING: "Dishwashing liquid, gloves, sponges", OFFICE: "Paper, ink, pens",
    LABOR: "Wages and helpers", UTILITIES: "Electricity, water, internet",
    TRANSPORT: "Couriers, fuel, freight", EQUIPMENT: "Repairs, tools, spare parts",
    FEES: "Shopee, TikTok, Lazada fees", OTHER: "Anything else",
}
_BUDGET = {"Raw materials": RAW, "Packaging": PACKAGING, "Production supplies": CLEANING,
           "Office supplies": OFFICE, "Equipment / repair": EQUIPMENT, "Other": OTHER}
_MATERIAL = {"raw": RAW, "packaging": PACKAGING, "cleaning": CLEANING, "office": OFFICE}

GRAINS = [("week", "Week"), ("month", "Month"), ("year", "Year")]
MAX_PERIODS = 120
OLDEST = date(2000, 1, 1)       # an earlier year is a typing mistake
SOURCES = {"po": "Purchase order", "maintenance": "Maintenance", "expense": "Typed in"}


# --- Expenses typed in --------------------------------------------------------
def _text(value, limit):
    return " ".join((value or "").split())[:limit]


def _day(value):
    try:
        return date.fromisoformat((value or "").strip()[:10])
    except ValueError:
        return None


def _positive(value):
    """A typed number: None when blank, -1 when it isn't one above zero."""
    text = str(value if value is not None else "").replace(",", "").replace("₱", "").strip()
    if not text:
        return None
    number = _to_float(text, -1.0)
    return number if 0 < number < 1e10 else -1.0


@db.atomic
def add_expense(form, user, receipt=None):
    """Save one expense from the form.  Returns (expense, error)."""
    spent_on = _day(form.get("spent_on"))
    if not spent_on:
        return None, "Enter the date it was spent."
    if spent_on > date.today():
        return None, "The date can't be in the future."
    if spent_on < OLDEST:
        return None, "Check the date: the year %d is too long ago." % spent_on.year
    if form.get("category") not in CATEGORIES:
        return None, "Choose a category."
    description = _text(form.get("description"), 160)
    if not description:
        return None, "Say what it was for."
    amount, qty = _positive(form.get("amount")), _positive(form.get("qty"))
    if amount is None or amount < 0 or round(amount, 2) <= 0:
        return None, "Enter the total amount, more than zero."
    if qty is not None and qty < 0:
        return None, "The quantity must be more than zero, or left blank."
    attachment, err = uploads.read_attachment(receipt)
    if err:
        return None, err
    row = db.insert("expenses", {
        "spent_on": spent_on.isoformat(), "category": form["category"],
        "description": description, "qty": qty, "unit": _text(form.get("unit"), 20),
        "amount": round(amount, 2), "payee": _text(form.get("payee"), 120),
        "reference": _text(form.get("reference"), 80),
        "notes": (form.get("notes") or "").strip()[:600],
        "receipt_file": "", "receipt_kind": "", "receipt_name": "",
        "recorded_by": user["id"], "created_at": services.now_iso(),
        "voided": False, "void_reason": "", "voided_by": None, "voided_at": None})
    if attachment:
        row = db.update("expenses", row["id"], {
            "receipt_file": uploads.save_attachment("expenses", "expense-%d" % row["id"], attachment),
            "receipt_kind": attachment["kind"], "receipt_name": attachment["name"]})
    return row, None


def void_expense(expense_id, reason, user):
    """Take an expense out of the report; the record and its reason stay.
    Returns (expense, error)."""
    row = db.get("expenses", expense_id)
    if not row:
        return None, "Expense not found."
    if row.get("voided"):
        return None, "This expense was already voided."
    reason = _text(reason, 300)
    if not reason:
        return None, "Say why it is voided."
    return db.update("expenses", row["id"], {
        "voided": True, "void_reason": reason, "voided_by": user["id"],
        "voided_at": services.now_iso()}), None


# --- The lines of the report ----------------------------------------------------
def _po_category(line, pr_items, materials):
    """What the request said it was for, else what kind of material it is."""
    asked = (pr_items.get(line.get("pr_item_id")) or {}).get("budget_category")
    if asked in _BUDGET:
        return _BUDGET[asked]
    material = materials.get(line.get("material_id"))
    return _MATERIAL.get(services.material_category(material), OTHER) if material else OTHER


def _po_lines(pos, requests, materials):
    for po in pos:
        day = (po.get("approved_at") or "")[:10]
        items = po.get("items") or []
        pr = requests.get(po.get("purchase_request_id")) or {}
        pr_items = {i.get("item_id"): i for i in pr.get("items") or []}
        base = {"date": day, "source": "po", "source_id": po["id"],
                "reference": "PO %s" % (po.get("po_no") or po["id"]),
                "payee": po.get("supplier_name") or ""}
        goods = sum(_to_float(i.get("amount")) for i in items)
        # Tax and discount belong to the goods: shared by amount, the last
        # line taking the odd centavo.
        total = round(goods - _to_float(po.get("discount")) + _to_float(po.get("tax")), 2)
        left = total
        priced = [i for i in items if _to_float(i.get("amount")) > 0]
        for n, i in enumerate(priced):
            amount = left if n == len(priced) - 1 else round(total * _to_float(i["amount"]) / goods, 2)
            left = round(left - amount, 2)
            yield dict(base, category=_po_category(i, pr_items, materials), amount=amount,
                       description=i.get("description") or "Item",
                       qty=_to_float(i.get("qty")) or None, unit=i.get("unit") or "")
        for key, category, words in (("freight", TRANSPORT, "Freight"), ("labor", LABOR, "Labor"),
                                     ("other_fees", OTHER, "Other fees")):
            if _to_float(po.get(key)) > 0:
                yield dict(base, category=category, amount=round(_to_float(po[key]), 2),
                           description=words, qty=None, unit="")


MAINTENANCE_DONE = ("In Progress", "Completed")


def maintenance_spend(logs):
    return round(sum(l["amount"] for l in _maintenance_lines(logs)), 2)


def _maintenance_lines(logs):
    for log in logs:
        # Scheduled or overdue work has not been paid for yet.
        if log.get("status") not in MAINTENANCE_DONE or log.get("parts_on_po") \
                or _to_float(log.get("cost")) <= 0:
            continue
        yield {"date": (log.get("performed_on") or "")[:10], "source": "maintenance",
               "source_id": log.get("asset_id"), "reference": log.get("asset_name") or "Equipment",
               "category": EQUIPMENT, "amount": round(_to_float(log["cost"]), 2),
               "description": log.get("description") or log.get("type") or "Maintenance",
               "qty": None, "unit": "", "payee": log.get("performed_by") or ""}


def _typed_lines(rows):
    for e in rows:
        if not e.get("voided"):
            yield {"date": e.get("spent_on") or "", "source": "expense", "source_id": e["id"],
                   "reference": e.get("reference") or "", "category": e.get("category") or OTHER,
                   "amount": _to_float(e.get("amount")), "description": e.get("description") or "",
                   "qty": e.get("qty"), "unit": e.get("unit") or "", "payee": e.get("payee") or ""}


def all_lines():
    """Every peso spent, once, newest first.  POs count as they do on the
    supplier's ledger: a cancelled one is taken off whole, even when part of
    it came in, and one closed short stays at its full amount."""
    import purchasing_service as pur
    pos = [p for p in pur.issued_orders() if p.get("status") != pur.PO_CANCELLED]
    rows = list(_po_lines(pos, {r["id"]: r for r in db.read("purchase_requests")},
                          {m["id"]: m for m in db.read("raw_materials")}))
    rows += _maintenance_lines(db.read("maintenance_logs"))
    rows += _typed_lines(db.read("expenses"))
    rows = [r for r in rows if _day(r["date"])]
    rows.sort(key=lambda r: (r["date"], r["source"], r["source_id"] or 0), reverse=True)
    return rows


# --- Periods ---------------------------------------------------------------------
def _start(day, grain):
    if grain == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if grain == "month" else day.replace(month=1, day=1)


def _next(start, grain):
    if grain == "week":
        return start + timedelta(days=7)
    if grain == "month":
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start.replace(year=start.year + 1)


def _back(start, grain, count):
    for _ in range(count):
        start = _start(start - timedelta(days=1), grain)
    return start


def periods_between(first, last, grain):
    """Every week / month / year touching the dates, empty ones too."""
    out, start = [], _start(first, grain)
    while start <= last:
        key, label = platform_service.period_of(start.isoformat(), grain)
        out.append({"key": key, "label": label, "start": start,
                    "end": _next(start, grain) - timedelta(days=1)})
        start = _next(start, grain)
    return out


def clean_filters(args):
    """The page's filters: grain, dates, category.  Without dates: the last
    12 weeks, 12 months or 5 years."""
    today = date.today()
    grain = args.get("by") if args.get("by") in dict(GRAINS) else "month"
    first, last = _day(args.get("from")), _day(args.get("to"))
    custom = bool(first or last)
    # A mistyped year would otherwise ask for thousands of empty weeks, or for
    # dates the calendar doesn't have: both ends are kept within reach.
    newest = date(today.year + 1, 12, 31)
    first, last = (d and min(max(d, OLDEST), newest) for d in (first, last or today))
    if first and first > last:
        first, last = last, first
    if not first:
        first = max(_back(_start(last, grain), grain, 4 if grain == "year" else 11), OLDEST)
    note = ""
    for wider in ("month", "year"):
        if len(periods_between(first, last, grain)) <= MAX_PERIODS:
            break
        if wider != grain:
            grain, note = wider, "That is a long time, so it is shown by %s." % wider
    category = args.get("category") if args.get("category") in CATEGORIES else ""
    return {"by": grain, "from": first, "to": last, "category": category,
            "custom": custom, "note": note}


def _change(now, before):
    return round(100.0 * (now - before) / before, 1) if before > 0 else None


def report(f):
    """Everything the page shows for one set of filters (clean_filters)."""
    rows = [r for r in all_lines() if not f["category"] or r["category"] == f["category"]]
    first, last = f["from"].isoformat(), f["to"].isoformat()
    shown = [r for r in rows if first <= r["date"] <= last]
    periods = periods_between(f["from"], f["to"], f["by"])
    index = {p["key"]: p for p in periods}
    for p in periods:
        p["by_category"] = {}
    for r in shown:
        p = index[platform_service.period_of(r["date"], f["by"])[0]]
        p["by_category"][r["category"]] = round(p["by_category"].get(r["category"], 0) + r["amount"], 2)
    for p in periods:
        p["total"] = round(sum(p["by_category"].values()), 2)

    # The same number of days just before.
    days = (f["to"] - f["from"]).days + 1
    prev_to = f["from"] - timedelta(days=1)
    prev_from = f["from"] - timedelta(days=days)
    earlier = [r for r in rows if prev_from.isoformat() <= r["date"] <= prev_to.isoformat()]

    def total(lines, category=None):
        return round(sum(r["amount"] for r in lines if category in (None, r["category"])), 2)

    # Every category has a row, with a zero when nothing was spent on it.
    categories = []
    for name in ([f["category"]] if f["category"] else CATEGORIES):
        now, before = total(shown, name), total(earlier, name)
        categories.append({"name": name, "total": now, "previous": before, "change": _change(now, before),
                           "cells": [p["by_category"].get(name, 0.0) for p in periods]})
    grand, before = total(shown), total(earlier)
    for c in categories:
        c["share"] = round(100.0 * c["total"] / grand, 1) if grand else 0.0
    return {"lines": shown, "periods": periods, "categories": categories, "total": grand,
            "previous": before, "change": _change(grand, before), "days": days,
            "previous_from": prev_from, "previous_to": prev_to,
            "biggest": max(categories, key=lambda c: c["total"]) if grand else None,
            "sources": [{"name": label, "total": round(sum(r["amount"] for r in shown if r["source"] == key), 2)}
                        for key, label in SOURCES.items()]}
