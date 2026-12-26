"""Expenses: what was spent, by week, month or year, and the form for money
spent outside a purchase order.  The figures come from ``expenses_service``."""
import os

from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   send_file, url_for)

import charts
import db
import expenses_service as svc
import services
import uploads
import xlsx
from security import can, current_user, module_required

expenses_bp = Blueprint("expenses", __name__)

# Ten categories are too many to tell apart by colour: six keep a colour of
# their own, the rest share one.  The bars and the table name all ten.
REST = "All others"
COLORS = {svc.RAW: "var(--plat-shopee)", svc.PACKAGING: "var(--plat-tiktok)",
          svc.LABOR: "var(--plat-lazada)", svc.TRANSPORT: "var(--plat-shopify)",
          svc.EQUIPMENT: "var(--plat-vip)", svc.UTILITIES: "var(--plat-walk-in)",
          REST: "var(--plat-other)"}


def _chart(report):
    """(stacked columns, the series in them)."""
    columns, used = [], set()
    for p in report["periods"]:
        stack = {}
        for name, amount in p["by_category"].items():
            series = name if name in COLORS else REST
            stack[series] = stack.get(series, 0) + amount
        used |= set(stack)
        columns.append({"label": p["label"], "net": p["total"], "by_platform": stack})
    series = [s for s in COLORS if s in used]
    return charts.stacked_columns(columns, series, COLORS, label="Expenses per period"), series


def _source_url(line):
    """Where a line comes from, or '' when this user can't open it."""
    user = current_user()
    if line["source"] == "expense":
        return url_for("expenses.detail", expense_id=line["source_id"])
    if line["source"] == "po" and can(user, "po_view"):
        return url_for("purchasing.detail", po_id=line["source_id"])
    if line["source"] == "maintenance" and line["source_id"] and can(user, "assets"):
        return url_for("assets.detail", asset_id=line["source_id"])
    return ""


@expenses_bp.route("/")
@module_required("expenses")
def index():
    f = svc.clean_filters(request.args)
    report = svc.report(f)
    chart, series = _chart(report)
    kept = {"category": f["category"] or None}
    if f["custom"]:
        kept.update({"from": f["from"].isoformat(), "to": f["to"].isoformat()})

    def link(endpoint="expenses.index", **changes):
        return url_for(endpoint, **{**kept, "by": f["by"], **changes})

    return render_template(
        "expenses/index.html", f=f, r=report, grains=svc.GRAINS, categories=svc.CATEGORIES,
        chart=chart, series=series, colors=COLORS, rest=REST, link=link,
        lines=[dict(l, url=_source_url(l), source_label=svc.SOURCES[l["source"]]) for l in report["lines"]],
        bars=charts.hbars(sorted(report["categories"], key=lambda c: -c["total"]), "name", "total",
                          color=COLORS[svc.RAW], wide_labels=True),
        voided=sorted((e for e in db.read("expenses") if e.get("voided")),
                      key=lambda e: e.get("voided_at") or "", reverse=True))


@expenses_bp.route("/export.csv")
@module_required("expenses")
def export_csv():
    f = svc.clean_filters(request.args)
    r = svc.report(f)
    table = [["Category"] + [p["label"] for p in r["periods"]] + ["Total", "Period before"]]
    table += [[c["name"]] + c["cells"] + [c["total"], c["previous"]] for c in r["categories"]]
    table.append(["Total"] + [p["total"] for p in r["periods"]] + [r["total"], r["previous"]])
    lines = [["Date", "Category", "Description", "Qty", "Unit", "Amount", "Paid to", "Source", "Reference"]]
    lines += [[l["date"], l["category"], l["description"], l["qty"], l["unit"], l["amount"],
               l["payee"], svc.SOURCES[l["source"]], l["reference"]] for l in r["lines"]]
    return xlsx.download([("Expenses by %s" % f["by"], table), ("Every line", lines)],
                         "expenses-%s-to-%s" % (f["from"], f["to"]), fmt="csv")


@expenses_bp.route("/new", methods=["GET", "POST"])
@module_required("expenses")
def new():
    form, start = request.form, 0
    if request.method == "POST":
        row, err = svc.add_expense(form, current_user(), request.files.get("receipt"))
        if not err:
            flash("%s for %s added to %s." % (services.fmt_peso(row["amount"]), row["description"],
                                              row["category"]), "success")
            return redirect(url_for("expenses.detail", expense_id=row["id"]))
        flash(err, "error")
        if form.get("category") in svc.CATEGORIES and (form.get("description") or "").strip():
            start = 1
    payees = sorted({e["payee"] for e in db.read("expenses") if e.get("payee")}, key=str.lower)
    return render_template("expenses/new.html", form=form, start=start, today=services.today_iso(),
                           oldest=svc.OLDEST.isoformat(),
                           categories=[(c, svc.CATEGORY_HINTS[c]) for c in svc.CATEGORIES], payees=payees)


def _expense_or_404(expense_id):
    return db.get("expenses", expense_id) or abort(404)


@expenses_bp.route("/<int:expense_id>")
@module_required("expenses")
def detail(expense_id):
    row = _expense_or_404(expense_id)
    return render_template("expenses/detail.html", e=row, recorded_by=services.user_name(row.get("recorded_by")),
                           recorded_at=services.fmt_dt(row.get("created_at")),
                           voided_by=services.user_name(row.get("voided_by")),
                           voided_at=services.fmt_dt(row.get("voided_at")))


@expenses_bp.route("/<int:expense_id>/void", methods=["POST"])
@module_required("expenses")
def void(expense_id):
    _expense_or_404(expense_id)
    _, err = svc.void_expense(expense_id, request.form.get("reason"), current_user())
    flash(err or "Expense voided. It no longer counts in the report.", "error" if err else "success")
    return redirect(url_for("expenses.detail", expense_id=expense_id))


@expenses_bp.route("/<int:expense_id>/receipt")
@module_required("expenses")
def receipt(expense_id):
    """The receipt (picture or PDF) of an expense."""
    row = _expense_or_404(expense_id)
    path = uploads.picture_path("expenses", row.get("receipt_file"))
    if not path:
        abort(404)
    return send_file(path, max_age=3600,
                     mimetype="application/pdf" if row.get("receipt_kind") == "pdf" else "image/jpeg",
                     download_name=row.get("receipt_name") or os.path.basename(path))
