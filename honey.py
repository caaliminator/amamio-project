"""Module 2 — honey containers, QR codes and the moisture / appearance check.

Honey is monitored by container.  Every container carries its own QR code
and is checked on **moisture content** and **appearance**.  The result is
**PASS** or **FAILED** only: passed honey goes to the products sold as honey,
failed honey goes to the products that can still use it.  Each container is
then allocated, kilo by kilo, to the products it went into.
"""
from flask import (Blueprint, abort, flash, jsonify, redirect, render_template,
                   request, url_for)

import charts
import db
import next_step
import services
from security import current_user, module_required

honey_bp = Blueprint("honey", __name__)

SOURCES = [
    ("Own harvest", "From Amamio's own hives"),
    ("Supplier delivery", "Bought from a supplier"),
    ("Contract beekeeper", "From a partner beekeeper"),
]


# Passed and failed honey by origin: the same two colours in both charts.
ORIGIN_SERIES = [("passed", "Passed"), ("failed", "Failed")]
ORIGIN_COLORS = {"Passed": "var(--plat-lazada)", "Failed": "var(--plat-tiktok)"}


def _row(c, reserved=None, batched=None):
    batched = services.honey_batched() if batched is None else batched
    used = batched.get(c["id"], 0.0)        # failed honey batches already took
    remaining = round(services.honey_remaining(c) - used, 3)
    available = services.honey_available(c, reserved, batched)
    return {
        "id": c["id"], "container_code": c.get("container_code"),
        "batch_ref": c.get("batch_ref"), "source": c.get("source"),
        "supplier_name": c.get("supplier_name"),
        "net_weight_kg": c.get("net_weight_kg"),
        "gross_weight_kg": c.get("gross_weight_kg"),
        "tare_weight_kg": c.get("tare_weight_kg"),
        "received_date": c.get("received_date"),
        "harvest_date": c.get("harvest_date"),
        "harvest_location": c.get("harvest_location") or "",
        "tree_type": c.get("tree_type") or "",
        "available_kg": available, "reserved_kg": round(remaining - available, 3),
        "status": c.get("status"),
        "badge": services.QC_BADGE.get(c.get("status"), "badge-muted"),
        "moisture_pct": c.get("moisture_pct"),
        "appearance": c.get("appearance"),
        "disposition": c.get("disposition"),
        "allocated_to": c.get("allocated_to"),
        "allocations": [dict(a, by=services.user_name(a.get("allocated_by")),
                             at=services.fmt_dt(a.get("allocated_at")))
                        for a in (c.get("allocations") or [])],
        "remaining_kg": remaining, "batched_kg": used,
        "qc_by": services.user_name(c.get("qc_by")),
        "qc_at": services.fmt_dt(c.get("qc_at")),
        "qc_notes": c.get("qc_notes"),
        "created_at": services.fmt_dt(c.get("created_at")),
        # Received with a delivery / on a purchase order (Receiving).
        "receiving_batch_id": c.get("receiving_batch_id"),
        "delivery_ref": (db.get("receiving_batches", c["receiving_batch_id"]) or {}).get("ref_no")
        if c.get("receiving_batch_id") else "",
        "po_id": c.get("po_id"), "po_line_no": c.get("po_line_no"),
        "po_no": (db.get("purchase_orders", c["po_id"]) or {}).get("po_no") if c.get("po_id") else "",
    }


@honey_bp.route("/")
@module_required("honey")
def index():
    # Every container; the page's tabs (To do / Passed / Failed) split them.
    # An old ?show= link still works — it is simply ignored.
    containers = sorted(db.read("honey_containers"),
                        key=lambda x: x.get("created_at", ""), reverse=True)
    reserved, batched = services.honey_reserved(), services.honey_batched()
    origins = []
    for field, title, what in (("harvest_location", "By harvest location", "Location"),
                               ("tree_type", "By tree type", "Tree type")):
        rows = services.honey_origin_report(field)
        origins.append({"title": title, "what": what, "rows": rows, "chart": charts.paired_bars(
            rows, "label", ORIGIN_SERIES, ORIGIN_COLORS, unit="kg")})
    return render_template("honey/index.html",
                           containers=[_row(c, reserved, batched) for c in containers],
                           summary=services.honey_summary(), origins=origins,
                           origin_colors=ORIGIN_COLORS,
                           routing=services.honey_product_totals())


@honey_bp.route("/new", methods=["GET", "POST"])
@module_required("honey")
def new():
    form = request.form
    if request.method == "POST":
        created, err = services.log_honey_by_hand(form, current_user()["id"])
        if created:
            flash("%d container(s) logged — print a QR label for each one."
                  % len(created), "success")
            return redirect(url_for("honey.labels", fresh=1,
                                    only=",".join(str(c["id"]) for c in created)))
        flash(err, "error")

    honey_sup, other_sup = _suppliers_by_honey()
    return render_template("honey/new.html", honey_suppliers=honey_sup,
                           other_suppliers=other_sup,
                           sources=SOURCES, today=services.today_iso(),
                           origins=services.honey_origins(),
                           form=form, start=1 if request.method == "POST" else 0)


def _suppliers_by_honey():
    """(suppliers linked to a honey item in the directory, everyone else),
    each by name — so the ones who supply honey are listed first."""
    import supplier_service
    honey_items = {m["id"] for m in db.read("raw_materials")
                   if "honey" in (m.get("name") or "").lower() and services.is_purchasable(m)}
    linked = set()
    for mid, links in supplier_service.links_by_material(supplier_service.approved_links()).items():
        if mid in honey_items:
            linked.update(l.get("supplier_id") if isinstance(l, dict) else l for l in links)
    rows = sorted(db.read("suppliers"), key=lambda s: (s.get("name") or "").lower())
    return ([s for s in rows if s["id"] in linked],
            [s for s in rows if s["id"] not in linked])


@honey_bp.route("/<int:container_id>")
@module_required("honey")
def container(container_id):
    record = db.get("honey_containers", container_id)
    if not record:
        abort(404)
    row = _row(record)
    # What the free honey could fill: every size of the product sold as honey.
    guide = []
    if row["status"] == "Pass" and row["available_kg"] > 0:
        guide = services.honey_guide(row["available_kg"])
    held = [{"id": b["id"], "batch_no": b.get("batch_no"), "kg": p.get("kg")}
            for b in db.read("batch_records") if b.get("status") == "In Progress"
            for p in b.get("honey") or [] if p.get("honey_container_id") == record["id"]]
    return render_template(
        "honey/container.html", page_next=next_step.honey(row, held, current_user()), c=row, track=services.honey_track(record),
        guide=guide, held=held, goes=services.HONEY_GOES,
        products=services.honey_products_for(record.get("status")), lost=services.HONEY_LOST,
        moisture_max=services.MOISTURE_PASS_MAX,
        qr_text=services.honey_qr_text(record))


@honey_bp.route("/<int:container_id>/qc", methods=["GET", "POST"])
@module_required("honey")
def qc(container_id):
    record = db.get("honey_containers", container_id)
    if not record:
        abort(404)
    if record.get("status") in services.QC_RESULTS:
        return redirect(url_for("honey.container", container_id=container_id))
    form = request.form
    if request.method == "POST":
        updated, err = services.record_honey_qc(
            container_id, form.get("result") or "", form.get("moisture_pct"),
            form.get("appearance") or "", notes=form.get("qc_notes") or "",
            user_id=current_user()["id"], harvest_location=form.get("harvest_location"),
            tree_type=form.get("tree_type"))
        if not err:
            flash("Container %s %s — %s."
                  % (updated.get("container_code"),
                     "PASSED" if updated.get("status") == "Pass" else "FAILED",
                     updated.get("disposition")),
                  "success" if updated.get("status") == "Pass" else "error")
            return redirect(url_for("honey.container",
                                    container_id=container_id))
        flash(err, "error")
    return render_template(
        "honey/qc.html", c=_row(record), form=form,
        appearances=services.QC_APPEARANCE,
        fail_signs=services.QC_FAIL_APPEARANCE,
        moisture_max=services.MOISTURE_PASS_MAX,
        goes=services.HONEY_GOES, origins=services.honey_origins(),
        start=1 if request.method == "POST" else 0)


@honey_bp.route("/suggest")
@module_required("honey")
def suggest():
    """Live Pass/Failed hint as the checker enters the readings."""
    return jsonify({"suggested": services.suggested_qc_result(
        request.args.get("moisture_pct"), request.args.get("appearance") or "")})


@honey_bp.route("/<int:container_id>/allocate", methods=["POST"])
@module_required("honey")
def allocate(container_id):
    record, err = services.allocate_honey_container(
        container_id, request.form.get("product") or "",
        request.form.get("kg"), user_id=current_user()["id"])
    if err:
        flash(err, "error")
    else:
        flash("Recorded: %s kg of %s %s."
              % (services.fmt_qty(request.form.get("kg")), record.get("container_code"),
                 "was lost" if request.form.get("product") == services.HONEY_LOST
                 else "went to %s" % request.form.get("product")), "success")
    return redirect(url_for("honey.container", container_id=container_id))


@honey_bp.route("/labels")
@module_required("honey")
def labels():
    containers = db.read("honey_containers")
    only = request.args.get("only")
    if only:
        wanted = set()
        for part in only.split(","):
            try:
                wanted.add(int(part))
            except ValueError:
                pass
        containers = [c for c in containers if c["id"] in wanted]
    else:
        status = request.args.get("status") or "Pending QC"
        containers = [c for c in containers if c.get("status") == status]
    return render_template("honey/labels.html",
                           containers=[_row(c) for c in containers],
                           fresh=request.args.get("fresh"))
