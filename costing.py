"""Batch Cost & Income: what each finished batch cost, what it could earn, and
the settings behind it.  The figures come from ``costing_service``."""
from datetime import date, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import charts
import costing_service as cs
import db
import production_service as ps
import services
import settings_service
from security import current_user, is_admin, module_required

costing_bp = Blueprint("costing", __name__)

COLORS = {"Cost": "var(--plat-tiktok)", "Possible income": "var(--plat-shopee)",
          "Planned": "var(--plat-other)", "Made": "var(--plat-lazada)"}
# The charts show the latest batches; the list below them shows all.
CHART_BATCHES = 12


def _day(value):
    try:
        return date.fromisoformat((value or "").strip()).isoformat()
    except ValueError:
        return ""


@costing_bp.route("/")
@module_required("costing")
def index():
    date_from, date_to = _day(request.args.get("from")), _day(request.args.get("to"))
    family = request.args.get("product") or ""
    every = cs.finished_batches()         # once: the filter lists every product
    rows = cs.within(every, date_from, date_to, family)
    recent = list(reversed(rows[:CHART_BATCHES]))

    def short(batch_no):        # "BMR-2026-0004" is too long under a column
        return (batch_no or "—").replace("BMR-", "", 1)

    money = charts.grouped_columns(
        [{"label": short(r["batch_no"]), "values": {"Cost": r["total_cost"], "Possible income": r["income"]}}
         for r in recent], ("Cost", "Possible income"), COLORS,
        label="Cost and possible income of each batch")
    output = charts.grouped_columns(
        [{"label": short(r["batch_no"]), "values": {"Planned": r["planned"], "Made": r["made"]}}
         for r in recent], ("Planned", "Made"), COLORS, money=False, unit="pcs",
        label="Planned and made pieces of each batch")
    families = sorted({r["family"] for r in every if r["family"]})
    today = date.today()
    return render_template(
        "costing/index.html", rows=rows, totals=cs.totals(rows), parts=cs.breakdown(rows),
        parts_chart=charts.hbars(cs.breakdown(rows), "label", "amount", color=COLORS["Cost"]),
        money_chart=money, output_chart=output, colors=COLORS, shown=len(recent),
        families=families, family=family, date_from=date_from, date_to=date_to,
        month_start=today.replace(day=1).isoformat(),
        quarter_ago=(today - timedelta(days=90)).isoformat(), today=today.isoformat(),
        suggestions=cs.price_suggestions())


@costing_bp.route("/batch/<int:batch_id>")
@module_required("costing")
def batch(batch_id):
    rec = ps.get_batch(batch_id)
    if not rec:
        abort(404)
    if rec.get("status") != ps.COMPLETED:
        flash("Batch %s is not finished yet, so it has no cost." % rec["batch_no"], "error")
        return redirect(url_for("costing.index"))
    row = cs.costing_of(rec)
    parts = cs.breakdown([row])
    return render_template(
        "costing/batch.html", rec=rec, c=row, parts=parts,
        parts_chart=charts.hbars(parts, "label", "amount", color=COLORS["Cost"]),
        channels=cs.channel_income(row), correctable=cs.CORRECTABLE,
        basis_words={key: words for key, _, words in settings_service.LABOR_BASES},
        changes=[dict(ch, at=services.fmt_dt(ch.get("changed_at")), label=dict(cs.CORRECTABLE).get(ch.get("field"), ch.get("field")))
                 for ch in reversed(rec.get("cost_changes") or [])],
        suggestions=[s for s in cs.price_suggestions() if s["batch_id"] == rec["id"]])


@costing_bp.route("/batch/<int:batch_id>/correct", methods=["POST"])
@module_required("costing")
def correct(batch_id):
    if not ps.get_batch(batch_id):
        abort(404)
    rec, err = cs.correct_costs(
        batch_id, {field: request.form.get(field) for field, _ in cs.CORRECTABLE},
        current_user(), note=request.form.get("note"))
    flash(err or "Costs of batch %s corrected. The old amounts are kept below." % rec["batch_no"],
          "error" if err else "success")
    return redirect(url_for("costing.batch", batch_id=batch_id))


@costing_bp.route("/price/<int:product_id>", methods=["POST"])
@module_required("costing")
def apply_price(product_id):
    """A suggested selling price takes effect only when an admin says so."""
    if not is_admin(current_user()):
        abort(403)
    price = services._to_float(request.form.get("price"))
    if price <= 0:
        flash("Enter the new selling price.", "error")
        return redirect(url_for("costing.index"))
    product, err = services.save_product({"price": price}, product_id, may_price=True)
    flash(err or "%s now sells for %s." % (product["name"], services.fmt_peso(product["price"])),
          "error" if err else "success")
    return redirect(url_for("costing.index"))


@costing_bp.route("/settings", methods=["GET", "POST"])
@module_required("costing_settings")
def settings():
    form = request.form
    if request.method == "POST":
        # Only what the form holds is saved, and nothing unless all of it is
        # right.
        values = {key: form.get(key) for key in (
            settings_service.HONEY_KG_PER_LITER, settings_service.LABOR_BASIS,
            settings_service.LABOR_RATE) if key in form}
        if any("fee_" + ch in form for ch in settings_service.FEE_CHANNELS):
            saved = settings_service.get(settings_service.MARKETPLACE_FEES) or {}
            values[settings_service.MARKETPLACE_FEES] = {
                ch: form.get("fee_" + ch, saved.get(ch)) for ch in settings_service.FEE_CHANNELS}
        errors = [err for _, err in (settings_service.CLEANERS[k](v) for k, v in values.items()) if err]
        if not errors:
            for key, value in values.items():
                settings_service.save(key, value, current_user()["id"])
            flash("Costing settings saved. Batches already finished keep their cost.", "success")
            return redirect(url_for("costing.settings"))
        for err in errors:
            flash(err, "error")
    fees = settings_service.get(settings_service.MARKETPLACE_FEES) or {}
    changed = [r for r in db.read("settings") if r.get("key") in settings_service.CLEANERS
               and r.get("updated_at")]
    last = max(changed, key=lambda r: r["updated_at"]) if changed else None
    return render_template(
        "costing/settings.html", form=form, bases=settings_service.LABOR_BASES,
        honey=settings_service.honey_kg_per_liter(),
        basis=settings_service.get(settings_service.LABOR_BASIS),
        rate=settings_service.get(settings_service.LABOR_RATE), fees=fees,
        channels=settings_service.FEE_CHANNELS,
        changed_by=services.user_name(last["updated_by"]) if last else "",
        changed_at=services.fmt_dt(last["updated_at"]) if last else "")
