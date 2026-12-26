"""Material Prices: what each material costs now and cost before.  The history
is kept by ``prices_service``."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import charts
import db
import prices_service as svc
import services
from security import current_user, module_required

material_prices_bp = Blueprint("material_prices", __name__)

WITH_FEES, SUPPLIER = "With freight and fees", "Supplier's price"
COLORS = {WITH_FEES: "var(--plat-shopee)", SUPPLIER: "var(--plat-tiktok)"}


@material_prices_bp.route("/")
@module_required("material_prices")
def index():
    rows = svc.overview()
    return render_template(
        "material_prices/index.html", rows=rows, needed=svc.needed(),
        categories=[label for _, label in services.MATERIAL_CATEGORIES],
        up=sum(1 for r in rows if (r["change"] or 0) > 0),
        down=sum(1 for r in rows if (r["change"] or 0) < 0),
        no_price=sum(1 for r in rows if r["current"] is None))


@material_prices_bp.route("/<int:material_id>")
@module_required("material_prices")
def material(material_id):
    item = db.get("raw_materials", material_id)
    if not item or not services.is_purchasable(item):
        abort(404)
    rows = svc.history(material_id)
    unit = item.get("unit") or "pc"
    # Prices per another unit (it was changed since) don't share the scale.
    drawn = [r for r in rows if svc.same_unit(r.get("unit"), unit) and services._to_float(r.get("landed_price")) > 0]
    # One line is enough while no PO had freight or fees.
    names = {"landed_price": WITH_FEES, "price": SUPPLIER}
    if all(r.get("price") == r.get("landed_price") for r in drawn):
        names.pop("price")
    chart = charts.step_lines(
        [{"date": r["effective_on"], "note": r.get("reference") or svc.SOURCE_LABELS.get(r.get("source"), ""),
          "values": {name: services._to_float(r.get(key)) for key, name in names.items()}} for r in drawn],
        COLORS, end=services.today_iso(), label="Price of %s over time" % item.get("name"))
    return render_template(
        "material_prices/material.html", m=item, s=svc.summary(item, rows), chart=chart,
        legend=[(name, COLORS[name]) for name in names.values()],
        needed=[r for r in svc.needed() if r["material_id"] == material_id],
        rows=[dict(r, by=services.user_name(r["recorded_by"]) if r.get("recorded_by") else "")
              for r in reversed(svc.with_changes(rows))])


@material_prices_bp.route("/needed/<int:row_id>", methods=["POST"])
@module_required("material_prices")
def set_needed(row_id):
    """The price of one stock unit, typed for a PO line in another unit."""
    row, err = svc.set_needed_price(row_id, request.form.get("price"), current_user(),
                                    unit=request.form.get("unit"))
    if err:
        flash(err, "error")
    else:
        name = (db.get("raw_materials", row["material_id"]) or {}).get("name")
        flash("%s: %s per %s, or %s with freight and fees." % (
            name, services.fmt_peso(row["price"]), row["unit"], services.fmt_peso(row["landed_price"])), "success")
    return redirect(url_for("material_prices.index"))
