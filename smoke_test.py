"""End-to-end smoke test for the Amamio Sales & Inventory Management System.

Runs against a throwaway temp data directory so it never touches your real
data/.  Run with:  python smoke_test.py   (exit code 0 = all passed).
"""
import io
import os
import re
import shutil
import sys
import tempfile

# Redirected to a file or a pipe, Windows writes its old code page, which has
# no arrow or peso sign: print those escaped rather than stop half way.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="backslashreplace")

import db                      # noqa: E402
# Point storage at a fresh temp dir BEFORE the app is created / seeded.
db.DATA_DIR = tempfile.mkdtemp(prefix="amamio-smoke-")
# Uploaded sales files go to a temp copy of the sales-platform folder.
_SALES = tempfile.mkdtemp(prefix="amamio-sales-")
_HERE = os.path.dirname(os.path.abspath(__file__))
for _name in os.listdir(os.path.join(_HERE, "sales-platform")):
    shutil.copy(os.path.join(_HERE, "sales-platform", _name), _SALES)
os.environ["AMAMIO_SALES_DIR"] = _SALES

import app as appmod          # noqa: E402  (import after DATA_DIR override)
import platform_service as ps  # noqa: E402
import services               # noqa: E402

application = appmod.create_app()
fails = []


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def login(c, u, p):
    return c.post("/login", data={"username": u, "password": p},
                  follow_redirects=True)


def pur_orderable(req):
    import purchasing_service
    return purchasing_service.orderable_items(req)


def stock(name, kind="material"):
    table = "raw_materials" if kind == "material" else "products"
    item = db.query(table, name=name)[0]
    return services.current_stock(kind, item["id"]), item


def checklist(**fails):
    """Inspection checklist form fields: every point (of both lanes' lists)
    Pass, except those given as point=remark, which Fail with that remark."""
    # Date marking "Pass" needs the expiry date (picked on a calendar).
    data = {"visual_description": "Free from molds, insects, decay and rotten",
            "expiry_date": "2099-12-31"}
    for key, _, _ in services.INSPECTION_POINTS + services.SUPPLY_INSPECTION_POINTS:
        data["chk_" + key] = "Fail" if key in fails else "Pass"
        data["chk_%s_remarks" % key] = fails.get(key, "")
    return data


def inspect(c, box_id, **fields):
    """Post an inspection with a full checklist (fields override)."""
    data = checklist()
    data.update(fields)
    return c.post("/receiving/box/%d/inspect" % box_id, data=data,
                  follow_redirects=True)


ACCOUNTS = [("superadmin", "super123"), ("admin", "admin123"),
            ("receiving", "recv123"), ("production", "prod123"),
            ("packing", "pack123"), ("packer1", "member123"),
            ("assets", "assets123"), ("finance", "finance123"),
            ("service", "service123"), ("marketing", "market123")]

# 1) every demo account logs in and gets a home screen with its tasks
for u, p in ACCOUNTS:
    with application.test_client() as c:
        check(login(c, u, p).status_code == 200, "login %s" % u)
        r = c.get("/dashboard")
        check(r.status_code == 200 and b"task-card" in r.data,
              "home screen for %s" % u)

# 1a) the sidebar shows purchasing, finance, production & packing and costing
with application.test_client() as c:
    login(c, "superadmin", "super123")
    page = c.get("/approvals/").data.decode("utf-8")
    nav = page.split('class="sidebar-nav"', 1)[1].split("</nav>", 1)[0]
    order = [nav.find(x) for x in ("Purchase Requests", "Approvals",
                                   "Purchase Orders", "Finance", "Supplier Ledger",
                                   "Payments Due", "Cash &amp; Bank Accounts",
                                   "Production &amp; Packing", "Honey Inspection",
                                   "Batch Records", "Products &amp; Recipes", "Materials",
                                   "Packing Requests", "Packing Monitor", "Packing Teams",
                                   "Costing", "Expenses", "Batch Cost &amp; Income",
                                   "Material Prices", "Costing Settings")]
    check(all(i > 0 for i in order) and order == sorted(order)
          and "Receiving Area" not in nav and "Packing &amp; Dispatch" not in nav,
          "the sidebar shows Purchasing, Finance, Production & Packing, then Costing")
    _home = c.get("/dashboard").data.decode("utf-8")
    check("Batch cost &amp; income" in _home and 'href="/expenses/"' in _home,
          "the admins' home has the batch costs and the expenses")
import security as _security      # noqa: E402

_shown = {e for _, items in _security.NAV for *_, e in items}
_parked = {e for _, items in _security.NAV_HIDDEN for *_, e in items} - {"auth.users"}
check(not _shown & _parked, "no page is both on the menu and parked (%s)" % (", ".join(_shown & _parked) or "none"))
with application.test_client() as c:
    login(c, "finance", "finance123")
    page = c.get("/finance/due").data.decode("utf-8")
    nav = page.split('class="sidebar-nav"', 1)[1].split("</nav>", 1)[0]
    check("Supplier Ledger" in nav and "Payments Due" in nav and "Purchase Orders" in nav
          and "Expenses" in nav and "Batch Cost &amp; Income" in nav and "Material Prices" in nav
          and "Costing Settings" not in nav
          and "Purchase Requests" not in nav and "Approvals" not in nav,
          "the Finance Admin's sidebar is the Finance section, Costing and read-only POs")

# 1b) each user picks light, dark or "match my device"; it is remembered
with application.test_client() as c:
    login(c, "packer1", "member123")
    check(b'data-theme="light"' in c.get("/dashboard").data, "light theme by default")
    c.post("/settings/theme", data={"theme": "dark"})
    check(b'data-theme="dark"' in c.get("/dashboard").data,
          "dark theme is saved and applied")
    c.post("/settings/theme", data={"theme": "system"})
    page = c.get("/dashboard").data
    check(b'data-theme-pref="system"' in page and b'data-theme="' not in page,
          "match-my-device leaves the choice to the device")
    check(c.post("/settings/theme", data={"theme": "pink"}).status_code == 400,
          "an unknown theme is refused")
with application.test_client() as c:
    login(c, "packer2", "member123")
    check(b'data-theme="light"' in c.get("/dashboard").data,
          "one user's theme does not change another's")
with application.test_client() as c:
    check(b'data-theme="light"' in c.get("/login").data, "the sign-in page is light too")

# 1c) every page has an "About this page" note, and users can hide them
import page_notes             # noqa: E402

NOT_PAGES = {"static", "auth.root", "auth.login", "auth.logout",
             "honey.suggest", "receiving.new_po_lines", "qr.lookup", "qr.image", "qr.go",
             "platforms.export_csv", "platforms.import_file",
             "migration.download", "requests.bom_calc", "production.new",
             "requests.new_material", "auth.user_image", "ledger.proof",
             "ledger.attachment", "expenses.export_csv", "expenses.receipt",
             "receiving.delivery_proof", "receiving.box_photo"}
pages = {r.endpoint for r in application.url_map.iter_rules()
         if "GET" in r.methods and r.endpoint not in NOT_PAGES}
missing = sorted(p for p in pages if not page_notes.for_endpoint(p))
check(not missing, "every page has a note (%s)" % (", ".join(missing) or "all"))
stale = sorted(set(page_notes.NOTES) - pages)
check(not stale, "no note points at a page that no longer exists (%s)"
      % (", ".join(stale) or "none"))
_no_next = sorted(k for k, n in page_notes.NOTES.items() if not (n.get("next") or "").strip())
check(not _no_next, "every page says what is next (%s)" % (", ".join(_no_next) or "all"))
_lost = sorted(k for k, n in page_notes.NOTES.items() if n.get("next_to", k) not in page_notes.NOTES)
check(not _lost, "what is next only points at pages that exist (%s)" % (", ".join(_lost) or "all"))
_unsaid = sorted("%s: %s" % (_p, _security.ROLE_LABELS[_r]) for _p, _m in (
    ("honey.index", "honey"), ("honey.new", "honey"), ("honey.qc", "honey"), ("honey.container", "honey"),
    ("honey.labels", "honey"), ("supplies.count", "supplies"), ("supplies.movements", "supplies"),
    ("supplies.movements_download", "supplies"), ("supplies.report", "supplies"), ("purchasing.index", "po_view"),
    ("purchasing.detail", "po_view"), ("purchasing.print_po", "po_view"), ("platforms.template_list", "platforms"),
    ("facility.sanitation_print", "facility"), ("facility.pest_print", "facility"))
    for _r in _security.PERMISSIONS[_m] if _security.ROLE_LABELS[_r] not in page_notes.NOTES[_p]["who"])
check(not _unsaid and "finance_admin" not in _security.PERMISSIONS["inventory"]
      and all("except the Finance Admin" in page_notes.NOTES[_p]["who"] for _p in ("inventory.index", "inventory.transactions"))
      and "Price when tracking began" in page_notes.NOTES["material_prices.material"]["flow"],
      "page notes name everyone who can open the page (%s)" % (", ".join(_unsaid) or "all"))
with application.test_client() as c:
    login(c, "receiving", "recv123")
    page = c.get("/receiving/new").data
    check(b"About this page" in page and page.count(b'class="next-strip no-print"') == 1
          and page.index(b'class="next-strip ') < page.index(b'<details class="page-note'),
          "notes show by default, with what is next above the folded part")
    c.post("/settings/notes", data={"show": "0"})
    page = c.get("/receiving/new").data
    check(b'class="page-note' not in page and b'class="next-strip' not in page,
          "a user can hide the notes, and what is next with them")
    c.post("/settings/notes", data={"show": "1"})
    page = c.get("/receiving/new").data
    check(b'class="page-note' in page and b'class="next-strip' in page,
          "and turn them back on")

# 2) analytics + reports render charts
with application.test_client() as c:
    login(c, "admin", "admin123")
    for route in ("/analytics/", "/analytics/forecast", "/reports/"):
        r = c.get(route)
        check(r.status_code == 200 and b"<svg" in r.data,
              "%s renders chart" % route)

# 3) role guards hold
GUARDS = [
    # Batch cost and income: admins and finance.  Its settings: admins only.
    ("superadmin", "super123", "/costing/", 200),
    ("superadmin", "super123", "/costing/settings", 200),
    ("admin", "admin123", "/costing/", 200),
    ("admin", "admin123", "/costing/settings", 200),
    ("finance", "finance123", "/costing/", 200),
    ("finance", "finance123", "/costing/settings", 403),
    ("production", "prod123", "/costing/", 403),
    ("production", "prod123", "/costing/settings", 403),
    # Expenses and material prices: admins and finance.
    ("superadmin", "super123", "/expenses/", 200),
    ("admin", "admin123", "/expenses/", 200),
    ("finance", "finance123", "/expenses/", 200),
    ("finance", "finance123", "/expenses/new", 200),
    ("finance", "finance123", "/expenses/export.csv", 200),
    ("production", "prod123", "/expenses/", 403),
    ("receiving", "recv123", "/expenses/new", 403),
    ("marketing", "market123", "/expenses/export.csv", 403),
    ("superadmin", "super123", "/material-prices/", 200),
    ("admin", "admin123", "/material-prices/", 200),
    ("finance", "finance123", "/material-prices/", 200),
    ("finance", "finance123", "/material-prices/2", 200),
    ("production", "prod123", "/material-prices/", 403),
    ("receiving", "recv123", "/material-prices/2", 403),
    # Packing requests: packing and production.  Teams and the monitor: the head and admins.
    ("superadmin", "super123", "/packing-requests/", 200),
    ("superadmin", "super123", "/packing-requests/new", 200),
    ("superadmin", "super123", "/packing-teams/", 200),
    ("superadmin", "super123", "/packing-monitor/", 200),
    ("admin", "admin123", "/packing-requests/", 200),
    ("admin", "admin123", "/packing-requests/new", 403),
    ("admin", "admin123", "/packing-teams/new", 200),
    ("admin", "admin123", "/packing-monitor/", 200),
    ("production", "prod123", "/packing-requests/", 200),
    ("production", "prod123", "/packing-requests/stock", 200),
    ("production", "prod123", "/packing-requests/new", 403),
    ("production", "prod123", "/packing-teams/", 403),
    ("production", "prod123", "/packing-monitor/", 403),
    ("packing", "pack123", "/packing-requests/new", 200),
    ("packing", "pack123", "/packing-teams/1/edit", 200),
    ("packing", "pack123", "/packing-monitor/?period=all", 200),
    ("packer1", "member123", "/packing-requests/", 200),
    ("packer1", "member123", "/packing-requests/stock", 200),
    ("packer1", "member123", "/packing-teams/", 403),
    ("packer1", "member123", "/packing-monitor/", 403),
    ("receiving", "recv123", "/packing-requests/", 403),
    ("finance", "finance123", "/packing-requests/", 403),
    ("marketing", "market123", "/packing-requests/stock", 403),
    ("service", "service123", "/packing-monitor/", 403),
    ("assets", "assets123", "/packing-teams/", 403),
    # Packing Team Head: packing only.
    ("packing", "pack123", "/packing/new", 200),
    ("packing", "pack123", "/orders/", 403),
    ("packing", "pack123", "/customers/", 403),
    ("packing", "pack123", "/deliveries/", 403),
    ("packing", "pack123", "/platforms/", 403),
    ("packing", "pack123", "/sales/", 403),
    ("packing", "pack123", "/products-in-out/", 403),
    # Customer Service Admin: customers, sales orders, deliveries.
    ("service", "service123", "/orders/", 200),
    ("service", "service123", "/orders/new", 200),
    ("service", "service123", "/customers/", 200),
    ("service", "service123", "/deliveries/", 200),
    ("service", "service123", "/inventory/", 200),
    ("service", "service123", "/platforms/", 403),
    ("service", "service123", "/sales/", 403),
    ("service", "service123", "/packing/", 403),
    ("service", "service123", "/ledger/", 403),
    ("service", "service123", "/finance/accounts", 403),
    ("service", "service123", "/requests/", 403),
    ("service", "service123", "/approvals/", 403),
    ("service", "service123", "/receiving/", 403),
    ("service", "service123", "/purchasing/", 403),
    ("service", "service123", "/reports/", 403),
    ("service", "service123", "/qr/scan", 403),
    # Sales Marketing Admin: sales uploads & reports, stock release.
    ("marketing", "market123", "/platforms/", 200),
    ("marketing", "market123", "/platforms/upload", 200),
    ("marketing", "market123", "/sales/", 200),
    ("marketing", "market123", "/sales/new", 200),
    ("marketing", "market123", "/orders/", 403),
    ("marketing", "market123", "/customers/", 403),
    ("marketing", "market123", "/deliveries/", 403),
    ("marketing", "market123", "/packing/", 403),
    ("marketing", "market123", "/ledger/", 403),
    ("marketing", "market123", "/requests/", 403),
    ("marketing", "market123", "/approvals/", 403),
    ("marketing", "market123", "/analytics/", 403),
    # Finance Admin: finance pages only.
    ("finance", "finance123", "/inventory/", 403),
    ("finance", "finance123", "/qr/scan", 403),
    ("finance", "finance123", "/orders/", 403),
    ("finance", "finance123", "/platforms/", 403),
    ("packing", "pack123", "/receiving/", 403),
    ("packing", "pack123", "/approvals/", 403),
    ("packer1", "member123", "/platforms/", 403),
    ("packer1", "member123", "/requests/", 403),
    ("packer1", "member123", "/packing/new", 200),
    ("admin", "admin123", "/packing/", 403),
    ("superadmin", "super123", "/packing/new", 200),
    ("admin", "admin123", "/purchasing/", 200),
    ("admin", "admin123", "/ledger/", 200),
    ("production", "prod123", "/ledger/", 403),
    ("production", "prod123", "/finance/accounts", 403),
    ("finance", "finance123", "/ledger/", 200),
    ("finance", "finance123", "/finance/due", 200),
    ("finance", "finance123", "/finance/accounts", 200),
    ("finance", "finance123", "/purchasing/", 200),
    ("finance", "finance123", "/purchasing/new", 403),
    # Only the Admin prepares a PO; the Super Admin only gives the final approval.
    ("superadmin", "super123", "/purchasing/new", 403),
    ("finance", "finance123", "/approvals/", 403),
    ("finance", "finance123", "/requests/", 403),
    ("finance", "finance123", "/receiving/", 403),
    ("production", "prod123", "/receiving/new", 403),
    ("production", "prod123", "/receiving/inspection", 200),
    ("receiving", "recv123", "/receiving/new", 200),
    ("receiving", "recv123", "/packing/", 403),
    ("assets", "assets123", "/honey/", 403),
    ("admin", "admin123", "/migration/", 403),
    ("superadmin", "super123", "/migration/", 200),
]
for u, p, route, expected in GUARDS:
    with application.test_client() as c:
        login(c, u, p)
        check(c.get(route).status_code == expected,
              "%s -> %s is %d" % (u, route, expected))

# 3c) Purchase orders: the Super Admin can't prepare, cancel or close one
with application.test_client() as c:
    login(c, "superadmin", "super123")
    _po_any = (db.read("purchase_orders") or [{"id": 1}])[0]
    check(c.post("/purchasing/new", data={}).status_code == 403
          and c.post("/purchasing/%d/cancel" % _po_any["id"]).status_code == 403
          and c.post("/purchasing/%d/delivered" % _po_any["id"]).status_code == 403,
          "the Super Admin can't prepare, cancel or close a purchase order")
    check("Prepare PO" not in c.get("/purchasing/?show=all").data.decode("utf-8"),
          "the Super Admin sees no Prepare PO button")

# 3a) The purchase request list is split by stage, urgency in its own colour
with application.test_client() as c:
    login(c, "superadmin", "super123")
    page = c.get("/requests/?show=all").data.decode("utf-8")
    check(page.count('class="prt-card ') >= 1 and page.count("data-stage-card=") >= 1
          and 'class="prt-tabs"' in page and 'class="prt-children"' in page
          and "urg-chip urg-" in page and "st-chip tone-" in page,
          "purchase requests: a tab and table per stage, request cards with their items, coloured status / urgency")

# 3b) Role-based menus: each function admin and the packing team see only
#     their own job's pages
MENUS = {
    ("service", "service123"): (["Sales Orders", "Deliveries", "Customers", "Stock on Hand"],
                                ["Sales Uploads", "Stock Release", "Packing &amp; Dispatch",
                                 "Supplier Ledger", "Purchase Requests", "Approvals"]),
    ("marketing", "market123"): (["Sales Uploads &amp; Reports", "Stock Release", "Stock on Hand"],
                                 ["Sales Orders", "Customers", "Deliveries", "Packing &amp; Dispatch",
                                  "Supplier Ledger", "Purchase Requests", "Approvals"]),
    ("packing", "pack123"): (["Record Packing", "Packing &amp; Dispatch", "Purchase Requests",
                              "Packing Requests", "Packing Stock", "Packing Monitor", "Packing Teams"],
                             ["Sales Orders", "Customers", "Sales Uploads", "Stock Release",
                              "Products In / Out"]),
    ("packer1", "member123"): (["Record Packing", "Packing Requests", "Packing Stock"],
                               ["Packing Monitor", "Packing Teams", "Sales Orders"]),
    ("finance", "finance123"): (["Payments Due", "Supplier Ledger", "Cash &amp; Bank Accounts",
                                  "Expenses", "Material Prices"],
                                ["Stock on Hand", "Sales Orders", "Sales Uploads", "Scan a QR"]),
}
for (u, pw), (shown, hidden) in MENUS.items():
    with application.test_client() as c:
        login(c, u, pw)
        page = c.get("/dashboard").data.decode("utf-8")
        nav = page[page.find("<nav"):page.find("</nav>")]
        check(all(x in nav for x in shown) and not any(x in nav for x in hidden),
              "%s's menu has only its own pages" % u)
with application.test_client() as c:
    login(c, "superadmin", "super123")
    page = c.get("/users").data.decode("utf-8") if c.get("/users").status_code == 200 \
        else c.get("/auth/users").data.decode("utf-8")
    check("Customer Service Admin" in page and "Sales Marketing Admin" in page,
          "the two new roles can be given to a user")
svc_user = db.query("users", username="service")[0]
mkt_user = db.query("users", username="marketing")[0]
pack_user = db.query("users", username="packing")[0]
n_svc = len(db.query("notifications", user_id=svc_user["id"]))
n_pack = len(db.query("notifications", user_id=pack_user["id"]))
_honey = db.query("products", name="Pure Honey 250 mL")[0]
services.create_sales_order(db.read("customers")[0]["id"],
                            [{"product_id": _honey["id"], "qty": 1, "unit_price": 399}],
                            user_id=svc_user["id"])
check(len(db.query("notifications", user_id=svc_user["id"])) == n_svc + 1
      and len(db.query("notifications", user_id=pack_user["id"])) == n_pack,
      "a new sales order notifies Customer Service, not the Packing Team Head")
with application.test_client() as c:
    login(c, "marketing", "market123")
    c.post("/sales/new", data={"product_id": str(_honey["id"]), "qty": "2", "remarks": "Shopee promo"})
    mine = [r for r in db.read("sales_requests") if r.get("requestor_id") == mkt_user["id"]]
    check(mine and mine[-1]["status"] == "Pending Approval",
          "the Sales Marketing Admin requests a stock release")

# 4) Module 1, part 1 — the receiving head records a delivery
with application.test_client() as c:
    login(c, "receiving", "recv123")
    ginger_before, ginger = stock("Ginger")
    _, lemon = stock("Lemon")
    unread_before = len([n for n in db.read("notifications") if not n["is_read"]])
    r = c.post("/receiving/new", data={
        "supplier_id": "", "received_date": services.today_iso(),
        "received_time": "08:30", "delivered_by": "Juan D.",
        "vehicle_plate": "ABC 1234",
        "docs_checked": ["Delivery Receipt"], "docs_other": "Packing list",
        "po_no": "PO-T1", "delivery_ref": "DR-T1",
        "material_id": [ginger["id"], lemon["id"]],
        "qty_per_box": ["10", "100"], "boxes": ["2", "1"],
        "lot_no": ["LOT-A", ""], "expiry_date": ["", ""],
        "packaging_condition": ["Good / intact", ""],
        "temperature_c": ["26", ""]}, follow_redirects=False)
    check(r.status_code == 302 and "/labels" in r.headers.get("Location", ""),
          "receiving wizard saves and goes to the QR labels")
    batch = db.read("receiving_batches")[-1]
    boxes = db.query("receiving_boxes", batch_id=batch["id"])
    check(len(boxes) == 3 and all(b["status"] == "Awaiting Inspection"
                                  for b in boxes),
          "one box per QR label, all awaiting inspection")
    check(services.current_stock("material", ginger["id"]) == ginger_before,
          "receiving alone does not add stock")
    unread_after = len([n for n in db.read("notifications") if not n["is_read"]])
    check(unread_after > unread_before,
          "the team is notified a delivery arrived")
    ginger_batch_no = boxes[0]["lot_no"]
    ym = services.today_iso()[:7]
    check(ginger_batch_no.startswith("GINGER-%s-" % ym) and len(ginger_batch_no.split("-")[-1]) == 3
          and boxes[1]["lot_no"] == ginger_batch_no and boxes[0]["supplier_lot"] == "LOT-A"
          and boxes[2]["lot_no"].startswith("LEMON-%s-" % ym),
          "each item gets a batch no. ITEM-YEAR-MONTH-NNN (its boxes share it; the supplier lot is kept)")
    payload = services.qr_payload(boxes[0]["box_code"])
    check("Ginger" in payload and "10 kg" in payload and ginger_batch_no in payload,
          "QR label carries the item, quantity and batch no.")
    data = c.get("/qr/lookup?token=" + payload).get_json()
    check(data.get("kind") == "box", "scanning the full label text finds the box")
    check(c.get("/receiving/%d/labels" % batch["id"]).status_code == 200,
          "labels page renders")
    check(batch["ref_no"].startswith("MRR-") and batch["received_time"] == "08:30"
          and batch["delivered_by"] == "Juan D."
          and batch["vehicle_plate"] == "ABC 1234"
          and batch["docs_checked"] == ["Delivery Receipt"]
          and batch["docs_other"] == "Packing list",
          "the delivery keeps the MRR header (time, delivered by, plate, documents)")
    page = c.get("/receiving/%d/mrr" % batch["id"]).data.decode("utf-8")
    check("AFP-WH-FRM-001" in page and "ABC 1234" in page and "Juan D." in page,
          "the Material Receiving Report prints")
    check(b"Inspection checklist" not in c.get("/receiving/box/%d" % boxes[0]["id"]).data,
          "a box not yet inspected has no checklist to print")
    inv = c.get("/inventory/").data.decode("utf-8")
    check("Awaiting inspection" in inv and "On hold" in inv,
          "stock on hand shows quantities awaiting inspection / on hold apart")

# 5) Module 1, part 2 — inspection & cleaning: usable / can't use / damaged
with application.test_client() as c:
    login(c, "production", "prod123")
    damage_before = len(db.read("damage_records"))
    # The checklist must be complete.
    c.post("/receiving/box/%d/inspect" % boxes[0]["id"], data={
        "cleaned": "1", "usable_qty": "10", "acceptance": "Accepted"})
    check(db.get("receiving_boxes", boxes[0]["id"])["status"]
          == "Awaiting Inspection", "an inspection without the checklist is refused")
    # A failed point can't be accepted.
    inspect(c, boxes[0]["id"], cleaned="1", usable_qty="10",
            acceptance="Accepted", **checklist(pest="Weevils seen"))
    check(db.get("receiving_boxes", boxes[0]["id"])["status"]
          == "Awaiting Inspection", "a box that fails a checklist point can't be accepted")
    inspect(c, boxes[0]["id"], cleaned="1", usable_qty="8.5", unusable_qty="1",
            damaged_qty="0.5", unusable_reason="Undersized",
            damage_reason="Bruised", acceptance="Accepted",
            verified_by_name="QA", test_parameter="Moisture",
            test_spec="<= 12%", test_result="10.5%", test_method="Moisture meter")
    after = services.current_stock("material", ginger["id"])
    check(abs(after - ginger_before - 8.5) < 0.001,
          "only the usable quantity joined stock")
    check(len(db.read("damage_records")) == damage_before + 2,
          "can't-be-used and damaged are both logged")
    box = db.get("receiving_boxes", boxes[0]["id"])
    check(box["status"] == "Accepted" and box["stage"] == "Storage Area",
          "accepted box moved to the Storage Area")
    check(box["inspection_no"].startswith("INS-") and len(box["checklist"]) == 11
          and box["test_result"] == "10.5%" and box["visual_inspection"] == "Pass",
          "the inspection keeps its number, the 11 checklist points and the test result")
    page = c.get("/receiving/box/%d/checklist" % box["id"]).data.decode("utf-8")
    check("AFP-WH-FRM-002" in page and "Moisture meter" in page,
          "the Incoming Material Inspection Checklist prints")
    check(db.get("receiving_batches", batch["id"])["inventory_updated_by"],
          "the MRR records who updated the inventory")
    # A missing reason is refused.
    inspect(c, boxes[1]["id"], cleaned="1", usable_qty="9", damaged_qty="1",
            acceptance="Accepted")
    check(db.get("receiving_boxes", boxes[1]["id"])["status"]
          == "Awaiting Inspection", "damage without a reason is refused")
    # Hold without saying what kind of nonconformity is refused.
    inspect(c, boxes[1]["id"], cleaned="1", usable_qty="10", acceptance="Hold",
            nonconformity="Waiting for COA",
            **checklist(coa="COA not included"))
    check(db.get("receiving_boxes", boxes[1]["id"])["status"]
          == "Awaiting Inspection", "hold without the type of nonconformity is refused")
    # Hold: nothing moves until the QA disposition on the hold report.
    unread_before = len([n for n in db.read("notifications") if not n["is_read"]])
    data = checklist(coa="COA not included")
    data.update({"cleaned": "1", "usable_qty": "10", "acceptance": "Hold",
                 "nonconformity": "Waiting for COA",
                 "nc_types": ["Missing / invalid documents"]})
    c.post("/receiving/box/%d/inspect" % boxes[1]["id"], data=data)
    held = services.current_stock("material", ginger["id"])
    check(db.get("receiving_boxes", boxes[1]["id"])["status"] == "On Hold"
          and abs(held - after) < 0.001, "a box on hold adds no stock")
    ncr = db.query("nonconformance_reports", box_id=boxes[1]["id"])
    check(len(ncr) == 1 and ncr[0]["report_no"].startswith("NCR-")
          and ncr[0]["nc_types"] == ["Missing / invalid documents"]
          and abs(ncr[0]["qty_affected"] - 10) < 1e-6
          and "COA not included" in ncr[0]["findings"],
          "a box on hold opens its hold / rejection report")
    ncr = ncr[0]
    check(len([n for n in db.read("notifications") if not n["is_read"]]) > unread_before,
          "QA and Purchasing are notified of the hold")
    check(services.unavailable_stock()[ginger["id"]]["hold"] == 10,
          "the held quantity is counted apart from stock")
    # Disposition needs the containment first.
    c.post("/receiving/ncr/%d/dispose" % ncr["id"],
           data={"disposition": "release", "qa_approved_by_name": "QA"})
    check(db.get("nonconformance_reports", ncr["id"])["status"] == "Open",
          "no disposition before the material is contained")
    c.post("/receiving/ncr/%d/contain" % ncr["id"],
           data={"containment": ["Tagged HOLD / REJECT"], "hold_location": "Q-1"})
    check(not db.get("nonconformance_reports", ncr["id"])["contained_at"],
          "containment must tag, segregate and block the material")
    c.post("/receiving/ncr/%d/contain" % ncr["id"], data={
        "containment": ["Tagged HOLD / REJECT", "Segregated in designated area",
                        "Production use blocked", "Supplier notified"],
        "hold_location": "Quarantine rack Q-1"})
    check(db.get("nonconformance_reports", ncr["id"])["hold_location"]
          == "Quarantine rack Q-1", "containment recorded")
    c.post("/receiving/ncr/%d/dispose" % ncr["id"],
           data={"disposition": "conditional", "qa_approved_by_name": "QA"})
    check(db.get("nonconformance_reports", ncr["id"])["status"] == "Open",
          "conditional acceptance without a justification is refused")
    c.post("/receiving/ncr/%d/dispose" % ncr["id"], data={
        "disposition": "rework", "accepted_qty": "9",
        "justification": "Sorted out the soft roots",
        "disposition_details": "COA received by e-mail",
        "qa_approved_by_name": "QA Officer"})
    check(abs(services.current_stock("material", ginger["id"]) - held - 9)
          < 0.001, "rework / sort releases only what passed")
    box = db.get("receiving_boxes", boxes[1]["id"])
    check(box["status"] == "Accepted" and abs(box["unusable_qty"] - 1) < 1e-6,
          "the rest of the held box is written off as sorted out")
    c.post("/receiving/ncr/%d/close" % ncr["id"],
           data={"closure_verified_by_name": "Warehouse"})
    check(db.get("nonconformance_reports", ncr["id"])["status"] == "Closed",
          "the hold report is closed")
    page = c.get("/receiving/ncr/%d/print" % ncr["id"]).data.decode("utf-8")
    check("AFP-WH-FRM-003" in page and "Quarantine rack Q-1" in page,
          "the Hold / Rejection Report prints")
    # Rejected: its report can't release the box.
    inspect(c, boxes[2]["id"], cleaned="1", usable_qty="0", damaged_qty="100",
            damage_reason="Crushed", acceptance="Rejected",
            nonconformity="Crushed in transit", nc_types="Damaged packaging",
            **checklist(packaging="Carton crushed"))
    ncr2 = db.query("nonconformance_reports", box_id=boxes[2]["id"])[0]
    c.post("/receiving/ncr/%d/contain" % ncr2["id"], data={
        "containment": services.NC_CONTAINMENT[:3], "hold_location": "Reject bay"})
    c.post("/receiving/ncr/%d/dispose" % ncr2["id"],
           data={"disposition": "release", "qa_approved_by_name": "QA"})
    check(db.get("nonconformance_reports", ncr2["id"])["status"] == "Open",
          "a rejected box can't be released")
    c.post("/receiving/ncr/%d/dispose" % ncr2["id"],
           data={"disposition": "return", "qa_approved_by_name": "QA"})
    check(db.get("nonconformance_reports", ncr2["id"])["disposition"] == "return"
          and db.get("receiving_boxes", boxes[2]["id"])["status"] == "Rejected",
          "a rejected box is returned to the supplier")
    r = c.get("/receiving/report?from=2000-01-01")
    check(r.status_code == 200 and b"RECEIVING AND INSPECTION" in r.data.upper(),
          "receiving & inspection report renders")
    page = r.data.decode("utf-8")
    today = services.today_iso()
    check(services.fmt_mdy(today) in page and "Doc. No." in page
          and "Free from molds, insects, decay and rotten" in page,
          "the report prints MM-DD-YY dates, the document header and the visual description")
    lot_a = [row for row in services.receiving_report_rows(today, today)
             if row["lot_no"] == ginger_batch_no]
    check(len(lot_a) == 1 and lot_a[0]["qty"] == 20 and lot_a[0]["boxes"] == 2,
          "the report has one row per item and lot, its boxes added up")
    check(db.get("receiving_boxes", boxes[2]["id"])["action_taken"] == "Rejected"
          and "Accepted" in lot_a[0]["action"],
          "Action Taken is filled in with the decision when left blank")
    _, extra_boxes, _ = services.receive_delivery(
        1, None, today, [{"material_id": ginger["id"], "qty_per_box": 5, "boxes": 1}])
    no_desc = checklist()
    no_desc.update({"visual_description": "", "usable_qty": "5",
                    "acceptance": "Accepted", "cleaned": "1"})
    c.post("/receiving/box/%d/inspect" % extra_boxes[0]["id"], data=no_desc)
    check(db.get("receiving_boxes", extra_boxes[0]["id"])["status"]
          == "Awaiting Inspection",
          "an inspection without the visual / organoleptic description is refused")
    inspect(c, extra_boxes[0]["id"], usable_qty="5", acceptance="Accepted",
            cleaned="1")

# 5b) closing the receipt — the SOP's Quick Control Check
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(db.get("receiving_batches", batch["id"])["status"] == "For Closing",
          "a delivery with every box inspected waits to be closed")
    page = c.get("/receiving/%d/status-labels" % batch["id"]).data.decode("utf-8")
    check("ACCEPTED" in page and "REJECTED" in page,
          "status labels print ACCEPTED / REJECTED")
    checks = {"check_" + k: "Yes" for k, _ in services.CONTROL_CHECKS}
    c.post("/receiving/%d/close" % batch["id"],
           data=dict(checks, check_status_label="No", verified_by_name="Ana"))
    check(db.get("receiving_batches", batch["id"])["status"] == "For Closing",
          "a No on the control check keeps the receipt open")
    c.post("/receiving/%d/close" % batch["id"], data=dict(checks))
    check(db.get("receiving_batches", batch["id"])["status"] == "For Closing",
          "closing needs who verified the receipt")
    # No DR / OR / AR file yet: the receipt can't be closed.
    check(not services.has_delivery_document(db.get("receiving_batches", batch["id"])),
          "(this delivery has no document file yet)")
    c.post("/receiving/%d/close" % batch["id"],
           data=dict(checks, check_lot_dates="N/A", verified_by_name="Ana"))
    check(db.get("receiving_batches", batch["id"])["status"] == "For Closing",
          "a receipt with no delivery document attached can't be closed")
    page = c.get("/receiving/%d/close" % batch["id"]).data.decode("utf-8")
    check("Attach a delivery document first" in page, "the close page asks for a delivery document")
    page = c.get("/receiving/%d" % batch["id"]).data.decode("utf-8")
    check("Attach at least one document" in page and "Attach a document" in page,
          "the delivery page asks for a document before closing")
    import io as _io
    from PIL import Image as _Img
    _buf = _io.BytesIO(); _Img.new("RGB", (20, 20), "white").save(_buf, "PNG")
    c.post("/receiving/%d/proof?doc=dr" % batch["id"], data={
        "proof": (_io.BytesIO(_buf.getvalue()), "dr.png")}, content_type="multipart/form-data")
    check(services.has_delivery_document(db.get("receiving_batches", batch["id"])),
          "the DR photo is attached")
    c.post("/receiving/%d/close" % batch["id"],
           data=dict(checks, check_lot_dates="N/A", verified_by_name="Ana"))
    closed = db.get("receiving_batches", batch["id"])
    check(closed["status"] == "Completed" and closed["checked_by_name"] == "Ana"
          and closed["control_check"]["lot_dates"] == "N/A",
          "the receipt closes after the Quick Control Check")
    for path in ("/receiving/ncr", "/receiving/ncr?show=all",
                 "/receiving/%d" % batch["id"], "/receiving/box/%d" % boxes[1]["id"],
                 "/dashboard"):
        check(c.get(path).status_code == 200, "%s renders" % path)

# 5c) the Approved Supplier List (SOP section 6)
unapproved = db.insert("suppliers", {"name": "Not Yet Approved Farm",
                                     "category": "Raw", "approved": False})
_, ginger = stock("Ginger")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    before = len(db.read("receiving_batches"))
    c.post("/receiving/new", data={
        "supplier_id": str(unapproved["id"]), "received_date": services.today_iso(),
        "material_id": [ginger["id"]], "qty_per_box": ["5"], "boxes": ["1"]})
    check(len(db.read("receiving_batches")) == before,
          "a delivery from a supplier not on the approved list is refused")
    check(c.post("/suppliers/%d/approval" % unapproved["id"],
                 data={"approved": "1"}).status_code == 403,
          "only an Admin approves a supplier")
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/suppliers/%d/approval" % unapproved["id"], data={"approved": "1"})
    check(services.supplier_approved(db.get("suppliers", unapproved["id"])),
          "an Admin puts the supplier on the approved list")
    check(b"Approved supplier" in c.get("/suppliers/%d" % unapproved["id"]).data,
          "the supplier page shows it is approved")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    c.post("/receiving/new", data={
        "supplier_id": str(unapproved["id"]), "received_date": services.today_iso(),
        "material_id": [ginger["id"]], "qty_per_box": ["5"], "boxes": ["1"]})
    check(len(db.read("receiving_batches")) == before + 1,
          "once approved, its deliveries are received")

# 5f) Products In / Out — finished goods taken in or issued out by hand
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(c.get("/products-in-out/").status_code == 403,
          "Receiving can't open Products In / Out")
with application.test_client() as c:
    login(c, "packing", "pack123")
    check(c.get("/products-in-out/").status_code == 403,
          "the Packing Team Head (packing only) can't open Products In / Out")
with application.test_client() as c:
    login(c, "production", "prod123")
    check(b"Products In / Out" in c.get("/dashboard").data,
          "Products In / Out shows in the sidebar")
    p_before, prod = stock("Pure Honey 250 mL", "product")
    _gone = next(p for p in db.read("products") if not services.is_active(p) and not p.get("stock_qty"))
    _page = c.get("/products-in-out/move").data.decode("utf-8")
    _option = re.compile(r'<option value="%d"[^>]*>' % _gone["id"])
    _live = re.search(r'<option value="%d"[^>]*>' % prod["id"], _page).group(0)
    check("data-in-only" in _option.search(_page).group(0) and "data-in-only" not in _live
          and "[data-in-only]" in _page,
          "an archived product with nothing left can come IN; the page drops it once OUT is chosen")
    check(not _option.search(c.get("/products-in-out/move?direction=OUT").data.decode("utf-8")),
          "and it is not on the list when the page opens for OUT")
    c.post("/products-in-out/move", data={
        "direction": "IN", "product_id": prod["id"], "qty": "4",
        "reason": "Returned unused", "person": "Sales team"})
    check(services.current_stock("product", prod["id"]) == p_before + 4,
          "products IN adds to stock")
    c.post("/products-in-out/move", data={
        "direction": "OUT", "product_id": prod["id"], "qty": "999999",
        "reason": "Samples / giveaway"})
    check(services.current_stock("product", prod["id"]) == p_before + 4,
          "products OUT can't issue more than is in stock")
    damage_before = len(db.read("damage_records"))
    c.post("/products-in-out/move", data={
        "direction": "OUT", "product_id": prod["id"], "qty": "1",
        "reason": "Damaged / expired", "notes": "Cracked jar"})
    check(services.current_stock("product", prod["id"]) == p_before + 3
          and len(db.read("damage_records")) == damage_before + 1,
          "products OUT damaged lowers stock and goes on the damage report")
    moves = db.query("product_movements", product_id=prod["id"])
    check(len(moves) == 2 and any(t.get("txn_type") == "stock_out"
                                  for t in db.query("inventory_transactions",
                                                    reference_id="PM-%d" % moves[-1]["id"])),
          "each product movement is on the stock ledger")
    for path in ("/products-in-out/", "/products-in-out/log",
                 "/products-in-out/move?product_id=%d&direction=OUT" % prod["id"]):
        check(c.get(path).status_code == 200, "%s renders" % path)
    # The Products IN / OUT report: opening + IN - OUT = closing, by reason.
    rep = services.product_in_out_report(services.today_iso(), services.today_iso())
    row = [x for x in rep["rows"] if x["product_name"] == "Pure Honey 250 mL"][0]
    check(abs(row["opening"] + row["total_in"] - row["total_out"] - row["closing"]) < 1e-6
          and abs(row["closing"] - services.current_stock("product", prod["id"])) < 1e-6
          and dict(row["in_detail"]).get("Returned unused") == 4
          and dict(row["out_detail"]).get("Damaged / expired") == 1,
          "products report: opening + IN - OUT = closing, split by reason")
    page = c.get("/products-in-out/report").data.decode("utf-8")
    check("Products IN / OUT Report" in page and "Returned unused" in page,
          "the Products IN / OUT report prints")
    import zipfile as _zip
    r = c.get("/products-in-out/report.xlsx")
    book = _zip.ZipFile(io.BytesIO(r.data))
    check(r.status_code == 200 and "xl/worksheets/sheet3.xml" in book.namelist()
          and b"Returned unused" in book.read("xl/worksheets/sheet3.xml"),
          "the Products IN / OUT report downloads as Excel")
    r = c.get("/products-in-out/report.csv")
    check(r.status_code == 200 and "Pure Honey 250 mL" in r.data.decode("utf-8-sig"),
          "the Products IN / OUT report downloads as CSV")
with application.test_client() as c:
    login(c, "assets", "assets123")
    page = c.get("/supplies/movements?from=2000-01-01").data.decode("utf-8")
    check("Supplies IN / OUT" in page and "Balance after" in page,
          "the supplies IN / OUT log has a date range and prints")
    r = c.get("/supplies/movements.xlsx?from=2000-01-01")
    check(r.status_code == 200 and r.data[:2] == b"PK",
          "the supplies IN / OUT log downloads as Excel")
    check(c.get("/supplies/movements.csv?from=2000-01-01").status_code == 200,
          "the supplies IN / OUT log downloads as CSV")

# 5d) every box on hold or rejected has its report — even older ones
legacy = db.query("receiving_boxes", batch_id=batch["id"])[2]
db.write("nonconformance_reports", [r for r in db.read("nonconformance_reports")
                                    if r.get("box_id") != legacy["id"]])
check(services.backfill_ncrs() >= 1
      and len(db.query("nonconformance_reports", box_id=legacy["id"])) == 1,
      "a held / rejected box without a report gets one")
check(services.backfill_ncrs() == 0, "the backfill never makes a second report")

# 5e) FEFO / FIFO: the box that expires first leaves storage first
qa = db.query("users", username="production")[0]["id"]
fefo_batch, fefo_boxes, _ = services.receive_delivery(
    qa, None, services.today_iso(), [
        {"material_id": ginger["id"], "qty_per_box": 5, "boxes": 1,
         "expiry_date": "2099-12-20"},
        {"material_id": ginger["id"], "qty_per_box": 5, "boxes": 1,
         "expiry_date": "2099-12-05"}])
for b in fefo_boxes:
    services.inspect_receiving_box(b["id"], qa, 5, acceptance="Accepted")
later, sooner = fefo_boxes
with application.test_client() as c:
    login(c, "production", "prod123")
    c.post("/receiving/box/%d/move" % later["id"], data={"stage": "Production Area"})
    check(db.get("receiving_boxes", later["id"])["stage"] == "Storage Area",
          "a box can't go to production while one expiring earlier is in storage")
    check(b"Use %s first" % sooner["box_code"].encode()
          in c.get("/receiving/box/%d" % later["id"]).data,
          "the box page says which box to use first")
    c.post("/receiving/box/%d/move" % sooner["id"], data={"stage": "Production Area"})
    c.post("/receiving/box/%d/move" % later["id"], data={"stage": "Production Area"})
    check(db.get("receiving_boxes", sooner["id"])["stage"] == "Production Area"
          and db.get("receiving_boxes", later["id"])["stage"] == "Production Area",
          "after the earlier box, the later one can go")

# 6) Module 2 — honey: PASS to selling, FAILED to other products
with application.test_client() as c:
    login(c, "production", "prod123")
    honey_before, honey = stock("Raw Honey")
    made, _ = services.log_honey_containers(2, 10, 1, material_id=honey["id"])
    good, bad = made
    c.post("/honey/%d/qc" % good["id"], data={"result": "Pass",
           "moisture_pct": "18", "appearance": "Clear"})
    c.post("/honey/%d/qc" % bad["id"], data={"result": "Failed",
           "moisture_pct": "24", "appearance": "Fermented / off-smell"})
    check(abs(services.current_stock("material", honey["id"]) - honey_before - 10)
          < 0.001, "only passed honey joined sellable stock")
    processing = db.query("raw_materials", name=services.PROCESSING_HONEY)
    check(processing and processing[0]["stock_qty"] >= 10,
          "failed honey is kept as honey for processing")
    import purchasing_service as _pur  # noqa: E402
    pid = processing[0]["id"]
    check(all(r["id"] != pid for _, rows in _pur.item_choices() for r in rows)
          and all(m["id"] != pid for m in services.purchasable_materials())
          and any(m["id"] == pid for m in services.stocked_materials()),
          "honey for processing is stock, but never offered to buy or receive")
    _, err = _pur.create_purchase_request(
        db.query("users", username="production")[0], "Production", "test", "",
        [{"material_id": str(pid), "qty": "1", "unit": "kg"}], requested_by_name="A B")
    check(bool(err), "a purchase request for honey for processing is refused")
    c.post("/honey/%d/allocate" % bad["id"],
           data={"product": services.HONEY_PASS_PRODUCTS[0], "kg": "5"})
    check(not db.get("honey_containers", bad["id"]).get("allocations"),
          "failed honey cannot go to a PASS product")
    c.post("/honey/%d/allocate" % bad["id"],
           data={"product": services.HONEY_FAIL_PRODUCTS[0], "kg": "4"})
    check(db.get("honey_containers", bad["id"])["remaining_kg"] == 6,
          "allocation records the kg used and what is left")

# 7) Module 4 — packing: packed, then disbursed or handed to the courier
import packing_service as packing  # noqa: E402

_seeded = db.read("packing_runs")
check(len(_seeded) == 6 and all(r["stock_source"] == "packing" and r["team_id"] for r in _seeded)
      and sorted(r["status"] for r in db.read("packing_requests"))
      == ["Partly released"] + ["Released"] * 4 + ["Waiting for release"],
      "the demo data has every packing run, a partly released request and one to release")
_user = {u["username"]: u for u in db.read("users")}
_team = {t["channels"][0]: t for t in packing.teams()}
_honey_id = db.query("products", name="Pure Honey 250 mL")[0]["id"]


def team_has(channel, item_id=_honey_id, kind="product"):
    return packing.held(_team[channel]["id"], kind, item_id)


def give_team(channel, qty, item_id=_honey_id):
    """Packing asks and Production releases, as they do it on the pages."""
    req, err = packing.create_request(
        _user["packing"], channel, [{"item_type": "product", "item_id": item_id, "ordered_qty": qty,
                                     "requested_qty": qty}], services.today_iso())
    assert not err, err
    req, err = packing.release(req["id"], {1: qty}, _user["production"])
    assert not err, err
    return req


_main = services.current_stock("product", _honey_id)
_held = team_has("Shopee")
give_team("Shopee", 8)
give_team("TikTok", 4)
check(team_has("Shopee") == _held + 8 and services.current_stock("product", _honey_id) == _main - 12,
      "a release takes finished goods down and the team's packing stock up")
with application.test_client() as c:
    login(c, "packer1", "member123")
    before, product = stock("Pure Honey 250 mL", "product")
    held = team_has("Shopee")
    r = c.post("/packing/new", data={
        "channel": "Shopee", "packer_id": str(db.query("users", username="packer1")[0]["id"]),
        "pack_date": services.today_iso(), "order_ref": "SHP-TEST",
        "product_id": [str(product["id"])], "qty": ["3"], "damaged_qty": ["0"],
        "line_notes": [""]})
    run = db.read("packing_runs")[-1]
    check(run["status"] == "Packed" and team_has("Shopee") == held - 3
          and services.current_stock("product", product["id"]) == before,
          "recording packing marks it packed and takes the team's stock, not finished goods")
    c.post("/packing/%d/dispatch" % run["id"], data={
        "dispatch_type": "Handed to Courier", "handed_to": "Rider"})
    check(db.get("packing_runs", run["id"])["status"] == "Packed",
          "courier hand-over needs the courier name")
    c.post("/packing/%d/dispatch" % run["id"], data={
        "dispatch_type": "Handed to Courier", "courier": "J&T Express",
        "handed_to": "Rider Al", "tracking_no": "JT123", "parcel_count": "1"})
    check(db.get("packing_runs", run["id"])["status"] == "Handed to Courier",
          "run handed to the courier")
    summary = services.packing_summary()
    check(summary["courier_qty"] >= 3 and summary["disbursed_qty"] > 0,
          "packing summary counts packed, disbursed and courier separately")
    check(c.post("/packing/%d/cancel" % run["id"]).status_code == 403,
          "a packing member cannot cancel a run")

# 7b) Packing is recorded by the packers (and the Super Admin) as themselves
packer1_id = db.query("users", username="packer1")[0]["id"]
packer2_id = db.query("users", username="packer2")[0]["id"]
with application.test_client() as c:
    login(c, "packer1", "member123")
    page = c.get("/packing/new").data.decode("utf-8")
    check("with the team" in page and 'name="packer_id"' not in page
          and 'value="Shopee"' in page and 'value="TikTok"' not in page,
          "packers see their team's stock and platforms and cannot change the main packer")
    _, product = stock("Pure Honey 250 mL", "product")
    c.post("/packing/new", data={
        "channel": "Shopee", "packer_id": str(packer2_id),
        "pack_date": services.today_iso(), "order_ref": "SHP-LOCK",
        "product_id": [str(product["id"])], "qty": ["1"], "damaged_qty": ["0"],
        "line_notes": [""]})
    check(db.read("packing_runs")[-1]["packer_id"] == packer1_id,
          "a packer always records packing under their own account")
    runs_before = len(db.read("packing_runs"))
    have = team_has("Shopee")
    c.post("/packing/new", data={
        "channel": "Shopee", "pack_date": services.today_iso(), "order_ref": "SHP-MANY",
        "product_id": [str(product["id"])], "qty": [str(have + 50)],
        "damaged_qty": ["0"], "line_notes": [""]})
    check(len(db.read("packing_runs")) == runs_before
          and team_has("Shopee") == have and services.current_stock("product", product["id"]) > have + 1,
          "packing more than the team holds is refused, whatever is in finished goods")
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/packing/new", data={
        "channel": "TikTok", "packer_id": str(packer2_id),
        "pack_date": services.today_iso(),
        "product_id": [str(product["id"])], "qty": ["1"], "damaged_qty": ["0"],
        "line_notes": [""]})
    check(db.read("packing_runs")[-1]["packer_id"] == packer2_id,
          "the Super Admin can record packing for a chosen packer")

# 7b2) Teams: a packer sees, records and helps within their own team only
def _try(result):
    return result[1] or ""


_line = [{"product_id": _honey_id, "qty": 1}]
_u3 = db.insert("users", {"username": "packer3", "password_hash": "x", "name": "Test Helper",
                          "role": "packing_member", "active": True, "created_at": services.now_iso()})
check("not in a packing team" in _try(packing.pack_now("Shopee", _u3["id"], _line, _u3["id"])),
      "a packer without a team is told to ask the head")
with application.test_client() as c:
    login(c, "packing", "pack123")
    c.post("/packing-teams/%d/edit" % _team["Shopee"]["id"], data={
        "name": "Shopee Team", "channel": ["Shopee"], "member_id": [str(packer1_id), str(_u3["id"])]})
    check({u["id"] for u in packing.members(_team["Shopee"]["id"])} == {packer1_id, _u3["id"]},
          "the packing head puts packers in a team")
    n = len(db.read("packing_teams"))
    c.post("/packing-teams/new", data={"name": "Second Shopee", "channel": ["Shopee"]})
    c.post("/packing-teams/new", data={"name": "shopee team", "channel": []})
    check(len(db.read("packing_teams")) == n, "a platform has one team, and a team has a platform")
    c.post("/packing-teams/%d/active" % _team["Shopee"]["id"], data={"active": "0"})
    check(db.get("packing_teams", _team["Shopee"]["id"])["active"], "a team that holds stock can't be closed")
_shopee_run = next(r for r in db.read("packing_runs") if r["channel"] == "Shopee")
_tiktok_run = next(r for r in db.read("packing_runs") if r["channel"] == "TikTok" and r["status"] == "Packed")
_tiktok_req = next(r for r in db.read("packing_requests") if r["channel"] == "TikTok")
with application.test_client() as c:
    login(c, "packer1", "member123")
    codes = [c.get("/packing/%d" % _tiktok_run["id"]).status_code, c.get("/packing/%d/slip" % _tiktok_run["id"]).status_code,
             c.post("/packing/%d/dispatch" % _tiktok_run["id"], data={"dispatch_type": "Disbursed", "handed_to": "X"}).status_code,
             c.post("/packing/%d/assistants" % _tiktok_run["id"]).status_code,
             c.get("/packing-requests/%d" % _tiktok_req["id"]).status_code,
             c.post("/packing-requests/%d/cancel" % _tiktok_req["id"]).status_code]
    page = c.get("/packing/history").data.decode("utf-8")
    check(codes == [403] * 6 and db.get("packing_runs", _tiktok_run["id"])["status"] == "Packed"
          and _shopee_run["run_code"] in page and "TikTok" not in page.split("<tbody>", 1)[1]
          and c.get("/packing/%d" % _shopee_run["id"]).status_code == 200,
          "a packer opens and acts on their own team's runs and requests only")
    r = c.get("/qr/lookup?token=%s" % _tiktok_run["run_code"])
    check(b"another packing team" in r.data, "scanning another team's run says so")
    n = len(db.read("packing_runs"))
    c.post("/packing/new", data={"channel": "TikTok", "pack_date": services.today_iso(),
                                 "product_id": [str(_honey_id)], "qty": ["1"]})
    check(len(db.read("packing_runs")) == n, "and can't record for another team's platform")
check("not in Shopee Team" in _try(packing.pack_now("Shopee", packer2_id, _line, _user["superadmin"]["id"])),
      "the main packer has to be in the platform's team")
_n = len(db.read("packing_runs"))
check("must be active packers" in _try(packing.pack_now("Shopee", packer1_id, _line, packer1_id, assistants=[packer2_id]))
      and "can't also be" in _try(packing.pack_now("Shopee", packer1_id, _line, packer1_id, assistants=[packer1_id]))
      and "must be active packers" in _try(packing.pack_now("Shopee", packer1_id, _line, packer1_id, assistants=[_user["finance"]["id"]]))
      and all(_try(packing.pack_now("Shopee", packer1_id, [{"product_id": _honey_id, "qty": q}], packer1_id))
              for q in ("nan", "inf", "-1", "1.5", "abc"))
      and _try(packing.pack_now("Shopee", packer1_id, _line, packer1_id, pack_date="2999-01-01"))
      and len(db.read("packing_runs")) == _n,
      "assistants are teammates, never the main packer; bad numbers and future dates are refused")

# 7b3) Requests: more or less than ordered with a reason, partial release, return
_tape = db.query("raw_materials", name="Packaging Tape")[0]
with application.test_client() as c:
    login(c, "packer1", "member123")
    ask = {"channel": "Shopee", "needed_by": services.today_iso(), "order_refs": "SHP-R1",
           "product_id": [str(_honey_id)], "ordered_qty": ["5"], "requested_qty": ["7"], "reason": [""],
           "material_id": [str(_tape["id"])], "material_qty": ["2"]}
    n = len(db.read("packing_requests"))
    c.post("/packing-requests/new", data=ask)
    c.post("/packing-requests/new", data=dict(ask, channel="TikTok", reason=["Extra for damage"]))
    c.post("/packing-requests/new", data=dict(ask, needed_by="2020-01-01", reason=["Extra for damage"]))
    c.post("/packing-requests/new", data=dict(ask, requested_qty=["nan"], reason=["Extra for damage"]))
    check(len(db.read("packing_requests")) == n,
          "asking for another number than ordered needs a reason; other platforms and past dates are refused")
    n_prod = len(db.query("notifications", user_id=_user["production"]["id"]))
    c.post("/packing-requests/new", data=dict(ask, reason=["Extra for damage"]))
    _req = db.read("packing_requests")[-1]
    check(len(db.read("packing_requests")) == n + 1 and re.match(r"PKR-\d{4}-\d{4}$", _req["request_no"])
          and len(db.query("notifications", user_id=_user["production"]["id"])) == n_prod + 1,
          "a packing request reaches Production")
    c.post("/packing-requests/%d/release" % _req["id"], data={"seen": "0", "release_1": "7", "release_2": "2"})
    check(db.get("packing_requests", _req["id"])["status"] == "Waiting for release", "packing can't release its own request")
_goods, _tapes = services.current_stock("product", _honey_id), services.current_stock("material", _tape["id"])
_held, _held_tape = team_has("Shopee"), team_has("Shopee", _tape["id"], "material")
with application.test_client() as c:
    login(c, "production", "prod123")
    url = "/packing-requests/%d/release" % _req["id"]
    c.post(url, data={"seen": "0", "release_1": "4", "release_2": "2"})
    c.post(url, data={"seen": "0", "release_1": "8", "release_2": "2", "note": "x"})
    check(team_has("Shopee") == _held and services.current_stock("product", _honey_id) == _goods,
          "releasing less needs a remark, and never more than was asked for")
    n_joy = len(db.query("notifications", user_id=packer1_id))
    c.post(url, data={"seen": "0", "release_1": "4", "release_2": "2", "note": "The rest tomorrow"})
    c.post(url, data={"seen": "0", "release_1": "3"})            # the same form, sent twice
    _req = db.get("packing_requests", _req["id"])
    check(_req["status"] == "Partly released" and [l["released_qty"] for l in _req["items"]] == [4, 2]
          and team_has("Shopee") == _held + 4 and services.current_stock("product", _honey_id) == _goods - 4
          and services.current_stock("material", _tape["id"]) == _tapes - 2
          and team_has("Shopee", _tape["id"], "material") == _held_tape + 2
          and len(db.query("notifications", user_id=packer1_id)) == n_joy + 1,
          "a partial release moves the stock once, tells the team, and leaves the rest open")
    check(c.get("/packing-requests/%d" % _req["id"]).status_code == 200, "and its page opens")
_ledger_rows = [t for t in db.read("inventory_transactions") if t.get("reference_id") == _req["request_no"]]
check(sorted(t["txn_type"] for t in _ledger_rows) == ["to_packing", "to_packing"],
      "both are in the stock ledger under the request's number")
_big, _err = packing.create_request(_user["packing"], "Shopee", [
    {"item_type": "product", "item_id": _honey_id, "ordered_qty": 90000, "requested_qty": 90000}], services.today_iso())
check("is on hand" in _try(packing.release(_big["id"], {1: 90000}, _user["production"])), "more than is on hand is never released")
packing.reject(_big["id"], "Not possible", _user["production"])
check(db.get("packing_requests", _big["id"])["status"] == "Rejected" and _try(packing.reject(_req["id"], "", _user["production"])),
      "a request is rejected with a reason")

# 7b4) A run for the request, with a helper, damage and materials; cancel; return
_before = packing.progress(db.get("packing_requests", _req["id"]))
_goods, _held = services.current_stock("product", _honey_id), team_has("Shopee")
_held_tape = team_has("Shopee", _tape["id"], "material")
_board = {r["name"]: r for r in packing.top_packers()}
with application.test_client() as c:
    login(c, "packer1", "member123")
    c.post("/packing/new", data={
        "channel": "Shopee", "pack_date": services.today_iso(), "packing_request_id": str(_req["id"]),
        "assistant_id": [str(_u3["id"])], "product_id": [str(_honey_id)], "qty": ["3"], "damaged_qty": ["1"],
        "line_notes": ["Cracked lid"], "material_id": [str(_tape["id"])], "material_qty": ["1"]})
    _run = db.read("packing_runs")[-1]
    page = c.get("/packing/%d" % _run["id"]).data.decode("utf-8")
    check([a["user_id"] for a in _run["assistants"]] == [_u3["id"]] and _run["packing_request_id"] == _req["id"]
          and "Helped by Test Helper" in page and _req["request_no"] in page
          and team_has("Shopee") == _held - 4 and team_has("Shopee", _tape["id"], "material") == _held_tape - 1,
          "a run takes the good and the damaged pieces and the materials from the team's stock")
_now = packing.progress(db.get("packing_requests", _req["id"]))
_board2 = {r["name"]: r for r in packing.top_packers()}
_joy = _user["packer1"]["name"]
check((_before["packed"], _now["packed"], _now["not_packed"]) == (0, 3, 2),
      "only good pieces count as packed for the request")
check(_board2[_joy]["qty"] == _board[_joy]["qty"] + 3 and _board2["Test Helper"]["qty"] == 0
      and _board2["Test Helper"]["assisted"] == 1 and _board2["Test Helper"]["assisted_qty"] == 3,
      "the pieces count for the main packer; the helper's are shown apart")
with application.test_client() as c:
    login(c, "packing", "pack123")
    c.post("/packing/%d/assistants" % _run["id"], data={})
    check(not db.get("packing_runs", _run["id"])["assistants"], "who helped can be changed until the run is sent out")
    c.post("/packing/%d/cancel" % _run["id"])
check(team_has("Shopee") == _held - 1 and team_has("Shopee", _tape["id"], "material") == _held_tape
      and services.current_stock("product", _honey_id) == _goods
      and packing.progress(db.get("packing_requests", _req["id"]))["packed"] == 0
      and {r["name"]: r for r in packing.top_packers()}[_joy]["qty"] == _board[_joy]["qty"],
      "a cancelled run gives the good pieces and materials back to the team and counts nowhere")
with application.test_client() as c:
    login(c, "packer1", "member123")
    back = {"team_id": str(_team["Shopee"]["id"]), "item": "product-%d" % _honey_id}
    c.post("/packing-requests/stock/return", data=dict(back, qty="2"))
    c.post("/packing-requests/stock/return", data=dict(back, qty="9999"))
    c.post("/packing-requests/stock/return", data=dict(back, team_id=str(_team["TikTok"]["id"]), qty="1"))
    check(team_has("Shopee") == _held - 3 and services.current_stock("product", _honey_id) == _goods + 2,
          "a team returns its own unused stock, no more than it holds")
    check(c.post("/packing-requests/stock/correct", data=dict(back, counted="50", reason="x")).status_code == 403,
          "a packer can't correct the count")
    _page = c.post("/packing-requests/stock/return", data=dict(back, qty="9999", note="Kept note")).get_data(as_text=True)
    check('value="9999"' in _page and 'value="Kept note"' in _page and '<details class="mt" open>' in _page
          and re.search(r'value="product-%d"[^>]* selected' % _honey_id, _page), "a refused return keeps what was typed")
with application.test_client() as c:
    login(c, "packing", "pack123")
    _page = c.post("/packing-requests/stock/correct", data=dict(back, counted="2.5", reason="Kept reason")).get_data(as_text=True)
    check('value="2.5"' in _page and 'value="Kept reason"' in _page and _page.count('<details class="mt-sm" open>') == 1,
          "and so does a refused count, in the form of that team")
_move, _err = packing.correct_stock(_team["Shopee"]["id"], "product", _honey_id, _held, "Counted again", _user["packing"])
check(_move and team_has("Shopee") == _held and _try(packing.correct_stock(
    _team["Shopee"]["id"], "product", _honey_id, 1, "", _user["packing"])), "the packing head corrects it, with a reason")
_sums = {}
for _m in db.read("packing_stock_moves"):
    _key = (_m["team_id"], _m["item_type"], _m["item_id"])
    _sums[_key] = round(_sums.get(_key, 0) + _m["change_qty"], 6)
check(all(_sums.get((r["team_id"], r["item_type"], r["item_id"])) == r["qty"] for r in db.read("packing_stock")),
      "every team's stock is the sum of its movements")

# 7b5) Batch numbers stay traceable; the month-end count leaves the teams' stock out
_month = services.this_month()
import assets_service as _assets  # noqa: E402
_lot_mat = db.insert("raw_materials", {"name": "Lot Box Test", "unit": "pc", "category": "packaging", "stock_qty": 0,
                                       "reorder_level": 0, "unit_cost": 1})
_lot = _assets.record_supply_movement(_lot_mat["id"], "IN", 50, _assets.SUPPLY_IN_REASONS[0])[0]["batch_no"]
_lot_req, _err = packing.create_request(_user["packing"], "Shopee", [
    {"item_type": "material", "item_id": _lot_mat["id"], "requested_qty": 20}], services.today_iso())
check(not _err and _try(packing.release(_lot_req["id"], {1: 20}, _user["production"], lots={1: "NOPE"}))
      and team_has("Shopee", _lot_mat["id"], "material") == 0, "a material with batches is released from a batch that exists")
packing.release(_lot_req["id"], {1: 20}, _user["production"], lots={1: _lot})
_lots = {b["batch_no"]: b["remaining"] for b in services.batch_choices(_lot_mat["id"])[0]}
packing.return_stock(_team["Shopee"]["id"], "material", _lot_mat["id"], 5, _user["packing"], lot_no=_lot)
_lots2 = {b["batch_no"]: b["remaining"] for b in services.batch_choices(_lot_mat["id"])[0]}
check(_lots.get(_lot) == 30 and _lots2.get(_lot) == 35
      and services.current_stock("material", _lot_mat["id"]) == 35, "the batch follows what is released and returned")
_report = _assets.month_end_report("packaging", _month)
_row = next(l for _, ls in _report["groups"] for l in ls if l["id"] == _lot_mat["id"])
check(_row["closing"] == 35 and _row["with_teams"] == 15 and _report["has_teams"],
      "the month-end report shows what the teams hold beside the main stock, not in it")

# A run writes down the batch of the materials it used, so a used-up batch
# can't be credited by a return of other stock.
_sho = _team["Shopee"]["id"]
_use = [{"material_id": _lot_mat["id"], "qty": 15}]
_run, _err = packing.pack_now("Shopee", packer1_id, _line, packer1_id, materials=_use)
check(_run and [(m["lot_no"], m["qty"]) for m in _run["materials"]] == [(_lot, 15)]
      and packing.returnable_lots(_sho, _lot_mat["id"]) == [], "a run records the batch of its packing materials")
packing.cancel_packing_run(_run["id"])
check(packing.returnable_lots(_sho, _lot_mat["id"]) == [(_lot, 15)], "cancelling it puts them back in that batch")
packing.pack_now("Shopee", packer1_id, _line, packer1_id, materials=_use)
_move, _err = packing.correct_stock(_sho, "material", _lot_mat["id"], 10, "Found loose ones", _user["packing"])
check(_try(packing.return_stock(_sho, "material", _lot_mat["id"], 10, _user["packing"], lot_no=_lot))
      and {b["batch_no"]: b["remaining"] for b in services.batch_choices(_lot_mat["id"])[0]}[_lot] == 35
      and not _try(packing.return_stock(_sho, "material", _lot_mat["id"], 10, _user["packing"])),
      "a batch that was used up can't come back; stock without a batch no. can")
_early = _assets.record_supply_movement(_lot_mat["id"], "IN", 4, _assets.SUPPLY_IN_REASONS[0],
                                        expiry_date="2099-01-01")[0]["batch_no"]
for _no, _qty in ((_lot, 6), (_early, 4)):
    _r = packing.create_request(_user["packing"], "Shopee", [
        {"item_type": "material", "item_id": _lot_mat["id"], "requested_qty": _qty}], services.today_iso())[0]
    packing.release(_r["id"], {1: _qty}, _user["production"], lots={1: _no})
_run, _err = packing.pack_now("Shopee", packer1_id, _line, packer1_id,
                              materials=[{"material_id": _lot_mat["id"], "qty": 5}])
check(_run and [(m["lot_no"], m["qty"]) for m in _run["materials"]] == [(_early, 4), (_lot, 1)]
      and _try(packing.return_stock(_sho, "material", _lot_mat["id"], 1, _user["packing"])),
      "the batch that expires first is used first, and a return names its batch")

# 7b5b) Fewer ordered than the request says: corrected, with a reason
def _ask(ordered, asked=None, reason="", who="packer1"):
    return packing.create_request(_user[who], "Shopee", [
        {"item_type": "product", "item_id": _honey_id, "ordered_qty": ordered,
         "requested_qty": ordered if asked is None else asked, "reason": reason}], services.today_iso())[0]


def _left(req_):
    return packing.progress(db.get("packing_requests", req_["id"]))["not_packed"]


services.record_adjustment("product", _honey_id, services.current_stock("product", _honey_id) + 100, reason="Smoke")
_full = _ask(10)
packing.release(_full["id"], {1: 10}, _user["production"])
packing.pack_now("Shopee", packer1_id, [{"product_id": _honey_id, "qty": 3}], packer1_id, packing_request_id=_full["id"])
with application.test_client() as c:
    login(c, "production", "prod123")
    c.post("/packing-requests/%d/ordered" % _full["id"], data={"ordered_1": "5", "reason": "x"})
    check(_left(_full) == 7, "Production can't change what was ordered")
with application.test_client() as c:
    login(c, "packer1", "member123")
    _url = "/packing-requests/%d" % _full["id"]
    for _data in ({"ordered_1": "5"}, {"ordered_1": "2", "reason": "x"}, {"ordered_1": "11", "reason": "x"},
                  {"ordered_1": "nan", "reason": "x"}, {"ordered_1": "4.5", "reason": "x"}, {"reason": "x"}):
        r = c.post(_url + "/ordered", data=_data)
    r = c.post(_url + "/ordered", data={"ordered_1": "2", "reason": "Typed so far"})
    check(_left(_full) == 7 and r.status_code == 200 and b"Typed so far" in r.data and b"are packed already" in r.data,
          "a correction needs a reason, never goes below what is packed, and keeps what was typed when refused")
    c.post(_url + "/ordered", data={"ordered_1": "3", "reason": "7 cancelled by the customer"})
    _full = db.get("packing_requests", _full["id"])
    _chg = _full["changes"][-1]
    check((_chg["old_ordered"], _chg["new_ordered"], _chg["changed_by"]) == (10, 3, packer1_id) and _chg["changed_at"]
          and _left(_full) == 0 and _full["id"] not in {r["id"] for r in packing.to_pack(_user["packer1"])}
          and b"7 cancelled by the customer" in c.get(_url).data and b"Fewer ordered than this" not in c.get(_url).data,
          "a released request is corrected and finished; who, when and the old number stay")
_part = _ask(10, 12, "Extra for damage")
packing.release(_part["id"], {1: 4}, _user["production"], note="Rest later")
_part, _err = packing.close_rest(_part["id"], "6 were cancelled", _user["packer1"], ordered={1: "4"})
check(not _err and _part["status"] == "Released" and _left(_part) == 4 and _part["changes"][0]["old_ordered"] == 10,
      "closing the rest can correct what was ordered as well")
_part = _ask(10)
packing.release(_part["id"], {1: 4}, _user["production"], note="Rest later")
_part, _err = packing.change_ordered(_part["id"], {1: 6}, "4 cancelled", _user["packing"])
check(not _err and _part["status"] == "Partly released" and _part["items"][0]["requested_qty"] == 6 and _left(_part) == 6,
      "less is still to be released when fewer are ordered")
_part, _err = packing.change_ordered(_part["id"], {1: 0}, "All cancelled", _user["superadmin"])
check(not _err and _part["status"] == "Released" and _left(_part) == 0 and _part["items"][0]["requested_qty"] == 4,
      "with nothing left to pack, nothing is left to release")
_none = _ask(100, 0, "We have some")
check(_none["status"] == "Released" and not _try(packing.change_ordered(_none["id"], {1: 0}, "Typed wrong", _user["packer1"]))
      and _left(_none) == 0, "a request for 0 with a typing mistake can be corrected")
_wait = _ask(5)
check(packing.change_ordered(_wait["id"], {1: 0}, "Cancelled", _user["packer1"])[0]["status"] == "Cancelled",
      "a request nobody released yet is called off when nothing is ordered any more")


# The rest is asked for once.
_short = _ask(team_has("Shopee") + 10, 0, "We have some")
with application.test_client() as c:
    login(c, "packer1", "member123")
    _url, _n_req = "/packing-requests/%d" % _short["id"], len(db.read("packing_requests"))
    _form = {"rest": str(_short["id"]), "channel": "Shopee", "needed_by": services.today_iso(), "product_id": [str(_honey_id)],
             "ordered_qty": ["0"], "requested_qty": ["10"], "reason": ["Rest of it"]}
    _had = "Ask for the rest</a>" in c.get(_url).get_data(as_text=True)
    c.post("/packing-requests/new", data=_form)
    _rest = db.read("packing_requests")[-1]
    c.post("/packing-requests/new", data=_form)
    _page = c.get(_url).get_data(as_text=True)
    check(_had and _rest["rest_of"] == _short["id"] and len(db.read("packing_requests")) == _n_req + 1
          and "Ask for the rest</a>" not in _page and "The rest is asked for on %s" % _rest["request_no"] in _page,
          "once the rest is asked for, the first request says where and it can't be asked for twice")
    packing.cancel_request(_rest["id"], _user["packer1"])
    check("Ask for the rest</a>" in c.get(_url).get_data(as_text=True), "when that request is cancelled it can be asked for again")
packing.change_ordered(_short["id"], {1: 0}, "Smoke", _user["packer1"])


# 7b5c) Who is told, and a refused release
def _told(username, req_):
    return [n["message"] for n in db.query("notifications", user_id=_user[username]["id"])
            if n["link"] == "/packing-requests/%d" % req_["id"]]


_call = _ask(2)
_n_prod = len(_told("production", _call))
packing.cancel_request(_call["id"], _user["superadmin"])
check(len(_told("production", _call)) == _n_prod + 1 and _told("packer1", _call),
      "Production and the team are told when the Super Admin cancels a request")
_move_req = _ask(2)
db.update("users", packer1_id, {"packing_team_id": _team["TikTok"]["id"]})
packing.release(_move_req["id"], {1: 2}, _user["production"])
check(not _told("packer1", _move_req) and _told("packing", _move_req),
      "a packer who changed team is not told about a request they can't open")
db.update("users", packer1_id, {"packing_team_id": _sho})
_help = packing.pack_now("Shopee", packer1_id, _line, packer1_id, assistants=[_u3["id"]])[0]
_u4 = db.insert("users", {"username": "packer4", "password_hash": "x", "name": "Second Helper", "active": True,
                          "role": "packing_member", "packing_team_id": _sho, "created_at": services.now_iso()})
db.update("users", _u3["id"], {"packing_team_id": _team["TikTok"]["id"]})
with application.test_client() as c:
    login(c, "packer1", "member123")
    check(b"Test Helper helped too and stays" in c.get("/packing/%d" % _help["id"]).data, "the run names a helper who changed team")
    c.post("/packing/%d/assistants" % _help["id"], data={"assistant_id": [str(_u4["id"])]})
check([a["user_id"] for a in db.get("packing_runs", _help["id"])["assistants"]] == [_u3["id"], _u4["id"]],
      "and saving who helped keeps them")
db.update("users", _u3["id"], {"packing_team_id": _sho})
db.update("users", _u4["id"], {"active": False})
_two_lots = packing.create_request(_user["packing"], "Shopee", [
    {"item_type": "product", "item_id": _honey_id, "ordered_qty": 9, "requested_qty": 9},
    {"item_type": "material", "item_id": _lot_mat["id"], "requested_qty": 2}], services.today_iso())[0]
with application.test_client() as c:
    login(c, "production", "prod123")
    r = c.post("/packing-requests/%d/release" % _two_lots["id"], data={
        "seen": "0", "release_1": "7", "release_2": "99", "lot_2": _lot, "note": "Two tomorrow"})
    _page = r.data.decode("utf-8")
    check(r.status_code == 200 and re.search(r'name="release_1"[^>]*value="7"', _page, re.S)
          and re.search(r'name="release_2"[^>]*value="99"', _page, re.S) and 'value="Two tomorrow"' in _page
          and 'value="%s" selected' % _lot in _page
          and db.get("packing_requests", _two_lots["id"])["status"] == "Waiting for release",
          "a refused release keeps the quantities, the batch and the remark that were typed")

# 7b6) A confirmed sales order: packed without taking stock twice
_order = db.read("sales_orders")[-1]
_so = db.insert("sales_orders", dict(_order, id=None, status="Confirmed",
                                     items=[{"product_id": _honey_id, "qty": 2, "unit_price": 399}]))
_goods, _held = services.current_stock("product", _honey_id), team_has("Shopee")
_two = [{"product_id": _honey_id, "qty": 2}]
check(_try(packing.pack_now("Shopee", packer1_id, [{"product_id": _honey_id, "qty": 3}], packer1_id, sales_order_id=_so["id"]))
      and _try(packing.pack_now("Shopee", packer1_id, _two, packer1_id, sales_order_id=99999))
      and _try(packing.pack_now("Shopee", packer1_id, _two, packer1_id, sales_order_id=_so["id"], packing_request_id=_req["id"])),
      "a sales order run is checked against its order")
_run, _err = packing.pack_now("Shopee", packer1_id, _two, packer1_id, sales_order_id=str(_so["id"]))
check(_run and _run["stock_source"] == "" and team_has("Shopee") == _held
      and services.current_stock("product", _honey_id) == _goods
      and packing.monitor(channels=["Shopee"])["total"]["for_orders"] == 2,
      "it takes no stock, and is counted apart from the packing requests")
packing.cancel_packing_run(_run["id"])
check(team_has("Shopee") == _held and services.current_stock("product", _honey_id) == _goods,
      "cancelling it gives no stock back")

# 7b7) A run from before teams finishes and is cancelled against finished goods
_old = db.insert("packing_runs", {"run_code": "PK-OLD", "channel": "Shopee", "packer_id": packer1_id, "packer_name": _joy,
                                  "status": "In Progress", "pack_date": services.today_iso(), "total_qty": 2, "damaged_qty": 0,
                                  "stock_released": False, "items": [{"product_id": _honey_id, "name": "Pure Honey", "qty": 2}]})
packing.mark_packed(_old["id"], packer1_id)
_mid = services.current_stock("product", _honey_id)
packing.cancel_packing_run(_old["id"], packer1_id)
check(_mid == _goods - 2 and services.current_stock("product", _honey_id) == _goods and team_has("Shopee") == _held,
      "a run from before teams uses finished goods, both ways")

# 7b8) The monitor: packed and not packed add up to ordered, everywhere
_mon = packing.monitor()
check(all(abs(r["packed"] + r["not_packed"] - r["ordered"]) < 1e-6 for r in _mon["per_channel"] + _mon["per_product"])
      and sum(r["ordered"] for r in _mon["per_channel"]) == sum(r["ordered"] for r in _mon["per_product"])
      and _mon["overdue_ever"] >= 1, "packed and not yet packed add up to ordered, per platform and product")
_lone = packing.create_request(_user["packing"], "Shopee", [{"item_type": "product", "item_id": _honey_id, "ordered_qty": 1,
                                                             "requested_qty": 1}], services.today_iso())[0]
_ran, _err = packing.pack_now("Shopee", packer1_id, _line, packer1_id, packing_request_id=_lone["id"])
_loose = packing.monitor()["total"]["unlinked"]
packing.cancel_request(_lone["id"], _user["packing"])
check(not _err and packing.monitor()["total"]["unlinked"] == _loose + 1,
      "a run whose request was cancelled counts as packed without a request")
_days, _weekly = packing.packed_per_day()
check(sum(d["net"] for d in _days) == sum(r["qty"] for r in packing.top_packers()),
      "packed per day and the top packers have the same total")
with application.test_client() as c:
    login(c, "packing", "pack123")
    page = c.get("/packing-monitor/?period=all").data.decode("utf-8")
    check(page.count("<svg") >= 2 and "data-tip" in page and "Overdue" in page and _joy in page
          and "Who packed the most" in c.get("/packing/history").data.decode("utf-8"),
          "the packing monitor draws its charts, the overdue requests and the top packers")
    check(all(c.get("/packing-monitor/?" + q).status_code == 200 for q in (
        "period=today", "period=week&channel=Shopee", "period=nope&channel=nope", "from=0001-01-01&to=9999-12-31", "from=x")),
        "and opens for any dates")
    # Older orders stay in the packers' figure whatever period is shown.
    _left = sum(r["progress"]["not_packed"] for r in packing.to_pack(_user["packing"]))
    check(_left > 0 and all(re.search(r"Not yet packed</div><div class=\"figure-value\">%s<" % re.escape(services.fmt_qty(_left)),
                                      c.get("/packing/?period=" + p).data.decode("utf-8")) for p in ("today", "all")),
          "Packing & Dispatch shows everything still to pack, whatever the period")
    _open = next(r for r in packing.to_pack(_user["packing"]))
    page = c.get("/packing/new?request=%d" % _open["id"]).data.decode("utf-8")
    check('data-wizard-start="1"' in page and 'value="%d"' % _open["id"] in page,
          "packing a request still asks who packed and who helped")
with application.test_client() as c:
    login(c, "marketing", "market123")
    check(b"Packing Requests" in c.get("/sales/").data and b"Not for orders to pack" in c.get("/sales/new").data,
          "stock release says it is not for packing orders")

# 7c) Purchase Request Form -> approval -> Purchase Order (the client's forms)
check(not db.query("purchase_requests", pr_no="2026-09-017")
      and not db.query("purchase_orders", po_no="2026-09-017"),
      "no sample PR / PO is seeded (the Trimix Butuan example is gone)")
# Computer parts & maintenance: no catalog items linked, so it can be
# preferred / ordered from for items that aren't on the materials list.
parts = db.query("suppliers", ref_no="62")[0]
with application.test_client() as c:
    login(c, "production", "prod123")
    page = c.get("/requests/new").data.decode("utf-8")
    check('name="material_id"' in page and 'data-combo="itemOptions"' in page
          and 'data-combo="supplierOptions"' in page
          and 'name="requested_by_name"' in page and "Expected date" in page
          and 'name="preferred_supplier_id"' in page,
          "PR form has the item and supplier search boxes, expected date and requestor")
    before = len(db.read("purchase_requests"))
    c.post("/requests/new", data={
        "department": "Production", "purpose": "Spare parts for the sealer",
        "requested_by_name": "Aldren Ocate", "material_id": ["other"],
        "description": ["Heating element"], "purpose_use": ["Band sealer"],
        "qty": ["2"], "unit": ["pc"], "est_unit_cost": ["450"],
        "preferred_supplier": ["Trimix Butuan"], "preferred_supplier_id": [""],
        "budget_category": [""], "remark": [""]})
    check(len(db.read("purchase_requests")) == before,
          "a PR refuses a preferred supplier typed instead of picked from the directory")
    c.post("/requests/new", data={
        "department": "Production", "purpose": "Spare parts for the sealer",
        "needed_by": "", "notes": "Heating element burnt", "urgency": "Urgent",
        "requested_by_name": "Aldren Ocate",
        "material_id": ["other", "other"],
        "description": ["Heating element", "Teflon tape"],
        "purpose_use": ["Band sealer", "Band sealer"], "qty": ["2", "3"],
        "unit": ["pc", "roll"], "est_unit_cost": ["450", "80"],
        "preferred_supplier": [parts["name"], ""],
        "preferred_supplier_id": [str(parts["id"]), ""],
        "budget_category": ["Equipment / repair", ""], "remark": ["", ""]})
    pr = db.read("purchase_requests")[-1]
    check(pr.get("purpose") == "Spare parts for the sealer"
          and len(pr["items"]) == 2 and abs(pr["total_estimated"] - 1140) < 0.01
          and pr["pr_no"].startswith(services.today_iso()[:7])
          and pr["requested_by_name"] == "Aldren Ocate"
          and pr["items"][0]["preferred_supplier_id"] == parts["id"]
          and pr["items"][0]["preferred_supplier"] == parts["name"],
          "PR saved with its number, items, estimated total, requestor and picked supplier")
    sugar = db.query("raw_materials", name="Sugar") or db.read("raw_materials")[:1]
    c.post("/requests/new", data={
        "department": "Production", "purpose": "Restock", "requested_by_name": "",
        "material_id": [str(sugar[0]["id"])], "description": [""], "qty": ["1"],
        "unit": ["kg"], "est_unit_cost": [""], "preferred_supplier": [""],
        "budget_category": [""], "remark": [""], "purpose_use": [""]})
    picked = db.read("purchase_requests")[-1]
    check(picked["items"][0]["name"] == sugar[0]["name"]
          and picked["items"][0]["material_id"] == sugar[0]["id"]
          and picked["requested_by_name"],
          "an item picked from the dropdown is saved as that stocked item")
    check(c.get("/requests/%d/print" % pr["id"]).status_code == 200,
          "PR prints as the Purchase Request Form")
    check(c.get("/purchasing/").status_code == 403,
          "a team head cannot open purchase orders")
admin_name = db.query("users", username="admin")[0]["name"]
super_name = db.query("users", username="superadmin")[0]["name"]
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/approvals/%d" % pr["id"], data={"action": "approve"})
    check(db.get("purchase_requests", pr["id"])["status"] == "Pending Approval",
          "the Super Admin can't approve before the Admin has checked it")
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/approvals/%d" % pr["id"], data={"action": "approve"})
    pr = db.get("purchase_requests", pr["id"])
    check(pr["status"] == "For Final Approval" and pr["checked_by_name"] == admin_name
          and not pr["approved_by_name"] and not pur_orderable(pr),
          "the Admin's check signs Checked by and sends it for final approval")
    c.post("/approvals/%d" % pr["id"], data={"action": "approve"})
    check(db.get("purchase_requests", pr["id"])["status"] == "For Final Approval",
          "the Admin can't give the final approval")
with application.test_client() as c:
    login(c, "superadmin", "super123")
    check(pr["pr_no"] in c.get("/approvals/").data.decode("utf-8"),
          "the checked PR is in the Super Admin's queue")
    c.post("/approvals/%d" % pr["id"], data={"action": "approve"})
    pr = db.get("purchase_requests", pr["id"])
    check(pr["status"] == "Approved" and pr["approved_by_name"] == super_name
          and pr["checked_by_name"] == admin_name,
          "the Super Admin's final approval signs Approved by")
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/purchasing/new?request_id=%d" % pr["id"]).data.decode("utf-8")
    check('id="supplierOptions"' in page and parts["name"] in page
          and '<select id="supplier_id"' not in page,
          "PO form opens for the approved PR, with a supplier search box")
    check("the rest is not kept open" in page and "Everything on the request was delivered" not in
          c.get("/requests/?show=all").data.decode("utf-8"),
          "the PO form says that a quantity ordered less than approved is not kept open")
    pos_before = len(db.read("purchase_orders"))
    c.post("/purchasing/new?request_id=%d" % pr["id"], data={
        "request_id": pr["id"], "supplier_name": "Typed Supplier",
        "po_date": services.today_iso(), "payment_terms": "Cash on delivery",
        "pr_item_id": ["1"], "include": ["1"], "description": ["Heating element"],
        "qty": ["2"], "unit": ["pc"], "unit_price": ["430"]})
    check(len(db.read("purchase_orders")) == pos_before,
          "a PO needs a supplier from the Supplier Directory")
    c.post("/purchasing/new?request_id=%d" % pr["id"], data={
        "request_id": pr["id"], "supplier_id": str(parts["id"]),
        "po_date": services.today_iso(), "payment_terms": "Advance payment",
        "advance_amount": "", "pr_item_id": ["1"], "include": ["1"],
        "description": ["Heating element"], "qty": ["2"], "unit": ["pc"],
        "unit_price": ["430"]})
    check(len(db.read("purchase_orders")) == pos_before,
          "advance payment terms need the amount paid up front")
    c.post("/purchasing/new?request_id=%d" % pr["id"], data={
        "request_id": pr["id"], "supplier_id": str(parts["id"]),
        "supplier_address": "Butuan", "po_date": services.today_iso(),
        "payment_terms": "Advance payment", "advance_amount": "500",
        "deliver_to": "Amamio Farm Products",
        "delivery_address": "Nasipit", "freight": "60", "labor": "150",
        "pr_item_id": ["1", "2"], "include": ["1", "0"],
        "description": ["Heating element", "Teflon tape"], "brand_model": ["", ""],
        "qty": ["2", "3"], "unit": ["pc", "roll"], "unit_price": ["430", "80"],
        "requested_delivery": ["", ""], "vat": ["", ""], "remarks": ["", ""],
        "prepared_by": "Someone Else", "checked_by": "Someone Else"})
    po = db.read("purchase_orders")[-1]
    pr = db.get("purchase_requests", pr["id"])
    check(po["po_no"] == pr["pr_no"] and len(po["items"]) == 1
          and abs(po["grand_total"] - 1070) < 0.01 and po["labor"] == 150
          and po["supplier_id"] == parts["id"] and po["advance_amount"] == 500,
          "PO prepared from the approved lines, with labor cost and advance payment")
    check(po["prepared_by_name"] == admin_name and not po["checked_by_name"],
          "Prepared by is the person signed in; Checked by waits for the check")
    check(pr["status"] == "Approved" and pr["items"][0]["po_no"] == po["po_no"]
          and not pr["items"][1].get("po_id"),
          "the PR shows which line is on the PO and which still needs one")
    import purchasing_service as pur_svc  # noqa: E402
    check(not any(e["ref"] == po["po_no"] for e in pur_svc.ledger_entries(parts["id"])),
          "a PO is not on the ledger before it is approved")
    c.post("/purchasing/%d/approve" % po["id"])
    po = db.get("purchase_orders", po["id"])
    check(po["status"] == "For Final Approval" and po["checked_by_name"] == admin_name,
          "the Admin's check of the PO signs Checked by")
    c.post("/purchasing/%d/approve" % po["id"])
    check(db.get("purchase_orders", po["id"])["status"] == "For Final Approval",
          "the Admin can't give the PO its final approval")
with application.test_client() as c:
    login(c, "superadmin", "super123")
    check(po["po_no"] in c.get("/approvals/").data.decode("utf-8"),
          "the checked PO is in the Super Admin's queue")
    c.post("/purchasing/%d/approve" % po["id"])
    po = db.get("purchase_orders", po["id"])
    check(po["status"] == "Approved" and po["approved_by_name"] == super_name,
          "the Super Admin's final approval signs Approved by and issues the PO")
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/purchasing/%d/print" % po["id"]).data.decode("utf-8")
    check("Purchase Order" in page and super_name in page and "Labor cost" in page,
          "PO prints as the Purchase Order form")
    # Supplier ledger: the issued PO is a credit; payments are debits.
    before = pur_svc.ledger_entries(parts["id"])
    check(any(e["ref"] == po["po_no"] and abs(e["credit"] - 1070) < 0.01 for e in before),
          "the issued PO is posted to the supplier's ledger")
    page = c.get("/ledger/%d?po=%d" % (parts["id"], po["id"])).data.decode("utf-8")
    check(po["po_no"] in page and 'value="500.00"' in page,
          "the ledger offers the advance payment that is due")
    c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "5000", "kind": "Full payment",
        "method": "Cash"})
    check(pur_svc.po_paid(po["id"]) == 0, "a payment can't be more than the PO's balance")
    c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "500", "kind": "Advance payment",
        "method": "GCash", "reference": "GC-1001"})
    c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "200", "kind": "Partial payment",
        "method": "Cash"})
    summary = pur_svc.po_payment_summary(db.get("purchase_orders", po["id"]))
    entries = pur_svc.ledger_entries(parts["id"])
    check(summary["paid"] == 700 and abs(summary["balance"] - 370) < 0.01
          and abs(entries[-1]["balance"] - (before[-1]["balance"] - 700)) < 0.01,
          "advance and partial payments lower the PO's and the supplier's balance")
    row = [r for r in pur_svc.ledger_summary() if r["id"] == parts["id"]][0]
    check(abs(row["balance"] - entries[-1]["balance"]) < 0.01,
          "the ledger list shows the same balance as the supplier's ledger")
    for route in ("/ledger/", "/ledger/?show=all", "/ledger/%d" % parts["id"],
                  "/ledger/print", "/ledger/print?show=all"):
        check(c.get(route).status_code == 200, "%s renders" % route)
    page = c.get("/ledger/%d/print" % parts["id"]).data.decode("utf-8")
    check("Supplier Ledger" in page and po["po_no"] in page and "GC-1001" in page,
          "the supplier's ledger prints with its POs and payments")
    page = c.get("/ledger/%d/print?from=2999-01-01" % parts["id"]).data.decode("utf-8")
    check("Balance brought forward" in page and "GC-1001" not in page,
          "a printed ledger from a date brings the earlier balance forward")

# 7c) Finance: payments due, cash & bank accounts, payments from an account
import finance_service as fin_svc  # noqa: E402
with application.test_client() as c:
    login(c, "finance", "finance123")
    due = [r for r in fin_svc.payments_due() if r["id"] == po["id"]]
    check(due and abs(due[0]["balance"] - 370) < 0.01,
          "the issued PO is on Payments Due with its balance")
    page = c.get("/finance/due").data.decode("utf-8")
    check(po["po_no"] in page, "Payments Due lists the PO")
    page = c.get("/purchasing/%d" % po["id"]).data.decode("utf-8")
    check(po["po_no"] in page and "Cancel PO" not in page,
          "Finance sees a PO read-only")
    # Only the Super Admin transacts on the cash & bank accounts.
    r = c.post("/finance/accounts", data={"name": "Cash on hand", "kind": "Cash on hand",
                                          "opening_balance": "10000"})
    check(r.status_code == 403 and not db.read("money_accounts"),
          "Finance Admin can't add a cash / bank account")
    page = c.get("/finance/accounts").data.decode("utf-8")
    check("View only" in page and "Add an account" not in page,
          "Finance Admin sees the accounts page view only")
with application.test_client() as su:
    login(su, "superadmin", "super123")
    su.post("/finance/accounts", data={"name": "Cash on hand", "kind": "Cash on hand",
                                       "opening_balance": "10000"})
    su.post("/finance/accounts", data={"name": "BDO Savings", "kind": "Bank",
                                       "bank": "BDO", "account_no": "0012-3456",
                                       "opening_balance": "50000"})
    su.post("/finance/accounts", data={"name": "cash on hand", "kind": "Cash on hand"})
    accs = {a["name"]: a for a in db.read("money_accounts")}
    check(set(accs) == {"Cash on hand", "BDO Savings"},
          "the Super Admin adds the accounts; a duplicate name is refused")
    cash, bdo = accs["Cash on hand"], accs["BDO Savings"]
    su.post("/finance/accounts/%d/entry" % cash["id"], data={
        "direction": "in", "kind": "Deposit / cash in", "amount": "500"})
    su.post("/finance/accounts/%d/entry" % bdo["id"], data={
        "direction": "Transfer", "to_account_id": str(cash["id"]), "amount": "2000"})
    check(abs(fin_svc.account_balance(db.get("money_accounts", cash["id"])) - 12500) < 0.01
          and abs(fin_svc.account_balance(db.get("money_accounts", bdo["id"])) - 48000) < 0.01,
          "the Super Admin's money in and transfer move the account balances")
    page = su.get("/finance/accounts/%d" % bdo["id"]).data.decode("utf-8")
    check('id="entryForm"' in page and "Close this account" in page,
          "the Super Admin gets the money in / out form")
    r = su.post("/finance/accounts/%d/entry" % bdo["id"], data={
        "direction": "Transfer", "to_account_id": str(cash["id"]), "amount": "77.5", "entry_date": "2020-01-01",
        "reference": "KEEP-REF", "notes": "Keep this note"})
    page = r.data.decode("utf-8")
    r2 = su.post("/finance/accounts/%d/edit" % bdo["id"], data={"name": "BDO Payroll", "kind": "Bank",
                                                                "opening_balance": "-5", "notes": "Keep that"})
    check(r.status_code == 400 and all(v in page for v in (
              'value="KEEP-REF"', 'value="Keep this note"', 'value="77.5"', 'value="2020-01-01"',
              'value="Transfer" checked', 'value="%d" selected' % cash["id"]))
          and r2.status_code == 400 and b'value="BDO Payroll"' in r2.data and b'value="Keep that"' in r2.data
          and db.get("money_accounts", bdo["id"])["name"] == "BDO Savings",
          "a refused money entry or account change keeps what was typed")
for who, pw in (("finance", "finance123"), ("admin", "admin123")):
    with application.test_client() as other:
        login(other, who, pw)
        tries = [other.post("/finance/accounts/%d/entry" % cash["id"], data={
                     "direction": "out", "kind": "Withdrawal / cash out", "amount": "100"}),
                 other.post("/finance/accounts/%d/edit" % cash["id"], data={
                     "name": "Petty cash", "kind": "Cash on hand"}),
                 other.post("/finance/accounts/%d/active" % cash["id"])]
        page = other.get("/finance/accounts/%d" % cash["id"]).data.decode("utf-8")
        acc_now = db.get("money_accounts", cash["id"])
        check(all(t.status_code == 403 for t in tries) and acc_now["name"] == "Cash on hand"
              and acc_now["active"]
              and abs(fin_svc.account_balance(acc_now) - 12500) < 0.01
              and 'id="entryForm"' not in page and "View only" in page,
              "%s can't record money in / out, edit or close an account (view only)" % who)
with application.test_client() as c:
    login(c, "finance", "finance123")
    paid_before = pur_svc.po_paid(po["id"])
    c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "100", "kind": "Partial payment", "method": "Cash"})
    check(pur_svc.po_paid(po["id"]) == paid_before,
          "once accounts exist, a payment must say which account it came from")
    r = c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "12.34", "kind": "Partial payment", "method": "Check",
        "reference": "KEEP-CHK", "notes": "Keep my note", "paid_on": "2020-01-01", "account_id": str(bdo["id"])})
    page = r.data.decode("utf-8")
    check(r.status_code == 400 and pur_svc.po_paid(po["id"]) == paid_before and all(v in page for v in (
              'value="KEEP-CHK"', 'value="Keep my note"', 'value="12.34"', 'value="2020-01-01"', 'value="Check" checked',
              'value="Partial payment" checked', '<option value="%d" selected' % bdo["id"])),
          "a refused payment keeps what was typed")
    page = c.get("/ledger/%d?po=%d" % (parts["id"], po["id"])).data.decode("utf-8")
    check('name="account_id"' in page and "BDO Savings" in page,
          "the payment form offers the accounts")
    c.post("/ledger/%d/pay" % parts["id"], data={
        "po_id": str(po["id"]), "amount": "100", "kind": "Partial payment",
        "method": "Bank transfer", "account_id": str(bdo["id"])})
    check(abs(pur_svc.po_paid(po["id"]) - paid_before - 100) < 0.01
          and abs(fin_svc.account_balance(db.get("money_accounts", bdo["id"])) - 47900) < 0.01,
          "a supplier payment comes out of the account it was paid from")
    page = c.get("/finance/accounts/%d" % bdo["id"]).data.decode("utf-8")
    check("Paid " + parts["name"] in page and "Transfer to Cash on hand" in page,
          "the account statement shows the supplier payment and the transfer")
    check(c.get("/finance/accounts/%d/print" % bdo["id"]).status_code == 200,
          "the account statement prints")
    with application.test_client() as su:
        login(su, "superadmin", "super123")
        su.post("/finance/accounts/%d/active" % cash["id"])
        check(not db.get("money_accounts", cash["id"])["active"]
              and all(a["id"] != cash["id"] for a in fin_svc.active_accounts()),
              "a closed account can't be paid from")
        su.post("/finance/accounts/%d/active" % cash["id"])
    r = c.get("/dashboard")
    check(b"Payments due" in r.data, "Finance's home shows Payments due")
    c.get("/logout")
    login(c, "admin", "admin123")     # the checks below carry on as the Admin
    c.post("/purchasing/%d/delivered" % po["id"])
    check(db.get("purchase_orders", po["id"])["status"] == "Delivered",
          "PO marked delivered")
    for route in ("/purchasing/", "/requests/", "/requests/%d" % pr["id"],
                  "/approvals/", "/purchasing/%d" % po["id"]):
        check(c.get(route).status_code == 200, "%s renders" % route)

# 7d) Supplier Directory = the client's spreadsheet; item links; import;
# PR / PO supplier filtering; PO supplier details locked from the directory
import html as _html  # noqa: E402
import json as _json  # noqa: E402
import re as _re      # noqa: E402

import supplier_service as sup_svc  # noqa: E402
import xlsx as _xlsx                # noqa: E402

# (an earlier check added "Not Yet Approved Farm" by hand; it has no No.)
directory = [s for s in db.read("suppliers") if s.get("ref_no")]
by_no = {s["ref_no"]: s for s in directory}
check(len(directory) == 66 and len(by_no) == 66
      and len(db.read("suppliers")) == 67,
      "the directory is the spreadsheet's 66 suppliers (no demo suppliers)")
check(not [s for s in directory if "trimix" in (s.get("name") or "").lower()]
      and not db.query("suppliers", name="Highland Produce Traders"),
      "no demo supplier and no Trimix Butuan in the seeded directory")
metro = [s for s in directory if s["name"] == "Metro Ace Packaging Corporation"]
check(len(metro) == 2 and len({s["address"] for s in metro}) == 2,
      "both Metro Ace branches are kept, each with its own address")
check("clear goddie pouch" in by_no["36"]["materials_supplied"]
      and "white matte pouch 13x21cm" in by_no["36"]["materials_supplied"],
      "EASYHOME 168's extra item rows are merged into its items")
check(by_no["46"]["address"] == "" and by_no["4"]["tin"] == ""
      and by_no["26"]["materials_supplied"] == "",
      "'-' in the spreadsheet is stored as blank")
check(sup_svc.phone_list(by_no["3"]["phone"]) == ["0933-811-2550", "0966-866-1764", "0970-967-6621"],
      "several mobile numbers in one cell are split")
check(by_no["15"]["contact_person"] == "" and "3.7L bot." in by_no["15"]["materials_supplied"],
      "item text typed as Contact Person moved to the items")
check(by_no["7"]["supplier_type"] == "Farmer" and by_no["2"]["supplier_type"] == "Cooperative"
      and by_no["51"]["supplier_type"] == sup_svc.ONLINE and "direct" in by_no["51"]["notes"].lower(),
      "the spreadsheet's Reference is the supplier type")
honey = db.query("raw_materials", name="Raw Honey")[0]
check(by_no["1"]["id"] in sup_svc.links_by_material().get(honey["id"], set())
      and honey["supplier_id"] == by_no["1"]["id"],
      "Raw Honey is linked to VIGILIO ESCLITO, its usual supplier")
check(all(m.get("supplier_id") is None
          or m["supplier_id"] in sup_svc.links_by_material().get(m["id"], set())
          for m in db.read("raw_materials")),
      "every item's usual supplier is one of its linked suppliers")


def _sheet_rows(suppliers, extra=()):
    """The directory written back out in the spreadsheet's layout, with its
    quirks: a title row, EASYHOME's items as extra rows, '-' for blanks."""
    rows = [["SUPPLIER'S DIRECTORY"],
            ["No.", "Name", "Address", "Mobile#", "Contact Person",
             "SUPPLIER CATEGORY", "email add", "TIN", "Reference"]]
    for sp in sorted(suppliers, key=lambda x: int(x.get("ref_no") or 999)):
        items = (sp.get("materials_supplied") or "").split("; ")
        if sp.get("ref_no") != "36":
            items = ["; ".join(items)]
        rows.append([sp.get("ref_no") or "", sp["name"], sp.get("address") or "-",
                     sp.get("phone") or "", sp.get("contact_person") or "",
                     items[0], sp.get("email") or "", sp.get("tin") or "-",
                     sp.get("supplier_type") or ""])
        rows.extend([["", "", "", "", "", more, "", "", ""] for more in items[1:]])
    rows.extend(extra)
    return rows


def _super_approves(kind, title):
    """The Super Admin approves the newest waiting record of this kind and
    title; returns the request (None if there was none)."""
    waiting = [r for r in db.read("creation_requests")
               if r["kind"] == kind and r["title"] == title and r["status"] == "Pending"]
    if not waiting:
        return None
    with application.test_client() as sc:
        login(sc, "superadmin", "super123")
        sc.post("/additions/%d/approve" % waiting[-1]["id"])
    return db.get("creation_requests", waiting[-1]["id"])


def _upload_sheet(c, rows):
    data = _xlsx.write_xlsx([("Suppliers Directory", rows)])
    return c.post("/suppliers/import", data={"workbook": (io.BytesIO(data), "suppliers.xlsx")},
                  content_type="multipart/form-data")


def _confirm(c, page, **extra):
    payload = _html.unescape(_re.search(r'name="payload" value="([^"]*)"', page).group(1))
    form = {"payload": payload}
    for i, default in _re.findall(r'name="match_(\d+)" class="js-match" data-default="([^"]+)"', page):
        form["match_%s" % i] = default
    form.update(extra)
    return c.post("/suppliers/import/confirm", data=form), _json.loads(payload)


with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(c.get("/suppliers/import").status_code == 403,
          "only an Admin imports the spreadsheet")
with application.test_client() as c:
    login(c, "admin", "admin123")
    check(b"Import from Excel" in c.get("/suppliers/").data,
          "the directory offers Import from Excel to the Admin")
    before = _json.dumps(db.read("suppliers"), sort_keys=True)
    r = _upload_sheet(c, _sheet_rows(db.read("suppliers")))
    page = r.data.decode("utf-8")
    check(r.status_code == 200 and "<b>0</b> new" in page and "<b>0</b> with changes" in page
          and "<b>67</b> already the same" in page,
          "re-importing the directory's own spreadsheet finds nothing new or changed")
    _confirm(c, page)
    check(_json.dumps(db.read("suppliers"), sort_keys=True) == before,
          "confirming that import changes nothing")
    lemon_tin = by_no["3"]["tin"]
    count_before = len(db.read("suppliers"))
    extra = [["67", "Agusan Honey Farm", "Cabadbaran City", "09171234567", "Rosa Ty",
              "Honey", "", "-", "farmer"],
             ["", "", "", "", "", "honeycomb", "", "", ""],
             ["4", "Dexter Reblinca", "Buenavista , Agusan del Norte", "0910-1595-699",
              "Dexter Reblinca", "Calamansi", "", "111-222-333-00000",
              "Direct Supplier/Consolidator"]]
    rows = [r for r in _sheet_rows(db.read("suppliers")) if r[0] != "4"] + extra
    page = _upload_sheet(c, rows).data.decode("utf-8")
    check("<b>1</b> new" in page and "Fills in <b>TIN</b>" in page and "Agusan Honey Farm" in page,
          "the preview shows the new supplier and what a match fills in")
    new_i = _re.search(r'name="match_(\d+)" class="js-match" data-default="new"', page).group(1)
    _confirm(c, page, **{"category_%s" % new_i: "Raw",
                         "items_%s" % new_i: [str(honey["id"])]})
    check(not db.query("suppliers", name="Agusan Honey Farm")
          and [r for r in db.read("creation_requests")
               if r["kind"] == "supplier" and r["title"].startswith("Agusan Honey Farm")
               and r["status"] == "Pending"],
          "a new supplier from the import waits for the Super Admin, not in the directory yet")
    _super_approves("supplier", "Agusan Honey Farm (Cabadbaran City)")
    farm = db.query("suppliers", name="Agusan Honey Farm")
    check(farm and not farm[0]["approved"] and farm[0]["supplier_type"] == "Farmer"
          and farm[0]["materials_supplied"] == "Honey; honeycomb"
          and farm[0]["phone"] == "0917-123-4567",
          "once approved it joins the directory off the Approved Supplier List, cleaned up the same way")
    check(farm and farm[0]["id"] in sup_svc.links_by_material().get(honey["id"], set()),
          "the item link ticked on the preview is saved")
    check(db.get("suppliers", by_no["4"]["id"])["tin"] == "111-222-333-00000"
          and len(db.read("suppliers")) == count_before + 1,
          "a matched row fills in a blank field and is not added twice")
    rows = [r for r in _sheet_rows(db.read("suppliers")) if r[0] != "3"]
    rows.append(["3", by_no["3"]["name"], by_no["3"]["address"], by_no["3"]["phone"],
                 by_no["3"]["contact_person"], "Lemon", "", "999-999-999-00000",
                 "Direct Supplier/Consolidator"])
    page = _upload_sheet(c, rows).data.decode("utf-8")
    i3 = _re.search(r'name="match_(\d+)" class="js-match" data-default="%d"' % by_no["3"]["id"], page).group(1)
    check("<b>TIN</b> differs" in page, "a field that differs is shown as a conflict")
    _confirm(c, page)
    check(db.get("suppliers", by_no["3"]["id"])["tin"] == lemon_tin,
          "a conflict keeps the directory's value unless the file's is chosen")
    _confirm(c, page, **{"use_%s_tin" % i3: "file"})
    check(db.get("suppliers", by_no["3"]["id"])["tin"] == "999-999-999-00000",
          "choosing the file's value updates the directory")
    db.update("suppliers", by_no["3"]["id"], {"tin": lemon_tin})
    # The supplier form: a second branch of the same name is allowed.
    before_reqs = len(db.read("creation_requests"))
    c.post("/suppliers/new", data={"name": "Metro Ace Packaging Corporation",
                                   "category": "Packing", "address": "Davao City"})
    check(len(db.read("creation_requests")) == before_reqs,
          "a supplier already in the directory (same name and address) is refused")
    c.post("/suppliers/new", data={"name": "Metro Ace Packaging Corporation",
                                   "category": "Packing", "address": "Butuan City",
                                   "supplier_type": "Retailer",
                                   "phone": "0917 111 2222\n0918-333-4444",
                                   "material_ids": [str(honey["id"])]})
    check(len(db.query("suppliers", name="Metro Ace Packaging Corporation")) == 2,
          "the Admin's new supplier is not in the directory before it is approved")
    _super_approves("supplier", "Metro Ace Packaging Corporation (Butuan City)")
    metro = db.query("suppliers", name="Metro Ace Packaging Corporation")
    check(len(metro) == 3, "the same name is refused at the same address, allowed for a new branch")
    branch = [m for m in metro if m["address"] == "Butuan City"][0]
    check(branch["phone"] == "0917-111-2222 / 0918-333-4444" and branch["supplier_type"] == "Retailer"
          and branch["id"] in sup_svc.links_by_material().get(honey["id"], set()),
          "the supplier form saves the type, several numbers and the catalog items")
    page = c.get("/suppliers/%d" % branch["id"]).data.decode("utf-8")
    check("Retailer" in page and "Raw Honey" in page and "0918-333-4444" in page,
          "the supplier page shows its type, catalog items and numbers")
    c.post("/suppliers/%d/edit" % branch["id"], data={
        "name": branch["name"], "category": "Packing", "address": "Butuan City",
        "supplier_type": "Retailer"})
    check(branch["id"] not in sup_svc.links_by_material().get(honey["id"], set()),
          "unticking an item on the supplier form removes the link")
    page = c.get("/suppliers/?type=Farmer").data.decode("utf-8")
    # The directory is a card table filtered in the browser: a Type filter,
    # and each row carries its type (INDAY is a farmer, Tengjia isn't).
    import re as _re
    check('data-ct-filter="data-type"' in page
          and _re.search(r'data-search="[^"]*inday[^"]*"[^>]*data-type="Farmer"', page)
          and not _re.search(r'data-search="[^"]*tengjia[^"]*"[^>]*data-type="Farmer"', page),
          "the list filters by supplier type")
    page = c.get("/suppliers/print").data.decode("utf-8")
    check("Farmer" in page and "Cooperative" in page, "the printed directory shows the supplier type")

# PR: pick-only, approved suppliers, and only the item's suppliers
blocked = db.insert("suppliers", {"name": "Not On The List Shop", "category": "Raw",
                                  "approved": False, "created_at": services.now_iso()})
sup_svc.set_supplier_items(blocked["id"], [honey["id"]])
tengjia = by_no["13"]
vigilio = by_no["1"]


def _honey_pr(c, supplier_id, typed=""):
    before = len(db.read("purchase_requests"))
    c.post("/requests/new", data={
        "department": "Production", "purpose": "Honey for the next run",
        "requested_by_name": "Aldren Ocate", "material_id": [str(honey["id"])],
        "description": ["Raw Honey"], "purpose_use": [""], "qty": ["20"],
        "unit": ["kg"], "est_unit_cost": ["400"], "preferred_supplier": [typed],
        "preferred_supplier_id": [str(supplier_id) if supplier_id else ""],
        "budget_category": ["Raw materials"], "remark": [""]})
    return len(db.read("purchase_requests")) > before


with application.test_client() as c:
    login(c, "production", "prod123")
    page = c.get("/requests/new").data.decode("utf-8")
    opts = _json.loads(_html.unescape(_re.search(
        r'<script type="application/json" id="supplierOptions">(.*?)</script>', page, _re.S).group(1)))
    vig = [o for o in opts if o["v"] == vigilio["id"]]
    check(vig and honey["id"] in vig[0]["d"]["items"]
          and not [o for o in opts if o["v"] == blocked["id"]],
          "the PR's supplier list has approved suppliers only, each with the items it supplies")
    check(not _honey_pr(c, blocked["id"], "Not On The List Shop"),
          "a PR refuses a supplier that isn't approved")
    check(not _honey_pr(c, tengjia["id"], tengjia["name"]),
          "a PR refuses a supplier that doesn't supply the picked item")
    check(_honey_pr(c, vigilio["id"], vigilio["name"]),
          "a PR accepts a supplier of the picked item")
    honey_pr = db.read("purchase_requests")[-1]
for _u, _p in (("admin", "admin123"), ("superadmin", "super123")):
    with application.test_client() as c:
        login(c, _u, _p)
        c.post("/approvals/%d" % honey_pr["id"], data={"action": "approve"})

# PO: filtered by the ticked items, and the directory's details are locked
db.update("suppliers", vigilio["id"], {"tin": ""})
vigilio = db.get("suppliers", vigilio["id"])
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/purchasing/new?request_id=%d" % honey_pr["id"]).data.decode("utf-8")
    check(vigilio["name"] in page and 'data-material="%d"' % honey["id"] in page
          and "Supplier type" in page and "Quotation / invoice no." in page,
          "the PO form suggests the PR's supplier and knows each line's item")
    check('id="supplier_address" name="supplier_address"' in page
          and _re.search(r'id="supplier_address"[^>]*readonly', page)
          and not _re.search(r'id="supplier_tin"[^>]*readonly', page),
          "a detail the directory has is locked; a blank one stays open")

    def _po(supplier_id, **fields):
        data = {"request_id": honey_pr["id"], "supplier_id": str(supplier_id),
                "po_date": services.today_iso(), "payment_terms": "Cash on delivery",
                "pr_item_id": ["1"], "include": ["1"], "qty": ["20"], "unit": ["kg"],
                "unit_price": ["400"]}
        data.update(fields)
        before = len(db.read("purchase_orders"))
        c.post("/purchasing/new?request_id=%d" % honey_pr["id"], data=data)
        return db.read("purchase_orders")[-1] if len(db.read("purchase_orders")) > before else None

    check(_po(tengjia["id"]) is None,
          "the server refuses a PO supplier that supplies none of the items")
    honey_po = _po(vigilio["id"], supplier_address="Fake Street 1",
                   supplier_contact="0000", supplier_contact_person="Somebody Else",
                   supplier_type="Retailer", supplier_tin="123-456-789-00000",
                   supplier_reference="Q-2026-77", save_to_directory="1")
    check(honey_po and honey_po["supplier_address"] == vigilio["address"]
          and honey_po["supplier_contact_person"] == vigilio["contact_person"]
          and honey_po["supplier_type"] == vigilio["supplier_type"]
          and vigilio["phone"] in honey_po["supplier_contact"],
          "the server takes locked supplier details from the directory, not the form")
    check(honey_po and honey_po["supplier_tin"] == "123-456-789-00000"
          and honey_po["supplier_reference"] == "Q-2026-77"
          and db.get("suppliers", vigilio["id"])["tin"] == "123-456-789-00000"
          and db.get("suppliers", vigilio["id"])["address"] == vigilio["address"],
          "a detail typed in a blank field is kept, and saved to the directory when asked")
    page = c.get("/purchasing/%d/print" % honey_po["id"]).data.decode("utf-8")
    check("Supplier type" in page and vigilio["supplier_type"] in page
          and "Quotation / invoice no." in page and "Q-2026-77" in page,
          "the printed PO shows the supplier type and the quotation / invoice no.")
    c.post("/purchasing/%d/cancel" % honey_po["id"])
    db.update("suppliers", vigilio["id"], {"tin": ""})
    page = c.get("/purchasing/new?request_id=%d" % honey_pr["id"]).data.decode("utf-8")
    check(_re.search(r'id="supplier_contact_person"[^>]*readonly', page)
          and 'value="123-456-789-00000"' in page,
          "a PO restarted from a cancelled one is locked too, keeping what was typed in blank fields")
    check('name="other_fees"' in page and 'name="other_fees_note"' in page
          and 'value="NON VAT"' in page and 'id="vat_amount"' in page,
          "the PO totals step has other / misc. fees and VAT / NON VAT with the VAT amount")
    vat_po = _po(vigilio["id"], vat_type="VAT", vat_rate="12", discount="100",
                 other_fees="50", other_fees_note="Handling fee")
    check(vat_po and vat_po["vat_type"] == "VAT" and abs(vat_po["tax"] - 948) < 0.01
          and vat_po["other_fees"] == 50 and vat_po["other_fees_note"] == "Handling fee"
          and abs(vat_po["grand_total"] - (8000 - 100 + 50 + 948)) < 0.01,
          "VAT is worked out on the items after the discount; other fees add to the total")
    page = c.get("/purchasing/%d/print" % vat_po["id"]).data.decode("utf-8")
    check("Other / misc. fees (Handling fee)" in page and "VAT (12%)" in page,
          "the printed PO shows the other fees and the VAT")
    c.post("/purchasing/%d/cancel" % vat_po["id"])
    zero_po = _po(vigilio["id"], vat_type="VAT", vat_rate="0")
    check(zero_po and zero_po["vat_type"] == "NON VAT" and zero_po["tax"] == 0
          and zero_po["grand_total"] == 8000,
          "a VAT rate of 0 is recorded as NON VAT")
    page = c.get("/purchasing/%d/print" % zero_po["id"]).data.decode("utf-8")
    check("NON VAT" in page, "the printed PO says NON VAT")
    c.post("/purchasing/%d/cancel" % zero_po["id"])
    non_po = _po(vigilio["id"], vat_type="NON VAT", vat_rate="12")
    check(non_po and non_po["vat_type"] == "NON VAT" and non_po["tax"] == 0,
          "choosing NON VAT ignores a rate left in the box")
    c.post("/purchasing/%d/cancel" % non_po["id"])

# 7e) New records: only the Admin adds an employee, supplier, material or
# supply; the Super Admin approves; only then is it part of the system.
for _u, _p in (("receiving", "recv123"), ("production", "prod123"), ("superadmin", "super123")):
    with application.test_client() as c:
        login(c, _u, _p)
        check(c.get("/suppliers/new").status_code == 403
              and c.get("/additions/new/employee").status_code in (403,)
              and c.get("/additions/new/material").status_code == 403,
              "%s can't add new records (only the Admin can)" % _u)
with application.test_client() as c:
    login(c, "production", "prod123")
    before = len(db.read("raw_materials"))
    c.post("/catalog/materials", data={"name": "Sneaky Item", "category": "raw",
                                       "unit": "kg"})
    check(len(db.read("raw_materials")) == before
          and not [r for r in db.read("creation_requests") if r["title"] == "Sneaky Item"],
          "the catalog page no longer lets a team head add a material")
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/additions/").data.decode("utf-8")
    check("Add new employee" in page and "Add supplier" in page and "Add new material" in page
          and "Add new supply" in page, "the Admin's New Records page offers all four")
    for route in ("/additions/new/employee", "/additions/new/material", "/additions/new/supply"):
        check(c.get(route).status_code == 200, "%s renders" % route)
    c.post("/additions/new/employee", data={
        "first_name": "Rosalie", "middle_name": "Cruz", "last_name": "Batobalonos",
        "position": "Packing Staff", "department": "Packing", "employee_no": "AFP-E-099"})
    emp_req = db.read("creation_requests")[-1]
    check(emp_req["kind"] == "employee" and emp_req["status"] == "Pending"
          and not db.query("employees", name="Rosalie Cruz Batobalonos"),
          "a new employee waits for approval and is not on the list yet")
    _page = c.get("/requests/new").data.decode("utf-8")
    _emps = _re.search(r'id="employeeOptions">(.*?)</script>', _page, _re.S).group(1)
    check("Batobalonos" not in _emps,
          "a waiting employee is not offered on purchase requests")
    c.post("/additions/%d/approve" % emp_req["id"])
    check(db.get("creation_requests", emp_req["id"])["status"] == "Pending",
          "the Admin can't approve their own new record")
    c.post("/additions/new/material", data={
        "name": "Moringa Seeds", "category": "raw", "subcategory": "Raw materials",
        "unit": "kg", "track_mode": "weight", "reorder_level": "2", "unit_cost": "300"})
    mat_req = db.read("creation_requests")[-1]
    tengjia_id = db.query("suppliers", ref_no="13")[0]["id"]
    c.post("/additions/new/supply", data={
        "name": "Square Bottle 500 mL", "category": "packaging", "subcategory": "Jars / Bottles",
        "unit": "pc", "track_mode": "piece", "reorder_level": "100", "unit_cost": "14",
        "supplier_id": str(tengjia_id)})
    sup_req = db.read("creation_requests")[-1]
    before = len(db.read("creation_requests"))
    c.post("/additions/new/supply", data={
        "name": "square bottle 500 ml", "category": "packaging", "unit": "pc"})
    check(len(db.read("creation_requests")) == before,
          "the same new item can't be sent twice while it waits")
    c.post("/additions/new/supply", data={"name": "Hexagonal Jar 250 mL",
                                          "category": "packaging", "unit": "pc"})
    check(len(db.read("creation_requests")) == before,
          "an item already on the materials list is refused")
    c.post("/catalog/materials", data={"name": "Glass Dropper 30 mL", "category": "packaging",
                                       "unit": "pc", "track_mode": "piece"})
    drop_req = db.read("creation_requests")[-1]
    check(drop_req["title"] == "Glass Dropper 30 mL" and drop_req["kind"] == "supply"
          and not db.query("raw_materials", name="Glass Dropper 30 mL"),
          "adding on the catalog page sends the item for approval too")
    c.post("/additions/%d/withdraw" % drop_req["id"])
    check(db.get("creation_requests", drop_req["id"])["status"] == "Withdrawn",
          "the Admin can withdraw a record that is still waiting")
    check(not db.query("raw_materials", name="Moringa Seeds")
          and not db.query("raw_materials", name="Square Bottle 500 mL"),
          "waiting materials and supplies are not on the materials list")
admin_id = db.query("users", username="admin")[0]["id"]
with application.test_client() as c:
    login(c, "superadmin", "super123")
    page = c.get("/approvals/").data.decode("utf-8")
    check("New records waiting for your approval" in page and "Rosalie Cruz Batobalonos" in page
          and "Moringa Seeds" in page, "the Super Admin's approvals list the new records")
    check("Rosalie Cruz Batobalonos" in c.get("/employees/").data.decode("utf-8"),
          "the Employees page shows the employee waiting for approval")
    check(c.get("/additions/%d" % emp_req["id"]).status_code == 200, "a new record's page renders")
    c.post("/additions/%d/approve" % emp_req["id"])
    emp = db.query("employees", name="Rosalie Cruz Batobalonos")
    check(emp and emp[0]["department"] == "Packing"
          and db.get("creation_requests", emp_req["id"])["status"] == "Approved"
          and db.get("creation_requests", emp_req["id"])["record_id"] == emp[0]["id"],
          "approving the employee adds them to the list")
    c.post("/additions/%d/reject" % mat_req["id"], data={"reason": ""})
    check(db.get("creation_requests", mat_req["id"])["status"] == "Pending",
          "a rejection needs a reason")
    c.post("/additions/%d/reject" % mat_req["id"], data={"reason": "Use the existing Moringa item"})
    check(db.get("creation_requests", mat_req["id"])["status"] == "Rejected"
          and not db.query("raw_materials", name="Moringa Seeds"),
          "a rejected material is never added")
    c.post("/additions/%d/approve" % sup_req["id"])
    bottle = db.query("raw_materials", name="Square Bottle 500 mL")
    check(bottle and bottle[0]["category"] == "packaging" and bottle[0]["stock_qty"] == 0
          and bottle[0]["supplier_id"] == tengjia_id
          and tengjia_id in sup_svc.links_by_material().get(bottle[0]["id"], set()),
          "an approved supply joins the materials list, linked to its usual supplier, with no stock")
    c.post("/additions/%d/approve" % sup_req["id"])
    check(len(db.query("raw_materials", name="Square Bottle 500 mL")) == 1,
          "approving twice adds it only once")
    check(c.get("/additions/?show=all").status_code == 200, "/additions/?show=all renders")
mine = [n["message"] for n in db.read("notifications") if n.get("user_id") == admin_id]
check(any("Approved: employee Rosalie" in m for m in mine)
      and any("Rejected: raw material Moringa Seeds" in m and "existing Moringa" in m for m in mine),
      "the Admin is told when a record is approved or rejected")

# 8) Module 5 — sales uploads and reports
# A made-up Shopify CSV goes through the whole flow (upload → preview → save
# → re-upload), so this runs anywhere.  The checks against the real
# marketplace exports run only where those files are present: they hold
# customer data and are kept out of the repository.
SHOPIFY_CSV = (
    "Name,Created at,Financial Status,Lineitem quantity,Lineitem name,"
    "Lineitem price,Lineitem sku,Lineitem discount,Billing Name,"
    "Shipping Province\n"
    "#1001,2026-10-12 10:00:00 +0800,paid,2,Moringa Powder 100g,150,,0,"
    "Ana,Agusan del Norte\n"
    "#1002,2026-10-13 11:00:00 +0800,refunded,1,Pure Honey 250ml,399,,0,"
    "Ben,Cebu\n")
HAVE_EXPORTS = all(os.path.exists(os.path.join(_SALES, n))
                   for n in ("shopee.xlsx", "lazada.xlsx", "tiktok.xlsx"))


def upload(client, platform, name, content):
    """Upload a file and confirm its preview; returns (redirect, preview page)."""
    r = client.post("/platforms/upload", data={
        "platform": platform, "source": "upload",
        "workbook": (io.BytesIO(content), name)},
        content_type="multipart/form-data")
    loc = r.headers.get("Location", "")
    page = client.get(loc) if loc else None
    if loc:
        filename = loc.split("file=")[1].split("&")[0]
        template = [t for t in ps.all_templates() if t["platform"] == platform][0]
        client.post("/platforms/upload/preview", data={
            "file": filename, "platform": platform,
            "template_id": template["id"]})
    return r, page


with application.test_client() as c:
    login(c, "marketing", "market123")
    r, preview = upload(c, "Shopify", "shopify-orders.csv", SHOPIFY_CSV.encode())
    check(r.status_code == 302 and preview is not None
          and preview.status_code == 200 and b"Shopify" in preview.data,
          "upload goes to a preview that recognises the platform")
    rows = [x for x in db.read("platform_sales") if x["platform"] == "Shopify"]
    check(len(rows) == 2 and rows[0]["net_amount"] == 300
          and rows[0]["product_id"], "Shopify CSV saved and matched to the catalog")
    check(rows[1]["status_group"] == "Returned", "a refunded order is not a sale")
    before = len(db.read("platform_sales"))
    r, preview = upload(c, "Shopify", "shopify-orders.csv", SHOPIFY_CSV.encode())
    check(b"already uploaded" in preview.data
          and len(db.read("platform_sales")) == before,
          "re-uploading the same export adds nothing twice")
    report = ps.sales_report(grain="month")
    check(report["kpis"]["orders"] > 0 and report["periods"],
          "monthly sales report has periods and orders")
    r = c.get("/platforms/export.csv?grain=week")
    check(r.status_code == 200 and b"Total" in r.data,
          "weekly report downloads as CSV")
    for view in ("overview", "periods", "products", "orders", "uploads"):
        check(c.get("/platforms/?view=%s&range=all" % view).status_code == 200,
              "sales report view: %s" % view)

    if HAVE_EXPORTS:
        check(any(x["platform"] == "Shopee" for x in db.read("platform_sales")),
              "sample exports were imported on first run")
        shopee = [x for x in db.read("platform_sales") if x["platform"] == "Shopee"]
        check(abs(sum(x["net_amount"] for x in shopee) - 46424.0) < 0.01,
              "Shopee lines use the line subtotal, not the repeated order total")
        tiktok = [x for x in db.read("platform_sales") if x["platform"] == "TikTok"]
        check(any(x["status_group"] == "Adjustment" for x in tiktok),
              "TikTok tax lines count as adjustments, not sales")
    else:
        print("SKIP checks on the sample exports (sales-platform/*.xlsx not "
              "present — they are kept out of git)")

# 8b) Module 3, production records, facility records — pages and rules
import assets_service      # noqa: E402
import facility_service    # noqa: E402
import production_service  # noqa: E402

PAGES = {
    "assets": ["/assets/", "/assets/move", "/assets/new", "/assets/movements",
               "/assets/print/inventory", "/assets/1", "/assets/1/log",
               "/supplies/", "/supplies/move", "/supplies/count",
               "/supplies/report", "/supplies/movements",
               "/facility/sanitation", "/facility/sanitation/new",
               "/facility/sanitation/print", "/facility/pest",
               "/facility/pest/print", "/suppliers/",
               "/suppliers/print"],     # (adding a supplier is the Admin's)
    "production": ["/production/", "/production/batch/new", "/production/batch/1",
                   "/production/batch/1/print", "/production/daily-report",
                   "/production/daily-report?view=day&all=1",
                   "/production/retention", "/production/retention/new",
                   "/production/retention/print"],
}
for user, pw in (("assets", "assets123"), ("production", "prod123")):
    with application.test_client() as c:
        login(c, user, pw)
        bad = [u for u in PAGES[user] if c.get(u).status_code != 200]
        if user == "assets":   # this month is done in the demo -> opens it
            r = c.get("/facility/pest/new")
            bad += [] if r.status_code in (200, 302) else ["/facility/pest/new"]
        check(not bad, "%s pages render (%s)" % (user, ", ".join(bad) or "all"))

# Equipment OUT then back IN, every move recorded.
heat_gun = db.query("assets", item_no="AFP-023")[0]
out_before = heat_gun.get("qty_out") or 0
move, err = assets_service.record_movement(
    heat_gun["id"], "OUT", assets_service.OUT_BORROWED, 1, person="Packing team",
    destination="Packing Area", user_id=1, notify=False)
check(not err and db.get("assets", heat_gun["id"])["qty_out"] == out_before + 1,
      "equipment OUT is recorded and counted as out")
move, err = assets_service.record_movement(
    heat_gun["id"], "IN", assets_service.IN_RETURNED, 1, person="Packing team",
    user_id=1, notify=False)
check(not err and db.get("assets", heat_gun["id"])["qty_out"] == out_before,
      "equipment IN brings it back")
check(len(db.query("asset_movements", asset_id=heat_gun["id"])) >= 2,
      "every equipment movement is logged")

# Supplies: an OUT can never exceed what is on hand.
tape_before, tape = stock("Packaging Tape")
_, err = assets_service.record_supply_movement(
    tape["id"], "OUT", tape_before + 1, assets_service.SUPPLY_OUT_REASONS[1],
    person="Packing", user_id=1, notify=False)
check(bool(err), "supply OUT larger than stock is refused")
_, err = assets_service.record_supply_movement(
    tape["id"], "OUT", 2, assets_service.SUPPLY_OUT_REASONS[1], person="Packing",
    user_id=1, notify=False)
check(not err and abs(services.current_stock("material", tape["id"])
                      - (tape_before - 2)) < 0.001, "supply OUT reduces stock")
report = assets_service.month_end_report("packaging", services.this_month())
check(bool(report), "month-end report builds")

# Recipes: one resolver, measured batches, amounts never guessed as 0.
import settings_service       # noqa: E402
import upgrades               # noqa: E402


def recipe_row(product_name, material_name, qty=1):
    """One material's row of what ``qty`` pieces take."""
    product = db.query("products", name=product_name)[0]
    return next(r for r in services.requirements_for(product["id"], qty)
                if r["material_name"] == material_name)


check(settings_service.get("data_version") == upgrades.LATEST
      and settings_service.honey_kg_per_liter() == 1.4,
      "a fresh install is seeded in its final state (nothing to upgrade)")
check(len(services.active_products()) == 22
      and all(p.get("active") in (True, False) for p in db.read("products")),
      "22 products are made now, and every product says so")
check(all(services.RecipeFacts().lines(p["id"]) and p.get("recipe_yield")
          for p in services.active_products()),
      "every product made now has a measured recipe")
check(abs(recipe_row("Pure Honey 3.7 Liter", "Raw Honey")["required"] - 5.18) < 1e-6
      and abs(recipe_row("Pure Honey 100 mL", "Raw Honey", 200)["required"] - 28) < 1e-6,
      "honey in liters becomes kilos (a 3.7 L gallon takes 5.18 kg)")
_, err = settings_service.save("honey_kg_per_liter", "14", 1)
_ok, _ = settings_service.save("honey_kg_per_liter", "1.42", 1)
check(err and _ok == 1.42
      and abs(recipe_row("Pure Honey 1 Liter", "Raw Honey")["required"] - 1.42) < 1e-6,
      "changing how much a liter of honey weighs changes every recipe at once")
settings_service.save("honey_kg_per_liter", "1.4", 1)
check(services.parse_size("3.7 Liter") == (3700.0, "mL")
      and services.parse_size("1 kg") == (1000.0, "g")
      and services.parse_size("1 container") == (None, ""), "sizes are read as mL or g")

# A box is as big as receiving counted it.
_lem = recipe_row("Honey Lemon Ginger Concentrate 300 mL", "Lemon", 83)
_pack = services.pack_size(_lem["material_id"])
check(_pack and abs(_lem["required"] - 1.5 * _pack["qty"]) < 1e-6
      and _pack["ref"] in _lem["source"], "1.5 boxes of lemon are counted with the latest delivery")
_box_po = db.insert("purchase_orders", {"po_no": "PO-PACK-T", "status": "Approved", "items": [
    {"line_no": 1, "material_id": _lem["material_id"], "qty": 999, "unit": "pc"}]})
_box_d = db.insert("receiving_batches", {"ref_no": "MRR-PACK-T", "received_date": "2098-01-01"})
_box_b = db.insert("receiving_boxes", {
    "batch_id": _box_d["id"], "material_id": _lem["material_id"], "unit": "pc",
    "declared_qty": 999, "good_qty": 999, "status": services.BOX_ACCEPTED,
    "acceptance_status": "ACCEPTED", "po_id": _box_po["id"], "po_line_no": 1})
check(services.box_status(_box_b) == services.BOX_ACCEPTED
      and services.pack_size(_lem["material_id"]) == _pack,
      "a delivery typed in as one box holding the whole order doesn't set the box size")
_box_b2 = db.insert("receiving_boxes", dict(
    {k: v for k, v in _box_b.items() if k != "id"}, declared_qty=130, good_qty=130))
db.update("receiving_boxes", _box_b["id"], {"declared_qty": 110, "good_qty": 110})
check((services.pack_size(_lem["material_id"]) or {}).get("qty") == 120
      and services.pack_size(_lem["material_id"])["ref"] == "MRR-PACK-T",
      "otherwise it is the average per box of the latest accepted delivery")
for _t, _i in (("receiving_boxes", _box_b["id"]), ("receiving_boxes", _box_b2["id"]),
               ("receiving_batches", _box_d["id"]), ("purchase_orders", _box_po["id"])):
    db.delete(_t, _i)

# An amount nobody knows is "needed", never 0: a sack was never received.
_calp = db.query("products", name="Calamansi Powder 100 g")[0]
_peel = recipe_row("Calamansi Powder 100 g", "Calamansi Peel Powder (bulk)", 10)
check(_peel["ask"] and _peel["required"] is None and _peel["shortfall"] is None
      and not services.can_produce(_calp["id"], 1),
      "an unknown amount is not 0, and doesn't count as enough stock")
check(services.recipe_unit_cost(_calp["id"])[1]
      and services.recipe_unit_cost(db.query("products", name="Pure Corn Coffee 150 g")[0]["id"])[1]
      and not services.recipe_unit_cost(db.query("products", name="Pure Honey 250 mL")[0]["id"])[1],
      "a missing amount or price makes the recipe's cost incomplete")
_old_line = {"product_id": _calp["id"], "material_id": _lem["material_id"], "qty_per_unit": 3}
check(services.line_qty_per_unit(_old_line) == (3.0, ""),
      "a recipe line from before batches keeps its amount per piece")

# Archived products: out of the makers' lists, still sold while stock lasts.
_rfh = db.query("products", name="RFH with Comb 250 mL")[0]
_vin = next(p for p in db.read("products") if p.get("sku") == "HV-250")
db.update("products", _rfh["id"], {"stock_qty": 5.0})
with application.test_client() as c:
    login(c, "production", "prod123")
    _start = c.get("/production/batch/new").data.decode("utf-8").split("<template", 1)[0]
    _ask = c.get("/requests/new/production").data.decode("utf-8")
    check("Pure Honey 250 mL" in _start and "RFH with Comb 250 mL" not in _start
          and "Pure Honey 250 mL" in _ask and "RFH with Comb 250 mL" not in _ask,
          "an archived product can't be picked for a batch or an ingredient request")
    check("RFH with Comb 250 mL (no longer made)" in c.get("/products-in-out/move?direction=OUT").data.decode("utf-8")
          and _vin["name"] not in c.get("/products-in-out/move?direction=OUT").data.decode("utf-8")
          and _vin["name"] in c.get("/products-in-out/move?direction=IN").data.decode("utf-8"),
          "stock left of it can go OUT; one with none left can only come back IN")
    check(c.post("/catalog/product/%d/archive" % _honey["id"]).status_code == 403
          and c.post("/catalog/product/%d/restore" % _rfh["id"]).status_code == 403
          and services.is_active(db.get("products", _honey["id"])),
          "the Production Team Head can't archive or restore a product")
    c.post("/catalog/", data={"id": _honey["id"], "name": _honey["name"], "price": "1"})
    check(db.get("products", _honey["id"]) == dict(db.get("products", _honey["id"]),
                                                   price=_honey["price"], sku=_honey["sku"],
                                                   family=_honey["family"], active=True),
          "nor set a price; fields that weren't sent keep their value")
_, err = production_service.start_batch(
    1, _rfh["id"], 2, services.today_iso(), "", services.today_iso() + "T08:00",
    production_service.default_dispensing(_rfh["id"], 2), ["MIXING"])
check(err and "archived" in err, "a batch of an archived product is refused")
with application.test_client() as c:
    login(c, "service", "service123")
    _page = c.get("/orders/new").data.decode("utf-8")
    check("RFH with Comb 250 mL (no longer made)" in _page and _vin["name"] not in _page,
          "a customer order can still take the stock left of an archived product")
_, err = services.create_sales_order(db.read("customers")[0]["id"],
                                     [{"product_id": _vin["id"], "qty": 1}])
check(bool(err), "but not one with none left")
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/catalog/product/%d/archive" % _calp["id"])
    _gone = db.get("products", _calp["id"])
    _page = c.get("/catalog/").data.decode("utf-8")
    c.post("/catalog/product/%d/restore" % _calp["id"])
    check(_gone["active"] is False and "Archived products" in _page
          and db.get("products", _calp["id"])["active"] is True,
          "an admin archives a product and restores it")
    r = c.post("/catalog/", data={"name": "Pure Honey 750 mL", "sku": "PH-750", "unit": "jar",
                                  "size_qty": "0.75", "size_unit": "L", "family": "Pure Honey",
                                  "product_group": "Honey Products", "price": "820"})
    _new = db.query("products", sku="PH-750")[0]
    check(r.headers.get("Location", "").endswith("/catalog/product/%d/bom" % _new["id"])
          and _new["active"] is True and _new["price"] == 820 and _new["size_qty"] == 750
          and _new["size_unit"] == "mL" and c.get("/catalog/product/%d/bom" % _new["id"]).status_code == 200,
          "adding a product with its price and size goes straight to its recipe")
    c.post("/catalog/", data={"name": "Another", "sku": "ph-750"})
    c.post("/catalog/", data={"name": "pure honey 750 ml", "sku": "X"})
    check(len(db.query("products", sku="X")) == 0 and len(db.query("products", name="Another")) == 0,
          "a name or SKU already used is refused")
    _raw_h, _jar = stock("Raw Honey")[1], stock("Hexagonal Jar 500 mL")[1]
    _recipe = {"recipe_yield": "10", "recipe_note": "Test batch",
               "i_material_id": [_raw_h["id"], ""], "i_qty": ["7.5", ""], "i_unit": ["L", ""],
               "i_when": ["", ""], "p_material_id": [_jar["id"]], "p_qty": ["1"]}
    c.post("/catalog/product/%d/bom" % _new["id"], data=_recipe)
    check(abs(recipe_row("Pure Honey 750 mL", "Raw Honey", 4)["required"] - 4.2) < 1e-6
          and recipe_row("Pure Honey 750 mL", "Hexagonal Jar 500 mL", 4)["required"] == 4,
          "a recipe is saved as one batch (7.5 L for 10 jars), packaging per piece")
    for _bad, _why in ((dict(_recipe, recipe_yield="0"), "without a batch size"),
                       (dict(_recipe, i_material_id=[_raw_h["id"], _raw_h["id"]], i_qty=["1", "2"]),
                        "with a material twice"),
                       (dict(_recipe, i_qty=["", ""]), "with an amount left out"),
                       (dict(_recipe, i_material_id=[stock("Ginger")[1]["id"], ""]), "with ginger in liters")):
        c.post("/catalog/product/%d/bom" % _new["id"], data=_bad)
        check(abs(recipe_row("Pure Honey 750 mL", "Raw Honey", 4)["required"] - 4.2) < 1e-6,
              "a recipe %s is refused" % _why)
    _cost = _raw_h["unit_cost"]
    c.post("/catalog/materials", data={"id": _raw_h["id"], "name": "Raw Honey"})
    c.post("/catalog/materials", data={"id": _raw_h["id"], "name": "Raw Honey", "unit_cost": "",
                                       "stock_qty": "", "reorder_level": ""})
    check(_cost > 0 and db.get("raw_materials", _raw_h["id"]) == _raw_h,
          "editing a material never blanks the cost, stock or supplier that wasn't sent")
    _page = c.get("/catalog/materials").data.decode("utf-8")
    check("no price yet" in _page and "made from leftovers" in _page,
          "a material without a price says so; a by-product has none")
    check("s.__syncTypable()" in _page, "the supplier box of the edit dialog shows the supplier of that material")
    _page = c.post("/catalog/materials", data={"id": _raw_h["id"], "name": "Ginger", "reorder_level": "77"})
    check(_page.status_code == 400 and b'"reorder_level": "77"' in _page.data
          and db.get("raw_materials", _raw_h["id"]) == _raw_h, "a refused change of a material keeps what was typed")
    _page = c.post("/catalog/", data={"id": "", "name": "Kept Name 1 mL", "sku": "ph-250", "family": "Kept Family"})
    check(_page.status_code == 400 and b"already used by" in _page.data and b'"name": "Kept Name 1 mL"' in _page.data
          and b'"family": "Kept Family"' in _page.data and not db.query("products", name="Kept Name 1 mL"),
          "a refused product keeps what was typed")
    check(c.get("/catalog/product/%d/bom" % _rfh["id"]).status_code == 200
          and services.save_recipe(_rfh["id"], 1, [{"material_id": _raw_h["id"], "qty": 1}])[1],
          "an archived product's recipe can be read, not changed")
services.set_product_active(_new["id"], False)
check(services._to_float(_new["stock_qty"]) == 0 and _new["id"] not in {p["id"] for p in services.sellable_products()},
      "archived without stock: gone from every picker")
db.update("products", _rfh["id"], {"stock_qty": _rfh["stock_qty"]})
_hig = {p.get("variant"): p["id"] for p in db.query("products", family="Honey Infused Ginger")}
check(ps._match_product("", "Infused Ginger 300ml") == _hig["300 mL"]
      and ps._match_product("", "Infused Ginger 200ml") == _hig["200 mL"]
      and ps._match_product("", "Infused Ginger") == _hig["200 mL"]
      and ps._match_product("HIG-1L", "anything") == _hig["1 Liter"],
      "marketplace sales match the SKU, then the size (even archived), then what is made now")

# Honey for boxes: a PO line of a material measured by the box starts blank.
with application.app_context():
    with application.test_request_context():
        from flask import render_template as _rt
        _card = _rt("receiving/_po_lines.html", submitted={}, conditions=[], track_labels={},
                    po_lines=[{"line_no": 1, "material_id": _lem["material_id"], "qty": 300,
                               "remaining": 300, "unit": "pc", "description": "Lemon"}],
                    materials=services.purchasable_materials(), categories=services.MATERIAL_CATEGORIES,
                    category_of=services.material_category, is_honey=services.is_honey_material,
                    pack_measured=services.pack_measured_materials())
check('value="300"' not in _card and "Count what is in one" in _card,
      "receiving lemon on a PO: the quantity per box is counted, not filled in")

# Batch Manufacturing Record: stock moves once, on APPROVED.
mp_before, moringa_p = stock("Moringa Powder 100 g", "product")
lines = production_service.default_dispensing(moringa_p["id"], 2)
check([l["theoretical_qty"] for l in lines if l["ingredient"] == "Moringa"] == [None],
      "the moringa leaves start blank: they are weighed when the batch starts")
_n_bmr = len(db.read("batch_records"))
_, err = production_service.start_batch(
    1, moringa_p["id"], 2, services.today_iso(), "",
    services.today_iso() + "T08:00", lines,
    production_service.procedure_for(moringa_p))
check(err and "Moringa" in err and len(db.read("batch_records")) == _n_bmr,
      "a batch can't start while an amount is still blank")
for l in lines:
    if l["theoretical_qty"] is None:
        l["theoretical_qty"] = 1.2
rec, err = production_service.start_batch(
    1, moringa_p["id"], 2, services.today_iso(), "",
    services.today_iso() + "T08:00", lines,
    production_service.procedure_for(moringa_p))
check(not err and rec, "batch record started")
production_service.sign_dispensing(rec["id"], [("Ana", "Ben")] * len(lines), 1)
for i in range(len(rec["steps"])):
    production_service.sign_step(rec["id"], i, "Ana", "Ben", 1)
_gin_before, _gin_bulk = stock("Ginger Powder (bulk)")
_, err = production_service.finish_batch(
    rec["id"], 1, services.today_iso() + "T15:00", 2,
    production_service.APPROVED, "QA Officer", byproducts={stock("Raw Honey")[1]["id"]: "3"})
check(err and "Leftover powder" in err and not db.get("batch_records", rec["id"])["stock_posted"],
      "only a by-product can be added as leftover powder")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/production/batch/%d/finish" % rec["id"]).data.decode("utf-8")
    check("byproduct_%d" % _gin_bulk["id"] in _page and "at no cost" in _page,
          "the finish form asks for leftover powder and says it is free")
done, err = production_service.finish_batch(
    rec["id"], 1, services.today_iso() + "T15:00", 2,
    production_service.APPROVED, "QA Officer", byproducts={_gin_bulk["id"]: "0.35"})
_by_txn = [t for t in db.read("inventory_transactions") if t.get("txn_type") == "byproduct"
           and t.get("reference_id") == rec["batch_no"]]
check(not err and abs(stock("Ginger Powder (bulk)")[0] - _gin_before - 0.35) < 0.001
      and len(_by_txn) == 1 and _by_txn[0]["item_id"] == _gin_bulk["id"]
      and services.material_unit_cost(_gin_bulk) == 0,
      "leftover powder joins its stock through the ledger, at no cost")
check(services.line_qty_per_unit(next(l for l in db.query("bill_of_materials", product_id=moringa_p["id"])
                                      if l.get("ask")))[0] is not None,
      "after a finished batch there is an estimate for the next one")
check(not err and abs(services.current_stock("product", moringa_p["id"])
                      - mp_before - 2) < 0.001,
      "an approved batch adds its yield to finished goods")
_, err = production_service.finish_batch(
    rec["id"], 1, services.today_iso() + "T15:00", 2,
    production_service.APPROVED, "QA Officer")
check(bool(err) and abs(services.current_stock("product", moringa_p["id"])
                        - mp_before - 2) < 0.001, "a batch never posts twice")

# 9b) Honey origin, mixing containers, several sizes, actual use and cost
import costing_service  # noqa: E402
import settings_service  # noqa: E402
_raw = stock("Raw Honey")[1]
_ph = {p["variant"]: p for p in db.read("products")
       if p.get("family") == "Pure Honey" and services.is_active(p)}
_ph = {int(services._to_float(p["size_qty"])): p for p in _ph.values()}
_guide = {int(services._to_float(r["product"]["size_qty"])): (r["pieces"], r["left_l"])
          for r in services.honey_guide(22 * settings_service.honey_kg_per_liter())}
check(_guide == {100: (220, 0), 250: (88, 0), 500: (44, 0), 1000: (22, 0), 3700: (5, 3.5)},
      "22 L of honey could fill 220 x 100 mL, 88 x 250, 44 x 500, 22 x 1 L or 5 x 3.7 L with 3.5 L left")


def honey_container(kg, moisture, result="Pass", place="", tree=""):
    made_, _ = services.log_honey_containers(1, kg, 1, material_id=_raw["id"],
                                             harvest_location=place, tree_type=tree)
    if result:
        services.record_honey_qc(made_[0]["id"], result, moisture, "Clear", user_id=1)
    return db.get("honey_containers", made_[0]["id"])


def kept_kg(c_):
    return db.get("honey_containers", c_["id"])["remaining_kg"]


def honey_batch(outputs, honey=None, unrecorded=0, product=None, lines=None, **extra):
    product = product or db.get("products", int(next(iter(outputs))))
    lines = lines or production_service.default_dispensing(product["id"], 0, list(outputs.items()))
    return production_service.start_batch(
        1, product["id"], None, services.today_iso(), "", services.today_iso() + "T08:00",
        lines, ["Fill"], outputs=outputs, honey=honey, honey_unrecorded=unrecorded, **extra)


def signed(rec_):
    production_service.sign_dispensing(rec_["id"], [("Ana", "Ben")] * len(rec_["dispensing"]), 1)
    production_service.sign_step(rec_["id"], 0, "Ana", "Ben", 1)
    return rec_


def finished(rec_, outputs, disposition="APPROVED", **extra):
    return production_service.finish_batch(
        rec_["id"], 1, services.today_iso() + "T15:00", None, disposition, "QA Officer",
        remarks="" if disposition == "APPROVED" else "Off smell", outputs=outputs, **extra)


_a = honey_container(10, 17.52, place="Smoke Valley", tree="Smoke Tree")
_b = honey_container(20, 17.5, place="smoke valley")
_wet = honey_container(10, 18.1)
_bad = honey_container(8, 24, "Failed", place="Smoke Valley")
_new = honey_container(9, None, None)
check(_a["harvest_location"] == "Smoke Valley" and "Smoke Tree" in services.honey_origins()[1]
      and services.honey_origins()[0].count("smoke valley") + services.honey_origins()[0].count("Smoke Valley") == 1,
      "a container keeps where its honey was harvested, and it is suggested again")
_row = next(r for r in services.honey_origin_report("harvest_location") if r["label"].lower() == "smoke valley")
check((_row["passed"], _row["failed"], _row["containers"]) == (30, 8, 3),
      "passed and failed kilos are added up per harvest location")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/honey/%d" % _a["id"]).data.decode("utf-8")
    check("Smoke Valley" in _page and "Smoke Tree" in _page and "This is a guide" in _page
          and "/production/batch/new?container=%d" % _a["id"] in _page,
          "a passed container shows its origin and what it could fill, as a guide")
    check("What this honey can fill" not in c.get("/honey/%d" % _bad["id"]).data.decode("utf-8"),
          "a failed container has no such guide")
    check("Smoke Valley" in c.get("/honey/").data.decode("utf-8")
          and b'name="harvest_location"' in c.get("/honey/new").data
          and b'name="tree_type"' in c.get("/honey/%d/qc" % _new["id"]).data,
          "the honey pages ask for and show the origin")
    c.post("/honey/%d/qc" % _new["id"], data={"result": "Pass", "moisture_pct": "15",
                                              "appearance": "Clear", "tree_type": "Acacia"})
    check(db.get("honey_containers", _new["id"])["tree_type"] == "Acacia",
          "the origin can be filled in at the honey inspection")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(b'name="harvest_location"' in c.get("/receiving/new?mode=direct").data
          or b'name="harvest_location"' in c.get("/receiving/new").data,
          "receiving a delivery asks where honey was harvested")
with application.test_request_context():
    from qr_bp import resolve_token  # noqa: E402
    check(("Harvest location", "Smoke Valley") in resolve_token(_a["container_code"])["details"]
          and "Smoke Valley" in services.honey_qr_text(_a),
          "scanning a container tells where it was harvested")

# What may be mixed.
for _p in _ph.values():
    for _l in services.RecipeFacts().lines(_p["id"]):
        if _l["material_id"] != _raw["id"]:
            services.adjust_stock("material", _l["material_id"], 500, "adjustment", reference_id="SMOKE", user_id=1)
_250, _500, _100 = _ph[250], _ph[500], _ph[100]
for _pick, _word, _why in (
        ({_a["id"]: 5, _wet["id"]: 5}, "same moisture", "with different moisture readings"),
        ({_bad["id"]: 2}, "not passed", "that did not pass"),
        ({_a["id"]: 10.5}, "is free", "beyond what is left in them")):
    _, err = honey_batch({_500["id"]: 10}, _pick)
    check(err and _word in err and err.step == "mix", "honey containers %s can't go into a batch" % _why)
_, err = honey_batch({_500["id"]: 10}, {}, services.honey_unrecorded_kg() + 1)
check(err and "not in a logged container" in err,
      "honey 'not recorded' is limited to the stock that is in no container")
_, err = honey_batch({_500["id"]: 10, moringa_p["id"]: 2}, {_a["id"]: 5}, product=_500)
check(err and "same product" in err, "one batch fills sizes of one product only")

# Two sizes from two containers, 17.52 % and 17.5 % (both read 17.5).
_lines = {l["material_id"]: l["theoretical_qty"] for l in
          production_service.default_dispensing(_500["id"], 0, [(_500["id"], 20), (_250["id"], 40)])}
_kg_l = settings_service.honey_kg_per_liter()
check(abs(_lines[_raw["id"]] - 20 * _kg_l) < 0.01, "the ingredients of a batch are its sizes added up")
_before = services.current_stock("material", _raw["id"])
_mix, err = honey_batch({_500["id"]: 20, _250["id"]: 40}, {_a["id"]: 10, _b["id"]: 18})
check(not err and len(_mix["outputs"]) == 2 and _mix["batch_size"] == 60
      and [l["theoretical_qty"] for l in _mix["dispensing"] if l["material_id"] == _raw["id"]] == [28],
      "containers with the same reading can be mixed into one batch of several sizes")
check(kept_kg(_b) == 20 and services.honey_available(db.get("honey_containers", _b["id"])) == 2
      and services.current_stock("material", _raw["id"]) == _before,
      "their kilos are reserved, and no stock moves yet")
_, err = services.allocate_honey_container(_b["id"], services.HONEY_PASS_PRODUCTS[0], 3, 1)
_, err2 = honey_batch({_500["id"]: 5}, {_b["id"]: 3})
check(err and err2, "reserved honey can't be used again, by hand or by another batch")
check(services.check_honey_picks({_wet["id"]: "nan"})[1] and services.check_honey_picks({_wet["id"]: "inf"})[1]
      and services.allocate_honey_container(_wet["id"], services.HONEY_PASS_PRODUCTS[0], "nan", 1)[1]
      and kept_kg(_wet) == 10, "'nan' is not a weight of honey")
_swap = [dict(l, material_id=_ing["id"], ingredient=_ing["name"], lot_no=_wet["container_code"])
         if l["material_id"] == _raw["id"] else l
         for l in production_service.default_dispensing(_500["id"], 0, [(_500["id"], 5)])
         for _ing in [db.query("raw_materials", name="Ginger")[0]]]
_, err = honey_batch({_500["id"]: 5}, {_wet["id"]: 7}, lines=_swap)
check(err and err.step == "dispensing" and "Raw Honey" in err,
      "the honey line can't be changed to another material while containers are chosen")
production_service.cancel_batch(_mix["id"], 1)
check(services.honey_available(db.get("honey_containers", _b["id"])) == 20
      and not db.get("honey_containers", _b["id"]).get("allocations"),
      "cancelling a batch frees its honey")

# The same through the wizard and the finish form.
settings_service.save(settings_service.LABOR_RATE, "600", 1)
_jar = next(l for l in services.RecipeFacts().lines(_500["id"])
            if l["material_id"] not in [x["material_id"] for x in services.RecipeFacts().lines(_250["id"])])
with application.test_client() as c:
    login(c, "production", "prod123")
    _dl = production_service.default_dispensing(_500["id"], 0, [(_500["id"], 20), (_250["id"], 40)])
    _post = {"product_id": _500["id"], "out_qty_%d" % _500["id"]: "20", "out_qty_%d" % _250["id"]: "40",
             "container_kg_%d" % _a["id"]: "10", "container_kg_%d" % _wet["id"]: "10", "honey_unrecorded": "",
             "production_date": services.today_iso(), "expiry_date": "", "start_at": services.today_iso() + "T08:00",
             "d_material_id": [l["material_id"] for l in _dl], "d_ingredient": [l["ingredient"] for l in _dl],
             "d_qty": [l["theoretical_qty"] for l in _dl], "d_unit": [l["unit"] for l in _dl],
             "d_lot_no": [""] * len(_dl), "d_expiry": [""] * len(_dl), "step_process": ["Fill"]}
    _n = len(db.read("batch_records"))
    _page = c.post("/production/batch/new", data=_post).data.decode("utf-8")
    check(len(db.read("batch_records")) == _n and "same moisture reading" in _page
          and 'data-wizard-start="1"' in _page,
          "the wizard goes back to the honey step when the containers can't be mixed")
    del _post["container_kg_%d" % _wet["id"]]
    _post["container_kg_%d" % _b["id"]] = "18"
    c.post("/production/batch/new", data=_post)
    _mix = db.read("batch_records")[-1]
    check(len(db.read("batch_records")) == _n + 1 and len(_mix["honey"]) == 2, "the wizard starts a mixed batch")
    signed(_mix)
    _url = "/production/batch/%d/finish" % _mix["id"]
    _page = c.get(_url).data.decode("utf-8")
    check("out_qty_%d" % _250["id"] in _page and "container_kg_%d" % _b["id"] in _page
          and "Standard rate" in _page and "600" not in _page,
          "the finish form asks per size and container, and doesn't show the standard rate")
    _j = next(i for i, l in enumerate(_mix["dispensing"]) if l["material_id"] == _jar["material_id"])
    _stock = {p["id"]: services.current_stock("product", p["id"]) for p in (_500, _250)}
    _raw0, _jar0 = services.current_stock("material", _raw["id"]), services.current_stock("material", _jar["material_id"])
    _fin = {"end_at": services.today_iso() + "T15:00", "disposition": "APPROVED", "qa_name": "QA Officer",
            "out_qty_%d" % _500["id"]: "19", "out_qty_%d" % _250["id"]: "38",
            "container_kg_%d" % _a["id"]: "10", "container_kg_%d" % _b["id"]: "99",
            "used_qty_%d" % _j: "21", "labor_workers": "2", "labor_basis": "day", "labor_time": "1.5",
            "freight_cost": "150", "other_cost": "50", "other_cost_note": "Gas"}
    _page = c.post(_url, data=_fin).data.decode("utf-8")
    check("can be taken from" in _page and 'data-wizard-start="2"' in _page and 'value="99"' in _page
          and not db.get("batch_records", _mix["id"])["stock_posted"],
          "too many kilos from a container: back to that step, with what was typed")
    # A yield slip: the packaging sent with it follows the corrected yield.
    _slip = dict(_fin, **{"container_kg_%d" % _b["id"]: "17", "out_qty_%d" % _500["id"]: "900"})
    _slip.update(("used_qty_%d" % i, "%g" % q) for i, q in enumerate(production_service.default_used(
        _mix, {_500["id"]: 900, _250["id"]: 38})))
    _pages = [c.post(_url, data=dict(_slip, **x)).data.decode("utf-8")
              for x in ({}, {"used_qty_%d" % _j: "903"})]
    _marks = [[int(i) for i in re.findall(r'data-used="(\d+)" data-touched', p)] for p in _pages]
    check("but the batch planned" in _pages[0] and _marks == [[], [_j]]
          and not db.get("batch_records", _mix["id"])["stock_posted"],
          "after a yield slip only the packaging typed by hand stays as it was (%s)" % _marks)
    _said = {"touched_%d" % i: "0" for i in production_service.packaging_rates(_mix)}
    _k = next(i for i in production_service.packaging_rates(_mix) if i != _j)
    _said.update({"touched_%d" % _k: "1", "used_qty_%d" % _j: "903"})
    _page = c.post(_url, data=dict(_slip, **_said)).data.decode("utf-8")
    check([int(i) for i in re.findall(r'data-used="(\d+)" data-touched', _page)] == [_k]
          and 'name="touched_%d"' % _j in _page, "the page says itself which packaging was typed by hand")
    _fin["container_kg_%d" % _b["id"]] = "17"
    c.post(_url, data=_fin)
    _mix = db.get("batch_records", _mix["id"])
check(_mix["status"] == "Completed" and _mix["actual_yield"] == 57
      and services.current_stock("product", _500["id"]) == _stock[_500["id"]] + 19
      and services.current_stock("product", _250["id"]) == _stock[_250["id"]] + 38,
      "each size adds what was really made to its own stock")
check(abs(_raw0 - services.current_stock("material", _raw["id"]) - 27) < 1e-6
      and _jar0 - services.current_stock("material", _jar["material_id"]) == 21,
      "stock goes down once, by what was really used (one broken jar more)")
_alloc = db.get("honey_containers", _b["id"])["allocations"][-1]
check(kept_kg(_a) == 0 and kept_kg(_b) == 3 and _alloc["batch_no"] == _mix["batch_no"]
      and services.honey_available(db.get("honey_containers", _b["id"])) == 3,
      "each container is written down by the kilos it gave, with the batch number")
check(_mix["labor_cost"] == 1800 and _mix["freight_cost"] == 150
      and abs(_mix["total_cost"] - _mix["material_cost"] - _mix["packaging_cost"] - 2000) < 0.01,
      "labor is people x days x the standard rate, on top of materials, packaging, freight and other")
_o5, _o2 = _mix["outputs"] if _mix["outputs"][0]["product_id"] == _500["id"] else _mix["outputs"][::-1]
check(abs(_o5["cost"] + _o2["cost"] - _mix["total_cost"]) < 0.01
      and abs((_o5["cost"] - _o5["packaging_cost"]) - (_o2["cost"] - _o2["packaging_cost"])) < 0.02
      and _mix["cost_per_piece"] is None,
      "the sizes share the cost by volume (19 x 500 mL = 38 x 250 mL), each with its own packaging")
check(abs(_mix["possible_income"] - 19 * _500["price"] - 38 * _250["price"]) < 0.01
      and abs(_mix["possible_profit"] - _mix["possible_income"] + _mix["total_cost"]) < 0.01,
      "possible income is what was made times its selling price")

# Later prices don't change it; an admin can correct labor, freight, other.
_cost0 = db.get("raw_materials", _raw["id"])["unit_cost"]
db.update("raw_materials", _raw["id"], {"unit_cost": _cost0 * 2})
check(costing_service.costing_of(db.get("batch_records", _mix["id"]))["total_cost"] == _mix["total_cost"],
      "a later price never changes a finished batch")
check(services.material_unit_cost(db.query("raw_materials", name=services.PROCESSING_HONEY)[0]) == _cost0 * 2,
      "honey for processing costs what Raw Honey costs")
db.update("raw_materials", _raw["id"], {"unit_cost": _cost0})
with application.test_client() as c:
    login(c, "finance", "finance123")
    c.post("/costing/batch/%d/correct" % _mix["id"], data={"labor_cost": "2000", "freight_cost": "", "note": "Overtime"})
    _fix = db.get("batch_records", _mix["id"])
    _chg = _fix["cost_changes"][-1]
    check(_fix["labor_cost"] == 2000 and _fix["freight_cost"] == 150 and len(_fix["cost_changes"]) == 1
          and (_chg["old_value"], _chg["new_value"], bool(_chg["changed_by_name"])) == (1800, 2000, True)
          and abs(_fix["total_cost"] - _mix["total_cost"] - 200) < 0.01 and _fix["cost_lines"] == _mix["cost_lines"],
          "finance can correct the labor; the old amount, who and when are kept and a blank field changes nothing")
    _page = c.get("/costing/batch/%d" % _mix["id"]).data.decode("utf-8")
    check("Overtime" in _page and "Not entered" in _page and "Costing Settings</a>" not in _page
          and "/production/batch/%d" % _mix["id"] not in _page,
          "the cost page shows the correction and blank marketplace fees, with no links finance can't open")
    check(c.post("/costing/price/%d" % _500["id"], data={"price": "1"}).status_code == 403
          and db.get("products", _500["id"])["price"] == _500["price"],
          "finance can't change a selling price")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/production/batch/%d" % _mix["id"]).data.decode("utf-8")
    check("Sizes in this batch" in _page and _a["container_code"] in _page and "/costing/" not in _page
          and "₱" not in _page, "Production sees sizes and containers, but no amounts")
    check("Actual used" in c.get("/production/batch/%d/print" % _mix["id"]).data.decode("utf-8"),
          "the printed BMR shows what was used")

# Disapproved: the cost stays, nothing to sell.
_c1 = honey_container(14, 16.0)
_rej, _ = honey_batch({_500["id"]: 20}, {_c1["id"]: 7})
_rej, err = finished(signed(_rej), {_500["id"]: 20}, "DISAPPROVED")
check(not err and _rej["total_cost"] > 0 and _rej["possible_income"] == 0
      and _rej["possible_profit"] == -_rej["total_cost"] and _rej["labor_cost"] is None
      and any("labor" in m for m in costing_service.costing_of(_rej)["missing_cost"]),
      "a disapproved batch keeps its cost and earns nothing; labor not entered is said so")

# 41 jars of 500 mL from 22 L.
_c2 = honey_container(22 * _kg_l, 15.4)
_jars, _ = honey_batch({_500["id"]: 44}, {_c2["id"]: 22 * _kg_l})
_jars, err = finished(signed(_jars), {_500["id"]: 41}, costs={"amount": "0"})
_c = costing_service.costing_of(_jars)
check("22 L of honey" in _c["sentence"] and "41 " in _c["sentence"] and "93% of the possible 44" in _c["sentence"]
      and _jars["cost_per_piece"] == round(_jars["total_cost"] / 41, 2),
      "a batch reads like '%s'" % _c["sentence"])
# 10 L in 500 mL and 11.1 L in 3.7 L, from 22 L: 96%, though only 5 whole gallons were possible.
_gal = db.query("products", sku="PH-3.7L")[0]
_two = dict(_jars, dispensing=[dict(l, theoretical_qty=22 * _kg_l, actual_qty=22 * _kg_l) for l in _jars["dispensing"]
                               if l["material_id"] == _raw["id"]],
            outputs=[{"product_id": _500["id"], "product_name": "500", "planned_qty": 20, "actual_qty": 20, "unit": "jar"},
                     {"product_id": _gal["id"], "product_name": "3.7", "planned_qty": 3, "actual_qty": 3, "unit": "gallon"}])
_two.update(costing_service.snapshot(_two))
_old = dict(_two, outputs=[{k: v for k, v in o.items() if k != "possible_exact"} for o in _two["outputs"]])
check("(96% of the possible output)" in costing_service.costing_of(_two)["sentence"]
      and [o["possible_qty"] for o in _two["outputs"]] == [44, 5]
      and costing_service.costing_of(_old)["yield_pct"] == 105.5
      and production_service._too_much_made(_two["outputs"], _two["outputs"]) is None,
      "several sizes are compared with what was possible before rounding down to whole pieces")
# An ingredient from two batch numbers is one ingredient, also on a batch saved before that was so.
_tp = db.query("products", sku="TP-80")[0]
_tur = db.query("raw_materials", name="Turmeric")[0]
_lots = dict(_jars, honey=[], dispensing=[
    {"material_id": _tur["id"], "ingredient": "Turmeric", "unit": "kg", "theoretical_qty": q, "actual_qty": q} for q in (4.1, 4.03)],
    outputs=[{"product_id": _tp["id"], "product_name": "TP", "planned_qty": 10, "actual_qty": 11, "unit": "jar"}])
_lots.update(costing_service.snapshot(_lots))
_old = dict(_lots, possible_from=None, outputs=[dict(_lots["outputs"][0], possible_qty=5, possible_exact=5.043)])
check(all(costing_service.costing_of(r)["sentence"].startswith("8.13 kg of Turmeric")
          and "110% of the possible 10" in costing_service.costing_of(r)["sentence"] for r in (_lots, _old))
      and production_service._too_much_made([dict(_lots["outputs"][0], actual_qty=12)],
                                            [dict(_lots["outputs"][0], actual_qty=12)]) is None,
      "an ingredient taken from two batch numbers is added up in the yield (%s)" % costing_service.costing_of(_old)["sentence"])
# One packaging item on two batch numbers: rounded once, the first line first.
_split = {"outputs": [{"product_id": _500["id"], "planned_qty": 10}], "dispensing": [
    {"material_id": _jar["material_id"], "unit": "pc", "theoretical_qty": q} for q in (6, 4)]}
check([production_service.default_used(_split, {_500["id"]: n}) for n in (5, 9, 10, 12)]
      == [[5, 0], [6, 3], [6, 4], [6, 6]]
      and production_service.default_used(_split, {_500["id"]: 9}, {0: 5})[1] == 4
      and production_service.default_used(_split, {_500["id"]: 9}, {0: 8})[1] == 3,
      "jars from two batches add up to the pieces made; a broken jar comes on top")

# A price or a cost that was not known at the finish is filled in when it is first
# entered; until then the profit is unknown, not a loss.
_c4 = honey_container(14, 15.8)
_box_mat = _jar["material_id"]
_box_cost = db.get("raw_materials", _box_mat)["unit_cost"]
db.update("products", _500["id"], {"price": 0})
db.update("raw_materials", _box_mat, {"unit_cost": 0})
_blank, _ = honey_batch({_500["id"]: 10}, {_c4["id"]: 14})
_blank, err = finished(signed(_blank), {_500["id"]: 10}, costs={"amount": "0"})
_bc = costing_service.costing_of(_blank)
_tot = costing_service.totals([_bc])
check(not err and _bc["income"] is None and _bc["profit"] is None and _bc["missing_income"] and _bc["missing_cost"]
      and _tot["profit"] is None and _tot["unpriced"] == 1
      and all(r["profit"] is None for r in costing_service.channel_income(_bc)),
      "with no selling price yet the profit of a batch is unknown, not a loss")
with application.test_client() as c:
    login(c, "admin", "admin123")
    check(all("No price yet" in p and "₱-" not in p.split('class="figures', 1)[1].split("</div></div>\n</div>", 1)[0] for p in [
        c.get("/costing/batch/%d" % _blank["id"]).data.decode("utf-8")])
          and "No selling price yet" in c.get("/costing/").data.decode("utf-8"), "and the cost pages say so")
    c.post("/catalog/", data={"id": str(_500["id"]), "price": str(_500["price"])})
    c.post("/catalog/materials", data={"id": str(_box_mat), "unit_cost": "7"})
    _filled = db.get("batch_records", _blank["id"])
    check(abs(_filled["possible_income"] - 10 * _500["price"]) < 0.01
          and abs(_filled["total_cost"] - _blank["total_cost"] - 7 * 10) < 0.01
          and abs(_filled["possible_profit"] - _filled["possible_income"] + _filled["total_cost"]) < 0.01
          and not costing_service.costing_of(_filled)["missing_income"],
          "the first selling price and the first cost of a material fill in what was missing")
    c.post("/catalog/", data={"id": str(_500["id"]), "price": str(_500["price"] + 50)})
    c.post("/catalog/materials", data={"id": str(_box_mat), "unit_cost": "9"})
    check(db.get("batch_records", _blank["id"]) == _filled, "and the next ones change nothing")
db.update("products", _500["id"], {"price": _500["price"]})
db.update("raw_materials", _box_mat, {"unit_cost": _box_cost})

# Leftover powder can't be received: the messages say where it comes from.
_left_mat = db.query("raw_materials", name="Ginger Powder (bulk)")[0]
_advice = production_service.shortage_advice(production_service.material_shortages([
    {"material_id": _left_mat["id"], "theoretical_qty": _left_mat["stock_qty"] + 1}]))
check("leftover powder" in _advice and "Materials" in _advice and "eceive" not in _advice
      and production_service.wizard_data()["materials"][str(_left_mat["id"])]["source"] == "leftover",
      "a shortage of leftover powder says where it comes from, not to receive it")
with application.test_client() as c:
    login(c, "production", "prod123")
    check(all('href="/catalog/materials"' in c.get(u).data.decode("utf-8") for u in (
        "/catalog/", "/catalog/product/%d/bom" % _500["id"])), "Products & Recipes and a recipe link to Materials")
    _asked_qty = [re.search(r'"out_qty_%d": "([^"]*)"' % _500["id"], c.get(
        "/production/batch/new", query_string={"product_id": _500["id"], "qty": q}).data.decode("utf-8")).group(1)
        for q in ("5", '5"><b', "nan")]
    check(_asked_qty == ["5", "", ""],
          "only a number is taken from the address into the start form")
with application.test_client() as c:
    login(c, "admin", "admin123")
    check('href="/catalog/materials?edit=%d"' % _box_mat in c.get("/material-prices/%d" % _box_mat).data.decode("utf-8"),
          "the price of a material links to where its cost is entered")

# Dearer honey: a price that keeps the margin, used only when an admin agrees.
_c3 = honey_container(22 * _kg_l, 15.6)
db.update("raw_materials", _raw["id"], {"unit_cost": _cost0 * 1.5})
_dear, _ = honey_batch({_500["id"]: 44}, {_c3["id"]: 22 * _kg_l})
_dear, err = finished(signed(_dear), {_500["id"]: 41}, costs={"amount": "0"})
db.update("raw_materials", _raw["id"], {"unit_cost": _cost0})
_sug = next((s for s in costing_service.price_suggestions() if s["product_id"] == _500["id"]), None)
check(_sug and _sug["suggested"] > _500["price"] and db.get("products", _500["id"])["price"] == _500["price"],
      "when a batch costs more, a new selling price is suggested but not applied")
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/costing/price/%d" % _500["id"], data={"price": str(_sug["suggested"])})
    check(db.get("products", _500["id"])["price"] == _sug["suggested"]
          and not any(s["product_id"] == _500["id"] for s in costing_service.price_suggestions()),
          "an admin applies the suggested price")
    db.update("products", _500["id"], {"price": _500["price"]})

    # The settings: only what was sent is saved, and fees stay blank.
    check("Not entered" in c.get("/costing/settings").data.decode("utf-8")
          and not settings_service.get(settings_service.MARKETPLACE_FEES),
          "no marketplace fee is made up")
    c.post("/costing/settings", data={"fee_Shopee": "10"})
    check(settings_service.get(settings_service.MARKETPLACE_FEES) == {"Shopee": 10.0}
          and settings_service.get(settings_service.LABOR_RATE) == 600
          and settings_service.honey_kg_per_liter() == _kg_l,
          "saving one setting leaves the others as they were")
    _ch = {r["channel"]: r for r in costing_service.channel_income(_c)}
    check(abs(_ch["Shopee"]["income"] - _c["income"] * 0.9) < 0.01 and _ch["TikTok"]["income"] is None,
          "income after the fee, and unknown where no fee was entered")
    c.post("/costing/settings", data={"fee_Shopee": "150", "labor_rate": "1"})
    check(settings_service.get(settings_service.LABOR_RATE) == 600, "a wrong fee saves nothing")
    # A batch from before costs were kept is an estimate, and says so.
    db.update("batch_records", rec["id"], {"costed_at": None, "outputs": None, "cost_lines": None,
                                           "total_cost": None, "possible_income": None})
    _page = c.get("/costing/batch/%d" % rec["id"]).data.decode("utf-8")
    check("today&#39;s prices" in _page or "today's prices" in _page, "an older batch is marked as an estimate")
    check(all(c.get(u % rec["id"]).status_code == 200 for u in ("/production/batch/%d", "/production/batch/%d/print")),
          "and still opens and prints")
    _page = c.get("/costing/").data.decode("utf-8")
    check(_mix["batch_no"] in _page and 'class="legend"' in _page and "data-tip" in _page
          and _mix["batch_no"] not in c.get("/costing/?from=2097-01-01").data.decode("utf-8")
          and c.get("/costing/?from=bad&product=Nothing").status_code == 200,
          "the batch list filters by date, with charts and their legend")

# Concentrates may switch to honey for processing: no containers to choose.
_lem_p = db.query("products", name="Honey Lemon Ginger Concentrate 300 mL")[0]
_proc = db.query("raw_materials", name=services.PROCESSING_HONEY)[0]
_ll = production_service.default_dispensing(_lem_p["id"], 2)
for _l in _ll:
    if _l["material_id"] == _raw["id"]:
        _l.update(material_id=_proc["id"], ingredient=_proc["name"])
    if _l["theoretical_qty"] is None:
        _l["theoretical_qty"] = 0.1
_pr, err = honey_batch({_lem_p["id"]: 2}, {}, None, lines=_ll)
check(not err and not _pr["honey"], "a concentrate can use honey for processing instead (%s)" % (err or "started"))
if _pr:
    production_service.cancel_batch(_pr["id"], 1)
_ll = [dict(l, material_id=_proc["id"]) if l["material_id"] == _raw["id"] else l
       for l in production_service.default_dispensing(_500["id"], 5)]
_, err = honey_batch({_500["id"]: 5}, {}, None, lines=_ll)
check(err and "failed its check" in err, "failed honey never goes into Pure Honey")

# Labor counted another way than the standard rate needs its own rate.
_mor_lines = [dict(l, theoretical_qty=services._to_float(l.get("theoretical_qty")) or 0.01)
              for l in production_service.default_dispensing(moringa_p["id"], 1)]
_hourly = signed(honey_batch({moringa_p["id"]: 2}, lines=_mor_lines)[0])
_, err = finished(_hourly, {moringa_p["id"]: 2}, costs={"workers": "2", "basis": "hour", "time": "3"})
check(err and "per person per hour" in err and "600" not in err
      and db.get("batch_records", _hourly["id"])["status"] == "In Progress",
      "labor by the hour with a rate per day asks for a rate instead of dropping the labor")
_, err = finished(_hourly, {moringa_p["id"]: 2}, costs={"basis": "batch"})
check(err and "whole" in err, "labor for the whole batch needs its amount")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/production/batch/%d/finish" % _hourly["id"]).data.decode("utf-8")
    check("Needed, or the whole cost" in _page and "Standard rate" in _page and "600" not in _page,
          "the finish form says when a rate is needed, without showing the standard one")
_done, err = finished(_hourly, {moringa_p["id"]: 2}, costs={"workers": "2", "basis": "hour", "time": "3", "rate": "70"})
check(not err and _done["labor_cost"] == 420, "with a rate it is 2 people x 3 hours x the rate")
settings_service.save(settings_service.LABOR_RATE, "", 1)

# A batch started before containers were chosen holds its honey as well.
services.adjust_stock("material", _raw["id"], 500, "adjustment", user_id=1)
_old_way = honey_batch({moringa_p["id"]: 1}, lines=_mor_lines)[0]
_loose = services.honey_unrecorded_kg()
_real_lines = _old_way["dispensing"]
_old_way = db.update("batch_records", _old_way["id"], {
    "dispensing": _real_lines + [dict(_real_lines[0], material_id=_raw["id"], theoretical_qty=0.75)],
    "honey": [], "honey_unrecorded_kg": None})
check(_loose > 0.75 and abs(services.honey_unrecorded_kg() - (_loose - 0.75)) < 1e-6
      and abs(services.honey_unrecorded_kg(except_batch=_old_way["id"]) - _loose) < 1e-6
      and production_service.honey_plan(_old_way)["unrecorded"] == 0.75,
      "honey held by a batch from before containers were chosen is not offered twice")
db.update("batch_records", _old_way["id"], {"dispensing": _real_lines, "honey_unrecorded_kg": 0})
services.adjust_stock("material", _raw["id"], -500, "adjustment", user_id=1)

# Facility: today's pre-production check; an open repair shows up as open.
areas = [{"current_status": facility_service.CLEAN, "action": "",
          "date_undertaken": "", "remarks": ""} for _ in facility_service.LOCATIONS]
areas[2] = {"current_status": facility_service.NEEDS_REPAIR,
            "action": "Fix the leaking faucet", "date_undertaken": "",
            "remarks": ""}
open_before = facility_service.open_sanitation_count()
try:
    facility_service.save_sanitation(1, services.today_iso(), facility_service.PRE,
                                     areas, "Cleaner", "Supervisor", notify=False)
    saved = True
except facility_service.RecordError:
    saved = False
check(saved and facility_service.open_sanitation_count() == open_before + 1,
      "sanitation record saved; the open repair is tracked")

# 9) approved PR -> PO -> received against the PO -> inspection -> stock
with application.test_client() as c:
    login(c, "admin", "admin123")
    req = [r for r in db.read("purchase_requests")
           if r["status"] == "Pending Approval"
           and r["items"][0].get("material_id")][0]
    item = req["items"][0]
    c.post("/approvals/%d" % req["id"], data={"action": "approve"})
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/approvals/%d" % req["id"], data={"action": "approve"})
with application.test_client() as c:
    login(c, "admin", "admin123")
    check(not db.get("purchase_requests", req["id"])["items"][0].get("qr_token"),
          "approval no longer mints a scan-to-stock QR code")
    check(c.post("/qr/receive", json={"token": "PR-%d-1" % req["id"]}).status_code
          in (404, 405), "the scan-to-stock shortcut is gone")
    lines = [i for i in db.get("purchase_requests", req["id"])["items"]
             if i["status"] == "Ordered"]
    c.post("/purchasing/new?request_id=%d" % req["id"], data={
        "request_id": req["id"],
        # GROWER'S CHOICE supplies the lemon on this request
        "supplier_id": str(db.query("suppliers", ref_no="3")[0]["id"]),
        "po_date": services.today_iso(), "payment_terms": "Cash on delivery",
        "pr_item_id": [str(i["item_id"]) for i in lines],
        "include": ["1"] * len(lines),
        "description": [i["name"] for i in lines], "brand_model": [""] * len(lines),
        "qty": [str(i["approved_qty"]) for i in lines],
        "unit": [i["unit"] for i in lines], "unit_price": ["10"] * len(lines),
        "requested_delivery": [""] * len(lines), "vat": [""] * len(lines),
        "remarks": [""] * len(lines)})
    po = db.read("purchase_orders")[-1]
    c.post("/purchasing/%d/approve" % po["id"])
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/purchasing/%d/approve" % po["id"])
    po = db.get("purchase_orders", po["id"])
with application.test_client() as c:
    login(c, "receiving", "recv123")
    page = c.get("/receiving/new").data.decode("utf-8")
    check(po["po_no"] in page and "No purchase order" in page,
          "receiving starts by choosing the purchase order")
    page = c.get("/receiving/new?po=%d" % po["id"]).data.decode("utf-8")
    check("PO line 1" in page and po["supplier_name"].replace("'", "&#39;") in page,
          "the PO's supplier and items are filled in")
    first, second = po["items"][0], po["items"][1]
    c.post("/receiving/new?po=%d" % po["id"], data={
        "supplier_id": "", "received_date": services.today_iso(),
        "delivery_ref": "DR-PO-1",
        "po_line_no": [str(first["line_no"]), str(second["line_no"])],
        "material_id": [str(first["material_id"]), str(second["material_id"])],
        "qty_per_box": [str(first["qty"]), str(second["qty"] / 2)],
        "boxes": ["1", "1"], "lot_no": ["", ""], "expiry_date": ["", ""],
        "packaging_condition": ["", ""], "temperature_c": ["", ""]})
    batch = db.read("receiving_batches")[-1]
    boxes = db.query("receiving_boxes", batch_id=batch["id"])
    check(batch.get("po_id") == po["id"] and len(boxes) == 2
          and all(b.get("po_id") == po["id"] for b in boxes)
          and batch["supplier_name"] == po["supplier_name"],
          "the delivery and its boxes are tied to the PO lines")
    check(any("PO line %d" % second["line_no"] in d and "short by" in d
              for d in batch.get("discrepancies") or []),
          "a short delivery against the PO is noted on the MRR")
with application.test_client() as c:
    login(c, "production", "prod123")
    before = services.current_stock("material", first["material_id"])
    for b in boxes:
        inspect(c, b["id"], **{
            "usable_qty": str(b["declared_qty"]), "unusable_qty": "0",
            "damaged_qty": "0", "acceptance": "Accepted", "cleaned": "1"})
    check(services.current_stock("material", first["material_id"])
          >= before + first["qty"] - 1e-6,
          "accepted boxes add the PO items to stock")
    po_now = db.get("purchase_orders", po["id"])
    check(po_now["status"] == "Approved",
          "a PO with a line still short stays open")
    pr_now = db.get("purchase_requests", req["id"])
    check(pr_now["items"][0]["status"] == "Received"
          and abs(pr_now["items"][1]["received_qty"] - second["qty"] / 2) < 1e-6,
          "the PR shows what was received per line")
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/purchasing/%d" % po["id"]).data.decode("utf-8")
    check("being inspected" not in page and " of " in page,
          "the PO page shows received against ordered")
    c.post("/purchasing/%d/delivered" % po["id"])
    check(db.get("purchase_orders", po["id"])["status"] == "Delivered",
          "a short PO can be closed as delivered")

# 9a) a PO for an older production request, whose lines only carry the
# material id, gets the item names from the materials list
_lemon, _ginger = (db.query("raw_materials", name=n)[0] for n in ("Lemon", "Ginger"))
lines = [{"item_id": n, "material_id": m["id"], "requested_qty": 5.0,
          "approved_qty": 5, "status": "Ordered", "note": ""}
         for n, m in ((1, _lemon), (2, _ginger))]
old = [db.insert("purchase_requests", {
    "type": "production", "status": "Approved", "items": lines,
    "requestor_id": db.query("users", username="production")[0]["id"],
    "created_at": services.now_iso()})]
with application.test_client() as c:
    login(c, "admin", "admin123")
    check(c.get("/purchasing/new?request_id=%d" % old[0]["id"]).status_code == 200,
          "the PO form opens for an older production request")
    c.post("/purchasing/new?request_id=%d" % old[0]["id"], data={
        "request_id": old[0]["id"],
        "supplier_id": str(db.query("suppliers", ref_no="3")[0]["id"]),
        "payment_terms": "Cash on delivery",
        "pr_item_id": [str(i["item_id"]) for i in lines],
        "include": ["1"] * len(lines), "description": [""] * len(lines),
        "qty": [str(i["requested_qty"]) for i in lines],
        "unit": ["pc"] * len(lines), "unit_price": ["1"] * len(lines)})
po = db.read("purchase_orders")[-1]
check(po["purchase_request_id"] == old[0]["id"]
      and [i["description"] for i in po["items"]] == ["Lemon", "Ginger"],
      "a PO for an older production request is named from the materials")

# 9b) a PO for switches (not on the materials list yet) received in full
with application.test_client() as c:
    login(c, "production", "prod123")
    c.post("/requests/new", data={
        "department": "Production", "purpose": "Machine accessories",
        "requested_by_name": "Aldren Ocate", "urgency": "Normal",
        "material_id": ["other", "other"],
        "description": ["Timer switch", "Center switch"],
        "purpose_use": ["Dehydrator", "Dehydrator"], "qty": ["1", "1"],
        "unit": ["pc", "pc"], "est_unit_cost": ["700", "150"],
        "preferred_supplier": ["", ""], "preferred_supplier_id": ["", ""],
        "budget_category": ["Equipment / repair", "Equipment / repair"],
        "remark": ["", ""]})
    switch_pr = db.read("purchase_requests")[-1]
for _u, _p in (("admin", "admin123"), ("superadmin", "super123")):
    with application.test_client() as c:
        login(c, _u, _p)
        c.post("/approvals/%d" % switch_pr["id"], data={"action": "approve"})
switch_pr = db.get("purchase_requests", switch_pr["id"])
with application.test_client() as c:
    login(c, "admin", "admin123")
    _its = switch_pr["items"]
    c.post("/purchasing/new?request_id=%d" % switch_pr["id"], data={
        "request_id": switch_pr["id"], "supplier_id": str(parts["id"]),
        "po_date": services.today_iso(), "payment_terms": "Cash on delivery",
        "pr_item_id": [str(i["item_id"]) for i in _its], "include": ["1"] * len(_its),
        "qty": [str(i["approved_qty"] or i["requested_qty"]) for i in _its],
        "unit": ["pc"] * len(_its), "unit_price": ["700", "150"]})
    demo_po = db.read("purchase_orders")[-1]
    c.post("/purchasing/%d/approve" % demo_po["id"])
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/purchasing/%d/approve" % demo_po["id"])
demo_po = db.get("purchase_orders", demo_po["id"])
check(demo_po["purchase_request_id"] == switch_pr["id"] and demo_po["status"] == "Approved"
      and abs(demo_po["grand_total"] - 850) < 0.01,
      "a PO for the switches is prepared and approved")
n = len(demo_po["items"])
with application.test_client() as c:
    login(c, "receiving", "recv123")
    page = c.get("/receiving/new?po=%d" % demo_po["id"]).data.decode("utf-8")
    check("Timer switch" in page and "can't be changed here" in page
          and 'name="material_id" value="new"' in page,
          "an ordered item not on the materials list can be added on receipt")
    check('name="lot_no"' not in page and 'name="temperature_c"' not in page,
          "the receive form has no optional lot / expiry / condition fields")
    # Only the "add an item that isn't on the PO" template still has a picker.
    check(page.count('<select name="material_id"') == 1
          and page.count("can't be changed here") == n,
          "a PO line's item can't be changed when receiving")
    c.post("/receiving/new?po=%d" % demo_po["id"], data={
        "supplier_id": "", "received_date": services.today_iso(),
        "po_line_no": [str(i["line_no"]) for i in demo_po["items"]],
        "material_id": ["new"] * n,
        "qty_per_box": [str(i["qty"]) for i in demo_po["items"]],
        "boxes": ["1"] * n, "lot_no": [""] * n, "expiry_date": [""] * n,
        "packaging_condition": [""] * n, "temperature_c": [""] * n})
    batch = db.read("receiving_batches")[-1]
    check(batch.get("po_id") == demo_po["id"]
          and db.query("raw_materials", name="Timer switch"),
          "the switches join the materials list when received")
with application.test_client() as c:
    login(c, "production", "prod123")
    for b in db.query("receiving_boxes", batch_id=batch["id"]):
        inspect(c, b["id"], **{
            "usable_qty": str(b["declared_qty"]), "unusable_qty": "0",
            "damaged_qty": "0", "acceptance": "Accepted", "cleaned": "1"})
    check(db.get("purchase_orders", demo_po["id"])["status"] == "Delivered"
          and db.get("purchase_requests", switch_pr["id"])["status"] == "Received",
          "the PO is delivered and the PR received once everything passes inspection")

# 10) a request without a reason is refused
with application.test_client() as c:
    login(c, "production", "prod123")
    before = len(db.read("purchase_requests"))
    c.post("/requests/new/production",
           data={"product_id": 1, "qty": 5, "reason": "",
                 "material_id": 1, "requested_qty": 2}, follow_redirects=True)
    check(len(db.read("purchase_requests")) == before,
          "a request without a reason is refused")

# 11) customer order -> confirm deducts stock -> pay -> Paid
with application.test_client() as c:
    login(c, "service", "service123")
    _, product = stock("Pure Honey 250 mL", "product")
    c.post("/orders/new", data={"customer_id": 1, "discount": 0,
           "product_id": product["id"], "qty": 3, "unit_price": 399},
           follow_redirects=True)
    o = [o for o in db.read("sales_orders") if o["status"] == "Pending"][-1]
    before = services.current_stock("product", product["id"])
    c.post("/orders/%d/confirm" % o["id"], follow_redirects=True)
    check(services.current_stock("product", product["id"]) == before - 3,
          "order confirm deducted stock")
    c.post("/orders/%d/pay" % o["id"], data={"amount": o["total"]},
           follow_redirects=True)
    check(db.get("sales_orders", o["id"])["payment_status"] == "Paid",
          "order fully paid")

# 12) QR codes resolve to the right kind of record
with application.test_client() as c:
    login(c, "admin", "admin123")
    for token, kind in (("RB-1", "box"), ("HC-1", "container"),
                        ("PK-1", "packing")):
        data = c.get("/qr/lookup?token=%s" % token).get_json()
        check(bool(data) and data.get("kind") == kind,
              "%s resolves as a %s" % (token, kind))
    check(c.get("/qr/image/RB-1").status_code == 200, "QR image renders")

# 12b) Files: supplier payment attachments; delivery DR / OR / AR files
from PIL import Image as _Image  # noqa: E402


def _png(color="red"):
    buf = io.BytesIO()
    _Image.new("RGB", (40, 30), color).save(buf, "PNG")
    return buf.getvalue()


_PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"
chona = db.query("suppliers", ref_no="5")[0]
with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/ledger/%d" % chona["id"]).data.decode("utf-8")
    check('name="attachments"' in page and "multiple" in page and "application/pdf" in page,
          "the payment form takes more attachments (pictures or PDFs)")
    acct = [a for a in db.read("money_accounts") if a.get("active", True)]
    base = {"amount": "250", "kind": "Partial payment", "method": "Cash",
            "account_id": str(acct[0]["id"]) if acct else ""}
    before = len(db.read("supplier_payments"))
    c.post("/ledger/%d/pay" % chona["id"], data=dict(base, attachments=[
        (io.BytesIO(b"not a picture"), "notes.txt")]), content_type="multipart/form-data")
    check(len(db.read("supplier_payments")) == before,
          "a file that is neither a picture nor a PDF is refused, nothing saved")
    c.post("/ledger/%d/pay" % chona["id"], data=dict(
        base, attachments_label="Official receipt and invoice",
        proof=(io.BytesIO(_png("blue")), "receipt.png"),
        attachments=[(io.BytesIO(_png()), "or.png"), (io.BytesIO(_PDF), "invoice.pdf")]),
        content_type="multipart/form-data")
    pay = db.read("supplier_payments")[-1]
    atts = pay.get("attachments") or []
    check(pay["supplier_id"] == chona["id"] and pay["proof"] and len(atts) == 2
          and [a["kind"] for a in atts] == ["image", "pdf"]
          and atts[1]["name"] == "invoice.pdf" and atts[0]["label"] == "Official receipt and invoice",
          "a payment on account saves its proof and both attachments")
    r = c.get("/ledger/payments/%d/files/2" % pay["id"])
    check(r.status_code == 200 and r.mimetype == "application/pdf" and r.data.startswith(b"%PDF"),
          "a PDF attachment opens as a PDF")
    check(c.get("/ledger/payments/%d/files/1" % pay["id"]).status_code == 200
          and c.get("/ledger/payments/%d/files/9" % pay["id"]).status_code == 404,
          "a picture attachment opens; a missing one is 404")
    page = c.get("/ledger/payments/%d" % pay["id"]).data.decode("utf-8")
    check("Attachments · 2" in page and "invoice.pdf" in page and "Attach more files" in page,
          "the payment's page lists its attachments and offers to attach more")
    c.post("/ledger/payments/%d/attachments" % pay["id"], data={
        "attachments_label": "Deposit slip",
        "attachments": [(io.BytesIO(_PDF), "deposit.pdf")]}, content_type="multipart/form-data")
    atts = db.get("supplier_payments", pay["id"])["attachments"]
    check(len(atts) == 3 and atts[2]["n"] == 3 and atts[2]["label"] == "Deposit slip",
          "more files can be attached to a payment later")
    check("3 attachments" in c.get("/ledger/%d" % chona["id"]).data.decode("utf-8"),
          "the ledger links each payment to its attachments")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(c.get("/ledger/payments/%d/files/1" % pay["id"]).status_code == 403,
          "payment attachments are for ledger users only")
# A PO payment shows its attachments on the PO too.
paid_po = [p for p in db.read("supplier_payments") if p.get("po_id")]
if paid_po:
    with application.test_client() as c:
        login(c, "admin", "admin123")
        c.post("/ledger/payments/%d/attachments" % paid_po[0]["id"], data={
            "attachments": [(io.BytesIO(_png()), "or.png")]}, content_type="multipart/form-data")
        page = c.get("/purchasing/%d" % paid_po[0]["po_id"]).data.decode("utf-8")
        check("1 attachment" in page, "a PO's payments show their attachments")

# An issued PO (the honey request's) for the Delivered by check.
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/purchasing/new?request_id=%d" % honey_pr["id"], data={
        "request_id": honey_pr["id"], "supplier_id": str(vigilio["id"]),
        "po_date": services.today_iso(), "payment_terms": "Cash on delivery",
        "pr_item_id": ["1"], "include": ["1"], "qty": ["20"], "unit": ["kg"],
        "unit_price": ["400"]})
    honey_po2 = db.read("purchase_orders")[-1]
    c.post("/purchasing/%d/approve" % honey_po2["id"])
with application.test_client() as c:
    login(c, "superadmin", "super123")
    c.post("/purchasing/%d/approve" % honey_po2["id"])
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check(db.get("purchase_orders", honey_po2["id"])["status"] == "Approved",
          "an issued PO is open for receiving")
    page = c.get("/receiving/new?po=%d" % honey_po2["id"]).data.decode("utf-8")
    check('id="delivered_by"' in page and 'value="VIGILIO ESCLITO"' in page,
          "Delivered by starts as the PO's supplier name")
    page = c.get("/receiving/new?po=none").data.decode("utf-8")
    check('name="or_no"' in page and 'name="ar_no"' in page and 'name="or_file"' in page
          and 'name="ar_file"' in page and 'name="delivery_ref"' in page,
          "the receive form has DR, OR and acknowledgement receipt numbers, each with a file")
    _, ginger = stock("Ginger")
    r = c.post("/receiving/new?po=none", data={
        "supplier_id": str(chona["id"]), "received_date": services.today_iso(),
        "received_time": "09:00", "delivered_by": chona["name"],
        "delivery_ref": "DR-9001", "or_no": "OR-9001", "ar_no": "AR-9001",
        "material_id": [str(ginger["id"])], "qty_per_box": ["5"], "boxes": ["1"],
        "lot_no": [""], "expiry_date": [""], "packaging_condition": [""], "temperature_c": [""],
        "proof": (io.BytesIO(_png()), "dr.png"), "or_file": (io.BytesIO(_PDF), "or.pdf")},
        content_type="multipart/form-data")
    rb = db.read("receiving_batches")[-1]
    check(r.status_code == 302 and rb["delivery_ref"] == "DR-9001" and rb["or_no"] == "OR-9001"
          and rb["ar_no"] == "AR-9001" and rb["delivered_by"] == chona["name"]
          and rb["proof"] and rb["or_proof"].endswith(".pdf") and not rb.get("ar_proof"),
          "a delivery saves its DR, OR and AR numbers and their files")
    r = c.get("/receiving/%d/proof?doc=or" % rb["id"])
    check(r.status_code == 200 and r.mimetype == "application/pdf", "the OR file opens as a PDF")
    c.post("/receiving/%d/proof?doc=ar" % rb["id"], data={
        "proof": (io.BytesIO(_png("green")), "ar.png")}, content_type="multipart/form-data")
    check(db.get("receiving_batches", rb["id"]).get("ar_proof"),
          "the AR file can be added later on the delivery's page")
    page = c.get("/receiving/%d" % rb["id"]).data.decode("utf-8")
    check("Delivery documents" in page and "Official receipt (OR)" in page and "OR-9001" in page,
          "the delivery's page shows its DR, OR and AR")
    page = c.get("/receiving/%d/mrr" % rb["id"]).data.decode("utf-8")
    check("OR-9001" in page and "AR-9001" in page, "the receiving report shows the OR and AR numbers")
    # 23:30 UTC is already the next day in the Philippines.
    _late = "2026-01-04T23:30:00+00:00"
    db.update("receiving_batches", rb["id"], {"checked_by_name": "Vera", "closed_at": _late,
                                              "inventory_updated_by": 1, "inventory_updated_at": _late})
    page = c.get("/receiving/%d/mrr" % rb["id"]).data.decode("utf-8")
    check(page.count(services.fmt_date(services.local_day(_late))) == 2, "the receiving report is signed on the day here")
    db.update("receiving_batches", rb["id"], {k: rb.get(k) for k in (
        "checked_by_name", "closed_at", "inventory_updated_by", "inventory_updated_at")})
    before = len(db.read("receiving_batches"))
    c.post("/receiving/new?po=none", data={
        "supplier_id": str(chona["id"]), "received_date": services.today_iso(),
        "received_time": "09:00", "material_id": [str(ginger["id"])], "qty_per_box": ["5"],
        "boxes": ["1"], "lot_no": [""], "expiry_date": [""], "packaging_condition": [""],
        "temperature_c": [""], "ar_file": (io.BytesIO(b"junk"), "ar.txt")},
        content_type="multipart/form-data")
    check(len(db.read("receiving_batches")) == before,
          "a bad document file stops the delivery from saving")

# 12c) Inspection lanes: Raw Material Inspection, Packaging & Supplies Check,
# Honey Inspection — each with its own way of checking
with application.test_client() as c:
    login(c, "receiving", "recv123")
    nav = c.get("/receiving/").data.decode("utf-8")
    check("Raw Material Inspection" in nav and "Packaging &amp; Supplies Check" in nav
          and "Honey Inspection" in nav and "Boxes for Inspection" not in nav
          and "Honey Containers" not in nav,
          "the menu shows the three inspection lanes (no more 'Boxes' / 'Honey Containers')")
    tengjia_s = db.query("suppliers", ref_no="13")[0]
    bottle_m = db.query("raw_materials", name="Square Bottle 300 mL")[0]
    _, ginger_m = stock("Ginger")
    c.post("/receiving/new?po=none", data={
        "supplier_id": str(tengjia_s["id"]), "received_date": services.today_iso(),
        "received_time": "10:00", "material_id": [str(bottle_m["id"]), str(ginger_m["id"])],
        "qty_per_box": ["100", "5"], "boxes": ["1", "1"], "lot_no": ["", ""],
        "expiry_date": ["", ""], "packaging_condition": ["", ""], "temperature_c": ["", ""]})
    lane_batch = db.read("receiving_batches")[-1]
    lane_boxes = {b["material_name"]: b for b in db.query("receiving_boxes", batch_id=lane_batch["id"])}
    bottle_box, ginger_box = lane_boxes["Square Bottle 300 mL"], lane_boxes["Ginger"]
with application.test_client() as c:
    login(c, "production", "prod123")
    raw_page = c.get("/receiving/inspection").data.decode("utf-8")
    sup_page = c.get("/receiving/inspection/supplies").data.decode("utf-8")
    check("Raw Material Inspection" in raw_page and ginger_box["box_code"] in raw_page
          and bottle_box["box_code"] not in raw_page,
          "a raw material box waits in Raw Material Inspection")
    check("Packaging &amp; Supplies Check" in sup_page and bottle_box["box_code"] in sup_page
          and ginger_box["box_code"] not in sup_page,
          "a bottle box waits in Packaging & Supplies Check")
    page = c.get("/receiving/box/%d/inspect" % bottle_box["id"]).data.decode("utf-8")
    check("Clean the content" not in page and "Test results" not in page
          and "Defects" in page and "Odor / appearance" not in page
          and "Food-grade certificate" in page,
          "the packaging & supplies check skips cleaning and tests and uses its own checklist")
    page = c.get("/receiving/box/%d/inspect" % ginger_box["id"]).data.decode("utf-8")
    check("Clean the content" in page and "Odor / appearance" in page and "Test results" in page,
          "the raw material inspection keeps cleaning, the full checklist and tests")
    supply_answers = {"visual_description": "Clean, no cracks", "usable_qty": "100",
                      "unusable_qty": "0", "damaged_qty": "0", "cleaned": "0"}
    for key, _, _ in services.SUPPLY_INSPECTION_POINTS:
        supply_answers["chk_" + key] = "Fail" if key == "defects" else "Pass"
        supply_answers["chk_%s_remarks" % key] = "3 cracked necks" if key == "defects" else ""
    supply_answers["chk_dates"] = "N/A"          # bottles carry no expiry
    c.post("/receiving/box/%d/inspect" % bottle_box["id"], data=dict(supply_answers, acceptance="Accepted"))
    check(services.box_status(db.get("receiving_boxes", bottle_box["id"])) == services.BOX_AWAITING,
          "a box that failed the defects check can't be accepted")
    c.post("/receiving/box/%d/inspect" % bottle_box["id"], data=dict(
        supply_answers, acceptance="Hold", nonconformity="Cracked necks",
        nc_types=["Damaged packaging"]))
    held_box = db.get("receiving_boxes", bottle_box["id"])
    check(services.box_status(held_box) == services.BOX_HOLD
          and held_box["checklist_lane"] == "supplies"
          and set(held_box["checklist"]) == {k for k, _, _ in services.SUPPLY_INSPECTION_POINTS},
          "the supplies checklist is saved with its own points, without odor or test")
    page = c.get("/receiving/box/%d/checklist" % bottle_box["id"]).data.decode("utf-8")
    check("Packaging &amp; Supplies Inspection Checklist" in page and "Defects" in page
          and "Odor / appearance" not in page, "the printed checklist is the packaging & supplies one")
    check("Damaged packaging" in services.nc_types_for(held_box),
          "a failed defects check suggests 'Damaged packaging' on the hold report")
    home = c.get("/dashboard").data.decode("utf-8")
    check("Raw material inspection" in home and "Packaging &amp; supplies check" in home
          and "Honey inspection" in home, "the production head's home has a task per lane")
    check("Honey Inspection" in c.get("/honey/").data.decode("utf-8"), "the honey page is Honey Inspection")

# 12d) Batch numbers and expiry: given on receipt, dates picked at inspection
import production_service as _prod_svc  # noqa: E402
ym = services.today_iso()[:7]
with application.test_client() as c:
    login(c, "receiving", "recv123")
    cal = db.query("raw_materials", name="Calamansi")[0]
    dexter = db.query("suppliers", ref_no="4")[0]
    used = services._batch_numbers_used("CALAMANSI", ym)
    page = c.post("/receiving/new/preview?po=none", data={
        "supplier_id": str(dexter["id"]), "received_date": services.today_iso(),
        "material_id": [str(cal["id"])], "qty_per_box": ["8"], "boxes": ["2"],
        "lot_no": [""], "expiry_date": [""], "packaging_condition": [""],
        "temperature_c": [""]}).data.decode("utf-8")
    expected_no = "CALAMANSI-%s-%03d" % (ym, max(used or [0]) + 1)
    check(expected_no in page, "the receiving report preview shows the batch no. it will give")
    for _ in range(2):
        c.post("/receiving/new?po=none", data={
            "supplier_id": str(dexter["id"]), "received_date": services.today_iso(),
            "received_time": "11:00", "material_id": [str(cal["id"])], "qty_per_box": ["8"],
            "boxes": ["2"], "lot_no": [""], "expiry_date": [""], "packaging_condition": [""],
            "temperature_c": [""]})
    cal_boxes = [b for b in db.read("receiving_boxes") if b["material_id"] == cal["id"]][-4:]
    first_no, second_no = cal_boxes[0]["lot_no"], cal_boxes[2]["lot_no"]
    check(first_no == expected_no and cal_boxes[1]["lot_no"] == first_no
          and int(second_no[-3:]) == int(first_no[-3:]) + 1,
          "the next delivery of the same item this month gets the next number in the series")
with application.test_client() as c:
    login(c, "production", "prod123")
    page = c.get("/receiving/box/%d/inspect" % cal_boxes[0]["id"]).data.decode("utf-8")
    check('type="date" name="mfg_date"' in page and 'type="date" name="expiry_date"' in page
          and first_no in page, "the checklist has calendars for date marking and shows the batch no.")
    answers = checklist()
    answers.update({"usable_qty": "8", "unusable_qty": "0", "damaged_qty": "0", "cleaned": "1",
                    "acceptance": "Accepted", "expiry_date": "", "mfg_date": ""})
    c.post("/receiving/box/%d/inspect" % cal_boxes[0]["id"], data=answers)
    check(services.box_status(db.get("receiving_boxes", cal_boxes[0]["id"])) == services.BOX_AWAITING,
          "date marking 'Pass' without an expiry date is refused")
    answers.update({"mfg_date": "2099-01-02", "expiry_date": "2099-01-01"})
    c.post("/receiving/box/%d/inspect" % cal_boxes[0]["id"], data=answers)
    check(services.box_status(db.get("receiving_boxes", cal_boxes[0]["id"])) == services.BOX_AWAITING,
          "an expiry before the manufacturing date is refused")
    from datetime import date as _d, timedelta as _td  # noqa: E402
    soon = (_d.fromisoformat(services.today_iso()) + _td(days=10)).isoformat()
    answers.update({"mfg_date": services.today_iso(), "expiry_date": soon})
    c.post("/receiving/box/%d/inspect" % cal_boxes[0]["id"], data=answers)
    done_box = db.get("receiving_boxes", cal_boxes[0]["id"])
    check(services.box_status(done_box) == services.BOX_ACCEPTED and done_box["expiry_date"] == soon
          and done_box["mfg_date"] == services.today_iso(),
          "the dates picked on the calendar are saved on the box")
    page = c.get("/receiving/box/%d/inspect" % cal_boxes[1]["id"]).data.decode("utf-8")
    check('value="%s"' % soon in page, "the next box of the same batch starts with the batch's dates")
    page = c.get("/receiving/box/%d/checklist" % cal_boxes[0]["id"]).data.decode("utf-8")
    check("EXP" in page and first_no in page, "the printed checklist shows the batch no. and dates")
    row = [r for r in services.batch_rows() if r["batch_no"] == first_no][0]
    check(row["accepted_qty"] == 8 and row["in_storage"] == 8 and row["expiry_date"] == soon
          and row["status"] == "Waiting for inspection",
          "Batches & Expiry adds up a batch (one box still waiting)")
    answers.update({"usable_qty": "8"})
    c.post("/receiving/box/%d/inspect" % cal_boxes[1]["id"], data=answers)
    row = [r for r in services.batch_rows() if r["batch_no"] == first_no][0]
    check(row["remaining"] == 16 and row["status"] == "Expiring soon" and row["days_left"] == 10,
          "a batch with stock that expires within 30 days is flagged")
    page = c.get("/receiving/batches?show=expiring").data.decode("utf-8")
    check(first_no in page and "Expiring soon" in page and "10 days left" in page,
          "the Batches & Expiry page lists it")
    for show in ("stock", "all"):
        check(c.get("/receiving/batches?show=" + show).status_code == 200,
              "/receiving/batches?show=%s renders" % show)
    check("expired or expiring within 30 days" in c.get("/dashboard").data.decode("utf-8"),
          "the home page warns about expiring batches")
    check(services.fefo_batch(cal["id"])["batch_no"] == first_no,
          "the batch to use first is the one that expires first (FEFO)")
    hlgc = db.query("products", name="Honey Calamansi Concentrate 300 mL")[0]
    line = [l for l in _prod_svc.default_dispensing(hlgc["id"], 10) if l["material_id"] == cal["id"]][0]
    check(line["lot_no"] == first_no and line["expiry_date"] == soon,
          "production dispensing fills in the batch no. and expiry to use first")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    nav = c.get("/receiving/").data.decode("utf-8")
    check("Batches &amp; Expiry" in nav, "the receiving menu has Batches & Expiry")

# 12e) Supplies In / Out names the batch: OUT from a batch, new stock IN
#      starts one, returns go back to theirs
def _batch(no):
    return [r for r in services.batch_rows(cal["id"]) if r["batch_no"] == no][0]


def _cal_stock():
    return services.current_stock("material", cal["id"])


with application.test_client() as c:
    login(c, "admin", "admin123")
    page = c.get("/supplies/move?material_id=%d&direction=OUT" % cal["id"]).data.decode("utf-8")
    check(first_no in page and 'id="stepBatch"' in page,
          "the IN / OUT form has a batch step listing the item's batches")
    before = _cal_stock()
    move = {"direction": "OUT", "category": "raw", "material_id": str(cal["id"]),
            "reason": "Used in production", "person": "Production team"}
    c.post("/supplies/move", data=dict(move, qty="20", batch_no=first_no))
    check(abs(_cal_stock() - before) < 0.001, "an OUT can't take more than the batch has left")
    c.post("/supplies/move", data=dict(move, qty="5", batch_no=first_no))
    last = sorted(db.read("stock_movements"), key=lambda m: m["id"])[-1]
    check(last["batch_no"] == first_no and abs(_cal_stock() - (before - 5)) < 0.001
          and _batch(first_no)["remaining"] == 11,
          "an OUT from a batch is recorded with its batch no. and comes off what the batch has left")
    _, loose = services.batch_choices(cal["id"])
    _, err = assets_service.record_supply_movement(
        cal["id"], "OUT", loose + 1, "Used in production", user_id=1, notify=False, batch_no="")
    check(bool(err) and "batch" in err, "an OUT with no batch no. is limited to stock from before batch numbers")
    _, err = assets_service.record_supply_movement(
        cal["id"], "IN", 2, "Returned unused", user_id=1, notify=False, batch_no=first_no)
    check(not err and _batch(first_no)["remaining"] == 13, "a return goes back to its batch")
    _, err = assets_service.record_supply_movement(
        cal["id"], "IN", 10, "Returned unused", user_id=1, notify=False, batch_no=first_no)
    check(bool(err), "a return can't put back more than went out of the batch")
    _, err = assets_service.record_supply_movement(
        cal["id"], "IN", 4, services.NEW_STOCK_REASON, user_id=1, notify=False,
        expiry_date="2000-01-01")
    check(bool(err), "new stock with an expiry date already passed is refused")
    later = (_d.fromisoformat(services.today_iso()) + _td(days=200)).isoformat()
    expect_no = services.next_batch_no("Calamansi")
    c.post("/supplies/move", data={"direction": "IN", "category": "raw", "material_id": str(cal["id"]),
                                   "reason": services.NEW_STOCK_REASON, "qty": "4",
                                   "expiry_date": later, "person": "Market"})
    hand = sorted(db.read("stock_movements"), key=lambda m: m["id"])[-1]
    check(hand["batch_no"] == expect_no and hand["batch_new"] and hand["expiry_date"] == later,
          "a delivery / purchase IN gets a new batch no. of its own, with its expiry")
    hand_row = _batch(expect_no)
    check(hand_row["remaining"] == 4 and hand_row["source"] == "Supplies IN",
          "Batches & Expiry lists a batch taken in by hand")
    check(int(services.next_batch_no("Calamansi")[-3:]) == int(expect_no[-3:]) + 1,
          "receiving carries on the same series after it")
    bmr = db.insert("batch_records", {"batch_no": "BMR-TEST-BATCH", "status": "Completed",
                                      "stock_posted": True,
                                      "dispensing": [{"material_id": cal["id"], "lot_no": expect_no.lower(),
                                                      "theoretical_qty": 1.5}]})
    check(_batch(expect_no)["remaining"] == 2.5,
          "a finished production batch comes off the batch its dispensing line names")
    db.delete("batch_records", bmr["id"])
    page = c.get("/supplies/%d" % cal["id"]).data.decode("utf-8")
    check(first_no in page and expect_no in page,
          "the item page lists its batches")
    page = c.get("/supplies/movements").data.decode("utf-8")
    check("Batch %s" % first_no in page, "the movements log shows the batch no.")
    for b in cal_boxes[:2]:
        db.update("receiving_boxes", b["id"], {"expiry_date": "2000-01-01"})
    _, err = assets_service.record_supply_movement(
        cal["id"], "OUT", 1, "Used in production", user_id=1, notify=False, batch_no=first_no)
    check(bool(err) and "expired" in err, "an expired batch can't go out for use")
    _, err = assets_service.record_supply_movement(
        cal["id"], "OUT", 1, "Damaged / expired", user_id=1, notify=False, batch_no=first_no)
    check(not err, "an expired batch goes out as Damaged / expired")

# 12f) An inspection started from a delivery page returns to that delivery
#      (after the next box of the same delivery, when ticked).
with application.test_client() as c:
    login(c, "admin", "admin123")
    c.post("/receiving/new", data={
        "supplier_id": "", "received_date": services.today_iso(),
        "material_id": [ginger["id"]], "qty_per_box": ["2"], "boxes": ["2"],
        "lot_no": [""], "expiry_date": [""], "packaging_condition": ["Good / intact"],
        "temperature_c": [""]})
    back_batch = max(db.read("receiving_batches"), key=lambda b: b["id"])
    back_boxes = services.receiving_box_rows(batch_id=back_batch["id"], status=services.BOX_AWAITING)
    check(len(back_boxes) == 2, "a delivery with two boxes to inspect (for the return test)")
    if len(back_boxes) == 2:
        page = c.get("/receiving/box/%d/inspect" % back_boxes[0]["id"],
                     headers={"Referer": "http://localhost/receiving/%d" % back_batch["id"]}).data.decode("utf-8")
        check('name="back" value="%d"' % back_batch["id"] in page,
              "opened from the delivery page, the inspection remembers the delivery")
        check('name="back"' not in c.get("/receiving/box/%d/inspect?back=99999" % back_boxes[0]["id"]).data.decode("utf-8"),
              "another delivery's id isn't taken as the way back")
        data = checklist()
        data.update(cleaned="1", usable_qty="2", acceptance="Accepted", back=str(back_batch["id"]), then="next")
        r = c.post("/receiving/box/%d/inspect" % back_boxes[0]["id"], data=data)
        check(r.headers.get("Location", "").endswith("/receiving/box/%d/inspect?back=%d" % (back_boxes[1]["id"], back_batch["id"])),
              "saving goes on to the next box of the same delivery")
        r = c.post("/receiving/box/%d/inspect" % back_boxes[1]["id"], data=data)
        check(r.headers.get("Location", "").endswith("/receiving/%d" % back_batch["id"]),
              "after the delivery's last box, back to the delivery page")

# 12g) A PO typed on the receive form fills its items; honey on it comes in
#      as containers in the same delivery, and counts on the PO by container.
import purchasing_service as _pur  # noqa: E402
_honey = db.query("raw_materials", name="Raw Honey")[0]
_sup = [s for s in db.read("suppliers") if services.supplier_approved(s)][0]
check(services.purchase_unit(_honey) == "container" and _honey["unit"] == "kg"
      and [r["unit"] for _, rows in _pur.item_choices() for r in rows if r["id"] == _honey["id"]] == ["container"],
      "honey is requested and ordered by the container (its stock stays in kg)")
# A PO as the purchasing pages make it (every field, mostly empty).
_po_fields = {k: None for k in (
    "advance_amount", "approved_at", "approved_by_name", "cancelled_at", "checked_at", "checked_by_name",
    "created_at", "created_by", "deliver_to", "delivered_at", "delivery_address", "delivery_contact",
    "delivery_instructions", "discount", "expected_delivery", "freight", "grand_total", "labor",
    "other_fees", "other_fees_note", "payment_terms", "pr_no", "prepared_at", "prepared_by_name",
    "purchase_request_id", "subtotal", "supplier_ack_date", "supplier_ack_name", "supplier_address",
    "supplier_contact", "supplier_contact_person", "supplier_reference", "supplier_tin",
    "supplier_type", "tax", "terms", "vat_rate", "vat_type")}
_line = {"amount": 0, "brand_model": "", "pr_item_id": None, "remarks": "", "requested_delivery": "", "unit_price": 0}
_po = db.insert("purchase_orders", dict(_po_fields, **{
    "po_no": "PO-HNY-T", "supplier_id": _sup["id"], "supplier_name": _sup["name"],
    "status": _pur.PO_APPROVED, "po_date": services.today_iso(), "grand_total": 0,
    "purchase_request_id": db.read("purchase_requests")[0]["id"], "pr_no": "PR-T",
    "items": [dict(_line, line_no=1, description="Raw Honey", material_id=_honey["id"], qty=3, unit="container"),
              dict(_line, line_no=2, description="Ginger", material_id=ginger["id"], qty=4, unit="kg")]}))
with application.test_client() as c:
    login(c, "receiving", "recv123")
    check('"PO-HNY-T"' in c.get("/receiving/new?po=none").data.decode("utf-8"),
          "the receive form's PO no. box offers the open POs")
    j = c.get("/receiving/new/po/%d" % _po["id"]).get_json()
    check(j and j["supplier_id"] == _sup["id"] and j["html"].count("data-po-line") == 2
          and "is-honey" in j["html"] and "Number of containers" in j["html"]
          and 'name="boxes"' in j["html"] and 'value="3"' in j["html"],
          "typing a PO loads its items, honey as its 3 containers")
    # Typed but not picked: refused, or the PO would never count the goods.
    _typed = {"po": "", "supplier_id": "", "received_date": services.today_iso(), "received_time": "09:00",
              "po_no": " po-hny-t", "material_id": [str(ginger["id"])], "qty_per_box": ["4"], "boxes": ["1"]}
    _n = len(db.read("receiving_batches"))
    _page = c.post("/receiving/new?po=none", data=_typed).data.decode("utf-8")
    r = c.post("/receiving/new/preview?po=none", data=_typed)
    check(len(db.read("receiving_batches")) == _n and "PO PO-HNY-T is open" in _page and "po-hny-t" in _page
          and r.status_code == 422 and b"PO-HNY-T is open" in r.data,
          "an open PO number that was typed but not picked is refused, on the preview too")
    _page = c.get("/honey/new").data.decode("utf-8")
    check("select.required" not in _page and "wz:validate" in _page,
          "logging honey of a supplier says that the supplier is missing")
with open(os.path.join(_HERE, "static", "js", "app.js"), encoding="utf-8") as _f:
    _js = _f.read()
check('addEventListener("focusin"' in _js and "if (!sync(combo)) combo.__picked = null;" in _js,
      "a search box tells a new choice from one that was already filled in, and lets the same one be picked again")
check("skipped.forEach(function (el) { el.disabled = false; });" in _js,
      "a wizard can be sent again after the browser's Back button")
with application.test_client() as c:
    login(c, "receiving", "recv123")
    r = c.post("/receiving/new?po=none", data={
        "po": str(_po["id"]), "supplier_id": "", "received_date": services.today_iso(),
        "received_time": "09:00", "po_no": "PO-HNY-T",
        "po_line_no": ["1", "2"], "material_id": [str(_honey["id"]), str(ginger["id"])],
        "qty_per_box": ["25", "4"], "boxes": ["3", "1"],
        "harvest_location": ["Smoke Farm", ""], "tree_type": ["Coconut", ""]})
    _b = max(db.read("receiving_batches"), key=lambda b: b["id"])
    _hc = services.delivery_honey(_b["id"])
    _bx = db.query("receiving_boxes", batch_id=_b["id"])
    check(r.status_code == 302 and _b["po_id"] == _po["id"] and len(_bx) == 1
          and len(_hc) == 3 and all(x["po_id"] == _po["id"] and x["po_line_no"] == 1 for x in _hc),
          "one delivery for the whole PO: 1 box of ginger and 3 honey containers")
    check(all((x["harvest_location"], x["tree_type"]) == ("Smoke Farm", "Coconut") for x in _hc),
          "the honey received keeps its harvest location and tree type")
    check(_pur.po_receipts(db.get("purchase_orders", _po["id"]))[1]["pending"] == 3,
          "the PO shows 3 containers of honey being checked")
    check("Honey containers in this delivery" in c.get("/receiving/%d" % _b["id"]).data.decode("utf-8"),
          "the delivery page lists its honey")
with application.test_client() as c:
    login(c, "admin", "admin123")
    inspect(c, _bx[0]["id"], cleaned="1", usable_qty="4", acceptance="Accepted")
    check(db.get("receiving_batches", _b["id"])["status"] == "Open"
          and db.get("purchase_orders", _po["id"])["status"] == _pur.PO_APPROVED,
          "the delivery and the PO wait for the honey's check")
    services.record_honey_qc(_hc[0]["id"], "Pass", 17, "Clear", user_id=1)
    services.record_honey_qc(_hc[1]["id"], "Pass", 17, "Clear", user_id=1)
    services.record_honey_qc(_hc[2]["id"], "Failed", 24, "Clear", user_id=1)
    _rc = _pur.po_receipts(db.get("purchase_orders", _po["id"]))[1]
    check(_rc["received"] == 2 and _rc["rejected"] == 1 and _rc["pending"] == 0,
          "on the PO: 2 containers received, the failed one recorded as rejected")
    check(db.get("receiving_batches", _b["id"])["status"] == "For Closing"
          and db.get("purchase_orders", _po["id"])["status"] == _pur.PO_APPROVED,
          "honey checked: the delivery can close; the PO still waits for the rejected container")
    _hl = [l for l in services.mrr_lines(db.get("receiving_batches", _b["id"])) if l.get("containers")]
    check(_hl and _hl[0]["unit"] == "container" and _hl[0]["accepted_qty"] == 2 and _hl[0]["rejected_qty"] == 1,
          "the receiving report counts the honey in containers, 1 rejected")
    page = c.get("/purchasing/%d" % _po["id"]).data.decode("utf-8")
    check("Rejected" in page, "the PO page shows what was rejected")
    page = c.get("/honey/%d" % _hc[2]["id"]).data.decode("utf-8")
    check("PO-HNY-T" in page and "Rejected" in page, "the failed container shows it was rejected on its PO")

# 12g) What materials cost over time, and what was spent
from datetime import date      # noqa: E402

import expenses_service        # noqa: E402
import prices_service          # noqa: E402

_today = services.today_iso()


def price_po(no, lines, **extra):
    """An issued PO: lines = (description, material id, qty, unit, unit price[, pr item])."""
    items = [dict(_line, line_no=n, description=d, material_id=m, qty=q, unit=u, unit_price=p,
                  amount=round(q * p, 2)) for n, (d, m, q, u, p) in enumerate(lines, 1)]
    return db.insert("purchase_orders", dict(_po_fields, **{
        "po_no": no, "supplier_id": _sup["id"], "supplier_name": _sup["name"], "status": _pur.PO_APPROVED,
        "approved_at": _today, "po_date": _today, "items": items,
        "subtotal": sum(i["amount"] for i in items), **extra}))


def accepted_box(po_, line_no, qty):
    item_ = po_["items"][line_no - 1]
    db.insert("receiving_boxes", {"po_id": po_["id"], "po_line_no": line_no, "material_id": item_["material_id"],
                                  "acceptance_status": "Accepted", "status": "Accepted", "declared_qty": qty,
                                  "good_qty": qty, "checked_at": services.now_iso()})
    _pur.sync_po_receipts(po_["id"])


def price_rows(po_):
    return db.query("material_prices", po_id=po_["id"])


_ging, _turm = (db.query("raw_materials", name=n)[0] for n in ("Ginger", "Turmeric"))
_n_prices = len(db.read("material_prices"))
# 1,000 of goods + 100 freight + 60 labor + 20 fees + 20 tax - 0: each peso costs 1.2
_ppo = price_po("PO-PRICE-1", [("Ginger", _ging["id"], 8, "kg", 100.0), ("Turmeric", _turm["id"], 4, "kg", 50.0)],
                freight=120, labor=60, other_fees=20, tax=30, discount=30)
_pur.sync_po_receipts(_ppo["id"])
check(len(db.read("material_prices")) == _n_prices, "no price is recorded before goods are accepted")
accepted_box(_ppo, 1, 4)
_row = price_rows(_ppo)[0]
check((_row["price"], _row["landed_price"]) == (100, 120)
      and db.get("raw_materials", _ging["id"])["unit_cost"] == 120
      and db.get("raw_materials", _turm["id"])["unit_cost"] == _turm["unit_cost"],
      "accepted goods set the cost, with their share of freight, fees, tax and discount")
accepted_box(_ppo, 1, 4)
check(len(price_rows(_ppo)) == 1, "one price per PO line, however many boxes")
check(prices_service.last_purchase_price(_ging["id"]) == 100, "the last price paid is before freight and fees")
_req = services.create_production_request(1, _500["id"], 1, [{"material_id": _ging["id"], "requested_qty": 2}], "Smoke")
check(_req["items"][0]["est_unit_cost"] == 100, "a request is estimated at the last price paid")
db.update("purchase_requests", _req["id"], {"status": "Approved", "items": [dict(
    _req["items"][0], status="Ordered", approved_qty=2)]})
with application.test_client() as c:
    login(c, "admin", "admin123")
    _page = c.get("/purchasing/new?request_id=%d" % _req["id"]).data.decode("utf-8")
    check("Last paid ₱100.00 per kg" in _page, "the PO form shows the last price paid")
    c.post("/catalog/materials", data={"id": str(_ging["id"]), "name": "Ginger", "unit_cost": "130"})
    c.post("/catalog/materials", data={"id": str(_ging["id"]), "name": "Ginger", "unit_cost": "130"})
_hist = prices_service.history(_ging["id"])
check(_hist[-1]["source"] == "Manual" and _hist[-1]["landed_price"] == 130 and _hist[-2]["source"] == "PO",
      "a cost typed on the materials list is logged, once")
accepted_box(_ppo, 1, 1)
check(db.get("raw_materials", _ging["id"])["unit_cost"] == 130, "a later box of an old line does not undo it")
_free = price_po("PO-PRICE-2", [("Ginger", _ging["id"], 1, "kg", 0.0)])
accepted_box(_free, 1, 1)
check(not price_rows(_free) and db.get("raw_materials", _ging["id"])["unit_cost"] == 130,
      "free goods never make a material free")

# Honey: bought by the container, counted by the kilo.
_hpo = price_po("PO-PRICE-3", [("Raw Honey", _raw["id"], 3, "container", 6000.0)])
_cost_before = db.get("raw_materials", _raw["id"])["unit_cost"]
_cans = [services.log_honey_containers(1, kg, 1, material_id=_raw["id"])[0][0] for kg in (30, 20)]
for _c in _cans:
    db.update("honey_containers", _c["id"], {"po_id": _hpo["id"], "po_line_no": 1})
services.record_honey_qc(_cans[0]["id"], "Failed", 24, "Clear", user_id=1)
check(not price_rows(_hpo) and db.get("raw_materials", _raw["id"])["unit_cost"] == _cost_before,
      "honey that failed sets no price")
services.record_honey_qc(_cans[1]["id"], "Pass", 17, "Clear", user_id=1)
check(price_rows(_hpo)[0]["price"] == 240 and db.get("raw_materials", _raw["id"])["unit_cost"] == 240,
      "honey: 2 containers at 6,000 over their 50 kg is 240 per kg")
_c = services.log_honey_containers(1, 10, 1, material_id=_raw["id"])[0][0]
db.update("honey_containers", _c["id"], {"po_id": _hpo["id"], "po_line_no": 1})
services.record_honey_qc(_c["id"], "Pass", 17, "Clear", user_id=1)
check([r["price"] for r in price_rows(_hpo)] == [300]
      and db.get("raw_materials", _raw["id"])["unit_cost"] == 300,
      "and the same row is corrected when another container of the line comes in")
check([r["cost"] for _, rows in _pur.item_choices() for r in rows if r["id"] == _raw["id"]] == [6000],
      "the request form expects the price of a container, not of a kilo")

# Bought by the box, counted by the piece: nobody can work that out.
_pc = next(m for m in db.read("raw_materials") if m.get("unit") == "pc" and m.get("unit_cost")
           and services.is_purchasable(m) and m["name"] != "Lemon")
_bpo = price_po("PO-PRICE-4", [(_pc["name"], _pc["id"], 2, "box", 500.0)], freight=100)
accepted_box(_bpo, 1, 2)
_row = price_rows(_bpo)[0]
check(_row["needs_price"] and _row["price"] is None
      and db.get("raw_materials", _pc["id"])["unit_cost"] == _pc["unit_cost"],
      "a PO in another unit leaves the cost alone")
with application.test_client() as c:
    login(c, "production", "prod123")
    check(c.post("/material-prices/needed/%d" % _row["id"], data={"price": "1"}).status_code == 403,
          "Production can't type a price")
with application.test_client() as c:
    login(c, "finance", "finance123")
    check("price per pc needed" in c.get("/material-prices/").data.decode("utf-8"),
          "Finance is asked for the price per piece")
    c.post("/material-prices/needed/%d" % _row["id"], data={"price": "0"})
    check(db.get("material_prices", _row["id"])["needs_price"], "a price of zero is refused")
    c.post("/material-prices/needed/%d" % _row["id"], data={"price": "20"})
    check(db.get("raw_materials", _pc["id"])["unit_cost"] == 22
          and not db.get("material_prices", _row["id"])["needs_price"],
          "the price typed is used, with its share of the freight")
    _page = c.get("/material-prices/%d" % _ging["id"]).data.decode("utf-8")
    check("<svg" in _page and "data-tip" in _page and "With freight and fees" in _page and "PO-PRICE-1" in _page,
          "a material's page draws its price over time")

# Another unit: pieces in stock or on a recipe can't become boxes, and a price
# typed for a piece is never the cost of a box.
db.update("raw_materials", _pc["id"], {"stock_qty": 40})
with application.test_client() as c:
    login(c, "admin", "admin123")
    _page = c.post("/catalog/materials", data={"id": str(_pc["id"]), "name": _pc["name"], "unit": "box",
                                               "unit_cost": "500", "cost_unit": "box"},
                   follow_redirects=True).data.decode("utf-8")
    check("be turned into box" in _page and db.get("raw_materials", _pc["id"])["unit"] == "pc",
          "40 pieces in stock don't become 40 boxes when the unit is changed")
_pc = db.insert("raw_materials", dict({k: v for k, v in _pc.items() if k != "id"},
                                      name="Smoke cap counted in pieces", stock_qty=0, unit_cost=22))
_upo = price_po("PO-PRICE-5", [(_pc["name"], _pc["id"], 2, "pack", 300.0)])
accepted_box(_upo, 1, 2)
_row = price_rows(_upo)[0]
with application.test_client() as c:
    login(c, "admin", "admin123")
    _edit = {"id": str(_pc["id"]), "name": _pc["name"], "unit": "box"}
    c.post("/catalog/materials", data=dict(_edit, unit_cost="22", cost_unit="pc"))
    c.post("/catalog/materials", data=dict(_edit, unit_cost="22"))
    c.post("/catalog/materials", data=_edit)
    check(db.get("raw_materials", _pc["id"])["unit"] == "pc", "a new unit needs a cost for that unit")
    c.post("/catalog/materials", data=dict(_edit, unit_cost="500", cost_unit="box"))
    check(db.get("raw_materials", _pc["id"])["unit_cost"] == 500 and db.get("material_prices", _row["id"])["unit"] == "box",
          "with it the unit changes, and a waiting price is asked for per box")
    c.post("/material-prices/needed/%d" % _row["id"], data={"price": "20", "unit": "pc"})
    check(db.get("material_prices", _row["id"])["needs_price"] and db.get("raw_materials", _pc["id"])["unit_cost"] == 500,
          "a price typed for a piece is refused once it is counted by the box")
    _chg = prices_service.with_changes(prices_service.history(_pc["id"]))
    check(_chg[-1]["unit"] == "box" and _chg[-1]["change"] is None and _chg[-2]["unit"] != "pc",
          "prices in different units are not compared")
    c.post("/catalog/materials", data=dict(_edit, unit="pack", unit_cost="310", cost_unit="pack"))
    _row = db.get("material_prices", _row["id"])
    check(not _row["needs_price"] and _row["price"] == 300 and db.get("raw_materials", _pc["id"])["unit_cost"] == 310,
          "counted in the unit it was bought in, the PO's own price is known")
    c.post("/catalog/materials", data=dict(_edit, unit="pc", unit_cost=str(_pc["unit_cost"]), cost_unit="pc"))

# Honey ordered by volume or weight is not a container each.
for _unit_, _qty_, _got in (("L", 40, 40), ("gal", 1, 10.568), ("g", 5000, 56000)):
    _lpo = price_po("PO-HNY-%s" % _unit_, [("Raw Honey", _raw["id"], _qty_, _unit_, 400.0)])
    _cost_before = db.get("raw_materials", _raw["id"])["unit_cost"]
    for _ in range(2):
        _c = services.log_honey_containers(1, 28, 1, material_id=_raw["id"])[0][0]
        db.update("honey_containers", _c["id"], {"po_id": _lpo["id"], "po_line_no": 1})
        services.record_honey_qc(_c["id"], "Pass", 17, "Clear", user_id=1)
    check(price_rows(_lpo)[0]["needs_price"] and db.get("raw_materials", _raw["id"])["unit_cost"] == _cost_before
          and abs(_pur.po_receipts(_lpo)[1]["received"] - _got) < 0.01
          and db.get("purchase_orders", _lpo["id"])["status"] == _pur.PO_DELIVERED,
          "honey ordered in %s: 56 kg received counts in %s, and the price per kg is asked for" % (_unit_, _unit_))

# Expenses: every peso once.
_all = expenses_service.all_lines()
_of = [l for l in _all if l["source"] == "po" and l["source_id"] == _ppo["id"]]
check(abs(sum(l["amount"] for l in _of) - 1200) < 0.005
      and sorted(l["category"] for l in _of) == ["Labor", "Other", "Raw materials", "Raw materials", "Transport & freight"],
      "a PO's lines, freight, labor and fees add up to its total, each in its category")
_pr = db.insert("purchase_requests", {"type": "supply", "status": "Ordered", "created_at": services.now_iso(),
                                      "requestor_id": 1, "items": [
    {"item_id": 1, "name": "Ginger", "budget_category": "Office supplies", "status": "Received"}]})
_cat_po = price_po("PO-CAT", [("Ginger", _ging["id"], 1, "kg", 10.0), ("Unlisted thing", None, 1, "pc", 5.0)],
                   purchase_request_id=_pr["id"])
_cat_po["items"][0]["pr_item_id"] = 1
_cat_po = db.update("purchase_orders", _cat_po["id"], {"items": _cat_po["items"]})
check([l["category"] for l in sorted((l for l in expenses_service.all_lines() if l["source"] == "po"
                                      and l["source_id"] == _cat_po["id"]), key=lambda l: -l["amount"])]
      == ["Office supplies", "Other"], "the request's budget category comes first; an unknown item is Other")
_before_cancel = sum(l["amount"] for l in expenses_service.all_lines())
db.update("purchase_orders", _cat_po["id"], {"status": _pur.PO_CANCELLED})
check(abs(_before_cancel - sum(l["amount"] for l in expenses_service.all_lines()) - 15) < 0.005,
      "a cancelled PO is not an expense")
# The ledger and the report say the same of a PO cancelled after part of it
# came in (nothing) and of one closed short (all of it).
_partly = [price_po("PO-LEDGER-%d" % n, [("Ginger", _ging["id"], 4, "kg", 25.0)], freight=10, grand_total=110.0)
           for n in (1, 2)]
for _p in _partly:
    accepted_box(_p, 1, 1)
_pur.cancel_purchase_order(_partly[0]["id"], {"id": 1})
_pur.mark_delivered(_partly[1]["id"], {"id": 1})
for _p, _want in zip(_partly, (0, 110)):
    _on_ledger = sum(e["credit"] - e["debit"] for e in _pur.ledger_entries(_sup["id"]) if e["po_id"] == _p["id"])
    _spent = sum(l["amount"] for l in expenses_service.all_lines() if l["source"] == "po" and l["source_id"] == _p["id"])
    check(_on_ledger == _want and abs(_spent - _want) < 0.005,
          "a part-received PO %s counts %s, as on the supplier's ledger" % ("closed short" if _want else "cancelled", _want))
_asset = db.read("assets")[0]


def spent_on_upkeep():
    return round(sum(l["amount"] for l in expenses_service.all_lines() if l["source"] == "maintenance"), 2)


_upkeep = spent_on_upkeep()
with application.test_client() as c:
    login(c, "admin", "admin123")
    for _status, _cost, _on_po in (("Completed", "111", ""), ("In Progress", "22", ""),
                                   ("Scheduled", "3000", ""), ("Completed", "4000", "1")):
        c.post("/assets/maintenance", data={
            "asset_id": str(_asset["id"]), "type": "Repair", "performed_on": _today, "performed_by": "Ana",
            "status": _status, "description": "Smoke", "cost": _cost, "parts_on_po": _on_po})
check(spent_on_upkeep() == round(_upkeep + 133, 2),
      "maintenance counts once started; planned work and parts bought on a PO do not")
with application.test_client() as c:
    login(c, "finance", "finance123")
    _n = len(db.read("expenses"))
    for _bad in ({"amount": "0"}, {"amount": "nan"}, {"category": "Snacks"}, {"description": " "},
                 {"spent_on": "2999-01-01"}, {"spent_on": ""}, {"qty": "-1"}, {"spent_on": "0025-12-20"},
                 {"spent_on": "1999-12-31"}):
        c.post("/expenses/new", data=dict({"category": "Utilities", "description": "Electricity", "amount": "10",
                                           "spent_on": _today}, **_bad))
    c.post("/expenses/new", data={"category": "Utilities", "description": "Electricity", "amount": "10",
                                  "spent_on": _today, "receipt": (io.BytesIO(b"hello"), "bill.pdf")},
           content_type="multipart/form-data")
    check(len(db.read("expenses")) == _n, "a wrong expense or receipt is not saved")
    r = c.post("/expenses/new", data={
        "category": "Cleaning & production supplies", "description": "=Dishwashing liquid", "amount": "1,250.50",
        "qty": "2", "unit": "gal", "payee": "Smoke Store", "reference": "OR-77", "spent_on": _today,
        "receipt": (io.BytesIO(_png()), "or.png")}, content_type="multipart/form-data")
    _exp = db.read("expenses")[-1]
    check(r.status_code == 302 and _exp["amount"] == 1250.5 and _exp["receipt_file"]
          and c.get("/expenses/%d/receipt" % _exp["id"]).mimetype == "image/jpeg"
          and c.get("/expenses/%d" % _exp["id"]).status_code == 200, "Finance adds an expense with its receipt")
    _page = c.get("/expenses/?by=week").data.decode("utf-8")
    check(all(x in _page for x in expenses_service.CATEGORIES[3:5]) and "Marketplace fees" in _page
          and "<svg" in _page and "Smoke Store" in _page and "payments to suppliers" in _page
          and "for batch costing only" in _page,
          "the report shows every category, the chart, the lines, and what is not added")
    check("/purchasing/%d" % _ppo["id"] in _page and "/assets/%d" % _asset["id"] not in _page
          and _asset["name"].split(" (")[0].replace("&", "&amp;").replace("'", "&#39;") in _page,
          "Finance can open the POs; equipment it can't open is only named")
    _csv = c.get("/expenses/export.csv?by=week").data.decode("utf-8-sig")
    check("Marketplace fees" in _csv and "'=Dishwashing liquid" in _csv and "PO-PRICE-1" in _csv,
          "the CSV has the table and every line")
    for _by in ("week", "month", "year"):
        _rep = expenses_service.report(expenses_service.clean_filters({"by": _by}))
        check(abs(sum(p["total"] for p in _rep["periods"]) - _rep["total"]) < 0.01
              and abs(sum(x["total"] for x in _rep["categories"]) - _rep["total"]) < 0.01
              and [x["name"] for x in _rep["categories"]] == expenses_service.CATEGORIES,
              "by %s, the periods and the categories add up to the total" % _by)
    r = c.post("/expenses/new", data={"category": "Labor", "description": "Wages", "amount": "5", "spent_on": "0025-12-20"})
    check(b"the year 25 is too long ago" in r.data and b'min="2000-01-01"' in r.data, "a mistyped year is pointed out")
    check(all(c.get("/expenses/%s?%sby=%s" % (_p, _q, _by)).status_code == 200
              for _p in ("", "export.csv") for _by in ("week", "month", "year")
              for _q in ("from=9999-01-01&", "from=9998-01-01&to=9999-12-31&", "from=0001-01-01&to=0001-02-01&",
                         "to=0001-01-01&", "from=0001-01-01&to=9999-12-31&", "from=x&to=2026-13-45&")),
          "dates out of reach never break the report or its CSV")
    _total = expenses_service.report(expenses_service.clean_filters({}))["total"]
    c.post("/expenses/%d/void" % _exp["id"], data={"reason": ""})
    check(not db.get("expenses", _exp["id"])["voided"], "voiding needs a reason")
    c.post("/expenses/%d/void" % _exp["id"], data={"reason": "Entered twice"})
    check(db.get("expenses", _exp["id"])["voided"] and "Entered twice" in c.get("/expenses/").data.decode("utf-8")
          and abs(_total - 1250.5 - expenses_service.report(expenses_service.clean_filters({}))["total"]) < 0.01,
          "a voided expense stays on record and leaves the total")
_wk = expenses_service.periods_between(date(2026, 12, 30), date(2027, 1, 5), "week")
check([(p["start"].isoformat(), p["end"].isoformat()) for p in _wk]
      == [("2026-12-28", "2027-01-03"), ("2027-01-04", "2027-01-10")], "weeks run Monday to Sunday, across years")

# 12h) A cursive stand-in e-signature, drawn from the user's name
import profiles as _profiles  # noqa: E402
with application.test_client() as c:
    login(c, "superadmin", "super123")
    _u = db.query("users", username="marketing")[0]
    c.post("/users/%d/profile" % _u["id"], data={"action": "make_signature"})
    _u = db.get("users", _u["id"])
    _fonts = any(os.path.isfile(os.path.join(d, f)) for d in _profiles.FONT_DIRS for f in _profiles.SIGNATURE_FONTS)
    check(not _fonts or (_profiles.image_path(_u, "signature")
                         and c.get("/users/%d/image/signature" % _u["id"]).status_code == 200),
          "the Super Admin can make a cursive e-signature for a user")

# 12i) Notifications: news for everyone told, a link only to a page they may open
import notifications as _notes_mod  # noqa: E402

with application.test_client() as c:
    login(c, "production", "prod123")
    _delivery = next(n for n in reversed(db.query("notifications", user_id=_user["production"]["id"]))
                     if "Received at the Receiving Area" in n["message"])
    _page = c.get("/notifications/").data.decode("utf-8")
    check(_delivery["message"][:40] in _page and 'href="%s"' % _delivery["link"] not in _page,
          "Production hears of a delivery without a link to a page it can't open")
_broken = []
for _name in ("superadmin", "admin", "receiving", "production", "packing", "packer1", "packer2", "assets", "finance"):
    with application.test_client() as c:
        with c.session_transaction() as _s:
            _s["user_id"] = _user[_name]["id"]
        with application.app_context():
            _links = {n["link"] for n in db.query("notifications", user_id=_user[_name]["id"]) if n.get("link")}
            _links -= {"/purchasing/%d" % p["id"] for p in db.read("purchase_orders")
                       if not p.get("purchase_request_id")}     # this test's own shortcuts
            _shown = {l for l in _links if _notes_mod.may_open(_user[_name], l)}
        _broken += ["%s %s" % (_name, l) for l in _links
                    if (c.get(l).status_code in (403, 404)) == (l in _shown)]
check(not _broken, "every link shown opens, and only closed pages lose theirs (%s)" % (", ".join(_broken[:5]) or "all"))

# 12j) What's next: true for the record's status, for a role that may do it,
#      shown once, and linked only for people who may open the page
import html as _html              # noqa: E402

import next_step as _next         # noqa: E402
import packing_service as _pack   # noqa: E402
import production_service as _prod  # noqa: E402
from flask import template_rendered  # noqa: E402

_RECORDS = {"/receiving/%d": "receiving_batches", "/receiving/box/%d": "receiving_boxes",
            "/receiving/ncr/%d": "nonconformance_reports", "/honey/%d": "honey_containers",
            "/production/batch/%d": "batch_records", "/requests/%d": "purchase_requests",
            "/purchasing/%d": "purchase_orders", "/packing-requests/%d": "packing_requests",
            "/packing/%d": "packing_runs", "/orders/%d": "sales_orders"}
_seen = []


def _whole(table, r):
    """Not one of the bare rows this test inserted as a shortcut."""
    return {"receiving_boxes": lambda: r.get("batch_id") and r.get("box_code"),
            "purchase_orders": lambda: r.get("purchase_request_id"),
            "purchase_requests": lambda: all("requested_qty" in i for i in r.get("items") or []),
            "sales_orders": lambda: all("line_total" in i for i in r.get("items") or []),
            }.get(table, lambda: True)()


def _remember(sender, template, context, **extra):
    _seen.append(context.get("page_next"))


template_rendered.connect(_remember, application)
_wrong, _opened, _records = [], 0, set()
for _name in ("superadmin", "admin", "receiving", "production", "packing", "packer1", "assets", "finance",
              "service", "marketing"):
    with application.test_client() as c:
        with c.session_transaction() as _s:
            _s["user_id"] = _user[_name]["id"]
        c.post("/settings/notes", data={"show": "1"})
        _paths = [(r.rule, "") for r in application.url_map.iter_rules()
                  if "GET" in r.methods and not r.arguments and r.endpoint in pages]
        _paths += [(url % r["id"], url) for url, t in _RECORDS.items()
                   for r in [r for r in db.read(t) if _whole(t, r)][-25:]]
        _links = {}
        for _path, _kind in _paths:
            _seen.clear()
            r = c.get(_path)
            if r.status_code != 200 or b"<main" not in r.data:
                continue
            _page, _n = _html.unescape(r.data.decode("utf-8")), _seen[-1]
            _opened += 1
            _records |= {_kind} if _kind else set()
            _strip, _box = 'class="next-strip ' in _page, " data-whats-next>" in _page
            if not _n or _strip == _box or (_kind and _page.count(_n["text"]) != 1):
                _wrong.append("%s %s: %s" % (_name, _path, "not shown once"))
                continue
            _wrong += ["%s: %s can't do it" % (_path, role) for role in _n["roles"]
                       if not _security.can({"role": role}, _n["module"])]
            if _n["link"]:
                _links.setdefault(_n["link"], _path)
        _wrong += ["%s %s -> %s" % (_name, p, l) for l, p in _links.items() if c.get(l).status_code != 200]
template_rendered.disconnect(_remember, application)
check(_opened > 300 and _records == set(_RECORDS) and not _wrong,
      "what is next is on every page once, by a role that may do it, with a link that opens (%d pages; %s)"
      % (_opened, "; ".join(_wrong[:5]) or "all"))


def _all_differ(what, steps):
    texts = [s["text"] for s in steps.values()]
    same = [k for k, s in steps.items() if texts.count(s["text"]) > 1 or not s["text"].strip() or "{" in s["text"]]
    blocked = [k for k, s in steps.items() if any(not _security.can({"role": r}, s["module"]) for r in s["roles"])]
    check(not same and not blocked, "what is next changes with the status of %s (%s)" % (
        what, ", ".join(same + blocked) or "%d cases" % len(steps)))


_boss = _user["superadmin"]
with application.test_request_context("/"):
    _b = {"id": 1, "lane": "raw", "box_code": "RB-1", "stage": "Receiving Area", "ncr_id": None, "ncr_status": None}
    _wait, _good = dict(_b, status="Awaiting Inspection"), dict(_b, status="Accepted", stage="Storage Area")
    _held = dict(_b, status="On Hold", ncr_id=1, ncr_status="Open")
    _doc = {"id": 1, "status": "For Closing", "dr_no": "DR-1"}
    _doc.update({k: "x.pdf" for k in ("dr_file", "or_file", "ar_file", "dr_proof", "delivery_proof")})
    _doc = next((d for d in db.read("receiving_batches") if services.has_delivery_document(d)), _doc)
    _open_batch = dict(_doc, status="Open")
    _bare = {"id": 1, "status": "For Closing"}
    _all_differ("a delivery", {
        "empty": _next.delivery(_open_batch, [], [], _boss), "waiting": _next.delivery(_open_batch, [_wait], [], _boss),
        "honey waiting": _next.delivery(_open_batch, [], [{"id": 1, "status": "Pending QC"}], _boss),
        "no document": _next.delivery(_bare, [_good], [], _boss),
        "to close": _next.delivery(dict(_doc, status="For Closing"), [_good, _held], [], _boss),
        "closed": _next.delivery(dict(_doc, status="Completed"), [_good], [], _boss),
        "closed, on hold": _next.delivery(dict(_doc, status="Completed"), [_good, _held], [], _boss),
        "closed, nothing accepted": _next.delivery(
            dict(_doc, status="Completed"), [dict(_held, status="Rejected", ncr_status="Closed")], [], _boss)})
    _all_differ("a box", {
        "waiting": _next.box(_wait, _boss), "supplies": _next.box(dict(_wait, lane="supplies"), _boss),
        "stored": _next.box(_good, _boss), "another first": _next.box(_good, _boss, dict(_good, id=2, box_code="RB-2")),
        "in use": _next.box(dict(_good, stage="Production Area"), _boss),
        "used": _next.box(dict(_good, stage="Consumed"), _boss),
        "held, no report": _next.box(dict(_b, status="On Hold"), _boss)})
    _all_differ("a hold / rejection report", {
        "hold": _next.hold_report({"id": 1, "status": "Open"}, "On Hold", _boss),
        "rejected": _next.hold_report({"id": 1, "status": "Open"}, "Rejected", _boss),
        "hold, apart": _next.hold_report({"id": 1, "status": "Open", "contained_at": "x"}, "On Hold", _boss),
        "rejected, apart": _next.hold_report({"id": 1, "status": "Open", "contained_at": "x"}, "Rejected", _boss),
        "decided": _next.hold_report({"id": 1, "status": "Dispositioned", "disposition": "return"}, "Rejected", _boss),
        "released": _next.hold_report({"id": 1, "status": "Dispositioned"}, "Accepted", _boss),
        "closed": _next.hold_report({"id": 1, "status": "Closed"}, "Accepted", _boss)})
    _c = {"id": 1, "available_kg": 12.0}
    _all_differ("a honey container", {
        "to check": _next.honey(dict(_c, status="Pending QC"), [], _boss),
        "passed": _next.honey(dict(_c, status="Pass"), [], _boss),
        "failed": _next.honey(dict(_c, status="Failed"), [], _boss),
        "reserved": _next.honey(dict(_c, status="Pass", available_kg=0), [{"id": 1, "batch_no": "B-1"}], _boss),
        "used": _next.honey(dict(_c, status="Pass", available_kg=0), [], _boss)})
    _live = dict(next(r for r in db.read("batch_records") if r.get("steps") and r.get("dispensing")),
                 status="In Progress", disposition="")
    _signed = [dict(l, conducted_by=1, checked_by=1) for l in _live["dispensing"]]
    _stages = {
        "dispensing": dict(_live, dispensing=[dict(l, conducted_by=None, checked_by=None) for l in _signed]),
        "procedure": dict(_live, dispensing=_signed, steps=[dict(s, done=False) for s in _live["steps"]]),
        "finish": dict(_live, dispensing=_signed, steps=[dict(s, done=True) for s in _live["steps"]])}
    check(all(_prod.stage(r) == k for k, r in _stages.items()), "the batch cases are at the stage they stand for")
    _bs = {k: _next.batch(r, [], _boss) for k, r in _stages.items()}
    _done = next(r for r in db.read("batch_records") if r.get("status") == "Completed")
    _bs.update({"cancelled": _next.batch(dict(_done, status="Cancelled"), [], _boss),
                "approved": _next.batch(dict(_done, disposition="APPROVED"), [], _boss),
                "disapproved": _next.batch(dict(_done, disposition="DISAPPROVED"), [], _boss)})
    _bs["short"] = _next.batch(_stages["finish"], [{"name": "Raw Honey", "source": "bought"}], _boss)
    _bs["short of leftovers"] = _next.batch(
        _stages["finish"], [{"name": "Ginger Powder (bulk)", "source": "leftover"}], _boss)
    _bs["none made"] = _next.batch(dict(_done, disposition="APPROVED", outputs=[
        dict(o, actual_qty=0) for o in _prod.outputs_of(_done)]), [], _boss)
    _all_differ("a batch", _bs)
    _item = {"name": "Jar", "qty": 5, "approved_qty": 5, "unit": "pcs", "material_id": 1,
             "status": "Ordered"}
    _pr = {"id": 999999, "items": [_item]}
    _all_differ("a purchase request", {
        "new": _next.purchase_request(dict(_pr, status="Pending Approval"), [], _boss),
        "checked": _next.purchase_request(dict(_pr, status="For Final Approval", checked_by_name="Ana"), [], _boss),
        "approved": _next.purchase_request(dict(_pr, status="Approved"), [], _boss),
        "rejected": _next.purchase_request(dict(_pr, status="Rejected"), [], _boss),
        "ordered": _next.purchase_request(dict(_pr, status="Ordered", items=[]), [
            {"id": 9, "po_no": "PO-9", "status": "Prepared", "items": []}], _boss),
        "received": _next.purchase_request(dict(_pr, status="Received", items=[]), [], _boss),
        "closed short": _next.purchase_request(dict(_pr, status="Ordered", items=[]), [
            {"id": 999999, "po_no": "PO-9", "status": "Delivered", "items": [
                {"line_no": 1, "description": "Jar", "qty": 5, "unit": "pcs"}]}], _boss)})
    _po = dict(next(p for p in db.read("purchase_orders") if p.get("status") == "Approved" and p.get("items")),
               id=999999, purchase_request_id=None, supplier_id=None)
    _real_lines, _line = _next.pur.lines_to_receive, {"remaining": 5, "pending": 0, "boxes": 1}

    def _arriving(**line):
        _next.pur.lines_to_receive = lambda po: [dict(_line, **line)]
        try:
            return _next.purchase_order(dict(_po, status="Approved"), _boss)
        finally:
            _next.pur.lines_to_receive = _real_lines

    _all_differ("a purchase order", {
        "partly received": _arriving(), "being inspected": _arriving(pending=5, remaining=0),
        "part being inspected": _arriving(pending=2), "all received": _arriving(remaining=0),
        "prepared": _next.purchase_order(dict(_po, status="Prepared"), _boss),
        "checked": _next.purchase_order(dict(_po, status="For Final Approval"), _boss),
        "supplier not approved": _next.purchase_order(dict(_po, status="Prepared", supplier_id=999999), _boss),
        "issued": _next.purchase_order(dict(_po, status="Approved"), _boss),
        "delivered": _next.purchase_order(dict(_po, status="Delivered"), _boss),
        "cancelled": _next.purchase_order(dict(_po, status="Cancelled"), _boss)})
    _rq = {"id": 1, "team_id": 1}
    # Team 1 holds 50 of product 1, 2 of product 2 and nothing of product 3.
    _real_stock, _next.packing.stock_of = _next.packing.stock_of, lambda team: {("product", 1): 50.0, ("product", 2): 2.0}
    _p5, _p2, _p3 = ({"not_packed": 5, "overdue": False, "ordered": 5, "lines": [{"item_id": i, "not_packed": 5}]}
                     for i in (1, 2, 3))
    _p0 = {"not_packed": 0, "overdue": False, "ordered": 5, "lines": []}
    _all_differ("a packing request", {
        "waiting": _next.packing_request(dict(_rq, status=_pack.WAITING), _p5, [], _boss),
        "partly": _next.packing_request(dict(_rq, status=_pack.PARTLY), _p5, [], _boss),
        "partly, all packed": _next.packing_request(dict(_rq, status=_pack.PARTLY), _p0, [], _boss),
        "partly, none held": _next.packing_request(dict(_rq, status=_pack.PARTLY), _p3, [], _boss),
        "released": _next.packing_request(dict(_rq, status=_pack.RELEASED), _p5, [], _boss),
        "released, some held": _next.packing_request(dict(_rq, status=_pack.RELEASED), _p2, [], _boss),
        "released, none held": _next.packing_request(dict(_rq, status=_pack.RELEASED), _p3, [], _boss),
        "overdue": _next.packing_request(dict(_rq, status=_pack.RELEASED), dict(_p5, overdue=True), [], _boss),
        "packed": _next.packing_request(dict(_rq, status=_pack.RELEASED), _p0, [{"status": "Packed"}], _boss),
        "sent": _next.packing_request(dict(_rq, status=_pack.RELEASED), _p0, [], _boss),
        "materials only": _next.packing_request(
            dict(_rq, status=_pack.RELEASED), dict(_p0, ordered=0), [], _boss),
        "rejected": _next.packing_request(dict(_rq, status=_pack.REJECTED), _p5, [], _boss),
        "cancelled": _next.packing_request(dict(_rq, status=_pack.CANCELLED), _p5, [], _boss)})
    check(_next.packing_request(dict(_rq, status=_pack.PARTLY), _p3, [], _boss)["roles"] == ("production_head",),
          "with nothing in the team's hands, Production is the one to act")
    _next.packing.stock_of = _real_stock
    _all_differ("a packing run", {s: _next.packing_run({"id": 1, "status": s}, None, _boss) for s in (
        "In Progress", "Packed", "Disbursed", "Handed to Courier", "Cancelled")})
    _all_differ("a sales order", {s: _next.sales_order({"id": 999999, "status": s}, [], 0, _boss)
                                  for s in ("Pending", "Confirmed", "Delivered", "Cancelled")})

# Links only to pages the reader may open; addresses typed wrong; column widths.
import charts as _charts
with application.test_client() as c:
    login(c, "production", "prod123")
    _with_po = [p for p in db.read("purchase_orders") if p.get("purchase_request_id")
                and db.get("purchase_requests", p["purchase_request_id"])]
    _pages = [c.get("/requests/%d" % p["purchase_request_id"]) for p in _with_po]
    check(any(r.status_code == 200 and b"PO" in r.data for r in _pages)
          and not any(re.search(rb'href="/purchasing/\d+"', r.data) for r in _pages),
          "a request names its purchase orders without a link for someone who can't open them")
with application.test_client() as c:
    login(c, "superadmin", "super123")
    check([c.get(u).status_code for u in ("/production/daily-report?month=9999-12", "/production/daily-report?month=0001-01",
                                          "/supplies/move?material_id=bad", "/assets/move?asset_id=bad")] == [200] * 4,
          "a month or an item that doesn't exist in the address is no error")
    _wide = []
    for _u in ("/catalog/", "/packing-requests/", "/costing/", "/material-prices/", "/assets/", "/additions/",
               "/products-in-out/", "/receiving/", "/production/", "/packing/", "/honey/"):
        for _cols in re.findall(r"--prt-cols: ([^\"]+)\"", c.get(_u).data.decode("utf-8")):
            _mins = [int(n) for n in re.findall(r"(?:minmax\(|^|(?<= ))(\d+)px", _cols)]
            if sum(_mins) + 14 * (len(_mins) - 1) + 36 > 882:
                _wide.append(_u)
    check(not _wide, "the columns of the card tables fit where they are not stacked (%s)" % (", ".join(_wide) or "all"))
    _page = c.get("/costing/").data.decode("utf-8")
    check(all('data-label="%s"' % l in _page for l in ("Made", "Cost", "Possible income", "Possible profit"))
          and 'data-label="Cost before"' in c.get("/material-prices/").data.decode("utf-8"),
          "stacked rows name their cells")
_who = db.read("assets")[0]["id"]
check(all(_assets.record_maintenance(_who, _assets.MAINTENANCE_TYPES[0], services.today_iso(), "Ana",
                                     _assets.MAINTENANCE_STATUS[0], cost=v)[1] for v in ("nan", "abc", "-1"))
      and not any(v != v for v in [services._to_float(m.get("cost")) for m in db.read("maintenance_logs")]),
      "a maintenance cost that isn't a number is refused")
with application.test_client() as c:
    login(c, "packer1", "member123")
    _page = c.get("/packing-requests/new").data.decode("utf-8")
    _some = next(p for p in services.sellable_products() if p["stock_qty"] > 0)
    check(re.search(r'<option value="%d"[^>]*data-stock="%s"' % (_some["id"], re.escape("%g" % _some["stock_qty"])), _page),
          "asking for stock shows what Production has")
    # The runs and requests listed don't add file reads.
    _real_read, _reads = db.read, []

    def _counted(name):
        _reads.append(name)
        return _real_read(name)
    _many = {}
    for _times in (0, 30):
        _runs, _asks = db.read("packing_runs"), db.read("packing_requests")
        _again = next(r for r in _asks if r["status"] == "Released" and r["channel"] == "Shopee")
        db.write("packing_runs", _runs + [dict(_runs[-1], id=90000 + i) for i in range(_times)])
        db.write("packing_requests", _asks + [dict(_again, id=90000 + i) for i in range(_times)])
        db.read = _counted
        try:
            for _u in ("/packing/", "/packing/new", "/packing/history", "/packing-requests/"):
                _reads.clear()
                c.get(_u)
                _many.setdefault(_u, []).append(len(_reads))
        finally:
            db.read = _real_read
            db.write("packing_runs", _runs)
            db.write("packing_requests", _asks)
    check(all(a == b for a, b in _many.values()), "the packing pages read their files once, however many runs (%s)" % _many)
_axis = re.findall(r'text-anchor="end"[^>]*>([^<]+)</text>', str(_charts.stacked_columns(
    [{"label": "Mon", "net": 3, "by_platform": {"Shopee": 3}}], ["Shopee"], {"Shopee": "red"}, money=False)))
check(_axis == ["0", "1", "2", "3", "4"], "an axis of counts has whole numbers (%s)" % ", ".join(_axis))
check('width:0' not in str(_charts.paired_bars([{"n": "A", "x": 5, "y": 0}], "n", [("x", "X"), ("y", "Y")],
                                               {"X": "red", "Y": "blue"})), "nothing draws no bar")
import threading as _threading
_race = honey_container(20, 15.1)
_got = []
_thr = [_threading.Thread(target=lambda: _got.append(services.allocate_honey_container(
    _race["id"], services.HONEY_PASS_PRODUCTS[0], 15, 1)[1])) for _ in range(4)]
[t.start() for t in _thr], [t.join() for t in _thr]
check(_got.count(None) == 1 and kept_kg(_race) == 5, "honey can't be taken twice at the same moment")

# 12k) The slips that cost money or stock: each is refused, or counted right.
import threading as _threads       # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from werkzeug.datastructures import MultiDict   # noqa: E402

import assets_service              # noqa: E402
import finance_service             # noqa: E402

_ago = lambda days: (date.today() - timedelta(days=days)).isoformat()   # noqa: E731


def new_item(name, qty=0, **extra):
    return db.insert("raw_materials", dict({
        "name": name, "category": "raw", "subcategory": "Raw materials", "unit": "kg", "track_mode": "weight",
        "stock_qty": qty, "reorder_level": 0, "supplier_id": None, "unit_cost": 10.0, "expiry_date": "",
        "storage_location": "Storage Area", "created_at": services.now_iso()}, **extra))


def deliver(po_, per, boxes, material=None, line_no=1, day=None, **extra):
    """(delivery, boxes, error) against a PO, or without one for ``material``."""
    line = dict(material_id=material or po_["items"][line_no - 1]["material_id"], qty_per_box=per, boxes=boxes,
                po_line_no=line_no if po_ else None, **extra)
    return services.receive_delivery(1, _sup["id"], day or _today, [line], po_id=po_["id"] if po_ else None)


def look_at(box, usable, expiry="2099-12-31", acceptance="Accepted"):
    return services.inspect_receiving_box(box["id"], 1, usable, cleaned=True, acceptance=acceptance,
                                          nonconformity="" if acceptance == "Accepted" else "Damp",
                                          expiry_date=expiry)


def in_stock(item_):
    return round(services.current_stock("material", item_["id"]), 3)


def at_once(times, call):
    """What ``call`` returned, from so many threads started together."""
    got, gate = [], _threads.Barrier(times)

    def _run():
        gate.wait()
        got.append(call())
    runs = [_threads.Thread(target=_run) for _ in range(times)]
    [t.start() for t in runs], [t.join() for t in runs]
    return got


# Ordered by the box, counted by the piece.
_cap = new_item("Review cap", unit="pc", category="packaging", subcategory="Jars / Bottles")
_bx = price_po("PO-REV-1", [("Review cap", _cap["id"], 2, "box", 500.0)])
_d1, _b1, _err = deliver(_bx, 120, 1)
look_at(_b1[0], 120)
_line1 = _pur.lines_to_receive(db.get("purchase_orders", _bx["id"]))[0]
check(not _err and in_stock(_cap) == 120 and _line1["received"] == 1 and _line1["remaining"] == 1
      and db.get("purchase_orders", _bx["id"])["status"] == _pur.PO_APPROVED,
      "one of 2 boxes ordered: 120 pieces in stock, one box still to come, the PO still open")
_d2, _b2, _err = deliver(_bx, 120, 1)
_no, _why = _pur.cancel_purchase_order(_bx["id"], {"id": 1})
check(not _no and "inspected" in _why, "a PO with boxes at inspection can't be cancelled")
look_at(_b2[0], 120)
check(not _err and in_stock(_cap) == 240 and db.get("purchase_orders", _bx["id"])["status"] == _pur.PO_DELIVERED,
      "the second box completes it")

# A PO cancelled after part of it came: only the rest can be ordered again.
_root = new_item("Review root")
_rq = db.insert("purchase_requests", {
    "type": "supply", "status": "Ordered", "created_at": services.now_iso(), "requestor_id": 1, "pr_no": "PR-REV-1",
    "items": [{"item_id": 1, "name": "Review root", "material_id": _root["id"], "unit": "kg", "requested_qty": 10,
               "approved_qty": 10, "status": "Ordered"}]})
_part = price_po("PO-REV-2", [("Review root", _root["id"], 10, "kg", 5.0)], purchase_request_id=_rq["id"], grand_total=50.0)
_part["items"][0]["pr_item_id"] = 1
db.update("purchase_orders", _part["id"], {"items": _part["items"]})
_rq["items"][0].update(po_id=_part["id"], po_no="PO-REV-2")
db.update("purchase_requests", _rq["id"], {"items": _rq["items"]})
_, _b, _err = deliver(_part, 4, 1)
look_at(_b[0], 4)
_pur.cancel_purchase_order(_part["id"], {"id": 1})
_rest = _pur.order_lines(db.get("purchase_requests", _rq["id"]))
check(not _err and [l["order_qty"] for l in _rest] == [6],
      "10 kg approved, 4 came, the PO was cancelled: 6 can be ordered again")
_owed = [e for e in _pur.ledger_entries(_sup["id"]) if e["po_id"] == _part["id"]]
_row = next(r for r in _pur.ledger_summary() if r["id"] == _sup["id"])
check(abs(_row["payments"] - sum(p["amount"] for p in db.query("supplier_payments", supplier_id=_sup["id"]))) < 0.005
      and sum(e["debit"] for e in _owed) > 0, "a cancelled PO is not counted as a payment")


def asked_for(no, item_, qty, unit, approved=None):
    return db.insert("purchase_requests", {
        "type": "supply", "status": "Approved", "created_at": services.now_iso(), "requestor_id": 1, "pr_no": no,
        "items": [{"item_id": 1, "name": item_["name"], "material_id": item_["id"], "unit": unit, "requested_qty": qty,
                   "approved_qty": approved or qty, "status": "Ordered"}]})


def order_part(no, req_, qty, unit):
    """An issued PO for part of a request's one line."""
    req_ = db.get("purchase_requests", req_["id"])
    it_ = req_["items"][0]
    po_ = price_po(no, [(it_["name"], it_["material_id"], qty, unit, 5.0)], purchase_request_id=req_["id"],
                   grand_total=qty * 5.0)
    po_["items"][0]["pr_item_id"] = 1
    it_.update(po_id=po_["id"], po_no=no)
    db.update("purchase_requests", req_["id"], {"items": req_["items"], "status": "Ordered"})
    return db.update("purchase_orders", po_["id"], {"items": po_["items"]})


# Asked for by the piece, ordered by the box: what came is what the boxes held.
_pin = new_item("Review pin", unit="pc", category="packaging", subcategory="Jars / Bottles")
_rq2 = asked_for("PR-REV-3", _pin, 500, "pc")
_got = []
for _no, _boxes, _come in (("PO-REV-4", 2, 1), ("PO-REV-5", 5, 1), ("PO-REV-6", 3, 2)):
    _bp = order_part(_no, _rq2, _boxes, "box")
    for _x in deliver(_bp, 100, _come)[1]:
        look_at(_x, 100)
    _pur.cancel_purchase_order(_bp["id"], {"id": 1})
    _now = db.get("purchase_requests", _rq2["id"])
    _got.append((_now["status"], _now["items"][0]["received_qty"], [l["order_qty"] for l in _pur.order_lines(_now)]))
check(_got == [("Approved", 100, [400]), ("Approved", 200, [300]), ("Approved", 400, [100])],
      "500 pieces asked for, POs in boxes of 100 cancelled half way: only what came is taken off (%s)" % _got)
with application.test_client() as c:
    login(c, "admin", "admin123")
    _page = c.get("/purchasing/new?request_id=%d" % _rq2["id"]).data.decode("utf-8")
    check("<dt>Requested</dt><dd>500 pc</dd>" in _page and "400 pc, 100 pc still to order" in _page
          and re.search(r'name="qty"[^>]*data-pr="1"', _page) and '<select name="unit" data-pr="box"' in _page,
          "the PO form shows the request in its own unit, and suggests the one box still missing")
    _bp = order_part("PO-REV-7", _rq2, 2, "box")
    look_at(deliver(_bp, 100, 1)[1][0], 100)
    _page = c.post("/purchasing/%d/cancel" % _bp["id"], follow_redirects=True).data.decode("utf-8")
    check(db.get("purchase_requests", _rq2["id"])["status"] == "Received" and "has already come in" in _page
          and "can be ordered again" not in _page, "once all of it came, a cancelled PO doesn't say it can be ordered again")
# Honey asked for in liters, ordered in kg: 140 kg less the 50 that came is 90, not 91.
_keep = {n: db.read(n) for n in ("purchase_requests", "purchase_orders", "honey_containers")}
_got = []
for _liters, _kg, _can in ((100, 140, 25), (62.5, 87.5, 13)):
    _rq9 = asked_for("PR-REV-L", db.query("raw_materials", name="Raw Honey")[0], _liters, "L")
    _bp = order_part("PO-REV-L", _rq9, _kg, "kg")
    db.insert_many("honey_containers", [{"po_id": _bp["id"], "po_line_no": 1, "status": "Pass", "net_weight_kg": _can}] * 2)
    db.update("purchase_orders", _bp["id"], {"status": _pur.PO_CANCELLED})
    _got.append(_pur.qty_again(_rq9, _pur.order_lines(_rq9)[0], _bp["items"][0]))
check(_got == [90, 61.5], "a cancelled PO in kg for a request in liters is prepared again for the exact rest (%s)" % _got)
[db.write(n, rows) for n, rows in _keep.items()]
_rq3 = asked_for("PR-REV-4", _pin, 100, "pc", approved=80)
_pur.cancel_purchase_order(order_part("PO-REV-8", _rq3, 80, "pc")["id"], {"id": 1})
check(db.get("purchase_requests", _rq3["id"])["status"] == "Revised",
      "a request the approver changed is Revised again after its PO is cancelled")

# 12 boxes of 12: the first box is one box, not the whole order.
_dozen = price_po("PO-REV-9", [("Review pin", _pin["id"], 12, "box", 600.0)], grand_total=7200.0)
_x = deliver(_dozen, 12, 1)[1][0]
look_at(_x, 12)
_l12 = _pur.lines_to_receive(db.get("purchase_orders", _dozen["id"]))[0]
_old = dict(_x, id=None, good_qty=2, declared_qty=2, status="Accepted")
_old.pop("counted_by_box")
_pair = price_po("PO-REV-10", [("Review pin", _pin["id"], 2, "box", 600.0)], grand_total=1200.0)
_old = db.insert("receiving_boxes", dict({k: v for k, v in _old.items() if k != "id"}, po_id=_pair["id"]))
check((_l12["received"], _l12["remaining"]) == (1, 11)
      and db.get("purchase_orders", _dozen["id"])["status"] == _pur.PO_APPROVED
      and _pur.po_receipts(_pair)[1]["received"] == 2,
      "one box of 12 is 1 of the 12 boxes ordered; an older record of 2 still stands for both boxes")
db.write("receiving_boxes", [b for b in db.read("receiving_boxes") if b["id"] != _old["id"]])

# What the Purchase Orders list says about the payment.
import purchasing as _po_pages     # noqa: E402
_free = price_po("PO-REV-11", [("Review pin", _pin["id"], 1, "box", 0.0)], grand_total=0.0)
db.insert("supplier_payments", {"supplier_id": _sup["id"], "po_id": _dozen["id"], "amount": 30.0, "paid_on": _today})
_says = lambda p: _po_pages.po_card_row(db.get("purchase_orders", p["id"]), {"role": "admin"})["paid_state"]   # noqa: E731
with application.test_request_context():
    _said = [_says(_dozen), _says(_free), _says(_pair)]
    _pur.cancel_purchase_order(_dozen["id"], {"id": 1})
    _said.append(_says(_dozen))
check(_said == ["Partly paid", "Nothing to pay", "Unpaid", ""],
      "a free PO has nothing to pay, and a cancelled one is neither paid nor unpaid (%s)" % _said)
db.write("supplier_payments", [p for p in db.read("supplier_payments") if p.get("po_id") != _dozen["id"]])
for _p in (_pair, _free):
    _pur.cancel_purchase_order(_p["id"], {"id": 1})

# The PO form: discount, blank price, small prices and dates.
db.update("purchase_requests", _rq["id"], {"status": "Approved"})


def try_po(price="5", qty="6", **header):
    data = dict(request_id=_rq["id"], supplier_id=_sup["id"], po_date=_today, expected_delivery="",
                payment_terms="Cash on delivery", vat_type="NON VAT", discount="", freight="", labor="",
                other_fees="", advance_amount="", vat_rate="", pr_item_id=["1"], include=["1"], brand_model=[""],
                qty=[qty], unit=["kg"], unit_price=[price], free=["0"], requested_delivery=[""], remarks=[""])
    data.update(header)
    before = len(db.read("purchase_orders"))
    page = c.post("/purchasing/new", data=data, follow_redirects=True).data.decode("utf-8")
    rows = db.read("purchase_orders")
    return (rows[-1] if len(rows) > before else None), page


with application.test_client() as c:
    login(c, "admin", "admin123")
    _r1, _p1 = try_po(discount="500")
    _r2, _p2 = try_po(price="")
    _r3, _p3 = try_po(po_date="0002-01-01")
    _r4, _p4 = try_po(qty="1e300")
    check(not (_r1 or _r2 or _r3 or _r4) and "The discount" in _p1 and "Free of charge" in _p2
          and "too large" in _p4, "a PO: no discount above the goods, no blank price, no year 2, no endless amount")
    _r5, _ = try_po(price="0.125")
    check(_r5 and _r5["items"][0]["unit_price"] == 0.125 and _r5["grand_total"] == 0.75,
          "a price of ₱0.125 is not rounded to ₱0.13")

# Requests: the figures shown for approval, remarks, and what may be typed.
_big = db.insert("purchase_requests", {
    "type": "supply", "status": _pur.PR_PENDING, "created_at": services.now_iso(), "requestor_id": 1, "pr_no": "PR-REV-2",
    "notes": "Asked by the kitchen", "items": [
        {"item_id": n, "name": nm, "material_id": m["id"], "unit": m["unit"], "requested_qty": q, "est_unit_cost": 2,
         "est_total": q * 2, "approved_qty": None, "status": "Pending"}
        for n, (nm, m, q) in enumerate((("Review root", _root, 1234567.5), ("Review cap", _cap, 100)), 1)]})
with application.test_client() as c:
    login(c, "admin", "admin123")
    check('value="1234567.5"' in c.get("/approvals/%d" % _big["id"]).data.decode("utf-8"),
          "the amount to approve is filled in to the last digit")
    _tries = [c.post("/approvals/%d" % _big["id"], data={"action": "approve", "approved_qty_1": "55", "reject_1": "1",
                                                         "approved_qty_2": q, "remarks": "Keep this remark"})
              for q in ("1e15", "-5", "abc", "nan")]
    _now = db.get("purchase_requests", _big["id"])
    check(all(r.status_code == 400 and b"Review cap: " in r.data for r in _tries)
          and _now["status"] == _pur.PR_PENDING and _now["items"][1]["approved_qty"] is None,
          "an approved quantity that is no number, below zero or endless is refused")
    _page = _tries[0].data.decode("utf-8")
    check('value="1e15"' in _page and 'value="55"' in _page and 'name="reject_1" value="1" checked' in _page
          and "Keep this remark</textarea>" in _page, "and the page keeps what the approver typed")
_admin = db.query("users", username="admin")[0]
_big, _err = _pur.decide_request(_big["id"], _admin, {1: {"reject": True}, 2: {"approved_qty": "10"}},
                                 "Buy fewer", "approve")
check(not _err and _pur.total_estimated(_big) == 2469335.0 and _pur.total_approved(_big) == 20.0,
      "the cost of a request follows what was approved")
_big, _ = _pur.decide_request(_big["id"], db.query("users", username="superadmin")[0], {2: {"approved_qty": "10"}},
                              "Buy fewer", "approve")
check(_pur.requester_notes(_big) == "Asked by the kitchen" and "Buy fewer" in str(_pur.approver_remarks(_big)),
      "the approver's remarks are not shown as the requester's")
db.update("purchase_requests", _big["id"], {"checked_at": "2026-01-04T23:30:00+00:00"})
with application.test_client() as c:
    login(c, "admin", "admin123")
    check(services.fmt_date(services.local_day("2026-01-04T23:30:00+00:00"))
          in c.get("/requests/%d/print" % _big["id"]).data.decode("utf-8"), "and the form is signed on the day here")
# 2.5 kg at 45.25 is 113.125: half a centavo goes up, as on the forms.
_half, _err = _pur.create_purchase_request(_admin, _pur.DEPARTMENTS[0], "Half a centavo", "", [
    {"description": "Review half", "qty": "2.5", "unit": "kg", "est_unit_cost": "45.25"}], save=False)
check(_half and _half["items"][0]["est_total"] == _half["total_estimated"] == 113.13
      and _pur._totals([{"amount": 113.13}], 0, 0, 12)["tax"] == 13.58
      and [services.centavos(x) for x in (1.005, 113.125, 0.0, None)] == [1.01, 113.13, 0.0, 0.0]
      and _pur.approved_line_total({"requested_qty": 2.5, "approved_qty": 2.5, "est_unit_cost": 45.25, "est_total": 113.12}) == 113.12,
      "amounts are rounded to the centavo as on the forms; one already saved stays (%s)" % (_err or "ok"))
_no = db.insert("purchase_requests", {
    "type": "production", "status": _pur.PR_PENDING, "created_at": services.now_iso(), "requestor_id": 1,
    "pr_no": "PR-REV-5", "remarks": "My own note", "items": [
        {"item_id": 1, "material_id": _root["id"], "requested_qty": 5, "approved_qty": None, "status": "Pending"}]})
_no, _err = _pur.decide_request(_no["id"], _admin, {}, "Too pricey", "reject")
check(not _err and _no["status"] == "Rejected" and _no["check_remarks"] == "Too pricey"
      and not _pur.approver_remarks(_no) and _pur.requester_notes(_no) == "My own note",
      "the Admin's reason for rejecting is not shown as the Super Admin's, and an old request keeps its notes")
_bad = [services.check_production_request(_500["id"], q, [{"material_id": _root["id"], "requested_qty": a}])[1]
        for q, a in (("-5", "1"), ("nan", "1"), ("0", "1"), ("2.5", "1"), ("5", "nan"), ("5", "1e300"))]
check(all(_bad), "a request for a product: no pieces below one, no half pieces, no endless amounts")
check(services.check_production_request(_500["id"], "5", [{"material_id": _root["id"], "requested_qty": "1"}] * 2)[1]
      and services.check_production_request(_500["id"], "5", [{"material_id": _root["id"], "requested_qty": "1"}],
                                           needed_by="2020-01-01")[1],
      "nor a material twice, nor a date gone by")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/requests/new/production").data.decode("utf-8")
    check("productSel.addEventListener('change', reset)" in _page and "qtyInput.addEventListener('input', reset)" in _page,
          "another product or quantity asks to calculate the materials again")

# Money: terms, dates and paying twice.
_was_accounts = {a["id"]: a.get("active", True) for a in db.read("money_accounts")}
for _id in _was_accounts:
    db.update("money_accounts", _id, {"active": False})
_owe = price_po("PO-REV-3", [("Review root", _root["id"], 10, "kg", 100.0)], grand_total=1000.0,
                payment_terms="Cash before delivery")
_sum = {"advance_due": 0}
check(finance_service.due_state(_owe, _sum)[1]
      and not finance_service.due_state(dict(_owe, payment_terms="30 days", status=_pur.PO_DELIVERED,
                                             delivered_at=_today), _sum)[1]
      and finance_service.due_state(dict(_owe, payment_terms="30 days", status=_pur.PO_DELIVERED,
                                         delivered_at=_ago(31)), _sum)[1],
      "cash before delivery is due at once; 30 days terms 30 days after the delivery")
_so = db.insert("sales_orders", {"status": "Pending", "order_no": "SO-REV", "items": [], "created_at": services.now_iso()})
for _who, _pw, _what in (("finance", "finance123", "Payment(s) due to suppliers"),
                         ("service", "service123", "Sales order(s) to confirm")):
    with application.test_client() as c:
        login(c, _who, _pw)
        _page = c.get("/", follow_redirects=True).data.decode("utf-8")
        check(_what in _page and "All caught up" not in _page, "%s: the home page lists what waits (%s)" % (_who, _what))
db.write("sales_orders", [o for o in db.read("sales_orders") if o["id"] != _so["id"]])


def pay(**form):
    return _pur.record_payment(_sup["id"], _admin, dict({"po_id": _owe["id"], "amount": "400", "paid_on": _today,
                                                         "kind": "Full payment", "method": "Cash"}, **form))


check(all(pay(paid_on=d)[1] for d in ("1", "0025-12-20", "2025-99-99", "2999-01-01", "zzz")),
      "a payment needs a real date, not after today")
check(pay()[0]["kind"] == _pur.PARTIAL_PAYMENT, "400 of 1,000 is not a full payment, whatever was picked")
_twice = at_once(4, lambda: pay(amount="600")[1])
check(_twice.count(None) == 1 and _pur.po_paid(_owe["id"]) == 1000, "the same payment sent four times pays once")
_acct, _ = finance_service.save_account({"name": "Review cash", "opening_balance": "100", "opening_date": _today},
                                        _admin)
check(finance_service.record_entry(_acct, _admin, {"direction": "in", "amount": "5", "entry_date": _ago(3)})[1]
      and finance_service.save_account({"name": "Junk", "opening_date": "0001-01-01"}, _admin)[1],
      "nothing is entered before an account's opening balance")
db.update("money_accounts", _acct["id"], {"active": False})
for _id, _on in _was_accounts.items():
    db.update("money_accounts", _id, {"active": _on})

# Receiving: counts, dates, two people at once, boxes added later.
_two = at_once(2, lambda: deliver(None, 3, 1, _root["id"]))
check(len({d["id"] for d, _, _ in _two}) == 2 and len({b[0]["lot_no"] for _, b, _ in _two}) == 2
      and len({d["ref_no"] for d, _, _ in _two}) == 2,
      "two deliveries saved at the same moment get their own report and batch numbers")
_n = len(db.read("receiving_boxes"))
_bad = [deliver(None, 3, n, _root["id"])[2] for n in ("150", "0", "-3", "2.5", "abc")] + [
    deliver(None, 3, 1, _root["id"], day=d)[2] for d in ("2999-01-01", "garbage", "0002-01-01")] + [
    deliver(None, 3, 1, _root["id"], expiry_date="31/12/2027")[2], deliver(None, "1e15", 1, _root["id"])[2],
    deliver(None, 3, 1, services._processing_honey_id())[2]]
check(all(_bad) and len(db.read("receiving_boxes")) == _n,
      "a delivery is not saved with 150 boxes made 100, a wrong date, or an item that can't be bought")
_mis = price_po("PO-REV-4", [("Review root", _root["id"], 20, "kg", 5.0)])
_dm, _b, _ = deliver(_mis, 10, 1)
_short = db.get("receiving_batches", _dm["id"]).get("discrepancies")
_more, _err = services.add_missed_boxes(_dm["id"], _root["id"], 10, 1)
check(_short and not _err and _more[0]["po_line_no"] == 1
      and not db.get("receiving_batches", _dm["id"]).get("discrepancies"),
      "a box added later counts on the PO line, and the shortage noted is gone")
_, _why = look_at(_b[0], 10, expiry=_ago(1))
check("expired" in str(_why), "goods past their expiry can't be Accepted")
_, _why = look_at(_b[0], 0)
_, _why2 = look_at(_b[0], "ten")
check(_why and _why2 and in_stock(_root) == 4, "nor a box with nothing usable, or an amount in words")
_done, _err = look_at(_b[0], 8)
check(not _err and _done["short_qty"] == 2, "8 of 10 declared: the 2 missing are written down")
look_at(_more[0], 10, expiry=(date.today() + timedelta(days=60)).isoformat())
_held, _ = look_at(_two[0][1][0], 3, acceptance="Hold")
_ncr = services.ncr_for_box(_held["id"])
check("Only 3 kg" in services.record_ncr_containment(_ncr["id"], 1, services.NC_CONTAINMENT, "Cage", 99)[1],
      "no more can be set aside than the quantity affected")
_hpo = price_po("PO-REV-5", [("Raw Honey", _raw["id"], 3, "container", 6000.0)])
_dh, _, _err = deliver(_hpo, 25, 3)
check(not _err and not db.get("receiving_batches", _dh["id"]).get("discrepancies"),
      "3 containers ordered and 3 received is no discrepancy, whatever their kilos")
check(services.delivery_figures(_dh["id"])["containers"] == 3,
      "a delivery of honey only shows its containers")
_many, _err = services.log_honey_containers(80, 1, 1, material_id=_raw["id"])
check(len(_many) == 80 and not _err and services.log_honey_containers(101, 1, 1, material_id=_raw["id"])[1],
      "80 containers are 80 containers, and 101 are refused, not cut to 100")
_bad = [services.log_honey_by_hand(dict({"source": "Own harvest", "net_weight_kg": "25", "count": "1"}, **x), 1)[1]
        for x in ({"count": "0"}, {"received_date": "2999-01-01"}, {"gross_weight_kg": "10", "tare_weight_kg": "50"},
                  {"net_weight_kg": "1e9"}, {"source": "Supplier delivery"}, {"source": "Hacker"})]
check(all(_bad), "honey logged by hand: a real count, date, weight and supplier")
db.update("receiving_boxes", _two[1][1][0]["id"], {"expiry_date": "31/12/2027"})
with application.test_client() as c:
    login(c, "admin", "admin123")
    _bad = [u for u in ("/receiving/batches", "/receiving/batches?show=all", "/receiving/", "/receiving/report",
                        "/receiving/damage", "/supplies/%d" % _root["id"], "/dashboard", "/production/batch/new",
                        "/receiving/box/%d" % _two[1][1][0]["id"]) if c.get(u).status_code != 200]
    check(not _bad, "an old box with a badly typed expiry breaks no page (%s)" % (", ".join(_bad) or "none"))
db.update("receiving_boxes", _two[1][1][0]["id"], {"expiry_date": ""})

# Batches: what is left adds up to the stock, and the next batch covers the rest.
_leaf = new_item("Review leaf")
_lots = []
for _kg, _days in ((5, 30), (6, 90), (4, 10)):
    _, _b, _ = deliver(None, _kg, 1, _leaf["id"])
    look_at(_b[0], _kg, expiry=(date.today() + timedelta(days=_days)).isoformat())
    _lots.append(db.get("receiving_boxes", _b[0]["id"]))
db.update("receiving_boxes", _lots[2]["id"], {"expiry_date": _ago(1)})


def lots_left():
    return {r["batch_no"]: r["remaining"] for r in services.batch_rows(_leaf["id"])}


_split = [(l.get("batch_no"), q) for l, q in production_service.split_over_lots(_leaf["id"], 8)]
check(_split == [(_lots[0]["lot_no"], 5), (_lots[1]["lot_no"], 3)],
      "8 kg is filled in from the batch that expires first and the next; the expired one is left out (%s)" % _split)
check((services.fefo_batch(_leaf["id"]) or {}).get("batch_no") == _lots[0]["lot_no"],
      "the batch to use first is never an expired one")
_wait_box = db.insert("receiving_boxes", dict({k: v for k, v in _lots[2].items() if k != "id"}, status="Awaiting Inspection",
                                              acceptance_status="", good_qty=None, expiry_date=""))
check(next(r for r in services.batch_rows(_leaf["id"]) if r["batch_no"] == _lots[2]["lot_no"])["status"] == "Expired",
      "an expired batch says so while another of its boxes waits for inspection")
db.write("receiving_boxes", [b for b in db.read("receiving_boxes") if b["id"] != _wait_box["id"]])
_base = {"material_id": _leaf["id"], "ingredient": "Review leaf", "unit": "kg"}
_bad = [production_service.check_lots([dict(_base, theoretical_qty=q, lot_no=no)], _today)
        for q, no in ((1, _lots[2]["lot_no"]), (5.5, _lots[0]["lot_no"]))]
check("expired" in str(_bad[0]) and "only 5 kg left" in str(_bad[1])
      and production_service.check_lots([dict(_base, theoretical_qty=5, lot_no=_lots[0]["lot_no"])], _today) is None,
      "a batch no. on the dispensing sheet: not expired, and no more than is left of it")
_bad = [production_service.check_lots([dict(_base, theoretical_qty=1, lot_no=no, expiry_date=day)], _today)
        for no, day in (("", _ago(1)), ("NO-SUCH", _ago(1)), (_lots[0]["lot_no"], _ago(1)), ("", _today))]
check(all("on line 1 expired on" in str(x) for x in _bad[:3]) and _bad[3] is None,
      "an expiry date typed on the sheet counts too, with or without a known batch no.")
check("not on Batches" in production_service.lot_notes({"dispensing": [dict(_base, lot_no="NO-SUCH")]}),
      "one the system doesn't know is kept, and said")
check(assets_service.record_supply_movement(_leaf["id"], "OUT", 5, assets_service.SUPPLY_OUT_REASONS[0], person="Ana",
                                            user_id=1, batch_no=_lots[0]["lot_no"])[1] is None
      and services.fefo_first(db.get("receiving_boxes", _lots[1]["id"])) is None,
      "a box whose batch is used up doesn't hold back the next")
_dmg = len(db.read("damage_records"))
_mv, _err = assets_service.record_supply_movement(_leaf["id"], "OUT", 4, "Damaged / expired", person="Ana", user_id=1,
                                                  batch_no=_lots[2]["lot_no"])
check(not _err and len(db.read("damage_records")) == _dmg + 1 and db.read("damage_records")[-1]["qty"] == 4,
      "an expired batch taken out is on the Damage page")
services.record_adjustment("material", _leaf["id"], 4, "Counted less", user_id=1)
check(in_stock(_leaf) == 4 and sum(lots_left().values()) == 4, "the batches never show more than the stock (%s)" % lots_left())

# The month-end count: a second one adds to the first.
_month = services.this_month()
for _counts in ({_leaf["id"]: 3}, {_root["id"]: 20}, {_leaf["id"]: 3}):
    assets_service.save_month_end_count("raw", _month, _counts, 1, adjust=True)
_lines = assets_service.counted_lines("raw", _month)
check(_lines[_leaf["id"]]["variance"] == -1 and _lines[_root["id"]]["physical_qty"] == 20 and in_stock(_leaf) == 3,
      "counting a missed item, or the same one again, keeps what was found before")

# Receiving, batches and Products In / Out: the stock says what is there.
_soap = new_item("Review soap")
_so_po = price_po("PO-REV-6", [("Review soap", _soap["id"], 25, "kg", 5.0), ("Review root", _root["id"], 5, "kg", 5.0)])
with application.test_client() as c:
    login(c, "receiving", "recv123")
    _page = c.post("/receiving/new?po=%d" % _so_po["id"], data=MultiDict([
        ("po", str(_so_po["id"])), ("received_date", "wrong"), ("material_id", str(_soap["id"])), ("po_line_no", "1"),
        ("qty_per_box", "25"), ("boxes", "1")])).data.decode("utf-8")
    check([" checked" in t for t in re.findall(r'<input[^>]*js-skip[^>]*>', _page)] == [False, True],
          "after an error, a PO line that didn't come is still marked as not in this delivery")
    _dq, _b, _ = deliver(_so_po, 25, 1)
    look_at(_b[0], 25, acceptance="Hold")
    _nc = services.ncr_for_box(_b[0]["id"])
    _page = c.post("/receiving/ncr/%d/contain" % _nc["id"], data={"containment": "Tagged HOLD / REJECT",
                                                                  "hold_location": "Cage 77"}).data.decode("utf-8")
    _page2 = c.post("/receiving/%d/add" % _dq["id"], data={"material_id": _soap["id"], "qty_per_box": "7.77",
                                                          "boxes": "0"}).data.decode("utf-8")
    check('value="Cage 77"' in _page and re.search(r'value="Tagged HOLD / REJECT"[^>]* checked', _page)
          and 'value="7.77"' in _page2, "a hold report and a box added later keep what was typed after an error")
_row = lambda d: next(r for r in services.receiving_report_rows(_today, _today)      # noqa: E731
                      if r["mrr_no"] == d["ref_no"])
check((_row(_dq)["good_qty"], _row(_dq)["held_qty"]) == (0, 25), "goods on hold are not in the report's accepted column")
services.record_ncr_containment(_nc["id"], 1, services.NC_CONTAINMENT, "Cage 77")
services.decide_ncr(_nc["id"], 1, "release", accepted_qty="10", qa_approved_by_name="QA")
check(in_stock(_soap) == 25 and _row(_dq)["good_qty"] == 25,
      "releasing a held box takes all that is usable, not a figure left in a hidden field")
_dq, _b, _ = deliver(None, 5, 1, _soap["id"])
services.inspect_receiving_box(_b[0]["id"], 1, 0, unusable_qty=5, unusable_reason="Wet", cleaned=True, acceptance="Hold",
                               nonconformity="Wet")
_nc = services.ncr_for_box(_b[0]["id"])
services.record_ncr_containment(_nc["id"], 1, services.NC_CONTAINMENT, "Cage 77")
check([l["status"] for l in services.mrr_lines(db.get("receiving_batches", _dq["id"]))] == ["Hold"]
      and services.decide_ncr(_nc["id"], 1, "release", qa_approved_by_name="QA")[1]
      and db.get("receiving_boxes", _b[0]["id"])["status"] == services.BOX_HOLD,
      "a held box with nothing usable is on hold, and can't be released as accepted")
_ex_po = price_po("PO-REV-7", [("Review root", _root["id"], 5, "kg", 5.0)])
_dq, _b, _err = services.receive_delivery(1, _sup["id"], _today, [
    {"material_id": _root["id"], "qty_per_box": 5, "boxes": 1, "po_line_no": 1},
    {"material_id": _root["id"], "qty_per_box": 2, "boxes": 1, "po_line_no": None}], po_id=_ex_po["id"])
_note = str(db.get("receiving_batches", _dq["id"]).get("discrepancies"))
check(not _err and [b["po_line_no"] for b in _b] == [1, 1] and "Not on the PO" not in _note and "over by 2 kg" in _note,
      "an item added by hand that is on the PO counts on its line, as too much (%s)" % _note)
_sack = new_item("Review sack")
_d1, _b1, _ = deliver(price_po("PO-REV-8", [("Review sack", _sack["id"], 3, "sack", 5.0)]), 25, 1)
look_at(_b1[0], 25)
check((services.pack_size(_sack["id"]) or {}).get("qty") == 25, "one sack of 3 ordered still says how much a sack holds")
_twin = dict(_b1[0], id=-1)
check(not services.expires_earlier(dict(_twin, expiry_date="2099-12-31"), dict(_twin, expiry_date="2099-12-31"))
      and services.expires_earlier(dict(_twin, expiry_date="2099-01-01"), dict(_twin, expiry_date="2099-12-31")),
      "with the same expiry a box goes first because it came earlier, not because it expires earlier")
_lost = _b1[0]["lot_no"]
_of_sack = lambda: {r["batch_no"]: r["remaining"] for r in services.batch_rows(_sack["id"])}     # noqa: E731
services.record_adjustment("material", _sack["id"], 0, "Counted none", user_id=1)
_, _b, _ = deliver(None, 100, 1, _sack["id"])
look_at(_b[0], 100)
_new_lot = db.get("receiving_boxes", _b[0]["id"])["lot_no"]
_split = _of_sack()
_, _err = assets_service.record_supply_movement(_sack["id"], "OUT", 100, assets_service.SUPPLY_OUT_REASONS[0],
                                                person="Ana", user_id=1, batch_no=_new_lot)
check(_split == {_lost: 0, _new_lot: 100} and not _err and in_stock(_sack) == 0,
      "what a count found gone stays gone: a new batch is whole (%s, %s)" % (_split, _err or "ok"))
services.record_adjustment("material", _sack["id"], 25, "Found after all", user_id=1)
check(_of_sack() == {_lost: 25, _new_lot: 0}, "a count put right gives the batch back what it had (%s)" % _of_sack())
for _q in (4.5, -4.35, -0.15, -25):
    services.adjust_stock("material", _sack["id"], _q, "adjustment", user_id=1)
check(services.current_stock("material", _sack["id"]) == 0, "stock used up in decimals is zero, with nothing left over")

# Counts, right and wrong, over two batches; what was already given back is not given back again.
_brew = new_item("Review brew", unit="L")
_in_days = lambda n: (date.today() + timedelta(days=n)).isoformat()     # noqa: E731


def _brews(*counts):
    """What is left per batch, the oldest batch first, then what has no batch no."""
    for n in counts:
        services.record_adjustment("material", _brew["id"], n, "Counted", user_id=1)
    left = [r["remaining"] for r in sorted(services.batch_rows(_brew["id"]), key=lambda r: r["batch_no"])]
    return left + [round(in_stock(_brew) - sum(left), 3)]


def _brew_moves(way, qty, why, **extra):
    return assets_service.record_supply_movement(_brew["id"], way, qty, why, person="Ana", user_id=1, notify=False, **extra)


_brew_moves("IN", 100, services.NEW_STOCK_REASON, expiry_date=_in_days(300))
_brews(90)
_brew_moves("IN", 100, services.NEW_STOCK_REASON, expiry_date=_in_days(60))
_got = [_brews(50), _brews(170), _brews(190)]
check(_got == [[50, 0, 0], [90, 80, 0], [90, 100, 0]], "stock found goes back to the last batch that is still short (%s)" % _got)
_got = [_brews(150, 20, 60, 20, 150, 190), _brews(210, 190), _brews(150)]
_brew_moves("IN", 40, "Count correction", batch_no="")
_brew_moves("IN", 15, "Count correction", batch_no="")
_brew_moves("OUT", 15, "Count correction", batch_no="")
check(_got == [[90, 100, 0], [90, 100, 0], [90, 60, 0]] and _brews() == [90, 100, 0],
      "wrong counts, less or more, in any number of steps: the right one brings the batches back (%s, %s)" % (_got, _brews()))

# A batch named for more than it held, and another of its boxes accepted later.
_reed = new_item("Review reed")
_, _b, _ = deliver(None, 25, 2, _reed["id"])
_, _b2, _ = deliver(None, 100, 1, _reed["id"])
look_at(_b[0], 25, expiry=_in_days(30))
look_at(_b2[0], 100, expiry=_in_days(200))
_rec = db.insert("batch_records", {"batch_no": "REV-OVER", "status": "Completed", "stock_posted": True, "outputs": [],
                                   "dispensing": [{"material_id": _reed["id"], "lot_no": _b[0]["lot_no"], "unit": "kg",
                                                   "theoretical_qty": 40, "actual_qty": 40}]})
services.adjust_stock("material", _reed["id"], -40, "consumed", user_id=1)
_reeds = lambda: [r["remaining"] for r in sorted(services.batch_rows(_reed["id"]), key=lambda r: r["batch_no"])]  # noqa: E731
_got = [_reeds()]
# (Saved before this was written down: the next start does it.)
db.write("batch_shortages", [x for x in db.read("batch_shortages") if x["material_id"] != _reed["id"] or not x.get("fix")])
services.settle_batches()
look_at(_b[1], 25, expiry=_in_days(30))
_got.append(_reeds())
check(_got == [[0, 85], [25, 85]] and in_stock(_reed) == 110,
      "what a batch used beyond its batch no. is taken off once, also when another box of it is accepted later (%s)" % _got)
db.write("batch_records", [r for r in db.read("batch_records") if r["id"] != _rec["id"]])
_have = services.current_stock("product", _500["id"])
_bad = [services.record_product_movement(_500["id"], "IN", q, services.PRODUCT_IN_REASONS[0], person="Ana", user_id=1)[1]
        for q in ("0.5", "1e12", "nan", "-3")]
check(all(_bad) and services.current_stock("product", _500["id"]) == _have,
      "Products In / Out moves whole pieces, and no endless amounts (%s)" % _bad)
_can = {"source": "Own harvest", "net_weight_kg": "5", "count": "1", "received_date": _ago(3)}
check(services.log_honey_by_hand(dict(_can, harvest_date=_ago(1)), 1)[1], "honey is not harvested after it was received")
_cans = [{"status": s_, "net_weight_kg": 25} for s_ in ("Pass", "Pass", "Failed", "Pending")]
_got = services.received_figures([], _cans)
check(_got["checked"] == 3 and _got["rejected"] == 1 and "50" in str(_got["good"]),
      "the containers of a honey delivery count on Reports (%s)" % _got)

# Equipment and facility records.
_pump = db.insert("assets", {"name": "Review drill", "category": assets_service.active_assets()[0].get("category"),
                             "quantity": 3, "active": True, "item_no": "REV-9", "created_at": services.now_iso()})
_moved = lambda way, why, who: assets_service.record_movement(     # noqa: E731
    _pump["id"], way, why, 1, person=who, condition="Under repair", user_id=1, notify=False)[1]
_errs = [_moved("OUT", assets_service.OUT_REPAIR, "Ben"), _moved("OUT", assets_service.RETURNABLE_OUT[0], "Ana"),
         _moved("IN", assets_service.IN_RETURNED, "Cy")]
_open = [o["move"]["reason"] for o in assets_service._outstanding(
    db.get("assets", _pump["id"]), db.query("asset_movements", asset_id=_pump["id"]))]
check(not any(_errs) and _open == [assets_service.OUT_REPAIR],
      "a tool returned closes what was borrowed, not what is at the repair shop (%s %s)" % (_errs, _open))
for _kind, _on, _nxt in (("Calibration", _ago(20), _ago(-3)), ("Cleaning", _ago(2), _ago(-90))):
    _, _err = assets_service.record_maintenance(_pump["id"], _kind, _on, "Juan", "Completed", description="x",
                                                next_due=_nxt, user_id=1)
    check(not _err, "%s is recorded (%s)" % (_kind, _err or "ok"))
check(assets_service.service_state()[_pump["id"]]["next_due"] == _ago(-3),
      "a small job with its own next date doesn't hide the service that is due first")
_bad = [assets_service.record_maintenance(_pump["id"], "Cleaning", "0025-12-20", "Juan", "Completed", description="x")[1]]
_spots = [{"current_status": facility_service.CLEAN, "action": "", "date_undertaken": "", "remarks": ""}
          for _ in facility_service.LOCATIONS]
for _call in (lambda: facility_service.save_sanitation(1, "0025-12-20", facility_service.PRE, _spots, "A", "B", notify=False),
              lambda: facility_service.save_pest(1, "0025-12", "0025-12-20", [
                  {"pest_activity": False, "observation": "", "corrective_action": ""}
                  for _ in facility_service.PEST_AREAS], "A", notify=False)):
    try:
        _call()
        _bad.append("")
    except facility_service.RecordError as e:
        _bad.append(str(e))
check(all(_bad), "cleaning, pest and equipment records refuse the year 0025 (%s)" % _bad)

# Days are the plant's, not Greenwich's.
_night = datetime(date.today().year, date.today().month, 1, 0, 30).astimezone(timezone.utc).isoformat()
check(services.local_day(_night) == "%s-01" % _month, "half past midnight on the 1st belongs to this month")

# Honey: the container and the stock move together.
_hc1, _stk = honey_container(12, 16.3), in_stock(_raw)
services.allocate_honey_container(_hc1["id"], services.HONEY_PASS_PRODUCTS[0], 5, 1)
check(in_stock(_raw) == round(_stk - 5, 3) and kept_kg(_hc1) == 7, "honey sent to a product leaves the stock too")
_dmg = len(db.read("damage_records"))
services.allocate_honey_container(_hc1["id"], services.HONEY_LOST, 2, 1)
check(in_stock(_raw) == round(_stk - 7, 3) and len(db.read("damage_records")) == _dmg + 1,
      "spilled honey leaves the container, the stock, and is on the Damage page")
_all_of_it = in_stock(_raw)
check(assets_service.record_supply_movement(_raw["id"], "OUT", _all_of_it, assets_service.SUPPLY_OUT_REASONS[0],
                                            person="Ana", user_id=1)[1]
      and services.honey_floor_problem(_raw["id"], 0) and in_stock(_raw) == _all_of_it,
      "honey in checked containers can't be issued behind their back")

# Failed honey: batches take it from the stock, so the containers show it too.
_proc = db.get("raw_materials", services._processing_honey_id())
_bad = lambda: [x for x in db.read("honey_containers") if x["status"] == "Failed"]       # noqa: E731
_free = lambda: round(sum(services.honey_available(x) for x in _bad()), 2)               # noqa: E731
_todo, _was = services.honey_summary()["to_allocate"], in_stock(_proc)
_opened = [x["id"] for x in _bad() if services.honey_available(x) > 0]
check(_opened and _free() <= round(_was, 2), "failed containers never show more free than is in stock (%s of %s)"
      % (_free(), _was))
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.get("/honey/%d" % _opened[0]).data.decode("utf-8")
    _strip = _page[_page.index('class="next-strip'):][:1200]
    check("Honey for processing" in _strip and "/production/batch/new" in _strip and 'step="0.001" min="0.001"' in _page,
          "what is next on a failed container is a batch; the form for other uses takes grams")
services.adjust_stock("material", _proc["id"], -_was, "production_use", user_id=1)
with application.test_client() as c:
    login(c, "superadmin", "super123")
    _page = c.get("/honey/%d" % _opened[0]).data.decode("utf-8")
check(_free() == 0 and services.honey_summary()["to_allocate"] == _todo - len(_opened)
      and "already used by batches" in _page and "Send honey to a product" not in _page
      and services.allocate_honey_container(_opened[0], services.HONEY_LOST, 1, 1)[1],
      "failed honey that batches used up leaves the to do list")
services.adjust_stock("material", _proc["id"], _was, "adjustment", user_id=1)

# The materials list.
with application.test_client() as c:
    login(c, "admin", "admin123")
    _proc = db.get("raw_materials", services._processing_honey_id())
    for _m in (_raw, _proc):
        c.post("/catalog/materials", data={"id": str(_m["id"]), "name": "Something else", "unit": "g"})
    check([db.get("raw_materials", m["id"])["name"] for m in (_raw, _proc)] == [_raw["name"], _proc["name"]]
          and c.get("/honey/").status_code == 200, "the two honey materials keep their names")
    c.post("/catalog/materials", data={"id": str(_leaf["id"]), "name": " review ROOT "})
    check(db.get("raw_materials", _leaf["id"])["name"] == "Review leaf", "no two materials with one name")
    # The page was opened at 3 kg; 1 kg more came in before it was saved.
    services.adjust_stock("material", _leaf["id"], 1, "adjustment", user_id=1)
    c.post("/catalog/materials", data={"id": str(_leaf["id"]), "name": "Review leaf", "reorder_level": "2",
                                       "stock_qty": "3", "stock_was": "3"})
    check(in_stock(_leaf) == 4 and db.get("raw_materials", _leaf["id"])["reorder_level"] == 2,
          "saving a material doesn't put back the stock it had when the page was opened")
    _bom = db.insert("bill_of_materials", {
        "product_id": _500["id"], "material_id": _leaf["id"], "qty_per_unit": 0.5, "batch_qty": None,
        "batch_unit": "", "ask": False, "notes": ""})
    c.post("/catalog/materials", data={"id": str(_leaf["id"]), "name": "Review leaf", "unit": "g",
                                       "unit_cost": "0.01", "cost_unit": "g"})
    _g = db.get("raw_materials", _leaf["id"])
    check((_g["unit"], _g["stock_qty"], _g["reorder_level"]) == ("g", 4000, 2000)
          and db.get("bill_of_materials", _bom["id"])["qty_per_unit"] == 500,
          "kilos to grams: 4 kg is 4,000 g, in the stock and on the recipe")
    db.write("bill_of_materials", [r for r in db.read("bill_of_materials") if r["id"] != _bom["id"]])

# Batch records: units, pieces and dates.
_rev = db.query("products", name="Moringa Powder 100 g")[0]
_powder = services.current_stock("product", _rev["id"])
services.adjust_stock("material", _root["id"], 50, "adjustment", user_id=1)


def rev_batch(pieces="20", qty="2", unit="kg", **extra):
    form = MultiDict([("d_material_id", str(_root["id"])), ("d_ingredient", "Review root"), ("d_qty", qty),
                      ("d_unit", unit), ("d_lot_no", ""), ("d_expiry", "")])
    lines = production_service.parse_dispensing(form)
    args = dict(day=_today, expiry="", start=_today + "T00:01")
    args.update(extra)
    return production_service.start_batch(1, _rev["id"], None, args["day"], args["expiry"], args["start"], lines,
                                          ["Fill"], outputs={_rev["id"]: pieces})


_g2, _err = rev_batch(qty="500", unit="g")
check(not _err and _g2["dispensing"][0]["unit"] == "kg" and _g2["dispensing"][0]["theoretical_qty"] == 0.5,
      "500 g of a material kept in kg is 0.5 kg, not 500 (%s)" % _err)
_bad = [rev_batch(**x)[1] for x in ({"pieces": "8.5"}, {"day": "0026-12-25"}, {"day": "2999-01-01"},
                                    {"start": "2020-01-01T08:00"}, {"qty": "1e300"})]
check(all(_bad), "a batch isn't started with half a pouch, an impossible date or an endless amount (%s)" % _bad)
_hc2 = honey_container(20, 13.9)
check(honey_batch({_500["id"]: 40}, {str(_hc2["id"]): 14, "0%d" % _hc2["id"]: 14})[1]
      and services.honey_available(db.get("honey_containers", _hc2["id"])) == 20,
      "one container named twice doesn't reserve more than it holds")
_two = production_service.default_dispensing(_500["id"], 0, [(_500["id"], 10)])
_two.append(dict(next(l for l in _two if l["material_id"] == _raw["id"]), theoretical_qty=3))
_none, _err = honey_batch({_500["id"]: 10}, {_hc2["id"]: 7}, lines=_two)
check(not _none and getattr(_err, "step", "") == "dispensing" and "2 lines" in _err,
      "a second Raw Honey line is not dropped without a word (%s)" % _err)
signed(_g2)
_, _err = finished(_g2, {_rev["id"]: 2000})
_, _err2 = finished(_g2, {_rev["id"]: 19.5})
check(getattr(_err, "confirm", False) and _err2 and db.get("batch_records", _g2["id"])["status"] == "In Progress"
      and services.current_stock("product", _rev["id"]) == _powder, "2,000 made of 20 planned must be confirmed first")
with application.test_client() as c:
    login(c, "production", "prod123")
    _wait, _ = rev_batch()
    for _u, _say in (("/production/batch/%d/finish" % _wait["id"], "Sign the dispensing"),
                     ("/production/batch/%d/undo-step" % _wait["id"], "")):
        _page = c.post(_u, data={}, follow_redirects=True).data.decode("utf-8")
        check(_say in _page and "flash" in _page, "%s says why nothing happened" % _u.rsplit("/", 1)[1])
    _done, _err = finished(_g2, {_rev["id"]: 20})
    check(not _err and services.current_stock("product", _rev["id"]) == _powder + 20, "20 of 20 needs no asking")

    def keep(rec_, qty, **x):
        return production_service.add_retention(1, qty, _today, "2099-01-01", batch_record_id=rec_["id"],
                                                inspected_by="A", approved_by="B", **x)[1]
    check(keep(_wait, 1) and keep(_done, 21) and keep(_done, 0.5) and not keep(_done, 2) and keep(_done, 19),
          "a retention sample is of a finished batch and never more than it made")
    production_service.cancel_batch(_wait["id"], 1)
    check(keep(_wait, 1), "nor of a cancelled one")
_sizes, _ = honey_batch({_500["id"]: 4, db.query("products", name="Pure Honey 250 mL")[0]["id"]: 6},
                        {honey_container(9, 14.2)["id"]: 5})
if _sizes:
    finished(signed(_sizes), {o["product_id"]: o["planned_qty"] for o in _sizes["outputs"]})
    _250 = db.query("products", name="Pure Honey 250 mL")[0]["id"]
    check(keep(_sizes, 1) and not keep(_sizes, 1, product_id=_250)
          and db.read("retention_samples")[-1]["product_id"] == _250,
          "the sample of a batch of two sizes says which size it is")
_smp = db.read("retention_samples")[-1]
check(all(production_service.dispose_retention(_smp["id"], d)[1] for d in ("2099-01-01", _ago(5), "zzz")),
      "a sample can't be disposed of tomorrow, or before it was made")
with application.test_client() as c:
    login(c, "production", "prod123")
    _page = c.post("/production/retention/%d/dispose" % _smp["id"], data={
        "disposal_date": "2099-01-01", "remarks": "Kept remark"}).data.decode("utf-8")
    check('value="Kept remark"' in _page and 'value="2099-01-01"' in _page and 'max="%s"' % _today in _page
          and db.get("retention_samples", _smp["id"])["status"] != "Disposed",
          "and the form keeps what was typed")

# 13) the MySQL export builds, including the new tables
import mysql_export            # noqa: E402

schema = mysql_export.build_schema_sql()
data_sql = mysql_export.build_data_sql()
for table in ("receiving_boxes", "packing_items", "honey_allocations",
              "assets", "asset_movements", "stock_movements",
              "month_end_count_lines", "batch_dispensing", "batch_steps",
              "retention_samples", "sanitation_areas", "pest_control_areas",
              "purchase_orders", "purchase_order_items",
              "nonconformance_reports", "creation_requests", "supplier_items",
              "supplier_payment_attachments", "batch_outputs", "batch_honey",
              "batch_cost_lines", "batch_cost_changes", "material_prices", "expenses",
              "packing_teams", "packing_stock", "packing_stock_moves", "packing_requests",
              "packing_request_items", "packing_request_changes", "packing_assistants",
              "packing_run_materials"):
    check("CREATE TABLE `%s`" % table in schema,
          "MySQL schema has %s" % table)
check("INSERT INTO `users`" in data_sql, "MySQL data dump includes rows")
check("CREATE TABLE `settings`" in schema and "CREATE TABLE `batch_byproducts`" in schema,
      "MySQL schema has the settings and the by-products of a batch")
_children = {t for s in db.SCHEMA.values() for t in (s.get("children") or {}).values()}
_unlinked = sorted(t for t in _children if t not in mysql_export._PARENT_FK
                   or mysql_export._PARENT_FK[t][1] not in db.SCHEMA[t]["columns"])
check(not _unlinked, "every child table links to its parent (%s)" % (", ".join(_unlinked) or "all"))
_rows = mysql_export.collect_rows()
check(_rows["batch_byproducts"] and _rows["batch_outputs"] and _rows["batch_honey"]
      and _rows["batch_cost_lines"] and _rows["batch_cost_changes"] and _rows["packing_request_items"]
      and _rows["packing_request_changes"]
      and _rows["packing_assistants"] and _rows["packing_run_materials"] and all(
          r.get(mysql_export._PARENT_FK[t][1]) is not None for t in _children for r in _rows[t]),
      "no exported child row is without its parent")
# (The figure saved with a recipe is as old as the recipe.)
_bom = next(l for l in db.read("bill_of_materials") if l.get("batch_qty") and not l.get("ask"))
db.update("bill_of_materials", _bom["id"], {"qty_per_unit": 999})
_now = next(r for r in mysql_export.collect_rows()["bill_of_materials"] if r["id"] == _bom["id"])
check(abs(_now["qty_per_unit"] - services.line_qty_per_unit(_bom)[0]) < 1e-5
      and db.get("bill_of_materials", _bom["id"])["qty_per_unit"] == 999,
      "the export has what one piece takes as the pages show it, and changes nothing here")
db.update("bill_of_materials", _bom["id"], {"qty_per_unit": _bom.get("qty_per_unit")})
_active_type = db.SCHEMA["products"]["columns"]["active"]
check(sum(mysql_export.convert(_active_type, p.get("active")) for p in _rows["products"])
      == len(services.active_products()), "archived and active products export as such")

# 13b) A data folder from an earlier version is upgraded once, after a backup.
_smoke_dir = db.DATA_DIR
_up_root = tempfile.mkdtemp(prefix="amamio-upgrade-")
_up = os.path.join(_up_root, "data")
shutil.copytree(_smoke_dir, _up)
db.DATA_DIR = _up
try:
    _by_sku = {p["sku"]: p for p in db.read("products")}
    # Back to how the earlier version kept it.
    _new_ids = {_by_sku[s]["id"] for s in ("HITG-200", "HIG-200", "TP-80", "PH-750")}
    _names = {"OTH-LEMP": ("Lemon Powder", ""), "OTH-CALP": ("Calamansi Powder", ""),
              "OTH-GINP": ("My own ginger", "")}
    _old_products = []
    for p in db.read("products"):
        if p["id"] in _new_ids:
            continue
        for k in ("active", "size_qty", "size_unit", "recipe_yield", "recipe_note"):
            p.pop(k, None)
        if p["sku"] in _names:
            p["name"], p["variant"] = _names[p["sku"]]
            p["family"] = p["name"]
        _old_products.append(p)
    db.write("products", _old_products)
    _new_mats = [m["name"] for m in upgrades.new_material_rows()]
    db.write("raw_materials", [m for m in db.read("raw_materials") if m["name"] not in _new_mats])
    _mat = {m["name"]: m["id"] for m in db.read("raw_materials")}
    _old_lines = []
    for _sku, _rec in upgrades.OLD_RECIPES.items():
        for _m, _q in _rec.items():
            if _sku == "RC-125" and _m == "Robusta Coffee":
                _q = 0.16                        # somebody corrected this one
            _old_lines.append({"id": len(_old_lines) + 1, "product_id": _by_sku[_sku]["id"],
                               "material_id": _mat[_m], "qty_per_unit": _q})
    db.write("bill_of_materials", _old_lines)
    db.write("settings", [])
    db.write("material_prices", [])
    for _name in ("packing_teams", "packing_requests", "packing_stock", "packing_stock_moves"):
        db.write(_name, [])
    db.write("users", [{k: v for k, v in u.items() if k != "packing_team_id"} for u in db.read("users")])
    _old_runs = [{k: v for k, v in r.items() if k not in (
        "team_id", "team_name", "stock_source", "packing_request_id", "assistants", "materials")}
        for r in db.read("packing_runs")]
    db.write("packing_runs", _old_runs)
    _odd = [db.insert("sales_orders", {"customer_id": 1, "status": "Confirmed", "total": 108.51, "items": [],
                                       "payment_status": "Partial"})["id"] for _ in range(2)]
    for _sum in (10.85, 21.7, 75.96):
        db.insert("payments", {"sales_order_id": _odd[0], "amount": _sum})
    db.insert("payments", {"sales_order_id": _odd[1], "amount": 100})
    _costs = {m["id"]: m.get("unit_cost") for m in db.read("raw_materials")}
    _ledger = db.read("inventory_transactions")
    _before = {n: open(os.path.join(_up, n), "rb").read() for n in os.listdir(_up) if n.endswith(".json")}

    # Without a backup nothing is touched.
    _real_copy = upgrades.shutil.copytree

    def _no_copy(*a, **k):
        raise OSError("disk full")
    upgrades.shutil.copytree = _no_copy
    try:
        _ran = upgrades.run()
    finally:
        upgrades.shutil.copytree = _real_copy
    check(_ran == [] and all(open(os.path.join(_up, n), "rb").read() == b for n, b in _before.items()),
          "no backup, no upgrade")

    check(upgrades.run() == [1, 2, 3, 4, 5], "an old data folder is upgraded")
    check([db.get("sales_orders", i)["payment_status"] for i in _odd] == ["Paid", "Partial"],
          "an order paid in full that still said Partial says Paid")
    _bak = upgrades.backup_path()
    check(_bak == _up + "-backup-before-upgrade-%d" % upgrades.LATEST
          and all(open(os.path.join(_bak, n), "rb").read() == b for n, b in _before.items()),
          "the folder was copied first, as it was")
    _now = {p["sku"]: p for p in db.read("products")}
    check(len(services.active_products()) == 22 and not _now["RFH-250"]["active"]
          and all(p["id"] in {q["id"] for q in db.read("products")} for p in _old_products)
          and all(p.get("active") in (True, False) for p in _now.values()),
          "it archives what is no longer made, adds the new sizes and deletes nothing")
    check(_now["OTH-LEMP"]["name"] == "Lemon Zest Powder 100 g"
          and _now["OTH-LEMP"]["id"] == _by_sku["OTH-LEMP"]["id"]
          and _now["OTH-GINP"]["name"] == "My own ginger",
          "Lemon Powder is renamed and keeps its id; a name changed here is kept")
    _facts = services.RecipeFacts()
    check(_now["PH-250"]["recipe_yield"] == 80 and len(_facts.lines(_now["PH-3.7L"]["id"])) == 2
          and [l["qty_per_unit"] for l in _facts.lines(_now["RC-125"]["id"])] == [0.16, 1]
          and not _now["RC-125"].get("recipe_yield")
          and len(_facts.lines(_now["RFH-250"]["id"])) == 3,
          "demo recipes are replaced; one that was edited here is kept")
    check(any("Robusta" in line for line in settings_service.get("upgrade_log")),
          "and the kept one is written down")
    check(db.read("inventory_transactions") == _ledger
          and {m["name"] for m in db.read("raw_materials")} >= set(_new_mats),
          "the new materials are added and no stock moves")
    _hist = db.read("material_prices")
    _opening = [r["material_id"] for r in _hist if r["source"] == "Opening"]
    check(sorted(_opening) == sorted(m["id"] for m in db.read("raw_materials") if services.is_purchasable(m))
          and any(r["source"] == "PO" for r in _hist) and all(r["history_only"] for r in _hist)
          and all(db.get("raw_materials", i).get("unit_cost") == v for i, v in _costs.items()),
          "every material starts its price history; goods received before are in it and change no cost")
    check([t["channels"] for t in packing.teams()] == [[c] for c in services.PACKING_CHANNELS]
          and [packing.user_team(db.query("users", username=n)[0])["name"] for n in ("packer1", "packer2")]
          == ["Shopee Team", "TikTok Team"] and db.read("packing_runs") == _old_runs,
          "every platform gets a packing team; the runs already made are left alone")
    _after = {n: open(os.path.join(_up, n), "rb").read() for n in os.listdir(_up) if n.endswith(".json")}
    check(upgrades.run() == [], "the upgrade runs once")
    # An older folder put back later: the old copy is not of this data.
    for _n, _b2 in _before.items():
        open(os.path.join(_up, _n), "wb").write(_b2)
    _cust = db.insert("customers", {"name": "Added after the first upgrade"})
    _mine = {n: open(os.path.join(_up, n), "rb").read() for n in _before}
    _real_upd = db.update

    def _power_cut(name, *a, **k):
        if name == "users":
            raise OSError("power cut")
        return _real_upd(name, *a, **k)
    db.update = _power_cut          # step 3 stops after the teams are made
    _stderr, sys.stderr = sys.stderr, io.StringIO()     # its traceback is expected
    try:
        _ran = upgrades.run()
    finally:
        db.update, sys.stderr = _real_upd, _stderr
    _bak2 = upgrades.backup_path()
    check(_ran == [1, 2] and _bak2 != _bak and _bak2.startswith(_bak)
          and all(open(os.path.join(_bak2, n), "rb").read() == b for n, b in _mine.items())
          and all(open(os.path.join(_bak, n), "rb").read() == b for n, b in _before.items()),
          "a folder put back gets its own backup; the older one is kept")
    check(upgrades.run() == [3, 4, 5] and upgrades.backup_path() == _bak2
          and [packing.user_team(db.query("users", username=n)[0])["name"] for n in ("packer1", "packer2")]
          == ["Shopee Team", "TikTok Team"] and len(packing.teams()) == len(services.PACKING_CHANNELS)
          and any(n.get("link") == "/packing-teams/" and n["user_id"] == _user["packing"]["id"]
                  for n in db.read("notifications"))
          and any("teams" in line for line in settings_service.get("upgrade_log")),
          "a step that stopped half way is finished with the same backup: packers placed, the head told")
    for _n, _b2 in _after.items():
        open(os.path.join(_up, _n), "wb").write(_b2)
    settings_service.put("data_version", 0)
    upgrades.run()
    check(all(open(os.path.join(_up, n), "rb").read() == b for n, b in _after.items()
              if n in ("products.json", "raw_materials.json", "bill_of_materials.json",
                       "notifications.json", "material_prices.json", "packing_teams.json",
                       "users.json", "packing_runs.json")), "and running it again changes nothing")
    with application.test_client() as c:
        login(c, "superadmin", "super123")
        check(all(c.get(u).status_code == 200 for u in (
            "/catalog/", "/catalog/product/%d/bom" % _now["RC-125"]["id"], "/production/batch/new",
            "/production/", "/reports/", "/analytics/forecast", "/products-in-out/",
            "/material-prices/", "/expenses/", "/packing/", "/packing/new", "/packing/history",
            "/packing/%d" % _old_runs[0]["id"], "/packing/%d/slip" % _old_runs[0]["id"],
            "/packing-requests/", "/packing-requests/stock", "/packing-teams/",
            "/packing-monitor/?period=all")),
            "the pages open on the upgraded records")
finally:
    db.DATA_DIR = _smoke_dir
    shutil.rmtree(_up_root, ignore_errors=True)

# 14) chatbot answers
with application.test_client() as c:
    login(c, "admin", "admin123")
    j = c.post("/chatbot/ask",
               json={"question": "what is low in stock?"}).get_json()
    check(bool(j and j.get("answer")), "chatbot answers")

# 15) Sales, reports, accounts and the start-up: the slips that lost or doubled something.
import csv as _csv                 # noqa: E402
import json as _json               # noqa: E402
import subprocess                  # noqa: E402
from datetime import date as _date, timedelta as _delta     # noqa: E402

import ai                          # noqa: E402
import assets_service as _assets   # noqa: E402
import charts                      # noqa: E402
import expenses_service as _exp    # noqa: E402
import mysql_export as _mysql      # noqa: E402
import packing_service as _pack    # noqa: E402
import seed as _seed               # noqa: E402
import settings_service as _set    # noqa: E402
import xlsx as _xlsx               # noqa: E402

_day_ago = lambda days: (_date.today() - _delta(days=days)).isoformat()  # noqa: E731
_now_day = services.today_iso()


def together(times, call):
    """What ``call`` returned, from so many threads started together."""
    import threading
    got, gate = [], threading.Barrier(times)

    def _run():
        gate.wait()
        got.append(call())
    runs = [threading.Thread(target=_run) for _ in range(times)]
    [t.start() for t in runs], [t.join() for t in runs]
    return got


def said(client, url, data=None, **kw):
    """The page a form leads to, with its message."""
    return client.post(url, data=data or {}, follow_redirects=True, **kw).get_data(as_text=True)


# Sales orders: whole pieces, no silent prices, no payment above what is owed.
_buyer = db.insert("customers", {"name": "Review Buyer", "created_at": services.now_iso()})["id"]
_pa, _pb = [db.insert("products", {
    "name": n, "sku": s, "family": "Review", "category": "Honey Products", "unit": "bottle", "price": 100.0,
    "stock_qty": 50, "reorder_level": 0, "active": True, "created_at": services.now_iso()})["id"]
    for n, s in (("Review jar A", "REV-A"), ("Review jar B", "REV-B"))]
_pcs = lambda pid: services.current_stock("product", pid)   # noqa: E731


def order(*lines, confirm=True, **kw):
    got, err = services.create_sales_order(_buyer, [
        dict(product_id=p, qty=q, unit_price=u) for p, q, u in lines], user_id=1, **kw)
    if confirm and got:
        services.confirm_sales_order(got["id"], 1)
        got = db.get("sales_orders", got["id"])
    return got, err


check(all(order(*ls, **kw)[1] for ls, kw in (
    ([(_pa, 1.5, 10)], {}), ([(_pa, -1, 10)], {}), ([(_pa, 1, -10)], {}), ([(_pa, 1, "abc")], {}),
    ([(999999, 1, 10), (_pa, 1, 10)], {}), ([(_pa, 1, 10)], {"discount": 11}), ([(_pa, 1, 10)], {"discount": "x"}))),
    "a sales order refuses half pieces, wrong prices, an unknown product and too much discount")
_o, _ = order((_pa, 4, ""), confirm=False)
check(_o["total"] == 400 and services.create_delivery(_o["id"])[1]
      and services.process_return(_o["id"], _pa, 1, "x")[1],
      "a blank price is the product's own; no delivery or return before the order is confirmed")
with application.test_client() as c:
    login(c, "service", "service123")
    _page = c.get("/orders/new").data.decode("utf-8")
check('box.value === "" ? box.placeholder : box.value' in _page and "box.value = box.placeholder" in _page,
      "and the order form counts a blank price the same way")
_all = together(6, lambda: services.confirm_sales_order(_o["id"], 1)[0])
check(sum(map(bool, _all)) == 1 and _pcs(_pa) == 46, "six clicks on Confirm take the stock once")
_all = together(6, lambda: services.record_payment(_o["id"], 400, user_id=1)[0])
check(sum(map(bool, _all)) == 1 and services.order_balance(db.get("sales_orders", _o["id"])) == 0,
      "six clicks on Pay record one payment; more than is owed is refused")
_all = together(6, lambda: services.process_return(_o["id"], _pa, 4, "x", 1)[0])
check(sum(map(bool, _all)) == 1 and _pcs(_pa) == 50, "six clicks on Return bring the pieces back once")

# Deliveries and partly packed orders.
_team = _pack.team_for_channel("VIP")
_head = db.query("users", username="packing")[0]["id"]
_run = lambda lines, **kw: _pack.pack_now("VIP", _head, [        # noqa: E731
    dict(product_id=p, qty=q, damaged_qty=d) for p, q, d in lines], _head, **kw)
_o, _ = order((_pa, 5, 10))
_r, _err = _run([(_pa, 3, 0)], sales_order_id=_o["id"])
check(_r and _run([(_pa, 3, 0)], sales_order_id=_o["id"])[1] and _run([(_pb, 1, 0)], sales_order_id=_o["id"])[1],
      "a sales order can't be packed beyond what it has left, or with another product (%s)" % (_err or "ok"))
_dl, _ = services.create_delivery(_o["id"], _now_day, user_id=1)
services.update_delivery(_dl["id"], status="Delivered")
check(db.get("sales_orders", _o["id"])["status"] == "Confirmed" and _pack.order_to_pack(_o)[0] == 2
      and not _run([(_pa, 2, 0)], sales_order_id=_o["id"])[1],
      "delivering part of an order leaves it open, and the rest can still be packed")
check(services.update_delivery(_dl["id"], status="Scheduled")[1] and services.update_delivery(_dl["id"], status="Zzz")[1],
      "a delivery that arrived stays delivered, and only the listed statuses are taken")
_o, _ = order((_pb, 3, 10))
check(_run([(_pb, 3, 1)], sales_order_id=_o["id"])[1] and not _run([(_pb, 3, 0)], sales_order_id=_o["id"])[1],
      "a damaged piece of a sales order needs a replacement from the team's stock")
check(_run([(_pb, 1, 0)], pack_date="1999-01-01")[1], "a pack date years ago is refused")
_pc = db.insert("products", {
    "name": "Review jar C", "sku": "REV-C", "family": "Review", "category": "Honey Products", "unit": "bottle",
    "price": 100.0, "stock_qty": 100, "reorder_level": 0, "active": True, "created_at": services.now_iso()})["id"]
_o, _ = order((_pc, 10, 10))
_r, _err = _run([(_pc, 10, 0)], sales_order_id=_o["id"])
_, _err = services.process_return(_o["id"], _pc, 3, "Fewer wanted", 1)
_was = _pcs(_pc)
_pack.cancel_packing_run(_r["id"], 1)
check(_r["run_code"] in (_err or "") and _was == 90 and not services.process_return(_o["id"], _pc, 3, "Fewer wanted", 1)[1]
      and _pcs(_pc) == 93 and _run([(_pc, 8, 0)], sales_order_id=_o["id"])[1],
      "pieces in a run that is packed and not sent can't come back to stock until the run is cancelled")
with application.test_client() as c:
    login(c, "packing", "pack123")
    _page = c.get("/packing/%d" % _r["id"]).data.decode("utf-8")
    _form = c.get("/packing/new?order=%d&channel=VIP" % _o["id"]).data.decode("utf-8")
    check("still set aside for SO-%d" % _o["id"] in _page and "7 still to pack" in _page and "went back" not in _page
          and "/packing/new?order=%d&amp;channel=VIP" % _o["id"] in _page
          and '<option value="%d" selected>SO-' % _o["id"] in _form and 'inputmode="numeric" value="7"' in _form,
          "a cancelled run of a sales order says to pack that order again, and the link fills it in")
_r, _err = _run([(_pc, 7, 0)], sales_order_id=_o["id"])
services.dispatch_packing_run(_r["id"], services.DISPATCH_DISBURSED, "Ana", 1)
check(not services.process_return(_o["id"], _pc, 7, "Broken", 1)[1] and _pcs(_pc) == 100, "what was sent out can be returned")

_state = lambda: db.get("sales_orders", _o["id"])["status"]     # noqa: E731
_both = []
for _end in ("Delivered", "Cancelled"):
    _o, _ = order((_pc, 10, 10))
    _runs2, _dls = [], []
    for _qty in (4, 6):
        _runs2.append(_run([(_pc, _qty, 0)], sales_order_id=_o["id"])[0])
        _dls.append(services.create_delivery(_o["id"], _now_day, user_id=1)[0]["id"])
    with application.test_client() as c:
        login(c, "service", "service123")
        _page = said(c, "/deliveries/%d/update" % _dls[0], {"status": "Delivered"})
    _mid = _state()
    services.update_delivery(_dls[1], status=_end)
    _both.append((_mid, "delivery #%d has not arrived yet" % _dls[1] in _page, _state()))
_again, _err = services.create_delivery(_o["id"], _now_day, user_id=1)
services.update_delivery(_again["id"], status="Delivered")
check(_both == [("Confirmed", True, "Delivered"), ("Confirmed", True, "Confirmed")] and _state() == "Delivered",
      "an order in two deliveries is delivered with the last one; a cancelled one can be scheduled again (%s)" % _both)
_o, _ = order((_pc, 5, 10))
_dls = [services.create_delivery(_o["id"], _now_day, user_id=1)[0]["id"] for _ in range(2)]
services.update_delivery(_dls[0], status="Delivered")
services.update_delivery(_dls[1], status="Cancelled")
check(_state() == "Delivered", "a second delivery made by mistake and cancelled doesn't keep the order open")
_o, _ = order((_pc, 7, 10))
_run([(_pc, 4, 0)], sales_order_id=_o["id"])
services.update_delivery(services.create_delivery(_o["id"], _now_day, user_id=1)[0]["id"], status="Delivered")
_run([(_pc, 2, 0)], sales_order_id=_o["id"])
services.process_return(_o["id"], _pc, 1, "Fewer wanted", 1)
check(_state() == "Confirmed", "a return doesn't close an order with pieces packed after the last delivery")


def halves(*sent, deliveries=2):
    """An order of 10 packed as 4 and 6 -> (runs, deliveries); ``sent``: which
    of the runs are recorded as sent out."""
    global _o
    _o, _ = order((_pc, 10, 10))
    runs = [_run([(_pc, q, 0)], sales_order_id=_o["id"])[0] for q in (4, 6)]
    for n in sent:
        services.dispatch_packing_run(runs[n]["id"], services.DISPATCH_DISBURSED, "Ana", 1)
    return runs, [services.create_delivery(_o["id"], _now_day, user_id=1)[0]["id"] for _ in range(deliveries)]


def figures():
    row = _pack.order_figures(db.get("sales_orders", _o["id"]))[_pc]
    return [row[k] for k in ("left", "waiting", "sent")]


_arrive = lambda d, **kw: services.update_delivery(d, status="Delivered", **kw)     # noqa: E731
_runs2, _dls = halves(0, deliveries=1)
with application.test_client() as c:
    login(c, "service", "service123")
    _page = said(c, "/deliveries/%d/update" % _dls[0], {"status": "Delivered"})
    _mid = (_state(), figures())
    _again, _err = services.create_delivery(_o["id"], _now_day, user_id=1)
    _arrive(_again["id"])
    check(_mid == ("Confirmed", [0, 6, 4]) and "%s is packed and not sent yet" % _runs2[1]["run_code"] in _page
          and _state() == "Delivered", "an order waits for a run that is packed and not sent (%s %s)" % (_mid, _err))
    _runs2, _dls = halves(0, 1)
    _arrive(_dls[0])
    services.update_delivery(_dls[1], status="Cancelled")
    _mid, _page = _state(), c.get("/orders/%d" % _o["id"]).data.decode("utf-8")
    _again, _err = services.create_delivery(_o["id"], _now_day, user_id=1)
    _arrive((_again or {"id": _dls[1]})["id"])
    check(_mid == "Confirmed" and "6 of its pieces were sent and have not arrived" in _page
          and not _err and _state() == "Delivered" and services.update_delivery(_dls[1], status="Scheduled")[1],
          "when the second delivery fails, the order stays open for a new one")
    # The rest is called off after the first part arrived.
    _runs2, _dls = halves(0, deliveries=1)
    _arrive(_dls[0])
    _pack.cancel_packing_run(_runs2[1]["id"], 1)
    _page, _was = c.get("/orders/%d" % _o["id"]).data.decode("utf-8"), _pcs(_pc)
    _wrong = said(c, "/orders/%d/return" % _o["id"], {"product_id": _pc, "qty": 5, "source": "customer"})
    _mine = said(c, "/orders/%d/return" % _o["id"], {"product_id": _pc, "qty": 1, "source": "customer"})
    _mid = (_state(), figures())
    said(c, "/orders/%d/return" % _o["id"], {"product_id": _pc, "qty": 6, "source": "unsent"})
    check('name="source" required' in _page and "only 4 with the customer" in _wrong and "Return recorded" in _mine
          and _mid == ("Confirmed", [6, 0, 3]) and (_state(), figures()) == ("Delivered", [0, 0, 3])
          and _pcs(_pc) == _was + 7, "a return says where the pieces were; what was never sent is not packed again (%s)" % (_mid,))
    # Packed in two runs: the delivery says which one it brought.
    _runs2, _dls = halves(0, 1, deliveries=1)
    _page = c.get("/deliveries/").data.decode("utf-8")
    _none = said(c, "/deliveries/%d/update" % _dls[0], {"status": "Delivered", "ask_runs": "1"})
    said(c, "/deliveries/%d/update" % _dls[0], {"status": "Delivered", "ask_runs": "1", "run_id": _runs2[1]["id"]})
    check('name="run_id" value="%d" checked' % _runs2[1]["id"] in _page and "Choose the packing runs" in _none
          and _state() == "Confirmed" and db.get("deliveries", _dls[0])["run_ids"] == [_runs2[1]["id"]],
          "a delivery that brought one of two runs leaves the order open")
    # The list asks this for every open delivery, so it reads each file once.
    halves(0, 1)
    _reads, _read = [], db.read
    db.read = lambda name: (_reads.append(name), _read(name))[1]
    try:
        _page = c.get("/deliveries/").data.decode("utf-8")
    finally:
        db.read = _read
    check(_page.count('name="ask_runs"') >= 2 and all(_reads.count(n) == 1 for n in (
        "deliveries", "packing_runs", "sales_orders")), "the deliveries page doesn't read the files again per delivery")
_o, _ = order((_pc, 5, 10))
_r, _ = _run([(_pc, 2, 1)], sales_order_id=_o["id"])
_was = _pcs(_pc)
_ret, _ = services.process_return(_o["id"], _pc, 3, "Called off", 1)
check(_ret["restocked_qty"] == 2 and _pcs(_pc) == _was + 2, "a piece damaged while packing doesn't come back to stock")
# An order from before any of this was written down.
_runs2, _dls = halves(0, deliveries=1)
_pack.cancel_packing_run(_runs2[1]["id"], 1)
db.update("deliveries", _dls[0], {"status": "Delivered", "delivered_at": services.now_iso()})
db.insert("returns", {"sales_order_id": _o["id"], "product_id": _pc, "qty": 6.0, "created_at": services.now_iso()})
_mid = (_state(), figures())
upgrades._step_open_orders()
check(_mid == ("Confirmed", [0, 0, 4]) and _state() == "Delivered" and figures() == [0, 0, 4]
      and db.get("deliveries", _dls[0])["run_ids"] == [_runs2[0]["id"]],
      "an old order with nothing left to pack or deliver is closed by the upgrade (%s)" % (_mid,))

_o, _ = order((_pc, 1, 108.51))
_said = [services.record_payment(_o["id"], x, user_id=1)[1] for x in (10.85, 21.7, 75.96)]
check("(Partial)" in _said[1] and "(Paid)" in _said[2] and db.get("sales_orders", _o["id"])["payment_status"] == "Paid",
      "an order paid in centavos is Paid when nothing is owed")

# The day a run was sent out, not the day it was packed.
_sums = services.packing_summary([
    dict(channel="VIP", pack_date=_day_ago(1), total_qty=q, status=s, handed_at=h) for q, s, h in (
        (2, "Handed to Courier", services.now_iso()), (3, "Disbursed", ""), (4, "Packed", ""))], _now_day, _now_day)
check([_sums[k] for k in ("packed_qty", "courier_qty", "disbursed_qty", "waiting_qty")] == [0, 2, 0, 4]
      and [r for r in _sums["per_channel"] if r["channel"] == "VIP"][0]["courier_qty"] == 2,
      "sent out today counts today, also when it was packed before; waiting is of any date")

# Stock releases: decided once, by a listed decision.
_sr, _ = services.create_sales_request(1, _pb, 2)
check(services.create_sales_request(1, _pb, 0.5)[1] and services.decide_sales_request(_sr["id"], "zzz", "")[1]
      and services.decide_sales_request(_sr["id"], "approve", "", 1)[0], "a stock release is for whole pieces")
_had = _pcs(_pb)
_all = together(6, lambda: services.fulfil_sales_request(_sr["id"], 1)[0])
check(sum(map(bool, _all)) == 1 and _pcs(_pb) == _had - 2 and services.decide_sales_request(_sr["id"], "approve", "", 1)[1],
      "released once, and it can't be approved a second time")

# Marketplace files.
def csv_upload(client, name, header, *rows):
    out = io.StringIO()
    _csv.writer(out).writerows([header.split("|")] + [r.split("|") for r in rows])
    upload(client, "Shopify", name, out.getvalue().encode())
    return db.read("platform_imports")[-1]


_head_row = "Name|Created at|Financial Status|Lineitem quantity|Lineitem name|Lineitem price|Lineitem sku|" \
            "Lineitem discount|Billing Name|Shipping Province"
_of = lambda ref: [r for r in db.read("platform_sales") if r["order_ref"] == ref]     # noqa: E731
with application.test_client() as c:
    login(c, "marketing", "market123")
    csv_upload(c, "rev-a.csv", _head_row,
               "#R1|2026-10-12 10:00:00 +0800|refunded|1|Pure Honey 250ml|300||0|Ana|Cebu",
               "#R1|||2|Moringa Powder 100g|150||0||",
               "#R2|2026-10-12 10:00:00 +0800|paid|1|Pure Honey 250ml|300||0|Ben|Cebu")
    check([r["status_group"] for r in _of("#R1")] == ["Returned"] * 2 and _of("#R1")[1]["order_date"] == "2026-10-12",
          "the second line of a Shopify order has its date and its refund")
    _first = _of("#R2")[0]["import_id"]
    _second = csv_upload(c, "rev-b.csv", _head_row,
                         "#R2|2026-10-12 10:00:00 +0800|refunded|1|Pure Honey 250ml|300||0|Ben|Cebu",
                         "#R3|2026-10-13 10:00:00 +0800|paid|1|Pure Honey 250ml|300||0|Cy|Cebu")
    _page = c.get("/platforms/?view=uploads").get_data(as_text=True)
    _shown = dict(re.findall(r'/platforms/uploads/(\d+)".*?<b>₱([\d.,]+)</b>', _page, re.S))
    check((_shown[str(_first)], _shown[str(_second["id"])]) == ("0.00", "300.00")
          and "₱300.00" in c.get("/platforms/uploads/%d" % _second["id"]).get_data(as_text=True),
          "the list of uploads shows the same net sales as each upload's page")
    ps.delete_import(_first)
    check(len(_of("#R2")) == 1 and _of("#R2")[0]["status_group"] == "Returned" and not _of("#R1"),
          "removing an older upload keeps the lines a newer one has too")
    ps.delete_import(_second["id"])
    check(not _of("#R2") and not _of("#R3"), "removing that one as well removes them")
    _laz = [t for t in ps.all_templates() if t["platform"] == "Lazada"][0]
    _line = {_laz["mapping"]["order_ref"]: "L-1", _laz["mapping"]["product_name"]: "Pure Honey 500ml"}
    _rows3, _about = ps._parse_records(_laz, [dict(_line) for _ in range(3)], db.read("products"))
    check(len(_rows3) == 3 and len(ps._plan(_laz, _rows3, [])[0]) == 3,
          "three of the same item on a Lazada order are three pieces")

    def _pieces(*states):
        return ps._parse_records(_laz, [dict(_line, **{_laz["mapping"]["order_status"]: s, _laz["mapping"]["net_amount"]: "399"})
                                        for s in states], db.read("products"))[0]
    _saved = [dict(r, id=i, platform="Lazada") for i, r in enumerate(_pieces("canceled", "ready_to_ship", "ready_to_ship"), 1)]
    _new3, _known3 = ps._plan(_laz, _pieces("delivered", "delivered"), _saved)
    _new4, _known4 = ps._plan(_laz, _pieces("delivered", "canceled", "delivered"), _saved)
    check(not _new3 and [r["id"] for r, _ in _known3] == [2, 3]
          and not _new4 and [(r["id"], bool(ch)) for r, ch in _known4] == [(2, True), (1, False), (3, True)],
          "an export with some pieces of an order leaves the cancelled piece cancelled")
    _many = csv_upload(c, "rev-days.csv", _head_row, *[
        "#D%d|%s 10:00:00 +0800|paid|1|Pure Honey 250ml|100||0|Ana|Cebu" % (n, _day_ago(n)) for n in range(40)])
    _days = len([p for p in ps.sales_report(grain="day")["periods"] if p["key"]])
    check("latest 36 of %d" % _days in c.get("/platforms/?range=all&grain=day").get_data(as_text=True)
          and "latest 36 of" not in c.get("/platforms/?range=week&grain=day").get_data(as_text=True),
          "the chart says when it leaves out older periods")
    ps.delete_import(_many["id"])
    _quoted = csv_upload(c, "rev-quotes.csv", _head_row, *[
        "#Q%d|2026-10-12 10:00:00 +0800|paid|1|Honey, 250 mL|300||0|Cruz, Ana|Cebu" % n for n in range(60)] + [
        '#Q-LAST|2026-10-12 10:00:00 +0800|paid|3|Raw "Dark", Pure Honey 500 mL|699||0|Said "call"\nat the gate|Cebu'])
    check(_quoted["rows_imported"] == 61 and [(r["qty"], r["net_amount"]) for r in _of("#Q-LAST")] == [(3, 2097)],
          "a quotation mark inside a text of a CSV does not shift the columns or make another order")
    ps.delete_import(_quoted["id"])

    # A discount code is on the order; what doesn't add up is left alone and named.
    _disc_row = _head_row + "|Subtotal|Discount Amount"
    _disc = csv_upload(c, "rev-code.csv", _disc_row,
                       "#C1|2026-10-12 10:00:00 +0800|paid|2|Pure Honey 100ml|150||0|Ana|Cebu|900.00|100.00",
                       "#C1|||1|Pure Honey 500ml|700||0||||",
                       "#C2|2026-10-12 10:00:00 +0800|paid|1|Pure Honey 250ml|300||0|Ben|Cebu|300.00|80.00",
                       "#C3|2026-10-12 10:00:00 +0800|paid|1|Pure Honey 250ml|300||0|Cy|Cebu|100.00|50.00")
    _, _about = ps._parse_records(ps.all_templates("Shopify")[0], [
        {"Name": "#C3", "Lineitem price": "300", "Subtotal": "100.00", "Discount Amount": "50.00"}], [])
    check([[r["net_amount"] for r in _of(n)] for n in ("#C1", "#C2", "#C3")] == [[270, 630], [300], [300]]
          and _about["discounts"] == ["#C3"],
          "a Shopify discount code comes off the lines of its order, free shipping doesn't")
    # Another store's #C1, days later, is another order; the same one again is not.
    _kpi = lambda p="Shopify": {k: ps.sales_report(p)["kpis"][k] for k in ("net", "orders")}     # noqa: E731
    _was = _kpi()
    _store = csv_upload(c, "rev-store.csv", _disc_row,
                        "#C1|2026-10-28 10:00:00 +0800|paid|3|Pure Honey 100ml|150||0|Dee|Cebu|450.00|0.00")
    _now = _kpi()
    _same = csv_upload(c, "rev-store2.csv", _disc_row,
                       "#C1|2026-10-28 10:00:00 +0800|paid|3|Pure Honey 100ml|150||0|Dee|Cebu|450.00|0.00")
    check(len(_of("#C1")) == 3 and _now == {"net": _was["net"] + 450, "orders": _was["orders"] + 1} == _kpi()
          and _same["rows_imported"] == 0, "two Shopify stores with the same order number keep both orders")
    for _i in (_disc, _store, _same):
        ps.delete_import(_i["id"])

    def _sales_file(name, template_id, *rows):
        """Preview and save rows ("|" between the cells) from the sales folder."""
        with open(os.path.join(ps.UPLOAD_DIR, name), "w", newline="", encoding="utf-8") as f:
            _csv.writer(f).writerows(r.split("|") for r in rows)
        page = c.get("/platforms/upload/preview?file=%s&template_id=%d" % (name, template_id)).get_data(as_text=True)
        return ps.import_file(os.path.join(ps.UPLOAD_DIR, name), template_id, 1, name)[0], page
    _tpl = {p: ps.all_templates(p)[0] for p in ("Shopee", "TikTok")}
    _cols = lambda p, *more: [x for x in dict.fromkeys(_tpl[p]["mapping"].values()) if x] + list(more)     # noqa: E731

    def _shopee(ref, status, qty, day="2026-11-20 10:00"):
        cells = {"Order ID": ref, "Order Status": status, "Order Creation Date": day, "Quantity": str(qty),
                 "Product Name": "Pure Honey 100ml" if day else "", "Product Subtotal": str(150 * qty)}
        return "|".join(cells.get(x, "") for x in _cols("Shopee"))
    # The total row of a file is no order; an order that can still be returned was not returned.
    _was = _kpi("Shopee")
    _s1, _page = _sales_file("rev-s1.csv", _tpl["Shopee"]["id"], "|".join(_cols("Shopee")),
                             _shopee("SS1", "Order received, but buyer can still place a Return/Refund request until 2026-12-20", 4),
                             _shopee("SS2", "Cancelled", 2), _shopee("Total", "", 6, ""))
    check([r["status_group"] for r in _of("SS1")] == ["Completed"] and ps.status_group("Return/Refund requested") == "Returned",
          "a Shopee order the buyer can still return is a sale until it is returned")
    check(not _of("Total") and "Total (₱900.00)" in _page and _kpi("Shopee")["net"] == _was["net"] + 600
          and not ps._is_total("SUM-001", "", "") and not ps._is_total("Maria", "", ""),
          "the total row of a sales file is left out, and the preview says so")
    # An older file by mistake, and out again.
    _s2, _ = _sales_file("rev-s2.csv", _tpl["Shopee"]["id"], "|".join(_cols("Shopee")),
                         _shopee("SS1", "To ship", 1), _shopee("SS2", "To ship", 2))
    _mid = _kpi("Shopee")
    _, _said = ps.delete_import(_s2["id"])
    check(_mid["net"] == _was["net"] + 450 and _kpi("Shopee")["net"] == _was["net"] + 600
          and [(r["order_status"], r["status_group"], r["qty"]) for r in _of("SS2")] == [("Cancelled", "Cancelled", 2)]
          and "2 of them went back" in _said, "removing an upload undoes what it changed on lines another upload has")
    db.update("platform_sales", _of("SS1")[0]["id"], {"status_group": "Returned"})
    ps.refresh_saved_lines()
    check(_of("SS1")[0]["status_group"] == "Completed", "lines saved before get the right status group at the start")
    ps.delete_import(_s1["id"])
    # TikTok's settlement and its orders export have the same orders.
    _tt, _ = ps.save_template("Review TikTok orders", "TikTok", {
        "order_ref": "Order ID", "order_status": "Order Status", "sku": "Seller SKU", "product_name": "Product Name",
        "qty": "Quantity", "net_amount": "SKU Subtotal After Discount", "order_date": "Created Time"})
    _was = _kpi("TikTok")
    _t1, _ = _sales_file("rev-t1.csv", _tpl["TikTok"]["id"], "|".join(_cols("TikTok")), "|".join(
        {"Order/Adjustment ID": "577", "Transaction type": "Order", "Order created time": "2026/12/04",
         "Total settlement amount": "900"}.get(x, "") for x in _cols("TikTok")))
    _t2, _page = _sales_file(
        "rev-t2.csv", _tt["id"], "Order ID|Order Status|Seller SKU|Product Name|Quantity|SKU Subtotal After Discount|Created Time",
        "Platform unique order ID.|Current order status.|Seller sku input by the seller.|Platform product name.|"
        "SKU sold quantity in the order.|It equals SKU Subtotal - SKU Discount.|Order created time.",
        "577|Completed||Pure Honey 500ml|1|1000|2026-12-04", "578|Completed||Pure Honey 500ml|1|700|2026-12-05")
    check(_kpi("TikTok") == {"net": _was["net"] + 1600, "orders": _was["orders"] + 2} and len(_of("577")) == 1
          and not _of("Platform unique order ID.") and "rev-t1.csv" in _page and "Platform unique order ID." in _page,
          "a TikTok order in the settlement and in the orders file counts once, and the preview names it")
    for _i in (_t1, _t2):
        ps.delete_import(_i["id"])
    db.delete("platform_templates", _tt["id"])
    _pic = c.post("/platforms/upload", data={"platform": "Shopee", "source": "upload",
                                             "workbook": (io.BytesIO(b"PK\x03\x04broken"), "x.xlsx")},
                  content_type="multipart/form-data", follow_redirects=True)
    check(_pic.status_code == 200, "a broken workbook gets a message, not an error page")
    check(all(c.get("/platforms/?view=orders&range=custom&from=%s&to=%s" % d).status_code == 200
              for d in (("junk", "x"), ("2026-13-99", ""), ("2026-10-31", "2026-10-01"))),
          "the sales report opens with any dates in its address")
check(ps.parse_date("2026-02-31") == "" and ps.parse_date("10/25/2026", True) == "2026-10-25"
      and ps.read_number("1e400") is None and ps.read_number("(699.00)") == -699,
      "an impossible date or number of a file is not made up")
_matches = {n: (db.get("products", ps._match_product("", n)) or {}).get("name") or "" for n in (
    "High Quality Raw Forest Honey 500ml", "Right Honey 500 ml", "Pure Honey 500ml")}
check("Ginger" not in "".join(_matches.values()) and _matches["Pure Honey 500ml"].startswith("Pure Honey 500"),
      "listings are matched by whole words (%s)" % _matches)
_kind = lambda n: (db.get("products", ps._match_product("", n)) or {}).get("family")     # noqa: E731
check([_kind(n) for n in ("Calamansi Honey 1 Liter", "Honey Lemon & Ginger Concentrate 1L", "Ginger and Turmeric Honey",
                          "Honey with Ginger", "Lemon Honey 500ml", "Wild Honey 500ml", "Turmeric Powder 80g")]
      == ["Honey Calamansi Concentrate", "Honey Lemon Ginger Concentrate", "Honey Infused Turmeric Ginger",
          "Honey Infused Ginger", None, "Pure Honey", "Turmeric Powder"], "a flavoured honey is never counted as Pure Honey")
check([_kind(n) for n in ("Raw Forest Honey 1 Liter - great with lemon and ginger", "Raw Forest Honey infused with Ginger",
                          "Raw Forest Honey 200ml perfect with ginger tea")] == ["Pure Honey", "Honey Infused Ginger", None],
      "a Pure Honey listing that names what it goes well with stays Pure Honey")
_eq = {"platform": "Lazada", "order_ref": "A4", "sku": "PH", "product_name": "Honey", "variation": "", "discount": 0, "qty": 1}
_two = [dict(_eq, id=n, order_status="ready_to_ship", status_group="Completed", unit_price=p, gross_amount=p, net_amount=p)
        for n, p in ((1, 399), (2, 199))]
_got = ps._paired({"mapping": {"sku": "sku"}}, [dict(_two[1], order_status="canceled", status_group="Cancelled")], _two)
check(_got[0]["id"] == 2, "of two pieces paid differently, the one with the same amount is cancelled")
check([ps._match_product("", n) for n in ("Pure Honey 760ml", "Honey Lemon 777ml")] == [None, None]
      and ps._match_product("", "Pure Honey"), "a size that isn't in the catalog is not counted as another size")
_t = [t for t in db.read("platform_templates") if t["platform"] == "Shopify"][0]
db.delete("platform_templates", _t["id"])
ps.seed_builtin_templates()
check(not db.get("platform_templates", _t["id"]) and not [
    t for t in db.read("platform_templates") if t["platform"] == "Shopify"], "a template that was removed stays removed")
db.write("platform_templates", sorted(db.read("platform_templates") + [_t], key=lambda t: t["id"]))
_cells = _xlsx.write_csv([("x", [["=1+1", "-5", -5, "+63 917", "plain"]])])
_cells = (_cells.decode("utf-8-sig") if isinstance(_cells, bytes) else _cells)
check("'=1+1" in _cells and "'-5" not in _cells, "a formula somebody typed is text in the CSV; numbers stay numbers")

# Reports.
_out0, _ = services.customer_sales()
_o1, _ = order((_pb, 1, 1000))
_o2, _ = order((_pb, 1, 1000))
services.record_payment(_o1["id"], 1000, user_id=1)
_o3, _ = order((_pb, 1, 5000), confirm=False)
check(round(services.customer_sales()[0] - _out0, 2) == 1000,
      "Outstanding is what confirmed orders still owe: a pending order and another's payment don't change it")
_kinds = services.received_figures([
    {"status": services.BOX_ACCEPTED, "good_qty": 41, "unit": "kg"},
    {"status": services.BOX_ACCEPTED, "good_qty": 600, "unit": "pc"}])
check("41" in str(_kinds) and "600" in str(_kinds) and "641" not in str(_kinds), "kilos and pieces are not added up")
_as = db.insert("assets", {"name": "Review pump", "category": _assets.active_assets()[0].get("category"), "quantity": 1,
                           "active": True, "item_no": "REV-0", "created_at": services.now_iso()})
_spent = lambda: _exp.maintenance_spend(db.read("maintenance_logs"))     # noqa: E731
_was = _spent()
_job, _err = _assets.record_maintenance(_as["id"], "Preventive", _day_ago(-5), "Juan", "Scheduled",
                                        description="Yearly check", cost="700", user_id=1)
check(not _err and _spent() == _was, "planned maintenance is not money spent")
_soon, _err = _assets.record_maintenance(_as["id"], "Preventive", _day_ago(3), "Juan", "Completed",
                                         description="Oil", next_due=_day_ago(-10), user_id=1)
_assets.record_maintenance(_as["id"], "Cleaning", _now_day, "Juan", "Completed", description="Wiped", user_id=1)
check(_as["id"] in [d["asset_id"] for d in _assets.maintenance_due(14)],
      "a small job without a next date does not wipe out the service that is due")
with application.test_client() as c:
    login(c, "assets", "assets123")
    said(c, "/assets/maintenance/%d/status" % _job["id"], {"status": "Completed", "performed_on": _now_day})
    _job = db.get("maintenance_logs", _job["id"])
    check(_job["status"] == "Completed" and _job["cost"] == 700 and _spent() == _was + 700
          and _assets.update_maintenance(_job["id"], {"status": "Scheduled"})[1],
          "planned work is completed on the asset's page, keeps its cost and is final then")
_asset = db.insert("assets", {"name": "Review scale", "category": _as.get("category"), "quantity": 1, "active": True,
                              "item_no": "REV-1", "created_at": services.now_iso()})
_assets.record_movement(_asset["id"], "OUT", "Disposed / condemned", 1, person="Juan", user_id=1)
check(_assets.record_maintenance(_asset["id"], "Repair", _now_day, "Juan", "Completed", description="x")[1]
      and _asset["id"] not in [a["id"] for a in _assets.active_assets()],
      "a disposed item can't be serviced and is not offered any more")
_chart = str(charts.stacked_columns([
    {"label": "a", "net": -2100.0, "by_platform": {"TikTok": -2500.0, "Lazada": 400.0}},
    {"label": "b", "net": 900.0, "by_platform": {"Lazada": 900.0}}], ["TikTok", "Lazada"], {"TikTok": "#123456", "Lazada": "#654321"}))
_ys = [float(y) for y in re.findall(r"[ML](?:-?[\d.]+),(-?[\d.]+)", _chart)]
check(_ys and min(_ys) >= 0 and max(_ys) <= 600, "a week of refunds is drawn below the zero line, inside the chart")

# Forecasts, the assistant.
db.insert("sales_requests", {"product_id": _pa, "qty": 10, "status": "Fulfilled", "requestor_id": 1,
                             "created_at": _day_ago(35) + "T04:00:00+00:00"})
_series = ai.weekly_demand(_pa)
check(len(_series) == 6 and _series[-1] == (ai._week_label(ai._week_monday(_date.today())), 0.0)
      and len(ai.weekly_demand(_pa, full_weeks=True)) == 5,
      "weeks without a sale count as 0 up to now, and the running week is not forecast from")
_a1, _a2 = ai.chatbot_answer("how much Review jar B do we have?"), ai.chatbot_answer("stock of unicorn dust?")
check("Review jar B" in _a1 and "%g" % _pcs(_pb) in _a1 and "Review jar" not in _a2,
      "the assistant answers about the item that was named, and says so when there is none")
_new = [db.insert("raw_materials", {"name": "Revroot", "unit": "kg", "stock_qty": 5, "category": "raw"})["id"]]
_new_p = [db.insert("products", {"name": "Revroot Powder %s g" % g, "unit": "pack", "stock_qty": 7, "active": False})["id"]
          for g in (100, 200)]
_ans = [ai.chatbot_answer(q) for q in ("stock of Revroot Powder", "stock of revroot powder 200 g",
                                       "how many kg of revroot is in the shed")]
check("Which one" in _ans[0] and _ans[1].startswith("Revroot Powder 200 g: 7") and _ans[2].startswith("Revroot: 5 kg"),
      "a powder is not answered with the root it is made from (%s)" % _ans)
_ans = [ai.chatbot_answer(q) for q in ("stock of Revroot Powders", "stock of revroot powder 200", "stock of revroot 100",
                                       "how many revroots do we have in jars")]
check("Which one" in _ans[0] and _ans[1].startswith("Revroot Powder 200 g: 7") and _ans[2].startswith("Revroot Powder 100 g: 7")
      and _ans[3].startswith("Revroot: 5 kg"), "nor when the name is in the plural or its size has no unit (%s)" % _ans)
db.write("raw_materials", [m for m in db.read("raw_materials") if m["id"] not in _new])
db.write("products", [p for p in db.read("products") if p["id"] not in _new_p])
_real_fc, _have = ai.forecast_all_products, _pcs(_pb)
_plans = []
try:
    for _more in (0, 3, 50):
        ai.forecast_all_products = lambda periods=4: [{"product_id": _pb, "product_name": "Review jar B",
                                                       "forecast": [_have + _more - 10, 10]}]
        _plans.append([p["message"] for p in ai.production_plan_suggestions()])
        if not _more:
            _enough = ai.chatbot_answer("what should we produce?")
finally:
    ai.forecast_all_products = _real_fc
check(not _plans[0] and "~3 units" in _plans[1][0] and "~10 units" in _plans[2][0] and "stock on hand covers" in _enough,
      "nothing is suggested for production while the stock covers the demand, and never more than is missing")
_txns = db.read("inventory_transactions")
check(ai.movement_totals()["Received"] == sum(1 for t in _txns if t["txn_type"] in ("received", "qc_passed", "qc_failed")),
      "the movements chart counts entries, honey included")
_huge = max(abs(t["change_qty"]) for t in _txns) * 1000
db.write("inventory_transactions", _txns + [
    {"id": 10 ** 6 + n, "item_type": "product", "item_id": _pb, "change_qty": _huge if n else -_huge, "txn_type": "adjusted",
     "timestamp": ("2001-01-%02dT00:00:00+00:00" % n) if n else "2999-01-01T00:00:00+00:00"} for n in range(9)])
_odd = ai.anomaly_detection()
db.write("inventory_transactions", _txns)
check(len(_odd) == 8 and "-" in _odd[0]["message"].split("detected")[0] and "at" not in _odd[0],
      "the newest unusual movement comes first, however many old ones there are")
check("no other upload" in page_notes.NOTES["platforms.upload_detail"]["flow"],
      "the note on an upload says what removing it leaves")

# The MySQL export takes what the forms take.
db.update("customers", _buyer, {"phone": "0917-123-4567 / 0918-234-5678 / (082) 234-5678, look for Ate Maria"})
db.insert("platform_sales", {"platform": "Shopee", "order_ref": "REV-X", "order_date": "2026-02-31",
                             "product_id": 999999, "status_group": "Cancelled"})
_ddl, _dump = _mysql.build_schema_sql(), _mysql.build_data_sql()
check("`phone` VARCHAR(255)" in _ddl.split("CREATE TABLE `customers`")[1].split(";")[0]
      and "2026-02-31" not in _dump and "999999" not in _dump.split("INSERT INTO `platform_sales`")[1].split(";\n")[0],
      "long texts, impossible dates and links to nothing do not stop the import")
_known = {(t, k) for t, s in db.SCHEMA.items() for k in s["columns"]}
_lost = sorted({(t, k) for t in ("honey_containers", "batch_dispensing", "users", "maintenance_logs", "platform_sales")
                for r in _mysql.collect_rows()[t] for k in r if (t, k) not in _known})
check(not _lost, "no field is left out of the export (%s)" % (_lost or "all there"))

# Accounts.
_users = db.query("users", username="finance")[0]
a, f, f2 = [application.test_client() for _ in range(3)]
login(a, "superadmin", "super123")
login(f, "FINANCE", "finance123")
check(f.get("/ledger/").status_code == 200, "a user name is the same in capitals")
_new = dict(first_name="Review", last_name="Person", password="secret123", role="packing_member")
_n0 = len(db.read("users"))
said(a, "/users", dict(_new, username="rev1"))
said(a, "/users", dict(_new, username="REV1", first_name="Other"))
said(a, "/users", dict(_new, username="rev2"))
check(len(db.read("users")) == _n0 + 1, "no second account with the same user name or the same full name")
_page = said(a, "/users", dict(_new, username="REV1", first_name="Kept", email="kept@example.com"))
check('value="Kept"' in _page and 'value="kept@example.com"' in _page and 'value="packing_member" selected' in _page
      and "secret123" not in _page, "a refused account keeps what was typed, except the password")
_cookie = a.get_cookie("session").value

def _create():
    one = application.test_client()
    one.set_cookie("session", _cookie)
    return one.post("/users", data=dict(_new, username="rev3", first_name="Third")).status_code
together(6, _create)
check(len(db.query("users", username="rev3")) == 1, "six clicks on Create make one account")
_rev = db.query("users", username="rev1")[0]
said(a, "/users/%d/role" % _rev["id"], {"role": "finance_admin"})
_r1 = db.get("users", _rev["id"])
db.update("users", _rev["id"], {"position": "Head Cook"})
said(a, "/users/%d/role" % _rev["id"], {"role": "assets_head"})
check(_r1["position"] == "Finance Admin" and db.get("users", _rev["id"])["position"] == "Head Cook",
      "a new role changes the position on the forms, unless a title was typed")
said(a, "/users/%d/password" % _users["id"], {"password": "finance123"})
check(f.get("/ledger/").status_code == 302 and login(f, "finance", "finance123").status_code == 200
      and f.get("/ledger/").status_code == 200, "a password reset ends the sessions from before it")
said(a, "/users/%d/toggle" % _users["id"])
said(a, "/users/%d/toggle" % _users["id"])
check(f.get("/ledger/").status_code == 302, "disabling an account ends its sessions for good")
_me = a.get("/users")
check("Five roles" not in _me.get_data(as_text=True), "the Users page says nothing of five roles")
_dates = [said(a, "/users/%d/profile" % _rev["id"], {
    "first_name": "Review", "last_name": "Person", k: v}) for k, v in (
        ("birthdate", "1990-13-45"), ("birthdate", _day_ago(-1)), ("date_hired", "junk"))]
check(not db.get("users", _rev["id"]).get("birthdate") and not db.get("users", _rev["id"]).get("date_hired"),
      "a profile takes real dates only")
# Requests from other places, and odd ones.
check(a.post("/users", data=dict(_new, username="evil", first_name="Evil"),
             headers={"Origin": "http://evil.example"}).status_code == 403
      and not db.query("users", username="evil")
      and a.post("/settings/notes", data={"show": "1"}, headers={"Origin": "http://localhost"}).status_code == 302,
      "a form sent from another web site is refused")
check("SameSite=Lax" in application.test_client().post(
    "/login", data={"username": "finance", "password": "finance123"}).headers["Set-Cookie"],
    "the session cookie stays on this site")
check(a.post("/settings/theme", json=["dark"]).status_code == 400
      and a.post("/chatbot/ask", json=["x"]).status_code == 200
      and a.post("/chatbot/ask", json={"question": {"a": 1}}).status_code == 200,
      "odd requests get an answer, not an error page")
_lost_page, _no = a.get("/nope"), f2.get("/receiving/box/1")
check(_lost_page.status_code == 404 and 'class="sidebar' in _lost_page.get_data(as_text=True)
      and _no.status_code == 302 and _no.headers["Location"].endswith("/login"),
      "a missing page has the menu; signed out, every page leads to the sign-in")
login(f2, "receiving", "recv123")
_shut = f2.get("/users")
check(_shut.status_code == 403 and "not for your role" in _shut.get_data(as_text=True), "so has a closed page")
_pr = db.read("purchase_requests")[0]
_go = f2.get("/qr/go?token=PR-%d-%d" % (_pr["id"], _pr["items"][0]["item_id"]), follow_redirects=True)
check(_go.status_code == 200, "an old request label does not lead a receiver to a closed page")
check(a.get("/facility/pest/new?period=zzzzzzz", follow_redirects=True).status_code == 200, "a wrong month in the address is this month")
check('action="/qr/go"' in a.get("/dashboard").get_data(as_text=True), "the box at the top opens a code")

from PIL import Image as _Image    # noqa: E402
_dot = io.BytesIO()
_Image.new("RGB", (40, 40), "red").save(_dot, "PNG")


class _Upload(io.BytesIO):
    filename = "x.png"


_limit, _Image.MAX_IMAGE_PIXELS = _Image.MAX_IMAGE_PIXELS, 100
try:
    import profiles as _prof
    import uploads as _upl
    check("too large" in _prof.save_image(_users, "photo", _Upload(_dot.getvalue()))[1]
          and "too large" in _upl.read_picture(_Upload(_dot.getvalue()))[1]
          and "too large" in _upl.read_attachment(_Upload(_dot.getvalue()))[1], "a giant picture is refused")
finally:
    _Image.MAX_IMAGE_PIXELS = _limit
_mpo = io.BytesIO()
_Image.new("RGB", (40, 40), "red").save(_mpo, "MPO", save_all=True, append_images=[_Image.new("RGB", (40, 40))])
check(not _prof.save_image(_users, "photo", _Upload(_mpo.getvalue()))[1], "a picture from an iPhone or Samsung is a photo")

# The sign-in page and the key.
import auth as _auth               # noqa: E402

with application.test_client() as c:
    _here = c.get("/login").get_data(as_text=True)
    _lan = c.get("/login", base_url="http://192.168.1.5:5000",
                 environ_base={"REMOTE_ADDR": "192.168.1.9"}).get_data(as_text=True)
    check("super123" in _here and "super123" not in _lan, "the demo passwords show on this computer only")
_sa = db.query("users", username="superadmin")[0]
db.update("users", _sa["id"], {"password_hash": _auth.generate_password_hash("another-one")})
check("superadmin" not in [row[1] for row in _auth.demo_accounts()], "and each only until it is changed")
db.update("users", _sa["id"], {"password_hash": _sa["password_hash"]})
_key = open(os.path.join(db.DATA_DIR, "secret.key")).read()
check(len(_key) == 64 and application.secret_key == _key and "change-me" not in open(
    os.path.join(_HERE, "app.py"), encoding="utf-8").read(), "sessions are signed with a key of this install")

# A data file that can't be read is never written over.
_path = db._path("customers")
_good = open(_path, "rb").read()
_real_open = open
_busy = [3]


def _held(path, mode="r", *a, **k):
    if path == _path and mode == "r" and _busy[0]:
        _busy[0] -= 1
        raise PermissionError(13, "in use")
    return _real_open(path, mode, *a, **k)


db.open = _held
try:
    db.insert("customers", {"name": "Written while the file was held"})
    _n = len(db.read("customers"))
    _busy[0] = 10 ** 6
    try:
        db.insert("customers", {"name": "x"})
        _stopped = False
    except db.DataError:
        _stopped = True
finally:
    del db.open
check(_n == len(_json.loads(_good)) + 1 and _stopped and len(db.read("customers")) == _n,
      "a file another program holds is waited for; when it stays shut nothing is saved")
open(_path, "wb").write(b'[{"id": 1, "na')
with application.test_client() as c:
    login(c, "service", "service123")
    _r = c.post("/customers/", data={"name": "After the damage"})
    check(_r.status_code == 500 and b"customers.json" in _r.data and open(_path, "rb").read() == b'[{"id": 1, "na',
          "a damaged file is reported and left as it is, not replaced by a new one")
open(_path, "wb").write(_good)

# First start: stopped half way, and a folder that lost its users.
_box = tempfile.mkdtemp(prefix="amamio-start-")
db.DATA_DIR = os.path.join(_box, "data")
os.makedirs(db.DATA_DIR)
_real_assets = _seed._seed_assets
try:
    def _cut():
        raise KeyboardInterrupt
    _seed._seed_assets = _cut
    try:
        _seed.seed_if_empty()
    except KeyboardInterrupt:
        pass
    _half = bool(db.read("users")) and not db.read("assets")
    _seed._seed_assets = _real_assets
    _seed.seed_if_empty()
    check(_half and db.read("assets") and db.read("packing_teams") and not os.path.exists(
        os.path.join(db.DATA_DIR, "seeding")), "a first start that was stopped half way starts over")
    _io = services.product_in_out_report("2020-01-01", services.today_iso())
    check(_io["rows"] and not _io["mismatches"] and all(r["opening"] >= 0 for r in _io["rows"]),
          "the demo products never open below zero (%d mismatches)" % _io["mismatches"])
    os.remove(db._path("users"))
    _left = {n: open(os.path.join(db.DATA_DIR, n), "rb").read() for n in os.listdir(db.DATA_DIR)}
    try:
        _seed.seed_if_empty()
        _stopped = False
    except db.DataError:
        _stopped = True
    check(_stopped and _left == {n: open(os.path.join(db.DATA_DIR, n), "rb").read() for n in os.listdir(db.DATA_DIR)},
          "records without a users file are never filled with demo data")
    # Two programs on one folder.
    _claim = "import db, sys; db.DATA_DIR = sys.argv[1]; print(db.claim_data_folder())"
    _other = lambda: subprocess.run([sys.executable, "-c", _claim, db.DATA_DIR], cwd=_HERE,     # noqa: E731
                                    capture_output=True, text=True).stdout.strip()
    _got = [_other(), db.claim_data_folder(), _other()]
    db._claimed.pop().close()
    check(_got == ["True", True, "False"], "one program at a time on a data folder (%s)" % _got)
finally:
    _seed._seed_assets = _real_assets
    db.DATA_DIR = _smoke_dir
    shutil.rmtree(_box, ignore_errors=True)

print("\n=== %d failure(s) ===" % len(fails))
sys.exit(1 if fails else 0)
