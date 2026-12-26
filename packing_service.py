"""Module 4 — packing teams, their stock, packing requests, runs and figures.

A team is assigned to one or more platforms.  Finished goods belong to
Production; a team packs from its own stock:

    packing request  → Production releases it (finished goods / materials
                       go down, the team's packing stock goes up)
    packing run      → draws from the team's packing stock
    unused stock     → returned to Production

``packing_stock`` changes only through ``_move``, which also writes the
team's ledger (``packing_stock_moves``).  What happens to a run after it is
packed (sent out, its label, the channel summary) is in ``services``.
"""
import math
from datetime import date, timedelta

import assets_service
import db
import services
from security import ADMIN_ROLES, PACKER_ROLES, normalize_role
from services import fmt_qty

PRODUCT, MATERIAL = "product", "material"
EPS = 1e-9

# --- Requests ----------------------------------------------------------------
WAITING, PARTLY, RELEASED = "Waiting for release", "Partly released", "Released"
REJECTED, CANCELLED = "Rejected", "Cancelled"
STILL_OPEN = (WAITING, PARTLY)
COUNTED = (WAITING, PARTLY, RELEASED)       # their orders are to be packed
REQUEST_TONE = {WAITING: "amber", PARTLY: "blue", RELEASED: "green-soft",
                REJECTED: "red", CANCELLED: "done"}
REASON_IDEAS = ["Extra for damage while packing", "We still have some",
                "Rounded up to a full box", "Orders expected later today"]

# --- What moved a team's stock -------------------------------------------------
MOVE_RELEASED, MOVE_PACKED, MOVE_DAMAGED = "released", "packed", "damaged"
MOVE_UNPACKED, MOVE_RETURNED, MOVE_CORRECTED = "unpacked", "returned", "corrected"
MOVE_LABELS = {MOVE_RELEASED: "Released by Production", MOVE_PACKED: "Used in packing",
               MOVE_DAMAGED: "Damaged while packing", MOVE_UNPACKED: "Run cancelled",
               MOVE_RETURNED: "Returned to Production", MOVE_CORRECTED: "Count correction"}

# Where a run's products came from (packing_runs.stock_source).
FROM_PACKING, FROM_FINISHED = "packing", "finished"


# --- Who may do what -----------------------------------------------------------
def _role(user):
    return normalize_role((user or {}).get("role"))


def sees_every_team(user):
    """The packing head and the Super Admin are not limited to a team."""
    return _role(user) in ("packing_head", "super_admin")


def can_raise(user):
    """Ask for stock and return it: the packing side."""
    return _role(user) in PACKER_ROLES + ("super_admin",)


def can_release(user):
    """Approve and release, or reject: Production, and the admins."""
    return _role(user) == "production_head" or _role(user) in ADMIN_ROLES


def can_correct(user):
    return sees_every_team(user)


def may_use_team(user, team_id):
    """May this user see and act on this team's requests, stock and runs?"""
    if _role(user) != "packing_member":
        return True
    team = user_team(user)
    return bool(team) and team["id"] == team_id


# --- Small checks --------------------------------------------------------------
def _number(value, blank=None):
    """A finite number >= 0; ``blank`` when nothing was typed; -1 when what
    was typed isn't one."""
    text = str(value if value is not None else "").strip()
    if not text:
        return blank
    try:
        number = float(text)
    except ValueError:
        return -1.0
    return number if math.isfinite(number) and 0 <= number < 1e6 else -1.0


def _day(value):
    try:
        return date.fromisoformat(str(value or "").strip()[:10]).isoformat()
    except ValueError:
        return ""


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _whole(item_type, qty):
    return item_type != PRODUCT or abs(qty - round(qty)) < EPS


# ===========================================================================
#  Teams
# ===========================================================================
def teams(active_only=True):
    rows = [t for t in db.read("packing_teams")
            if not active_only or t.get("active", True)]
    order = services.PACKING_CHANNELS
    return sorted(rows, key=lambda t: (min([order.index(c) for c in t.get("channels") or []
                                            if c in order] or [99]), t.get("name") or ""))


def team_name(team_id):
    return (db.get("packing_teams", team_id) or {}).get("name") or ""


def team_for_channel(channel):
    """The active team that packs this platform, or None."""
    return next((t for t in teams() if channel in (t.get("channels") or [])), None)


def packers():
    """Active packing team members: the people a team is made of."""
    return sorted((u for u in db.read("users") if u.get("active", True)
                   and _role(u) == "packing_member"), key=lambda u: u.get("name") or "")


def members(team_id):
    return [u for u in packers() if team_id and u.get("packing_team_id") == team_id]


def user_team(user):
    """The active team a packing member is in, or None."""
    if _role(user) != "packing_member" or not user.get("packing_team_id"):
        return None
    team = db.get("packing_teams", user["packing_team_id"])
    return team if team and team.get("active", True) else None


NO_TEAM = ("You are not in a packing team yet. Ask the Packing Team Head to add you "
           "to one on the Packing Teams page.")


def my_teams(user):
    """The teams whose work this user sees."""
    if _role(user) == "packing_member":
        team = user_team(user)
        return [team] if team else []
    return teams()


def my_channels(user):
    held = [c for t in my_teams(user) for c in t.get("channels") or []]
    return [c for c in services.PACKING_CHANNELS if c in held]


def save_team(team_id, name, channels, member_ids, user_id=None):
    """Add a team (``team_id`` None) or change one.  Returns (team, error)."""
    name = (name or "").strip()[:60]
    if not name:
        return None, "Give the team a name."
    channels = [c for c in services.PACKING_CHANNELS if c in set(channels or [])]
    if not channels:
        return None, "Choose at least one platform for the team."
    with db._lock:
        team = db.get("packing_teams", team_id) if team_id else None
        if team_id and not team:
            return None, "Team not found."
        if team and not team.get("active", True):
            return None, "This team is closed. Open it again first."
        for other in teams(active_only=False):
            if team and other["id"] == team["id"]:
                continue
            if (other.get("name") or "").strip().lower() == name.lower():
                return None, "There is already a team called %s." % other["name"]
            taken = [c for c in channels if other.get("active", True)
                     and c in (other.get("channels") or [])]
            if taken:
                return None, "%s is already packed by %s. A platform has one team." % (
                    ", ".join(taken), other["name"])
        if team:
            for channel in set(team.get("channels") or []) - set(channels):
                waiting = [r for r in db.read("packing_requests") if r.get("team_id") == team["id"]
                           and r.get("channel") == channel and r.get("status") in STILL_OPEN]
                if waiting:
                    return None, "%s still has a packing request to release (%s). Finish it before moving %s to another team." % (
                        team["name"], waiting[0]["request_no"], channel)
        known = {u["id"] for u in packers()}
        chosen = {_int(i) for i in member_ids or []}
        if not chosen <= known:
            return None, "Choose the packers from the list."
        fields = {"name": name, "channels": channels}
        if team:
            team = db.update("packing_teams", team["id"], fields)
        else:
            team = db.insert("packing_teams", dict(fields, active=True, created_by=user_id,
                                                   created_at=services.now_iso()))
        users, changed = db.read("users"), False
        for u in users:
            if u["id"] in chosen and u.get("packing_team_id") != team["id"]:
                u["packing_team_id"], changed = team["id"], True
            elif u["id"] in known - chosen and u.get("packing_team_id") == team["id"]:
                u["packing_team_id"], changed = None, True
        if changed:
            db.write("users", users)
    return team, None


def set_team_active(team_id, active):
    """Close a team, or open it again.  Returns (team, error)."""
    with db._lock:
        team = db.get("packing_teams", team_id)
        if not team:
            return None, "Team not found."
        if active:
            for channel in team.get("channels") or []:
                other = team_for_channel(channel)
                if other and other["id"] != team["id"]:
                    return None, "%s is packed by %s now. Take it off that team first." % (
                        channel, other["name"])
        else:
            if any(r.get("team_id") == team["id"] and r.get("status") in STILL_OPEN
                   for r in db.read("packing_requests")):
                return None, "%s still has packing requests to release." % team["name"]
            if any(r.get("team_id") == team["id"] and r.get("status") in ("In Progress", "Packed")
                   for r in db.read("packing_runs")):
                return None, "%s still has packed runs that did not go out." % team["name"]
            if any(q > EPS for q in stock_of(team["id"]).values()):
                return None, "%s still holds stock. Return it to Production first." % team["name"]
        return db.update("packing_teams", team["id"], {"active": bool(active)}), None


def default_teams():
    """One team per platform, for a new or upgraded data folder; the demo
    packers join Shopee and TikTok.  Teams that are there already are kept,
    and a packer who is in a team stays in it, so it can be run again after a
    stop half way.  Returns the teams it made."""
    rows = []
    if not db.read("packing_teams"):
        now = services.now_iso()
        rows = db.insert_many("packing_teams", [
            {"name": "%s Team" % channel, "channels": [channel], "active": True,
             "created_by": None, "created_at": now} for channel in services.PACKING_CHANNELS])
    of = {c: t["id"] for t in teams() for c in t.get("channels") or []}
    for username, channel in (("packer1", "Shopee"), ("packer2", "TikTok")):
        for u in db.query("users", username=username):
            if _role(u) == "packing_member" and not u.get("packing_team_id") and channel in of:
                db.update("users", u["id"], {"packing_team_id": of[channel]})
    return rows


# ===========================================================================
#  A team's packing stock
# ===========================================================================
def stock_of(team_id):
    """{(item_type, item_id): qty} the team holds."""
    return {(r.get("item_type"), r.get("item_id")): services._to_float(r.get("qty"))
            for r in db.read("packing_stock") if r.get("team_id") == team_id}


def held(team_id, item_type, item_id):
    return stock_of(team_id).get((item_type, item_id), 0.0)


def held_by_teams(item_type):
    """{item_id: qty} with all the packing teams together."""
    totals = {}
    for r in db.read("packing_stock"):
        if r.get("item_type") == item_type:
            totals[r["item_id"]] = totals.get(r["item_id"], 0.0) + services._to_float(r.get("qty"))
    return totals


def _move(team_id, item_type, item_id, delta, kind, reference="", reason="", lot_no="",
          user_id=None):
    """The only way a team's stock changes: the balance and its ledger row."""
    row = next((r for r in db.read("packing_stock") if r.get("team_id") == team_id
                and r.get("item_type") == item_type and r.get("item_id") == item_id), None)
    balance = round(services._to_float((row or {}).get("qty")) + delta, 6)
    if balance < 0:
        raise ValueError("packing stock of %s %s would go below zero" % (item_type, item_id))
    now = services.now_iso()
    if row:
        db.update("packing_stock", row["id"], {"qty": balance, "updated_at": now})
    else:
        db.insert("packing_stock", {"team_id": team_id, "item_type": item_type,
                                    "item_id": item_id, "qty": balance, "updated_at": now})
    return db.insert("packing_stock_moves", {
        "team_id": team_id, "item_type": item_type, "item_id": item_id,
        "item_name": services.item_name(item_type, item_id),
        "unit": services.item_unit(item_type, item_id),
        "change_qty": round(delta, 6), "balance_after": balance, "kind": kind,
        "reference": reference or "", "reason": (reason or "").strip()[:300],
        "lot_no": lot_no or "", "user_id": user_id, "moved_at": now})


def stock_rows(team_id):
    """What the team holds, products first, with its usable batches."""
    rows = []
    for (item_type, item_id), qty in stock_of(team_id).items():
        item = services.get_item(item_type, item_id)
        if item and qty > EPS:
            rows.append({"item_type": item_type, "item_id": item_id, "qty": round(qty, 3),
                         "name": services.product_label(item) if item_type == PRODUCT else item.get("name"),
                         "unit": item.get("unit") or "",
                         "lots": returnable_lots(team_id, item_id) if item_type == MATERIAL else []})
    rows.sort(key=lambda r: (r["item_type"] != PRODUCT, r["name"] or ""))
    return rows


def move_rows(team_ids, limit=60):
    names = services.users_by_id()
    team_names = {t["id"]: t.get("name") or "" for t in db.read("packing_teams")}
    rows = [m for m in db.read("packing_stock_moves") if m.get("team_id") in team_ids]
    rows.sort(key=lambda m: (m.get("moved_at") or "", m["id"]), reverse=True)
    return [dict(m, label=MOVE_LABELS.get(m.get("kind"), m.get("kind")),
                 when=services.fmt_dt(m.get("moved_at")), team=team_names.get(m.get("team_id"), ""),
                 by=(names.get(m.get("user_id")) or {}).get("name", "")) for m in rows[:limit]]


def returnable_lots(team_id, material_id):
    """[(batch no., qty)] of a material the team still holds, the batch to
    use first on top (FEFO).  What it holds beyond these has no batch no."""
    lots = {}
    for m in db.read("packing_stock_moves"):
        if (m.get("team_id") == team_id and m.get("item_type") == MATERIAL and m.get("lot_no")
                and m.get("item_id") == material_id):
            lots[m["lot_no"]] = lots.get(m["lot_no"], 0.0) + services._to_float(m.get("change_qty"))
    if not lots:
        return []
    first = {r["batch_no"]: services._fefo_key(r) for r in services.batch_rows(material_id)}
    rows = sorted(lots.items(), key=lambda l: first.get(l[0], ("9999-12-31", "9999", l[0])))
    # Something left without its batch no. (before runs recorded it): the
    # batches can't hold more than the team does, and the first went first.
    gone = sum(q for _, q in rows) - held(team_id, MATERIAL, material_id)
    out = []
    for no, qty in rows:
        take = min(max(gone, 0.0), max(qty, 0.0))
        gone, qty = gone - take, round(qty - take, 6)
        if qty > EPS:
            out.append((no, qty))
    return out


def _draw(team_id, material_id, qty):
    """[(batch no. or "", qty)] for a material leaving the team's stock with
    no batch named: the batch that expires first, then what has no batch."""
    out = []
    for no, left in returnable_lots(team_id, material_id):
        take = round(min(left, qty), 6)
        if take > EPS:
            out.append((no, take))
            qty = round(qty - take, 6)
    return out + ([("", qty)] if qty > EPS else [])


def return_stock(team_id, item_type, item_id, qty, user, note="", lot_no=""):
    """Unused stock goes back to Production.  Returns (move, error)."""
    with db._lock:
        team, item_id = db.get("packing_teams", team_id), _int(item_id)
        item = services.get_item(item_type, item_id) if item_type in (PRODUCT, MATERIAL) else None
        if not team or not item:
            return None, "Choose what is going back."
        if not can_raise(user) or not may_use_team(user, team["id"]):
            return None, "Only the team itself or the Packing Team Head can return its stock."
        qty = _number(qty, 0.0)
        if qty <= 0:
            return None, "Enter how many are going back."
        if not _whole(item_type, qty):
            return None, "Products go back by the whole piece."
        have = held(team["id"], item_type, item_id)
        if qty > have + EPS:
            return None, "%s holds only %s of %s." % (team["name"], fmt_qty(have, item.get("unit")),
                                                      item.get("name"))
        lot = (lot_no or "").strip() if item_type == MATERIAL else ""
        lots = dict(returnable_lots(team["id"], item_id)) if item_type == MATERIAL else {}
        if lot:
            if lot not in lots:
                return None, "%s has nothing left of batch %s of %s." % (team["name"], lot, item.get("name"))
            if qty > lots[lot] + EPS:
                return None, "%s has only %s left of batch %s." % (
                    team["name"], fmt_qty(lots[lot], item.get("unit")), lot)
        elif lots and qty > have - sum(lots.values()) + EPS:
            return None, "Choose the batch no.: %s of the %s %s holds has none." % (
                fmt_qty(max(0.0, have - sum(lots.values())), item.get("unit")), item.get("name"), team["name"])
        move = _move(team["id"], item_type, item_id, -qty, MOVE_RETURNED, reason=note, lot_no=lot,
                     user_id=user["id"])
        move = db.update("packing_stock_moves", move["id"], {"reference": "PSM-%d" % move["id"]})
        services.adjust_stock(item_type, item_id, qty, "packing_return",
                              reference_id=move["reference"], user_id=user["id"])
    services.notify_team({"production_head"}, "%s returned %s of %s." % (
        team["name"], fmt_qty(qty, item.get("unit")), item.get("name")),
        link="/packing-requests/stock?team=%d" % team["id"], admins=False)
    return move, None


def correct_stock(team_id, item_type, item_id, counted, reason, user):
    """Set what a team really holds, with a reason.  Returns (move, error)."""
    if not can_correct(user):
        return None, "Only the Packing Team Head can correct packing stock."
    with db._lock:
        team, item_id = db.get("packing_teams", team_id), _int(item_id)
        item = services.get_item(item_type, item_id) if item_type in (PRODUCT, MATERIAL) else None
        if not team or not team.get("active", True) or not item:
            return None, "Choose the item that was counted."
        if item_type == MATERIAL and services.material_category(item) != "packaging":
            return None, "Packing teams hold products and packaging only."
        counted = _number(counted)
        if counted is None or counted < 0:
            return None, "Enter how many were counted (0 or more)."
        if not _whole(item_type, counted):
            return None, "Products are counted by the whole piece."
        reason = (reason or "").strip()
        if not reason:
            return None, "Write why the count is different."
        delta = counted - held(team["id"], item_type, item_id)
        if abs(delta) < EPS:
            return None, "%s is already %s." % (item.get("name"), fmt_qty(counted, item.get("unit")))
        parts = [("", delta)] if item_type == PRODUCT or delta > 0 else [
            (lot, -qty) for lot, qty in _draw(team["id"], item_id, -delta)]
        for lot, qty in parts:
            move = _move(team["id"], item_type, item_id, qty, MOVE_CORRECTED, reason=reason, lot_no=lot,
                         user_id=user["id"])
        return move, None


# ===========================================================================
#  Packing requests
# ===========================================================================
def packaging_materials():
    return services.stocked_materials(["packaging"])


def _request_lines(lines):
    """Typed lines -> packing_request_items rows.  Returns (rows, error)."""
    sellable = {p["id"]: p for p in services.sellable_products()}
    packaging = {m["id"]: m for m in packaging_materials()}
    rows, seen = [], set()
    for line in lines:
        kind = line.get("item_type")
        ordered, wanted = _number(line.get("ordered_qty"), 0.0), _number(line.get("requested_qty"))
        reason = (line.get("reason") or "").strip()[:200]
        if not line.get("item_id"):
            if ordered or wanted or reason:
                return None, "Choose the %s for every line." % ("material" if kind == MATERIAL else "product")
            continue
        item = (sellable if kind == PRODUCT else packaging if kind == MATERIAL else {}).get(_int(line["item_id"]))
        if not item:
            return None, "Choose the products and materials from the list."
        name = item.get("name")
        if (kind, item["id"]) in seen:
            return None, "%s is on the request twice. Put it on one line." % name
        seen.add((kind, item["id"]))
        if kind == MATERIAL:
            ordered = 0.0
        if ordered < 0 or (wanted is not None and wanted < 0):
            return None, "%s: enter the quantities as numbers, 0 or more." % name
        if wanted is None:
            return None, "Enter how many %s to ask for." % name
        if not _whole(kind, ordered) or not _whole(kind, wanted):
            return None, "%s: use whole numbers." % name
        if ordered <= 0 and wanted <= 0:
            return None, "Enter how many %s were ordered, or are needed." % name
        if kind == PRODUCT and abs(ordered - wanted) > EPS and not reason:
            return None, "%s: %s ordered but %s asked for. Write the reason." % (
                name, fmt_qty(ordered), fmt_qty(wanted))
        rows.append({"id": len(rows) + 1, "item_type": kind, "item_id": item["id"], "name": name,
                     "unit": item.get("unit") or "", "ordered_qty": ordered,
                     "requested_qty": wanted, "reason": reason, "released_qty": 0.0})
    if not rows:
        return None, "Add at least one product or packing material."
    return rows, None


def left_to_release(line):
    return max(0.0, round(services._to_float(line.get("requested_qty"))
                          - services._to_float(line.get("released_qty")), 6))


def create_request(user, channel, lines, needed_by, order_refs="", notes="", on_date="", rest_of=None):
    """Packing asks Production for stock.  ``rest_of``: the id of the closed
    request it asks the rest of.  Returns (request, error)."""
    if not can_raise(user):
        return None, "Only the packing team asks for packing stock."
    if _role(user) == "packing_member" and not user_team(user):
        return None, NO_TEAM
    if channel not in services.PACKING_CHANNELS:
        return None, "Choose the platform the orders are for."
    on_date = _day(on_date) or services.today_iso()
    with db._lock:
        team = team_for_channel(channel)
        if not team:
            return None, "No packing team is assigned to %s. Set it on the Packing Teams page." % channel
        if not may_use_team(user, team["id"]):
            return None, "%s is packed by %s. You can ask for your own team's platforms only." % (
                channel, team["name"])
        needed_by = _day(needed_by)
        if not needed_by:
            return None, "Choose the date the stock is needed."
        if needed_by < on_date:
            return None, "The date needed has already passed."
        rows, err = _request_lines(lines)
        if err:
            return None, err
        rest_of = db.get("packing_requests", rest_of) if rest_of else None
        if rest_of and rest_of.get("team_id") != team["id"]:
            rest_of = None                      # another team's stock doesn't help it
        if rest_of and rest_asked(rest_of):
            return None, rest_asked_text(rest_of)
        to_release = any(left_to_release(r) > 0 for r in rows)
        req = db.insert("packing_requests", {
            "request_no": services._next_ref("PKR", "packing_requests", "request_no"),
            "team_id": team["id"], "team_name": team["name"], "channel": channel,
            "rest_of": rest_of["id"] if rest_of else None,
            "requested_on": on_date, "needed_by": needed_by,
            "order_refs": (order_refs or "").strip()[:500], "notes": (notes or "").strip()[:500],
            # Nothing to release: the team already holds what was ordered.
            "status": WAITING if to_release else RELEASED,
            "items": rows, "requested_by": user["id"], "requested_by_name": user.get("name"),
            "created_at": services.now_iso(), "decided_by": None, "decided_by_name": "",
            "decided_at": None, "decision_note": "", "changes": []})
        for r in rows:
            r["packing_request_id"] = req["id"]
        db.update("packing_requests", req["id"], {"items": rows})
    if to_release:
        services.notify_team({"production_head"}, "%s asks for packing stock for %s (%s), needed %s." % (
            team["name"], channel, req["request_no"], services.fmt_date(needed_by)),
            link="/packing-requests/%d" % req["id"])
    return req, None


def _tell_packing(req, message, but=None):
    """The team of a request, whoever raised it and the packing head — those
    who can still open it: a packer may have moved to another team since."""
    team = {u["id"] for u in members(req.get("team_id"))} | {req.get("requested_by")}
    ids = {u["id"] for u in db.read("users") if u.get("active", True) and can_raise(u)
           and (u["id"] in team or _role(u) == "packing_head") and may_open_request(u, req)}
    now = services.now_iso()
    db.insert_many("notifications", [
        {"user_id": uid, "message": message, "link": "/packing-requests/%d" % req["id"],
         "is_read": False, "created_at": now} for uid in sorted(ids - {but})])


def _tell_production(req, message, by):
    """Production (and the admins, when none of them did it) hears what
    changed on a request; not when Production did it itself."""
    if _role(by) != "production_head":
        services.notify_team({"production_head"}, message, link="/packing-requests/%d" % req["id"],
                             admins=not can_release(by))


def release(request_id, quantities, user, note="", lots=None, seen=None):
    """Approve and release: finished goods / materials go down, the team's
    packing stock goes up.  ``quantities`` and ``lots`` are keyed by line id;
    ``seen`` is the total already released when the page was opened.
    Returns (request, error)."""
    if not can_release(user):
        return None, "Production releases packing stock."
    quantities = {str(k): v for k, v in (quantities or {}).items()}
    lots = None if lots is None else {str(k): v for k, v in lots.items()}
    with db._lock:
        req = db.get("packing_requests", request_id)
        if not req:
            return None, "Packing request not found."
        if req.get("status") not in STILL_OPEN:
            return None, "%s is %s: there is nothing left to release." % (
                req["request_no"], req["status"].lower())
        items = req["items"]
        if seen not in (None, "") and abs(services._to_float(seen) - released_total(req)) > EPS:
            return None, "Something was released on %s since you opened it. Check what is left." % req["request_no"]
        plan, short = [], []
        for line in items:
            left = left_to_release(line)
            qty = _number(quantities.get(str(line["id"])), 0.0)
            name = line["name"]
            if qty < 0 or not _whole(line["item_type"], qty):
                return None, "%s: enter how many to release as a %snumber." % (
                    name, "whole " if line["item_type"] == PRODUCT else "")
            if qty > left + EPS:
                return None, "%s: only %s is left to release." % (name, fmt_qty(left, line["unit"]))
            if qty < left - EPS:
                short.append(name)
            if qty <= 0:
                continue
            item = services.get_item(line["item_type"], line["item_id"])
            on_hand = services._to_float((item or {}).get("stock_qty"))
            if not item or qty > on_hand + EPS:
                return None, "Only %s of %s is on hand. Release less and leave a remark." % (
                    fmt_qty(on_hand, line["unit"]), name)
            lot = ""
            if line["item_type"] == MATERIAL:
                lot, _, _, err = assets_service.supply_batch(
                    item, "OUT", "Issued to a team", qty,
                    None if lots is None else lots.get(str(line["id"])) or "")
                if err:
                    return None, "%s: %s" % (name, err)
            plan.append((line, qty, lot))
        if not plan:
            return None, "Enter how many to release, or reject the request."
        note = (note or "").strip()[:300]
        if short and not note:
            return None, "Write a remark: less than asked for of %s." % ", ".join(short)
        for line, qty, lot in plan:
            # The move first: it names the batch the stock comes off.
            _move(req["team_id"], line["item_type"], line["item_id"], qty, MOVE_RELEASED,
                  reference=req["request_no"], reason=note, lot_no=lot, user_id=user["id"])
            services.adjust_stock(line["item_type"], line["item_id"], -qty, "to_packing",
                                  reference_id=req["request_no"], user_id=user["id"])
            line["released_qty"] = round(services._to_float(line.get("released_qty")) + qty, 6)
        done = not any(left_to_release(l) for l in items)
        req = db.update("packing_requests", req["id"], {
            "items": items, "status": RELEASED if done else PARTLY,
            "decided_by": user["id"], "decided_by_name": user.get("name"),
            "decided_at": services.now_iso(), "decision_note": note})
    _tell_packing(req, "%s %s: %s.%s" % (
        req["request_no"], "is released" if done else "is partly released",
        ", ".join("%s %s" % (fmt_qty(q, l["unit"]), l["name"]) for l, q, _ in plan),
        " Remark: %s" % note if note else ""), but=user["id"])
    return req, None


def released_total(req):
    return round(sum(services._to_float(l.get("released_qty")) for l in req.get("items") or []), 6)


def _finish(request_id, user, allowed, status, reason, words, ordered=None):
    """Close a request.  ``ordered``: quantities corrected at the same time
    (see change_ordered)."""
    with db._lock:
        req = db.get("packing_requests", request_id)
        if not req:
            return None, "Packing request not found."
        if req.get("status") != allowed:
            return None, "%s is %s." % (req["request_no"], req["status"].lower())
        fields = {}
        if ordered:
            fields, _, err = _lowered(req, ordered, reason, user)
            if err:
                return None, err
        req = db.update("packing_requests", req["id"], dict(fields, **{
            "status": status, "decided_by": user["id"], "decided_by_name": user.get("name"),
            "decided_at": services.now_iso(), "decision_note": reason}))
    message = "%s %s: %s" % (req["request_no"], words, reason)
    if can_release(user):
        _tell_packing(req, message, but=user["id"])
    _tell_production(req, message, user)
    return req, None


def can_change_ordered(user, req):
    """The packing head, the Super Admin and the team that asked."""
    return (can_raise(user) and may_use_team(user, req.get("team_id"))
            and req.get("status") in COUNTED)


def _lowered(req, ordered, reason, user):
    """Lower the ordered quantity of some lines.  ``ordered`` is keyed by line
    id; a blank or unchanged one stays.  What was asked for goes down with
    it, but never below what was released.
    Returns ({items, changes} to save, [what changed], error)."""
    ordered = {str(k): v for k, v in (ordered or {}).items()}
    packed = packed_for_requests().get(req["id"], {})
    items, log, words = [dict(l) for l in req["items"]], [dict(c) for c in req.get("changes") or []], []
    for line in items:
        new, old = _number(ordered.get(str(line["id"]))), services._to_float(line.get("ordered_qty"))
        if new is None or line["item_type"] != PRODUCT or abs(new - old) < EPS:
            continue
        name, done = line["name"], packed.get(line["item_id"], 0.0)
        if new < 0 or not _whole(PRODUCT, new):
            return None, None, "%s: enter how many are ordered now as a whole number, 0 or more." % name
        if new > old:
            return None, None, "%s: %s were ordered. For more orders, make another packing request." % (
                name, fmt_qty(old))
        if new < done - EPS:
            return None, None, "%s: %s are packed already, so it can't be less than that." % (
                name, fmt_qty(done))
        asked, released = (services._to_float(line.get(k)) for k in ("requested_qty", "released_qty"))
        # Nothing left to pack: nothing more to release for it either.
        wanted = released if new <= done + EPS else max(released, asked - (old - new))
        line.update(ordered_qty=new, requested_qty=min(asked, wanted))
        log.append({"id": len(log) + 1, "packing_request_id": req["id"], "product_id": line["item_id"],
                    "name": name, "old_ordered": old, "new_ordered": new, "old_requested": asked,
                    "new_requested": line["requested_qty"], "reason": reason, "changed_by": user["id"],
                    "changed_by_name": user.get("name") or "", "changed_at": services.now_iso()})
        words.append("%s %s instead of %s" % (fmt_qty(new), name, fmt_qty(old)))
    return {"items": items, "changes": log}, words, None


def change_ordered(request_id, ordered, reason, user):
    """Orders were cancelled or typed wrong: lower the ordered quantity per
    line, never below what is packed.  A request with nothing left to release
    is finished.  Returns (request, error)."""
    reason = (reason or "").strip()[:300]
    with db._lock:
        req = db.get("packing_requests", request_id)
        if not req:
            return None, "Packing request not found."
        if not can_raise(user) or not may_use_team(user, req.get("team_id")):
            return None, "Only the packing team corrects what was ordered."
        if req.get("status") not in COUNTED:
            return None, "%s is %s." % (req["request_no"], req["status"].lower())
        if not reason:
            return None, "Write why fewer are ordered."
        fields, words, err = _lowered(req, ordered, reason, user)
        if err:
            return None, err
        if not words:
            return None, "Nothing was changed: enter how many are ordered now."
        was_open = req["status"] in STILL_OPEN
        if was_open and not any(left_to_release(l) for l in fields["items"]):
            # Called off before anything was released or packed, or complete.
            begun = released_total(req) > 0 or packed_for_requests().get(req["id"])
            fields.update(status=RELEASED if begun else CANCELLED, decided_by=user["id"],
                          decided_by_name=user.get("name"), decided_at=services.now_iso(),
                          decision_note=reason)
        req = db.update("packing_requests", req["id"], fields)
    message = "%s: %s ordered now. %s%s" % (
        req["request_no"], ", ".join(words), reason,
        "" if reason.endswith((".", "!", "?")) else ".")
    if was_open and req["status"] not in STILL_OPEN:
        message += " There is nothing more to release."
    _tell_packing(req, message, but=user["id"])
    if was_open:
        _tell_production(req, message, user)
    return req, None


@db.atomic
def reject(request_id, reason, user):
    if not can_release(user):
        return None, "Production rejects a packing request."
    reason = (reason or "").strip()[:300]
    if not reason:
        return None, "Write why the request is rejected."
    return _finish(request_id, user, WAITING, REJECTED, reason, "was rejected")


@db.atomic
def close_rest(request_id, reason, user, ordered=None):
    """What was not released yet is not coming (or not needed) any more.
    The packing side may lower the ordered quantities in the same step."""
    req = db.get("packing_requests", request_id)
    if not req:
        return None, "Packing request not found."
    if not can_release(user) and not (can_raise(user) and may_use_team(user, req.get("team_id"))):
        return None, "Only Production or the packing team closes a request."
    reason = (reason or "").strip()[:300]
    if not reason:
        return None, "Write why the rest is not released."
    return _finish(request_id, user, PARTLY, RELEASED, reason, "is closed, the rest is not released",
                   ordered=ordered if can_change_ordered(user, req) else None)


@db.atomic
def cancel_request(request_id, user):
    req = db.get("packing_requests", request_id)
    if not req:
        return None, "Packing request not found."
    if not can_raise(user) or not may_use_team(user, req.get("team_id")):
        return None, "Only the packing team cancels its request."
    return _finish(request_id, user, WAITING, CANCELLED, "no longer needed", "was cancelled")


# ===========================================================================
#  Packing runs
# ===========================================================================
def may_open_run(user, run):
    """Packing members see and act on their own team's runs only.  A run from
    before teams belongs to the team that packs its platform now."""
    return _role(user) != "packing_member" or _run_of(user_team(user), run)


def _run_of(team, run):
    if not team:
        return False
    if run.get("team_id"):
        return run["team_id"] == team["id"]
    return run.get("channel") in (team.get("channels") or [])


def visible_runs(user):
    """Every run this user may open; the user's team is looked up once."""
    runs = db.read("packing_runs")
    if _role(user) != "packing_member":
        return runs
    team = user_team(user)
    return [r for r in runs if _run_of(team, r)]


def _assistants(ids, team_id, packer_id):
    """Chosen helpers -> [{user_id, name}].  Returns (rows, error)."""
    team = {u["id"]: u for u in members(team_id)}
    rows = []
    for uid in dict.fromkeys(_int(i) for i in ids or [] if i not in (None, "")):
        if uid == packer_id:
            return None, "The main packer can't also be an assistant."
        if uid not in team:
            return None, "Assistants must be active packers of %s." % (team_name(team_id) or "the same team")
        rows.append({"user_id": uid, "name": team[uid].get("name")})
    return rows, None


def may_open_request(user, req):
    """Members see their team's requests, and those of platforms it packs."""
    return bool(visible_requests(user, [req]))


def visible_requests(user, rows):
    """Those of ``rows`` this user may open; the team is looked up once."""
    if _role(user) != "packing_member":
        return list(rows)
    team = user_team(user)
    return [r for r in rows if team and (r.get("team_id") == team["id"]
                                         or r.get("channel") in (team.get("channels") or []))]


def former_helpers(run, team_id):
    """Who helped with a run and is not in its team any more."""
    now = {u["id"] for u in members(team_id)}
    return [h for h in run.get("assistants") or [] if h.get("user_id") not in now]


def set_assistants(run_id, ids, user):
    """Who helped, until the run is sent out.  Returns (run, error)."""
    with db._lock:
        run = db.get("packing_runs", run_id)
        if not run:
            return None, "Packing run not found."
        if not can_raise(user) or not may_open_run(user, run):
            return None, "This run belongs to another team."
        if run.get("status") not in ("In Progress", "Packed"):
            return None, "Assistants can be changed only until the run is sent out."
        team_id = run.get("team_id") or (team_for_channel(run.get("channel")) or {}).get("id")
        # Someone who changed team since did help: they stay on the run.
        moved = former_helpers(run, team_id)
        gone = {str(h["user_id"]) for h in moved}
        rows, err = _assistants([i for i in ids or [] if str(i) not in gone], team_id, run.get("packer_id"))
        if err:
            return None, err
        rows = [dict(h) for h in moved] + rows
        for row in rows:
            row["packing_run_id"] = run["id"]
        return db.update("packing_runs", run["id"], {"assistants": rows}), None


def linkable_requests(channel=None):
    """Requests whose orders a run may fulfil: open and completed ones."""
    rows = [r for r in db.read("packing_requests") if r.get("status") in COUNTED
            and (channel is None or r.get("channel") == channel)
            and any(l["item_type"] == PRODUCT for l in r.get("items") or [])]
    return sorted(rows, key=lambda r: r["id"], reverse=True)


def confirmed_orders():
    return [o for o in db.read("sales_orders") if o.get("status") == "Confirmed"]


def _carried(runs, taken, at, shared):
    """The ids of the runs a delivery that arrived at ``at`` brought: those
    recorded as sent out by then or, when none was, those that were packed.
    ``shared``: other deliveries still bring some, so just one run.  Also just
    one packed run when others were recorded: the rest may well be here still."""
    ready = [r for r in runs if is_packed(r) and r["id"] not in taken and (r.get("packed_at") or "") <= at]
    sent = [r for r in ready if services.is_dispatched(r) and (r.get("handed_at") or "") <= at
            and any(_on_way(it) > EPS for it in r.get("items") or [])]
    rows = sorted(sent or [r for r in ready if not services.is_dispatched(r) or (r.get("handed_at") or "") > at],
                  key=lambda r: ((r.get("handed_at") if sent else r.get("packed_at")) or "", r["id"]))
    one = shared or not sent and any(services.is_dispatched(r) for r in runs)
    return [r["id"] for r in rows][:1 if one else None]


def _on_way(item):
    """Pieces of a run that was sent out that didn't come back undelivered."""
    return services._to_float(item.get("qty")) - services._to_float(item.get("back_qty"))


def _arrived_runs(order, runs, rows=None):
    """{delivery id: ids of the runs it brought}.  Deliveries from before this
    was written down get what they most likely brought.  ``rows``: the order's
    deliveries, when they were read already."""
    rows = db.query("deliveries", sales_order_id=order["id"]) if rows is None else rows
    done = sorted((d for d in rows if d.get("status") == "Delivered"),
                  key=lambda d: (d.get("delivered_at") or "", d["id"]))
    out = {d["id"]: d["run_ids"] for d in done if d.get("run_ids") is not None}
    for n, d in enumerate(done, 1):
        if d["id"] not in out:
            out[d["id"]] = _carried(runs, set(sum(out.values(), [])), d.get("delivered_at") or "", len(rows) > n)
    return out


def _order_runs(order):
    return db.query("packing_runs", sales_order_id=order["id"])


def _arrived_ids(order, runs, rows=None):
    return set(sum(_arrived_runs(order, runs, rows).values(), []))


def runs_brought(order, delivery_id, runs=None, rows=None):
    """The runs a delivery brings that is marked Delivered now.  ``runs``,
    ``rows``: the order's packing runs and deliveries, for a page with many."""
    runs = _order_runs(order) if runs is None else runs
    return _carried(runs, _arrived_ids(order, runs, rows), services.now_iso(),
                    any(d["id"] != delivery_id for d in open_deliveries(order, rows)))


def runs_to_arrive(order, runs=None, rows=None):
    """The packed runs of an order that no delivery brought yet."""
    runs = _order_runs(order) if runs is None else runs
    arrived = _arrived_ids(order, runs, rows)
    return [r for r in runs if is_packed(r) and r["id"] not in arrived
            and any(_on_way(it) > EPS for it in r.get("items") or [])]


def order_figures(order, unsent_of=None):
    """{product id: {"ordered", "left", "waiting", "sent", "on_way", "spare"}}
    of a sales order.  Always: left + waiting + sent = ordered - returned.
    ``left``: still to pack.  ``waiting``: packed and not sent out.  ``sent``:
    sent out and not returned; ``on_way`` of them have not arrived.  ``spare``:
    pieces taken out of stock for it that nobody packed or damaged yet.
    A run counts as sent when that was recorded, or when a delivery brought it.
    Pieces returned before they were sent went back to finished goods, so they
    are not packed any more; a customer's return is of pieces that were sent.
    ``unsent_of``: a dict that gets {return id: pieces never sent}."""
    out = {pid: {"ordered": qty, "left": qty, "waiting": 0.0, "sent": 0.0, "on_way": 0.0, "spare": qty}
           for pid, qty in _sum(order.get("items") or [], "product_id", "qty").items()}
    runs = _order_runs(order)
    arrived = _arrived_ids(order, runs)
    for run in runs:
        for it in run.get("items") or []:
            row = out.get(it.get("product_id"))
            if not row:
                continue
            good = services._to_float(it.get("qty")) if is_packed(run) else 0.0
            # Damaged pieces stay gone when the run is cancelled later.
            lost = services._to_float(it.get("damaged_qty")) if is_packed(run) or run.get("packed_at") else 0.0
            row["left"] -= good
            row["spare"] += services._to_float(it.get("extra_qty")) - good - lost
            if run["id"] in arrived or services.is_dispatched(run):
                row["sent"] += good
                row["on_way"] += 0.0 if run["id"] in arrived else _on_way(it)
            else:
                row["waiting"] += good
    for ret in sorted(db.query("returns", sales_order_id=order["id"]),
                      key=lambda r: (r.get("created_at") or "", r["id"])):
        row, qty = out.get(ret.get("product_id")), services._to_float(ret.get("qty"))
        if not row:
            continue
        unsent = ret.get("unsent_qty")
        # Not written down on old returns: what wasn't packed came back first.
        unsent = min(qty, max(0.0, row["left"])) if unsent is None else services._to_float(unsent)
        if unsent_of is not None:
            unsent_of[ret["id"]] = unsent
        row["left"] -= unsent
        row["sent"] -= qty - unsent
        row["spare"] -= services._to_float(ret.get("restocked_qty"), qty) - (qty - unsent)
    for row in out.values():
        for key in ("left", "sent", "spare"):
            row[key] = max(0.0, row[key])
        row["on_way"] = min(row["on_way"], row["sent"])
    return out


def order_to_pack(order):
    """(pieces still to pack, was anything packed for it yet)."""
    return order_total(order, "left"), any(is_packed(r) for r in _order_runs(order))


def order_total(order, key):
    return sum(row[key] for row in order_figures(order).values())


# Where returned pieces were.
UNSENT, UNDELIVERED, WITH_CUSTOMER = "unsent", "undelivered", "customer"
RETURN_SOURCES = [(WITH_CUSTOMER, "The customer had them"),
                  (UNDELIVERED, "They were sent, but did not reach the customer"),
                  (UNSENT, "They were never sent")]


def _has_arrived(order):
    return any(d.get("status") == "Delivered" for d in db.query("deliveries", sales_order_id=order["id"]))


def _pools(order, row):
    """{source: pieces that can come back from it}."""
    out = {UNSENT: row["left"], UNDELIVERED: row["on_way"], WITH_CUSTOMER: row["sent"] - row["on_way"]}
    if _has_arrived(order) and not order_to_pack(order)[1]:
        out[WITH_CUSTOMER] = row["left"]            # delivered without a packing record
    return out


def return_sources(order):
    """The choices of the return form, [] when there is nothing to choose."""
    if order.get("status") != "Confirmed":
        return []
    pools = [_pools(order, row) for row in order_figures(order).values()]
    if not any(sum(qty > EPS for qty in p.values()) > 1 for p in pools):
        return []
    return [(key, label) for key, label in RETURN_SOURCES if any(p[key] > EPS for p in pools)]


def take_back(order, product_id, qty, source=""):
    """Where the ``qty`` pieces of a return come from -> (fields of the return,
    error).  Blank ``source``: first what isn't packed, then what was sent.
    Pieces in a run that is packed would still go out, so they can't come back."""
    whole = {"source": WITH_CUSTOMER, "unsent_qty": 0.0, "restocked_qty": qty}
    if order.get("status") != "Confirmed":
        return whole, ""
    row = order_figures(order).get(product_id)
    if not row:
        return whole, ""
    pools, name = _pools(order, row), services.item_name(PRODUCT, product_id)
    if source:
        if source not in pools:
            return None, "Choose where the pieces were."
        if qty > pools[source] + EPS:
            packed = _packed_not_sent(order, product_id)
            return None, "%s: only %s %s. %s" % (name, fmt_qty(pools[source]), {
                UNSENT: "not packed and not sent", UNDELIVERED: "sent and not arrived",
                WITH_CUSTOMER: "with the customer"}[source], packed or "Record the others separately.")
        order_of = [source]
    else:
        # A delivery that failed: what is on the way is what comes back.
        order_of = [UNSENT] + ([WITH_CUSTOMER, UNDELIVERED] if open_deliveries(order)
                               else [UNDELIVERED, WITH_CUSTOMER])
    if source == WITH_CUSTOMER and row["sent"] <= EPS:
        return dict(whole, unsent_qty=qty), ""      # no packing record: it comes off what is left
    take, need = {}, qty
    for key in order_of:
        take[key] = min(need, pools[key])
        need = round(need - take[key], 6)
    if need > EPS:
        err = _packed_not_sent(order, product_id)
        if err:
            return None, err
    back = take.get(UNDELIVERED, 0.0)
    arrived = _arrived_ids(order, _order_runs(order))
    for run in _order_runs(order):
        if back <= EPS or run["id"] in arrived or not services.is_dispatched(run):
            continue
        for it in run["items"]:
            n = min(back, max(0.0, _on_way(it))) if it.get("product_id") == product_id else 0.0
            if n > 0:
                it["back_qty"], back = services._to_float(it.get("back_qty")) + n, back - n
        db.update("packing_runs", run["id"], {"items": run["items"]})
    unsent = take.get(UNSENT, 0.0)
    # What was damaged while packing is gone: it can't go back on the shelf.
    return {"source": source or max(take, key=take.get), "unsent_qty": unsent,
            "restocked_qty": qty - unsent + min(unsent, row["spare"])}, ""


def _packed_not_sent(order, product_id):
    """The runs that hold pieces which are packed and not sent out, in words."""
    arrived = _arrived_ids(order, _order_runs(order))
    runs = [(r.get("run_code"), _sum(r.get("items") or [], "product_id", "qty").get(product_id, 0.0))
            for r in _order_runs(order) if r.get("status") == "Packed" and r["id"] not in arrived]
    runs = ["%s with %s of it" % (code, fmt_qty(n)) for code, n in runs if n > 0]
    if not runs:
        return ""
    one = len(runs) == 1
    return "%s %s packed and not sent out. If %s left, record that first. If not, cancel %s, record the return and " \
           "pack the rest." % (" and ".join(runs), "is" if one else "are", "it has" if one else "they have",
                               "the run" if one else "the runs")


def open_deliveries(order, rows=None):
    """Those of a sales order that are still to arrive."""
    rows = db.query("deliveries", sales_order_id=order["id"]) if rows is None else rows
    return [d for d in rows if d.get("status") in ("Scheduled", "In Transit")]


def order_waits_for(order):
    """What a confirmed order still waits for, in words: [] when all of it has
    arrived.  An order without packing records has only its deliveries."""
    left, begun = order_to_pack(order)
    runs = _order_runs(order)
    arrived = _arrived_ids(order, runs)
    # (``arrived``: a run it brought was cancelled since, so it is packed again.)
    why = ["%s of its pieces are still to pack" % fmt_qty(left)] if (begun or arrived) and left > EPS else []
    why += ["%s is packed and not sent yet" % r.get("run_code") for r in runs
            if r.get("status") == "Packed" and r["id"] not in arrived]
    due, on_way = open_deliveries(order), order_total(order, "on_way")
    why += ["delivery #%d has not arrived yet" % d["id"] for d in due]
    if on_way > EPS and not due:
        why.append("%s of its pieces were sent and have not arrived" % fmt_qty(on_way))
    return why


def finish_order(order):
    """The order is Delivered once a delivery has arrived and nothing is left
    to pack, to send or to arrive."""
    if order.get("status") == "Confirmed" and _has_arrived(order) and not order_waits_for(order):
        db.update("sales_orders", order["id"], {"status": "Delivered"})


def settle_old_order(order):
    """Write down, on a confirmed order from before this was recorded, what its
    deliveries brought and which returned pieces were never sent; close it if
    nothing is left.  (Used by the upgrade.)"""
    for delivery_id, ids in _arrived_runs(order, _order_runs(order)).items():
        db.update("deliveries", delivery_id, {"run_ids": ids})
    unsent = {}
    order_figures(order, unsent)
    for ret in db.query("returns", sales_order_id=order["id"]):
        if ret.get("unsent_qty") is None:
            db.update("returns", ret["id"], {"unsent_qty": unsent.get(ret["id"], 0.0)})
    finish_order(order)


def _extra_pieces(order, items):
    """{product id: pieces} a run for a sales order needs beyond those the
    order took out of stock: they replace damaged ones."""
    spare = {pid: row["spare"] for pid, row in order_figures(order).items()}
    return {pid: round(qty - spare.get(pid, 0.0), 6)
            for pid, qty in _sum(items, "product_id", "qty", "damaged_qty").items()
            if qty > spare.get(pid, 0.0) + EPS}


def _check_order(order_id, items):
    """A run for a sales order takes no stock, so it is checked against the
    order: confirmed, its products, and no more than is left to pack."""
    order = db.get("sales_orders", order_id)
    if not order or order.get("status") != "Confirmed":
        return "Choose a confirmed sales order. Its stock is taken out when it is confirmed."
    left = {pid: row["left"] for pid, row in order_figures(order).items()}
    for pid, qty in _sum(items, "product_id", "qty").items():
        name = services.item_name(PRODUCT, pid)
        if pid not in left:
            return "%s is not on sales order SO-%d." % (name, order["id"])
        if qty > left[pid] + EPS:
            return "SO-%d has only %s of %s left to pack." % (order["id"], fmt_qty(max(0.0, left[pid])), name)
    return ""


def _sum(rows, key, *fields):
    out = {}
    for row in rows:
        out[row.get(key)] = out.get(row.get(key), 0.0) + sum(services._to_float(row.get(f)) for f in fields)
    return out


def _team_short(run):
    """Why the team's stock doesn't cover a run, or "".  Packing materials
    are always the team's; a sales order's products left at confirmation, so
    only the replacements of damaged pieces come from the team."""
    have, name = stock_of(run["team_id"]), team_name(run["team_id"])
    needs = [(MATERIAL, _sum(run.get("materials") or [], "material_id", "qty"))]
    if run.get("sales_order_id"):
        for pid, qty in _extra_pieces(db.get("sales_orders", run["sales_order_id"]), run.get("items") or []).items():
            got = have.get((PRODUCT, pid), 0.0)
            if qty > got + EPS:
                return ("Packed and damaged together are %s of %s more than the order took out of stock. %s holds %s "
                        "to replace them. Ask Production for more on a packing request." % (
                            fmt_qty(qty), services.item_name(PRODUCT, pid), name,
                            fmt_qty(got, services.item_unit(PRODUCT, pid))))
    else:
        needs.insert(0, (PRODUCT, _sum(run.get("items") or [], "product_id", "qty", "damaged_qty")))
    for kind, wanted in needs:
        for item_id, qty in wanted.items():
            got = have.get((kind, item_id), 0.0)
            if qty > got + EPS:
                return "%s holds %s of %s, and this run takes %s. Ask Production for more on a packing request." % (
                    name, fmt_qty(got, services.item_unit(kind, item_id)),
                    services.item_name(kind, item_id), fmt_qty(qty))
    return ""


PACK_DAYS_BACK = 60         # an older pack date is a slip of the keyboard


def create_packing_run(channel, packer_id, lines, user_id, pack_date="",
                       order_ref="", sales_order_id=None, remarks="",
                       courier="", tracking_no="", assistants=(), materials=(),
                       packing_request_id=None):
    """Write down a run, not yet packed.
    lines: [{product_id, qty, damaged_qty, notes}]; materials: [{material_id,
    qty}] taken from the team's stock; assistants: user ids."""
    if channel not in services.PACKING_CHANNELS:
        return None, "Choose a packing channel."
    recorder = db.get("users", user_id)
    if _role(recorder) == "packing_member" and not user_team(recorder):
        return None, NO_TEAM
    team = team_for_channel(channel)
    if not team:
        return None, "No packing team is assigned to %s. Set it on the Packing Teams page." % channel
    if not may_use_team(recorder, team["id"]):
        return None, "%s is packed by %s. You can record your own team's platforms only." % (
            channel, team["name"])
    packer = db.get("users", packer_id) if packer_id else None
    if not packer or not packer.get("active", True) or not can_raise(packer):
        return None, "Choose who packed it."
    if not may_use_team(packer, team["id"]):
        return None, "%s is not in %s, the team that packs %s." % (packer.get("name"), team["name"], channel)
    helpers, err = _assistants(assistants, team["id"], packer["id"])
    if err:
        return None, err
    pack_date = _day(pack_date) if pack_date else services.today_iso()
    if not pack_date or pack_date > services.today_iso():
        return None, "The pack date must be today or earlier."
    if pack_date < (date.today() - timedelta(days=PACK_DAYS_BACK)).isoformat():
        return None, "The pack date is more than %d days ago. Check the month and the year." % PACK_DAYS_BACK

    items = []
    for line in lines:
        product = db.get("products", line.get("product_id"))
        if not product:
            continue
        qty, dmg = _number(line.get("qty"), 0.0), _number(line.get("damaged_qty"), 0.0)
        if qty < 0 or dmg < 0 or not _whole(PRODUCT, qty) or not _whole(PRODUCT, dmg):
            return None, "%s: enter the pieces packed and damaged as whole numbers, 0 or more." % product["name"]
        if qty <= 0:
            if dmg > 0:
                return None, "%s: enter how many were packed." % product["name"]
            continue
        items.append({"product_id": product["id"], "name": product.get("name"), "qty": qty,
                      "unit": product.get("unit"), "damaged_qty": dmg,
                      "notes": (line.get("notes") or "").strip()[:200]})
    if not items:
        return None, "Add at least one product with the quantity packed."

    used, packaging = {}, {m["id"]: m for m in packaging_materials()}
    for line in materials or ():
        qty = _number(line.get("qty"), 0.0)
        if qty < 0:
            return None, "Enter the packing materials used as numbers."
        if not line.get("material_id"):
            if qty > 0:
                return None, "Choose the packing material that was used."
            continue
        material = packaging.get(_int(line["material_id"]))
        if not material:
            return None, "Choose the packing materials from the list."
        if qty <= 0:
            continue
        row = used.setdefault(material["id"], {"material_id": material["id"], "qty": 0.0,
                                               "name": material.get("name"), "unit": material.get("unit")})
        row["qty"] = round(row["qty"] + qty, 6)

    request = None
    if packing_request_id:
        request = db.get("packing_requests", packing_request_id)
        if sales_order_id:
            return None, "A run is for a sales order or for a packing request, not both."
        if not request or request.get("status") not in COUNTED or request.get("channel") != channel:
            return None, "Choose a packing request of %s that was not rejected or cancelled." % channel
        if pack_date < (request.get("requested_on") or ""):
            return None, "%s was made on %s: it can't be packed before that. Check the pack date." % (
                request["request_no"], services.fmt_date(request["requested_on"]))
    if sales_order_id:
        err = _check_order(sales_order_id, items)
        if err:
            return None, err

    run = db.insert("packing_runs", {
        "run_code": "", "channel": channel,
        "team_id": team["id"], "team_name": team["name"],
        "packer_id": packer["id"], "packer_name": packer.get("name"),
        "assistants": helpers, "pack_date": pack_date,
        "order_ref": (order_ref or "").strip()[:120],
        "sales_order_id": _int(sales_order_id),
        "packing_request_id": request["id"] if request else None,
        "status": "In Progress",
        "total_qty": sum(i["qty"] for i in items),
        "damaged_qty": sum(i["damaged_qty"] for i in items),
        "stock_released": False, "stock_source": "",
        "dispatch_type": "", "handed_to": "", "handed_at": None,
        "courier": (courier or "").strip(), "tracking_no": (tracking_no or "").strip(),
        "parcel_count": None, "dispatch_notes": "", "dispatched_by": None,
        "remarks": (remarks or "").strip()[:300],
        "items": items, "materials": list(used.values()),
        "created_by": user_id, "created_at": services.now_iso(), "packed_at": None,
    })
    for row in helpers + run["materials"]:
        row["packing_run_id"] = run["id"]
    return db.update("packing_runs", run["id"], {
        "run_code": services.packing_token(run["id"]), "assistants": helpers,
        "materials": run["materials"]}), None


def mark_packed(run_id, user_id=None):
    """Confirm the run is packed and take what it used out of stock: the
    team's packing stock, or finished goods for a run from before teams."""
    with db._lock:
        run = db.get("packing_runs", run_id)
        if not run:
            return None, "Packing run not found."
        if run.get("status") != "In Progress":
            return None, "Only a run in progress can be marked packed."
        code, items, order_id = run.get("run_code"), run.get("items") or [], run.get("sales_order_id")
        source = ""
        if run.get("team_id"):
            err = (order_id and _check_order(order_id, items)) or _team_short(run)
            if err:
                return None, err
            if order_id:
                extra = _extra_pieces(db.get("sales_orders", order_id), items)
                for item in items:
                    more = extra.pop(item.get("product_id"), 0.0)
                    if more > 0:
                        item["extra_qty"] = more
                        _move(run["team_id"], PRODUCT, item["product_id"], -more, MOVE_DAMAGED, reference=code,
                              reason="Replaces damaged pieces of SO-%s" % order_id, user_id=user_id)
                db.update("packing_runs", run["id"], {"items": items})
            else:
                source = FROM_PACKING
                for field, kind in (("qty", MOVE_PACKED), ("damaged_qty", MOVE_DAMAGED)):
                    for pid, qty in _sum(items, "product_id", field).items():
                        if qty > 0:
                            _move(run["team_id"], PRODUCT, pid, -qty, kind, reference=code, user_id=user_id)
            # Written down per batch no., so it goes back to the right one.
            used = []
            for line in run.get("materials") or []:
                for lot, qty in _draw(run["team_id"], line["material_id"], line["qty"]):
                    _move(run["team_id"], MATERIAL, line["material_id"], -qty, MOVE_PACKED,
                          reference=code, lot_no=lot, user_id=user_id)
                    used.append(dict(line, qty=qty, lot_no=lot))
            run = db.update("packing_runs", run["id"], {"materials": used})
        elif not order_id:
            source = FROM_FINISHED
            needed = _sum(items, "product_id", "qty")
            for pid, qty in needed.items():
                if qty > services.current_stock(PRODUCT, pid) + EPS:
                    return None, "Not enough %s in stock to pack this run (%s on hand)." % (
                        services.item_name(PRODUCT, pid), fmt_qty(services.current_stock(PRODUCT, pid)))
            for pid, qty in needed.items():
                services.adjust_stock(PRODUCT, pid, -qty, "packed", reference_id=code, user_id=user_id)

        for item in items:
            if services._to_float(item.get("damaged_qty")) > 0:
                services.record_damage(
                    "packing", code, "product", item.get("product_id"), item.get("name"),
                    item["damaged_qty"], item.get("unit"), item.get("notes") or "Damaged during packing",
                    stage="Packing Area", user_id=user_id)
        return db.update("packing_runs", run["id"], {
            "status": "Packed", "stock_released": bool(source), "stock_source": source,
            "packed_at": services.now_iso()}), None


def pack_now(channel, packer_id, lines, user_id, **details):
    """Create a run and mark it packed in one step — the usual case on the
    floor, where the record is made once the parcels are ready.  When the
    team's stock doesn't cover it, nothing is saved."""
    with db._lock:
        run, err = create_packing_run(channel, packer_id, lines, user_id, **details)
        if err:
            return None, err
        err = _team_short(run)
        if err:
            db.delete("packing_runs", run["id"])
            return None, err
        return mark_packed(run["id"], user_id=user_id)


def cancel_packing_run(run_id, user_id=None):
    """Cancel a run: the good pieces and the packing materials go back to
    where they came from; damaged pieces stay written off."""
    with db._lock:
        run = db.get("packing_runs", run_id)
        if not run:
            return None, "Packing run not found."
        if services.is_dispatched(run):
            return None, "A run that has left the packing area can't be cancelled."
        if run.get("status") == "Cancelled":
            return None, "This run is already cancelled."
        order = db.get("sales_orders", run["sales_order_id"]) if run.get("sales_order_id") else None
        if order and order.get("status") == "Confirmed" and run["id"] in _arrived_ids(order, _order_runs(order)):
            sent = order_figures(order)
            if any(pid in sent and qty > sent[pid]["sent"] + EPS
                   for pid, qty in _sum(run.get("items") or [], "product_id", "qty").items()):
                return None, "Pieces of it came back from the customer, so it was sent. Record it as sent out instead."
        # Runs from before teams have no stock_source: finished goods.
        source = run.get("stock_source") or (FROM_FINISHED if run.get("stock_released") else "")
        for pid, qty in _sum(run.get("items") or [], "product_id", "qty").items():
            if source == FROM_PACKING:
                _move(run["team_id"], PRODUCT, pid, qty, MOVE_UNPACKED,
                      reference=run.get("run_code"), user_id=user_id)
            elif source == FROM_FINISHED:
                services.adjust_stock(PRODUCT, pid, qty, "returned",
                                      reference_id=run.get("run_code"), user_id=user_id)
        if run.get("status") == "Packed":
            for line in run.get("materials") or []:
                _move(run["team_id"], MATERIAL, line["material_id"], line["qty"], MOVE_UNPACKED,
                      reference=run.get("run_code"), lot_no=line.get("lot_no") or "", user_id=user_id)
        return db.update("packing_runs", run["id"],
                         {"status": "Cancelled", "stock_released": False}), None


# ===========================================================================
#  Figures: packed and not yet packed, and who packed
# ===========================================================================
def is_packed(run):
    """Packed, or already sent out."""
    return run.get("status") == "Packed" or services.is_dispatched(run)


def _within(day, date_from, date_to):
    day = (day or "")[:10]
    return (not date_from or day >= date_from) and (not date_to or day <= date_to)


def packed_for_requests():
    """{request id: {product id: good pieces}} from every run linked to it,
    whatever the day it was packed."""
    out = {}
    for run in db.read("packing_runs"):
        if run.get("packing_request_id") and is_packed(run):
            per = out.setdefault(run["packing_request_id"], {})
            for item in run.get("items") or []:
                per[item.get("product_id")] = per.get(item.get("product_id"), 0.0) \
                    + services._to_float(item.get("qty"))
    return out


def progress(req, packed=None):
    """How far the orders of a request are packed.  Per product line:
    not packed = max(0, ordered - packed), so what is packed over one line
    never hides what is missing on another."""
    linked = dict((packed_for_requests() if packed is None else packed).get(req["id"], {}))
    lines, extra = [], 0.0
    for l in req.get("items") or []:
        if l["item_type"] != PRODUCT:
            continue
        ordered, done = services._to_float(l.get("ordered_qty")), linked.pop(l["item_id"], 0.0)
        extra += max(0.0, done - ordered)
        lines.append({"item_id": l["item_id"], "name": l["name"], "unit": l["unit"], "ordered": ordered,
                      "packed": min(ordered, done), "not_packed": max(0.0, ordered - done)})
    extra += sum(linked.values())               # products that weren't ordered
    ordered = sum(l["ordered"] for l in lines)
    missing = sum(l["not_packed"] for l in lines)
    counts = req.get("status") in COUNTED
    return {"lines": lines, "ordered": ordered, "packed": ordered - missing, "not_packed": missing,
            "extra": extra, "percent": int(100 * (ordered - missing) / ordered) if ordered else None,
            "overdue": counts and missing > 0 and (req.get("needed_by") or "9999") < services.today_iso()}


def can_pack_now(req, progress):
    """How many of a request's pieces still to pack the team really holds."""
    have = stock_of(req["team_id"])
    return sum(min(l["not_packed"], have.get((PRODUCT, l["item_id"]), 0.0)) for l in progress["lines"])


def rest_requests(req):
    """The open requests made with Ask for the rest of ``req``."""
    return [r for r in db.query("packing_requests", rest_of=req["id"]) if r.get("status") in STILL_OPEN]


def rest_asked(req):
    """Those requests, when what they still wait for covers all that ``req``
    is short of; [] when more has to be asked for, or nothing is missing."""
    asked = rest_requests(req)
    return asked if asked and not rest_lines(req) and rest_lines(req, waiting=False) else []


def rest_asked_text(req):
    return "The rest is asked for on %s. The Production Team Head releases it." % " and ".join(
        r["request_no"] for r in rest_asked(req))


def rest_lines(req, waiting=True):
    """What to ask for so the orders of a closed request can still be packed:
    [{item_id, ordered_qty 0, requested_qty, reason}].  The orders are counted
    on ``req`` already, so they are not entered a second time.  What was asked
    for with an earlier request for the rest is left out (``waiting``)."""
    have, out = stock_of(req["team_id"]), []
    coming = {}
    for line in [l for r in rest_requests(req) for l in r.get("items") or []] if waiting else []:
        if line["item_type"] == PRODUCT:
            coming[line["item_id"]] = coming.get(line["item_id"], 0.0) + left_to_release(line)
    for l in progress(req)["lines"]:
        short = l["not_packed"] - have.get((PRODUCT, l["item_id"]), 0.0) - coming.get(l["item_id"], 0.0)
        if short > EPS:
            out.append({"item_id": str(l["item_id"]), "ordered_qty": "0", "requested_qty": "%.10g" % short,
                        "reason": "Rest of %s" % req["request_no"]})
    return out


def monitor(date_from="", date_to="", channels=None):
    """Packed vs not yet packed for the requests made in a period (dates of
    the request), and what was packed outside them (dates of packing)."""
    names = [c for c in services.PACKING_CHANNELS if channels is None or c in channels]
    packed = packed_for_requests()
    rows, by_product, overdue = [], {}, 0
    platform = {c: {"channel": c, "team": (team_for_channel(c) or {}).get("name") or "", "requests": 0,
                    "ordered": 0.0, "packed": 0.0, "not_packed": 0.0, "extra": 0.0, "overdue": 0,
                    "unlinked": 0.0, "for_orders": 0.0} for c in names}
    for req in db.read("packing_requests"):
        if req.get("status") not in COUNTED or req.get("channel") not in platform:
            continue
        p = progress(req, packed)
        overdue += p["overdue"]
        if not p["lines"] or not _within(req.get("requested_on"), date_from, date_to):
            continue
        rows.append(dict(req, progress=p))
        row = platform[req["channel"]]
        row["requests"] += 1
        row["overdue"] += p["overdue"]
        for key in ("ordered", "packed", "not_packed", "extra"):
            row[key] += p[key]
        for l in p["lines"]:
            prod = by_product.setdefault(l["item_id"], {"name": l["name"], "unit": l["unit"],
                                                        "ordered": 0.0, "packed": 0.0, "not_packed": 0.0})
            for key in ("ordered", "packed", "not_packed"):
                prod[key] += l[key]
    # A request rejected or cancelled later no longer speaks for its runs.
    counted = {r["id"] for r in db.read("packing_requests") if r.get("status") in COUNTED}
    for run in db.read("packing_runs"):
        if (run.get("channel") in platform and is_packed(run)
                and run.get("packing_request_id") not in counted
                and _within(run.get("pack_date"), date_from, date_to)):
            key = "for_orders" if run.get("sales_order_id") else "unlinked"
            platform[run["channel"]][key] += services._to_float(run.get("total_qty"))
    rows.sort(key=lambda r: (not r["progress"]["overdue"], not r["progress"]["not_packed"],
                             r.get("needed_by") or "", r["id"]))
    per = list(platform.values())
    total = {key: sum(r[key] for r in per) for key in (
        "requests", "ordered", "packed", "not_packed", "extra", "unlinked", "for_orders", "overdue")}
    total["percent"] = int(100 * total["packed"] / total["ordered"]) if total["ordered"] else None
    return {"requests": rows, "per_channel": per, "total": total, "overdue_ever": overdue,
            "per_product": sorted(by_product.values(), key=lambda r: (-r["not_packed"], -r["ordered"], r["name"]))}


def to_pack(user):
    """The requests this user's teams still have to pack, soonest first."""
    channels, packed = my_channels(user), packed_for_requests()
    rows = [dict(r, progress=progress(r, packed)) for r in linkable_requests() if r["channel"] in channels]
    return sorted((r for r in rows if r["progress"]["not_packed"] > 0),
                  key=lambda r: (r.get("needed_by") or "", r["id"]))


def top_packers(date_from="", date_to="", channels=None, limit=None):
    """Who packed the most: good pieces of packed and sent runs, under the
    main packer.  Helping is counted beside it and never added to it."""
    people = {}

    def person(uid, name):
        return people.setdefault(uid if uid else name, {
            "name": name or "-", "qty": 0.0, "runs": 0, "assisted": 0, "assisted_qty": 0.0,
            "channels": set()})
    for run in db.read("packing_runs"):
        if (not is_packed(run) or (channels is not None and run.get("channel") not in channels)
                or not _within(run.get("pack_date"), date_from, date_to)):
            continue
        qty = services._to_float(run.get("total_qty"))
        main = person(run.get("packer_id"), run.get("packer_name"))
        main["qty"] += qty
        main["runs"] += 1
        main["channels"].add(run.get("channel") or "")
        for helper in run.get("assistants") or []:
            row = person(helper.get("user_id"), helper.get("name"))
            row["assisted"] += 1
            row["assisted_qty"] += qty
    rows = [dict(r, channels=", ".join(c for c in services.PACKING_CHANNELS if c in r["channels"]))
            for r in people.values()]
    rows.sort(key=lambda r: (-r["qty"], -r["runs"], -r["assisted"], r["name"]))
    return rows[:limit] if limit else rows


def packed_per_day(date_from="", date_to="", channels=None):
    """([{"label", "net", "by_platform"}], by week?) for the stacked chart: a
    column per day, or per week (from Monday) when that would be over 45."""
    runs = [r for r in db.read("packing_runs") if is_packed(r) and _day(r.get("pack_date"))
            and (channels is None or r.get("channel") in channels)
            and _within(r["pack_date"], date_from, date_to)]
    if not runs:
        return [], False
    days = [date.fromisoformat(_day(r["pack_date"])) for r in runs]
    first = date.fromisoformat(date_from) if date_from else min(days)
    last = date.fromisoformat(date_to) if date_to else max(days)
    last = max(max(days), min(last, date.today()))
    if (last - first).days >= 45:           # don't draw weeks before the first run
        first = max(first, min(days))
    weekly = (last - first).days >= 45
    step = timedelta(days=7 if weekly else 1)
    if weekly:
        first -= timedelta(days=first.weekday())
    columns, day = {}, first
    while day <= last:
        columns[day] = {"label": day.strftime("%d %b"), "net": 0.0, "by_platform": {}}
        day += step
    for run, day in zip(runs, days):
        col = columns[day - timedelta(days=day.weekday()) if weekly else day]
        qty = services._to_float(run.get("total_qty"))
        col["net"] += qty
        col["by_platform"][run["channel"]] = col["by_platform"].get(run["channel"], 0.0) + qty
    return list(columns.values()), weekly
