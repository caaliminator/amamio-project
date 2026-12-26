"""Purchasing: the Purchase Request (PR) and the Purchase Order (PO).

Both follow the client's paper forms.

PURCHASE REQUEST FORM — PR No. (YYYY-MM-NNN), date requested, required
date, requesting department, purpose / justification, requested by; lines
of item description, purpose / use, qty, unit, est. unit cost, est. total
cost, preferred supplier, budget / category, remark; the total estimated
purchase cost; requester's notes / special instructions; signed off by
Requested by → Checked by → Approved by → Purchasing / Procurement.

PURCHASE ORDER — PO No. (the PR's number), PO date, expected delivery date,
payment terms; supplier information (name, address, contact no. / email,
TIN, contact person, supplier reference); delivery information (deliver to,
address, instructions, contact); lines of description / specification,
brand / model, qty, unit, unit price, amount, requested delivery, remarks
(the description is the item as approved on the PR); subtotal, discount,
delivery / freight, labor, other / misc. fees, VAT or NON VAT (VAT is a
percentage of the items after the
discount), grand total; terms / special instructions; Prepared by, Checked by, Approved by,
Supplier acknowledgment.

Flow: a head raises a PR → the Admin checks it (initial approval; may change
quantities or reject) → the Super Admin gives the final approval → an admin
prepares a PO from the approved lines → the Admin checks the PO, the Super
Admin approves it → the PO is issued: printed, sent, and posted to the
supplier's ledger, where payments (advance, partial, full) are recorded
against it → the Receiving Team Head records the delivery against the PO
(each box tied to its PO line) → boxes pass inspection → the PO is marked
delivered once everything ordered has been accepted (or an admin closes it
short).
"""
import math
from datetime import date

import db
import prices_service as prices
import profiles
import security
import supplier_service as sups
import uploads
import services
from services import _to_float, now_iso, today_iso

COMPANY_NAME = "Amamio Farm Products"
COMPANY_ADDRESS = "Dist. 4, Brgy. Kinabjangan, Nasipit, Agusan del Norte"

DEPARTMENTS = ["Production", "Warehouse", "Packing", "Assets & Maintenance",
               "Office / Admin"]
ROLE_DEPARTMENT = {"production_head": "Production",
                   "receiving_head": "Warehouse",
                   "packing_head": "Packing", "packing_member": "Packing",
                   "assets_head": "Assets & Maintenance"}
BUDGET_CATEGORIES = ["Raw materials", "Packaging", "Production supplies",
                     "Office supplies", "Equipment / repair", "Other"]
UNITS = ["pc", "set", "box", "pack", "kg", "g", "L", "mL", "roll", "ream",
         "gal", "bottle", "bag", "container"]
ADVANCE_PAYMENT = "Advance payment"
PARTIAL_PAYMENT = "Partial payment"
CASH_BEFORE = "Cash before delivery"
PAYMENT_TERMS = ["Cash on delivery", CASH_BEFORE, ADVANCE_PAYMENT,
                 PARTIAL_PAYMENT, "7 days", "15 days", "30 days"]
# Terms that pay part of the PO up front; the PO records how much.
UPFRONT_TERMS = (ADVANCE_PAYMENT, PARTIAL_PAYMENT)
DEFAULT_TERMS = ("Supplier shall provide goods according to the "
                 "specifications, quantities, prices and delivery requirements "
                 "stated in this PO. Please reference the PO No. on invoices "
                 "and delivery documents.")

# Both forms are approved in two stages: the Admin checks first (initial
# approval, signed "Checked by"), the Super Admin approves last ("Approved by").
PR_PENDING = "Pending Approval"
FOR_FINAL = "For Final Approval"
STAGE_ROLE = {"initial": "admin", "final": "super_admin"}
STAGE_NAME = {"initial": "Admin's check", "final": "Super Admin's final approval"}

PO_PREPARED = "Prepared"
PO_FOR_FINAL = FOR_FINAL
PO_APPROVED = "Approved"
PO_DELIVERED = "Delivered"
PO_CANCELLED = "Cancelled"
PO_BADGE = {PO_PREPARED: "badge-warn", PO_FOR_FINAL: "badge-warn",
            PO_APPROVED: "badge-ok", PO_DELIVERED: "badge-ok",
            PO_CANCELLED: "badge-danger"}
PO_TRACK = ["Prepared", "Checked by Admin", "Approved by Super Admin", "Delivered"]


def approval_stage(record):
    """'initial' while the Admin still has to check a PR or PO, 'final'
    while it waits for the Super Admin, otherwise None."""
    status = (record or {}).get("status")
    if status in (PR_PENDING, PO_PREPARED):
        return "initial"
    if status == FOR_FINAL:
        return "final"
    return None


def can_approve(user, record):
    """True if ``user`` gives the approval ``record`` is waiting for."""
    stage = approval_stage(record)
    return bool(stage) and (security.normalize_role((user or {}).get("role"))
                            == STAGE_ROLE[stage])


def waiting_on(record):
    """'the Admin's check' / 'the Super Admin's final approval', or ''."""
    stage = approval_stage(record)
    return "the " + STAGE_NAME[stage] if stage else ""


def _notify_role(role, message, link):
    services.notify_team([role], message, link=link, admins=False)


def item_choices():
    """The item dropdown on the PR and PO: stocked items, grouped as on the
    month-end reports, each with its unit, last price and usual supplier."""
    history = prices.by_material()
    suppliers = {s["id"]: s.get("name") or "" for s in db.read("suppliers")}
    groups = []
    for key, label in services.MATERIAL_CATEGORIES:
        rows = [{"id": m["id"], "name": m.get("name") or "",
                 "unit": services.purchase_unit(m),
                 # For the unit it is bought in (honey: the container); 0
                 # when it was never bought that way.
                 "cost": prices.price_in_unit(m, services.purchase_unit(m), history.get(m["id"], [])),
                 "supplier": suppliers.get(m.get("supplier_id"), ""),
                 "supplier_id": m.get("supplier_id")}
                for m in services.purchasable_materials([key])]
        if rows:
            groups.append((label, rows))
    return groups


def units_for(groups):
    """UNITS plus any unit a catalogue item uses that isn't on the list."""
    extra = sorted({r["unit"] for _, rows in groups for r in rows} - set(UNITS))
    return UNITS + extra


def supplier_names():
    return sorted({s.get("name") for s in db.read("suppliers") if s.get("name")},
                  key=str.lower)


def department_for(user):
    role = security.normalize_role((user or {}).get("role"))
    return ROLE_DEPARTMENT.get(role, "Office / Admin")


def pr_number(req):
    """The number printed on the form; older requests show their id."""
    return (req or {}).get("pr_no") or "#%s" % (req or {}).get("id", "")


def next_pr_no(on=None):
    """'2026-09-017': year-month of the request, then a running number for
    the year (as on the client's PR form)."""
    on = on or date.today()
    year = "%04d-" % on.year
    highest = 0
    for r in db.read("purchase_requests"):
        no = str(r.get("pr_no") or "")
        if no.startswith(year):
            try:
                highest = max(highest, int(no.rsplit("-", 1)[1]))
            except (ValueError, IndexError):
                continue
    return "%04d-%02d-%03d" % (on.year, on.month, highest + 1)


def _match_material(name):
    """Link a requested item to a stocked material when the names match."""
    wanted = (name or "").strip().lower()
    if not wanted:
        return None
    for m in db.read("raw_materials"):
        if (m.get("name") or "").strip().lower() == wanted and services.is_purchasable(m):
            return m["id"]
    return None


def _preferred_supplier(raw, material_id, by_material):
    """(supplier id, name to print, problem) for a PR line's preferred
    supplier: picked from the Supplier Directory (approved, and linked to
    the item when the item has linked suppliers) or left blank."""
    picked = (str(raw.get("preferred_supplier_id") or "")).strip()
    typed = (raw.get("preferred_supplier") or "").strip()
    if not picked:
        if typed:
            return None, "", ("“%s” isn't in the Supplier Directory — pick a "
                              "supplier from the list, or leave it blank." % typed)
        return None, "", None
    try:
        supplier = db.get("suppliers", int(picked))
    except (TypeError, ValueError):
        supplier = None
    problem = sups.pr_supplier_problem(supplier, material_id, by_material)
    if problem:
        return None, "", problem
    return supplier["id"], sups.display_name(supplier), None


def _clean_lines(lines):
    items, problems = [], []
    by_material = sups.links_by_material(sups.approved_links())
    for raw in lines:
        # An item picked from the dropdown carries its material id; "Other"
        # carries only the typed name.
        try:
            material_id = int(raw.get("material_id"))
        except (TypeError, ValueError):
            material_id = None
        material = db.get("raw_materials", material_id) if material_id else None
        if not material:
            material_id = None
        elif not services.is_purchasable(material):
            problems.append("%s is made in the plant, not bought — it can't be requested."
                            % material.get("name"))
            continue
        desc = ((raw.get("description") or "").strip()
                or (material or {}).get("name", ""))
        qty = _to_float(raw.get("qty"))
        if not desc and qty <= 0:
            continue
        if not desc:
            problems.append("Choose an item for every line.")
            continue
        if qty <= 0:
            problems.append("Enter a quantity for %s." % desc)
            continue
        cost = round(max(0.0, _to_float(raw.get("est_unit_cost"))), 4)
        problem = services.too_large(qty, cost, qty * cost)
        if problem:
            problems.append("%s: %s" % (desc, problem))
            continue
        material_id = material_id or _match_material(desc)
        supplier_id, supplier_name, problem = _preferred_supplier(
            raw, material_id, by_material)
        if problem:
            problems.append(problem)
            continue
        items.append({
            "item_id": len(items) + 1,
            "name": desc,
            "purpose_use": (raw.get("purpose_use") or "").strip(),
            "unit": (raw.get("unit") or "pc").strip(),
            "requested_qty": qty,
            "est_unit_cost": cost,
            "est_total": services.centavos(cost * qty),
            "preferred_supplier": supplier_name,
            "preferred_supplier_id": supplier_id,
            "budget_category": (raw.get("budget_category") or "").strip(),
            "remark": (raw.get("remark") or "").strip(),
            "material_id": material_id,
            "category": "",
            "description": "",
            "approved_qty": None,
            "received_qty": None,
            "status": "Pending",
            "note": (raw.get("remark") or "").strip(),
            "qr_token": None,
            "po_id": None,
            "po_no": "",
        })
    return items, problems


@db.atomic
def create_purchase_request(user, department, purpose, required_date, lines,
                            notes="", urgency="Normal", pr_no="",
                            date_requested="", requested_by_name="", save=True):
    """Raise a PR from the paper-form fields.  Returns (request, error).
    With ``save=False`` it is only built and checked, for the form's preview.

    ``requested_by_name`` is the requesting employee written on the form —
    the person signed in unless someone else asked for the items.  The team
    head who submits it (``user``) signs it as Approved By (Dept. Head)."""
    if department not in DEPARTMENTS:
        return None, "Choose the requesting department."
    purpose = (purpose or "").strip()
    if not purpose:
        return None, "Give the purpose / justification — the approver sees it."
    # The field shows "Name (Position)" for a user; keep the bare name.
    requestor = profiles.strip_position(requested_by_name or user.get("name") or "")
    if not requestor:
        return None, "Enter the requestor's name."
    items, problems = _clean_lines(lines)
    if problems:
        return None, problems[0]
    if not items:
        return None, "Add at least one item with a quantity."
    requested_on, problem = services.check_day(date_requested or today_iso(), "the date requested",
                                               past=True)
    if problem:
        return None, problem
    required_date, problem = services.check_day(required_date, "the expected date")
    if problem:
        return None, problem
    if required_date and required_date < requested_on:
        return None, "The expected date can't be before the date requested."
    number = pr_no or next_pr_no(date.fromisoformat(requested_on))
    req = {
        "type": "general",
        "pr_no": number,
        "requestor_id": int(user["id"]),
        "requested_by_name": requestor,
        "dept_head_id": int(user["id"]),
        "dept_head_name": user.get("name") or "",
        "dept_head_position": profiles.position_label(user),
        "dept_approved_at": requested_on,
        "department": department,
        "purpose": purpose,
        "reason": purpose,
        "date_requested": requested_on,
        "needed_by": required_date,
        "urgency": urgency if urgency in services.URGENCY_LEVELS else "Normal",
        "notes": (notes or "").strip(),
        "remarks": "",
        "check_remarks": "",
        "total_estimated": round(sum(i["est_total"] for i in items), 2),
        "status": PR_PENDING,
        "checked_by_name": "",
        "checked_at": "",
        "approved_by_name": "",
        "purchasing_by_name": "",
        "purchasing_date": "",
        "items": items,
        "created_at": now_iso(),
    }
    if not save:
        return req, None
    req = db.insert("purchase_requests", req)
    _notify_role(
        "admin", "Purchase request %s from %s — %s (est. %s) awaiting your check."
        % (number, department, purpose[:60], services.fmt_peso(req["total_estimated"])),
        "/approvals/%d" % req["id"])
    return req, None


def _typed_qty_problem(items, decisions):
    """An error text when a quantity typed by the approver can't be meant.  A
    blank one keeps the quantity asked for; a line ticked Reject has none."""
    for it in items:
        decision = decisions.get(it["item_id"], {})
        typed = str(decision.get("approved_qty") if decision.get("approved_qty") is not None else "").strip()
        if decision.get("reject") or not typed:
            continue
        name = it.get("name") or (db.get("raw_materials", it.get("material_id")) or {}).get("name") \
            or "Item %s" % it["item_id"]
        qty = _to_float(typed, -1.0)
        if qty < 0:
            return "%s: enter the approved quantity as a number, zero or more." % name
        if services.too_large(qty):
            return "%s: %s" % (name, services.too_large(qty))
    return None


@db.atomic
def decide_request(request_id, user, decisions, remarks, action):
    """The Admin's check (initial approval) or the Super Admin's final
    approval of a PR, whichever it is waiting for.  Returns (request, error).

    ``decisions``: {item_id: {"reject": bool, "approved_qty": str|None}};
    ``action``: 'approve' | 'revise' | 'reject'.  The approver's name fills
    the form's Checked by (Admin) or Approved by (Super Admin).  Items only
    become orderable after the final approval."""
    req = db.get("purchase_requests", request_id)
    if not req:
        return None, "Purchase request not found."
    stage = approval_stage(req)
    if not stage:
        return None, "Request %s has already been decided." % pr_number(req)
    if not can_approve(user, req):
        return None, ("Request %s is waiting for %s."
                      % (pr_number(req), waiting_on(req)))
    if action != "reject":
        problem = _typed_qty_problem(req.get("items") or [], decisions)
        if problem:
            return None, problem
    name = user.get("name") or ""
    remarks = (remarks or "").strip()

    if stage == "initial" and action != "reject":
        items = req.get("items") or []
        for it in items:
            it["approved_qty"] = services.decided_qty(
                it, decisions.get(it["item_id"], {}), action)
            it["status"] = "Pending" if it["approved_qty"] else "Rejected"
        if any(it["approved_qty"] for it in items):
            req = db.update("purchase_requests", request_id, {
                "items": items, "status": FOR_FINAL, "check_remarks": remarks,
                "checked_by_name": name, "checked_at": now_iso()})
            _notify_role("super_admin",
                         "Purchase request %s was checked by %s — awaiting your "
                         "final approval." % (pr_number(req), name),
                         "/approvals/%d" % request_id)
            services.notify(req.get("requestor_id"),
                            "Your purchase request %s was checked by %s and is "
                            "waiting for the Super Admin's final approval."
                            % (pr_number(req), name),
                            link="/requests/%d" % request_id)
            return req, None
        action = "reject"   # every line was rejected at the check

    # The Admin's reason is kept in check_remarks: ``remarks`` is the Super Admin's.
    notes = requester_notes(req)
    services.apply_decision(request_id, decisions, "" if stage == "initial" else remarks,
                            action, decider_id=user["id"])
    if stage == "initial":
        signoff = {"checked_by_name": name, "checked_at": now_iso(),
                   "check_remarks": remarks}
    else:
        signoff = {"approved_by_name": name}
    if req.get("notes") is None:        # an older request kept its notes in ``remarks``
        signoff["notes"] = notes
    return db.update("purchase_requests", request_id, signoff), None


def approvals_for(user):
    """What waits for this user's approval: (requests, purchase orders)."""
    reqs = [r for r in db.read("purchase_requests") if can_approve(user, r)]
    reqs.sort(key=lambda r: r.get("created_at", ""))
    pos = [p for p in db.read("purchase_orders") if can_approve(user, p)]
    pos.sort(key=lambda p: (p.get("po_date") or "", p.get("id")))
    return reqs, pos


def record_signoff(request_id, checked_by_name, approver):
    """Set the Checked by / Approved by names directly (demo data)."""
    return db.update("purchase_requests", request_id, {
        "checked_by_name": (checked_by_name or "").strip(),
        "approved_by_name": (approver or {}).get("name") or "",
    })


# --- Purchase orders -----------------------------------------------------------
def orderable_items(req):
    """Approved lines of a PR not yet on a (live) purchase order."""
    return [it for it in (req.get("items") or [])
            if it.get("status") == "Ordered" and not it.get("po_id")]


def _goods_in(po, line, unit, field="good_qty"):
    """What the accepted boxes and honey containers of a PO line hold, in
    ``unit``.  None when that can't be told: the item is counted in something
    else, or an older record holds the whole order."""
    boxes = [b for b in db.query("receiving_boxes", po_id=po["id"])
             if b.get("po_line_no") == line["line_no"]]
    total = 0.0
    for box in boxes:
        if services.box_status(box) != services.BOX_ACCEPTED:
            continue
        if _whole_order(box, len(boxes), line) \
                or services.po_unit_kind(unit, box.get("unit")) not in ("same", "measure"):
            return None
        total += services.po_goods_qty(box.get(field), box.get("unit"), unit)
    for c in db.query("honey_containers", po_id=po["id"]):
        if c.get("po_line_no") == line["line_no"] and c.get("status") == "Pass":
            total += services.honey_po_qty(c, unit)
    return total


def _came_in(po, line, it, received, wanted):
    """``received`` of a PO line, in the unit of its PR line ``it``.
    ``wanted``: what that line still needed when the PO was made."""
    unit = it.get("unit") or line.get("unit")
    kind = services.po_unit_kind(unit, line.get("unit"))
    if kind == "same":
        return received
    if kind == "measure":
        return services.convert_measure(received, line.get("unit"), unit)
    goods = _goods_in(po, line, unit)
    if goods is None and _to_float(line.get("qty")) > 0:
        # The two can't be compared: the same share of what was wanted.
        goods = received / _to_float(line["qty"]) * max(0.0, wanted)
    return goods or 0.0


def received_before(req, it):
    """What earlier purchase orders of a PR line already brought in, in the
    unit of the request (a PO cancelled after part of it arrived)."""
    total = 0.0
    for po in db.query("purchase_orders", purchase_request_id=req["id"]):
        if po["id"] == it.get("po_id"):
            continue
        for line in po.get("items") or []:
            if line.get("pr_item_id") != it.get("item_id"):
                continue
            total += _came_in(po, line, it, po_receipts(po)[line["line_no"]]["received"],
                              _to_float(it.get("approved_qty")) - total)
    return round(total, 3)


def qty_again(req, it, line):
    """How much of a cancelled PO's ``line`` to order again, in that line's
    unit, to bring in what ``it`` (a row of order_lines) still needs.  None
    when what one box holds isn't known."""
    if not it["received_before"]:
        return _to_float(line.get("qty"))
    unit, kind = line.get("unit"), services.po_unit_kind(line.get("unit"), it["unit"])
    if kind == "same":
        return it["order_qty"]
    if kind == "measure":
        return round(services.convert_measure(it["order_qty"], it["unit"], unit), 3)
    goods = counted = 0.0
    for po in db.query("purchase_orders", purchase_request_id=req["id"]):
        for other in po.get("items") or []:
            if other.get("pr_item_id") == it["item_id"] and prices.same_unit(other.get("unit"), unit):
                goods += _goods_in(po, other, it["unit"], "declared_qty") or 0.0
                counted += po_receipts(po)[other["line_no"]]["received"]
    if goods <= 0 or counted <= 0:
        return None
    # The amounts are kept to 3 decimals: a hair off a round figure is that figure.
    again, slack = it["order_qty"] * counted / goods, 0.01 * counted / goods
    if services._goods_measure(unit):
        slack = max(slack, 0.0001 * again)
        return next((round(again, d) for d in (0, 1, 2) if 0 < round(again, d) and abs(round(again, d) - again) <= slack),
                    round(again, 3))
    return float(math.ceil(again - min(slack, 0.02)))


def order_lines(req):
    """orderable_items with name, unit and cost filled in — lines of older
    production requests only carry the material id.  ``order_qty`` is what is
    still to be ordered: approved, less what came in on an earlier PO."""
    rows = []
    for it in orderable_items(req):
        m = (db.get("raw_materials", it["material_id"])
             if it.get("material_id") else None) or {}
        unit = it.get("unit") or services.purchase_unit(m)
        history = prices.history(m["id"]) if m else []
        approved = _to_float(it.get("requested_qty") if it.get("approved_qty") in (None, "")
                             else it.get("approved_qty"))
        before = received_before(req, dict(it, unit=unit))
        rows.append(dict(it, received_before=before,
                         order_qty=round(max(0.0, approved - before), 3) or approved,
                         name=it.get("name") or m.get("name")
                         or "Item %s" % it.get("item_id"), unit=unit,
                         last_paid=prices.last_paid(m["id"], history) if m else None,
                         est_unit_cost=it.get("est_unit_cost")
                         or prices.price_in_unit(m, unit, history) or None))
    return rows


def requests_awaiting_po():
    rows = []
    for r in db.read("purchase_requests"):
        if r.get("status") in ("Approved", "Revised") and orderable_items(r):
            rows.append(r)
    rows.sort(key=lambda r: r.get("needed_by") or r.get("created_at") or "")
    return rows


def next_po_no(req):
    base = req.get("pr_no") or "PR%d" % req["id"]
    taken = {p.get("po_no") for p in db.read("purchase_orders")}
    if base not in taken:
        return base
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        candidate = "%s-%s" % (base, letter)
        if candidate not in taken:
            return candidate
    return "%s-%d" % (base, len(taken) + 1)


VAT, NON_VAT = "VAT", "NON VAT"


def _totals(items, discount, freight, vat_rate, labor=0, other_fees=0,
            vat_type=VAT):
    """Subtotal, adjustments and grand total.  VAT is a percentage of the
    items after the discount (``tax`` keeps the peso amount).  A PO marked
    NON VAT — or with a VAT rate of 0 — is recorded as NON VAT."""
    subtotal = round(sum(i["amount"] for i in items), 2)
    discount, freight, labor, other = (round(max(0.0, _to_float(v)), 2)
                                       for v in (discount, freight, labor, other_fees))
    rate = round(min(100.0, max(0.0, _to_float(vat_rate))), 2)
    if vat_type == NON_VAT or not rate:
        vat_type, rate = NON_VAT, 0.0
    else:
        vat_type = VAT
    tax = services.centavos(max(0.0, subtotal - discount) * rate / 100)
    return {"subtotal": subtotal, "discount": discount, "freight": freight,
            "labor": labor, "other_fees": other, "vat_type": vat_type,
            "vat_rate": rate, "tax": tax,
            "grand_total": round(subtotal - discount + freight + labor + other + tax, 2)}


# The PO's supplier fields that come from the Supplier Directory, as
# (key in the supplier dict / supplier_card, PO field).
LOCKABLE = [("address", "supplier_address"), ("contact", "supplier_contact"),
            ("tin", "supplier_tin"), ("contact_person", "supplier_contact_person"),
            ("type", "supplier_type")]


@db.atomic
def create_purchase_order(request_id, user, header, supplier, delivery, lines,
                          totals, signoffs=None, save=True,
                          save_to_directory=False):
    """Prepare a PO from an approved PR.  Returns (po, error).

    With ``save=False`` nothing is stored or sent: the PO is only built and
    checked, for the preview on the form's last step.

    supplier: {id (from the Supplier Directory, required), address, contact,
               tin, contact_person, type, reference} — the name and every
               detail the directory has come from the directory (what was
               typed for them is ignored); details the directory has blank
               are taken as typed, for this PO only — or also written to
               the directory with ``save_to_directory``.  ``reference`` is
               the supplier's quotation / invoice no.
    header:   {po_date, expected_delivery, payment_terms, advance_amount} —
              the amount is required for advance / partial payment terms.
    lines: [{pr_item_id, brand_model, qty, unit, unit_price,
             requested_delivery, remarks}] — only approved PR lines that
    are not on another PO yet.  The description is always the item as
    approved on the PR.
    totals: {discount, freight, labor, other_fees, other_fees_note,
             vat_type ("VAT" / "NON VAT"), vat_rate (%), terms}.
    Prepared by is the person signed in; Checked by and Approved by are
    filled in by the two approvals."""
    req = db.get("purchase_requests", request_id)
    if not req:
        return None, "Purchase request not found."
    open_items = {it["item_id"]: it for it in order_lines(req)}
    if not open_items:
        return None, "This request has no approved items left to order."
    try:
        directory = db.get("suppliers", int(supplier.get("id")))
    except (TypeError, ValueError):
        directory = None
    if not directory:
        return None, "Choose the supplier from the Supplier Directory."
    if not services.supplier_approved(directory):
        return None, ("%s is not on the Approved Supplier List — approve it in "
                      "the Supplier Directory first." % directory.get("name"))
    supplier_name = sups.display_name(directory)
    card = supplier_card(directory)

    def sup(key):
        """The directory's value when it has one, else what was typed."""
        if card.get(key):
            return card[key]
        value = (supplier.get(key) or "").strip()
        if key == "type":
            return sups.clean_type(value)
        return value[:255]

    items = []
    for raw in lines:
        try:
            pr_item_id = int(raw.get("pr_item_id"))
        except (TypeError, ValueError):
            continue
        if pr_item_id not in open_items or raw.get("include") == "0":
            continue
        qty = _to_float(raw.get("qty"))
        # To 4 decimals: 3,000 labels for 1,250.00 are 0.4167 each.
        price = round(_to_float(raw.get("unit_price")), 4)
        if qty <= 0:
            return None, "Enter a quantity for %s." % open_items[pr_item_id]["name"]
        if price < 0:
            return None, "Unit prices can't be negative."
        free = raw.get("free") == "1"
        if not price and not free:
            return None, ("Enter the unit price of %s, or tick “Free of charge”."
                          % open_items[pr_item_id]["name"])
        if price and free:
            return None, ("%s is marked free of charge but has a price. Clear one of them."
                          % open_items[pr_item_id]["name"])
        problem = services.too_large(qty, price, qty * price)
        if problem:
            return None, "%s: %s" % (open_items[pr_item_id]["name"], problem)
        wanted, problem = services.check_day(raw.get("requested_delivery"),
                                             "the requested delivery date")
        if problem:
            return None, problem
        # Ordered exactly as approved on the PR — not editable on the PO.
        description = open_items[pr_item_id]["name"]
        material_id = open_items[pr_item_id].get("material_id")
        items.append({
            "line_no": len(items) + 1,
            "pr_item_id": pr_item_id,
            "material_id": material_id,
            "description": description,
            "brand_model": (raw.get("brand_model") or "").strip(),
            "qty": qty,
            "unit": (raw.get("unit") or open_items[pr_item_id].get("unit") or "pc").strip(),
            "unit_price": price,
            "amount": services.centavos(qty * price),
            "requested_delivery": wanted,
            "remarks": (raw.get("remarks") or "").strip(),
        })
    if not items:
        return None, "Choose at least one approved item to order."
    problem = sups.po_supplier_problem(directory, [i["material_id"] for i in items])
    if problem:
        return None, problem
    po_date, problem = services.check_day(header.get("po_date") or today_iso(), "the PO date")
    if problem:
        return None, problem
    expected, problem = services.check_day(header.get("expected_delivery"),
                                           "the expected delivery date")
    if problem:
        return None, problem
    if expected and expected < po_date:
        return None, "The expected delivery date can't be before the PO date."
    vat_type = NON_VAT if (totals.get("vat_type") or "").strip().upper() == NON_VAT else VAT
    rate = _to_float(totals.get("vat_rate")) if vat_type == VAT else 0.0
    if rate < 0 or rate > 100:
        return None, "VAT is a percentage between 0 and 100."
    if _to_float(totals.get("other_fees")) < 0:
        return None, "Other / misc. fees can't be negative."
    problem = services.too_large(*(totals.get(k) for k in ("discount", "freight", "labor",
                                                           "other_fees")))
    if problem:
        return None, problem
    money = _totals(items, totals.get("discount"), totals.get("freight"),
                    rate, totals.get("labor"), totals.get("other_fees"), vat_type)
    if money["discount"] > money["subtotal"] + 0.005:
        return None, ("The discount (%s) can't be more than the items (%s)."
                      % (services.fmt_peso(money["discount"]), services.fmt_peso(money["subtotal"])))
    money["other_fees_note"] = (" ".join((totals.get("other_fees_note") or "").split())[:120]
                                if money["other_fees"] else "")
    terms = (header.get("payment_terms") or "").strip()
    advance = 0.0
    if terms in UPFRONT_TERMS:
        advance = round(_to_float(header.get("advance_amount")), 2)
        if advance <= 0:
            return None, "Enter how much is paid up front for the %s." % terms.lower()
        if advance > money["grand_total"] + 0.005:
            return None, "The amount paid up front can't be more than the grand total."

    signoffs = signoffs or {}
    po = dict(
        po_no=next_po_no(req),
        purchase_request_id=req["id"],
        pr_no=req.get("pr_no") or "",
        po_date=po_date,
        expected_delivery=expected,
        payment_terms=terms,
        advance_amount=advance,
        supplier_id=directory["id"],
        supplier_name=supplier_name,
        supplier_address=sup("address"),
        supplier_contact=sup("contact"),
        supplier_tin=sup("tin"),
        supplier_contact_person=sup("contact_person"),
        supplier_type=sup("type"),
        supplier_reference=(supplier.get("reference") or "").strip()[:80],
        deliver_to=(delivery.get("deliver_to") or COMPANY_NAME).strip(),
        delivery_address=(delivery.get("address") or COMPANY_ADDRESS).strip(),
        delivery_instructions=(delivery.get("instructions") or "").strip(),
        delivery_contact=(delivery.get("contact") or "").strip(),
        items=items,
        terms=(totals.get("terms") or DEFAULT_TERMS).strip(),
        prepared_by_name=(signoffs.get("prepared_by") or user.get("name") or "").strip(),
        prepared_at=today_iso(),
        checked_by_name="",
        checked_at="",
        approved_by_name="",
        approved_at="",
        supplier_ack_name="",
        supplier_ack_date="",
        status=PO_PREPARED,
        delivered_at="",
        cancelled_at="",
        created_by=user["id"],
        created_at=now_iso(),
        **money,
    )
    if not save:
        return po, None
    po = db.insert("purchase_orders", po)
    if save_to_directory:
        _save_blanks_to_directory(directory, card, po)
    # The PR lines now point at their PO; the PR's Purchasing / Procurement
    # sign-off is whoever prepared it.
    ordered = {i["pr_item_id"] for i in items}
    for it in req.get("items") or []:
        if it["item_id"] in ordered:
            it["po_id"] = po["id"]
            it["po_no"] = po["po_no"]
    changes = {"items": req["items"],
               "purchasing_by_name": po["prepared_by_name"],
               "purchasing_date": po["prepared_at"]}
    if not orderable_items(req):
        changes["status"] = "Ordered"
    db.update("purchase_requests", req["id"], changes)
    services.notify(req.get("requestor_id"),
                    "PO %s prepared for your request %s (%s)."
                    % (po["po_no"], pr_number(req), supplier_name),
                    link="/requests/%d" % req["id"])
    _notify_role("admin", "PO %s to %s (%s) prepared by %s — awaiting your check."
                 % (po["po_no"], supplier_name, services.fmt_peso(po["grand_total"]),
                    po["prepared_by_name"]), "/purchasing/%d" % po["id"])
    return po, None


@db.atomic
def approve_purchase_order(po_id, user):
    """The Admin's check (signed Checked by), then the Super Admin's final
    approval (Approved by).  The final approval issues the PO: it can be
    printed and sent, is posted to the supplier's ledger, and Receiving
    expects the delivery."""
    po = db.get("purchase_orders", po_id)
    if not po:
        return None, "Purchase order not found."
    stage = approval_stage(po)
    if not stage:
        return None, "PO %s is not waiting for an approval." % po["po_no"]
    if not can_approve(user, po):
        return None, "PO %s is waiting for %s." % (po["po_no"], waiting_on(po))
    if po.get("supplier_id") and not services.supplier_approved(
            db.get("suppliers", po["supplier_id"])):
        return None, ("%s is not on the Approved Supplier List — approve it in "
                      "the Supplier Directory first." % po.get("supplier_name"))
    name = user.get("name") or ""
    link = "/purchasing/%d" % po_id
    if stage == "initial":
        po = db.update("purchase_orders", po_id, {
            "status": PO_FOR_FINAL, "checked_by_name": name,
            "checked_at": today_iso()})
        _notify_role("super_admin", "PO %s to %s was checked by %s — awaiting "
                     "your final approval." % (po["po_no"], po["supplier_name"], name),
                     link)
        return po, None
    po = db.update("purchase_orders", po_id, {
        "status": PO_APPROVED, "approved_by_name": name,
        "approved_at": today_iso()})
    services.notify(po.get("created_by"),
                    "PO %s to %s is approved — print it and send it to the supplier."
                    % (po["po_no"], po["supplier_name"]), link=link)
    _notify_role("finance_admin", "PO %s to %s is issued — %s%s. It is on the "
                 "supplier's ledger." % (po["po_no"], po["supplier_name"],
                                         services.fmt_peso(po.get("grand_total")),
                                         ", %s" % po["payment_terms"] if po.get("payment_terms") else ""),
                 "/finance/due")
    _notify_role("receiving_head", "PO %s from %s is approved — expect the delivery%s."
                 % (po["po_no"], po["supplier_name"],
                    " on %s" % po["expected_delivery"] if po.get("expected_delivery") else ""),
                 "/receiving/")
    return po, None


@db.atomic
def mark_delivered(po_id, user):
    """Close a PO by hand — e.g. the supplier sent less and nothing more is
    coming.  What was accepted at inspection stays as received."""
    po = db.get("purchase_orders", po_id)
    if not po:
        return None, "Purchase order not found."
    if po.get("status") != PO_APPROVED:
        return None, "Only an approved PO can be marked delivered."
    receipts = po_receipts(po)
    if any(r["pending"] for r in receipts.values()):
        return None, ("Some boxes from this PO are still being inspected — "
                      "wait for their decision first.")
    _update_request_lines(po, receipts, closing=True)
    po = db.update("purchase_orders", po_id, {"status": PO_DELIVERED,
                                              "delivered_at": today_iso()})
    services.notify_admins("PO %s from %s marked delivered."
                           % (po["po_no"], po["supplier_name"]),
                           link="/purchasing/%d" % po_id)
    return po, None


@db.atomic
def cancel_purchase_order(po_id, user):
    """Cancel a PO that has not been delivered; its PR lines can be ordered
    again on a new PO, less what this one already brought in."""
    po = db.get("purchase_orders", po_id)
    if not po:
        return None, "Purchase order not found."
    if po.get("status") in (PO_DELIVERED, PO_CANCELLED):
        return None, "A delivered or cancelled PO can't be cancelled."
    if any(r["pending"] for r in po_receipts(po).values()):
        return None, ("Some boxes from this PO are still being inspected — "
                      "wait for their decision first.")
    req = db.get("purchase_requests", po.get("purchase_request_id"))
    if req:
        for it in req.get("items") or []:
            if it.get("po_id") == po["id"] and it.get("status") != "Received":
                it["po_id"] = None
                it["po_no"] = ""
                got = received_before(req, it)
                if got and got >= _to_float(it.get("approved_qty")) - 1e-9:
                    it["status"] = "Received"
        changes = {"items": req["items"]}
        if req.get("status") == "Ordered" and orderable_items(req):
            # As the approver left it: Revised when a quantity was changed.
            revised = any(it.get("status") != "Rejected" and it.get("approved_qty") not in (None, "")
                          and _to_float(it["approved_qty"]) != _to_float(it.get("requested_qty"))
                          for it in req["items"])
            changes["status"] = "Revised" if revised else "Approved"
        elif all(it.get("status") in ("Received", "Rejected") for it in req["items"]):
            changes["status"] = "Received"
        db.update("purchase_requests", req["id"], changes)
    return db.update("purchase_orders", po_id, {"status": PO_CANCELLED,
                                                "cancelled_at": today_iso()}), None


# --- Receiving against a purchase order ------------------------------------------
# Boxes are counted in the item's stock unit, a PO line in the unit it was
# ordered in: services.po_goods_qty turns one into the other.
_BUDGET_TO_CATEGORY = {"Raw materials": "raw", "Packaging": "packaging",
                       "Office supplies": "office"}
_WEIGHT_UNITS = {"kg", "g"}


def _whole_order(box, boxes, line):
    """An older delivery may be one record holding the whole order: "2" for
    the 2 boxes ordered.  Boxes made since then are counted one by one."""
    return boxes == 1 and not box.get("counted_by_box") \
        and _to_float(box.get("declared_qty")) == _to_float(line.get("qty"))


def po_receipts(po, before=None):
    """Per PO line: accepted qty, qty still in inspection, boxes delivered.
    ``before``: only what came with deliveries recorded before that one."""
    lines = {it["line_no"]: it for it in po.get("items") or []}
    rows = {no: {"received": 0.0, "pending": 0.0, "rejected": 0.0, "boxes": 0} for no in lines}
    boxes = [b for b in db.query("receiving_boxes", po_id=po["id"]) if b.get("po_line_no") in rows
             and (before is None or (b.get("batch_id") or 0) < before)]
    on_line = {}
    for box in boxes:
        on_line[box["po_line_no"]] = on_line.get(box["po_line_no"], 0) + 1
    for box in boxes:
        no = box["po_line_no"]
        row, line = rows[no], lines[no]
        row["boxes"] += 1
        whole = _whole_order(box, on_line[no], line)

        def counts(field):
            return _to_float(box.get(field)) if whole else services.po_goods_qty(
                box.get(field), box.get("unit"), line.get("unit"))

        status = services.box_status(box)
        if status == services.BOX_ACCEPTED:
            row["received"] += counts("good_qty")
        elif status in (services.BOX_AWAITING, services.BOX_HOLD):
            row["pending"] += counts("declared_qty")
        elif status == services.BOX_REJECTED:
            row["rejected"] += counts("declared_qty")
    # Honey on the PO came in containers: PASSED counts as received, not yet
    # checked as still in inspection, FAILED as rejected — recorded (and
    # reported) but not received, like a rejected box.
    units = {it["line_no"]: it.get("unit") for it in po.get("items") or []}
    for c in db.query("honey_containers", po_id=po["id"]):
        row = rows.get(c.get("po_line_no"))
        if row is None or before is not None and (c.get("receiving_batch_id") or 0) >= before:
            continue
        row["boxes"] += 1
        qty = services.honey_po_qty(c, units.get(c.get("po_line_no")))
        if c.get("status") == "Pass":
            row["received"] += qty
        elif c.get("status") == "Failed":
            row["rejected"] += qty
        else:
            row["pending"] += qty
    return rows


def lines_to_receive(po, before=None):
    """The PO's lines with what is received, in inspection and still to come."""
    receipts = po_receipts(po, before)
    rows = []
    for it in po.get("items") or []:
        r = receipts[it["line_no"]]
        qty = _to_float(it.get("qty"))
        remaining = max(0.0, round(qty - r["received"] - r["pending"], 3))
        # What comes in is counted in the unit the item is stocked in.
        material = db.get("raw_materials", it["material_id"]) if it.get("material_id") else None
        stock_unit = (material or {}).get("unit") or it.get("unit") or "pc"
        kind = services.po_unit_kind(it.get("unit"), stock_unit)
        rows.append(dict(it, received=round(r["received"], 3), pending=round(r["pending"], 3),
                         rejected=round(r["rejected"], 3), boxes=r["boxes"],
                         by_container=services.honey_by_container(it.get("unit")),
                         remaining=remaining, stock_unit=stock_unit, unit_kind=kind,
                         remaining_stock=remaining if kind == "same" else services.convert_measure(
                             remaining, it.get("unit"), stock_unit) if kind == "measure" else None))
    return rows


def open_pos_for_receiving():
    """Approved POs with something still to come — what Receiving expects."""
    rows = []
    for po in db.read("purchase_orders"):
        if po.get("status") != PO_APPROVED:
            continue
        lines = lines_to_receive(po)
        waiting = [l for l in lines if l["remaining"] > 0]
        if not waiting:
            continue
        rows.append({"id": po["id"], "po_no": po.get("po_no"),
                     "supplier_name": po.get("supplier_name"),
                     "expected_delivery": po.get("expected_delivery") or "",
                     "lines": waiting,
                     "summary": ", ".join(
                         "%s %s" % (l["description"], services.fmt_qty(l["remaining"], l.get("unit") or ""))
                         for l in waiting[:3]) + (" + %d more" % (len(waiting) - 3)
                                                  if len(waiting) > 3 else "")})
    rows.sort(key=lambda r: (r["expected_delivery"] or "9999", r["po_no"] or ""))
    return rows


def material_for_po_line(po, line):
    """The stock item a PO line is received into, created (once) for items
    ordered that aren't on the materials list yet."""
    if line.get("material_id"):
        material = db.get("raw_materials", line["material_id"])
        if material:
            return material
    material = _match_material(line.get("description"))
    material = db.get("raw_materials", material) if material else None
    req = db.get("purchase_requests", po.get("purchase_request_id")) or {}
    pr_item = next((i for i in req.get("items") or []
                    if i.get("item_id") == line.get("pr_item_id")), {})
    if not material:
        unit = (line.get("unit") or "pc").strip()
        material = db.insert("raw_materials", {
            "name": line.get("description") or "Received item",
            "category": _BUDGET_TO_CATEGORY.get(pr_item.get("budget_category"), "cleaning"),
            "subcategory": "",
            "unit": unit,
            "track_mode": "weight" if unit in _WEIGHT_UNITS else "piece",
            "stock_qty": 0.0,
            "reorder_level": 0,
            "supplier_id": po.get("supplier_id"),
            "unit_cost": _to_float(line.get("unit_price")),
            "created_at": now_iso(),
        })
        sups.ensure_link(po.get("supplier_id"), material["id"])
    # Remember the link on the PO line and the PR line it came from.
    for it in po.get("items") or []:
        if it["line_no"] == line["line_no"]:
            it["material_id"] = material["id"]
    db.update("purchase_orders", po["id"], {"items": po["items"]})
    if pr_item:
        pr_item["material_id"] = material["id"]
        db.update("purchase_requests", req["id"], {"items": req["items"]})
    return material


def _update_request_lines(po, receipts, closing=False):
    """Copy what came in onto the PR lines of this PO."""
    req = db.get("purchase_requests", po.get("purchase_request_id"))
    if not req:
        return
    by_pr_item = {it.get("pr_item_id"): it for it in po.get("items") or []}
    for it in req.get("items") or []:
        line = by_pr_item.get(it.get("item_id"))
        if it.get("po_id") != po["id"] or not line:
            continue
        r = receipts[line["line_no"]]
        # (With what an earlier, cancelled PO of the same line brought in.)
        before = received_before(req, it)
        it["received_qty"] = round(before + _came_in(
            po, line, it, r["received"], _to_float(it.get("approved_qty")) - before), 3)
        full = r["received"] >= _to_float(line.get("qty")) - 1e-9
        if (full or closing) and not r["pending"]:
            it["status"] = "Received"
    changes = {"items": req["items"]}
    if all(it.get("status") in ("Received", "Rejected") for it in req["items"]):
        changes["status"] = "Received"
    db.update("purchase_requests", req["id"], changes)


@db.atomic
def sync_po_receipts(po_id):
    """After a box from this PO is decided: update the PR lines, and mark
    the PO delivered once every line has been accepted in full."""
    po = db.get("purchase_orders", po_id)
    if not po:
        return po
    receipts = po_receipts(po)
    if po.get("approved_at"):
        prices.record_po(po, receipts)
    if po.get("status") != PO_APPROVED:
        return po
    _update_request_lines(po, receipts)
    complete = all(not receipts[it["line_no"]]["pending"]
                   and receipts[it["line_no"]]["received"]
                   >= _to_float(it.get("qty")) - 1e-9
                   for it in po.get("items") or [])
    if complete:
        po = db.update("purchase_orders", po_id, {"status": PO_DELIVERED,
                                                  "delivered_at": today_iso()})
        services.notify_admins(
            "PO %s from %s is delivered — everything ordered passed inspection."
            % (po["po_no"], po["supplier_name"]), link="/purchasing/%d" % po_id)
    return po


def po_track(po):
    status = po.get("status")
    if status == PO_CANCELLED:
        return [("Prepared", "done"), ("Cancelled", "now")]
    reached = {PO_PREPARED: 0, PO_FOR_FINAL: 1, PO_APPROVED: 2,
               PO_DELIVERED: 3}.get(status, 0)
    return [(label, "done" if i < reached else ("now" if i == reached else ""))
            for i, label in enumerate(PO_TRACK)]


def supplier_card(supplier):
    """What the PO's supplier block shows, from the Supplier Directory.  A
    field the directory has is locked on the PO; a blank one is typed."""
    contact = ", ".join(p for p in (supplier.get("phone"), supplier.get("email")) if p)
    return {"id": supplier["id"], "name": supplier.get("name") or "",
            "label": sups.display_name(supplier),
            "address": supplier.get("address") or "",
            "contact": contact or supplier.get("buy_from") or "",
            "tin": supplier.get("tin") or "",
            "contact_person": supplier.get("contact_person") or "",
            "type": supplier.get("supplier_type") or "",
            "approved": services.supplier_approved(supplier)}


def _save_blanks_to_directory(directory, card, po):
    """"Also save to the Supplier Directory": details typed on the PO for
    fields the directory had blank.  Never overwrites what it has."""
    changes = {}
    for key, field, target in (("address", "supplier_address", "address"),
                               ("tin", "supplier_tin", "tin"),
                               ("contact_person", "supplier_contact_person", "contact_person"),
                               ("type", "supplier_type", "supplier_type")):
        if not card.get(key) and po.get(field):
            changes[target] = po[field]
    contact = po.get("supplier_contact") or ""
    if not card.get("contact") and contact:
        for part in [p.strip() for p in contact.replace(";", ",").split(",") if p.strip()]:
            if "@" in part and not directory.get("email"):
                changes["email"] = part[:120]
            elif "@" not in part and not directory.get("phone"):
                changes["phone"] = sups.clean_phone(part)[:120]
    if changes:
        db.update("suppliers", directory["id"], changes)


def purchasing_counts():
    orders = db.read("purchase_orders")
    return {
        "awaiting_po": len(requests_awaiting_po()),
        "prepared": sum(1 for p in orders if p.get("status") == PO_PREPARED),
        "for_final": sum(1 for p in orders if p.get("status") == PO_FOR_FINAL),
        "approved": sum(1 for p in orders if p.get("status") == PO_APPROVED),
    }


def summary_line(req):
    items = req.get("items") or []
    first = items[0].get("name") if items and items[0].get("name") else None
    if req.get("type") == "production":
        first = "Ingredients for %s" % (req.get("product_name") or "production")
    more = len(items) - 1
    return "%s%s" % (first or "Request", (" + %d more" % more) if more > 0 else "")


def total_estimated(req):
    if req.get("total_estimated") is not None:
        return _to_float(req.get("total_estimated"))
    return round(sum(_to_float(i.get("est_total")) for i in req.get("items") or []), 2)


def requester_notes(req):
    """What the requester wrote.  Older production requests kept it in
    ``remarks``, which the final decision overwrites with the approver's."""
    if req.get("notes") is not None:
        return req["notes"]
    return req.get("remarks") or "" if req.get("type") == "production" and approval_stage(req) else ""


def approver_remarks(req):
    """What the final approver wrote, on any type of request."""
    if req.get("type") == "production" and approval_stage(req):
        return ""
    if req.get("checked_by_name") and not req.get("approved_by_name") \
            and req.get("remarks") == req.get("check_remarks"):
        return ""           # rejected at the Admin's check: shown there already
    return req.get("remarks") or ""


def approved_line_total(it):
    """The estimate of the quantity approved; None while nobody decided."""
    if it.get("approved_qty") in (None, ""):
        return None
    if it.get("est_total") and _to_float(it["approved_qty"]) == _to_float(it.get("requested_qty")):
        return _to_float(it["est_total"])       # as asked for: the amount already on the form
    return services.centavos(_to_float(it["approved_qty"]) * _to_float(it.get("est_unit_cost")))


def total_approved(req):
    """The estimate of what the approvers allowed (a rejected line counts for
    nothing); None while the request still waits for its first check."""
    rows = [approved_line_total(i) for i in req.get("items") or []]
    return None if not rows or None in rows else round(sum(rows), 2)


# --- Supplier ledger ---------------------------------------------------------------
# One ledger per supplier in the directory.  An issued PO (approved by the
# Super Admin) is a credit — what is owed the supplier; each payment is a
# debit; a PO cancelled after it was issued is reversed with a debit.  The
# balance is what is still owed.  Nothing is stored twice: the ledger is read
# from the POs and the supplier_payments table.
PAYMENT_KINDS = [ADVANCE_PAYMENT, PARTIAL_PAYMENT, "Full payment"]
PAYMENT_METHODS = ["Cash", "Bank transfer", "Check", "GCash"]


def _supplier_index():
    suppliers = db.read("suppliers")
    by_name = {(s.get("name") or "").strip().lower(): s["id"] for s in suppliers}
    return suppliers, by_name


def _po_supplier_id(po, by_name):
    """The directory supplier of a PO (older POs only carry the name)."""
    return po.get("supplier_id") or by_name.get(
        (po.get("supplier_name") or "").strip().lower())


def issued_orders(supplier_id=None):
    """POs the Super Admin approved — whatever happened to them after."""
    _, by_name = _supplier_index()
    rows = [p for p in db.read("purchase_orders") if p.get("approved_at")]
    if supplier_id is not None:
        rows = [p for p in rows if _po_supplier_id(p, by_name) == supplier_id]
    return rows


def po_paid(po_id):
    return round(sum(_to_float(p.get("amount"))
                     for p in db.query("supplier_payments", po_id=po_id)), 2)


def po_payment_summary(po):
    """Paid, still owed, and how much of the agreed up-front amount is due."""
    paid = po_paid(po["id"])
    issued = bool(po.get("approved_at"))
    owed = 0.0 if po.get("status") == PO_CANCELLED else _to_float(po.get("grand_total"))
    return {"issued": issued, "paid": paid,
            "balance": round(owed - paid, 2),
            "advance": _to_float(po.get("advance_amount")),
            "advance_due": round(max(0.0, _to_float(po.get("advance_amount")) - paid), 2),
            "can_pay": issued and po.get("status") in (PO_APPROVED, PO_DELIVERED)
                       and owed - paid > 0.005}


def ledger_entries(supplier_id):
    """The supplier's ledger, oldest first, with a running balance."""
    entries = []
    for po in issued_orders(supplier_id):
        items = len(po.get("items") or [])
        entries.append({
            "date": po.get("approved_at"), "order": 0, "ref": po.get("po_no"),
            "po_id": po["id"],
            "particulars": "Purchase order issued — %d item(s)%s" % (
                items, ", %s" % po["payment_terms"] if po.get("payment_terms") else ""),
            "debit": 0.0, "credit": _to_float(po.get("grand_total"))})
        if po.get("status") == PO_CANCELLED:
            entries.append({
                "date": po.get("cancelled_at") or po.get("approved_at"), "order": 2,
                "ref": po.get("po_no"), "po_id": po["id"],
                "particulars": "Purchase order cancelled", "cancelled": True,
                "debit": _to_float(po.get("grand_total")), "credit": 0.0})
    po_nos = {p["id"]: p.get("po_no") for p in db.read("purchase_orders")}
    for pay in db.query("supplier_payments", supplier_id=supplier_id):
        bits = [pay.get("kind"), pay.get("method")]
        if pay.get("account_name"):
            bits.append("from %s" % pay["account_name"])
        if pay.get("po_id"):
            bits.append("PO %s" % po_nos.get(pay["po_id"], pay["po_id"]))
        entries.append({
            "date": pay.get("paid_on"), "order": 1,
            "ref": pay.get("reference") or "Payment", "po_id": pay.get("po_id"),
            "particulars": " · ".join(b for b in bits if b)
                           + (" — %s" % pay["notes"] if pay.get("notes") else ""),
            "debit": _to_float(pay.get("amount")), "credit": 0.0,
            "recorded_by": pay.get("recorded_by_name") or "",
            "payment_id": pay["id"], "proof": pay.get("proof") or "",
            "attachments": len(pay.get("attachments") or [])})
    entries.sort(key=lambda e: (e["date"] or "", e["order"]))
    balance = 0.0
    for e in entries:
        balance = round(balance + e["credit"] - e["debit"], 2)
        e["balance"] = balance
    return entries


def ledger_summary():
    """Every supplier in the directory: what was ordered, what of it was
    cancelled, what was paid, and the balance."""
    suppliers, by_name = _supplier_index()
    totals = {s["id"]: {"credit": 0.0, "paid": 0.0, "cancelled": 0.0, "last": ""}
              for s in suppliers}
    for po in db.read("purchase_orders"):
        if not po.get("approved_at"):
            continue
        row = totals.get(_po_supplier_id(po, by_name))
        if row is None:
            continue
        row["credit"] += _to_float(po.get("grand_total"))
        if po.get("status") == PO_CANCELLED:
            row["cancelled"] += _to_float(po.get("grand_total"))
        row["last"] = max(row["last"], po.get("approved_at") or "")
    for pay in db.read("supplier_payments"):
        row = totals.get(pay.get("supplier_id"))
        if row is None:
            continue
        row["paid"] += _to_float(pay.get("amount"))
        row["last"] = max(row["last"], pay.get("paid_on") or "")
    rows = []
    for s in suppliers:
        t = totals[s["id"]]
        rows.append({"id": s["id"], "name": s.get("name") or "",
                     "category": s.get("category") or "",
                     "purchases": round(t["credit"], 2), "payments": round(t["paid"], 2),
                     "cancelled": round(t["cancelled"], 2),
                     "balance": round(t["credit"] - t["cancelled"] - t["paid"], 2),
                     "last": t["last"], "active": bool(t["last"])})
    rows.sort(key=lambda r: (not r["active"], -r["balance"], r["name"].lower()))
    return rows


def payable_orders(supplier_id):
    """Issued POs of this supplier that still have something to pay."""
    rows = []
    for po in issued_orders(supplier_id):
        summary = po_payment_summary(po)
        if summary["can_pay"]:
            rows.append(dict(po, **summary))
    rows.sort(key=lambda p: (p.get("approved_at") or "", p["id"]))
    return rows


MAX_ATTACHMENTS = 10          # per payment


def _read_attachments(files):
    """Uploaded files -> (attachments, error).  Empty file inputs are skipped."""
    out = []
    for f in files or []:
        att, err = uploads.read_attachment(f)
        if err:
            return None, err
        if att:
            out.append(att)
    return out, None


def _store_attachments(payment, attachments, user, label=""):
    """Save attachments onto a payment (after any it already has)."""
    rows = list(payment.get("attachments") or [])
    n = max([a.get("n") or 0 for a in rows] or [0])
    label = " ".join((label or "").split())[:80]
    for att in attachments:
        n += 1
        rows.append({
            "n": n, "kind": att["kind"], "name": att["name"], "label": label,
            "file": uploads.save_attachment("payments", "payment-%d-%d" % (payment["id"], n), att),
            "added_by_name": (user or {}).get("name") or "", "added_at": now_iso()})
    return db.update("supplier_payments", payment["id"], {"attachments": rows})


def add_payment_attachments(payment_id, user, files, label=""):
    """Attach more files to a payment already recorded (e.g. the official
    receipt that came later).  Returns (payment, error)."""
    payment = db.get("supplier_payments", payment_id)
    if not payment:
        return None, "Payment not found."
    attachments, err = _read_attachments(files)
    if err:
        return None, err
    if not attachments:
        return None, "Choose the file(s) to attach."
    if len(payment.get("attachments") or []) + len(attachments) > MAX_ATTACHMENTS:
        return None, "A payment can have up to %d attachments." % MAX_ATTACHMENTS
    return _store_attachments(payment, attachments, user, label), None


@db.atomic
def record_payment(supplier_id, user, form, proof=None, attachments=None):
    """Record a payment to a supplier.  Returns (payment, error).

    form: {po_id (optional), amount, paid_on, kind, method, reference, notes,
    account_id, attachments_label}; ``proof``: an optional uploaded picture of
    the receipt; ``attachments``: more uploaded files — pictures or PDFs
    (official receipt, invoice, deposit slip, check …).  A payment against a
    PO can't be more than what is still owed on it.  Once Finance has set up
    its accounts, the account it was paid from is needed."""
    supplier = db.get("suppliers", supplier_id)
    if not supplier:
        return None, "Supplier not found."
    amount = round(_to_float(form.get("amount")), 2)
    if amount <= 0:
        return None, "Enter the amount paid."
    paid_on, problem = services.check_day(form.get("paid_on") or today_iso(), "the payment date",
                                          past=True)
    problem = problem or services.too_large(amount)
    if problem:
        return None, problem
    kind = form.get("kind") if form.get("kind") in PAYMENT_KINDS else PAYMENT_KINDS[-1]
    method = form.get("method") if form.get("method") in PAYMENT_METHODS else PAYMENT_METHODS[0]
    po_id = None
    if form.get("po_id"):
        try:
            po_id = int(form.get("po_id"))
        except (TypeError, ValueError):
            po_id = None
        po = next((p for p in payable_orders(supplier["id"]) if p["id"] == po_id), None)
        if not po:
            return None, "That purchase order has nothing left to pay."
        if amount > po["balance"] + 0.005:
            return None, ("PO %s only has %s left to pay."
                          % (po["po_no"], services.fmt_peso(po["balance"])))
        # Whether it pays the PO in full is a matter of the amount.
        if kind == "Full payment" and amount < po["balance"] - 0.005:
            kind = PARTIAL_PAYMENT
    account = None
    if form.get("account_id"):
        try:
            account = db.get("money_accounts", int(form.get("account_id")))
        except (TypeError, ValueError):
            account = None
        if not account or not account.get("active", True):
            return None, "Choose the account it was paid from."
    elif any(a.get("active", True) for a in db.read("money_accounts")):
        return None, "Choose the account it was paid from."
    if account and paid_on < (account.get("opening_date") or ""):
        return None, ("%s was opened here on %s: a payment from it can't be dated before that."
                      % (account.get("name"), services.fmt_date(account["opening_date"])))
    picture, err = uploads.read_picture(proof)
    if err:
        return None, "Proof of payment: " + err
    extra, err = _read_attachments(attachments)
    if err:
        return None, "Attachments: " + err
    if len(extra) > MAX_ATTACHMENTS:
        return None, "A payment can have up to %d attachments." % MAX_ATTACHMENTS
    payment = db.insert("supplier_payments", {
        "supplier_id": supplier["id"], "supplier_name": supplier.get("name") or "",
        "po_id": po_id, "amount": amount, "paid_on": paid_on, "kind": kind,
        "method": method, "reference": (form.get("reference") or "").strip(),
        "notes": (form.get("notes") or "").strip(),
        "recorded_by": user["id"], "recorded_by_name": user.get("name") or "",
        "created_at": now_iso(), "proof": "", "attachments": [],
        "account_id": account["id"] if account else None,
        "account_name": account.get("name") if account else ""})
    if picture:
        payment = db.update("supplier_payments", payment["id"], {
            "proof": uploads.save_picture("payments", "payment-%d" % payment["id"], picture)})
    if extra:
        payment = _store_attachments(payment, extra, user, form.get("attachments_label"))
    return payment, None
