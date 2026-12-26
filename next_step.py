"""What's next: who does what now, shown at the top of every page.

A record's page (a delivery, a box, a honey container, a batch, a purchase
request or order, a packing request or run, …) computes it here from the
record's current status; every other page has a fixed text in
``page_notes.NOTES``.

Each function returns {"text", "link", "label", "roles", "module"}:
``roles`` are the ones named in the text, who may do the step in ``module``
(the smoke test compares them with ``security.PERMISSIONS``); ``link`` is
empty when the reader may not open the page, or is on it already.
"""
from urllib.parse import urlsplit

from flask import request, url_for

import db
import notifications
import packing_service as packing
import page_notes
import production_service as ps
import purchasing_service as pur
import services
from security import ROLE_LABELS
from services import fmt_date, fmt_peso, fmt_qty

DONE = "Nothing more to do"


def _step(user, text, roles=(), module="", to="", label="", who="", **args):
    """``{who}`` / ``{Who}`` in the text become the names of the roles."""
    names = who or " or ".join("the " + ROLE_LABELS[r] for r in roles)
    text = text.replace("{who}", names).replace("{Who}", names[:1].upper() + names[1:])
    link = url_for(to, **args) if to else ""
    if link and (urlsplit(link).path == request.path or not notifications.may_open(user, link)):
        link = ""
    return {"text": text, "roles": tuple(roles), "module": module, "link": link,
            "label": label or "Open"}


def for_page(endpoint, user):
    """The fixed text of a page, with its link when the reader may open it."""
    note = page_notes.for_endpoint(endpoint)
    if not user or not note or not note.get("next"):
        return None
    to = note.get("next_to") or ""
    return _step(user, note["next"], to=to,
                 label="Open " + page_notes.NOTES[to]["title"].split(" — ")[0] if to else "")


def _some(n, one, many=""):
    return "%d %s" % (n, one if n == 1 else many or one + "s")


# --- Receiving and inspection --------------------------------------------------
CHECKERS = ("production_head", "receiving_head")        # they inspect boxes and honey


def delivery(batch, boxes, honey, user):
    """A delivery with its boxes (receiving_box_rows) and honey containers."""
    waiting = [b for b in boxes if b["status"] == services.BOX_AWAITING]
    unchecked = [c for c in honey if c.get("status") not in services.QC_RESULTS]
    reports = [b for b in boxes if b["ncr_id"] and b["ncr_status"] != services.NCR_CLOSED]
    if batch.get("status") == services.RECEIVING_CLOSED:
        if reports:
            return _step(user, "The receipt is closed, with %s still open. {Who} finishes %s." % (
                _some(len(reports), "hold / rejection report"), "it" if len(reports) == 1 else "them"),
                CHECKERS, "inspection", "receiving.ncr_list", "Open the reports")
        joined = honey or any(b["status"] == services.BOX_ACCEPTED for b in boxes)
        return _step(user, DONE + (": what was accepted is in stock, ready to use." if joined
                                   else ": nothing from this delivery joined the stock."))
    if waiting or unchecked:
        todo = ["inspects the %s still waiting" % _some(len(waiting), "box", "boxes")] if waiting else []
        if unchecked:
            todo.append("checks the moisture and appearance of %s" % _some(len(unchecked), "honey container"))
        to, args = (("receiving.inspect", {"box_id": waiting[0]["id"]}) if waiting
                    else ("honey.qc", {"container_id": unchecked[0]["id"]}))
        return _step(user, "{Who} %s. After that the Receiving Team Head closes the receipt." % " and ".join(todo),
                     CHECKERS, "inspection" if waiting else "honey", to, "Start checking", **args)
    if not boxes and not honey:
        return _step(user, "Nothing is recorded in this delivery yet. {Who} adds the first box.",
                     ("receiving_head",), "receiving", "receiving.add_boxes", "Add a box", batch_id=batch["id"])
    if not services.has_delivery_document(batch):
        return _step(user, "Everything is checked. {Who} attaches the DR, OR or AR, then closes the receipt.",
                     ("receiving_head",), "receiving")
    return _step(user, "Everything is checked. {Who} prints the status labels, stores the accepted boxes, keeps "
                 "the others apart, and closes the receipt.", ("receiving_head",), "receiving",
                 "receiving.close", "Close the receipt", batch_id=batch["id"])


def hold_report(ncr, box_status, user):
    """A hold / rejection report: containment, decision, closing."""
    args = dict(to="receiving.ncr", label="Open the report", ncr_id=ncr["id"])
    held = box_status == services.BOX_HOLD
    if ncr.get("status") == services.NCR_CLOSED:
        return _step(user, DONE + ": the report is closed.")
    if ncr.get("status") == services.NCR_DISPOSITIONED:
        if box_status == services.BOX_ACCEPTED:
            return _step(user, "It was released, and the usable quantity is in stock. {Who} closes the report.",
                         ("receiving_head",), "receiving", **args)
        return _step(user, "It was decided: %s. {Who} carries that out, then closes the report."
                     % (services.NC_DISPOSITION_LABELS.get(ncr.get("disposition")) or "rejected").lower(),
                     ("receiving_head",), "receiving", **args)
    if not ncr.get("contained_at"):
        return _step(user, "The box is %s. {Who} tags it, keeps it apart and records that on its report. "
                     "Then the Production Team Head (QA) decides." % ("on hold" if held else "rejected"),
                     ("receiving_head",), "receiving", **args)
    return _step(user, "The box is kept apart. {Who} (QA) decides on the report: %s." % (
        "release it, accept it with conditions, or reject it" if held and services._to_float(
            (db.get("receiving_boxes", ncr.get("box_id")) or {}).get("good_qty"), 1.0) > 0
        else "return, replace, credit or dispose"), ("production_head",), "inspection", **args)


def box(row, user, first=None):
    """A box (receiving_box_rows); ``first``: the box to use before it."""
    ncr = db.get("nonconformance_reports", row["ncr_id"]) if row.get("ncr_id") else None
    if row["status"] == services.BOX_AWAITING:
        return _step(user, "{Who} %s, then accepts it, puts it on hold or rejects it." % (
            "counts and checks this box" if row["lane"] == services.LANE_SUPPLIES
            else "cleans, counts and inspects this box"), CHECKERS, "inspection",
            "receiving.inspect", "Inspect this box", box_id=row["id"])
    if row["status"] != services.BOX_ACCEPTED or (ncr and ncr.get("status") == services.NCR_DISPOSITIONED):
        if ncr:
            return hold_report(ncr, row["status"], user)
        return _step(user, "It is kept apart. {Who} opens its hold / rejection report.", CHECKERS, "inspection",
                     "receiving.box_ncr", "Open the report", box_id=row["id"])
    if row["stage"] == "Consumed":
        return _step(user, DONE + ": this box is used up.")
    if row["stage"] == "Production Area":
        return _step(user, "It is in use. {Who} marks it Consumed when it is empty.", CHECKERS, "inspection")
    if first:
        return _step(user, "Use %s first. When that one is gone, {who} moves this box to the Production Area."
                     % first["box_code"], CHECKERS, "inspection", "receiving.box",
                     "Open %s" % first["box_code"], box_id=first["id"])
    return _step(user, "It is in stock. {Who} moves it to the Production Area when it is needed.",
                 CHECKERS, "inspection")


def honey(c, held, user):
    """A honey container (honey._row); ``held``: the batches it is reserved for."""
    head = ("production_head",)
    if c["status"] not in services.QC_RESULTS:
        return _step(user, "{Who} checks the moisture and appearance: PASS or FAILED.", CHECKERS, "honey",
                     "honey.qc", "Check this container", container_id=c["id"])
    if c["available_kg"] > 0:
        if c["status"] == "Pass":
            return _step(user, "{Who} starts a batch with the %s still free." % fmt_qty(c["available_kg"], "kg"),
                         head, "production", "production.start", "Start a batch", container=c["id"])
        # A batch takes it from the stock: written down here too, it would be gone when the batch is finished.
        return _step(user, "It failed the check, so the %s left is kept for the concentrates and infused products. {Who} "
                     "starts a batch of one and picks Honey for processing. Use the form below only for honey used "
                     "outside a batch, lost or spilled." % fmt_qty(c["available_kg"], "kg"),
                     head, "production", "production.start", "Start a batch")
    if held:
        return _step(user, "All that is left is reserved for %s. {Who} finishes that batch, or cancels it to "
                     "free the honey." % ", ".join(h["batch_no"] or "a batch" for h in held),
                     head, "production", "production.batch", "Open the batch", batch_id=held[0]["id"])
    return _step(user, DONE + ": all of this honey is used.")


# --- Production ----------------------------------------------------------------
def batch(rec, shortages, user):
    head = ("production_head",)
    stage, me = ps.stage(rec), {"batch_id": rec["id"]}
    if rec.get("status") == ps.CANCELLED:
        return _step(user, "It was cancelled. {Who} starts a new batch if the goods are still needed.", head, "production", "production.start", "Start a batch")
    if stage == "dispensing":
        return _step(user, "{Who} weighs each ingredient and signs off the dispensing with whoever checked it.",
                     head, "production", "production.dispensing", "Sign off dispensing", **me)
    if stage == "procedure":
        return _step(user, "Step %d of %d: {who} does it and signs it with whoever checked it. The yield and the QA's "
                     "decision come after the last step." % (ps.current_step_index(rec) + 1, len(rec["steps"])),
                     head, "production")
    if stage == "finish":
        if shortages:
            return _step(user, "Stock is short of %s. %s {Who} then finishes the batch." % (
                             ", ".join(s["name"] for s in shortages), ps.shortage_advice(shortages)),
                         head, "production", "production.finish", "Finish the batch", **me)
        return _step(user, "All steps are signed. {Who} records the pieces made, what was really used and the "
                     "QA's decision.", head, "production", "production.finish", "Finish the batch", **me)
    if rec.get("disposition") == ps.DISAPPROVED:
        return _step(user, "It was disapproved: the ingredients are used up and nothing joined the stock. {Who} "
                     "starts a new batch if the goods are still needed.", head, "production",
                     "production.start", "Start a batch")
    if not any(services._to_float(o.get("actual_qty")) > 0 for o in ps.outputs_of(rec)):
        return _step(user, "It was approved with no pieces made, so nothing joined the stock. {Who} starts a new "
                     "batch if the goods are still needed.", head, "production", "production.start", "Start a batch")
    return _step(user, "The finished goods are in stock. The packing team asks for them on a packing request, and "
                 "{who} releases them.", head, "packing_requests", "packing_requests.index", "Packing Requests")


# --- Purchasing ----------------------------------------------------------------
PO_ORDER = (pur.PO_PREPARED, pur.PO_FOR_FINAL, pur.PO_APPROVED)


def purchase_request(req, orders, user):
    """``orders``: the purchase orders made from the request."""
    stage = pur.approval_stage(req)
    if stage:
        return _step(user, "{Who} checks it first, then the Super Admin gives the final approval."
                     if stage == "initial" else "%s{Who} gives the final approval, changes quantities or rejects it. "
                     "The requester is told." % ("Checked by %s. " % req["checked_by_name"]
                                                 if req.get("checked_by_name") else ""),
                     (pur.STAGE_ROLE[stage],), "approvals",
                     "approvals.decide" if pur.can_approve(user, req) else "", "Review it", request_id=req["id"])
    if req.get("status") == "Rejected":
        return _step(user, "It was rejected. If it is still needed, the requester sends a new request with what "
                     "the approver asked to change.", (), "", "requests.new", "New request")
    left = pur.orderable_items(req)
    if left:
        return _step(user, "It is approved. {Who} puts the %s not yet ordered on a purchase order."
                     % _some(len(left), "item"), ("admin",), "po_prepare",
                     "purchasing.new", "Prepare the purchase order", request_id=req["id"])
    live = sorted((p for p in orders if p.get("status") in PO_ORDER),
                  key=lambda p: (PO_ORDER.index(p["status"]), p["id"]))
    if live:
        step = purchase_order(live[0], user)
        more = len(live) - 1
        return dict(_step(user, "PO %s%s: %s" % (live[0]["po_no"], " (and %s)" % _some(more, "more order", "more orders")
                                                 if more else "", step["text"]),
                          (), "", "purchasing.detail", "Open the order", po_id=live[0]["id"]),
                    roles=step["roles"], module=step["module"])
    short = [p for p in orders if p.get("status") == pur.PO_DELIVERED
             and any(l["received"] < services._to_float(l.get("qty")) - 0.0005 for l in pur.lines_to_receive(p))]
    if short:
        return _step(user, "%s closed with some of what was ordered not received. If it is still needed, the "
                     "requester sends a new request." % (
                         "PO %s was" % short[0]["po_no"] if len(short) == 1 else
                         "%s were" % " and ".join("PO " + p["po_no"] for p in short)),
                     (), "", "requests.new", "New request")
    return _step(user, DONE + ": what was ordered for it has been received.")


def purchase_order(po, user):
    stage, pay = pur.approval_stage(po), pur.po_payment_summary(po)
    if stage:
        supplier = db.get("suppliers", po["supplier_id"]) if po.get("supplier_id") else None
        if po.get("supplier_id") and not services.supplier_approved(supplier):
            return _step(user, "%s is not on the Approved Supplier List. {Who} approves the supplier first; only then "
                         "can this order be approved." % po.get("supplier_name"), ("admin", "super_admin"),
                         "suppliers", "suppliers.detail" if supplier else "", "Open the supplier",
                         supplier_id=po["supplier_id"])
        if stage == "initial":
            return _step(user, "{Who} checks the order, then the Super Admin gives the final approval.",
                         ("admin",), "purchasing")
        return _step(user, "%s{Who} gives the final approval, which issues the order to the supplier." % (
            "Checked by %s. " % po["checked_by_name"] if po.get("checked_by_name") else ""),
            ("super_admin",), "purchasing")
    if po.get("status") == pur.PO_CANCELLED:
        paid = " %s was already paid: it stays on the supplier's ledger." % fmt_peso(pay["paid"]) if pay["paid"] > 0 else ""
        req = db.get("purchase_requests", po.get("purchase_request_id")) or {}
        if pur.orderable_items(req):
            return _step(user, "It was cancelled. {Who} can put its items on a new purchase order." + paid,
                         ("admin",), "po_prepare", "purchasing.new", "Prepare a new order", request_id=req["id"])
        return _step(user, DONE + ": the order was cancelled." + paid)
    if po.get("status") == pur.PO_DELIVERED:
        if pay["can_pay"]:
            return _step(user, "The delivery is finished. {Who} pays the %s still owed." % fmt_peso(pay["balance"]),
                         ("finance_admin",), "ledger", "finance.due", "Payments Due")
        return _step(user, DONE + ": the order is delivered%s." % (" and paid" if pay["issued"] else ""))
    lines = pur.lines_to_receive(po)
    coming, arrived = [l for l in lines if l["remaining"] > 0], any(l["boxes"] for l in lines)
    if any(l["pending"] for l in lines):
        found = next((b for b in db.query("receiving_boxes", po_id=po["id"])
                      if services.box_status(b) in (services.BOX_AWAITING, services.BOX_HOLD)), None)
        container = None if found else next((c for c in db.query("honey_containers", po_id=po["id"])
                                             if c.get("status") not in services.QC_RESULTS), None)
        to = (dict(to="receiving.box", label="Open the box", box_id=found["id"]) if found else
              dict(to="honey.container", label="Open the container", container_id=container["id"]) if container else {})
        return _step(user, "Goods from this order wait for their inspection, or for the decision on a held box. "
                     "{Who} does that.%s" % (" The rest is still to come." if coming else ""),
                     CHECKERS, "inspection", **to)
    if not coming:
        return _step(user, "Everything has arrived. {Who} closes the order as delivered.", ("admin",), "po_prepare")
    receive = dict(to="receiving.new", label="Receive the delivery", po=po["id"])
    if arrived:
        return _step(user, "Not everything was received and accepted yet. {Who} receives the rest, or the Admin "
                     "closes the order if nothing more is coming.", ("receiving_head",), "receiving", **receive)
    if po.get("payment_terms") == pur.CASH_BEFORE and pay["can_pay"]:
        # Nothing is delivered until it is paid.
        return _step(user, "{Who} pays %s first: the supplier delivers after it is paid. The Receiving Team Head then "
                     "receives the delivery." % fmt_peso(pay["balance"]), ("finance_admin",), "ledger",
                     "finance.due", "Payments Due")
    first = "The Finance Admin pays %s up front. " % fmt_peso(pay["advance_due"]) if pay["advance_due"] > 0.005 else ""
    return _step(user, "%s{Who} receives the delivery%s." % (
        first, ", expected %s" % fmt_date(po["expected_delivery"]) if po.get("expected_delivery") else ""),
        ("receiving_head",), "receiving", **receive)


# --- Packing -------------------------------------------------------------------
PACKERS = ("packing_head", "packing_member")
TEAM = "the packing team"


def packing_request(req, progress, runs, user):
    """``progress``: packing.progress(req); ``runs``: its packing runs."""
    status, left = req["status"], progress["not_packed"]
    late = " It is overdue." if progress["overdue"] else ""
    head = ("production_head",)
    pack = dict(roles=PACKERS, module="packing", to="packing.new", label="Record packing", who=TEAM, request=req["id"])
    again = dict(roles=PACKERS, module="packing_requests", to="packing_requests.new", label="New request", who=TEAM)
    # Its orders are counted here already: a request for the rest has none.
    rest = dict(again, label="Ask for the rest", rest=req["id"])
    if status == packing.WAITING:
        return _step(user, "{Who} releases the stock, all of it or part with a remark, or rejects the request."
                     + late, head, "packing_requests")
    if status == packing.REJECTED:
        return _step(user, "It was rejected. {Who} reads the reason and, if the stock is still needed, sends a new "
                     "request.", **again)
    if status == packing.CANCELLED:
        return _step(user, "It was cancelled, so nothing will be released. {Who} sends a new request if more orders "
                     "come in.", **again)
    can = packing.can_pack_now(req, progress) if left else 0
    if status == packing.PARTLY:
        if left and can <= 0:
            return _step(user, "The packing team holds none of the %s still to pack. {Who} releases the rest, or "
                         "closes the request.%s" % (fmt_qty(left), late), head, "packing_requests")
        if left:
            return _step(user, "{Who} packs with what was released (%s still to pack). The Production Team Head "
                         "releases the rest, or closes the request.%s" % (fmt_qty(left), late), **pack)
        return _step(user, "Every order is packed. {Who} releases the rest, or closes the request if it is not "
                     "needed.", head, "packing_requests")
    asked = packing.rest_asked(req) if left > can else []
    if asked:
        text = packing.rest_asked_text(req)
        if can > 0:
            return _step(user, "{Who} packs the %s it holds and records it. %s%s" % (fmt_qty(can), text, late), **pack)
        return _step(user, text + late, head, "packing_requests", "packing_requests.detail",
                     "Open %s" % asked[0]["request_no"], request_id=asked[0]["id"])
    if left and can <= 0:
        return _step(user, "Nothing more is released here, and the packing team holds none of the %s still to pack. "
                     "{Who} uses Ask for the rest (don't enter the same orders again) and links the packing to this "
                     "request, or corrects this one if fewer are ordered now.%s"
                     % (fmt_qty(left), late), **rest)
    if left > can:
        return _step(user, "{Who} packs the %s it holds and records it. For the other %s still to pack it uses Ask "
                     "for the rest below, or corrects this one if fewer are ordered now.%s"
                     % (fmt_qty(can), fmt_qty(left - can), late), **pack)
    if left:
        return _step(user, "{Who} packs the %s still to pack and records it.%s" % (fmt_qty(left), late), **pack)
    waiting = [r for r in runs if r.get("status") == "Packed"]
    if waiting:
        return _step(user, "Every order is packed. {Who} sends out the %s still waiting."
                     % _some(len(waiting), "packed run"), PACKERS, "packing", "packing.index", "Packing & Dispatch",
                     who=TEAM)
    if not progress["ordered"]:
        return _step(user, "{Who} has the stock and uses it when recording packing. What is left over is returned "
                     "on Packing Stock.", PACKERS, "packing_requests", "packing_requests.stock", "Packing Stock",
                     who=TEAM, team=req["team_id"])
    return _step(user, DONE + ": every order is packed. {Who} returns unused goods on Packing Stock.", PACKERS,
                 "packing_requests", "packing_requests.stock", "Packing Stock", who=TEAM, team=req["team_id"])


def packing_run(run, asked, user):
    """``asked``: the packing request the run is linked to, or None."""
    status = services.packing_status(run)
    if status == "In Progress":
        return _step(user, "{Who} confirms that it is packed. That takes the items out of stock.",
                     PACKERS, "packing", who=TEAM)
    if status == "Packed":
        return _step(user, "{Who} sends it out: disbursed to the customer, or handed to the courier.", PACKERS,
                     "packing", "packing.dispatch", "Send it out", who=TEAM, run_id=run["id"])
    if status == "Cancelled" and run.get("sales_order_id"):
        # The order took its pieces out of stock when it was confirmed.
        order = db.get("sales_orders", run["sales_order_id"]) or {}
        left = packing.order_to_pack(order)[0] if order.get("status") == "Confirmed" else 0
        if left > 0:
            return _step(user, "It was cancelled. Its pieces are still set aside for SO-%d. {Who} packs them again: "
                         "%s still to pack." % (order["id"], fmt_qty(left)), PACKERS, "packing", "packing.new",
                         "Record packing", who=TEAM, order=order["id"], channel=run.get("channel"))
        return _step(user, DONE + ": it was cancelled, and SO-%s has nothing more to pack." % run["sales_order_id"])
    if status == "Cancelled":
        progress = packing.progress(asked) if asked and asked.get("status") in packing.COUNTED else None
        left = progress["not_packed"] if progress else 0
        if left and packing.can_pack_now(asked, progress) <= 0:
            return _step(user, "It was cancelled. %s still has %s to pack, and the team holds none of it now: the "
                         "request says what to do." % (asked["request_no"], fmt_qty(left)), (), "",
                         "packing_requests.detail", "Open the request", request_id=asked["id"])
        if left:
            return _step(user, "It was cancelled. {Who} packs the orders of %s again: %s still to pack."
                         % (asked["request_no"], fmt_qty(left)), PACKERS, "packing", "packing.new",
                         "Record packing", who=TEAM, request=asked["id"])
        return _step(user, "It was cancelled and its good pieces went back. {Who} records a new run if the orders "
                     "still go out.", PACKERS, "packing", "packing.new", "Record packing", who=TEAM)
    order = db.get("sales_orders", run["sales_order_id"]) if run.get("sales_order_id") else None
    if order and order.get("status") == "Confirmed":
        return _step(user, "The parcels are out. {Who} updates the delivery of sales order SO-%d." % order["id"],
                     ("customer_service_admin",), "orders", "orders.detail", "Open the order", id=order["id"])
    return _step(user, DONE + ": the parcels are %s." % (
        "with the courier" if status == services.DISPATCH_COURIER else "with the person who received them"))


# --- Sales orders ----------------------------------------------------------------
def sales_order(order, deliveries, balance, user):
    desk, status = ("customer_service_admin",), order.get("status")
    owed = "%s is still to be paid." % fmt_peso(balance) if balance > 0.005 else ""
    if status == "Pending":
        return _step(user, "{Who} confirms the order, which takes its products out of stock.", desk, "orders")
    if status == "Confirmed":
        on_way = [d for d in deliveries if d.get("status") not in ("Delivered", "Returned", "Cancelled")]
        left, packed = packing.order_to_pack(order)
        if packed and left > 0:
            # Partly packed: the order stays open until the rest is out too.
            rest = "The packing team still has %s %s of this order to pack. " % (
                fmt_qty(left), "piece" if left == 1 else "pieces")
            if on_way:
                return _step(user, rest + "{Who} marks what was sent as Delivered; the rest goes with another "
                             "delivery. " + owed, desk, "deliveries", "deliveries.index", "Deliveries")
            return _step(user, rest + "{Who} schedules the delivery, all at once or in two. " + owed, desk, "orders")
        if left <= 0 and not packing.order_total(order, "waiting") and not packing.order_total(order, "sent"):
            return _step(user, "Everything on it was returned: there is nothing to pack or send. " + owed, desk, "orders")
        if on_way:
            return _step(user, "{Who} marks the delivery as Delivered once the customer has it. " + owed, desk,
                         "deliveries", "deliveries.index", "Deliveries")
        on_road = packing.order_total(order, "on_way")
        if on_road > 0 and deliveries:
            return _step(user, "%s of its pieces were sent and have not arrived. {Who} schedules a new delivery, or "
                         "records the return if they came back. " % fmt_qty(on_road) + owed, desk, "orders")
        return _step(user, ("{Who} schedules the delivery. " if packed else
                            "The packing team packs it, and {who} schedules the delivery. ") + owed, desk, "orders")
    if owed and status == "Delivered":
        return _step(user, "It is delivered. {Who} records the payment: " + owed, desk, "orders")
    return _step(user, DONE + ": the order is %s." % (status or "finished").lower())
