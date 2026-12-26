"""Idempotent demo seeding for the Amamio Sales & Inventory Management System.

Seeds only when there are no users yet.  Master data comes from the client's
own paper forms (``seed_catalog.py``): the product list of the Daily
Production Report, the supplies on the four month-end reports and the asset
register; the Supplier Directory is the client's spreadsheet
(``seed_suppliers.py``).  On top of that it creates a login per
role, ~12 weeks of backdated history (so the AI has data to forecast), and
live examples of every monitored flow: deliveries received and inspected,
honey containers that passed and failed, packing runs that were disbursed or
handed to the courier, and the sample marketplace exports imported.
"""
import importlib
import os
import random
from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

import db
import packing_service as packing
import prices_service
import purchasing_service as pur
import seed_catalog as cat
import seed_suppliers
import services
import supplier_service
import upgrades
from security import ROLE_LABELS, ROLES

WEEKS = 12
TAG = "seed-history"

# ((first, middle, last), position, username, password, role) — placeholder
# staff; change these (Users & Profiles) before going live.
DEMO_USERS = [
    (("Ricardo", "Mendoza", "Villanueva"), "General Manager",
     "superadmin", "super123", "super_admin"),
    (("Liza", "Ramos", "Fernandez"), "Administrative Officer",
     "admin", "admin123", "admin"),
    (("Jerome", "Bautista", "Cabrera"), "Warehouse / Inventory Officer",
     "receiving", "recv123", "receiving_head"),
    (("Maria", "Santos", "Dela Cruz"), "Production Team Head",
     "production", "prod123", "production_head"),
    (("Angelica", "Torres", "Navarro"), "Packing Team Head",
     "packing", "pack123", "packing_head"),
    (("Joy", "Aquino", "Salazar"), "Packer",
     "packer1", "member123", "packing_member"),
    (("Mark Anthony", "Reyes", "Gonzales"), "Packer",
     "packer2", "member123", "packing_member"),
    (("Ronaldo", "Garcia", "Mercado"), "Assets Maintenance Head",
     "assets", "assets123", "assets_head"),
    (("Theresa", "Lim", "Villareal"), "Finance Officer",
     "finance", "finance123", "finance_admin"),
    (("Kristine", "Uy", "Belmonte"), "Customer Service Officer",
     "service", "service123", "customer_service_admin"),
    (("Paolo", "Cruz", "Dizon"), "Sales & Marketing Officer",
     "marketing", "market123", "sales_marketing_admin"),
]

# Staff without an account (Super Admin → Employees): placeholder names,
# picked as the requesting employee on purchase requests.
# ((first, middle, last), position, department)
DEMO_EMPLOYEES = [
    (("Jocelyn", "Pacana", "Lagura"), "Production Staff", "Production"),
    (("Rodel", "Amper", "Tagalog"), "Machine Operator", "Production"),
    (("Cristina", "Bacus", "Ompad"), "QA / QC Staff", "Production"),
    (("Arnel", "Sumalinog", "Dagohoy"), "Production Staff", "Production"),
    (("Dennis", "Mahinay", "Calunod"), "Warehouse Helper", "Warehouse"),
    (("Rhea", "Cabahug", "Lumapas"), "Inventory Clerk", "Warehouse"),
    (("Kimberly", "Ladera", "Abellana"), "Packing Staff", "Packing"),
    (("Ruel", "Tampus", "Gabutero"), "Packing Staff", "Packing"),
    (("Grace", "Ybañez", "Manlangit"), "Labeler", "Packing"),
    (("Edgardo", "Pepito", "Sanchez"), "Maintenance Technician", "Assets & Maintenance"),
    (("Nestor", "Villamor", "Bation"), "Utility / Sanitation Staff", "Assets & Maintenance"),
    (("Carmela", "Dumdum", "Ocampo"), "Bookkeeper", "Office / Admin"),
    (("Jessa Mae", "Bulahan", "Lim"), "Purchasing Clerk", "Office / Admin"),
]


def _iso(dt):
    """A sample-history timestamp — never later than now (early in the week
    the generated week would otherwise run into the coming days)."""
    now = datetime.now(timezone.utc)
    if dt.tzinfo is not None and dt > now:
        dt = now - timedelta(minutes=5)
    return dt.isoformat()


def _this_monday():
    now = datetime.now(timezone.utc)
    monday = now - timedelta(days=now.weekday())
    return monday.replace(hour=9, minute=0, second=0, microsecond=0)


def _days_ago(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).date().isoformat()


_UNFINISHED = "seeding"        # a marker file: the demo data is half made


def seed_if_empty():
    """Make the demo data in a new, empty data folder.  A folder that has
    records but no users file has lost it: it is never filled in over them."""
    marker = os.path.join(db.DATA_DIR, _UNFINISHED)
    files = [db._path(name) for name in db.COLLECTIONS if os.path.exists(db._path(name))]
    if os.path.exists(marker):
        # The first start was stopped half way: nobody has worked in it yet.
        for path in files:
            os.remove(path)
    elif db.read("users"):
        return
    elif files:
        raise db.DataError(
            "There are no users in %s, though it holds other records. Nothing was changed. "
            "Put users.json back from a backup, or start with an empty data folder." % db.DATA_DIR)
    os.makedirs(db.DATA_DIR, exist_ok=True)
    with open(marker, "w", encoding="utf-8") as f:
        f.write("The demo data is being made. This file is removed when it is done.\n")
    _seed_all()
    os.remove(marker)


def _seed_all():
    _seed_roles()
    users = _seed_users()
    seed_employees()
    suppliers = _seed_suppliers()
    _seed_customers()
    materials = _seed_materials(suppliers)
    _seed_supplier_items(suppliers, materials)
    products = _seed_products()
    _seed_assets()
    _seed_bom(materials, products)
    _seed_history(users, materials, products)
    _seed_receiving(users, suppliers, materials)
    _seed_honey(users, suppliers, materials)
    _seed_packing(users, products, materials)
    _seed_live_docs(users, products, materials)
    _seed_platform_sales(users)
    _seed_module_demos(users)
    _reconcile_opening_balances()
    _seed_ai_snapshots()
    prices_service.begin()
    # Seeded in its final state: there is nothing to upgrade.
    upgrades.mark_current()


def _reconcile_opening_balances():
    """Make the backdated demo ledger agree with the demo stock levels.

    Stock levels are set directly, but the history adds backdated
    movements; walking the ledger backwards from today's stock could then
    dip below zero (a report would show a negative balance).  Where it
    would, an opening balance is booked before the first movement and the
    stock raised by the lowest balance, so every running balance is >= 0.
    The entry is everything the later movements don't explain: the balance
    before it is zero."""
    txns = db.read("inventory_transactions")
    by_item = {}
    for t in txns:
        by_item.setdefault((t["item_type"], t["item_id"]), []).append(t)
    openings = []
    for (item_type, item_id), rows in by_item.items():
        rows.sort(key=lambda t: t.get("timestamp") or "")
        current = services.current_stock(item_type, item_id)
        running = current - sum(float(t["change_qty"]) for t in rows)
        lowest = running
        for t in rows:
            running += float(t["change_qty"])
            lowest = min(lowest, running)
        if lowest >= -1e-9:
            continue
        deficit = round(-lowest, 3)
        first = datetime.fromisoformat(rows[0]["timestamp"]) - timedelta(minutes=1)
        opening = round(current + deficit - sum(float(t["change_qty"]) for t in rows), 3)
        if opening:
            openings.append(_txn_dict(item_type, item_id, opening, "adjusted",
                                      _iso(first), None))
            openings[-1]["reference_id"] = "opening balance"
        table = "raw_materials" if item_type == "material" else "products"
        db.update(table, item_id, {"stock_qty": round(current + deficit, 3)})
    db.insert_many("inventory_transactions", openings)


def _seed_ai_snapshots():
    """Populate the AI_Forecasts / AI_Recommendations tables from the demo data."""
    import ai
    services.save_ai_forecasts(ai.forecast_all_products())
    services.save_ai_recommendations(ai.all_recommendations())


def _seed_roles():
    for key, name, desc in ROLES:
        db.insert("roles", {"key": key, "name": name, "description": desc})


def make_user(name, username, password, role, profile=None):
    return db.insert("users", {
        **(profile or {}),
        "name": name, "username": username,
        "password_hash": generate_password_hash(password),
        "role": role, "email": "%s@amamio.ph" % username,
        "phone": "", "team": ROLE_LABELS.get(role, role),
        "active": True, "last_login": None,
        "created_at": services.now_iso(),
    })


def _seed_users():
    users = {}
    for (first, middle, last), position, username, pw, role in DEMO_USERS:
        u = make_user(" ".join((first, middle, last)), username, pw, role,
                      {"first_name": first, "middle_name": middle,
                       "last_name": last, "position": position})
        users.setdefault(role, u)
        users[username] = u
    return users


def seed_employees():
    """The placeholder employee list (only when it is empty)."""
    if db.read("employees"):
        return
    now = services.now_iso()
    db.insert_many("employees", [{
        "first_name": first, "middle_name": middle, "last_name": last,
        "suffix": "", "name": " ".join((first, middle, last)),
        "position": position, "department": department,
        "employee_no": "AFP-E-%03d" % n, "phone": "", "created_at": now,
    } for n, ((first, middle, last), position, department)
        in enumerate(DEMO_EMPLOYEES, 1)])


def _seed_suppliers():
    """The client's Supplier Directory (``seed_suppliers.py``), keyed by the
    spreadsheet's No.  It starts on the Approved Supplier List (SOP
    section 6), as the paper directory did."""
    now = services.now_iso()
    rows = [dict(row, created_at=now, approved=True, approved_by=None,
                 approved_at=now) for row in seed_suppliers.rows()]
    return {row["ref_no"]: row for row in db.insert_many("suppliers", rows)}


def _seed_supplier_items(suppliers, materials):
    """Which catalog items each supplier supplies (``supplier_items``)."""
    now = services.now_iso()
    links = []
    for no, names in seed_suppliers.ITEM_LINKS.items():
        for name in names:
            links.append({"supplier_id": suppliers[no]["id"],
                          "material_id": materials[name]["id"],
                          "created_at": now})
    db.insert_many("supplier_items", links)


def _seed_customers():
    data = [
        ("Metro Grocers", "Liza Tan", "0917-200-3001",
         "purchasing@metrogrocers.ph", "Butuan City", "VIP"),
        ("Health Hub Store", "Marco Dela Cruz", "0917-200-3002",
         "orders@healthhub.ph", "Cagayan de Oro City", "VIP"),
        ("Sunrise Cafe", "Nina Santos", "0917-200-3003",
         "nina@sunrisecafe.ph", "Nasipit, Agusan del Norte", "Walk-in"),
        ("Wellness Mart", "Oliver Yu", "0917-200-3004",
         "buyer@wellnessmart.ph", "Davao City", "VIP"),
    ]
    for name, contact, phone, email, addr, channel in data:
        db.insert("customers", {
            "name": name, "contact_person": contact, "phone": phone,
            "email": email, "address": addr, "channel": channel, "notes": "",
            "created_at": services.now_iso(),
        })


def _seed_materials(suppliers):
    # Usual supplier: as chosen in seed_suppliers.USUAL, else the
    # lowest-numbered supplier linked to the item, else none.
    linked = {}
    for no, names in sorted(seed_suppliers.ITEM_LINKS.items(),
                            key=lambda kv: int(kv[0])):
        for name in names:
            linked.setdefault(name, no)

    def usual(name):
        no = seed_suppliers.USUAL.get(name) or linked.get(name)
        return suppliers[no]["id"] if no else None

    now = services.now_iso()
    rows = []
    for category, sub, name, unit, mode, stock, reorder, cost in cat.MATERIALS:
        supplier_id = usual(name)
        rows.append({
            "name": name, "category": category, "subcategory": sub,
            "unit": unit, "track_mode": mode, "stock_qty": stock,
            "reorder_level": reorder, "supplier_id": supplier_id,
            "unit_cost": cost, "expiry_date": "",
            "storage_location": {"raw": "Storage Area",
                                 "packaging": "Packing Area",
                                 "cleaning": "Utility Room",
                                 "office": "Office"}[category],
            "created_at": now,
        })
    rows += upgrades.byproduct_rows()
    return {m["name"]: m for m in db.insert_many("raw_materials", rows)}


def _seed_products():
    now = services.now_iso()
    rows, order = [], 0
    for group, family, sizes in cat.PRODUCTS:
        for variant, unit, sku, price in sizes:
            order += 1
            recipe = cat.RECIPES.get(sku) or {}
            size_qty, size_unit = upgrades.product_size(sku, variant)
            rows.append({
                "name": ("%s %s" % (family, variant)).strip(),
                "sku": sku, "product_group": group, "family": family,
                "variant": variant, "unit": unit, "stock_qty": 0.0,
                "reorder_level": 0, "price": price,
                "location": "Finished Products Area", "category": "finished",
                "sort_order": order, "created_at": now,
                "active": sku not in cat.ARCHIVED_SKUS,
                "size_qty": size_qty, "size_unit": size_unit,
                "recipe_yield": recipe.get("yield"),
                "recipe_note": recipe.get("note", ""),
            })
    products = {p["name"]: p for p in db.insert_many("products", rows)}
    # Opening stock for the lines the demo history and packing use.
    opening = {
        "Pure Honey 250 mL": (60, 24), "Pure Honey 500 mL": (36, 12),
        "Pure Honey 1 Liter": (24, 10),
        "Honey Lemon Ginger Concentrate 300 mL": (96, 40),
        "Honey Calamansi Concentrate 300 mL": (40, 20),
        "Honey Infused Turmeric Ginger 200 mL": (48, 20),
        "Honey Infused Ginger 200 mL": (52, 20),
        "Pure Tableya 200 g": (45, 20), "Cacao Nibs 100 g": (38, 15),
        "Robusta Coffee 125 g": (40, 15), "Moringa Powder 100 g": (25, 10),
        "Banana Chips 100 g": (30, 12),
    }
    for name, (stock, reorder) in opening.items():
        products[name] = db.update("products", products[name]["id"],
                                   {"stock_qty": float(stock),
                                    "reorder_level": reorder})
    return products


def _seed_assets():
    now = services.now_iso()
    db.insert_many("assets", [{
        "item_no": item_no, "name": name, "category": category,
        "cost_per_item": None, "quantity": float(qty), "unit": unit,
        "qty_out": 0.0, "condition": condition, "years_in_use": None,
        "remarks": remarks, "serial_number": "", "model": "",
        "manufacturer": "", "date_of_purchase": "", "location": "Production Area",
        "contact_details": "", "active": True, "created_at": now,
    } for item_no, name, category, qty, unit, condition, remarks in cat.ASSETS])


def _seed_bom(materials, products):
    """The client's measured recipes (seed_catalog.RECIPES).  Archived
    products keep the recipe they had, for the cost of what was sold."""
    ids = {name.lower(): m["id"] for name, m in materials.items()}
    lines = []
    for product in products.values():
        recipe = cat.RECIPES.get(product["sku"])
        if recipe:
            rows, missing = upgrades.recipe_lines(product["id"], recipe, ids)
            if missing:
                raise ValueError("seed_catalog: no material named %s" % ", ".join(missing))
            lines += rows
        else:
            lines += [{"product_id": product["id"], "material_id": ids[name.lower()],
                       "qty_per_unit": qty, "batch_qty": None, "batch_unit": "",
                       "ask": False, "notes": ""}
                      for name, qty in upgrades.OLD_RECIPES.get(product["sku"], {}).items()]
    db.insert_many("bill_of_materials", services.store_line_figures(lines))


def _txn_dict(item_type, item_id, change, txn_type, ts, user_id):
    return {
        "item_type": item_type, "item_id": int(item_id),
        "change_qty": float(change), "txn_type": txn_type,
        "reference_id": TAG, "user_id": user_id, "timestamp": ts,
    }


# Products that get backdated demand / production history.
HISTORY_PRODUCTS = [
    "Pure Honey 250 mL", "Pure Honey 1 Liter",
    "Honey Lemon Ginger Concentrate 300 mL",
    "Honey Infused Turmeric Ginger 200 mL", "Honey Infused Ginger 200 mL",
    "Pure Tableya 200 g", "Robusta Coffee 125 g", "Cacao Nibs 100 g",
]
# What a box of lemon held in the demo history, before the first delivery
# that receiving counted.
HISTORY_PACK = {"Lemon": 120}


def _seed_history(users, materials, products):
    rng = random.Random(42)
    monday0 = _this_monday()
    packing_uid = users["sales_marketing_admin"]["id"]     # stock release requests
    prod_uid = users["production_head"]["id"]

    prod_list = [products[name] for name in HISTORY_PRODUCTS]
    facts = services.RecipeFacts()
    for name, qty in HISTORY_PACK.items():
        facts.set_pack(materials[name]["id"], {
            "qty": qty, "unit": materials[name]["unit"], "ref": TAG})
    # What the demo buys: not the powders made here, nor what has no price yet.
    raw = [m for m in materials.values()
           if m.get("category") == "raw" and services.material_unit_cost(m)]
    statuses = ["Fulfilled", "Fulfilled", "Approved", "Fulfilled",
                "Pending Approval", "Rejected"]

    sales_reqs, prod_orders, txns = [], [], []

    for w in range(WEEKS):                       # oldest -> newest
        week_start = monday0 - timedelta(weeks=(WEEKS - 1 - w))
        for idx, product in enumerate(prod_list):
            pid = product["id"]
            base = 6 + (idx % 5) * 3
            qty = max(1, round(base + w * 1.2 + rng.uniform(-2, 3)))
            status = statuses[(w + pid) % len(statuses)]
            created = week_start + timedelta(days=rng.randint(0, 4),
                                             hours=rng.randint(0, 8))
            sales_reqs.append({
                "product_id": pid, "product_name": product["name"],
                "product_unit": product["unit"], "qty": qty,
                "channel": rng.choice(services.PACKING_CHANNELS),
                "requestor_id": packing_uid,
                "requestor_name": users["sales_marketing_admin"]["name"],
                "status": status, "remarks": TAG, "created_at": _iso(created),
            })
            if status == "Fulfilled":
                txns.append(_txn_dict("product", pid, -qty, "sold",
                                      _iso(created), packing_uid))

            produced = qty + rng.randint(2, 8)
            run_ts = _iso(week_start + timedelta(days=rng.randint(0, 2)))
            prod_orders.append({
                "product_id": pid, "product_name": product["name"],
                "qty": produced, "batch_no": "BR-%d%02d" % (pid, w),
                "status": "Completed", "output_qty": produced,
                "rejected_qty": 0, "damaged_qty": 0, "notes": "",
                "materials_used": [], "user_id": prod_uid, "timestamp": run_ts,
            })
            txns.append(_txn_dict("product", pid, produced, "produced",
                                  run_ts, prod_uid))
            for r in services.requirements_for(pid, produced, facts):
                txns.append(_txn_dict("material", r["material_id"],
                                      -round(r["required"], 3), "consumed",
                                      run_ts, prod_uid))

        if w % 2 == 0:
            mat = rng.choice(raw)
            recv_ts = _iso(week_start + timedelta(days=rng.randint(0, 3)))
            txns.append(_txn_dict("material", mat["id"], rng.randint(20, 80),
                                  "received", recv_ts, prod_uid))

    db.insert_many("sales_requests", sales_reqs)
    db.insert_many("production_orders", prod_orders)
    db.insert_many("inventory_transactions", txns)


def _seed_receiving(users, suppliers, materials):
    """Deliveries already inspected, and some still waiting on the floor.
    Each comes from the spreadsheet supplier that supplies it."""
    uid = users["receiving_head"]["id"]
    qa = users["production_head"]["id"]
    ginger_turmeric = suppliers["5"]["id"]     # CHONA DANLOG
    lemon = suppliers["3"]["id"]               # GROWER'S CHOICE INC.
    calamansi = suppliers["4"]["id"]           # Dexter Reblinca
    jars = suppliers["13"]["id"]               # Tengjia International
    m = materials

    def lines(*rows):
        return [{"material_id": m[name]["id"], "qty_per_box": per,
                 "boxes": count, "lot_no": lot, "expiry_date": exp,
                 "packaging_condition": cond, "temperature_c": temp}
                for name, per, count, lot, exp, cond, temp in rows]

    # Delivery 1 — produce, inspected, with some loss.
    outcome = {"Ginger": (11.0, 0.4, 0.6, "Undersized roots", "Soft and bruised"),
               "Lemon": (110.0, 6.0, 4.0, "Overripe", "Split skins in transit"),
               "Turmeric": (8.0, 0.0, 0.0, "", "")}
    _, boxes, _ = services.receive_delivery(
        uid, ginger_turmeric, _days_ago(6), lines(
            ("Ginger", 12.0, 3, "GIN-1006", "", "Good / intact", 27.0),
            ("Turmeric", 8.0, 1, "TUR-1006", "", "Good / intact", 27.0)),
        po_no="PO-1043", delivery_ref="DR-88412",
        remarks="Weekly ginger and turmeric delivery.")
    _, lemon_boxes, _ = services.receive_delivery(
        uid, lemon, _days_ago(6), lines(
            ("Lemon", 120.0, 2, "LEM-1006", "", "Slightly dented / torn", 27.0)),
        delivery_ref="DR-88413", remarks="Weekly lemon delivery.")
    for box in boxes + lemon_boxes:
        good, unusable, damaged, ureason, dreason = outcome[box["material_name"]]
        services.inspect_receiving_box(
            box["id"], qa, good, unusable, damaged, ureason, dreason,
            cleaned=True, visual_inspection="Pass", coa_check="Not required",
            sampling_test="Not required", acceptance="Accepted",
            verified_by_name=users["admin"]["name"],
            visual_description="Free from molds, insects, decay and rotten")

    # Delivery 2 — bottles, one carton held for a missing document.
    batch2, boxes2, _ = services.receive_delivery(
        uid, jars, _days_ago(3), lines(
            ("Square Bottle 300 mL", 200.0, 2, "SB300-2210", "", "Good / intact", None),
            ("Hexagonal Jar 250 mL", 150.0, 1, "HX250-2210", "", "Good / intact", None)),
        delivery_ref="DR-55120", remarks="Bottles for the next HLGC run.")
    for i, box in enumerate(boxes2):
        if i == 2:
            services.inspect_receiving_box(
                box["id"], qa, 146.0, 0, 4.0, "", "Cracked rims",
                cleaned=False, visual_inspection="Pass", coa_check="Incomplete",
                sampling_test="Not required", acceptance="Hold",
                nonconformity="Food-grade certificate not included",
                action_taken="Asked supplier to e-mail the certificate")
        else:
            services.inspect_receiving_box(
                box["id"], qa, 200.0, 0, 0, cleaned=False,
                visual_inspection="Pass", coa_check="Complete",
                sampling_test="Not required", acceptance="Accepted",
                visual_description="Clean, no cracks or chips")

    # Delivery 3 — arrived this morning, boxes waiting for inspection.
    services.receive_delivery(
        uid, ginger_turmeric, services.today_iso(), lines(
            ("Ginger", 15.0, 2, "GIN-1016", "", "Good / intact", 26.5)),
        po_no="PO-1051", delivery_ref="DR-88630",
        remarks="Arrived this morning.")
    services.receive_delivery(
        uid, calamansi, services.today_iso(), lines(
            ("Calamansi", 10.0, 1, "CAL-1016", "", "Good / intact", 26.5)),
        delivery_ref="DR-88631", remarks="Arrived this morning.")
    services.receive_delivery(
        uid, lemon, services.today_iso(), lines(
            ("Lemon", 150.0, 2, "LEM-1016", "", "Good / intact", 26.5)),
        delivery_ref="DR-88632", remarks="Arrived this morning.")


def _seed_honey(users, suppliers, materials):
    """Containers across all three QC states, including failures."""
    recv = users["receiving_head"]["id"]
    qa = users["production_head"]["id"]
    apiary = suppliers["1"]["id"]            # VIGILIO ESCLITO (honey)
    honey_material = materials["Raw Honey"]["id"]

    # Demo origins, one per container below.
    origins = [("Bukidnon", "Coffee blossom"), ("Quezon", "Coconut"), ("Bukidnon", "Coffee blossom"),
               ("Bulacan", "Mixed / unknown"), ("Quezon", "Coconut")]

    # (net kg, result, moisture, appearance, note, [(product, kg), ...])
    checked = [
        (28.5, "Pass", 17.4, "Clear", "Within spec.",
         [("Pure Honey", 28.5)]),
        (31.0, "Pass", 18.9, "Clear", "Within spec.", [("Pure Honey", 12.0)]),
        (26.2, "Pass", 19.6, "Crystallized",
         "Crystallized but within moisture spec — warmed before bottling.", []),
        (24.8, "Failed", 22.7, "Fermented / off-smell",
         "Above the 20% moisture limit and showing fermentation.",
         [("Honey Calamansi Concentrate", 14.8), ("Honey Lemon Ginger Concentrate", 10.0)]),
        (29.4, "Failed", 21.2, "With sediment",
         "Sediment and high moisture — diverted to infused products.",
         [("Honey Infused Ginger", 9.0)]),
    ]
    for (net, result, moisture, appearance, note, uses), (place, tree) in zip(checked, origins):
        created, _ = services.log_honey_containers(
            1, net, recv, supplier_id=apiary, source="Supplier delivery",
            harvest_date=_days_ago(21), received_date=_days_ago(10),
            harvest_location=place, tree_type=tree, material_id=honey_material)
        container = created[0]
        services.record_honey_qc(container["id"], result, moisture, appearance,
                                 notes=note, user_id=qa)
        for product, kg in uses:
            services.allocate_honey_container(container["id"], product, kg,
                                              user_id=qa)

    # Three containers still waiting for the moisture check.
    services.log_honey_containers(
        3, 27.5, recv, source="Own harvest", harvest_date=_days_ago(4),
        received_date=_days_ago(1), material_id=honey_material)


def _done(result):
    """The record of a seeding step, which must not be refused."""
    record, err = result
    if err:
        raise ValueError("seed: %s" % err)
    return record


def _seed_packing(users, products, materials):
    """Teams, what they asked Production for (released, partly released and
    still waiting), and runs: disbursed, with the courier, and waiting."""
    packing.default_teams()
    users = {name: db.get("users", u["id"]) for name, u in users.items()}
    head, prod = users["packing_head"], users["production_head"]
    joy, mark = users["packer1"], users["packer2"]
    p = {name: prod_["id"] for name, prod_ in products.items()}
    m = {name: mat["id"] for name, mat in materials.items()}
    hlgc = p["Honey Lemon Ginger Concentrate 300 mL"]
    nibs = p["Cacao Nibs 100 g"]
    ph = p["Pure Honey 250 mL"]
    hitg = p["Honey Infused Turmeric Ginger 200 mL"]
    hig = p["Honey Infused Ginger 200 mL"]
    tab = p["Pure Tableya 200 g"]
    box, tape, wrap = m["Small Box"], m["Packaging Tape"], m["Bubble Wrap"]

    # channel, who asks, requested / needed (days ago), order references,
    # products (ordered, asked for, reason), materials, what is released
    # (None: all of it; {}: nothing yet; else {line: quantity}), remark
    asked = {}
    for channel, who, on, needed, refs, wanted, extras, given, remark in [
        ("Shopee", joy, 3, 1, "SHP-2610107KMYDDCQ and the morning batch",
         [(hlgc, 12, 14, "Extra for damage while packing"), (ph, 10, 10, ""), (hig, 2, 2, "")],
         [(box, 20), (tape, 2)], None, ""),
        ("Lazada", head, 3, 2, "LZD-1119715849296256",
         [(nibs, 8, 8, ""), (hitg, 4, 6, "Extra for damage while packing")], [], None, ""),
        ("VIP", head, 2, 1, "Metro Grocers, monthly order",
         [(ph, 10, 10, ""), (hlgc, 10, 10, "")], [], None, ""),
        ("TikTok", mark, 2, 1, "TTS-7694272255744952065 and 4 more",
         [(hlgc, 9, 9, ""), (hig, 5, 5, ""), (ph, 8, 8, "")], [(box, 10)],
         {1: 9, 2: 5, 3: 3, 4: 10}, "Honey 250 mL: the rest comes with the next batch."),
        ("Walk-in", head, 0, 0, "Store counter", [(tab, 3, 3, "")], [], None, ""),
        ("Lazada", head, 0, -2, "LZD orders of today, 6 parcels",
         [(nibs, 6, 6, ""), (tab, 4, 4, "")], [(wrap, 1), (tape, 1)], {}, ""),
    ]:
        lines = ([{"item_type": "product", "item_id": i, "ordered_qty": o, "requested_qty": q,
                   "reason": why} for i, o, q, why in wanted]
                 + [{"item_type": "material", "item_id": i, "requested_qty": q} for i, q in extras])
        req = _done(packing.create_request(who, channel, lines, _days_ago(needed), refs,
                                           on_date=_days_ago(on)))
        if given is None:
            given = {l["id"]: l["requested_qty"] for l in req["items"]}
        if given:
            _done(packing.release(req["id"], given, prod, note=remark))
        asked.setdefault(channel, req["id"])

    # channel, date, ref, packer, helpers, lines, materials, outcome,
    # courier, tracking, received by
    plan = [
        ("Shopee", _days_ago(2), "SHP-2610107KMYDDCQ", joy, [],
         [(hlgc, 12, 0), (ph, 6, 0)], [(box, 6), (tape, 1)], "courier", "SPX Express (Shopee)",
         "PH269036210686A", "SPX rider — Ben"),
        ("Lazada", _days_ago(2), "LZD-1119715849296256", head, [],
         [(nibs, 8, 0), (hitg, 4, 1)], [], "courier", "J&T Express",
         "820165158961", "J&T rider — Al"),
        ("VIP", _days_ago(1), "VIP-Metro Grocers", head, [],
         [(ph, 10, 0), (hlgc, 10, 0)], [], "disbursed", "", "",
         "Liza Tan (Metro Grocers)"),
        ("TikTok", _days_ago(1), "TTS-7694272255744952065", mark, [],
         [(hlgc, 9, 0), (hig, 5, 0)], [(box, 5)], "packed", "", "", ""),
        ("Walk-in", services.today_iso(), "WI-0032", head, [],
         [(tab, 3, 0)], [], "disbursed", "", "", "Walk-in buyer"),
        ("Shopee", services.today_iso(), "SHP-batch-AM", head, [joy],
         [(ph, 4, 0), (hig, 2, 0)], [(box, 3)], "packed", "", "", ""),
    ]
    for (channel, when, ref, packer, helpers, lines, used, outcome, courier, tracking,
         who) in plan:
        run = _done(packing.pack_now(
            channel, packer["id"],
            [{"product_id": pid, "qty": qty, "damaged_qty": dmg,
              "notes": "Cracked lid" if dmg else ""} for pid, qty, dmg in lines],
            packer["id"], pack_date=when, order_ref=ref, assistants=[h["id"] for h in helpers],
            materials=[{"material_id": i, "qty": q} for i, q in used],
            packing_request_id=asked[channel]))
        if outcome == "courier":
            _done(services.dispatch_packing_run(
                run["id"], services.DISPATCH_COURIER, who, user_id=packer["id"],
                courier=courier, tracking_no=tracking, parcel_count=len(lines)))
        elif outcome == "disbursed":
            _done(services.dispatch_packing_run(
                run["id"], services.DISPATCH_DISBURSED, who, user_id=packer["id"],
                parcel_count=1))


def _seed_live_docs(users, products, materials):
    """Pending approvals and customer orders so no screen starts empty."""
    services.create_production_request(
        requestor_id=users["production_head"]["id"],
        product_id=products["Honey Lemon Ginger Concentrate 300 mL"]["id"],
        qty=120,
        item_lines=[
            {"material_id": materials["Lemon"]["id"], "requested_qty": 360,
             "note": "By piece — three boxes of about 120"},
            {"material_id": materials["Ginger"]["id"], "requested_qty": 10,
             "note": "By weight"},
            {"material_id": materials["Raw Honey"]["id"], "requested_qty": 27,
             "note": "Pass-grade honey only"},
        ],
        reason="Out of stock",
        remarks="Lemon and ginger ran out mid-batch; next HLGC run is Monday.",
        needed_by=_days_ago(-4), urgency="Urgent")

    pur.create_purchase_request(
        users["assets_head"], "Assets & Maintenance",
        "Cleaning supplies below reorder level", _days_ago(-7),
        [{"description": "Dishwashing Liquid 3.78 L", "purpose_use": "Washing area",
          "qty": 4, "unit": "gal", "est_unit_cost": 385,
          "preferred_supplier_id": db.query("suppliers", ref_no="51")[0]["id"],
          "budget_category": "Production supplies"}],
        notes="For the washing area — two gallons left.")

    services.create_sales_request(
        requestor_id=users["sales_marketing_admin"]["id"],
        product_id=products["Pure Honey 250 mL"]["id"], qty=12,
        remarks="Reserve stock for the Sunrise Cafe walk-in pickup.")

    customers = db.read("customers")
    if not customers:
        return
    hlgc = products["Honey Lemon Ginger Concentrate 300 mL"]["id"]
    ph = products["Pure Honey 250 mL"]["id"]
    packing_uid = users["customer_service_admin"]["id"]     # orders & deliveries

    order1, _ = services.create_sales_order(
        customers[0]["id"],
        [{"product_id": hlgc, "qty": 12, "unit_price": 487},
         {"product_id": ph, "qty": 6, "unit_price": 399}],
        discount=200, remarks="Standard monthly VIP order",
        user_id=packing_uid)
    if order1:
        services.confirm_sales_order(order1["id"], user_id=packing_uid)
        services.record_payment(order1["id"], order1["total"],
                                method="Bank transfer", reference="TRX-0001",
                                user_id=packing_uid)
        delivery, _ = services.create_delivery(
            order1["id"], scheduled_date=_days_ago(1), driver="Rey (Truck 1)",
            address=customers[0]["address"], user_id=packing_uid)
        if delivery:
            services.update_delivery(delivery["id"], status="Delivered",
                                     confirmed=True)

    services.create_sales_order(
        customers[1]["id"],
        [{"product_id": hlgc, "qty": 10, "unit_price": 487}],
        discount=0, remarks="Awaiting confirmation", user_id=packing_uid)


def _seed_platform_sales(users):
    """Import the sample marketplace exports, so Module 5 has data on day one."""
    import platform_service as ps
    ps.seed_builtin_templates()
    uid = users["sales_marketing_admin"]["id"]
    templates = {t["platform"]: t for t in ps.all_templates()}
    for filename in ps.folder_files():
        name = filename["name"].lower()
        platform = next((p for p in ("Shopee", "Lazada", "TikTok")
                         if p.lower() in name), None)
        if not platform or platform not in templates:
            continue
        path = ps.safe_upload_path(filename["name"])
        if path and os.path.isfile(path):
            ps.import_file(path, templates[platform]["id"], uid,
                           filename=filename["name"])


def _seed_module_demos(users):
    """Example records for the modules that keep their logic in their own
    service file (assets & supplies, production records, facility records)."""
    for name in ("assets_service", "production_service", "facility_service"):
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise
            continue
        if hasattr(module, "seed_demo"):
            module.seed_demo(users)
