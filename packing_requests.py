"""Packing Requests: the packing team asks for the stock its orders need,
Production approves and releases it, and the team's own stock.

Both sides open these pages.  Who may ask, release, return or correct is
checked in ``packing_service`` on every action.
"""
from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   url_for)

import db
import next_step
import packing_service as svc
import services
from packing import _typed_lines
from security import current_user, module_required

packing_requests_bp = Blueprint("packing_requests", __name__)

PRODUCT_FIELDS = {"item_id": "product_id", "ordered_qty": "ordered_qty",
                  "requested_qty": "requested_qty", "reason": "reason"}
MATERIAL_FIELDS = {"item_id": "material_id", "requested_qty": "material_qty"}


def _request_or_404(request_id):
    req = db.get("packing_requests", request_id)
    if not req:
        abort(404)
    if not svc.may_open_request(current_user(), req):
        abort(403)
    return req


def _answer(result, request_id, done, doing=""):
    """Say what happened and go back to the request.  When it was refused the
    page keeps what was typed in the form that was sent (``doing``)."""
    req, err = result
    flash(err or done % req["request_no"], "error" if err else "success")
    if err and doing:
        return _page(_request_or_404(request_id), doing)
    return redirect(url_for("packing_requests.detail", request_id=request_id))


@packing_requests_bp.route("/")
@module_required("packing_requests")
def index():
    user, packed = current_user(), svc.packed_for_requests()
    rows = [dict(r, progress=svc.progress(r, packed), tone=svc.REQUEST_TONE.get(r["status"], "done"),
                 asked=sum(services._to_float(l["requested_qty"]) for l in r["items"] if l["item_type"] == svc.PRODUCT),
                 released=sum(services._to_float(l["released_qty"]) for l in r["items"] if l["item_type"] == svc.PRODUCT),
                 materials=sum(1 for l in r["items"] if l["item_type"] == svc.MATERIAL))
            for r in svc.visible_requests(user, db.read("packing_requests"))]
    waiting = sorted((r for r in rows if r["status"] in svc.STILL_OPEN),
                     key=lambda r: (r["needed_by"], r["id"]))
    done = sorted((r for r in rows if r["status"] not in svc.STILL_OPEN),
                  key=lambda r: r["id"], reverse=True)
    return render_template(
        "packing_requests/index.html", waiting=waiting, done=done, today=services.today_iso(),
        can_raise=svc.can_raise(user), can_release=svc.can_release(user),
        no_team="" if svc.my_teams(user) or not svc.can_raise(user) else svc.NO_TEAM)


@packing_requests_bp.route("/new", methods=["GET", "POST"])
@module_required("packing_requests")
def new():
    user, form = current_user(), request.form
    if not svc.can_raise(user):
        abort(403)
    products, materials, start = [], [], 0
    rest = db.get("packing_requests", request.values.get("rest")) if request.values.get("rest") else None
    if not rest or rest["status"] not in svc.COUNTED or not svc.may_use_team(user, rest["team_id"]):
        rest = None
    if rest and request.method == "GET":
        if svc.rest_asked(rest):
            flash(svc.rest_asked_text(rest), "error")
            return redirect(url_for("packing_requests.detail", request_id=rest["id"]))
        products = svc.rest_lines(rest)
        form = {"channel": rest["channel"], "order_refs": rest.get("order_refs") or ""}
    if request.method == "POST":
        products, materials = _typed_lines(form, PRODUCT_FIELDS), _typed_lines(form, MATERIAL_FIELDS)
        req, err = svc.create_request(
            user, form.get("channel") or "",
            [dict(l, item_type=svc.PRODUCT) for l in products]
            + [dict(l, item_type=svc.MATERIAL) for l in materials],
            form.get("needed_by"), form.get("order_refs") or "", form.get("notes") or "",
            rest_of=rest["id"] if rest else None)
        if not err:
            flash("%s is sent to Production." % req["request_no"] if req["status"] == svc.WAITING
                  else "%s is saved. Your team already holds everything it needs, so there is "
                       "nothing for Production to release." % req["request_no"], "success")
            return redirect(url_for("packing_requests.detail", request_id=req["id"]))
        flash(err, "error")
        start = 1
    return render_template(
        "packing_requests/new.html", form=form, start=start, rest=rest, today=services.today_iso(),
        channels=svc.my_channels(user), teams=svc.my_teams(user), no_team=svc.NO_TEAM,
        products=services.sellable_products(), materials=svc.packaging_materials(),
        lines=products, material_lines=[l for l in materials if l["item_id"]],
        reasons=svc.REASON_IDEAS,
        held={c: {str(i): q for (kind, i), q in svc.stock_of(t["id"]).items() if kind == svc.PRODUCT and q > 0}
              for t in svc.my_teams(user) for c in t["channels"]})


@packing_requests_bp.route("/<int:request_id>")
@module_required("packing_requests")
def detail(request_id):
    return _page(_request_or_404(request_id))


def _page(req, doing=""):
    """The request; ``doing``: the form that was refused, shown as typed."""
    user = current_user()
    typed = request.form if doing else {}
    is_open = req["status"] in svc.STILL_OPEN
    releases = is_open and svc.can_release(user)
    lines = []
    for l in req["items"]:
        item = services.get_item(l["item_type"], l["item_id"]) or {}
        row = dict(l, left=svc.left_to_release(l), on_hand=services._to_float(item.get("stock_qty")))
        row["give"] = min(row["left"], max(0.0, row["on_hand"]))
        row["give_text"] = "%.10g" % row["give"]
        if doing == "release" and "release_%d" % l["id"] in typed:
            row["give_text"] = typed["release_%d" % l["id"]]
            row["lot"] = typed.get("lot_%d" % l["id"])
        if releases and l["item_type"] == svc.MATERIAL:
            lots, loose = services.batch_choices(l["item_id"])
            row["lots"] = [b for b in lots if b["remaining"] > 0.0005 and b["status"] != "Expired"]
            row["loose"] = loose
        lines.append(row)
    progress = svc.progress(req)
    done = {l["item_id"]: l for l in progress["lines"]}
    # Lines whose ordered quantity can still go down: not all packed yet.
    lower = [dict(l, packed=done[l["item_id"]]["packed"],
                  typed=typed.get("ordered_%d" % l["id"]) if doing in ("ordered", "close") else None)
             for l in lines if l["item_type"] == svc.PRODUCT and done[l["item_id"]]["not_packed"] > 0
             ] if svc.can_change_ordered(user, req) else []
    own = svc.can_raise(user) and svc.may_use_team(user, req["team_id"])
    runs = [r for r in svc.visible_runs(user) if r.get("packing_request_id") == req["id"]]
    return render_template(
        "packing_requests/detail.html", page_next=next_step.packing_request(req, progress, runs, user), req=req, lines=lines, done=done, progress=progress,
        lower=lower, doing=doing, typed=typed,
        changes=[dict(c, when=services.fmt_dt(c.get("changed_at"))) for c in reversed(req.get("changes") or [])],
        tone=svc.REQUEST_TONE.get(req["status"], "done"), releases=releases, seen=svc.released_total(req),
        can_cancel=req["status"] == svc.WAITING and own,
        can_close=req["status"] == svc.PARTLY and (own or svc.can_release(user)),
        can_pack=own and req["status"] in svc.COUNTED,
        can_pack_now=svc.can_pack_now(req, progress) > 0,
        can_ask_rest=own and req["status"] == svc.RELEASED and bool(svc.rest_lines(req)),
        rest_asked=svc.rest_asked(req) if own and req["status"] == svc.RELEASED else [],
        is_open=is_open, today=services.today_iso(), waiting=svc.WAITING,
        created_at=services.fmt_dt(req.get("created_at")), decided_at=services.fmt_dt(req.get("decided_at")),
        moves=[m for m in svc.move_rows([req["team_id"]], limit=None)
               if m.get("reference") == req["request_no"]],
        runs=[dict(r, status=services.packing_status(r)) for r in reversed(runs)])


@packing_requests_bp.route("/<int:request_id>/release", methods=["POST"])
@module_required("packing_requests")
def release(request_id):
    req, form = _request_or_404(request_id), request.form
    result = svc.release(
        request_id, {l["id"]: form.get("release_%d" % l["id"]) for l in req["items"]}, current_user(),
        note=form.get("note"), lots={l["id"]: form.get("lot_%d" % l["id"]) for l in req["items"]},
        seen=form.get("seen"))
    return _answer(result, request_id, "%s: the stock is with the packing team now.", doing="release")


@packing_requests_bp.route("/<int:request_id>/reject", methods=["POST"])
@module_required("packing_requests")
def reject(request_id):
    _request_or_404(request_id)
    return _answer(svc.reject(request_id, request.form.get("reason"), current_user()),
                   request_id, "%s is rejected. The packing team was told why.", doing="reject")


def _ordered(req):
    """The ordered quantities typed on the page, by line."""
    return {l["id"]: request.form.get("ordered_%d" % l["id"]) for l in req["items"]}


@packing_requests_bp.route("/<int:request_id>/ordered", methods=["POST"])
@module_required("packing_requests")
def change_ordered(request_id):
    """Fewer are ordered than the request says."""
    req = _request_or_404(request_id)
    return _answer(svc.change_ordered(request_id, _ordered(req), request.form.get("reason"), current_user()),
                   request_id, "%s is corrected. If the team holds more than it needs now, return it "
                   "on Packing Stock.", doing="ordered")


@packing_requests_bp.route("/<int:request_id>/close", methods=["POST"])
@module_required("packing_requests")
def close(request_id):
    req = _request_or_404(request_id)
    return _answer(svc.close_rest(request_id, request.form.get("reason"), current_user(), ordered=_ordered(req)),
                   request_id, "%s is closed. The rest will not be released.", doing="close")


@packing_requests_bp.route("/<int:request_id>/cancel", methods=["POST"])
@module_required("packing_requests")
def cancel(request_id):
    _request_or_404(request_id)
    return _answer(svc.cancel_request(request_id, current_user()), request_id, "%s is cancelled.")


# --- The team's own stock ------------------------------------------------------
@packing_requests_bp.route("/stock")
@module_required("packing_requests")
def stock():
    return _stock_page(request.args.get("team"))


def _stock_page(team_id, doing=""):
    """``doing``: the form that was refused, shown open and as typed."""
    user = current_user()
    teams = svc.my_teams(user)
    if svc._role(user) != "packing_member":     # a closed team may still show its ledger
        teams = svc.teams(active_only=False)
    chosen = next((t for t in teams if str(t["id"]) == team_id), None)
    shown = [chosen] if chosen else [t for t in teams if t.get("active", True)]
    return render_template(
        "packing_requests/stock.html", teams=teams, chosen=chosen, no_team=svc.NO_TEAM,
        held=[(t, svc.stock_rows(t["id"])) for t in shown], moves=svc.move_rows([t["id"] for t in shown]),
        can_return=svc.can_raise(user), can_correct=svc.can_correct(user),
        doing=doing, typed=request.form if doing else {},
        products=services.sellable_products(), materials=svc.packaging_materials())


def _item(value):
    """'product-12' -> ('product', '12')"""
    kind, _, item_id = (value or "").partition("-")
    return kind, item_id


@packing_requests_bp.route("/stock/return", methods=["POST"])
@module_required("packing_requests")
def return_stock():
    form = request.form
    kind, item_id = _item(form.get("item"))
    move, err = svc.return_stock(form.get("team_id"), kind, item_id, form.get("qty"), current_user(),
                                 note=form.get("note"), lot_no=form.get("lot_no"))
    flash(err or "Returned %s of %s to Production." % (
        services.fmt_qty(-move["change_qty"], move["unit"]), move["item_name"]), "error" if err else "success")
    if err:
        return _stock_page(form.get("team_id"), "return")
    return redirect(url_for("packing_requests.stock", team=form.get("team_id") or None))


@packing_requests_bp.route("/stock/correct", methods=["POST"])
@module_required("packing_requests")
def correct_stock():
    form = request.form
    if not svc.can_correct(current_user()):
        abort(403)
    kind, item_id = _item(form.get("item"))
    move, err = svc.correct_stock(form.get("team_id"), kind, item_id, form.get("counted"),
                                  form.get("reason"), current_user())
    flash(err or "%s is now %s." % (move["item_name"], services.fmt_qty(move["balance_after"], move["unit"])),
          "error" if err else "success")
    if err:
        return _stock_page(form.get("team_id"), "correct")
    return redirect(url_for("packing_requests.stock", team=form.get("team_id") or None))
