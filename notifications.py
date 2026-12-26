"""Notifications blueprint."""
from urllib.parse import urlsplit

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, url_for)
from werkzeug.exceptions import HTTPException
from werkzeug.routing import RequestRedirect

import additions_service
import db
import packing_service
import services
from security import can, current_user, is_admin, module_required, normalize_role

notifications_bp = Blueprint("notifications", __name__)


def may_open(user, link):
    """May this user open the page a notification or a "What's next" link
    points to?  A delivery is news for Production but not a page of theirs, a
    packer may have changed team, and old notifications may point to pages
    closed to the role."""
    try:
        endpoint, args = current_app.url_map.bind("").match(urlsplit(link or "").path, method="GET")
    except RequestRedirect:
        return True
    except HTTPException:
        return False
    view = current_app.view_functions.get(endpoint)
    module, roles = getattr(view, "module", None), getattr(view, "roles", None)
    if (module and not can(user, module)) or (roles and normalize_role(user.get("role")) not in roles):
        return False
    # Pages that check the person themselves, with no decorator to read.
    if endpoint.startswith("receiving.") and not module:
        return can(user, "receiving") or can(user, "inspection")
    if endpoint in ("additions.new_employee", "additions.new_item", "suppliers.new", "suppliers.import_file"):
        return additions_service.can_add(user)
    if endpoint == "packing_requests.new":
        return packing_service.can_raise(user)
    if endpoint in ("requests.detail", "requests.print_form"):
        req = db.get("purchase_requests", args["id"])
        return bool(req) and (is_admin(user) or req.get("requestor_id") == user["id"])
    if endpoint == "packing.detail":
        run = db.get("packing_runs", args["run_id"])
        return bool(run) and packing_service.may_open_run(user, run)
    if endpoint == "packing_requests.detail":
        asked = db.get("packing_requests", args["request_id"])
        return bool(asked) and packing_service.may_open_request(user, asked)
    return True


def _back():
    ref = request.referrer or ""
    if ref.startswith(request.host_url) and urlsplit(ref).path.startswith("/notifications"):
        return redirect(ref)
    return redirect(url_for("notifications.index"))


@notifications_bp.route("/")
@module_required("notifications")
def index():
    user = current_user()
    mine = [n for n in db.read("notifications")
            if int(n.get("user_id", 0)) == user["id"]]
    mine.sort(key=lambda n: n.get("created_at", ""), reverse=True)
    notes = []
    for n in mine:
        row = dict(n)
        if not may_open(user, n.get("link")):
            row["link"] = ""                # told, without a link to a 403
        row["created_at"] = services.fmt_dt(n.get("created_at"))
        notes.append(row)
    unread = sum(1 for n in mine if not n.get("is_read"))
    return render_template("notifications/index.html", notes=notes, unread=unread)


@notifications_bp.route("/<int:note_id>/read", methods=["POST"])
@module_required("notifications")
def mark_read(note_id):
    user = current_user()
    note = db.get("notifications", note_id)
    if not note or int(note.get("user_id", 0)) != user["id"]:
        flash("Notification not found.", "error")
        return _back()
    db.update("notifications", note_id, {"is_read": True})
    return _back()


@notifications_bp.route("/read-all", methods=["POST"])
@module_required("notifications")
def mark_all_read():
    user = current_user()
    for n in db.read("notifications"):
        if int(n.get("user_id", 0)) == user["id"] and not n.get("is_read"):
            db.update("notifications", n["id"], {"is_read": True})
    flash("All notifications marked read.", "success")
    return _back()
