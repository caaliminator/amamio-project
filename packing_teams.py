"""Packing Teams: which team packs which platform, and who is in it."""
from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   url_for)

import db
import packing_service as svc
import services
from security import current_user, module_required

packing_teams_bp = Blueprint("packing_teams", __name__)


@packing_teams_bp.route("/")
@module_required("packing_teams")
def index():
    rows = [dict(t, members=svc.members(t["id"]),
                 items=sum(1 for q in svc.stock_of(t["id"]).values() if q > 0))
            for t in svc.teams(active_only=False)]
    placed = {u["id"] for t in rows if t.get("active", True) for u in t["members"]}
    return render_template(
        "packing_teams/index.html", teams=[t for t in rows if t.get("active", True)],
        closed=[t for t in rows if not t.get("active", True)],
        loose=[u for u in svc.packers() if u["id"] not in placed],
        uncovered=[c for c in services.PACKING_CHANNELS if not svc.team_for_channel(c)])


def _form(team):
    """Add a team, or change one."""
    form = request.form
    if request.method == "POST":
        saved, err = svc.save_team(team["id"] if team else None, form.get("name"),
                                   form.getlist("channel"), form.getlist("member_id"),
                                   user_id=current_user()["id"])
        if not err:
            flash("%s is saved." % saved["name"], "success")
            return redirect(url_for("packing_teams.index"))
        flash(err, "error")
    values = {"name": form.get("name"), "channels": form.getlist("channel"),
              "members": form.getlist("member_id")} if request.method == "POST" else {
        "name": (team or {}).get("name", ""), "channels": (team or {}).get("channels") or [],
        "members": [str(u["id"]) for u in svc.members(team["id"])] if team else []}
    others = {c: t["name"] for t in svc.teams() if not team or t["id"] != team["id"] for c in t["channels"]}
    return render_template(
        "packing_teams/form.html", team=team, v=values, channels=services.PACKING_CHANNELS, others=others,
        packers=[dict(u, now_in=(svc.user_team(u) or {}).get("name", "")) for u in svc.packers()])


@packing_teams_bp.route("/new", methods=["GET", "POST"])
@module_required("packing_teams")
def new():
    return _form(None)


@packing_teams_bp.route("/<int:team_id>/edit", methods=["GET", "POST"])
@module_required("packing_teams")
def edit(team_id):
    team = db.get("packing_teams", team_id) or abort(404)
    if not team.get("active", True):
        flash("%s is closed. Open it again to change it." % team["name"], "error")
        return redirect(url_for("packing_teams.index"))
    return _form(team)


@packing_teams_bp.route("/<int:team_id>/active", methods=["POST"])
@module_required("packing_teams")
def set_active(team_id):
    active = request.form.get("active") == "1"
    team, err = svc.set_team_active(team_id, active)
    flash(err or "%s is %s." % (team["name"], "open again" if active else "closed"),
          "error" if err else "success")
    return redirect(url_for("packing_teams.index"))
