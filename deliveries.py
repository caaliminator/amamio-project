"""Delivery and Distribution blueprint."""
from flask import (Blueprint, flash, redirect, render_template, request, url_for)

import db
import packing_service
import services
from security import module_required

deliveries_bp = Blueprint("deliveries", __name__)


@deliveries_bp.route("/")
@module_required("deliveries")
def index():
    deliveries = sorted(db.read("deliveries"),
                        key=lambda d: d.get("id", 0), reverse=True)
    rows, orders = [], {o["id"]: o for o in db.read("sales_orders")}
    runs_of, brought_by = {}, {}                # {order id: rows}, each table read once
    for r in db.read("packing_runs"):
        runs_of.setdefault(r.get("sales_order_id"), []).append(r)
    for d in deliveries:
        brought_by.setdefault(d.get("sales_order_id"), []).append(d)
    for d in deliveries:
        row = dict(d)
        row["badge"] = services.DELIVERY_BADGE.get(d.get("status"), "badge-muted")
        order = orders.get(d.get("sales_order_id")) if d.get("status") in ("Scheduled", "In Transit") else None
        known = (runs_of.get(order["id"], []), brought_by[order["id"]]) if order else ()
        # Packed in several runs: ask which of them this delivery brings.
        runs = packing_service.runs_to_arrive(order, *known) if order else []
        picked = packing_service.runs_brought(order, d["id"], *known) if len(runs) > 1 else []
        row["runs"] = [dict(r, picked=r["id"] in picked) for r in runs] if len(runs) > 1 else []
        rows.append(row)
    return render_template("deliveries/index.html", deliveries=rows,
                           statuses=services.DELIVERY_STATUSES)


@deliveries_bp.route("/<int:id>/update", methods=["POST"])
@module_required("deliveries")
def update(id):
    status = request.form.get("status")
    driver = request.form.get("driver")
    notes = request.form.get("notes")
    confirmed = request.form.get("confirmed") == "1"
    delivery, err = services.update_delivery(id, status=status, driver=driver,
                                             confirmed=confirmed, notes=notes,
                                             runs=request.form.getlist("run_id") if request.form.get("ask_runs") else None)
    flash(err or "Delivery #%d updated." % id, "error" if err else "success")
    if not err and status in ("Delivered", "Cancelled"):
        order = db.get("sales_orders", delivery.get("sales_order_id"))
        if order and order.get("status") == "Confirmed":
            why = packing_service.order_waits_for(order)
            if why:
                flash("Order #%d stays open: %s." % (order["id"], ", and ".join(why)), "success")
    return redirect(url_for("deliveries.index"))
