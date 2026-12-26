"""Module 4 — the packing area.

The packing team (head and members) records each run against one of the
client's channels — VIP, Shopee, TikTok, Lazada or Walk-in: who packed it and
who helped, which products and how many, and any damage spotted while packing.
A run takes the products from the team's own packing stock (packing_service).
A packing member sees and records the runs of their own team only.  Then the
run is either DISBURSED (handed straight to the customer / VIP / walk-in /
another team) or DELIVERED TO THE LOGISTICS / COURIER with a tracking number.
"""
from datetime import date, timedelta
from itertools import zip_longest

from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   url_for)

import db
import next_step
import packing_service as svc
import services
from security import can, current_user, is_super_admin, module_required

packing_bp = Blueprint("packing", __name__)


def _packers():
    """Everyone who can be named as the packer on a run."""
    return [u for u in db.read("users") if u.get("active", True) and svc.can_raise(u)]


def _picks_packer(user):
    """Only the Super Admin records packing on someone else's behalf; a
    packer's runs are always recorded under their own account."""
    return is_super_admin(user)


def _can_cancel(user):
    return svc.sees_every_team(user)


def _run_or_404(run_id):
    """The run, for someone who may open it: a packing member's own team."""
    run = db.get("packing_runs", run_id)
    if not run:
        abort(404)
    if not svc.may_open_run(current_user(), run):
        abort(403)
    return run


def _run_row(r):
    status = services.packing_status(r)
    return {
        "id": r["id"], "run_code": r.get("run_code"),
        "channel": r.get("channel"), "packer_name": r.get("packer_name"),
        "pack_date": r.get("pack_date"), "order_ref": r.get("order_ref"),
        "status": status,
        "badge": services.PACKING_BADGE.get(status, "badge-muted"),
        "total_qty": r.get("total_qty"), "damaged_qty": r.get("damaged_qty"),
        "item_count": len(r.get("items", [])),
        "items": r.get("items", []),
        "courier": r.get("courier"), "tracking_no": r.get("tracking_no"),
        "handed_to": r.get("handed_to"), "parcel_count": r.get("parcel_count"),
        "dispatch_notes": r.get("dispatch_notes"),
        "handed_at": services.fmt_dt(r.get("handed_at")),
        "packed_at": services.fmt_dt(r.get("packed_at")),
        "created_at": services.fmt_dt(r.get("created_at")),
        "remarks": r.get("remarks"),
        "sales_order_id": r.get("sales_order_id"),
        "stock_released": r.get("stock_released"),
        "team_name": r.get("team_name"), "assistants": r.get("assistants") or [],
        "materials": r.get("materials") or [],
        "packing_request_id": r.get("packing_request_id"),
    }


def _period(key):
    today = date.today()
    if key == "today":
        return today.isoformat(), today.isoformat()
    if key == "week":
        return (today - timedelta(days=today.weekday())).isoformat(), today.isoformat()
    if key == "month":
        return today.replace(day=1).isoformat(), today.isoformat()
    return "", ""


@packing_bp.route("/")
@module_required("packing")
def index():
    user = current_user()
    period = request.args.get("period") or "today"
    date_from, date_to = _period(period)
    runs = sorted(svc.visible_runs(user),
                  key=lambda x: x.get("created_at", ""), reverse=True)
    waiting = [_run_row(r) for r in runs if r.get("status") == "Packed"]
    in_progress = [_run_row(r) for r in runs if r.get("status") == "In Progress"]
    recent = [_run_row(r) for r in runs if services.is_dispatched(r)][:50]
    return render_template(
        "packing/index.html", waiting=waiting, in_progress=in_progress,
        recent=recent, period=period, to_pack=svc.to_pack(user),
        teams=svc.my_teams(user), no_team=svc.NO_TEAM, today=services.today_iso(),
        channels=svc.my_channels(user),
        summary=services.packing_summary(runs, date_from, date_to))


def _typed_lines(form, fields):
    """Repeated form fields -> one dict per line."""
    columns = [form.getlist(name) for name in fields.values()]
    return [dict(zip(fields, row)) for row in zip_longest(*columns, fillvalue="")]


LINE_FIELDS = {"product_id": "product_id", "qty": "qty", "damaged_qty": "damaged_qty",
               "notes": "line_notes"}
MATERIAL_FIELDS = {"material_id": "material_id", "qty": "material_qty"}


def _from_request(user):
    """/new?request=… or ?order=…: what is left to pack of a packing request
    or a confirmed sales order, filled in."""
    order = db.get("sales_orders", request.args.get("order"))
    if order and order.get("status") == "Confirmed":
        channel = request.args.get("channel") or ""
        return {"channel": channel if channel in svc.my_channels(user) else "", "sales_order_id": str(order["id"])}, [
            {"product_id": str(pid), "qty": "%.10g" % row["left"], "damaged_qty": "", "notes": ""}
            for pid, row in svc.order_figures(order).items() if row["left"] > 0]
    asked = db.get("packing_requests", request.args.get("request"))
    if not asked or asked.get("status") not in svc.COUNTED or not svc.may_open_request(user, asked):
        return {"channel": request.args.get("channel") or ""}, []
    lines = [{"product_id": str(l["item_id"]), "qty": "%.10g" % l["not_packed"], "damaged_qty": "", "notes": ""}
             for l in svc.progress(asked)["lines"] if l["not_packed"] > 0]
    return {"channel": asked["channel"], "packing_request_id": str(asked["id"]),
            "order_ref": (asked.get("order_refs") or "")[:120]}, lines


@packing_bp.route("/new", methods=["GET", "POST"])
@module_required("packing")
def new():
    user = current_user()
    form, start, used, helpers = request.form, 0, [], []
    if request.method == "POST":
        lines = _typed_lines(form, LINE_FIELDS)
        used = _typed_lines(form, MATERIAL_FIELDS)
        helpers = form.getlist("assistant_id")
        # "Packed by" is the logged-in packer; only the Super Admin may name
        # another packer (whatever a form posts).
        packer_id = user["id"]
        if _picks_packer(user) and form.get("packer_id"):
            packer_id = form.get("packer_id")
        order_raw = (form.get("sales_order_id") or "").strip()

        run, err = svc.pack_now(
            form.get("channel") or "", packer_id,
            [l for l in lines if l["product_id"]], user["id"],
            pack_date=form.get("pack_date") or services.today_iso(),
            order_ref=form.get("order_ref") or "",
            sales_order_id=order_raw or None,
            remarks=form.get("remarks") or "", assistants=helpers, materials=used,
            packing_request_id=form.get("packing_request_id") or None)
        if not err:
            flash("Packed: %s item(s) for %s (%s). Next, disburse it or hand "
                  "it to the courier." % (services.fmt_qty(run.get("total_qty")),
                                          run.get("channel"), run.get("run_code")),
                  "success")
            return redirect(url_for("packing.detail", run_id=run["id"]))
        flash(err, "error")
        start = 3
    else:
        form, lines = _from_request(user)
        if form.get("packing_request_id") or form.get("sales_order_id") and form["channel"]:
            start = 1                   # the platform is known; ask who helped

    orders = svc.confirmed_orders()
    teams = svc.my_teams(user)
    # What each team holds, for the pickers of this page.
    held = {t["id"]: svc.stock_of(t["id"]) for t in teams}
    data = {}
    for t in teams:
        stock = {kind: {str(i): q for (k, i), q in held[t["id"]].items() if k == kind and q > 0}
                 for kind in (svc.PRODUCT, svc.MATERIAL)}
        for channel in t["channels"]:
            data[channel] = dict(stock, team=t["name"], id=t["id"])
    pickable = {p["id"]: p for p in services.sellable_products()}
    for o in orders:                    # an order may still hold an archived one
        for it in o.get("items") or []:
            product = db.get("products", it.get("product_id"))
            if product:
                pickable.setdefault(product["id"], dict(product, label=services.product_label(product)))
    packed = svc.packed_for_requests()      # once, for every request listed
    return render_template(
        "packing/new.html", products=list(pickable.values()), data=data,
        channels=svc.my_channels(user), all_channels=services.PACKING_CHANNELS,
        no_team=svc.NO_TEAM, teams=teams, packers=_packers(),
        members=[(t, [u for u in svc.members(t["id"]) if _picks_packer(user) or u["id"] != user["id"]])
                 for t in teams],
        materials=svc.packaging_materials(), picks_packer=_picks_packer(user),
        asked=[dict(r, progress=svc.progress(r, packed))
               for r in svc.visible_requests(user, svc.linkable_requests())],
        orders=orders, today=services.today_iso(), form=form, helpers=helpers,
        lines=lines, used=[u for u in used if u["material_id"]], me=user, start=start)


@packing_bp.route("/<int:run_id>")
@module_required("packing")
def detail(run_id):
    run, user = _run_or_404(run_id), current_user()
    asked = db.get("packing_requests", run.get("packing_request_id")) if run.get("packing_request_id") else None
    team_id = run.get("team_id") or (svc.team_for_channel(run.get("channel")) or {}).get("id")
    return render_template(
        "packing/detail.html", page_next=next_step.packing_run(run, asked, user), run=_run_row(run), asked=asked,
        may_open_request=bool(asked) and svc.may_open_request(user, asked),
        helpers={a.get("user_id") for a in run.get("assistants") or []},
        teammates=[u for u in svc.members(team_id) if u["id"] != run.get("packer_id")],
        former=svc.former_helpers(run, team_id),
        track=services.packing_track(run),
        created_by=services.user_name(run.get("created_by")),
        dispatched_by=services.user_name(run.get("dispatched_by")),
        can_cancel=_can_cancel(user),
        qr_text=services.packing_qr_text(run))


@packing_bp.route("/<int:run_id>/packed", methods=["POST"])
@module_required("packing")
def packed(run_id):
    _run_or_404(run_id)
    run, err = svc.mark_packed(run_id, user_id=current_user()["id"])
    if err:
        flash(err, "error")
    else:
        flash("Run %s packed — %s item(s) ready to go out."
              % (run.get("run_code"), services.fmt_qty(run.get("total_qty"))),
              "success")
    return redirect(url_for("packing.detail", run_id=run_id))


@packing_bp.route("/<int:run_id>/assistants", methods=["POST"])
@module_required("packing")
def assistants(run_id):
    _run_or_404(run_id)
    run, err = svc.set_assistants(run_id, request.form.getlist("assistant_id"), current_user())
    names = ", ".join(a["name"] for a in (run or {}).get("assistants") or [])
    flash(err or ("Assistants of %s: %s." % (run["run_code"], names) if names
                  else "%s has no assistants." % run["run_code"]), "error" if err else "success")
    return redirect(url_for("packing.detail", run_id=run_id))


@packing_bp.route("/<int:run_id>/dispatch", methods=["GET", "POST"])
@module_required("packing")
def dispatch(run_id):
    run = _run_or_404(run_id)
    if run.get("status") != "Packed":
        flash("Only a packed run can be disbursed or handed to the courier.",
              "error")
        return redirect(url_for("packing.detail", run_id=run_id))
    form = request.form
    if request.method == "POST":
        updated, err = services.dispatch_packing_run(
            run_id, form.get("dispatch_type") or "", form.get("handed_to") or "",
            user_id=current_user()["id"], courier=form.get("courier") or "",
            tracking_no=form.get("tracking_no") or "",
            parcel_count=form.get("parcel_count"),
            notes=form.get("dispatch_notes") or "")
        if not err:
            flash("Run %s: %s." % (updated.get("run_code"),
                                   updated.get("status").lower()), "success")
            return redirect(url_for("packing.detail", run_id=run_id))
        flash(err, "error")
    return render_template("packing/dispatch.html", run=_run_row(run),
                           types=services.DISPATCH_TYPES,
                           couriers=services.COURIERS, form=form,
                           start=1 if request.method == "POST" else 0)


@packing_bp.route("/<int:run_id>/cancel", methods=["POST"])
@module_required("packing")
def cancel(run_id):
    if not _can_cancel(current_user()):
        abort(403)
    run, err = svc.cancel_packing_run(run_id, user_id=current_user()["id"])
    if err:
        flash(err, "error")
        return redirect(url_for("packing.detail", run_id=run_id))
    if run.get("sales_order_id"):
        flash("Run %s cancelled. Its pieces stay set aside for SO-%s. Any packing materials it used went back; "
              "damaged pieces stay written off." % (run.get("run_code"), run["sales_order_id"]), "success")
    else:
        flash("Run %s cancelled. What it took out went back; damaged pieces stay "
              "written off." % run.get("run_code"), "success")
    return redirect(url_for("packing.index"))


@packing_bp.route("/history")
@module_required("packing")
def history():
    """Every run, filterable by channel and status — the full record (a
    packing member: of their team)."""
    user = current_user()
    runs = svc.visible_runs(user)
    channel = request.args.get("channel") or ""
    status = request.args.get("status") or ""
    if channel:
        runs = [r for r in runs if r.get("channel") == channel]
    if status:
        runs = [r for r in runs if services.packing_status(r) == status]
    runs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return render_template(
        "packing/history.html", runs=[_run_row(r) for r in runs],
        channels=svc.my_channels(user) or services.PACKING_CHANNELS, channel=channel, status=status,
        statuses=["In Progress", "Packed", services.DISPATCH_DISBURSED,
                  services.DISPATCH_COURIER, "Cancelled"],
        leaderboard=svc.top_packers() if can(user, "packing_monitor") else [])


@packing_bp.route("/<int:run_id>/slip")
@module_required("packing")
def slip(run_id):
    run = _run_or_404(run_id)
    return render_template("packing/slip.html", run=run,
                           packed_at=services.fmt_dt(run.get("packed_at")))
