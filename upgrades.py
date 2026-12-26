"""One-time changes to a data folder made by an earlier version.

``run()`` is called when the app starts, after seeding.  Each step in STEPS
has a number; the ``data_version`` setting remembers the last one done, so a
step runs once per data folder.  A fresh install is seeded in its final state
and marked current (``mark_current``).

Before anything is changed the whole folder is copied once, to
``<data folder>-backup-before-upgrade-<version>`` (with the date and time added
when a copy of that name is there from another time).  The folder remembers
its copy (``upgrade_backup``), so an upgrade that stopped half way goes on
with the copy it made.  Without a copy nothing is upgraded.

Writing a step: records are found by a lasting key (SKU, name), never by a
fixed id, and the step must be safe to run again after a stop half way.
"""
import os
import shutil
import sys
import traceback
from datetime import datetime

import db
import packing_service
import prices_service
import seed_catalog as cat
import services
import settings_service as settings


def _say(text):
    print("upgrades: %s" % text, file=sys.stderr)


# --- Step 1: products and recipes, corrected to the client's file ------------
# The demo recipes this system shipped with (sku -> material -> quantity per
# piece).  A frozen copy: it decides whether a recipe was ever edited, so it
# must never follow later changes to the seed.
OLD_RECIPES = {
    "PH-250": {"Raw Honey": 0.35, "Hexagonal Jar 250 mL": 1, "63 mm Seal (250 mL)": 1},
    "PH-500": {"Raw Honey": 0.7, "Hexagonal Jar 500 mL": 1, "70 mm Seal (500 mL)": 1},
    "PH-1L": {"Raw Honey": 1.4, "Round Bottle 1 Liter": 1},
    "RFH-250": {"Raw Honey": 0.3, "Honey Comb": 0.05, "Hexagonal Jar 250 mL": 1},
    "HLGC-300": {"Raw Honey": 0.18, "Lemon": 3, "Ginger": 0.08, "Square Bottle 300 mL": 1},
    "HCC-300": {"Raw Honey": 0.18, "Calamansi": 0.1, "Square Bottle 300 mL": 1},
    "HITG-300": {"Raw Honey": 0.2, "Turmeric": 0.05, "Ginger": 0.05,
                 "Square Bottle 300 mL": 1},
    "HIG-300": {"Raw Honey": 0.2, "Ginger": 0.09, "Square Bottle 300 mL": 1},
    "TAB-200": {"Cacao Beans": 0.25, "Cookie Pouch 5.5x8.5 cm": 1},
    "CP-100": {"Cacao Beans": 0.15, "Cacao Powder Pouch (black) 15x22 cm": 1},
    "RC-125": {"Robusta Coffee": 0.15, "Matte Kraft Pouch (brown) 17x24 cm": 1},
    "MP-100": {"Moringa": 0.6, "Matte Kraft Pouch (white) 13x21 cm": 1},
    "BC-100": {"Banana Chips": 0.1, "Banana Chips Jar 440 mL": 1},
}
# Products added by this step; the others are only changed where they exist.
_NEW_SKUS = ("HITG-200", "HIG-200", "TP-80")
# sku -> the name and family it had, renamed only while they are unchanged.
_OLD_NAMES = {"OTH-CALP": "Calamansi Powder", "OTH-LEMP": "Lemon Powder",
              "OTH-GINP": "Ginger Powder"}


def _key(text):
    return (text or "").strip().lower()


def _catalog_products():
    """sku -> the product row as the current catalog describes it."""
    return {sku: {"name": ("%s %s" % (family, variant)).strip(), "sku": sku,
                  "product_group": group, "family": family, "variant": variant,
                  "unit": unit, "price": price}
            for group, family, sizes in cat.PRODUCTS
            for variant, unit, sku, price in sizes}


def recipe_lines(product_id, recipe, material_ids):
    """seed_catalog.RECIPES entry -> bill_of_materials rows without ids.
    ``material_ids`` maps a lower-case material name to its id.  Returns
    (rows, [materials that aren't on the list])."""
    rows, missing = [], []
    for name, amount, unit in recipe["ingredients"]:
        rows.append((name, {"qty_per_unit": None, "batch_qty": amount,
                            "batch_unit": unit, "ask": amount is None}))
    for name in recipe["packaging"]:
        rows.append((name, {"qty_per_unit": 1, "batch_qty": None,
                            "batch_unit": "", "ask": False}))
    out = []
    for name, fields in rows:
        if _key(name) not in material_ids:
            missing.append(name)
            continue
        out.append(dict(product_id=product_id, material_id=material_ids[_key(name)],
                        notes="", **fields))
    return out, missing


def product_size(sku, variant, name=""):
    """(number, "mL" / "g") for products.size_qty + size_unit."""
    if sku == "PH-CTR":
        return 20000.0, "mL"            # a container of honey is 20 L
    size = services.parse_size(variant)
    return size if size[0] is not None else services.parse_size(name)


def new_material_rows():
    """The materials the client's recipes need that weren't on the list."""
    now = services.now_iso()
    base = {"category": "raw", "unit": "kg", "track_mode": "weight", "stock_qty": 0.0,
            "reorder_level": 0, "supplier_id": None, "unit_cost": 0.0, "expiry_date": "",
            "created_at": now}
    return [dict(base, name="Cornmeal", subcategory="Raw materials",
                 storage_location="Storage Area")] + byproduct_rows()


def byproduct_rows():
    now = services.now_iso()
    return [{"name": name, "category": "raw", "subcategory": "By-products", "unit": "kg",
             "track_mode": "weight", "stock_qty": 0.0, "reorder_level": 0,
             "supplier_id": None, "unit_cost": 0.0, "expiry_date": "",
             "storage_location": "Production Area", "created_at": now,
             "internal": True} for name in cat.BYPRODUCTS]


def _materials_step():
    have = {_key(m.get("name")) for m in db.read("raw_materials")}
    db.insert_many("raw_materials", [m for m in new_material_rows()
                                     if _key(m["name"]) not in have])


def _same_as_demo(sku, lines, material_ids):
    old = OLD_RECIPES.get(sku)
    if not old:
        return False
    want = {material_ids.get(_key(name)): qty for name, qty in old.items()}
    have = {l.get("material_id"): services._to_float(l.get("qty_per_unit"), None) for l in lines}
    return (len(lines) == len(want) == len(have) and set(have) == set(want)
            and all(l.get("batch_qty") in (None, "") and not l.get("ask") for l in lines)
            and all(have[m] is not None and abs(have[m] - want[m]) < 1e-6 for m in want))


def _step_products_and_recipes():
    """Archive what isn't in the client's file, add the sizes that are, and
    replace each demo recipe with the measured one — unless it was edited."""
    log = []
    _materials_step()
    material_ids = {}
    for m in db.read("raw_materials"):
        material_ids.setdefault(_key(m.get("name")), m["id"])

    catalog = _catalog_products()
    products = db.read("products")
    by_sku, names = {}, {}
    for p in products:
        by_sku.setdefault((p.get("sku") or "").strip().upper(), p)
        names.setdefault(_key(p.get("name")), p)

    # Products, all in memory and written once.
    next_id = db.next_id("products")
    added = []
    for sku in _NEW_SKUS:
        want = catalog[sku]
        if sku in by_sku:
            continue
        if _key(want["name"]) in names:         # added by hand, with another SKU
            by_sku[sku] = names[_key(want["name"])]
            continue
        family = [p for p in products if p.get("family") == want["family"]]
        row = dict(want, id=next_id, stock_qty=0.0, reorder_level=0,
                   location="Finished Products Area", category="finished",
                   sort_order=min([int(p.get("sort_order") or 9999) for p in family] or [9999]),
                   created_at=services.now_iso())
        next_id += 1
        products.append(row)
        by_sku[sku] = row
        added.append(row["name"])

    archived = []
    sku_of = {p["id"]: sku for sku, p in by_sku.items() if sku}
    for p in products:
        sku = sku_of.get(p["id"], "")
        if sku in _OLD_NAMES and p.get("name") == _OLD_NAMES[sku]:
            want = catalog[sku]
            p.update(name=want["name"], family=want["family"], variant=want["variant"])
        if p.get("active") is None:
            p["active"] = sku not in cat.ARCHIVED_SKUS
            if not p["active"]:
                archived.append(p.get("name"))
        if p.get("size_qty") is None:
            p["size_qty"], p["size_unit"] = product_size(sku, p.get("variant"),
                                                         p.get("name"))

    # Recipes: decided and built in memory, then written once.
    lines = db.read("bill_of_materials")
    per_product = {}
    for l in lines:
        per_product.setdefault(l.get("product_id"), []).append(l)
    next_line = db.next_id("bill_of_materials")
    dropped, fresh, changed = set(), [], []
    for sku, recipe in cat.RECIPES.items():
        product = by_sku.get(sku)
        if not product:
            log.append("%s is not in the product list: its recipe was not added." % sku)
            continue
        current = per_product.get(product["id"], [])
        rows, missing = recipe_lines(product["id"], recipe, material_ids)
        if current and _already_new(current, rows):
            continue                            # done before a stop half way
        if current and not _same_as_demo(sku, current, material_ids):
            log.append("%s: the recipe was edited here, so it was kept as it is."
                       % product.get("name"))
            continue
        if missing:
            log.append("%s: recipe not changed, not on the materials list: %s."
                       % (product.get("name"), ", ".join(missing)))
            continue
        product["recipe_yield"] = recipe["yield"]
        product["recipe_note"] = recipe["note"]
        dropped.add(product["id"])
        for row in rows:
            row["id"] = next_line
            next_line += 1
            fresh.append(row)
        changed.append(product.get("name"))

    # The products first: recipe lines are read together with recipe_yield.
    db.write("products", products)
    services.store_line_figures(fresh)
    db.write("bill_of_materials",
             [l for l in lines if l.get("product_id") not in dropped] + fresh)

    if archived or added or changed:
        log.insert(0, "Products and recipes now follow the client's recipe file: "
                      "%d archived (no longer made), %d added, %d recipes set."
                   % (len(archived), len(added), len(changed)))
        services.notify_admins("%s%s" % (log[0], (" " + " ".join(log[1:])) if log[1:] else ""),
                               link="/catalog/")
    return log


def _already_new(current, rows):
    def shape(line):
        batch = line.get("batch_qty")
        return (line.get("material_id"), bool(line.get("ask")), line.get("batch_unit") or "",
                round(batch, 6) if batch not in (None, "") else None)
    return sorted(map(repr, map(shape, current))) == sorted(map(repr, map(shape, rows)))


# --- Step 2: the price of each material is kept over time -----------------------
def _step_material_prices():
    opening, from_pos = prices_service.begin()
    return ["Prices: %d materials start their price history%s." % (
        opening, "; %d purchase order lines received before are in it, and change no cost" % from_pos
        if from_pos else "")]


# --- Step 3: packing teams, one per platform ------------------------------------
def _step_packing_teams():
    """Runs already made keep no team: they finish, and are cancelled, against
    finished goods as before (packing_service.mark_packed)."""
    packing_service.default_teams()
    line = ("Packing: there are %d teams, one per platform. Packers record and help only "
            "within their own team." % len(packing_service.teams()))
    # Told once, also when the step is run again after a stop half way.
    link = "/packing-teams/"
    if not any(n.get("link") == link for n in db.read("notifications")):
        services.notify_team({"packing_head"}, line + " Put every packer in a team.", link=link)
    return [line]


# --- Step 4: orders paid in full that still say Partial -------------------------
def _step_paid_orders():
    """Payments in centavos could add up to a hair below the total."""
    fixed = [o for o in db.read("sales_orders") if services._to_float(o.get("total")) > 0
             and o.get("payment_status") != "Paid" and services.order_balance(o) <= 0.005]
    for order in fixed:
        db.update("sales_orders", order["id"], {"payment_status": "Paid"})
    return ["Orders: %d paid in full said Partial, and say Paid now." % len(fixed)] if fixed else []


# --- Step 5: orders in several deliveries ----------------------------------------
def _step_open_orders():
    """What each delivery brought and where returned pieces were is written down
    now.  An order that waits for nothing any more is Delivered."""
    before = [o for o in db.read("sales_orders") if o.get("status") == "Confirmed"]
    for order in before:
        packing_service.settle_old_order(order)
    done = [o for o in before if db.get("sales_orders", o["id"]).get("status") == "Delivered"]
    return ["Orders: %d with nothing left to pack or deliver are Delivered now." % len(done)] if done else []


# --- Running them ------------------------------------------------------------
# (version, what it does, function returning a list of log lines)
STEPS = [
    (1, "products and recipes corrected to the client's file", _step_products_and_recipes),
    (2, "a price history for every material", _step_material_prices),
    (3, "a packing team for every platform", _step_packing_teams),
    (4, "orders paid in full say Paid", _step_paid_orders),
    (5, "what each delivery of an open order brought", _step_open_orders),
]
LATEST = STEPS[-1][0]


def backup_path():
    """The copy this data folder remembers making, else the usual name."""
    base = "%s-backup-before-upgrade-%d" % (os.path.normpath(db.DATA_DIR), LATEST)
    name = settings.get(settings.UPGRADE_BACKUP) or ""
    if name.startswith(os.path.basename(base)):
        return os.path.join(os.path.dirname(base), name)
    return base


def _backup():
    """Copy the data folder once.  True when a complete copy is there."""
    target = backup_path()
    if os.path.isdir(target):
        if settings.get(settings.UPGRADE_BACKUP) == os.path.basename(target):
            return True             # made before this upgrade stopped half way
        # A copy from another time (an older folder was put back since): it is
        # not this data, so it is kept and a new one is made beside it.
        base, n = "%s-%s" % (target, datetime.now().strftime("%Y%m%d-%H%M%S")), 1
        target = base
        while os.path.exists(target):
            n += 1
            target = "%s-%d" % (base, n)
    partial = target + ".partial"
    try:
        if os.path.isdir(partial):
            shutil.rmtree(partial)
        shutil.copytree(db.DATA_DIR, partial)
        os.rename(partial, target)
        settings.put(settings.UPGRADE_BACKUP, os.path.basename(target))
    except (OSError, shutil.Error) as exc:
        _say("could not back up the data folder (%s) — nothing was upgraded." % exc)
        return False
    return True


def mark_current():
    """A fresh install already is in the final state."""
    settings.put(settings.DATA_VERSION, LATEST)


def run():
    """Bring this data folder up to date.  Returns the versions applied."""
    done = int(services._to_float(settings.get(settings.DATA_VERSION)))
    pending = [step for step in STEPS if step[0] > done]
    if not pending or not db.read("users"):
        return []
    if not _backup():
        return []
    applied = []
    for version, title, step in pending:
        try:
            with db._lock:
                log = step() or []
                settings.put(settings.UPGRADE_LOG,
                             list(settings.get(settings.UPGRADE_LOG) or []) + log)
                settings.put(settings.DATA_VERSION, version)
        except Exception:       # the app still opens on the old records
            traceback.print_exc()
            _say("step %d (%s) failed; it is tried again at the next start. The data "
                 "as it was: %s" % (version, title, backup_path()))
            break
        applied.append(version)
        for line in log:
            _say(line)
    return applied
