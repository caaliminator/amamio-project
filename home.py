"""The home screen: "What would you like to do?"

Each role sees only the few things it does, as big task cards (with a count
when something is waiting), then a short "Waiting for you" list.  Admins also
get a handful of headline figures.  Nothing here moves data; it only reads.
"""
import re
from datetime import date, timedelta

from flask import url_for

import additions_service as adds
import assets_service
import db
import facility_service
import finance_service
import packing_service
import platform_service as ps
import prices_service
import purchasing_service as pur
import services
from security import can, is_admin, normalize_role


def _task(title, sub, icon, endpoint, count=0, primary=False, **args):
    return {"title": title, "sub": sub, "icon": icon,
            "url": url_for(endpoint, **args), "count": count,
            "primary": primary}


def _lane_counts():
    rows = services.receiving_box_rows(status=(services.BOX_AWAITING, services.BOX_HOLD))
    out = {}
    for lane in services.INSPECTION_LANES:
        out["waiting_" + lane] = sum(1 for r in rows if r["lane"] == lane)
    return out


def _counts(user):
    boxes = db.read("receiving_boxes")
    runs = packing_service.visible_runs(user)
    asked = db.read("packing_requests")
    honey = services.honey_summary()
    batches = db.read("batch_records")
    month = services.this_month()
    return {
        "awaiting": sum(1 for b in boxes
                        if services.box_status(b) == services.BOX_AWAITING),
        "held": sum(1 for b in boxes if services.box_status(b) == services.BOX_HOLD),
        # Per inspection lane: raw materials / packaging & supplies.
        **_lane_counts(),
        "open_deliveries": sum(1 for b in db.read("receiving_batches")
                               if b.get("status") in (services.RECEIVING_OPEN,
                                                      services.RECEIVING_FOR_CLOSING)),
        "for_closing": sum(1 for b in db.read("receiving_batches")
                           if b.get("status") == services.RECEIVING_FOR_CLOSING),
        "ncr_open": len(services.ncr_rows("open")),
        "honey_pending": honey["pending"],
        "honey_to_allocate": honey["to_allocate"],
        "packing_open": sum(1 for r in runs if r.get("status") == "In Progress"),
        "packing_requests": sum(1 for r in asked if r.get("status") in packing_service.STILL_OPEN),
        "orders_to_pack": len(packing_service.to_pack(user)) if can(user, "packing") else 0,
        "packers_loose": sum(1 for u in packing_service.packers() if not packing_service.user_team(u)),
        "packed_waiting": sum(1 for r in runs if r.get("status") == "Packed"),
        "batches_open": sum(1 for b in batches if b.get("status") == "In Progress"),
        # Requests and POs at either approval stage; context() narrows this
        # to the stage the signed-in user approves.
        "approvals": sum(1 for r in db.read("purchase_requests")
                         if pur.approval_stage(r)),
        # Decided on the Stock Release page, not on Approvals.
        "releases": sum(1 for r in db.read("sales_requests")
                        if r.get("status") == "Pending Approval"),
        "awaiting_po": len(pur.requests_awaiting_po()),
        "expected_pos": len(pur.open_pos_for_receiving()),
        "low_stock": len(services.low_stock_materials()),
        "maintenance_due": len(assets_service.maintenance_due()),
        "assets_out": len(assets_service.assets_out()),
        "pest_missing": not any(r.get("period") == month
                                for r in db.read("pest_control_records")),
        "sanitation_open": facility_service.open_sanitation_count(),
        "sanitation_today": facility_service.facility_overview()["sanitation_today"],
        "payments_due": sum(1 for r in finance_service.payments_due() if r["due_now"])
        if can(user, "ledger") else 0,
        "orders_pending": sum(1 for o in db.read("sales_orders") if o.get("status") == "Pending"),
        "deliveries_open": sum(1 for d in db.read("deliveries")
                               if d.get("status") in ("Scheduled", "In Transit")),
    }


def tasks_for(user, c):
    """The task cards for one user, most important first."""
    role = normalize_role(user.get("role"))
    t = []
    if role == "receiving_head":
        t += [
            _task("Receive a delivery", "Record what arrived and print a QR label for each box",
                  "receiving", "receiving.new", primary=True),
            _task("Log honey containers", "Weigh, label and send for moisture check",
                  "honey", "honey.new"),
            _task("Open deliveries", "Boxes waiting for inspection, or receipts to close",
                  "receiving", "receiving.index", count=c["open_deliveries"]),
            _task("Hold & rejection reports", "Tag, segregate and follow up nonconforming material",
                  "shield", "receiving.ncr_list", count=c["ncr_open"]),
            _task("Supplies in / out", "Packaging, cleaning and office supplies",
                  "swap", "supplies.index"),
            _task("Scan a QR code", "See what a box or container is and where it is",
                  "qr", "qr.scan"),
        ]
    elif role == "production_head":
        t += [
            _task("Raw material inspection", "Clean, count and check ginger, lemon, cacao…",
                  "inspect", "receiving.inspection", count=c["waiting_raw"],
                  primary=bool(c["waiting_raw"])),
            _task("Packaging & supplies check", "Jars, bottles, labels, cleaning and office supplies",
                  "clipboard", "receiving.inspection_supplies", count=c["waiting_supplies"],
                  primary=bool(c["waiting_supplies"])),
            _task("Honey inspection", "Moisture & appearance — PASS or FAILED",
                  "honey", "honey.index", count=c["honey_pending"]),
            _task("Start a batch record", "Dispensing, procedure, yield and QA",
                  "production", "production.index", count=c["batches_open"],
                  primary=not c["awaiting"]),
            _task("Release packing stock", "What the packing teams asked for",
                  "release", "packing_requests.index", count=c["packing_requests"]),
            _task("Daily production report", "IN, OUT and balance per product this month",
                  "reports", "production.daily_report"),
            _task("Cleaning & sanitation", "Pre- and post-production check of each area",
                  "sparkle", "facility.sanitation"),
            _task("Scan a QR code", "Open any box, container or packing run",
                  "qr", "qr.scan"),
        ]
    elif role in ("packing_head", "packing_member"):
        t += [
            _task("Record packing", "What was packed, for which platform, and who helped",
                  "packing", "packing.new", primary=True),
            _task("Ask for stock", "What the orders need, released by Production",
                  "release", "packing_requests.new"),
            _task("Packing stock", "What your team holds, and returning what is unused",
                  "box", "packing_requests.stock"),
            _task("Send out packed parcels", "Disburse, or hand to the courier",
                  "truck", "packing.index", count=c["packed_waiting"]),
            _task("Scan a QR code", "Open a packing run from its label", "qr", "qr.scan"),
        ]
        if can(user, "packing_monitor"):
            t.insert(4, _task("Packing monitor", "Packed, not yet packed, and who packed the most",
                              "chart", "packing_monitor.index", count=c["orders_to_pack"]))
    elif role == "assets_head":
        t += [
            _task("Record equipment IN / OUT", "Borrowed, sent for repair, returned",
                  "tools", "assets.index", count=c["assets_out"], primary=True),
            _task("Supplies in / out", "Cleaning, packaging and office supplies",
                  "swap", "supplies.index", count=c["low_stock"]),
            _task("Maintenance due", "Log service on equipment",
                  "assets", "assets.index", count=c["maintenance_due"]),
            _task("Cleaning & sanitation", "Pre- and post-production check of each area",
                  "sparkle", "facility.sanitation", count=c["sanitation_open"]),
            _task("Pest control", "Monthly inspection of every area",
                  "shield", "facility.pest", count=1 if c["pest_missing"] else 0),
        ]
    elif role == "customer_service_admin":
        t += [
            _task("Sales orders", "Confirm, take payment, schedule delivery",
                  "orders", "orders.index",
                  count=c["orders_pending"],
                  primary=True),
            _task("New sales order", "A customer's order: products, price, discount",
                  "plus", "orders.new"),
            _task("Deliveries", "Scheduled, in transit and delivered",
                  "deliveries", "deliveries.index",
                  count=c["deliveries_open"]),
            _task("Customers", "VIP and walk-in customers and their orders",
                  "customers", "customers.index"),
        ]
    elif role == "sales_marketing_admin":
        t += [
            _task("Upload sales file", "Shopee, TikTok, Lazada, Shopify exports",
                  "upload", "platforms.upload", primary=True),
            _task("Sales reports", "Weekly, monthly and yearly sales per platform",
                  "chart", "platforms.index"),
            _task("Stock release", "Ask for finished goods to be released",
                  "release", "sales.index",
                  count=sum(1 for r in db.read("sales_requests")
                            if r.get("requestor_id") == user["id"]
                            and r.get("status") == "Pending Approval")),
        ]
    elif role == "finance_admin":
        t += [
            _task("Payments due", "Up-front payments and delivered POs to pay",
                  "calendar", "finance.due", count=c["payments_due"],
                  primary=True),
            _task("Supplier ledger", "Purchases, payments and balance per supplier",
                  "ledger", "ledger.index"),
            _task("Cash & bank accounts", "Balances and statements (view only)",
                  "wallet", "finance.accounts"),
            _task("Batch cost & income", "What each batch cost and could earn",
                  "reports", "costing.index"),
            _task("Expenses", "What was spent, by week, month or year",
                  "wallet", "expenses.index"),
            _task("Material prices", "What each material costs now and before",
                  "chart", "material_prices.index", count=len(prices_service.needed())),
            _task("Purchase orders", "Issued POs and their payment terms",
                  "orders", "purchasing.index"),
        ]
    else:   # admins
        t += [
            _task("Approvals", "Purchase requests, POs and new records waiting for you",
                  "approvals", "approvals.index", count=c["approvals"],
                  primary=bool(c["approvals"])),
        ] + ([
            _task("Stock releases to approve", "Finished goods the sales team asked for",
                  "release", "sales.index", count=c["releases"], primary=True),
        ] if c["releases"] else []) + [
            _task("Sales reports", "What sold, on which platform, week by week",
                  "chart", "platforms.index", primary=not c["approvals"]),
            (_task("Purchase orders", "Approved requests to order from the supplier",
                   "orders", "purchasing.index", count=c["awaiting_po"])
             if can(user, "po_prepare") else
             _task("Purchase orders", "POs waiting for your final approval",
                   "orders", "purchasing.index",
                   count=sum(1 for p in db.read("purchase_orders") if pur.can_approve(user, p)))),
            _task("Receiving & inspection", "Deliveries and boxes on the floor",
                  "receiving", "receiving.index", count=c["awaiting"]),
        ]
        if can(user, "packing"):        # the Super Admin; not the Admin role
            t.append(_task("Packing & dispatch", "Packed, disbursed and with the courier",
                           "packing", "packing.index", count=c["packed_waiting"]))
        t.append(_task("Packing monitor", "Packed, not yet packed, and who packed the most",
                       "chart", "packing_monitor.index"))
        t += [
            _task("Batch cost & income", "What each batch cost and could earn",
                  "reports", "costing.index"),
            _task("Expenses", "What was spent, by week, month or year",
                  "wallet", "expenses.index"),
            _task("Equipment & supplies", "Every IN and OUT, maintenance due",
                  "tools", "assets.index", count=c["maintenance_due"]),
            _task("Reports", "Receiving, QC, packing, damage and AI insight",
                  "reports", "reports.index"),
        ]
    return t


# Where each "waiting for you" item belongs: (area, icon), by its page.
WAITING_AREAS = [
    ("receiving.batches", "Stock", "calendar"),
    ("receiving.", "Receiving & Inspection", "receiving"),
    ("honey.", "Honey", "honey"),
    ("production.", "Production", "production"),
    ("packing.", "Packing", "packing"),
    ("packing_", "Packing", "packing"),
    ("approvals.", "Approvals", "approvals"),
    ("sales.", "Stock release", "release"),
    ("purchasing.", "Purchasing", "orders"),
    ("assets.", "Equipment", "tools"),
    ("supplies.", "Supplies", "swap"),
    ("facility.", "Facility", "sparkle"),
    ("finance.", "Payments", "wallet"),
    ("orders.", "Sales orders", "orders"),
    ("deliveries.", "Deliveries", "deliveries"),
]
# How pressing it is (the colour of its count): items not listed are "normal".
WAITING_TONE = {"receiving.ncr_list": "danger", "receiving.batches": "danger",
                "approvals.index": "warn", "sales.index": "warn", "supplies.index": "warn",
                "assets.index": "warn", "facility.sanitation": "warn", "finance.due": "warn"}


def waiting_for(user, c):
    """A short list of things that need someone's attention: the count, what
    it is, the area it belongs to, and where to open it."""
    items = []

    def add(ok, text, sub, endpoint, **args):
        if ok:
            m = re.match(r"^(\d+)\s+(.*)$", text)
            area, ico = next(((a, i) for prefix, a, i in WAITING_AREAS
                              if endpoint.startswith(prefix)), ("General", "info"))
            items.append({"title": text, "sub": sub,
                          "count": int(m.group(1)) if m else None,
                          "label": (m.group(2) if m else text),
                          "area": area, "icon": ico,
                          "tone": WAITING_TONE.get(endpoint, "normal"),
                          "url": url_for(endpoint, **args)})

    add(can(user, "receiving") and c["expected_pos"],
        "%d purchase order(s) expected" % c["expected_pos"],
        "Receive them against their PO when they arrive", "receiving.index")
    add(can(user, "inspection") and c["waiting_raw"],
        "%d raw material box(es) to inspect or on hold" % c["waiting_raw"],
        "Raw Material Inspection", "receiving.inspection")
    add(can(user, "inspection") and c["waiting_supplies"],
        "%d packaging / supplies box(es) to check or on hold" % c["waiting_supplies"],
        "Packaging & Supplies Check", "receiving.inspection_supplies")
    expiring = services.expiring_batches() if (is_admin(user) or can(user, "receiving")
                                               or can(user, "inspection")) else []
    add(bool(expiring),
        "%d batch(es) expired or expiring within %d days" % (len(expiring),
                                                            services.EXPIRING_SOON_DAYS),
        "First: %s · %s" % (expiring[0]["batch_no"], expiring[0]["expiry_date"]) if expiring else "",
        "receiving.batches", show="expiring")
    add(can(user, "receiving") and c["for_closing"],
        "%d receipt(s) ready to close" % c["for_closing"],
        "Every box inspected — answer the Quick Control Check", "receiving.index")
    add((can(user, "receiving") or can(user, "inspection")) and c["ncr_open"],
        "%d hold / rejection report(s) open" % c["ncr_open"],
        "Containment, QA disposition and closure", "receiving.ncr_list")
    add(can(user, "honey") and c["honey_pending"],
        "%d honey container(s) to check" % c["honey_pending"],
        "Moisture & appearance", "honey.index")
    add(can(user, "honey") and c["honey_to_allocate"],
        "%d checked container(s) not fully used" % c["honey_to_allocate"],
        "Record which products the honey went into", "honey.index")
    add(can(user, "production") and c["batches_open"],
        "%d batch record(s) in progress" % c["batches_open"],
        "Continue where you left off", "production.index")
    add(can(user, "packing") and c["packing_open"],
        "%d packing run(s) not marked packed" % c["packing_open"], "",
        "packing.index")
    add(can(user, "packing") and c["packed_waiting"],
        "%d packed run(s) waiting to go out" % c["packed_waiting"],
        "Disburse or hand to the courier", "packing.index")
    add(can(user, "packing_requests") and packing_service.can_release(user) and c["packing_requests"],
        "%d packing request(s) to release" % c["packing_requests"],
        "The packing teams wait for this stock", "packing_requests.index")
    add(c["orders_to_pack"],
        "%d packing request(s) with orders still to pack" % c["orders_to_pack"],
        "The soonest needed first", "packing.index")
    add(can(user, "packing_teams") and c["packers_loose"],
        "%d packer(s) not in a team" % c["packers_loose"],
        "They can't record packing yet", "packing_teams.index")
    add(can(user, "approvals") and c["approvals"],
        "%d request(s) / PO(s) to approve" % c["approvals"], "", "approvals.index")
    add(is_admin(user) and c["releases"],
        "%d stock release request(s) to approve" % c["releases"],
        "Finished goods the sales team asked for", "sales.index")
    add(can(user, "po_prepare") and c["awaiting_po"],
        "%d approved request(s) waiting for a PO" % c["awaiting_po"],
        "Prepare the purchase order for the supplier", "purchasing.index")
    add(can(user, "assets") and c["maintenance_due"],
        "%d maintenance job(s) due" % c["maintenance_due"],
        "Within the next 14 days", "assets.index")
    add(can(user, "supplies") and c["low_stock"],
        "%d item(s) at or below reorder level" % c["low_stock"],
        "Raise a request before they run out", "supplies.index")
    add(can(user, "facility") and c["sanitation_open"],
        "%d area(s) still need cleaning or repair" % c["sanitation_open"],
        "From the cleaning & sanitation checks", "facility.sanitation",
        show="action")
    add(can(user, "facility") and len(c["sanitation_today"]) < 2
        and normalize_role(user.get("role")) in ("assets_head", "production_head"),
        "Today's cleaning check: %s" % (
            "post-production still to do" if c["sanitation_today"]
            else "not yet recorded"),
        "Pre- and post-production, every area", "facility.sanitation_new")
    add(can(user, "facility") and c["pest_missing"]
        and normalize_role(user.get("role")) in ("assets_head", "super_admin", "admin"),
        "Pest control not yet done this month", "Monthly inspection", "facility.pest")
    add(can(user, "ledger") and c["payments_due"],
        "%d payment(s) due to suppliers" % c["payments_due"],
        "Up-front payments and delivered POs to pay", "finance.due")
    add(can(user, "orders") and c["orders_pending"],
        "%d sales order(s) to confirm" % c["orders_pending"],
        "Confirm, take payment, schedule delivery", "orders.index")
    add(can(user, "deliveries") and c["deliveries_open"],
        "%d %s scheduled or in transit" % (c["deliveries_open"], "delivery" if c["deliveries_open"] == 1 else "deliveries"),
        "Update them when they leave and when they arrive", "deliveries.index")
    return items


def admin_figures():
    today = date.today()
    month_from = today.replace(day=1).isoformat()
    week_from = (today - timedelta(days=today.weekday())).isoformat()
    _, month_sales = ps.platform_summary(ps.sales_rows(date_from=month_from))
    packing = services.packing_summary(date_from=week_from)
    honey = services.honey_summary()
    return [
        {"label": "Platform sales this month", "value": services.fmt_peso(month_sales["net"]),
         "good": True},
        {"label": "Orders this month", "value": month_sales["orders"]},
        {"label": "Packed this week", "value": services.fmt_qty(packing["packed_qty"])},
        {"label": "Honey pass rate", "value": "%s%%" % honey["pass_rate"]},
    ]


def context(user):
    c = _counts(user)
    if is_admin(user):
        mine_pr, mine_po = pur.approvals_for(user)
        c["approvals"] = len(mine_pr) + len(mine_po)
        if adds.can_decide(user):           # new records the Admin added
            c["approvals"] += adds.pending_count()
    return {
        "tasks": tasks_for(user, c),
        "waiting": waiting_for(user, c),
        "figures": admin_figures() if is_admin(user) else [],
        "greeting": _greeting(),
    }


def _greeting():
    from datetime import datetime
    hour = datetime.now().hour
    return ("Good morning" if hour < 12 else
            "Good afternoon" if hour < 18 else "Good evening")
