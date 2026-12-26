"""Domain / business logic for the IMS.

Feature blueprints stay thin: they parse the request, call a helper here, then
flash + render.  ALL inventory math and stock side-effects live in this module
so they are implemented exactly once.

Stock is stored as ``stock_qty`` on the raw_materials / products record and is
moved ONLY through :func:`adjust_stock` (which also writes the ledger).
"""
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
import math
import re

import db
import security
import settings_service

# --- Status badge maps (shared with templates) -----------------------------
REQUEST_STATUS_BADGE = {
    "Pending Approval": "badge-warn",
    "For Final Approval": "badge-warn",
    "Approved": "badge-ok",
    "Revised": "badge-warn",
    "Rejected": "badge-danger",
    "Ordered": "badge-warn",
    "Received": "badge-ok",
    "Pending": "badge-muted",
}
SALES_BADGE = {
    "Pending Approval": "badge-warn",
    "Approved": "badge-ok",
    "In Fulfilment": "badge-ok",
    "Fulfilled": "badge-ok",
    "Rejected": "badge-danger",
}
ORDER_BADGE = {
    "Pending": "badge-warn",
    "Confirmed": "badge-ok",
    "Delivered": "badge-ok",
    "Cancelled": "badge-danger",
}
PAYMENT_BADGE = {
    "Unpaid": "badge-danger",
    "Partial": "badge-warn",
    "Paid": "badge-ok",
}
DELIVERY_STATUSES = ["Scheduled", "In Transit", "Delivered", "Cancelled"]
DELIVERY_BADGE = {
    "Scheduled": "badge-warn",
    "In Transit": "badge-warn",
    "Delivered": "badge-ok",
    "Cancelled": "badge-danger",
    "Returned": "badge-danger",
}
RECEIVING_BADGE = {
    "Open": "badge-warn",
    "For Closing": "badge-gold",
    "Completed": "badge-ok",
    "Cancelled": "badge-danger",
}
NCR_BADGE = {
    "Open": "badge-danger",
    "Dispositioned": "badge-warn",
    "Closed": "badge-ok",
}
BOX_BADGE = {
    "Awaiting Inspection": "badge-warn",
    "On Hold": "badge-warn",
    "Accepted": "badge-ok",
    "Rejected": "badge-danger",
}
QC_BADGE = {
    "Pending QC": "badge-warn",
    "Pass": "badge-ok",
    "Failed": "badge-danger",
}
PACKING_BADGE = {
    "In Progress": "badge-warn",
    "Packed": "badge-warn",
    "Disbursed": "badge-ok",
    "Handed to Courier": "badge-ok",
    "Handed Over": "badge-ok",
    "Cancelled": "badge-danger",
}

# --- Client vocabulary -----------------------------------------------------
# How a received item is counted in the receiving area.  Lemons come by piece,
# ginger by weight, so every material declares which applies.
TRACK_MODES = [
    ("weight", "By weight (kg)"),
    ("piece", "By piece (pcs)"),
    ("unit", "By unit / bundle"),
]
TRACK_MODE_LABELS = dict(TRACK_MODES)

# Stocked items, grouped the way the client's month-end reports are.
MATERIAL_CATEGORIES = [
    ("raw", "Raw materials"),
    ("packaging", "Jars, bottles & packaging"),
    ("cleaning", "Production & cleaning supplies"),
    ("office", "Office supplies"),
]
MATERIAL_CATEGORY_LABELS = dict(MATERIAL_CATEGORIES)


def material_category(material):
    """Category key, folding older spellings into the current four."""
    cat = (material.get("category") or "raw").strip().lower()
    return {"ingredient": "raw", "packing": "packaging"}.get(cat, cat)


def stocked_materials(categories=None):
    """Materials sorted by category then name (assets are not materials)."""
    order = [c[0] for c in MATERIAL_CATEGORIES]
    rows = [m for m in db.read("raw_materials")
            if material_category(m) in order
            and (not categories or material_category(m) in categories)]
    rows.sort(key=lambda m: (order.index(material_category(m)),
                             m.get("subcategory") or "", m.get("name") or ""))
    return rows


HONEY_NAMES = ("raw honey", "honey")
# Honey is bought, ordered and received by the container; its stock (and
# the recipes that use it) stays in kilos — each container's net weight.
HONEY_PURCHASE_UNIT = "container"


def is_honey_material(material=None, po_line=None):
    """Honey is received in containers (weighed, then moisture-checked on
    Honey Inspection), not in boxes: the raw honey item, or a PO line for
    raw honey not stocked yet.  (Honey comb and processing honey are not.)"""
    if material:
        name = (material.get("name") or "").strip().lower()
        return name in HONEY_NAMES and is_purchasable(material)
    if po_line:
        return (po_line.get("description") or "").strip().lower() in HONEY_NAMES
    return False


def purchase_unit(material):
    """The unit an item is requested, ordered and received in: honey by the
    container, everything else in its stock unit."""
    if is_honey_material(material):
        return HONEY_PURCHASE_UNIT
    return (material or {}).get("unit") or "pc"


HONEY_KG_UNITS = ("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms")
# PO units that mean "one container of honey", whatever is in it.
HONEY_CONTAINER_UNITS = ("container", "containers", "drum", "drums", "pail", "pails",
                         "jerry can", "jerry cans")
_GRAM_UNITS = ("g", "gram", "grams")
_LITERS_IN = {"l": 1.0, "liter": 1.0, "liters": 1.0, "litre": 1.0, "litres": 1.0,
              "ml": 0.001, "gal": 3.785, "gallon": 3.785, "gallons": 3.785}


def _honey_unit(unit):
    return (unit or "").strip().lower().rstrip(".")


def honey_by_container(unit):
    """True when a honey PO line is counted in containers, not weighed or
    measured (kg, g, L, mL, gal)."""
    unit = _honey_unit(unit)
    return unit not in HONEY_KG_UNITS + _GRAM_UNITS and unit not in _LITERS_IN


def honey_po_qty(container, unit):
    """What one honey container counts for on its PO line: one container, or
    its net weight in the line's unit when honey was ordered by weight or
    volume (40 L is not 40 containers)."""
    if honey_by_container(unit):
        return 1.0
    kilos, unit = _to_float(container.get("net_weight_kg")), _honey_unit(unit)
    if unit in HONEY_KG_UNITS:
        return kilos
    if unit in _GRAM_UNITS:
        return kilos * 1000
    return round(kilos / settings_service.honey_kg_per_liter() / _LITERS_IN[unit], 3)


def _goods_measure(unit):
    unit = (unit or "").strip().lower().rstrip(".")
    unit = {"kilo": "kg", "kilos": "kg", "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
            "gram": "g", "grams": "g"}.get(unit, unit)
    return ("volume", _LITERS_IN[unit]) if unit in _LITERS_IN else _MEASURES.get(unit)


def po_unit_kind(po_unit, stock_unit):
    """How goods counted in ``stock_unit`` fill a PO line in ``po_unit``:
    "same", "measure" (g of something stocked in kg), "pack" (boxes of
    something counted in pieces) or "other" (pieces of something weighed:
    the two can't be compared)."""
    import prices_service as prices
    if prices.same_unit(po_unit, stock_unit):
        return "same"
    ordered, stocked = _goods_measure(po_unit), _goods_measure(stock_unit)
    if ordered:
        return "measure" if stocked and stocked[0] == ordered[0] else "other"
    return "other" if prices.same_unit(po_unit, "pc") else "pack"


def convert_measure(qty, unit, to_unit):
    """2.5 kg in g; both units must measure the same thing."""
    return round(_to_float(qty) * _goods_measure(unit)[1] / _goods_measure(to_unit)[1], 6)


def po_goods_qty(qty, stock_unit, po_unit, boxes=1):
    """What received goods count for on their PO line, in the unit ordered:
    ``qty`` (in stock units, all boxes together) turned into it, or the number
    of boxes when the item was ordered by the box, bag, bottle or roll."""
    kind = po_unit_kind(po_unit, stock_unit)
    if kind == "measure":
        return convert_measure(qty, stock_unit, po_unit)
    if kind == "pack":
        return float(boxes) if _to_float(qty) > 0 else 0.0
    return _to_float(qty)


def is_purchasable(material):
    """False for a stock line made inside the plant, never bought from a
    supplier — e.g. "Honey for Processing (QC failed)", the honey that failed
    QC.  It stays in stock, Supplies In / Out and production, but is not
    offered on purchase requests, POs, receiving or the Supplier Directory."""
    return bool(material) and not material.get("internal") \
        and (material.get("name") or "") != PROCESSING_HONEY


def purchasable_materials(categories=None):
    """stocked_materials() without the stock lines made in the plant."""
    return [m for m in stocked_materials(categories) if is_purchasable(m)]

# Packing channels the client ships through.
PACKING_CHANNELS = ["VIP", "Shopee", "TikTok", "Lazada", "Walk-in"]

# Why a buy is being asked for.  The client requires a reason on every request;
# these are the common ones, and "Other" lets the requester type their own.
REQUEST_REASONS = [
    "Out of stock",
    "Below reorder level",
    "Upcoming production batch",
    "New / larger order to fulfil",
    "Spoilage or damage replacement",
    "Quality rejected on delivery",
    "Equipment repair or maintenance",
    "Other",
]
URGENCY_LEVELS = ["Normal", "Urgent", "Critical"]
URGENCY_BADGE = {
    "Normal": "badge-muted",
    "Urgent": "badge-warn",
    "Critical": "badge-danger",
}

# Honey QC outcome is Pass / Failed only, as the client specified.
QC_RESULTS = ["Pass", "Failed"]
QC_APPEARANCE = ["Clear", "Cloudy", "Crystallized", "With sediment",
                 "Fermented / off-smell"]
# Appearances the guide treats as a fail (the QC form marks them).
QC_FAIL_APPEARANCE = ("Fermented / off-smell", "With sediment")
# Pass/fail guide applied when the checker does not override it.
MOISTURE_PASS_MAX = 20.0

DISPOSITION_PASS = "For Selling"
DISPOSITION_FAIL = "For Other Products"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def today_iso():
    """Local calendar date — every transaction is stamped for monitoring."""
    return date.today().isoformat()


def month_start_iso():
    return date.today().replace(day=1).isoformat()


def this_month():
    """'2026-10' — the period key used by monthly records."""
    return date.today().strftime("%Y-%m")


def fmt_dt(value, length=16):
    """'2026-10-14T08:30:00+00:00' -> '2026-10-14 16:30' for templates.
    Times are stored in UTC; they are shown in this computer's time zone."""
    text = str(value or "")
    try:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is not None:
            text = moment.astimezone().isoformat()
    except ValueError:
        pass
    return text[:length].replace("T", " ")


def local_day(value):
    """The calendar day here of a stored moment (moments are kept in UTC: what
    is done before 8 in the morning is still yesterday there)."""
    return fmt_dt(value, 10)


def fmt_qty(value, unit=""):
    """12.0 -> '12', 11.4 -> '11.4', None -> '—'; optional unit appended."""
    if value in (None, ""):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = ("%.3f" % number).rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    if abs(number) >= 1000:
        whole, _, frac = text.partition(".")
        sign = "-" if whole.startswith("-") else ""
        text = sign + "{:,}".format(int(whole.lstrip("-"))) + (("." + frac) if frac else "")
    return ("%s %s" % (text, unit)).strip() if unit else text


def centavos(value):
    """An amount to the centavo, half a centavo up (113.125 -> 113.13), as
    the forms show it (IMS.centavos in app.js is the same sum)."""
    amount = _to_float(value)
    if abs(amount) >= 1e15:
        return round(amount, 2)
    return float(Decimal(repr(round(amount, 6))).quantize(Decimal("0.01"), ROUND_HALF_UP))


def fmt_price(value):
    """The price of one unit: at least centavos, up to 4 decimals (₱0.4167)."""
    whole, _, cents = "{:,.4f}".format(_to_float(value)).partition(".")
    return "₱%s.%s" % (whole, cents.rstrip("0").ljust(2, "0"))


def fmt_peso(value):
    """1234.5 -> '₱1,234.50'."""
    try:
        return "₱{:,.2f}".format(float(value or 0))
    except (TypeError, ValueError):
        return "₱0.00"


_MONTHS = ("Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.",
           "Sept.", "Oct.", "Nov.", "Dec.")


def fmt_mdy(value):
    """'2026-09-22' -> '09-22-26', as written on the paper forms."""
    text = str(value or "")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").strftime("%m-%d-%y")
    except ValueError:
        return text


def fmt_date(value):
    """'2026-09-21' -> 'Sept. 21, 2026' (as written on the paper forms)."""
    text = str(value or "")[:10]
    try:
        y, m, d = (int(p) for p in text.split("-"))
        return "%s %d, %d" % (_MONTHS[m - 1], d, y)
    except (ValueError, IndexError):
        return text


# --- Item / stock primitives ----------------------------------------------
def _collection_for(item_type):
    return "raw_materials" if item_type == "material" else "products"


def _to_float(value, default=0.0):
    """The number, or ``default`` for anything that isn't one.  "nan" and
    "inf" count as not a number: they slip through every > and < check."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


# Above this a typed quantity or amount is a slip of the keyboard.
MAX_NUMBER = 1e9
OLDEST_DAY = "2000-01-01"


def too_large(*values):
    """An error text when a typed number can't be meant, else None."""
    for value in values:
        if abs(_to_float(value)) > MAX_NUMBER:
            number = _to_float(value)
            if abs(number) >= 1e15:
                return "That number is too large. Check it."
            return "%s is too large. Check the number." % fmt_qty(number)
    return None


def valid_day(value):
    """A real calendar day written as YYYY-MM-DD?"""
    try:
        return date.fromisoformat(str(value or "")).isoformat() == value
    except ValueError:
        return False


def check_day(value, label, past=False, future=False, needed=False, oldest=OLDEST_DAY):
    """A typed date -> (ISO date or "", error).  ``past``: not after today;
    ``future``: not before today; ``label`` names it in the message, e.g.
    "the payment date"."""
    text = str(value or "").strip()
    if not text:
        return "", ("Enter %s." % label if needed else None)
    try:
        # (fromisoformat also reads 20261231 and week dates.)
        day = date.fromisoformat(text).isoformat() if len(text) == 10 else ""
    except ValueError:
        day = ""
    if not day or day < oldest:
        return "", "Pick %s on the calendar: %s isn't a date that can be right." % (label, text[:20])
    said = label[:1].upper() + label[1:]
    if past and day > today_iso():
        return "", "%s can't be in the future." % said
    if future and day < today_iso():
        return "", "%s can't be in the past." % said
    return day, None


def get_item(item_type, item_id):
    return db.get(_collection_for(item_type), item_id)


def item_name(item_type, item_id):
    item = get_item(item_type, item_id)
    return item.get("name") if item else ("Item #%s" % item_id)


def item_unit(item_type, item_id):
    item = get_item(item_type, item_id)
    return item.get("unit", "") if item else ""


def current_stock(item_type, item_id):
    """Single source of truth for stock reads (float, 0.0 default)."""
    item = get_item(item_type, item_id)
    return _to_float(item.get("stock_qty", 0)) if item else 0.0


def record_txn(item_type, item_id, change_qty, txn_type,
               reference_id=None, user_id=None):
    """Append an inventory-ledger row.  Does NOT change stock_qty."""
    return db.insert("inventory_transactions", {
        "item_type": item_type,
        "item_id": int(item_id),
        "change_qty": float(change_qty),
        "txn_type": txn_type,
        "reference_id": reference_id,
        "user_id": user_id,
        "timestamp": now_iso(),
    })


def adjust_stock(item_type, item_id, delta, txn_type,
                 reference_id=None, user_id=None, counted=False):
    """Move stock by ``delta`` AND record a matching ledger txn.
    ``counted``: nothing moved, a count found more or less than the records.

    Returns the updated item (or None if the item does not exist)."""
    collection = _collection_for(item_type)
    with db._lock:              # two movements at once must both count
        item = db.get(collection, item_id)
        if not item:
            return None
        if item_type == "material" and counted and float(delta) < 0:
            take_off_batches(item, -float(delta), reference_id, user_id)
        # (Rounded, so that 4.5 less 4.35 less 0.15 is zero.)
        new_qty = round(_to_float(item.get("stock_qty", 0)) + float(delta), 6) or 0.0
        item = db.update(collection, item_id, {"stock_qty": new_qty})
        record_txn(item_type, item_id, delta, txn_type,
                   reference_id=reference_id, user_id=user_id)
        if item_type == "material" and float(delta) < 0:
            settle_batches(item_id, reference_id, user_id)
        elif item_type == "material" and counted:
            put_back_in_batches(item_id, delta, reference_id, user_id)
        elif item_type == "material" and txn_type != "adjusted":
            note_stock_in(item_id, reference_id, user_id)
    return item


@db.atomic
def record_adjustment(item_type, item_id, new_qty, reason, user_id=None, counted=True):
    """Set stock to an absolute value; log an Inventory_Adjustment + ledger txn.
    ``counted=False``: the same goods in another unit, nothing was found."""
    collection = _collection_for(item_type)
    item = db.get(collection, item_id)
    if not item:
        return None
    old = _to_float(item.get("stock_qty", 0))
    delta = float(new_qty) - old
    if abs(delta) < 1e-9:
        return item
    db.insert("inventory_adjustments", {
        "item_type": item_type,
        "item_id": int(item_id),
        "old_qty": old,
        "new_qty": float(new_qty),
        "delta": delta,
        "reason": reason or "Manual adjustment",
        "user_id": user_id,
        "timestamp": now_iso(),
    })
    return adjust_stock(item_type, item_id, delta, "adjusted",
                        reference_id="adjustment", user_id=user_id, counted=counted)


def unit_change_problem(material, new_unit):
    """Why a material can't be counted in ``new_unit`` from now on, or None.
    Kilos can become grams (the figures are worked out); pieces can't become
    boxes while there is stock or a recipe to turn into boxes."""
    import packing_service
    name, unit = material.get("name"), material.get("unit") or ""
    if is_any_honey(material):
        return "%s is counted in %s: the honey pages, batches and containers use kilos." % (name, unit)
    if any(b.get("material_id") == material["id"] and box_status(b) in (BOX_AWAITING, BOX_HOLD)
           for b in db.read("receiving_boxes")):
        return "Boxes of %s are still waiting for inspection or on hold. Finish those first, then change the unit." % name
    if any(l.get("material_id") == material["id"] for r in db.read("batch_records")
           if r.get("status") == "In Progress" for l in r.get("dispensing") or []):
        return "A batch in progress uses %s. Finish it first, then change the unit." % name
    if _to_float(packing_service.held_by_teams("material").get(material["id"])) > 0:
        return "The packing teams still hold %s. Have it used or returned first, then change the unit." % name
    if po_unit_kind(new_unit, unit) == "measure":
        return None
    stock = _to_float(material.get("stock_qty"))
    if abs(stock) > 1e-6:
        return ("%s in stock can't be turned into %s. Bring the stock to zero first, or add a new item "
                "counted in %s." % (fmt_qty(stock, unit), new_unit, new_unit))
    products = {p["id"]: p.get("name") for p in db.read("products")}
    used = sorted({products.get(l.get("product_id")) or "?" for l in db.read("bill_of_materials")
                   if l.get("material_id") == material["id"]})
    if used:
        return ("The recipe of %s measures %s in %s. Take it off the recipe first, or add a new item "
                "counted in %s." % (", ".join(used[:4]) + (" and others" if len(used) > 4 else ""),
                                    name, unit, new_unit))
    return None


def convert_unit(material, new_unit, user_id=None):
    """The material is counted in ``new_unit`` now (unit_change_problem said
    it can be): its stock, reorder level and recipe amounts keep meaning the
    same weight.  Returns the new reorder level."""
    unit = material.get("unit") or ""
    if po_unit_kind(new_unit, unit) != "measure":
        return _to_float(material.get("reorder_level"))
    db.update("raw_materials", material["id"], {"unit": new_unit})
    record_adjustment("material", material["id"],
                      convert_measure(material.get("stock_qty"), unit, new_unit),
                      "Counted in %s instead of %s" % (new_unit, unit), user_id, counted=False)
    for line in db.query("bill_of_materials", material_id=material["id"]):
        if line.get("batch_qty") not in (None, "") and not line.get("batch_unit"):
            db.update("bill_of_materials", line["id"], {"batch_unit": unit})
        if line.get("qty_per_unit") not in (None, ""):
            db.update("bill_of_materials", line["id"], {
                "qty_per_unit": convert_measure(line["qty_per_unit"], unit, new_unit)})
    return convert_measure(material.get("reorder_level"), unit, new_unit)


# --- Products IN / OUT -----------------------------------------------------
# Finished goods taken in or issued out by hand — everything that isn't a
# production run, packing, a sale or a customer return (those move stock by
# themselves).  Each movement goes through the ledger, so the Daily
# Production Report shows it in its IN / OUT columns.
PRODUCT_IN_REASONS = ["Returned unused", "Transferred in", "Count correction"]
PRODUCT_OUT_REASONS = ["Samples / giveaway", "Issued to a team",
                       "Transferred out", "Damaged / expired",
                       "Count correction"]


@db.atomic
def record_product_movement(product_id, direction, qty, reason, person="",
                            reference="", notes="", user_id=None):
    """Take finished goods IN or issue them OUT.  Returns (movement, error)."""
    product = db.get("products", product_id)
    if not product:
        return None, "Choose the product."
    direction = (direction or "").upper()
    if direction not in ("IN", "OUT"):
        return None, "Choose IN or OUT."
    if reason not in (PRODUCT_IN_REASONS if direction == "IN"
                      else PRODUCT_OUT_REASONS):
        return None, "Choose the reason."
    stock = _to_float(product.get("stock_qty"))
    unit = product.get("unit") or ""
    if _goods_measure(unit):
        qty = _to_float(qty)
        if qty <= 0:
            return None, "Enter a quantity above zero."
        err = too_large(qty)
    elif direction == "OUT" and stock > 0 and abs(_to_float(qty) - stock) < 0.0005:
        qty, err = stock, None      # everything left, also part of a piece
    else:
        qty, err = whole_qty(qty, product.get("name"))
    if err:
        return None, err
    if direction == "OUT" and qty > stock + 1e-9:
        return None, "Only %s in stock — you can't issue %s." % (
            fmt_qty(stock, unit), fmt_qty(qty, unit))
    delta = qty if direction == "IN" else -qty
    movement = db.insert("product_movements", {
        "product_id": product["id"], "product_name": product.get("name"),
        "product_group": product.get("product_group") or "",
        "direction": direction, "qty": qty, "unit": unit, "reason": reason,
        "person": (person or "").strip()[:120],
        "reference": (reference or "").strip()[:60],
        "notes": (notes or "").strip()[:400],
        "balance_after": round(stock + delta, 6),
        "recorded_by": user_id, "moved_at": now_iso(),
    })
    adjust_stock("product", product["id"], delta,
                 "stock_in" if direction == "IN" else "stock_out",
                 reference_id="PM-%d" % movement["id"], user_id=user_id)
    if direction == "OUT" and reason == "Damaged / expired":
        record_damage("products", "PM-%d" % movement["id"], "product",
                      product["id"], product.get("name"), qty, unit,
                      notes or reason, stage="Products In / Out",
                      user_id=user_id)
    return movement, None


def product_movement_rows(product_id=None, limit=None):
    """Product movements, newest first, shaped for the templates."""
    rows = db.read("product_movements")
    if product_id is not None:
        rows = [m for m in rows if m.get("product_id") == int(product_id)]
    rows.sort(key=lambda m: (m.get("moved_at") or "", m.get("id") or 0),
              reverse=True)
    if limit:
        rows = rows[:limit]
    names = users_by_id()
    return [dict(m, when=fmt_dt(m.get("moved_at")),
                 recorded_by_name=(names.get(m.get("recorded_by")) or {}).get("name", ""))
            for m in rows]


# What each kind of ledger entry is called on the IN / OUT reports.
TXN_LABELS = {
    "produced": "Produced", "returned": "Returned", "sold": "Sold",
    "packed": "Packed", "adjusted": "Count adjustment",
    "received": "Received", "consumed": "Used in production",
    "qc_passed": "Honey QC passed", "qc_failed": "Honey QC failed",
    "byproduct": "By-product of a batch",
    "honey_out": "Honey sent to a product", "honey_lost": "Honey lost",
    "to_packing": "Released to packing", "packing_return": "Returned by packing",
    "stock_in": "IN (by hand)", "stock_out": "OUT (by hand)",
}


def product_in_out_report(date_from, date_to):
    """Products IN / OUT for a date range, from the stock ledger: per product
    Opening, IN, OUT and Closing with IN / OUT split by reason, the reason
    totals, and every movement.  Hand-entered movements (Products In / Out)
    show their own reason, person and reference."""
    by_ref = {"PM-%d" % m["id"]: m for m in db.read("product_movements")}
    users = users_by_id()
    txns = {}
    for t in db.read("inventory_transactions"):
        if t.get("item_type") == "product":
            txns.setdefault(t.get("item_id"), []).append(t)

    def reason_of(t):
        manual = by_ref.get(t.get("reference_id"))
        if manual:
            return manual.get("reason") or ""
        label = TXN_LABELS.get(t.get("txn_type"))
        if label:
            return label
        return (t.get("txn_type") or "Other").replace("_", " ").capitalize()

    rows, movements = [], []
    in_totals, out_totals = {}, {}
    products = sorted(db.read("products"),
                      key=lambda p: (p.get("product_group") or "",
                                     p.get("sort_order") or 0, p.get("name") or ""))
    for p in products:
        stock = _to_float(p.get("stock_qty"))
        after_from = after_to = 0.0
        ins, outs = {}, {}
        for t in txns.get(p["id"], []):
            day = local_day(t.get("timestamp"))
            change = _to_float(t.get("change_qty"))
            if day >= date_from:
                after_from += change
            if day > date_to:
                after_to += change
            if not (date_from <= day <= date_to) or not change:
                continue
            reason = reason_of(t)
            bucket, totals = (ins, in_totals) if change > 0 else (outs, out_totals)
            bucket[reason] = bucket.get(reason, 0.0) + abs(change)
            totals[reason] = totals.get(reason, 0.0) + abs(change)
            manual = by_ref.get(t.get("reference_id")) or {}
            movements.append({
                "timestamp": t.get("timestamp") or "",
                "when": fmt_dt(t.get("timestamp")),
                "product_name": p.get("name"), "unit": p.get("unit") or "",
                "direction": "IN" if change > 0 else "OUT",
                "qty": round(abs(change), 3), "reason": reason,
                "reference": manual.get("reference") or t.get("reference_id") or "",
                "person": manual.get("person") or "",
                "recorded_by": (users.get(t.get("user_id")) or {}).get("name", ""),
            })
        opening = round(stock - after_from, 3)
        closing = round(stock - after_to, 3)
        total_in = round(sum(ins.values()), 3)
        total_out = round(sum(outs.values()), 3)
        if not (opening or closing or total_in or total_out):
            continue
        rows.append({
            "product_name": p.get("name"), "unit": p.get("unit") or "",
            "group": p.get("product_group") or "Others",
            "opening": opening, "total_in": total_in, "total_out": total_out,
            "closing": closing,
            # A balance below zero means the ledger doesn't add up to the
            # stock figure (a starting stock or movement never recorded).
            "mismatch": opening < -1e-9 or closing < -1e-9,
            "in_detail": sorted(((k, round(v, 3)) for k, v in ins.items()),
                                key=lambda kv: -kv[1]),
            "out_detail": sorted(((k, round(v, 3)) for k, v in outs.items()),
                                 key=lambda kv: -kv[1]),
        })
    movements.sort(key=lambda m: m["timestamp"])
    return {
        "rows": rows, "movements": movements,
        "in_totals": sorted(((k, round(v, 3)) for k, v in in_totals.items()),
                            key=lambda kv: -kv[1]),
        "out_totals": sorted(((k, round(v, 3)) for k, v in out_totals.items()),
                             key=lambda kv: -kv[1]),
        "total_in": round(sum(in_totals.values()), 3),
        "total_out": round(sum(out_totals.values()), 3),
        "mismatches": sum(1 for r in rows if r["mismatch"]),
    }


# --- Products: made now, or archived ----------------------------------------
# An archived product is no longer made.  It is never deleted: its history
# stays, and stock left over can still be sold, packed, moved out and counted.
ARCHIVED_LABEL = "no longer made"


def is_active(product):
    """True unless the product was archived (records from before archiving
    have no ``active`` field: they are active)."""
    active = (product or {}).get("active")
    return bool(product) and (active is None or bool(active))


def _in_catalog_order(products):
    return sorted(products, key=lambda p: (int(p.get("sort_order") or 9999),
                                           p.get("name") or ""))


def active_products():
    """The products made now: what a batch, a recipe, a request for
    ingredients or the production plan can be about."""
    return _in_catalog_order(p for p in db.read("products") if is_active(p))


def _packing_stock_of_products():
    """product id -> qty the packing teams hold (``packing_stock``)."""
    held = {}
    for row in db.read("packing_stock"):
        if row.get("item_type") == "product":
            held[row.get("item_id")] = held.get(row.get("item_id"), 0.0) + _to_float(row.get("qty"))
    return held


def product_label(product):
    """The name for a picker; an archived product says so."""
    name = (product or {}).get("name") or ""
    return name if is_active(product) else "%s (%s)" % (name, ARCHIVED_LABEL)


def sellable_products():
    """What can still be sold, packed, issued or counted: the products made
    now, plus archived ones with stock left (here or with a packing team).
    Each row carries ``label``, the name to show."""
    held = _packing_stock_of_products()
    return [dict(p, label=product_label(p), archived=not is_active(p))
            for p in _in_catalog_order(db.read("products"))
            if is_active(p) or _to_float(p.get("stock_qty")) > 0
            or held.get(p["id"], 0.0) > 0]


def not_sold_anymore(product):
    """Why an archived product can't be ordered any more, or ""."""
    if is_active(product) or any(p["id"] == product["id"] for p in sellable_products()):
        return ""
    return "%s is %s and none is left in stock." % (product.get("name"), ARCHIVED_LABEL)


_SIZE_WORDS = {"ml": ("mL", 1), "l": ("mL", 1000), "liter": ("mL", 1000),
               "liters": ("mL", 1000), "litre": ("mL", 1000),
               "litres": ("mL", 1000), "g": ("g", 1), "gram": ("g", 1),
               "grams": ("g", 1), "kg": ("g", 1000), "kilo": ("g", 1000)}
_SIZE_TEXT = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)\b", re.I)


def parse_size(text):
    """'3.7 Liter' -> (3700.0, 'mL'); '1 kg' -> (1000.0, 'g'); (None, '')
    when the text names no size."""
    for amount, word in _SIZE_TEXT.findall(text or ""):
        if word.lower() in _SIZE_WORDS:
            unit, factor = _SIZE_WORDS[word.lower()]
            return round(float(amount) * factor, 3), unit
    return None, ""


SIZE_UNITS = ["mL", "L", "g", "kg"]


def _place_in_order(group, family):
    """sort_order for a new product: beside its family, else its group."""
    products = db.read("products")
    for same in ([p for p in products if family and p.get("family") == family],
                 [p for p in products if group and p.get("product_group") == group],
                 products):
        orders = [int(p.get("sort_order") or 0) for p in same]
        if orders and max(orders):
            return max(orders)
    return 1


def save_product(fields, product_id=None, may_price=False):
    """Add a product, or change one.  Returns (product, error).

    Only the keys in ``fields`` are touched, and a blank price or size keeps
    the saved one.  ``may_price``: only the admin roles set a selling price;
    a price from anyone else is ignored."""
    def text(key, limit=120):
        return re.sub(r"\s+", " ", str(fields.get(key) or "")).strip()[:limit]

    with db._lock:
        saved = db.get("products", product_id) if product_id else None
        if product_id and not saved:
            return None, "Product not found."
        others = [p for p in db.read("products") if not saved or p["id"] != saved["id"]]
        changes = {}
        if "name" in fields or not saved:
            changes["name"] = text("name")
            if not changes["name"]:
                return None, "Product name is required."
            twin = next((p for p in others if (p.get("name") or "").strip().lower()
                         == changes["name"].lower()), None)
            if twin:
                return None, "%s is already on the list%s." % (
                    twin.get("name"), "" if is_active(twin) else ", under Archived. Restore it")
        if "sku" in fields or not saved:
            changes["sku"] = text("sku", 40)
            twin = changes["sku"] and next(
                (p for p in others if (p.get("sku") or "").strip().lower()
                 == changes["sku"].lower()), None)
            if twin:
                return None, "SKU %s is already used by %s." % (changes["sku"], twin.get("name"))
        if text("unit", 20) or not saved:
            changes["unit"] = text("unit", 20) or "pc"
        for key in ("product_group", "family"):
            if text(key):
                changes[key] = text(key)
        # The size: a number and a unit, and the same as text (variant).
        if "variant" in fields:
            changes["variant"] = text("variant", 40)
            size = parse_size(changes["variant"])
            if size[0] and changes["variant"] != (saved or {}).get("variant"):
                changes["size_qty"], changes["size_unit"] = size
        if str(fields.get("size_qty") or "").strip():
            amount, unit = _to_float(fields.get("size_qty")), text("size_unit", 10)
            if not 0 < amount < 1e6 or unit not in SIZE_UNITS:
                return None, "Enter the size as a number, with mL, L, g or kg."
            changes["size_qty"], changes["size_unit"] = parse_size("%.6f %s" % (amount, unit))
            old = ((saved or {}).get("size_qty"), (saved or {}).get("size_unit"))
            if not changes.get("variant") and (changes["size_qty"], changes["size_unit"]) != old:
                changes["variant"] = "%g %s" % (amount, unit)
        if may_price and str(fields.get("price") or "").strip():
            price = _to_float(fields.get("price"), -1.0)
            if not 0 <= price < 1e9:
                return None, "The price must be a number, zero or more."
            changes["price"] = round(price, 2)
        if saved:
            product = db.update("products", saved["id"], changes)
            if changes.get("price"):    # batches finished before it had one
                import costing_service
                costing_service.fill_missing()
            return product, None
        changes.setdefault("variant", "")
        changes.setdefault("product_group", "Others")
        if not changes.get("family"):
            # "Pure Honey 100 mL" -> "Pure Honey"
            changes["family"] = _SIZE_TEXT.sub("", changes["name"]).strip(" -,") or changes["name"]
        return db.insert("products", dict({
            "price": 0.0, "size_qty": None, "size_unit": "", "stock_qty": 0.0,
            "reorder_level": 0, "location": "Finished Products Area", "category": "finished",
            "active": True, "recipe_yield": None, "recipe_note": "",
            "sort_order": _place_in_order(changes["product_group"], changes["family"]),
            "created_at": now_iso(),
        }, **changes)), None


def set_product_active(product_id, active):
    """Archive a product (no longer made) or restore it.  Never deleted.
    Returns (product, error)."""
    product = db.get("products", product_id)
    if not product:
        return None, "Product not found."
    return db.update("products", product["id"], {"active": bool(active)}), None


# --- Bill of materials -----------------------------------------------------
# A recipe is written for one batch, as the client measures it: "13 L honey,
# 1.5 boxes of lemon and 6 kg of ginger make 83 bottles".  What one piece
# takes is worked out from that each time it is needed, because a box of
# lemon is as big as the latest delivery says and a litre of honey weighs
# what the settings say.
PACK_UNITS = ("box", "sack")
# Amount units a recipe line may use -> (what it measures, size in kg / L).
_MEASURES = {"kg": ("weight", 1.0), "g": ("weight", 0.001),
             "l": ("volume", 1.0), "ml": ("volume", 0.001)}
RECIPE_UNITS = ["kg", "g", "L", "mL"] + list(PACK_UNITS)


def used_qty(line):
    """What a dispensing line of a batch really took: the actual quantity
    when it was recorded, else the theoretical one."""
    actual = line.get("actual_qty")
    return _to_float(line.get("theoretical_qty")) if actual in (None, "") \
        else _to_float(actual)


def _measures_stock_unit(box, po_line, boxes_on_line):
    """Whether a received box says how much is in one box.  Goods received
    against a PO used to come up filled in as one box holding the whole
    order; that is the order, not the size of a box."""
    if not po_line:
        return True
    ordered, declared = _to_float(po_line.get("qty")), _to_float(box.get("declared_qty"))
    if (po_line.get("unit") or "").strip().lower() in PACK_UNITS:
        if box.get("counted_by_box") and (box.get("unit") or "").strip().lower() not in PACK_UNITS:
            return True
        return declared > ordered + 1e-9    # else it is a number of boxes
    return not (boxes_on_line == 1 and declared >= ordered - 1e-9)


def pack_size(material_id):
    """How much is in one box / sack of a material, from receiving: the
    average per box in its latest accepted delivery.  Returns {"qty", "unit",
    "ref", "delivery_id", "date"}, or None until one was accepted."""
    try:
        material_id = int(material_id)
    except (TypeError, ValueError):
        return None
    boxes = [b for b in db.read("receiving_boxes") if b.get("material_id") == material_id]
    if not boxes:
        return None
    unit = (db.get("raw_materials", material_id) or {}).get("unit") or boxes[0].get("unit") or ""
    po_lines = {(po["id"], line.get("line_no")): line
                for po in db.read("purchase_orders") for line in po.get("items") or []}
    on_line = {}
    for b in boxes:
        key = (b.get("batch_id"), b.get("po_id"), b.get("po_line_no"))
        on_line[key] = on_line.get(key, 0) + 1
    sizes = {}
    for b in boxes:
        if box_status(b) != BOX_ACCEPTED or _to_float(b.get("declared_qty")) <= 0:
            continue
        key = (b.get("batch_id"), b.get("po_id"), b.get("po_line_no"))
        if _measures_stock_unit(b, po_lines.get(key[1:]), on_line[key]):
            sizes.setdefault(b.get("batch_id"), []).append(in_unit(b["declared_qty"], b.get("unit"), unit))
    deliveries = [d for d in db.read("receiving_batches") if d["id"] in sizes]
    if not deliveries:
        return None
    latest = max(deliveries, key=lambda d: (d.get("received_date") or "",
                                            d.get("received_time") or "", d["id"]))
    found = sizes[latest["id"]]
    return {"qty": round(sum(found) / len(found), 3), "unit": unit,
            "ref": latest.get("ref_no") or "", "delivery_id": latest["id"],
            "date": latest.get("received_date") or ""}


def pack_measured_materials():
    """Ids of the materials a recipe measures by the box or sack: receiving
    must count how much is really in one."""
    return {line.get("material_id") for line in db.read("bill_of_materials")
            if (line.get("batch_unit") or "").lower() in PACK_UNITS}


class RecipeFacts:
    """What the amount of a recipe line depends on, each read once: pass one
    along when working through many lines."""

    def __init__(self):
        self.products = {p["id"]: p for p in db.read("products")}
        self.materials = {m["id"]: m for m in db.read("raw_materials")}
        self.honey_kg_per_liter = settings_service.honey_kg_per_liter()
        self.raw_honey_id = next((m["id"] for name in ("Raw Honey", "Honey")
                                  for m in self.materials.values() if m.get("name") == name), None)
        self._lines = self._packs = self._usage = None

    def cost(self, material):
        """material_unit_cost, with the raw honey already read."""
        return material_unit_cost(material, self.materials.get(self.raw_honey_id))

    def lines(self, product_id):
        if self._lines is None:
            self._lines = {}
            for line in db.read("bill_of_materials"):
                if line.get("material_id") in self.materials:
                    self._lines.setdefault(line.get("product_id"), []).append(line)
        return self._lines.get(product_id, [])

    def pack(self, material_id):
        self._packs = self._packs or {}
        if material_id not in self._packs:
            self._packs[material_id] = pack_size(material_id)
        return self._packs[material_id]

    def set_pack(self, material_id, pack):
        """Use this box size instead of the latest delivery's (pack_size)."""
        self._packs = self._packs or {}
        self._packs[material_id] = pack

    def average_use(self, product_id, material_id):
        """(quantity per piece, batches) over the finished batches that used
        the material; (None, 0) when there is none.  A batch that filled
        several sizes is left out: its amounts belong to all of them."""
        if self._usage is None:
            self._usage = {}
            for rec in db.read("batch_records"):
                made = _to_float(rec.get("actual_yield"))
                if not rec.get("stock_posted") or made <= 0 or len(rec.get("outputs") or []) > 1:
                    continue
                took = {}
                for line in rec.get("dispensing") or []:
                    mid = line.get("material_id")
                    took[mid] = took.get(mid, 0.0) + in_unit(
                        used_qty(line), line.get("unit"), (self.materials.get(mid) or {}).get("unit"))
                for mid, qty in took.items():
                    if qty > 0:
                        u = self._usage.setdefault((rec.get("product_id"), mid), [0.0, 0.0, 0])
                        u[0] += qty
                        u[1] += made
                        u[2] += 1
        used, made, batches = self._usage.get((product_id, material_id), (0.0, 0.0, 0))
        return (used / made, batches) if batches else (None, 0)


def to_stock_qty(qty, unit, material, facts=None):
    """A recipe amount in the material's stock unit, and where the conversion
    came from.  Returns (qty or None, text); None when it can't be worked
    out (a box or sack of something never received by the box)."""
    qty = _to_float(qty)
    stock_unit = (material or {}).get("unit") or ""
    unit = (unit or "").strip()
    if not unit or unit.lower() == stock_unit.lower():
        return qty, ""
    if unit.lower() in PACK_UNITS:
        pack = facts.pack(material["id"]) if facts else pack_size(material["id"])
        if not pack:
            return None, "no accepted delivery yet to say how much is in one %s" % unit
        return qty * pack["qty"], "%s per %s, from delivery %s" % (
            fmt_qty(pack["qty"], stock_unit), unit, pack["ref"])
    have, want = _MEASURES.get(unit.lower()), _MEASURES.get(stock_unit.lower())
    if not have or not want:
        return None, "%s can't be turned into %s" % (unit, stock_unit)
    base = qty * have[1]
    if have[0] == want[0]:
        return base / want[1], ""
    if not is_any_honey(material):
        return None, "%s can't be turned into %s" % (unit, stock_unit)
    density = facts.honey_kg_per_liter if facts else settings_service.honey_kg_per_liter()
    base = base * density if have[0] == "volume" else base / density
    return base / want[1], "1 L of honey = %s" % fmt_qty(density, "kg")


def is_any_honey(material):
    """Liquid honey, passed or for processing: it can be measured in litres."""
    name = ((material or {}).get("name") or "").strip()
    return name.lower() in HONEY_NAMES or name == PROCESSING_HONEY


def _resolve_line(line, facts):
    """(qty per piece or None, source text, asked when a batch starts)."""
    material = facts.materials.get(line.get("material_id"))
    if not line.get("ask"):
        if line.get("batch_qty") in (None, ""):
            stored = _to_float(line.get("qty_per_unit"))
            return (stored, "", False) if stored > 0 else (None, "amount not set", True)
        made = _to_float((facts.products.get(line.get("product_id")) or {}).get("recipe_yield"))
        if made <= 0:
            return None, "the recipe doesn't say how many pieces one batch makes", True
        qty, why = to_stock_qty(line["batch_qty"], line.get("batch_unit"), material, facts)
        if qty is not None:
            return (qty / made, why, False) if qty > 0 else (None, "amount not set", True)
    else:
        why = "weighed when the batch starts"
    average, batches = facts.average_use(line.get("product_id"), line.get("material_id"))
    if average is None:
        return None, why, True
    return average, "%s; estimate from %s" % (
        why, "the last finished batch" if batches == 1 else "%d finished batches" % batches), True


def line_qty_per_unit(line, facts=None):
    """How much of its material one piece takes, in the stock unit, and where
    the figure came from: (qty or None, source text).

    THE way to read a recipe line.  None means the amount isn't known: show
    it as "amount needed" / cost "incomplete", never as 0 or free."""
    return _resolve_line(line, facts or RecipeFacts())[:2]


def store_line_figures(lines, facts=None):
    """Set ``qty_per_unit`` on recipe lines about to be saved: a copy of the
    resolved figure (None when unknown) for the MySQL export.  The app itself
    always asks line_qty_per_unit."""
    facts = facts or RecipeFacts()
    for line in lines:
        if line.get("ask") or line.get("batch_qty") not in (None, ""):
            qty, _, asked = _resolve_line(line, facts)
            line["qty_per_unit"] = None if asked or qty is None else round(qty, 6)
    return lines


def recipe_units(material):
    """The units a recipe may use for a material, its stock unit first.
    Litres are for honey only: nothing else has a known weight per litre."""
    stock_unit = (material or {}).get("unit") or ""
    kind = _MEASURES.get(stock_unit.lower(), ("", 0))[0]
    units = [u for u in ("kg", "g", "L", "mL")
             if kind and (_MEASURES[u.lower()][0] == kind or is_any_honey(material))]
    return [stock_unit] + [u for u in units + list(PACK_UNITS)
                           if u.lower() != stock_unit.lower()]


def is_packaging_line(line, material):
    """Packaging is counted per piece, not measured for the batch."""
    return (not line.get("ask") and line.get("batch_qty") in (None, "")
            and material_category(material or {}) == "packaging")


def save_recipe(product_id, makes, lines, note=None):
    """Replace a product's recipe.  ``makes`` = pieces one batch makes;
    ``lines`` = [{"material_id", "qty", "unit", "ask", "per_piece"}], where a
    ``per_piece`` line (packaging) counts for one piece, the others for the
    whole batch.  Returns (product, error)."""
    product = db.get("products", product_id)
    if not product:
        return None, "Product not found."
    if not is_active(product):
        return None, "%s is archived. Restore it before changing its recipe." % product.get("name")
    makes = _to_float(makes)
    if not 0 < makes <= 1e6 or makes != int(makes):
        return None, "Enter how many pieces one batch makes, as a whole number."
    rows, used = [], set()
    old = {l.get("material_id"): l for l in db.query("bill_of_materials",
                                                     product_id=product["id"])}
    for line in lines:
        ask = bool(line.get("ask"))
        raw_qty = str(line.get("qty") if line.get("qty") is not None else "").strip()
        if not line.get("material_id"):
            if raw_qty:
                return None, "Choose the material for the amount %s." % raw_qty
            continue
        material = db.get("raw_materials", line["material_id"])
        if not material:
            return None, "Choose the materials from the list."
        name = material.get("name")
        if material["id"] in used:
            return None, "%s is on the recipe twice. Put it on one line." % name
        used.add(material["id"])
        qty, unit = _to_float(raw_qty), (line.get("unit") or "").strip()
        if not ask and not 0 < qty < 1e6:
            return None, "Enter how much %s goes in, or set it to be weighed at the start." % name
        allowed = {u.lower(): u for u in recipe_units(material)}
        if unit and unit.lower() not in allowed:
            return None, "%s can't be measured in %s." % (name, unit)
        unit = "" if unit.lower() == (material.get("unit") or "").lower() else \
            allowed.get(unit.lower(), "")
        per_piece = bool(line.get("per_piece")) and not ask
        rows.append({
            "product_id": product["id"], "material_id": material["id"],
            "qty_per_unit": round(qty, 6) if per_piece else None,
            "batch_qty": None if per_piece or ask else round(qty, 6),
            "batch_unit": "" if per_piece or ask else unit, "ask": ask,
            "notes": (old.get(material["id"]) or {}).get("notes") or ""})
    if not rows:
        return None, "Add at least one ingredient."
    changes = {"recipe_yield": makes}
    if note is not None:
        changes["recipe_note"] = note.strip()[:600]
    with db._lock:
        product = db.update("products", product["id"], changes)
        store_line_figures(rows)
        kept = [l for l in db.read("bill_of_materials") if l.get("product_id") != product["id"]]
        next_id = db.next_id("bill_of_materials")
        for i, row in enumerate(rows):
            row["id"] = next_id + i
        db.write("bill_of_materials", kept + rows)
    return product, None


def requirements_for(product_id, qty, facts=None):
    """Per-material requirement rows for producing ``qty`` of a product.

    ``required`` and ``shortfall`` are None when the amount isn't known;
    ``ask`` marks a line whose amount is entered when the batch starts (what
    is shown until then is at best an estimate)."""
    qty = _to_float(qty)
    facts = facts or RecipeFacts()
    rows = []
    for line in facts.lines(int(product_id)):
        material = facts.materials[line["material_id"]]
        qty_per_unit, source, ask = _resolve_line(line, facts)
        known = qty_per_unit is not None
        required = qty_per_unit * qty if known else None
        on_hand = _to_float(material.get("stock_qty"))
        rows.append({
            "material_id": material["id"],
            "material_name": material.get("name"),
            "unit": material.get("unit"),
            "qty_per_unit": qty_per_unit,
            "required": required,
            "on_hand": on_hand,
            "shortfall": max(0.0, required - on_hand) if known else None,
            "ask": ask,
            "source": source,
            "notes": line.get("notes") or "",
            "purchasable": is_purchasable(material),
        })
    return rows


def dispense_qty(qty, unit):
    """An amount to weigh or count out: whole pieces (you can't take 2.7
    lemons), otherwise to the gram."""
    if (unit or "").strip().lower() in ("pc", "pcs", "piece", "pieces"):
        return float(math.ceil(round(qty, 3) - 1e-9))
    return round(qty, 3)


def can_produce(product_id, qty):
    """True when every amount is known and in stock."""
    return all(r["shortfall"] is not None and r["shortfall"] <= 0
               for r in requirements_for(product_id, qty))


def possible_output(product_ids, material_id, qty, facts=None):
    """How many pieces ``qty`` of one ingredient could fill, per size: the
    recipe scaled up or down.  Returns [{"product", "each", "pieces", "left"}]
    (``each`` / ``left`` in the stock unit; None when the recipe has no amount
    for it).  Only a guide: the person in charge decides what is made."""
    facts = facts or RecipeFacts()
    qty = _to_float(qty)
    rows = []
    for pid in product_ids:
        product = facts.products.get(pid)
        line = next((l for l in facts.lines(pid) if l["material_id"] == material_id), None)
        each = line_qty_per_unit(line, facts)[0] if line else None
        if not product or not each:
            if product:
                rows.append({"product": product, "each": None, "pieces": None, "left": None})
            continue
        pieces = whole_pieces(qty, each)
        rows.append({"product": product, "each": each, "pieces": pieces,
                     "left": round(max(0.0, qty - pieces * each), 3)})
    return rows


def honey_guide(kg):
    """What some passed honey could fill, for each size of the products sold
    as honey: possible_output rows, ``left`` also in litres (``left_l``)."""
    facts = RecipeFacts()
    sizes = [p["id"] for name in HONEY_PASS_PRODUCTS for p in family_products({"family": name})]
    rows = possible_output(sizes, _honey_material_id(), kg, facts)
    return [dict(r, left_l=round(r["left"] / facts.honey_kg_per_liter, 2))
            for r in rows if r["each"]]


def whole_pieces(qty, each):
    """Full pieces only; a rounding hair short of one more still counts."""
    return int(math.floor(qty / each + 1e-4)) if each and qty > 0 else 0


def family_products(product, active_only=True):
    """Every size of a product, smallest first (itself when it has no family)."""
    family = (product or {}).get("family")
    rows = [p for p in db.read("products")
            if (p.get("family") == family if family else p["id"] == (product or {}).get("id"))
            and (is_active(p) or not active_only)]
    return sorted(rows, key=lambda p: (not p.get("size_qty"), _to_float(p.get("size_qty")),
                                       int(p.get("sort_order") or 9999), p["id"]))


def is_byproduct(material):
    """Powder kept from what is left after juicing: made here, and free
    because the product it was left over from carries the cost."""
    return bool((material or {}).get("internal")) \
        and (material.get("name") or "") != PROCESSING_HONEY


def byproduct_materials():
    """The internal materials a finished batch can add leftover powder to."""
    return sorted((m for m in db.read("raw_materials") if is_byproduct(m)),
                  key=lambda m: m.get("name") or "")


def material_unit_cost(material, raw_honey=None):
    """What one stock unit of a material costs, or None when no price was
    entered yet (never 0, which would read as free).  A by-product is 0.
    Honey that failed its check was bought like the rest: it costs what Raw
    Honey costs now (nothing is stored on it); ``raw_honey``: that material,
    when it was read already."""
    if is_byproduct(material):
        return 0.0
    if (material or {}).get("name") == PROCESSING_HONEY:
        material = raw_honey or db.get("raw_materials", _honey_material_id())
    cost = _to_float((material or {}).get("unit_cost"))
    return cost if cost > 0 else None


def recipe_unit_cost(product_id, facts=None):
    """Material cost of one piece by the recipe: (cost, [what is missing]).
    With anything missing the cost is incomplete and must be shown so."""
    facts = facts or RecipeFacts()
    cost, missing = 0.0, []
    lines = facts.lines(int(product_id))
    if not lines:
        missing.append("no recipe yet")
    for line in lines:
        material = facts.materials[line["material_id"]]
        qty = line_qty_per_unit(line, facts)[0]
        price = material_unit_cost(material)
        if qty is None:
            missing.append("%s: amount needed" % material.get("name"))
        if price is None:
            missing.append("%s: no price yet" % material.get("name"))
        if qty is not None and price is not None:
            cost += qty * price
    return cost, missing


# --- Production ------------------------------------------------------------
def record_production(product_id, qty, user_id=None, rejected=0.0, damaged=0.0):
    """Consume BOM materials and add finished goods.

    Returns ``(order, None)`` on success or ``(None, message)`` if materials are
    insufficient (no stock is moved in that case)."""
    product = db.get("products", product_id)
    if not product:
        return None, "Product not found."
    qty = _to_float(qty)
    if qty <= 0:
        return None, "Quantity must be greater than zero."

    rows = requirements_for(product_id, qty)
    unknown = [r["material_name"] for r in rows if r["required"] is None]
    if unknown:
        return None, "Enter how much is needed of %s first." % ", ".join(unknown)
    short = [r for r in rows if r["shortfall"] > 0]
    if short:
        names = ", ".join(r["material_name"] for r in short)
        return None, ("Insufficient materials to produce %g x %s (short: %s)."
                      % (qty, product.get("name"), names))

    order = db.insert("production_orders", {
        "product_id": int(product_id),
        "product_name": product.get("name"),
        "qty": qty,
        "batch_no": "",
        "status": "Completed",
        "output_qty": qty,
        "rejected_qty": _to_float(rejected),
        "damaged_qty": _to_float(damaged),
        "materials_used": [{"material_id": r["material_id"], "qty": r["required"]}
                           for r in rows],
        "user_id": user_id,
        "timestamp": now_iso(),
    })
    order = db.update("production_orders", order["id"],
                      {"batch_no": "BR-%d" % order["id"]})

    for r in rows:
        adjust_stock("material", r["material_id"], -r["required"], "consumed",
                     reference_id=order["id"], user_id=user_id)
    adjust_stock("product", product_id, qty, "produced",
                 reference_id=order["id"], user_id=user_id)
    return order, None


def production_history(limit=None):
    """Newest-first production runs shaped for the production/index template."""
    orders = sorted(db.read("production_orders"),
                    key=lambda o: o.get("timestamp", ""), reverse=True)
    if limit:
        orders = orders[:limit]
    rows = []
    for o in orders:
        rows.append({
            "timestamp": o.get("timestamp"),
            "product": o.get("product_name"),
            "qty": o.get("qty"),
            "user": user_name(o.get("user_id")),
            "reference_id": o.get("batch_no") or o.get("id"),
        })
    return rows


# --- Notifications ---------------------------------------------------------
def notify(user_id, message, link=None):
    if user_id is None:
        return None
    return db.insert("notifications", {
        "user_id": int(user_id),
        "message": message,
        "link": link,
        "is_read": False,
        "created_at": now_iso(),
    })


def notify_role(role, message, link=None):
    created = []
    for user in db.read("users"):
        if not user.get("active", True):
            continue
        if security.normalize_role(user.get("role")) == role:
            created.append(notify(user["id"], message, link=link))
    return created


def notify_admins(message, link=None):
    """Notify every active Super Admin / Admin (the approval queue owners)."""
    created = []
    for user in db.read("users"):
        if user.get("active", True) and security.is_admin(user):
            created.append(notify(user["id"], message, link=link))
    return created


def notify_team(roles, message, link=None, admins=True):
    """One notification to every active user in ``roles`` (and the admins).

    This is how the floor tells the next team something has arrived from a
    given area — e.g. a delivery received at the Receiving Area tells the
    production team there are boxes to inspect."""
    rows, now = [], now_iso()
    for user in db.read("users"):
        if not user.get("active", True):
            continue
        role = security.normalize_role(user.get("role"))
        if role in roles or (admins and security.is_admin(user)):
            rows.append({"user_id": int(user["id"]), "message": message,
                         "link": link, "is_read": False, "created_at": now})
    return db.insert_many("notifications", rows)


def unread_count(user_id):
    if user_id is None:
        return 0
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return 0
    return sum(1 for n in db.read("notifications")
               if int(n.get("user_id", 0)) == uid and not n.get("is_read", False))


# --- Users -----------------------------------------------------------------
def user_name(user_id):
    if user_id is None:
        return "—"
    u = db.get("users", user_id)
    return u.get("name") if u else "—"


def users_by_id():
    return {u["id"]: u for u in db.read("users")}


# --- Purchase requests (request -> approval -> purchase order) --------------
def parse_qr_token(token):
    """PR-<request>-<item> labels were printed before goods were received
    against purchase orders; scanning one still opens its request.
    Return (request_id, item_id) ints, or (None, None) if malformed."""
    try:
        parts = (token or "").strip().split("-")
        if len(parts) == 3 and parts[0].upper() == "PR":
            return int(parts[1]), int(parts[2])
    except (ValueError, AttributeError):
        pass
    return None, None


def check_production_request(product_id, qty, item_lines, needed_by="", urgency="Normal"):
    """The "request recipe ingredients" form: (clean lines, error).  A line
    without an amount is left out; powder made here can't be bought."""
    if not is_active(db.get("products", product_id) if product_id else None):
        return None, "Choose a product that is still made."
    pieces = _to_float(qty)
    if pieces <= 0 or pieces != int(pieces):
        return None, "Enter how many pieces to make, as a whole number above zero."
    problem = too_large(pieces) or check_day(needed_by, "the date it is needed by", future=True)[1]
    if problem:
        return None, problem
    if urgency not in URGENCY_LEVELS:
        return None, "Choose the urgency from the list."
    lines, seen = [], set()
    for line in item_lines:
        material = db.get("raw_materials", line.get("material_id")) if line.get("material_id") else None
        typed = str(line.get("requested_qty") if line.get("requested_qty") is not None else "").strip()
        if not typed:
            continue
        if not material:
            return None, "Choose the materials from the list."
        wanted = _to_float(typed, -1.0)
        if wanted < 0:
            return None, "Enter how much %s to request as a number, zero or more." % material.get("name")
        if wanted == 0 or not is_purchasable(material):
            continue
        if too_large(wanted):
            return None, "%s: %s" % (material.get("name"), too_large(wanted))
        if material["id"] in seen:
            return None, "%s is listed twice. Put it on one line." % material.get("name")
        seen.add(material["id"])
        lines.append({"material_id": material["id"], "requested_qty": wanted, "note": line.get("note") or ""})
    if not lines:
        return None, "At least one material must have a request quantity above zero."
    return lines, None


@db.atomic
def create_production_request(requestor_id, product_id, qty, item_lines,
                              reason="", remarks="", needed_by="",
                              urgency="Normal"):
    """Raise a recipe/ingredient request for a production run.

    ``item_lines``: list of {material_id, requested_qty, note}.  ``reason`` is
    mandatory for the client (why the buy is needed — out of stock, bigger
    batch, spoilage, …) and is shown to the approver."""
    import prices_service as prices           # (both import this module)
    import purchasing_service as purchasing
    product = db.get("products", product_id)
    requestor = db.get("users", requestor_id) or {}
    suppliers = {s["id"]: s.get("name") for s in db.read("suppliers")}
    items = []
    for line in item_lines:
        material = db.get("raw_materials", line["material_id"]) or {}
        if not is_purchasable(material):
            continue                    # made here: there is nobody to buy it from
        qty_wanted = _to_float(line.get("requested_qty", 0))
        cost = prices.last_purchase_price(material["id"])
        items.append({
            "item_id": len(items) + 1,
            "material_id": int(line["material_id"]),
            "name": material.get("name") or "",
            "purpose_use": "Production of %s" % (product.get("name") if product else "a batch"),
            "unit": material.get("unit") or "",
            "requested_qty": qty_wanted,
            "est_unit_cost": round(cost, 4),
            "est_total": centavos(cost * qty_wanted),
            "preferred_supplier": suppliers.get(material.get("supplier_id")) or "",
            "preferred_supplier_id": material.get("supplier_id")
            if material.get("supplier_id") in suppliers else None,
            "budget_category": "Raw materials" if material_category(material) == "raw"
                               else "Packaging",
            "remark": (line.get("note") or "").strip(),
            "approved_qty": None,
            "received_qty": None,
            "status": "Pending",
            "note": (line.get("note") or "").strip(),
            "qr_token": None,
            "po_id": None,
            "po_no": "",
        })
    req = db.insert("purchase_requests", {
        "type": "production",
        "pr_no": purchasing.next_pr_no(),
        "requestor_id": int(requestor_id),
        "requested_by_name": requestor.get("name") or "",
        "department": "Production",
        "purpose": (reason or "").strip(),
        "date_requested": today_iso(),
        "product_id": int(product_id),
        "product_name": product.get("name") if product else None,
        "qty": _to_float(qty),
        "reason": (reason or "").strip(),
        "needed_by": (needed_by or "").strip(),
        "urgency": urgency or "Normal",
        "status": "Pending Approval",
        "remarks": (remarks or "").strip(),
        "notes": (remarks or "").strip(),
        "total_estimated": round(sum(it["est_total"] for it in items), 2),
        "items": items,
        "created_at": now_iso(),
    })
    notify_team(["admin"], "New production request %s awaiting the Admin's check — %s."
                % (req["pr_no"], (reason or "no reason given")[:80]),
                link="/approvals/%d" % req["id"], admins=False)
    return req


def decided_qty(item, decision, action="approve"):
    """The quantity an approver allows for one request line: the typed
    quantity, the requested (or earlier approved) one when left blank, or 0
    when the line or the whole request is rejected."""
    if action == "reject" or decision.get("reject"):
        return 0
    default = item.get("approved_qty")
    if default in (None, ""):
        default = item.get("requested_qty", 0)
    default = _to_float(default)
    raw = decision.get("approved_qty")
    if raw is None or str(raw).strip() == "":
        approved = default
    else:
        approved = max(0.0, _to_float(raw, default))
    return int(approved) if float(approved).is_integer() else approved


@db.atomic
def apply_decision(request_id, decisions, remarks, action, decider_id=None):
    """Apply an approval decision.

    ``decisions``: {item_id: {"reject": bool, "approved_qty": str|None}}.
    ``action``: 'approve' | 'revise' | 'reject'.  No stock changes here.
    Returns the updated request (or None)."""
    req = db.get("purchase_requests", request_id)
    if not req:
        return None
    items = req.get("items", [])
    any_ordered = False
    any_revised = False

    for it in items:
        requested = _to_float(it.get("requested_qty", 0))
        approved = decided_qty(it, decisions.get(it["item_id"], {}), action)
        it["approved_qty"] = approved
        if approved and approved > 0:
            it["status"] = "Ordered"
            any_ordered = True
            if approved != requested:
                any_revised = True
        else:
            it["status"] = "Rejected"

    if not any_ordered:
        status = "Rejected"
    elif any_revised or action == "revise":
        status = "Revised"
    else:
        status = "Approved"

    req = db.update("purchase_requests", request_id, {
        "items": items,
        "status": status,
        "remarks": (remarks or "").strip(),
        "decided_by": decider_id,
        "decided_at": now_iso(),
    })
    notify(req.get("requestor_id"),
           "Your purchase request %s was %s." % (req.get("pr_no") or "#%d" % request_id, status.lower()),
           link="/requests/%d" % request_id)
    return req


# --- Internal sales requests (finished-goods release) ----------------------
def whole_qty(value, name):
    """Pieces of a product, typed on a form -> (number, error): finished goods
    are sold, returned and counted by the whole piece."""
    qty = _to_float(value)
    if qty <= 0 or qty != int(qty):
        return 0.0, "%s: enter the quantity as a whole number above zero." % (name or "Product")
    return qty, too_large(qty)


@db.atomic
def create_sales_request(requestor_id, product_id, qty, remarks=""):
    product = db.get("products", product_id)
    if not product:
        return None, "Product not found."
    if not_sold_anymore(product):
        return None, not_sold_anymore(product)
    qty, err = whole_qty(qty, product.get("name"))
    if err:
        return None, err
    req = db.insert("sales_requests", {
        "product_id": int(product_id),
        "product_name": product.get("name"),
        "product_unit": product.get("unit"),
        "qty": qty,
        "requestor_id": int(requestor_id),
        "requestor_name": user_name(requestor_id),
        "status": "Pending Approval",
        "remarks": (remarks or "").strip(),
        "created_at": now_iso(),
    })
    notify_admins("New sales request #%d awaiting approval." % req["id"],
                link="/sales/")
    return req, None


@db.atomic
def decide_sales_request(request_id, decision, remarks, decider_id=None):
    """Approve or reject a request that still waits.  Returns (request, error)."""
    req = db.get("sales_requests", request_id)
    if not req:
        return None, "Sales request not found."
    if decision not in ("approve", "reject"):
        return None, "Choose approve or reject."
    if req.get("status") != "Pending Approval":
        # Approving a fulfilled one again would release its goods twice.
        return None, "Sales request #%d is already %s." % (request_id, (req.get("status") or "decided").lower())
    status = "Approved" if decision == "approve" else "Rejected"
    req = db.update("sales_requests", request_id, {
        "status": status,
        "remarks": (remarks or req.get("remarks") or "").strip(),
        "decided_by": decider_id,
    })
    notify(req.get("requestor_id"),
           "Your sales request #%d was %s." % (request_id, status.lower()),
           link="/sales/")
    if status == "Approved":
        notify_role("production_head",
                    "Sales request #%d approved — ready to fulfil." % request_id,
                    link="/sales/")
    return req, None


@db.atomic
def fulfil_sales_request(request_id, user_id=None):
    req = db.get("sales_requests", request_id)
    if not req:
        return False, "Sales request not found."
    if req.get("status") != "Approved":
        return False, "Only approved requests can be fulfilled."
    qty = _to_float(req.get("qty"))
    stock = current_stock("product", req.get("product_id"))
    if qty > stock:
        return False, ("Cannot fulfil: only %g %s in stock (need %g)."
                       % (stock, req.get("product_unit") or "", qty))
    adjust_stock("product", req.get("product_id"), -qty, "sold",
                 reference_id=request_id, user_id=user_id)
    db.update("sales_requests", request_id,
              {"status": "Fulfilled", "fulfilled_by": user_id})
    notify(req.get("requestor_id"),
           "Your sales request #%d has been fulfilled." % request_id,
           link="/sales/")
    return True, "Sales request #%d fulfilled." % request_id


# --- Customer sales orders (invoice / payment / delivery / return) ---------
@db.atomic
def create_sales_order(customer_id, lines, discount=0.0, remarks="", user_id=None):
    """lines: list of {product_id, qty, unit_price}; a blank price is the
    product's own.  Creates a Pending order (no stock movement until
    confirmed)."""
    customer = db.get("customers", customer_id)
    if not customer:
        return None, "Customer not found."
    items = []
    subtotal = 0.0
    for line in lines:
        product = db.get("products", line.get("product_id"))
        if not product:
            return None, "Choose the product for every line."
        qty, err = whole_qty(line.get("qty"), product.get("name"))
        if err:
            return None, err
        if not_sold_anymore(product):
            return None, not_sold_anymore(product)
        typed = line.get("unit_price")
        blank = typed is None or str(typed).strip() == ""
        price = _to_float(product.get("price") if blank else typed, None)
        if price is None or price < 0:
            return None, "%s: enter the price as a number, 0 or more." % product.get("name")
        line_total = centavos(qty * price)
        if too_large(price, line_total):
            return None, too_large(price, line_total)
        subtotal = round(subtotal + line_total, 2)
        items.append({
            "product_id": product["id"],
            "name": product.get("name"),
            "qty": qty,
            "unit_price": price,
            "line_total": line_total,
        })
    if not items:
        return None, "Add at least one product line."
    discount = _to_float(discount or 0, -1.0)
    if discount < 0:
        return None, "Enter the discount as an amount, 0 or more."
    if discount > subtotal + 0.005:
        return None, "The discount (%s) is more than the order (%s)." % (fmt_peso(discount), fmt_peso(subtotal))
    total = round(max(0.0, subtotal - discount), 2)
    order = db.insert("sales_orders", {
        "customer_id": int(customer_id),
        "customer_name": customer.get("name"),
        "status": "Pending",
        "order_date": now_iso(),
        "subtotal": subtotal,
        "discount": discount,
        "total": total,
        "payment_status": "Paid" if total <= 0 else "Unpaid",
        "remarks": (remarks or "").strip(),
        "created_by": user_id,
        "items": items,
    })
    notify_role("customer_service_admin", "Sales order #%d created for %s." %
                (order["id"], customer.get("name")), link="/orders/%d" % order["id"])
    return order, None


@db.atomic
def confirm_sales_order(order_id, user_id=None):
    """Deduct finished goods for every line and mark the order Confirmed."""
    order = db.get("sales_orders", order_id)
    if not order:
        return False, "Order not found."
    if order.get("status") != "Pending":
        return False, "Only pending orders can be confirmed."
    # Aggregate demand per product so duplicate lines are checked against stock
    # together (otherwise each line could pass the check independently).
    required = {}
    for it in order.get("items", []):
        pid = it.get("product_id")
        required[pid] = required.get(pid, 0.0) + _to_float(it.get("qty"))
    for pid, need in required.items():
        if need > current_stock("product", pid):
            product = db.get("products", pid)
            return False, ("Cannot confirm: not enough stock of %s."
                           % (product.get("name") if product else pid))
    for pid, need in required.items():
        adjust_stock("product", pid, -need, "sold",
                     reference_id=order_id, user_id=user_id)
    db.update("sales_orders", order_id, {"status": "Confirmed"})
    return True, "Order #%d confirmed and stock released." % order_id


@db.atomic
def record_payment(order_id, amount, method="Cash", reference="", user_id=None):
    order = db.get("sales_orders", order_id)
    if not order:
        return False, "Order not found."
    amount = round(_to_float(amount), 2)
    if amount <= 0:
        return False, "Payment amount must be positive."
    owed = order_balance(order)
    if amount > owed + 0.005:
        return False, ("Order #%d is paid already: nothing is owed on it." % order_id if owed <= 0.005 else
                       "Only %s is still owed on order #%d." % (fmt_peso(owed), order_id))
    db.insert("payments", {
        "sales_order_id": int(order_id),
        "amount": amount,
        "method": method,
        "reference": (reference or "").strip(),
        "paid_at": now_iso(),
        "recorded_by": user_id,
    })
    # From the balance, which is rounded: 10.85 + 21.70 + 75.96 is a hair below 108.51.
    pstatus = "Paid" if order_balance(order) <= 0.005 else "Partial"
    db.update("sales_orders", order_id, {"payment_status": pstatus})
    return True, "Payment of %.2f recorded (%s)." % (amount, pstatus)


def order_paid_amount(order_id):
    return round(sum(_to_float(p.get("amount"))
                     for p in db.query("payments", sales_order_id=int(order_id))), 2)


# An order counts as a sale once it is confirmed.
SOLD_ORDERS = ("Confirmed", "Delivered")


def order_balance(order, paid=None):
    """What is still owed on one order, never below zero: money paid on one
    order doesn't settle another."""
    paid = order_paid_amount(order["id"]) if paid is None else paid
    return round(max(0.0, _to_float(order.get("total")) - paid), 2)


def customer_sales():
    """(outstanding, {customer id: total of the confirmed orders})."""
    paid, spend, owed = {}, {}, 0.0
    for p in db.read("payments"):
        paid[p.get("sales_order_id")] = paid.get(p.get("sales_order_id"), 0.0) + _to_float(p.get("amount"))
    for o in db.read("sales_orders"):
        if o.get("status") in SOLD_ORDERS:
            owed += order_balance(o, paid.get(o["id"], 0.0))
            spend[o.get("customer_id")] = round(spend.get(o.get("customer_id"), 0.0) + _to_float(o.get("total")), 2)
    return round(owed, 2), spend


@db.atomic
def create_delivery(order_id, scheduled_date="", driver="", address="",
                    user_id=None):
    order = db.get("sales_orders", order_id)
    if not order:
        return None, "Order not found."
    if order.get("status") != "Confirmed":
        return None, ("Confirm the order first: that takes its products out of stock."
                      if order.get("status") == "Pending" else
                      "Order #%d is %s: there is nothing to deliver." % (order_id, (order.get("status") or "").lower()))
    scheduled_date, err = check_day(scheduled_date, "the delivery date")
    if err:
        return None, err
    delivery = db.insert("deliveries", {
        "sales_order_id": int(order_id),
        "customer_name": order.get("customer_name"),
        "status": "Scheduled",
        "scheduled_date": scheduled_date,
        "driver": (driver or "").strip(),
        "address": (address or "").strip(),
        "delivered_at": None,
        "confirmed_by_customer": False,
        "notes": "",
        "created_by": user_id,
    })
    notify_role("customer_service_admin", "Delivery #%d scheduled for order #%d." %
                (delivery["id"], order_id), link="/deliveries/")
    return delivery, None


@db.atomic
def update_delivery(delivery_id, status=None, driver=None, scheduled_date=None,
                    confirmed=None, notes=None, runs=None):
    """Change a delivery.  ``runs``: ids of the packing runs it brought, when
    the form asked.  Returns (delivery, error)."""
    import packing_service                    # (it imports this module)
    delivery = db.get("deliveries", delivery_id)
    if not delivery:
        return None, "Delivery not found."
    order = db.get("sales_orders", delivery.get("sales_order_id"))
    changes = {}
    if status and status != delivery.get("status"):
        if status not in DELIVERY_STATUSES:
            return None, "Choose the status from the list."
        if delivery.get("status") == "Delivered":
            return None, "Delivery #%d was delivered: that can't be changed back." % delivery_id
        if status == "Delivered" and order and order.get("status") == "Pending":
            return None, "Order #%d is not confirmed yet, so nothing has left the stock. Confirm it first." % order["id"]
        if delivery.get("status") == "Cancelled" and order and order.get("status") == "Delivered":
            return None, "Order #%d is delivered: there is nothing to deliver." % order["id"]
        changes["status"] = status
        if status == "Delivered":
            changes["delivered_at"] = now_iso()
            if order and runs is None:
                changes["run_ids"] = packing_service.runs_brought(order, delivery_id)
            elif order:
                changes["run_ids"] = [r["id"] for r in packing_service.runs_to_arrive(order) if str(r["id"]) in runs]
                if not changes["run_ids"]:
                    return None, "Choose the packing runs that delivery #%d brought." % delivery_id
    if driver is not None:
        changes["driver"] = driver.strip()
    if scheduled_date is not None:
        changes["scheduled_date"] = scheduled_date
    if confirmed is not None:
        changes["confirmed_by_customer"] = bool(confirmed)
    if notes is not None:
        changes["notes"] = notes.strip()
    delivery = db.update("deliveries", delivery_id, changes)
    if order and changes.get("status") in ("Delivered", "Cancelled"):
        packing_service.finish_order(order)
    return delivery, None


@db.atomic
def process_return(order_id, product_id, qty, reason, user_id=None, source=""):
    """``source``: where the pieces were (packing_service.RETURN_SOURCES), blank
    when the form didn't have to ask.  Returns (return, error)."""
    import packing_service                    # (it imports this module)
    order = db.get("sales_orders", order_id)
    if not order:
        return None, "Order not found."
    if order.get("status") not in SOLD_ORDERS:
        return None, "Only confirmed/delivered orders can have returns."
    lines = [it for it in order.get("items", []) if int(it.get("product_id")) == int(product_id)]
    if not lines:
        return None, "That product is not on this order."
    qty, err = whole_qty(qty, lines[0].get("name"))
    if err:
        return None, err
    sold = sum(_to_float(it.get("qty")) for it in lines)    # it may be on two lines
    already = sum(_to_float(r.get("qty"))
                  for r in db.query("returns", sales_order_id=int(order_id))
                  if int(r.get("product_id")) == int(product_id))
    if qty > sold - already:
        return None, ("Cannot return more than was sold (%g remaining)."
                      % (sold - already))
    came, err = packing_service.take_back(order, int(product_id), qty, source)
    if err:
        return None, err
    product = db.get("products", product_id)
    ret = db.insert("returns", {
        "sales_order_id": int(order_id),
        "product_id": int(product_id),
        "product_name": product.get("name") if product else None,
        "qty": qty,
        "reason": (reason or "").strip(),
        "status": "Received",
        "created_at": now_iso(),
        "handled_by": user_id,
        **came,
    })
    if came["restocked_qty"] > 0:
        adjust_stock("product", product_id, came["restocked_qty"], "returned",
                     reference_id=order_id, user_id=user_id)
    # They may have been all the order still waited for.
    packing_service.finish_order(order)
    return ret, None


# --- Shared reporting helpers ---------------------------------------------
def low_stock_materials():
    out = []
    for m in db.read("raw_materials"):
        reorder = _to_float(m.get("reorder_level", 0))
        stock = _to_float(m.get("stock_qty", 0))
        if reorder > 0 and stock <= reorder:
            out.append(m)
    return out


def is_low(material):
    reorder = _to_float(material.get("reorder_level", 0))
    stock = _to_float(material.get("stock_qty", 0))
    return reorder > 0 and stock <= reorder


# --- AI snapshot persistence (AI_Forecasts / AI_Recommendations tables) -----
def save_ai_forecasts(cards):
    """Persist the latest demand-forecast batch (replaces the prior snapshot)."""
    rows = []
    for i, c in enumerate(cards, start=1):
        rows.append({
            "id": i, "product_id": c.get("product_id"),
            "product_name": c.get("product_name"), "generated_at": now_iso(),
            "horizon_weeks": len(c.get("forecast", [])), "model": c.get("model"),
            "forecast": c.get("forecast"), "future_labels": c.get("future_labels"),
        })
    db.write("ai_forecasts", rows)


def save_ai_recommendations(recs):
    """Persist the latest AI recommendations (replaces the prior snapshot)."""
    rows = []
    for i, r in enumerate(recs, start=1):
        row = dict(r)
        row["id"] = i
        row["generated_at"] = now_iso()
        row["acted_on"] = False
        rows.append(row)
    db.write("ai_recommendations", rows)


# ===========================================================================
#  MODULE 1 - RECEIVING AREA, then INSPECTION & CLEANING
# ===========================================================================
# Part 1 (Receiving Team Head): a delivery arrives -> it is recorded once,
#   with every box / crate logged with its item and quantity (kg for ginger,
#   pieces for lemon, units for bottles) -> each box gets its own QR label
#   carrying the code, item, quantity and delivery details -> the production
#   team is notified that boxes are waiting at the Receiving Area.
# Part 2 (inspection & cleaning): the box is scanned, cleaned and checked,
#   and its content is split into USABLE / CAN'T BE USED / DAMAGED.  The
#   decision is Accepted, Rejected or Hold (pending test / document / QA).
#   Only the usable quantity of an accepted box joins stock; the rest goes
#   to the damage ledger with its reason.
# Every box keeps its own stage so stock can be located at any moment.

BOX_STAGES = ["Receiving Area", "Storage Area", "Production Area", "Consumed"]
# The order a box moves through the site — drawn as a track on its page.
BOX_TRACK = ["Received", "Inspected & cleaned", "Storage Area",
             "Production Area", "Consumed"]

BOX_AWAITING = "Awaiting Inspection"
BOX_HOLD = "On Hold"
BOX_ACCEPTED = "Accepted"
BOX_REJECTED = "Rejected"

ACCEPTANCE = ["Accepted", "Rejected", "Hold"]
PACKAGING_CONDITIONS = ["Good / intact", "Slightly dented / torn",
                        "Wet / soiled", "Badly damaged"]
INSPECTION_RESULTS = ["Pass", "Fail", "Not applicable"]
COA_RESULTS = ["Complete", "Incomplete", "Not required"]
SAMPLING_RESULTS = ["Passed", "Failed", "Pending result", "Not required"]

# --- SOP AFP-WH-SOP-001 "Receiving of Materials" ---------------------------
# The delivery record is the Material Receiving Report (AFP-WH-FRM-001); each
# box inspection fills the Incoming Material Inspection Checklist
# (AFP-WH-FRM-002); every box put on HOLD or REJECTED gets a Nonconforming
# Material Hold / Rejection Report (AFP-WH-FRM-003).  A receipt is closed
# only after the SOP's Quick Control Check.
# Header of the paper Raw Materials Receiving and Inspection Report — blank on
# the client's current form; fill these in once the document is registered.
RIR_DOC_NO = ""
RIR_REVISION = ""
RIR_EFFECTIVE_DATE = ""
RECEIVING_OPEN = "Open"
RECEIVING_FOR_CLOSING = "For Closing"
RECEIVING_CLOSED = "Completed"
DOCS_CHECKED = ["Approved PO", "Delivery Receipt", "Certificate of Analysis"]
CONTROL_CHECKS = [
    ("po_dr", "PO and DR checked"),
    ("qty_counted", "Actual quantity counted / weighed"),
    ("quality_inspected", "Quality and packaging inspected"),
    ("lot_dates", "Lot / batch and dates recorded, if applicable"),
    ("status_label", "Status label applied (Accepted / Hold / Rejected)"),
    ("records_done", "MRR and inspection records completed"),
    ("inventory_stored", "Inventory updated and materials stored / segregated"),
]
CONTROL_ANSWERS = ["Yes", "No", "N/A"]
# (key, inspection point, acceptable requirement / check)
INSPECTION_POINTS = [
    ("identity", "Item identity",
     "Matches PO, approved specification, and label"),
    ("quantity", "Quantity / weight",
     "Actual count or weight verified against PO / DR"),
    ("packaging", "Packaging integrity",
     "Clean, sealed, intact; no tears, leaks, or tampering"),
    ("cleanliness", "Cleanliness",
     "No visible dirt, foreign matter, or contamination"),
    ("pest", "Pest / infestation",
     "No insects, droppings, webbing, or pest damage"),
    ("odor", "Odor / appearance",
     "Normal for material; no off-odor, mold, or spoilage"),
    ("lot", "Lot / batch traceability",
     "Lot or batch number is present and legible"),
    ("dates", "Date marking",
     "MFG / expiry / best-before checked, if applicable"),
    ("coa", "COA / documents",
     "Required COA or supporting documents available"),
    ("transport", "Storage / transport",
     "Transport and temperature conditions acceptable, if applicable"),
    ("test", "Moisture / other test",
     "Within approved specification; record result if tested"),
]
# Packaging & supplies (jars, bottles, seals, pouches, labels, boxes, tape;
# cleaning and production supplies; office supplies) are checked with a
# shorter list: no odor, temperature or lab test, plus a defects check.
# DRAFT for the client's QA to confirm — based on AFP-WH-FRM-002.
SUPPLY_INSPECTION_POINTS = [
    ("identity", "Item identity",
     "Right item, size and specification — matches PO and label"),
    ("quantity", "Quantity",
     "Actual count verified against PO / DR"),
    ("packaging", "Packaging integrity",
     "Cartons sealed and intact; not crushed, torn or wet"),
    ("cleanliness", "Cleanliness",
     "Clean; no dust, dirt or foreign matter (food-contact items)"),
    ("defects", "Defects",
     "No cracks, chips, leaks or misprints; caps and lids fit"),
    ("pest", "Pest / infestation",
     "No insects, droppings or pest damage in the cartons"),
    ("lot", "Lot / batch traceability",
     "Lot or batch number present and legible, if any"),
    ("dates", "Expiry (cleaning chemicals)",
     "Expiry date checked for chemicals; N/A for other items"),
    ("coa", "Food-grade certificate / documents",
     "Food-grade certificate for food-contact packaging; other documents if required"),
]

# The inspection lanes: how a received box is checked depends on what is in
# it.  Honey containers have their own check (moisture, appearance) under
# Honey Inspection.
LANE_RAW, LANE_SUPPLIES = "raw", "supplies"
INSPECTION_LANES = {
    LANE_RAW: {"label": "Raw Material Inspection", "short": "Raw materials",
               "endpoint": "receiving.inspection", "categories": ("raw",),
               "points": INSPECTION_POINTS,
               "form": "Incoming Material Inspection Checklist"},
    LANE_SUPPLIES: {"label": "Packaging & Supplies Check", "short": "Packaging & supplies",
                    "endpoint": "receiving.inspection_supplies",
                    "categories": ("packaging", "cleaning", "office"),
                    "points": SUPPLY_INSPECTION_POINTS,
                    "form": "Packaging & Supplies Inspection Checklist"},
}


def lane_for_material(material):
    """'raw' for raw materials, 'supplies' for packaging, cleaning / production
    and office supplies."""
    cat = material_category(material or {})
    return LANE_SUPPLIES if cat in INSPECTION_LANES[LANE_SUPPLIES]["categories"] else LANE_RAW


def lane_for_box(box):
    """The lane a box is (or was) inspected in."""
    if box.get("checklist_lane") in INSPECTION_LANES:
        return box["checklist_lane"]
    # Inspected before the lanes existed: it used the full checklist.
    if "test" in (box.get("checklist") or {}) or "odor" in (box.get("checklist") or {}):
        return LANE_RAW
    return lane_for_material(db.get("raw_materials", box.get("material_id")) or {})


def points_for_box(box):
    return INSPECTION_LANES[lane_for_box(box)]["points"]


CHECK_RESULTS = ["Pass", "Fail", "N/A"]
NC_TYPES = ["Quantity shortage / overage", "Wrong item / specification",
            "Damaged packaging", "Contamination / pest",
            "Expired / near expiry", "Missing / invalid documents",
            "Failed test result"]
# The type of nonconformity a failed checklist point suggests.
NC_TYPE_FOR_POINT = {
    "identity": NC_TYPES[1], "quantity": NC_TYPES[0], "packaging": NC_TYPES[2],
    "cleanliness": NC_TYPES[3], "pest": NC_TYPES[3], "odor": NC_TYPES[3],
    "dates": NC_TYPES[4], "coa": NC_TYPES[5], "test": NC_TYPES[6],
    "defects": NC_TYPES[2],
}
NC_CONTAINMENT = ["Tagged HOLD / REJECT", "Segregated in designated area",
                  "Production use blocked", "Supplier notified"]
# The SOP's exception rule: identify, segregate and block — always.
_NC_CONTAINMENT_REQUIRED = NC_CONTAINMENT[:3]
# (key, disposition, releases the box's usable quantity to stock?)
NC_DISPOSITIONS = [
    ("release", "Release — meets requirements after evaluation", True),
    ("conditional", "Conditional acceptance", True),
    ("rework", "Rework / sort", True),
    ("return", "Return to supplier", False),
    ("replace", "Replace material", False),
    ("credit", "Credit / refund", False),
    ("dispose", "Dispose", False),
]
NC_DISPOSITION_LABELS = {k: label for k, label, _ in NC_DISPOSITIONS}
NC_RELEASES = {k for k, _, releases in NC_DISPOSITIONS if releases}
NC_NEEDS_JUSTIFICATION = {"conditional", "rework"}
NCR_OPEN = "Open"
NCR_DISPOSITIONED = "Dispositioned"
NCR_CLOSED = "Closed"

# Statuses written by earlier versions of the system.
_LEGACY_BOX_STATUS = {"Pending Check": BOX_AWAITING, "Checked": BOX_ACCEPTED,
                      "Stored": BOX_ACCEPTED, "Released": BOX_ACCEPTED,
                      "Consumed": BOX_ACCEPTED}
_LEGACY_STAGE = {"Storage": "Storage Area",
                 "Production Floor": "Production Area"}


def box_status(box):
    status = box.get("status")
    return _LEGACY_BOX_STATUS.get(status, status)


def box_stage(box):
    stage = box.get("stage")
    return _LEGACY_STAGE.get(stage, stage)


# --- Batch numbers (lot / batch traceability) -------------------------------
# Every item received gets a batch no. of its own, made by the system:
# ITEM-YEAR-MONTH-NNN, e.g. GINGER-2026-11-001 — a running number per item
# and month.  All boxes of the same item in the same delivery share it (one
# batch per delivery and item; a different supplier lot makes another).  It
# is kept in each box's ``lot_no`` and printed on the QR label, the box
# page, the receiving and inspection reports, and Batches & Expiry.
EXPIRING_SOON_DAYS = 30
# A Supplies IN for this reason is new stock that did not come through
# receiving — it starts a batch of its own (see assets_service).
NEW_STOCK_REASON = "Delivery / purchase"


def batch_prefix(name):
    """'Ginger' -> 'GINGER'; 'Square Bottle 300 mL' -> 'SQUAREB300ML'."""
    clean = re.sub(r"\([^)]*\)", " ", name or "")
    words = [w for w in re.split(r"[^0-9A-Za-z]+", clean.upper()) if w]
    if not words:
        return "ITEM"
    full = "".join(words)
    if len(full) <= 14:
        return full
    # Long names: the first word, then initials — sizes (a number and the
    # short unit after it, e.g. 300 ML) kept whole.
    short = words[0]
    for i, w in enumerate(words[1:], start=1):
        after_number = any(ch.isdigit() for ch in words[i - 1]) and len(w) <= 3
        short += w if any(ch.isdigit() for ch in w) or after_number else w[0]
    return short[:20]


def _all_batch_numbers():
    """Every batch no. given so far: receiving boxes and stock taken IN by hand."""
    nos = [b.get("lot_no") or "" for b in db.read("receiving_boxes")]
    nos += [mv.get("batch_no") or "" for mv in db.read("stock_movements")
            if mv.get("batch_new")]
    return nos


def _batch_numbers_used(prefix, ym, numbers=None):
    pattern = re.compile(r"^%s-%s-(\d+)$" % (re.escape(prefix), re.escape(ym)))
    used = []
    for no in (_all_batch_numbers() if numbers is None else numbers):
        m = pattern.match(no)
        if m:
            used.append(int(m.group(1)))
    return used


def next_batch_no(name, on_date=None, skip=0, numbers=None):
    """The next batch no. for an item received on ``on_date`` (``skip``
    looks further ahead, for a preview of several new batches; ``numbers``
    reuses one read of the batch nos. given so far)."""
    on = (on_date or today_iso())[:7]          # YYYY-MM
    prefix = batch_prefix(name)
    n = max(_batch_numbers_used(prefix, on, numbers) or [0]) + 1 + skip
    return "%s-%s-%03d" % (prefix, on, n)


def planned_batch_numbers(names, on_date=None):
    """The batch nos. a delivery would get, one per item name in order
    (repeats of an item share its batch) — for the receive form's preview."""
    out, given, extra = [], {}, {}
    for name in names:
        key = (name or "").strip().lower()
        if key not in given:
            prefix = batch_prefix(name)
            given[key] = next_batch_no(name, on_date, skip=extra.get(prefix, 0))
            extra[prefix] = extra.get(prefix, 0) + 1
        out.append(given[key])
    return out


def box_token(box_id):
    return "RB-%d" % int(box_id)


def container_token(container_id):
    return "HC-%d" % int(container_id)


def packing_token(run_id):
    return "PK-%d" % int(run_id)


def _next_ref(prefix, collection, field="ref_no"):
    """Sequential human reference like RCV-2026-0007 (per calendar year)."""
    year = date.today().year
    stem = "%s-%d-" % (prefix, year)
    highest = 0
    for row in db.read(collection):
        value = str(row.get(field) or "")
        if value.startswith(stem):
            try:
                highest = max(highest, int(value[len(stem):]))
            except ValueError:
                continue
    return "%s%04d" % (stem, highest + 1)


def supplier_approved(supplier):
    """SOP section 6: materials come only from suppliers on the Approved
    Supplier List.  Own harvest / walk-in (no supplier) is an "other
    authorized source" and needs no approval."""
    return bool(supplier and supplier.get("approved"))


@db.atomic
def set_supplier_approval(supplier_id, approved, user_id):
    """Put a supplier on (or take it off) the Approved Supplier List."""
    supplier = db.get("suppliers", supplier_id)
    if not supplier:
        return None, "Supplier not found."
    return db.update("suppliers", supplier_id, {
        "approved": bool(approved),
        "approved_by": user_id if approved else None,
        "approved_at": now_iso() if approved else None,
    }), None


@db.atomic
def create_receiving_batch(supplier_id, received_date, user_id,
                           delivery_ref="", remarks="", po_no="", po_id=None,
                           supplier_name="", received_time="", delivered_by="",
                           vehicle_plate="", receiving_area="",
                           supplier_contact="", docs_checked=None,
                           docs_other="", discrepancies=None, or_no="",
                           ar_no="", save=True):
    """Open a delivery record — the Material Receiving Report (MRR).  Boxes
    are added to it next.  With ``save=False`` the record is only built
    (for the receive form's preview)."""
    supplier = db.get("suppliers", supplier_id) if supplier_id else None
    if supplier and not (supplier_contact or "").strip():
        supplier_contact = " · ".join(p for p in (supplier.get("contact_person"),
                                                  supplier.get("phone")) if p)
    batch = {
        "ref_no": _next_ref("MRR", "receiving_batches"),
        "supplier_id": int(supplier_id) if supplier_id else None,
        "supplier_name": supplier.get("name") if supplier
                         else (supplier_name or "Walk-in / own harvest"),
        "supplier_contact": (supplier_contact or "").strip(),
        "po_id": po_id,
        "po_no": (po_no or "").strip(),
        "delivery_ref": (delivery_ref or "").strip(),
        # Official receipt and acknowledgement receipt numbers; each of the
        # three documents (DR, OR, AR) may have a picture / PDF on file.
        "or_no": (or_no or "").strip()[:40],
        "ar_no": (ar_no or "").strip()[:40],
        "received_date": received_date or today_iso(),
        "received_time": (received_time or "").strip()
                         or datetime.now().strftime("%H:%M"),
        "delivered_by": (delivered_by or "").strip(),
        "vehicle_plate": (vehicle_plate or "").strip(),
        "receiving_area": (receiving_area or "").strip() or "Receiving Area",
        "docs_checked": [d for d in (docs_checked or []) if d in DOCS_CHECKED],
        "docs_other": (docs_other or "").strip(),
        "received_by": user_id,
        "status": RECEIVING_OPEN,
        "remarks": (remarks or "").strip(),
        # Shortages, overages and items not on the PO, found at receipt.
        "discrepancies": list(discrepancies or []),
        "inventory_updated_by": None,
        "inventory_updated_at": None,
        "control_check": {},
        "closed_by": None,
        "box_count": 0,
        "total_declared": 0.0,
        "total_good": 0.0,
        "total_unusable": 0.0,
        "total_damaged": 0.0,
        "checked_by_name": "",
        "approved_by_name": "",
        "created_at": now_iso(),
        "closed_at": None,
    }
    if not save:
        return batch
    batch = db.insert("receiving_batches", batch)
    return batch


def box_count(value, what="boxes"):
    """How many boxes or containers were typed -> (number, error).  The form
    takes 1 to 100 a line; another number is refused, never changed."""
    if value in (None, ""):
        return 1, None
    number = _to_float(value, -1.0)
    if number != int(number) or not 1 <= number <= 100:
        return 0, "Enter how many %s came: a whole number from 1 to 100." % what
    return int(number), None


def _po_line_for(batch, material):
    """The line of the delivery's purchase order an item added later fills:
    the one with that item still to come, else the first with that item."""
    import purchasing_service as pur
    po = db.get("purchase_orders", batch.get("po_id")) if batch.get("po_id") else None
    lines = [l for l in pur.lines_to_receive(po) if l.get("material_id") == material["id"]] \
        if po else []
    open_lines = [l for l in lines if l["remaining"] > 0]
    return (open_lines or lines or [{}])[0].get("line_no")


@db.atomic
def add_receiving_box(batch_id, material_id, declared_qty, user_id,
                      location="Receiving Area", count=1, lot_no="",
                      expiry_date="", packaging_condition="",
                      temperature_c=None, po_line_no=None):
    """Add ``count`` boxes of one item to a delivery, each with a QR code.
    ``po_line_no`` ties them to a line of the delivery's purchase order; left
    out, a box added later joins the line that ordered its item."""
    batch = db.get("receiving_batches", batch_id)
    if not batch:
        return [], "Delivery not found."
    if batch.get("status") not in (RECEIVING_OPEN, RECEIVING_FOR_CLOSING):
        return [], "This delivery is already closed."
    material = db.get("raw_materials", material_id)
    if not material:
        return [], "Choose the item that arrived."
    if not is_purchasable(material):
        return [], "%s is made in the plant, so it can't come with a delivery." % material.get("name")
    declared = _to_float(declared_qty)
    if declared <= 0:
        return [], "The quantity per box must be greater than zero."
    count, problem = box_count(count)
    expiry_date, bad_day = check_day(expiry_date, "the expiry date")
    problem = problem or bad_day or too_large(declared)
    if problem:
        return [], problem
    if po_line_no is None:
        po_line_no = _po_line_for(batch, material)
    temp = None
    if temperature_c not in (None, ""):
        temp = _to_float(temperature_c, None)

    siblings = db.query("receiving_boxes", batch_id=int(batch_id))
    existing = len(siblings)
    # One batch no. per delivery and item (and supplier lot, if one was given).
    supplier_lot = (lot_no or "").strip()
    same = [b for b in siblings if b.get("material_id") == material["id"]
            and b.get("lot_no") and (b.get("supplier_lot") or "") == supplier_lot]
    batch_no = same[0]["lot_no"] if same else next_batch_no(
        material.get("name"), batch.get("received_date"))
    created = []
    for i in range(count):
        box = db.insert("receiving_boxes", {
            "batch_id": int(batch_id),
            "box_code": "",
            "seq": existing + i + 1,
            "material_id": material["id"],
            "material_name": material.get("name"),
            "unit": material.get("unit"),
            "po_id": batch.get("po_id") if po_line_no else None,
            "po_line_no": po_line_no,
            "counted_by_box": True,
            "track_mode": material.get("track_mode") or "weight",
            "declared_qty": declared,
            "lot_no": batch_no,               # our batch no. (made by the system)
            "supplier_lot": supplier_lot,     # the supplier's own lot no., if given
            "expiry_date": expiry_date,
            "mfg_date": "",
            "packaging_condition": (packaging_condition or "").strip(),
            "temperature_c": temp,
            "good_qty": None,
            "unusable_qty": 0.0,
            "unusable_reason": "",
            "damaged_qty": 0.0,
            "damage_reason": "",
            "cleaned": False,
            "visual_inspection": "",
            "coa_check": "",
            "sampling_test": "",
            "acceptance_status": "",
            "nonconformity": "",
            "action_taken": "",
            "verified_by_name": "",
            # Incoming Material Inspection Checklist (AFP-WH-FRM-002)
            "inspection_no": "",
            "visual_description": "",
            "checklist": {},
            "test_parameter": "",
            "test_spec": "",
            "test_result": "",
            "test_method": "",
            "checked_by": None,
            "checked_at": None,
            "status": BOX_AWAITING,
            "stage": "Receiving Area",
            "location": location,
            "released_to": "",
            "released_at": None,
            "received_by": user_id,
            "created_at": now_iso(),
        })
        box = db.update("receiving_boxes", box["id"],
                        {"box_code": box_token(box["id"])})
        created.append(box)
    _refresh_batch_totals(batch_id)
    return created, None


def _line_total(line):
    """Quantity per box x number of boxes for one line of the receive form."""
    return (_to_float(line.get("qty_per_box"))
            * max(1, int(_to_float(line.get("boxes"), 1))))


def _on_po_line(material, line, po_line):
    """What one line of the receive form counts for on its PO line, in the
    unit ordered: boxes, containers, or the weight."""
    unit, boxes = po_line.get("unit"), int(_to_float(line.get("boxes"), 1)) or 1
    if is_honey_material(material, po_line):
        return boxes * honey_po_qty({"net_weight_kg": line.get("qty_per_box")}, unit)
    return po_goods_qty(_line_total(line), (material or {}).get("unit") or unit, unit, boxes)


def _match_extras(po, clean):
    """An item added by hand that is on the purchase order after all fills the
    line that ordered it (see _po_line_for), after the lines sent with their
    number: the PO, the boxes and the MRR then say the same."""
    import purchasing_service as pur
    left = {l["line_no"]: l["remaining"] for l in pur.lines_to_receive(po)}
    for material, line, po_line in clean:
        if po_line:
            left[po_line["line_no"]] -= _on_po_line(material, line, po_line)
    out = []
    for material, line, po_line in clean:
        if not po_line and material:
            same = [it for it in po.get("items") or [] if it.get("material_id") == material["id"]]
            po_line = next((it for it in same if left[it["line_no"]] > 1e-9), same[0] if same else None)
            if po_line:
                left[po_line["line_no"]] -= _on_po_line(material, line, po_line)
        out.append((material, line, po_line))
    return out


def _po_discrepancies(po, clean, before=None):
    """SOP 5.3: shortages, overages and items not on the PO, written on the
    MRR when the delivery is recorded (``before``: what other deliveries
    brought before that one, for a delivery that gets more boxes later)."""
    import purchasing_service as pur
    got, stocked, extra = {}, {}, {}
    for material, line, po_line in clean:
        total = _line_total(line)
        if not po_line:
            key = (material.get("name"), material.get("unit") or "")
            extra[key] = extra.get(key, 0.0) + total
            continue
        no = po_line["line_no"]
        got[no] = got.get(no, 0.0) + _on_po_line(material, line, po_line)
        stocked[no] = stocked.get(no, 0.0) + total
    notes = []
    for l in pur.lines_to_receive(po, before):
        unit = l.get("unit") or ""
        qty = got.get(l["line_no"], 0.0)
        if l["remaining"] <= 0:
            if qty and l["unit_kind"] == "other" and not is_honey_material(None, l):
                qty, unit = stocked[l["line_no"]], l["stock_unit"]
            if qty:
                notes.append("PO line %d %s: nothing more expected, %s received (over by %s)."
                             % (l["line_no"], l.get("description"), fmt_qty(qty, unit), fmt_qty(qty, unit)))
            continue
        if qty and l["unit_kind"] == "other" and not is_honey_material(None, l):
            notes.append("PO line %d %s: %s ordered, %s received (two units: compare them by hand)."
                         % (l["line_no"], l.get("description"), fmt_qty(l["remaining"], unit),
                            fmt_qty(stocked[l["line_no"]], l["stock_unit"])))
            continue
        diff = round(qty - l["remaining"], 3)
        if not qty:
            notes.append("PO line %d %s: not in this delivery (%s still to come)."
                         % (l["line_no"], l.get("description"),
                            fmt_qty(l["remaining"], unit)))
        elif diff:
            notes.append("PO line %d %s: %s expected, %s received (%s by %s)."
                         % (l["line_no"], l.get("description"),
                            fmt_qty(l["remaining"], unit), fmt_qty(qty, unit),
                            "short" if diff < 0 else "over",
                            fmt_qty(abs(diff), unit)))
    if extra:
        notes.append("Not on the PO: %s." % "; ".join(
            "%s %s" % (name, fmt_qty(qty, unit)) for (name, unit), qty in extra.items()))
    return notes


def _short_box_note(box):
    return "Box %s %s: %s declared, %s counted at inspection (short by %s)." % (
        box.get("box_code"), box.get("material_name"),
        fmt_qty(box.get("declared_qty"), box.get("unit") or ""),
        fmt_qty(_to_float(box.get("declared_qty")) - _to_float(box.get("short_qty")),
                box.get("unit") or ""),
        fmt_qty(box.get("short_qty"), box.get("unit") or ""))


def _rewrite_discrepancies(batch_id):
    """The MRR's discrepancies again, after boxes were added to a delivery."""
    batch = db.get("receiving_batches", batch_id)
    po = db.get("purchase_orders", batch.get("po_id")) if batch.get("po_id") else None
    if not po:
        return
    po_lines = {it["line_no"]: it for it in po.get("items") or []}
    materials = {m["id"]: m for m in db.read("raw_materials")}
    boxes = db.query("receiving_boxes", batch_id=batch["id"])
    clean = [(materials.get(b.get("material_id")) or {"name": b.get("material_name"),
                                                      "unit": b.get("unit")},
              {"qty_per_box": b.get("declared_qty"), "boxes": 1}, po_lines.get(b.get("po_line_no")))
             for b in boxes]
    clean += [(materials.get(_honey_material_id()) or {"name": "Honey", "unit": "kg"},
               {"qty_per_box": c.get("net_weight_kg"), "boxes": 1}, po_lines.get(c.get("po_line_no")))
              for c in delivery_honey(batch["id"])]
    db.update("receiving_batches", batch["id"], {
        "discrepancies": _po_discrepancies(po, clean, before=batch["id"])
        + [_short_box_note(b) for b in boxes if _to_float(b.get("short_qty")) > 0]})


@db.atomic
def add_missed_boxes(batch_id, material_id, declared_qty, user_id, **details):
    """Boxes that were missed when the delivery was recorded: they count on
    its purchase order, and its discrepancies are worked out again."""
    batch = db.get("receiving_batches", batch_id) or {}
    line_no = details.get("po_line_no")
    if line_no is not None:
        po = db.get("purchase_orders", batch.get("po_id")) if batch.get("po_id") else {}
        line = next((it for it in (po or {}).get("items") or [] if it["line_no"] == line_no), None)
        if not line or str(line.get("material_id")) != str(material_id):
            return [], "That line of the purchase order is for another item."
    boxes, err = add_receiving_box(batch_id, material_id, declared_qty, user_id, **details)
    if err:
        return boxes, err
    _rewrite_discrepancies(batch_id)
    return boxes, None


def _check_delivery(supplier_id, lines, po_id, received_date="", po_no=""):
    """The receive form's checks.  Returns (po, clean lines, error); a clean
    line is (material or None for a PO item not stocked yet, line, PO line).
    An open PO that is only typed (``po_no``) is refused: nothing on the
    delivery would count on it."""
    import purchasing_service as pur

    _, problem = check_day(received_date, "the date received", past=True)
    if problem:
        return None, None, problem
    typed = " ".join(str(po_no or "").lower().split())
    if typed and not po_id:
        named = next((o["po_no"] for o in pur.open_pos_for_receiving()
                      if " ".join(str(o["po_no"] or "").lower().split()) == typed), None)
        if named:
            return None, None, ("PO %s is open. Pick it from the list under \"PO no.\", so its items are "
                                "filled in and count on the PO." % named)
    po, po_lines = None, {}
    if po_id:
        po = db.get("purchase_orders", po_id)
        if not po or po.get("status") != pur.PO_APPROVED:
            return None, None, "That purchase order isn't open for receiving."
        po_lines = {it["line_no"]: it for it in po.get("items") or []}
    source_id = supplier_id or (po or {}).get("supplier_id")
    if source_id:
        supplier = db.get("suppliers", source_id)
        if not supplier_approved(supplier):
            return None, None, ("%s is not on the Approved Supplier List — an Admin "
                                "must approve the supplier before its deliveries "
                                "are received." % ((supplier or {}).get("name")
                                                   or "This supplier"))
    clean = []
    for line in lines:
        if not line.get("material_id"):
            continue
        try:
            po_line = po_lines.get(int(line.get("po_line_no")))
        except (TypeError, ValueError):
            po_line = None
        if po_line:
            # A PO line is received as the item ordered, whatever was sent.
            line = dict(line, material_id=po_line.get("material_id") or "new")
        if line.get("material_id") == "new":
            if not po_line:
                return None, None, "Choose the item that arrived."
            material, name = None, po_line.get("description")
        else:
            material = db.get("raw_materials", line.get("material_id"))
            if not material:
                return None, None, "One of the items no longer exists."
            name = material.get("name")
            if not is_purchasable(material):
                return None, None, ("%s is made in the plant, so it can't come with a delivery." % name)
        if _to_float(line.get("qty_per_box")) <= 0:
            if is_honey_material(material, po_line):
                return None, None, "Enter the net weight of each container of %s." % name
            return None, None, "Enter how much is in each box of %s." % name
        honey = is_honey_material(material, po_line)
        _, problem = box_count(line.get("boxes"), "containers" if honey else "boxes")
        problem = problem or (_container_problem(line.get("qty_per_box")) if honey
                              else too_large(line.get("qty_per_box")))
        for key, label, past in (("expiry_date", "the expiry date", False),
                                 ("harvest_date", "the harvest date", True)):
            problem = problem or check_day(line.get(key), label, past=past)[1]
        if problem:
            return None, None, "%s: %s" % (name, problem)
        clean.append((material, line, po_line))
    if not clean:
        return None, None, "Add at least one item that arrived."
    return po, _match_extras(po, clean) if po else clean, None


def preview_delivery(user, supplier_id, received_date, lines, po_no="",
                     delivery_ref="", remarks="", po_id=None, **mrr):
    """The Material Receiving Report a delivery would make — nothing saved.
    Returns (batch, mrr lines, None) or (None, [], message)."""
    po, clean, err = _check_delivery(supplier_id, lines, po_id, received_date, po_no)
    if err:
        return None, [], err
    batch = create_receiving_batch(
        supplier_id or (po or {}).get("supplier_id"), received_date, user["id"],
        delivery_ref=delivery_ref, remarks=remarks,
        po_no=(po or {}).get("po_no") or po_no, po_id=po["id"] if po else None,
        supplier_name=(po or {}).get("supplier_name") or "",
        discrepancies=_po_discrepancies(po, clean) if po else [], save=False, **mrr)
    out, po_seen = [], set()
    # As on the saved MRR: the boxes first, then the honey, by the container
    # and with its own reference.
    honey = [c for c in clean if is_honey_material(c[0], c[2])]
    clean = [c for c in clean if c not in honey]
    names = [(material or {}).get("name") or (po_line or {}).get("description")
             for material, line, po_line in clean]
    numbers = planned_batch_numbers(names, received_date)
    stem, _, first = _next_ref("HNY", "honey_containers", field="batch_ref").rpartition("-")
    numbers += ["%s-%04d" % (stem, int(first) + n) for n in range(len(honey))]
    for n, ((material, line, po_line), batch_no) in enumerate(zip(clean + honey, numbers)):
        no = po_line["line_no"] if po_line else None
        boxes = int(_to_float(line.get("boxes"), 1)) or 1
        if n >= len(clean):
            out.append({
                "material_name": (material or {}).get("name") or "Honey", "containers": True,
                "unit": HONEY_PURCHASE_UNIT, "po_line_no": no,
                "po_unit": (po_line or {}).get("unit") or "",
                "po_qty": _to_float(po_line.get("qty")) if po_line and no not in po_seen else None,
                "lot_no": batch_no, "expiry_date": "", "boxes": boxes, "actual_qty": float(boxes),
                "net_kg": round(_line_total(line), 3), "accepted_qty": 0.0, "hold_qty": 0.0,
                "rejected_qty": 0.0, "status": "Pending inspection"})
            if no:
                po_seen.add(no)
            continue
        out.append({
            "material_name": (material or {}).get("name") or (po_line or {}).get("description"),
            "unit": (material or {}).get("unit") or (po_line or {}).get("unit") or "",
            "po_unit": (po_line or {}).get("unit") or "",
            "po_line_no": no,
            # The ordered quantity, once per PO line (as on the saved MRR).
            "po_qty": _to_float(po_line.get("qty")) if po_line and no not in po_seen else None,
            "lot_no": batch_no, "expiry_date": line.get("expiry_date") or "",
            "boxes": boxes,
            "actual_qty": round(_line_total(line), 3), "accepted_qty": 0.0,
            "hold_qty": 0.0, "rejected_qty": 0.0,
            "status": "Pending inspection",
        })
        if no:
            po_seen.add(no)
    return batch, out, None


@db.atomic
def receive_delivery(user_id, supplier_id, received_date, lines, po_no="",
                     delivery_ref="", remarks="", po_id=None, **mrr):
    """Part 1 in one go: the delivery, its boxes, their QR codes, and a
    notification to the team that inspects them.

    lines: [{material_id, qty_per_box, boxes, lot_no, expiry_date,
             packaging_condition, temperature_c, po_line_no}] (honey also
             harvest_location, tree_type)
    With ``po_id`` the delivery is received against that (approved) purchase
    order: lines carry the PO line they fill, and a PO line for an item not
    yet in stock may use material_id "new" to add it to the materials list.
    ``mrr`` carries the other Material Receiving Report header fields
    (received_time, delivered_by, vehicle_plate, receiving_area,
    supplier_contact, docs_checked, docs_other).
    Returns ``(batch, boxes, None)`` or ``(None, [], message)``."""
    import purchasing_service as pur

    po, clean, err = _check_delivery(supplier_id, lines, po_id, received_date, po_no)
    if err:
        return None, [], err

    # Items ordered that aren't stocked yet join the materials list now.
    clean = [(material or pur.material_for_po_line(po, po_line), line, po_line)
             for material, line, po_line in clean]
    batch = create_receiving_batch(
        supplier_id or (po or {}).get("supplier_id"), received_date, user_id,
        delivery_ref=delivery_ref, remarks=remarks,
        po_no=(po or {}).get("po_no") or po_no, po_id=po["id"] if po else None,
        supplier_name=(po or {}).get("supplier_name") or "",
        discrepancies=_po_discrepancies(po, clean) if po else [], **mrr)
    boxes, containers = [], []
    for material, line, po_line in clean:
        if is_honey_material(material):
            made, err = log_honey_containers(
                line.get("boxes") or 1, line.get("qty_per_box"), user_id,
                notify=False, supplier_id=batch.get("supplier_id"),
                source="Supplier delivery" if batch.get("supplier_id") else "Own harvest",
                received_date=batch.get("received_date") or today_iso(),
                harvest_date=line.get("harvest_date") or "",
                harvest_location=line.get("harvest_location") or "",
                tree_type=line.get("tree_type") or "",
                material_id=material["id"], receiving_batch_id=batch["id"],
                po_id=po["id"] if po else None,
                po_line_no=po_line["line_no"] if po_line else None)
            if err:
                return None, [], err
            containers.extend(made)
            continue
        created, err = add_receiving_box(
            batch["id"], material["id"], line.get("qty_per_box"), user_id,
            count=line.get("boxes") or 1, lot_no=line.get("lot_no") or "",
            expiry_date=line.get("expiry_date") or "",
            packaging_condition=line.get("packaging_condition") or "",
            temperature_c=line.get("temperature_c"),
            po_line_no=po_line["line_no"] if po_line else None)
        if err:
            return None, [], err
        boxes.extend(created)

    batch = _refresh_batch_totals(batch["id"]) if containers else db.get("receiving_batches", batch["id"])
    summary = "; ".join(
        "%s %s in %d %s" % (
            material.get("name"),
            fmt_qty(_line_total(line), "kg" if is_honey_material(material) else material.get("unit") or ""),
            max(1, int(_to_float(line.get("boxes"), 1))),
            "container(s)" if is_honey_material(material) else "box(es)")
        for material, line, _ in clean)
    if po:
        summary += " (PO %s)" % po.get("po_no")
    notify_team({"production_head", "receiving_head"},
                "Received at the Receiving Area — %s from %s: %s. Ready for "
                "inspection & cleaning%s."
                % (batch.get("ref_no"), batch.get("supplier_name"), summary,
                   " (honey: moisture & appearance check on Honey Inspection)"
                   if containers else ""),
                link="/receiving/%d" % batch["id"])
    return batch, boxes, None


def delivery_honey(batch_id):
    """The honey containers received with this delivery."""
    return sorted(db.query("honey_containers", receiving_batch_id=int(batch_id)),
                  key=lambda c: c["id"])


def _refresh_batch_totals(batch_id):
    boxes = db.query("receiving_boxes", batch_id=int(batch_id))
    accepted = [b for b in boxes if box_status(b) == BOX_ACCEPTED]
    # Honey waiting for its moisture check counts as waiting for inspection.
    honey = delivery_honey(batch_id)
    awaiting = [b for b in boxes if box_status(b) == BOX_AWAITING] + \
        [c for c in honey if c.get("status") not in QC_RESULTS]
    changes = {
        "box_count": len(boxes),
        "container_count": len(honey),
        "total_declared": round(sum(_to_float(b.get("declared_qty"))
                                    for b in boxes), 3),
        "total_good": round(sum(_to_float(b.get("good_qty"))
                                for b in accepted), 3),
        "total_unusable": round(sum(_to_float(b.get("unusable_qty"))
                                    for b in boxes), 3),
        "total_damaged": round(sum(_to_float(b.get("damaged_qty"))
                                   for b in boxes), 3),
    }
    batch = db.get("receiving_batches", batch_id) or {}
    # Once every box is inspected the receipt waits to be closed with the
    # Quick Control Check.  Boxes on HOLD don't block it — each has its own
    # hold report and stays segregated (SOP section 3).
    status = batch.get("status")
    if (boxes or honey) and not awaiting and status == RECEIVING_OPEN:
        changes["status"] = RECEIVING_FOR_CLOSING
    elif awaiting and status == RECEIVING_FOR_CLOSING:
        changes["status"] = RECEIVING_OPEN
    return db.update("receiving_batches", batch_id, changes)


def _sync_purchase_order(box):
    """A box delivered against a PO: update what the PO has received."""
    if box.get("po_id"):
        import purchasing_service as pur
        pur.sync_po_receipts(box["po_id"])


def _post_box_decision(box, material, user_id):
    """Move stock / write damage for a box whose decision is final."""
    status = box_status(box)
    good = _to_float(box.get("good_qty"))
    unusable = _to_float(box.get("unusable_qty"))
    damaged = _to_float(box.get("damaged_qty"))
    code = box.get("box_code")
    unit = material.get("unit")
    if status == BOX_ACCEPTED and good > 0:
        adjust_stock("material", material["id"], good, "received",
                     reference_id=code, user_id=user_id)
        # "Inventory updated by" on the MRR.
        db.update("receiving_batches", box.get("batch_id"),
                  {"inventory_updated_by": user_id,
                   "inventory_updated_at": now_iso()})
    if unusable > 0:
        record_damage("inspection", code, "material", material["id"],
                      material.get("name"), unusable, unit,
                      "Can't be used: %s" % (box.get("unusable_reason") or "-"),
                      stage="Inspection & Cleaning", user_id=user_id)
    if damaged > 0:
        record_damage("inspection", code, "material", material["id"],
                      material.get("name"), damaged, unit,
                      "Damaged: %s" % (box.get("damage_reason") or "-"),
                      stage="Inspection & Cleaning", user_id=user_id)


def _clean_checklist(checklist, points=None):
    """Every inspection point (of the box's lane) marked Pass / Fail / N/A,
    with a remark on each failure.  Returns ``(checklist, None)`` or
    ``(None, message)``."""
    clean = {}
    for key, point, _ in points or INSPECTION_POINTS:
        entry = checklist.get(key) or {}
        result = entry.get("result") or ""
        remarks = (entry.get("remarks") or "").strip()
        if result not in CHECK_RESULTS:
            return None, "Mark \"%s\" Pass, Fail or N/A." % point
        if result == "Fail" and not remarks:
            return None, "Say what failed on \"%s\" in its remarks." % point
        clean[key] = {"result": result, "remarks": remarks}
    return clean, None


def _legacy_checks(checklist):
    """The visual / COA / sampling columns of the Raw Materials Receiving and
    Inspection Report, read off the checklist so that report still fills in."""
    visual = [checklist[k]["result"]
              for k in ("packaging", "cleanliness", "pest", "odor", "defects")
              if k in checklist]
    if "Fail" in visual:
        visual = "Fail"
    elif all(r == "N/A" for r in visual):
        visual = "Not applicable"
    else:
        visual = "Pass"
    coa = {"Pass": "Complete", "Fail": "Incomplete",
           "N/A": "Not required"}[checklist["coa"]["result"]]
    test = {"Pass": "Passed", "Fail": "Failed",
            "N/A": "Not required"}[(checklist.get("test") or {"result": "N/A"})["result"]]
    return visual, coa, test


def failed_points(box):
    """[(point, remarks)] of the checklist points a box failed."""
    checklist = box.get("checklist") or {}
    return [(point, checklist[key].get("remarks") or "")
            for key, point, _ in points_for_box(box)
            if (checklist.get(key) or {}).get("result") == "Fail"]


def nc_types_for(box):
    """The types of nonconformity a box's failed checks point to."""
    types = []
    for key, _, _ in points_for_box(box):
        kind = NC_TYPE_FOR_POINT.get(key)
        if ((box.get("checklist") or {}).get(key) or {}).get("result") == "Fail" \
                and kind and kind not in types:
            types.append(kind)
    if not types and box.get("coa_check") == "Incomplete":
        types.append("Missing / invalid documents")
    if not types and box.get("sampling_test") == "Failed":
        types.append("Failed test result")
    return types


@db.atomic
def inspect_receiving_box(box_id, user_id, usable_qty, unusable_qty=0,
                          damaged_qty=0, unusable_reason="", damage_reason="",
                          cleaned=False, visual_inspection="", coa_check="",
                          sampling_test="", acceptance="Accepted",
                          nonconformity="", action_taken="",
                          verified_by_name="", checklist=None,
                          test_parameter="", test_spec="", test_result="",
                          test_method="", nc_types=None, nc_other="",
                          visual_description="", mfg_date="", expiry_date=None):
    """Part 2: record the inspection & cleaning of one box.

    With ``checklist`` ({point key: {result, remarks}}) this is the Incoming
    Material Inspection Checklist (AFP-WH-FRM-002): every point must be
    answered, a box that fails any point can't be Accepted (SOP 5.5), and a
    HOLD / REJECT must say the type of nonconformity.  The older visual / COA
    / sampling fields are then filled in from the checklist.  A box put on
    HOLD or REJECTED opens its Hold / Rejection Report.

    Returns ``(box, None)`` or ``(None, message)``."""
    box = db.get("receiving_boxes", box_id)
    if not box:
        return None, "Box not found."
    if box_status(box) != BOX_AWAITING:
        return None, ("Box %s was already inspected (%s)."
                      % (box.get("box_code"), box_status(box)))
    amounts = []
    for label, value in (("usable", usable_qty), ("can't be used", unusable_qty),
                         ("damaged", damaged_qty)):
        blank = str(value if value is not None else "").strip() == ""
        amounts.append(0.0 if blank else _to_float(value, None))
        if amounts[-1] is None:
            return None, "Enter the quantity %s as a number." % label
    usable, unusable, damaged = amounts
    if min(usable, unusable, damaged) < 0:
        return None, "Quantities cannot be negative."
    if usable + unusable + damaged <= 0:
        return None, "Enter how much is usable, can't be used or damaged."
    declared = _to_float(box.get("declared_qty"))
    if declared and usable + unusable + damaged > declared + 0.0005:
        return None, ("Usable, can't be used and damaged add up to %s — more than "
                      "the %s declared. Lower one of them so they fit."
                      % (fmt_qty(usable + unusable + damaged, box.get("unit") or ""),
                         fmt_qty(declared, box.get("unit") or "")))
    if unusable > 0 and not (unusable_reason or "").strip():
        return None, "Say why part of the box can't be used."
    if damaged > 0 and not (damage_reason or "").strip():
        return None, "Say what the damage is."
    if acceptance not in ACCEPTANCE:
        return None, "Choose Accepted, Rejected or Hold."
    if acceptance == "Accepted" and usable <= 0:
        return None, "Nothing in the box is usable, so it can't be Accepted. Reject it or put it on Hold."
    if acceptance in ("Rejected", "Hold") and not (nonconformity or "").strip():
        return None, "Describe the nonconformity behind this decision."
    nc_types = [t for t in (nc_types or []) if t in NC_TYPES]
    if checklist is not None:
        if not (visual_description or "").strip():
            return None, ("Describe what the material looks like — e.g. free "
                          "from molds, insects, decay and rot.")
        points = points_for_box(box)
        checklist, err = _clean_checklist(checklist, points)
        if err:
            return None, err
        failed = [point for key, point, _ in points
                  if checklist[key]["result"] == "Fail"]
        if failed and acceptance == "Accepted":
            return None, ("\"%s\" failed — only material that meets every "
                          "requirement can be accepted. Put the box on Hold or "
                          "reject it." % failed[0])
        if acceptance != "Accepted" and not nc_types \
                and not (nc_other or "").strip():
            return None, "Tick the type of nonconformity."
        visual_inspection, coa_check, sampling_test = _legacy_checks(checklist)
        # Date marking: picked on a calendar.  "Pass" means the dates were
        # checked, so the expiry / best-before date is needed.
        if checklist.get("dates", {}).get("result") == "Pass" \
                and not (expiry_date or box.get("expiry_date")):
            return None, ("Date marking is marked Pass — pick the expiry / "
                          "best-before date on the calendar (or mark it N/A).")
    for label, value in (("manufacturing", mfg_date), ("expiry", expiry_date)):
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                return None, "Pick the %s date on the calendar." % label
    if mfg_date and expiry_date and expiry_date < mfg_date:
        return None, "The expiry date can't be before the manufacturing date."
    if mfg_date and mfg_date > today_iso():
        return None, "The manufacturing date can't be in the future."
    expires = (expiry_date if expiry_date is not None else box.get("expiry_date") or "").strip()
    if acceptance == "Accepted" and expires and expires < today_iso():
        return None, ("It expired on %s, so it can't be Accepted. Reject it or put it on Hold."
                      % fmt_date(expires))

    material = db.get("raw_materials", box.get("material_id"))
    if not material:
        return None, "The item in this box no longer exists."

    status = {"Accepted": BOX_ACCEPTED, "Rejected": BOX_REJECTED,
              "Hold": BOX_HOLD}[acceptance]
    stage = {"Accepted": "Storage Area", "Rejected": "Receiving Area",
             "Hold": "Receiving Area"}[acceptance]
    box = db.update("receiving_boxes", box_id, {
        "good_qty": usable,
        "unusable_qty": unusable,
        "unusable_reason": (unusable_reason or "").strip(),
        "damaged_qty": damaged,
        "damage_reason": (damage_reason or "").strip(),
        # Declared by the supplier but not in the box.
        "short_qty": round(max(0.0, declared - usable - unusable - damaged), 3),
        "cleaned": bool(cleaned),
        "visual_inspection": visual_inspection or "",
        "coa_check": coa_check or "",
        "sampling_test": sampling_test or "",
        "acceptance_status": acceptance,
        "nonconformity": (nonconformity or "").strip(),
        # As on the paper report, the decision is the action when none is given.
        "action_taken": (action_taken or "").strip() or acceptance,
        "verified_by_name": (verified_by_name or "").strip(),
        "visual_description": (visual_description or "").strip(),
        "inspection_no": box.get("inspection_no")
                         or _next_ref("INS", "receiving_boxes", "inspection_no"),
        "checklist": checklist or {},
        "checklist_lane": lane_for_box(box),
        "mfg_date": (mfg_date or box.get("mfg_date") or "").strip(),
        "expiry_date": (expiry_date if expiry_date is not None
                        else box.get("expiry_date") or "").strip(),
        "test_parameter": (test_parameter or "").strip(),
        "test_spec": (test_spec or "").strip(),
        "test_result": (test_result or "").strip(),
        "test_method": (test_method or "").strip(),
        "status": status,
        "stage": stage,
        "checked_by": user_id,
        "checked_at": now_iso(),
    })
    if status != BOX_HOLD:
        _post_box_decision(box, material, user_id)
    if box["short_qty"] > 0:
        batch = db.get("receiving_batches", box.get("batch_id")) or {}
        db.update("receiving_batches", box.get("batch_id"), {
            "discrepancies": list(batch.get("discrepancies") or []) + [_short_box_note(box)]})
    _refresh_batch_totals(box.get("batch_id"))
    _sync_purchase_order(box)
    ncr = None
    if status in (BOX_HOLD, BOX_REJECTED):
        ncr = raise_ncr(box, user_id, nc_types, nc_other)

    unit = material.get("unit") or ""
    message = ("Inspected %s (%s): %s usable, %s can't be used, %s damaged — %s."
               % (box.get("box_code"), material.get("name"),
                  fmt_qty(usable, unit), fmt_qty(unusable, unit),
                  fmt_qty(damaged, unit), acceptance))
    if box["short_qty"] > 0:
        message += " %s short of what was declared." % fmt_qty(box["short_qty"], unit)
    if status == BOX_ACCEPTED:
        message += " Moved to the Storage Area."
    link = "/receiving/box/%d" % int(box_id)
    if ncr:
        # SOP section 7: QA and Purchasing (the admins) are told at once.
        message += (" %s raised — tag it, keep it segregated and out of "
                    "production until QA decides." % ncr["report_no"])
        link = "/receiving/ncr/%d" % ncr["id"]
    notify_team({"receiving_head", "production_head"}, message, link=link)
    return box, None


@db.atomic
def decide_held_box(box_id, decision, user_id, note="", accepted_qty=None):
    """Close a box that was put on Hold: Accepted or Rejected.  Called by the
    disposition of its Hold / Rejection Report.  ``accepted_qty`` (rework /
    sort) accepts less than the usable quantity; the rest is sorted out."""
    box = db.get("receiving_boxes", box_id)
    if not box:
        return None, "Box not found."
    if box_status(box) != BOX_HOLD:
        return None, "Only a box on hold waits for this decision."
    if decision not in ("Accepted", "Rejected"):
        return None, "Choose Accepted or Rejected."
    material = db.get("raw_materials", box.get("material_id"))
    if not material:
        return None, "The item in this box no longer exists."
    action = (box.get("action_taken") or "").strip()
    if (note or "").strip():
        action = ("%s\n%s" % (action, note.strip())).strip()
    changes = {
        "acceptance_status": decision,
        "status": BOX_ACCEPTED if decision == "Accepted" else BOX_REJECTED,
        "stage": "Storage Area" if decision == "Accepted" else "Receiving Area",
        "action_taken": action,
        "checked_by": user_id,
        "checked_at": now_iso(),
    }
    good = _to_float(box.get("good_qty"))
    if decision == "Accepted" and good <= 0:
        return None, "Nothing in the box is usable, so it can't be Accepted."
    if decision == "Accepted" and accepted_qty is not None:
        accepted = _to_float(accepted_qty)
        if accepted <= 0 or accepted > good + 1e-9:
            return None, ("The accepted quantity must be more than zero and no "
                          "more than the %s held."
                          % fmt_qty(good, material.get("unit") or ""))
        sorted_out = round(good - accepted, 3)
        if sorted_out > 0:
            reason = (box.get("unusable_reason") or "").strip()
            changes.update({
                "good_qty": accepted,
                "unusable_qty": round(_to_float(box.get("unusable_qty"))
                                      + sorted_out, 3),
                "unusable_reason": "; ".join(
                    p for p in (reason, "sorted out on rework") if p),
            })
    box = db.update("receiving_boxes", box_id, changes)
    _post_box_decision(box, material, user_id)
    _refresh_batch_totals(box.get("batch_id"))
    _sync_purchase_order(box)
    return box, None


@db.atomic
def move_receiving_box(box_id, stage, user_id=None, released_to=""):
    """Move an accepted box along the floor so its location is always known."""
    box = db.get("receiving_boxes", box_id)
    if not box:
        return None, "Box not found."
    if stage not in BOX_STAGES[1:]:
        return None, "Unknown area."
    if box_status(box) != BOX_ACCEPTED:
        return None, "Only an accepted box can be moved."
    # SOP section 6: FEFO (or FIFO when there is no expiry date) — the box
    # that should go first leaves the Storage Area first.
    if stage in ("Production Area", "Consumed") and (box.get("expiry_date") or "9999-12-31") < today_iso():
        return None, ("%s expired on %s, so it can't go to production. Take it out of stock on Supplies "
                      "In / Out as Damaged / expired." % (box.get("box_code"), fmt_date(box["expiry_date"])))
    if stage in ("Production Area", "Consumed") and box_stage(box) == "Storage Area":
        first = fefo_first(box)
        if first:
            reason = ("it expires earlier (%s)" % first.get("expiry_date")
                      if expires_earlier(first, box) else "it was received earlier")
            return None, "Use box %s first — %s." % (first.get("box_code"), reason)
    box = db.update("receiving_boxes", box_id, {
        "stage": stage,
        "status": BOX_ACCEPTED,
        "released_to": (released_to or box.get("released_to") or "").strip(),
        "released_at": now_iso() if stage in ("Production Area", "Consumed")
                       else box.get("released_at"),
    })
    return box, None


# The delivery documents' file fields on a receiving batch: DR, OR, AR.
DELIVERY_DOC_FILES = ("proof", "or_proof", "ar_proof")


def has_delivery_document(batch):
    """True when the delivery has at least one document file attached
    (its DR, OR or AR) — a receipt can't be closed without one."""
    return any((batch or {}).get(f) for f in DELIVERY_DOC_FILES)


@db.atomic
def close_receiving_batch(batch_id, user_id=None, checks=None,
                          verified_by_name="", qa_approved_by_name=""):
    """SOP 5.8: close the receipt after the Quick Control Check.

    ``checks`` maps each CONTROL_CHECKS key to Yes / No / N/A; a "No" means
    that step isn't done and the receipt stays open.  Boxes on HOLD may stay
    open on their own hold report."""
    batch = db.get("receiving_batches", batch_id)
    if not batch:
        return None, "Delivery not found."
    if batch.get("status") == RECEIVING_CLOSED:
        return None, "This receipt is already closed."
    boxes = db.query("receiving_boxes", batch_id=int(batch_id))
    honey = delivery_honey(batch_id)
    if not boxes and not honey:
        return None, "Add at least one box before closing the delivery."
    awaiting = [b for b in boxes if box_status(b) == BOX_AWAITING]
    if awaiting:
        return None, ("%d box(es) still need inspection before this receipt "
                      "can be closed." % len(awaiting))
    unchecked = [c for c in honey if c.get("status") not in QC_RESULTS]
    if unchecked:
        return None, ("%d honey container(s) still need their moisture & "
                      "appearance check before this receipt can be closed."
                      % len(unchecked))
    if not has_delivery_document(batch):
        return None, ("Attach at least one delivery document (DR, OR or AR) "
                      "before closing the receipt.")
    answers = {}
    for key, label in CONTROL_CHECKS:
        answer = (checks or {}).get(key)
        if answer not in CONTROL_ANSWERS:
            return None, "Answer \"%s\" — Yes, No or N/A." % label
        answers[key] = answer
    not_done = [label for key, label in CONTROL_CHECKS if answers[key] == "No"]
    if not_done:
        return None, ("Not ready to close — still to do: %s."
                      % "; ".join(not_done))
    if not (verified_by_name or "").strip():
        return None, "Enter who verified this receipt."
    _refresh_batch_totals(batch_id)
    batch = db.update("receiving_batches", batch_id, {
        "status": RECEIVING_CLOSED,
        "control_check": answers,
        "checked_by_name": verified_by_name.strip(),
        "approved_by_name": (qa_approved_by_name or "").strip(),
        "closed_by": user_id,
        "closed_at": now_iso(),
    })
    return batch, None


def mrr_lines(batch):
    """Section A of the Material Receiving Report: one line per item (and lot)
    with the PO, actual and accepted quantities."""
    po = db.get("purchase_orders", batch.get("po_id")) if batch.get("po_id") else None
    po_qty = {it["line_no"]: _to_float(it.get("qty"))
              for it in (po or {}).get("items") or []}
    po_unit = {it["line_no"]: it.get("unit") or "" for it in (po or {}).get("items") or []}
    lines, index, po_seen = [], {}, set()
    boxes = sorted(db.query("receiving_boxes", batch_id=int(batch["id"])),
                   key=lambda b: b.get("seq") or 0)
    for b in boxes:
        key = (b.get("po_line_no"), b.get("material_id"), b.get("lot_no") or "",
               b.get("expiry_date") or "")
        line = index.get(key)
        if line is None:
            po_line = b.get("po_line_no")
            line = index[key] = {
                "material_name": b.get("material_name"), "unit": b.get("unit"),
                "po_line_no": po_line,
                # The ordered quantity is shown once per PO line.
                "po_qty": po_qty.get(po_line) if po_line not in po_seen else None,
                "po_unit": po_unit.get(po_line, ""),
                "lot_no": b.get("lot_no") or "",
                "expiry_date": b.get("expiry_date") or "",
                "boxes": 0, "actual_qty": 0.0, "accepted_qty": 0.0,
                "hold_qty": 0.0, "rejected_qty": 0.0, "awaiting": 0, "held": 0,
            }
            if po_line:
                po_seen.add(po_line)
            lines.append(line)
        status = box_status(b)
        line["boxes"] += 1
        line["actual_qty"] += _to_float(b.get("declared_qty"))
        if status == BOX_ACCEPTED:
            line["accepted_qty"] += _to_float(b.get("good_qty"))
        elif status == BOX_HOLD:
            line["held"] += 1           # also a box with nothing usable in it
            line["hold_qty"] += _to_float(b.get("good_qty"))
        elif status == BOX_REJECTED:
            line["rejected_qty"] += _to_float(b.get("declared_qty"))
        else:
            line["awaiting"] += 1
    # Honey came in containers: one line per PO line / batch reference.
    for c in delivery_honey(batch["id"]):
        key = ("honey", c.get("po_line_no"), c.get("batch_ref"))
        line = index.get(key)
        if line is None:
            po_line = c.get("po_line_no")
            material = db.get("raw_materials", c.get("material_id")) if c.get("material_id") else None
            line = index[key] = {
                "material_name": (material or {}).get("name") or "Honey",
                "unit": HONEY_PURCHASE_UNIT,
                "po_line_no": po_line,
                "po_qty": po_qty.get(po_line) if po_line and po_line not in po_seen else None,
                "po_unit": po_unit.get(po_line, ""),
                "lot_no": c.get("batch_ref") or "", "expiry_date": "",
                "boxes": 0, "actual_qty": 0.0, "accepted_qty": 0.0,
                "hold_qty": 0.0, "rejected_qty": 0.0, "awaiting": 0, "containers": True,
            }
            if po_line:
                po_seen.add(po_line)
            lines.append(line)
        # Counted in containers; one that failed QC is recorded as rejected
        # (it stays on record, and its honey is kept for processing).
        line["boxes"] += 1
        line["actual_qty"] += 1
        line["net_kg"] = round(line.get("net_kg", 0) + _to_float(c.get("net_weight_kg")), 3)
        if c.get("status") == "Pass":
            line["accepted_qty"] += 1
        elif c.get("status") == "Failed":
            line["rejected_qty"] += 1
        else:
            line["awaiting"] += 1
    for line in lines:
        for k in ("actual_qty", "accepted_qty", "hold_qty", "rejected_qty"):
            line[k] = round(line[k], 3)
        line["status"] = ("Pending inspection" if line["awaiting"]
                          else "Hold" if line.get("held")
                          else "Accepted" if line["accepted_qty"]
                          else "Rejected")
    return lines


def receiving_report_line(batch_id, material_id, lot_no="", expiry_date=""):
    """One line of the Receiving and Inspection Report (an item and lot of a
    delivery, its boxes added up), or None."""
    for row in receiving_report_rows("0000-01-01", "9999-12-31"):
        if (row["batch_id"], row["material_id"], row["lot_key"], row["expiry_key"])                 == (batch_id, material_id, lot_no or "", expiry_date or ""):
            return row
    return None


def receiving_report_rows(date_from, date_to):
    """The paper Raw Materials Receiving and Inspection Report: one row per
    item and lot of each delivery (its boxes added up), as the client writes
    it — not one row per box."""
    def distinct(values):
        seen = []
        for v in values:
            v = ("%.10g" % v) if isinstance(v, float) else str(v or "").strip()
            if v and v not in seen:
                seen.append(v)
        return "; ".join(seen)

    rows, index = [], {}
    boxes = [b for b in receiving_box_rows()
             if date_from <= (b["received_date"] or "") <= date_to]
    for b in boxes:
        key = (b["batch_id"], b["material_id"], b["lot_no"] or "",
               b["expiry_date"] or "")
        if key not in index:
            index[key] = len(rows)
            rows.append({"first": b, "boxes": []})
        rows[index[key]]["boxes"].append(b)
    out = []
    for group in rows:
        b, items = group["first"], group["boxes"]
        decided = [x for x in items if x["status"] != BOX_AWAITING]
        statuses = {}
        for x in items:
            word = (x["acceptance_status"] or "Pending").upper()
            statuses[word] = statuses.get(word, 0) + 1
        out.append({
            # Which line this is (for its detail page) and its boxes.
            "batch_id": b["batch_id"], "material_id": b["material_id"],
            "lot_key": b["lot_no"] or "", "expiry_key": b["expiry_date"] or "",
            "mrr_no": b["batch_ref"], "box_list": items,
            "received_date": b["received_date"],
            "supplier_name": b["supplier_name"],
            "po_dr": " / ".join(p for p in (b["po_no"], b["delivery_ref"]) if p),
            "material_name": b["material_name"],
            "lot_no": b["lot_no"] or "",
            "qty": round(sum(_to_float(x["declared_qty"]) for x in items), 3),
            "unit": b["unit"],
            "boxes": len(items),
            "expiry_date": b["expiry_date"] or "",
            "packaging_condition": distinct(x["packaging_condition"] for x in items),
            "visual": distinct(x["visual_description"] or x["visual_inspection"]
                               for x in decided),
            "cleaned": any(x["cleaned"] for x in decided),
            "temperature": distinct(x["temperature_c"] for x in items
                                    if x["temperature_c"] not in (None, "")),
            "coa": distinct(x["coa_check"] for x in decided),
            "sampling": distinct(x["sampling_test"] for x in decided),
            "acceptance": (next(iter(statuses)) if len(statuses) == 1 else
                           ", ".join("%s ×%d" % kv for kv in statuses.items())),
            # Only an accepted box is in stock; the usable part of the others
            # is on hold or was rejected.
            "good_qty": round(sum(_to_float(x["good_qty"]) for x in decided
                                  if x["status"] == BOX_ACCEPTED), 3),
            "held_qty": round(sum(_to_float(x["good_qty"]) for x in decided
                                  if x["status"] == BOX_HOLD), 3),
            "rejected_qty": round(sum(_to_float(x["good_qty"]) for x in decided
                                      if x["status"] == BOX_REJECTED), 3),
            "unusable_qty": round(sum(_to_float(x["unusable_qty"]) for x in decided), 3),
            "damaged_qty": round(sum(_to_float(x["damaged_qty"]) for x in decided), 3),
            "pending": len(items) - len(decided),
            "short_qty": round(sum(_to_float(x["short_qty"]) for x in decided), 3),
            "remarks": distinct(v for x in decided for v in (
                x["nonconformity"], x["unusable_reason"], x["damage_reason"],
                "%s short of what was declared" % fmt_qty(x["short_qty"], x["unit"] or "")
                if _to_float(x["short_qty"]) > 0 else "")),
            "action": distinct((x["action_taken"] or x["acceptance_status"] or "")
                               .split("\n")[0] for x in decided),
            "inspected_by": distinct(x["checked_by"] for x in decided
                                     if x["checked_at"]),
            "verified_by": distinct(x["verified_by_name"] for x in decided),
        })
    out += _honey_report_rows(date_from, date_to, distinct)
    out.sort(key=lambda r: r["received_date"] or "")
    return out


def _honey_report_rows(date_from, date_to, distinct):
    """The honey of each delivery for the same report: one row per batch
    reference, its containers added up."""
    batches = {b["id"]: b for b in db.read("receiving_batches")
               if date_from <= (b.get("received_date") or "") <= date_to}
    groups = {}
    for c in db.read("honey_containers"):
        if c.get("receiving_batch_id") in batches:
            groups.setdefault((c["receiving_batch_id"], c.get("batch_ref") or ""), []).append(c)
    raw = db.get("raw_materials", _honey_material_id()) or {}
    word = {"Pass": "ACCEPTED", "Failed": "REJECTED"}
    out = []
    for (batch_id, ref), cans in groups.items():
        batch, statuses, listed = batches[batch_id], {}, []
        for c in cans:
            status, net = word.get(c.get("status"), "PENDING"), _to_float(c.get("net_weight_kg"))
            statuses[status] = statuses.get(status, 0) + 1
            listed.append({
                "id": c["id"], "container": True, "box_code": c.get("container_code"),
                "declared_qty": net, "unit": "kg", "status": status, "acceptance_status": status.capitalize(),
                "good_qty": net if c.get("status") == "Pass" else 0.0,
                "unusable_qty": net if c.get("status") == "Failed" else 0.0, "damaged_qty": 0.0,
                "checked_by": user_name(c.get("qc_by")), "checked_at": fmt_dt(c.get("qc_at")),
                "inspection_no": "", "ncr_no": ""})
        checked = [c for c in cans if c.get("status") in QC_RESULTS]
        out.append({
            "batch_id": batch_id, "material_id": raw.get("id"), "lot_key": ref, "expiry_key": "",
            "mrr_no": batch.get("ref_no"), "box_list": listed, "containers": True,
            "received_date": batch.get("received_date"), "supplier_name": batch.get("supplier_name"),
            "po_dr": " / ".join(p for p in (batch.get("po_no"), batch.get("delivery_ref")) if p),
            "material_name": raw.get("name") or "Honey", "lot_no": ref,
            "qty": round(sum(x["declared_qty"] for x in listed), 3), "unit": "kg",
            "boxes": len(cans), "expiry_date": "", "packaging_condition": "",
            "visual": distinct(c.get("appearance") for c in checked), "cleaned": False,
            "temperature": "", "coa": "",
            "sampling": distinct("Moisture %.10g%%" % _to_float(c.get("moisture_pct")) for c in checked),
            "acceptance": (next(iter(statuses)) if len(statuses) == 1 else
                           ", ".join("%s ×%d" % kv for kv in statuses.items())),
            "good_qty": round(sum(x["good_qty"] for x in listed), 3),
            "unusable_qty": round(sum(x["unusable_qty"] for x in listed), 3), "damaged_qty": 0.0,
            "pending": len(cans) - len(checked),
            "remarks": distinct(c.get("qc_notes") for c in checked),
            "action": distinct(c.get("disposition") for c in checked),
            "inspected_by": distinct(user_name(c.get("qc_by")) for c in checked), "verified_by": ""})
    return out


def by_unit(pairs):
    """"12 kg · 120 pc" from (qty, unit) pairs: units are never added together."""
    totals = {}
    for qty, unit in pairs:
        if _to_float(qty):
            totals[unit or ""] = totals.get(unit or "", 0.0) + _to_float(qty)
    return " · ".join(fmt_qty(round(q, 3), u) for u, q in totals.items()) or "0"


def received_figures(boxes, honey=()):
    """What the checked boxes brought, per unit: usable, and not usable (can't
    be used, damaged, or a whole box that was rejected).  ``honey``: the
    containers received with them."""
    checked = [b for b in boxes if box_status(b) in (BOX_ACCEPTED, BOX_REJECTED)]
    good, lost = [], []
    for b in checked:
        if box_status(b) == BOX_REJECTED:
            lost.append((_to_float(b.get("declared_qty")) - _to_float(b.get("short_qty")), b.get("unit")))
        else:
            good.append((b.get("good_qty"), b.get("unit")))
            lost.append((_to_float(b.get("unusable_qty")) + _to_float(b.get("damaged_qty")), b.get("unit")))
    cans = [c for c in honey if c.get("status") in QC_RESULTS]
    for c in cans:
        (good if c["status"] == "Pass" else lost).append((c.get("net_weight_kg"), "kg"))
    return {"checked": len(checked) + len(cans), "good": by_unit(good), "damaged": by_unit(lost),
            "rejected": sum(1 for b in checked if box_status(b) == BOX_REJECTED)
            + sum(1 for c in cans if c["status"] == "Failed")}


def delivery_figures(batch_id):
    """What came with a delivery and what of it can be used, per unit."""
    boxes = db.query("receiving_boxes", batch_id=int(batch_id))
    honey = delivery_honey(batch_id)
    decided = [b for b in boxes if box_status(b) != BOX_AWAITING]
    return {
        "boxes": len(boxes), "containers": len(honey),
        "good": by_unit([(b.get("good_qty"), b.get("unit")) for b in boxes if box_status(b) == BOX_ACCEPTED]
                        + [(c.get("net_weight_kg"), "kg") for c in honey if c.get("status") == "Pass"]),
        "unusable": by_unit((b.get("unusable_qty"), b.get("unit")) for b in decided),
        "damaged": by_unit((b.get("damaged_qty"), b.get("unit")) for b in decided),
        "short": by_unit((b.get("short_qty"), b.get("unit")) for b in decided),
        "failed": by_unit((c.get("net_weight_kg"), "kg") for c in honey if c.get("status") == "Failed"),
    }


def unavailable_stock():
    """{material_id: {"hold": qty, "awaiting": qty}} — received but NOT
    available for production (SOP 5.8): on HOLD, or not yet inspected."""
    out = {}
    for b in db.read("receiving_boxes"):
        status = box_status(b)
        if status not in (BOX_HOLD, BOX_AWAITING):
            continue
        row = out.setdefault(b.get("material_id"), {"hold": 0.0, "awaiting": 0.0})
        if status == BOX_HOLD:
            row["hold"] = round(row["hold"] + _to_float(b.get("good_qty")), 3)
        else:
            row["awaiting"] = round(row["awaiting"]
                                    + _to_float(b.get("declared_qty")), 3)
    return out


def fefo_first(box):
    """The accepted box of the same item in the Storage Area that should be
    used before this one — earliest expiry first (FEFO), else earliest
    received (FIFO).  None when this box is next in line.  Expired boxes and
    boxes whose batch is used up are never "next"."""
    today = today_iso()
    used_up = {_batch_key(r["material_id"], r["batch_no"])
               for r in batch_rows(box.get("material_id")) if r["in_storage"] <= 0.0005}
    def order(b):
        return (b.get("expiry_date") or "9999-12-31", b.get("created_at") or "")
    earlier = [b for b in db.query("receiving_boxes",
                                   material_id=box.get("material_id"))
               if b["id"] != box["id"] and box_status(b) == BOX_ACCEPTED
               and (b.get("expiry_date") or "9999-12-31") >= today
               and _to_float(b.get("good_qty")) > 0
               and _batch_key(b.get("material_id"), b.get("lot_no")) not in used_up
               and box_stage(b) == "Storage Area" and order(b) < order(box)]
    return min(earlier, key=order) if earlier else None


def expires_earlier(first, box):
    """Whether ``first`` (see fefo_first) goes before the box for its expiry
    date, not because it was received earlier."""
    return bool(first.get("expiry_date")) and first["expiry_date"] != box.get("expiry_date")


# --- Batches & Expiry -------------------------------------------------------
def _batch_status(row, today):
    # Stock past its expiry says so, also when another box of the batch still
    # waits for its inspection.
    left = row["remaining"] > 0.0005
    if left and row["expiry_date"] and row["expiry_date"] < today:
        return "Expired", "badge-danger"
    if row["waiting"]:
        return "Waiting for inspection", "badge-warn"
    if left and row["days_left"] is not None and row["days_left"] <= EXPIRING_SOON_DAYS:
        return "Expiring soon", "badge-warn"
    return ("In stock", "badge-ok") if left else ("No stock left", "badge-muted")


def _batch_key(material_id, batch_no):
    try:
        mid = int(material_id)
    except (TypeError, ValueError):
        return None
    no = (batch_no or "").strip().upper()
    return (mid, no) if no else None


def in_unit(qty, unit, to_unit):
    """A quantity written in ``unit``, in the unit an item is counted in now
    (an item once counted in kilos may be counted in grams since)."""
    if unit and to_unit and po_unit_kind(to_unit, unit) == "measure":
        return convert_measure(qty, unit, to_unit)
    return _to_float(qty)


def _batch_usage(units):
    """(material_id, batch no.) -> [taken out, put back], from the records
    that name a batch: Supplies OUT / IN, what was released to and returned by
    the packing teams, and finished production batches (each dispensing
    line's batch no.); and what settle_batches took off a batch."""
    usage = {}

    def add(key, out=0.0, back=0.0, unit=None):
        if key:
            u = usage.setdefault(key, [0.0, 0.0])
            u[0] += in_unit(out, unit, units.get(key[0]))
            u[1] += in_unit(back, unit, units.get(key[0]))

    for mv in db.read("stock_movements"):
        if mv.get("batch_new"):
            continue                    # it started the batch: not a use
        key = _batch_key(mv.get("material_id"), mv.get("batch_no"))
        if mv.get("direction") == "OUT":
            add(key, out=_to_float(mv.get("qty")), unit=mv.get("unit"))
        else:
            add(key, back=_to_float(mv.get("qty")), unit=mv.get("unit"))
    for mv in db.read("packing_stock_moves"):
        if mv.get("item_type") == "material" and mv.get("lot_no"):
            key, qty = _batch_key(mv.get("item_id"), mv["lot_no"]), _to_float(mv.get("change_qty"))
            if mv.get("kind") == "released":
                add(key, out=qty)
            elif mv.get("kind") == "returned":
                add(key, back=-qty)
    for rec in db.read("batch_records"):
        if not rec.get("stock_posted"):
            continue
        for line in rec.get("dispensing") or []:
            add(_batch_key(line.get("material_id"), line.get("lot_no")),
                out=used_qty(line), unit=line.get("unit"))
    for cut in db.read("batch_shortages"):
        add(_batch_key(cut.get("material_id"), cut.get("batch_no")),
            out=_to_float(cut.get("qty")), unit=cut.get("unit"))
    return usage


def _apply_batch_usage(row, usage, today):
    """Work out what is left of a batch.  Boxes marked "Consumed" are used
    up; what the records say was taken out beyond that comes off the
    production area first, then storage.  Stock put back returns to storage."""
    out, back = usage or (0.0, 0.0)
    boxes_done = row["consumed"]
    row["records"] = (boxes_done, out, back)
    used = max(0.0, min(max(boxes_done, out) - back, row["accepted_qty"]))
    store, prod = row["in_storage"], row["in_production"]
    extra = used - boxes_done
    if extra >= 0:
        take = min(prod, extra)
        prod -= take
        store = max(0.0, store - (extra - take))
    else:
        store -= extra
    row["in_storage"], row["in_production"] = round(store, 3), round(prod, 3)
    row["consumed"] = round(used, 3)
    row["remaining"] = round(store + prod, 3)
    try:
        row["days_left"] = (date.fromisoformat(row["expiry_date"]) - date.fromisoformat(today)).days
    except ValueError:              # none, or an older record with a bad date
        row["days_left"] = None
    row["status"], row["badge"] = _batch_status(row, today)
    return row


def _match_batches_to_stock(rows, materials, today):
    """The batches of an item can't hold more than its stock.  What left the
    stock without naming a batch (a count, a stock edit, a batch of products
    whose dispensing sheet has no batch no.) came off the ones to use first.
    settle_batches keeps this when the stock leaves; here it is a safety net."""
    by_item = {}
    for row in rows:
        by_item.setdefault(row["material_id"], []).append(row)
    for material_id, group in by_item.items():
        stock = max(0.0, _to_float((materials.get(material_id) or {}).get("stock_qty")))
        over = round(sum(r["remaining"] for r in group) - stock, 3)
        for row in sorted(group, key=_fefo_key):
            if over <= 0.0005:
                break
            take = min(over, row["remaining"])
            if take <= 0:
                continue
            over = round(over - take, 3)
            prod = min(row["in_production"], take)
            row["in_production"] = round(row["in_production"] - prod, 3)
            row["in_storage"] = round(max(0.0, row["in_storage"] - (take - prod)), 3)
            row["consumed"] = round(row["consumed"] + take, 3)
            row["remaining"] = round(row["remaining"] - take, 3)
            row["status"], row["badge"] = _batch_status(row, today)


@db.atomic
def settle_batches(material_id=None, reference="", user_id=None):
    """Stock left without a batch no.: write down which batches it came off
    (the ones to use first), so that a later delivery doesn't change that.
    Only what exceeds the stock that never had a batch no.  A batch named for
    more than it held gave only what it held, also when more of it is accepted
    later.  Without ``material_id``: every item, for stock that left before
    this was kept."""
    rows = batch_rows(material_id, matched=False)
    before = [dict(r) for r in rows]
    _match_batches_to_stock(rows, {m["id"]: m for m in db.read("raw_materials")}, today_iso())
    for row, was in sorted(zip(rows, before), key=lambda pair: _fefo_key(pair[1])):
        gone, (_, out, back) = was["remaining"] - row["remaining"], was["records"]
        if gone > 0.0005 or out - back > was["accepted_qty"] + 0.0005:
            _note_batch(was, max(gone, 0.0), reference, user_id)


def _note_shortage(row, qty, reference, user_id, fix=False):
    db.insert("batch_shortages", {
        "material_id": int(row["material_id"]), "batch_no": row["batch_no"], "qty": round(qty, 6),
        "unit": row["unit"], "reference": str(reference or ""), "user_id": user_id,
        "created_at": now_iso(), "fix": fix})


def _note_batch(row, qty, reference, user_id):
    """``qty`` came off a batch without naming it (below zero: went back).
    First its records are made to say what it really gave: boxes marked
    Consumed may be ahead of them, or it was named for more than it held."""
    done, out, back = row["records"]
    fix = row["consumed"] + back - out
    if abs(fix) > 0.0005:
        _note_shortage(row, fix, reference, user_id, fix=True)
        out += fix
    if abs(qty) > 0.0005:
        _note_shortage(row, qty, reference, user_id)
    row["records"] = (done, out + qty, back)
    row["consumed"], row["remaining"] = row["consumed"] + qty, row["remaining"] - qty


def _batch_room(row):
    """The most a count can put back: what left by the records, not what the
    boxes marked Consumed took."""
    done, out, _ = row["records"]
    return max(0.0, min(out - done, row["consumed"]))


def _count_trail(material_id, rows):
    """([batch, qty] taken off without a batch named and still missing, [batch,
    qty] put back by the counts since stock last came in), the newest last.
    Batch None: stock with no batch no.  What one count took off and the next
    put back is crossed out, and the other way round."""
    taken, given, now = [], [], item_unit("material", material_id)
    for cut in db.query("batch_shortages", material_id=int(material_id)):
        key, qty = _batch_key(material_id, cut.get("batch_no")), in_unit(cut.get("qty"), cut.get("unit"), now)
        if not qty:
            given = []                  # stock came in (note_stock_in)
        if not qty or cut.get("fix") or (key and key not in rows):
            continue
        undone, left = (given if qty > 0 else taken), abs(qty)
        for entry in reversed(undone):
            if entry[0] == key:
                part = min(entry[1], left)
                entry[1], left = entry[1] - part, left - part
        undone[:] = [e for e in undone if e[1] > 0.0005]
        (taken if qty > 0 else given).append([key, abs(qty)])
    return taken, given


def _rows_by_batch(material_id):
    return {_batch_key(r["material_id"], r["batch_no"]): r for r in batch_rows(material_id, matched=False)}


def _loose_row(material_id):
    return {"material_id": material_id, "batch_no": "", "unit": item_unit("material", material_id)}


def take_off_batches(material, qty, reference="", user_id=None):
    """A count is about to take ``qty`` off.  First what the counts before it
    put back, the newest first (a wrong count is corrected); then the stock
    with no batch no.  settle_batches takes the rest off the batches.  Kept,
    so that correcting this count brings back exactly what was there."""
    rows, nowhere = _rows_by_batch(material["id"]), _loose_row(material["id"])
    if not rows:
        return
    loose = _to_float(material.get("stock_qty")) - sum(r["remaining"] for r in rows.values())
    for key, amount in reversed(_count_trail(material["id"], rows)[1]):
        take = min(qty, amount, rows[key]["remaining"] if key else loose)
        if take > 0.0005:
            if key:
                _note_batch(rows[key], take, reference, user_id)
            else:
                _note_shortage(nowhere, take, reference, user_id)
                loose -= take
            qty -= take
    if min(qty, loose) > 0.0005:
        _note_shortage(nowhere, min(qty, loose), reference, user_id)


def put_back_in_batches(material_id, qty, reference="", user_id=None):
    """A count found ``qty`` more: it goes back to where the last stock was
    taken off (settle_batches, take_off_batches), the newest first.  The rest
    is stock with no batch no."""
    rows, nowhere = _rows_by_batch(material_id), _loose_row(material_id)
    if not rows:
        return
    found = min(_to_float(qty), current_stock("material", material_id)
                - sum(r["remaining"] for r in rows.values()))
    for key, amount in reversed(_count_trail(material_id, rows)[0]):
        back = min(found, amount, _batch_room(rows[key]) if key else amount)
        if back > 0.0005:
            if key:
                _note_batch(rows[key], -back, reference, user_id)
            else:
                _note_shortage(nowhere, -back, reference, user_id)
            found -= back
    if found > 0.0005:
        _note_shortage(nowhere, -found, reference, user_id)


def note_stock_in(material_id, reference="", user_id=None):
    """Stock came in, not by a count: what the counts put back stands from now
    on, and what was returned to a batch by name is not missing from it any
    more.  More returned than the batch had given is stock with no batch no.:
    it must not hide what leaves the batch later."""
    rows = _rows_by_batch(material_id)
    for row in rows.values():
        done, out, back = row["records"]
        if back > max(done, out) + 0.0005:
            _note_batch(row, 0.0, reference, user_id)
    taken, given = _count_trail(material_id, rows)
    for key in {k for k, _ in taken if k}:
        extra = sum(q for k, q in taken if k == key) - _batch_room(rows[key])
        if extra > 0.0005:
            # Crossed out, while what the batch gave stays the same.
            _note_shortage(rows[key], -extra, reference, user_id)
            _note_shortage(rows[key], extra, reference, user_id, fix=True)
            given = True
    if given:
        _note_shortage(_loose_row(material_id), 0.0, reference, user_id)


def batch_rows(material_id=None, matched=True):
    """One row per batch no.: what was received and accepted, what is left
    in storage / the production area, and its expiry — newest first.
    Batches come from receiving (the boxes) and from stock taken in by hand
    on Supplies In / Out.  ``matched=False``: from the records alone, also
    when they add up to more than the stock."""
    today = today_iso()
    deliveries = {b["id"]: b for b in db.read("receiving_batches")}
    materials = {m["id"]: m for m in db.read("raw_materials")}
    usage = _batch_usage({mid: m.get("unit") for mid, m in materials.items()})
    if material_id is not None:
        material_id = int(material_id)
    groups = {}
    for box in db.read("receiving_boxes"):
        key = _batch_key(box.get("material_id"), box.get("lot_no"))
        if not key or (material_id is not None and key[0] != material_id):
            continue
        groups.setdefault(key, []).append(box)
    rows = []
    for key, boxes in groups.items():
        first = boxes[0]
        delivery = deliveries.get(first.get("batch_id")) or {}
        status_of = [box_status(b) for b in boxes]
        accepted = [b for b, s in zip(boxes, status_of) if s == BOX_ACCEPTED]
        unit = (materials.get(key[0]) or {}).get("unit") or first.get("unit") or ""

        def qty(where):
            return round(sum(in_unit(b.get("good_qty"), b.get("unit"), unit) for b in accepted
                             if box_stage(b) in where), 3)
        expiries = sorted(b["expiry_date"] for b in boxes if b.get("expiry_date"))
        mfgs = sorted(b["mfg_date"] for b in boxes if b.get("mfg_date"))
        row = {
            "batch_no": first["lot_no"], "material_id": first.get("material_id"),
            "material_name": first.get("material_name"), "unit": unit,
            "supplier_lot": first.get("supplier_lot") or "", "source": "Receiving",
            "delivery_id": first.get("batch_id"), "delivery_ref": delivery.get("ref_no") or "",
            "supplier_name": delivery.get("supplier_name") or "",
            "received_date": delivery.get("received_date") or local_day(first.get("created_at")),
            "boxes": len(boxes),
            "received_qty": round(sum(in_unit(b.get("declared_qty"), b.get("unit"), unit) for b in boxes), 3),
            "accepted_qty": round(sum(in_unit(b.get("good_qty"), b.get("unit"), unit) for b in accepted), 3),
            # An accepted box not yet moved on counts as in storage.
            "in_storage": qty(("Receiving Area", "Storage Area", None, "")),
            "in_production": qty(("Production Area",)),
            "consumed": qty(("Consumed",)),
            "waiting": sum(1 for s in status_of if s in (BOX_AWAITING, BOX_HOLD)),
            "expiry_date": expiries[0] if expiries else "",
            "mfg_date": mfgs[0] if mfgs else "",
        }
        rows.append(_apply_batch_usage(row, usage.get(key), today))
    for mv in db.read("stock_movements"):
        if not mv.get("batch_new"):
            continue
        key = _batch_key(mv.get("material_id"), mv.get("batch_no"))
        if not key or (material_id is not None and key[0] != material_id):
            continue
        unit = (materials.get(key[0]) or {}).get("unit") or mv.get("unit") or ""
        qty_in = round(in_unit(mv.get("qty"), mv.get("unit"), unit), 3)
        row = {
            "batch_no": mv["batch_no"], "material_id": mv.get("material_id"),
            "material_name": mv.get("material_name"), "unit": unit,
            "supplier_lot": "", "source": "Supplies IN",
            "delivery_id": None, "delivery_ref": mv.get("reference") or "SM-%d" % mv["id"],
            "supplier_name": mv.get("person") or "",
            "received_date": local_day(mv.get("moved_at")), "boxes": 0,
            "received_qty": qty_in, "accepted_qty": qty_in,
            "in_storage": qty_in, "in_production": 0.0, "consumed": 0.0, "waiting": 0,
            "expiry_date": mv.get("expiry_date") or "", "mfg_date": "",
        }
        rows.append(_apply_batch_usage(row, usage.get(key), today))
    if matched:
        _match_batches_to_stock(rows, materials, today)
    rows.sort(key=lambda r: (r["received_date"], r["batch_no"]), reverse=True)
    return rows


def _fefo_key(row):
    return (row["expiry_date"] or "9999-12-31", row["received_date"], row["batch_no"])


def batch_choices(material_id, stock_qty=None):
    """The batches of one item for a Supplies IN / OUT, the one to use first
    on top (FEFO, else FIFO), and how much of the stock has no batch no.
    (stock from before batch numbers).  Returns (rows, loose_qty)."""
    rows = [r for r in batch_rows(material_id)
            if r["remaining"] > 0.0005 or r["consumed"] > 0.0005]
    rows.sort(key=_fefo_key)
    if stock_qty is None:
        stock_qty = current_stock("material", material_id)
    batched = sum(r["remaining"] for r in rows)
    return rows, round(max(0.0, _to_float(stock_qty) - batched), 3)


def expiring_batches():
    """Batches with stock left that expired or expire within
    EXPIRING_SOON_DAYS — what to use (or pull) first."""
    rows = [r for r in batch_rows() if r["status"] in ("Expired", "Expiring soon")]
    rows.sort(key=lambda r: r["expiry_date"])
    return rows


def usable_batches(material_id=None, expired=False):
    """The batches production may use, the one to use first on top: stock
    left, not expired, earliest expiry (FEFO), else the oldest received
    (FIFO).  ``free`` is what is left less what batches in progress take.
    ``expired``: the expired ones too."""
    held = {}
    for rec in db.read("batch_records"):
        if rec.get("status") == "In Progress":
            for line in rec.get("dispensing") or []:
                key = _batch_key(line.get("material_id"), line.get("lot_no"))
                if key:
                    held[key] = held.get(key, 0.0) + _to_float(line.get("theoretical_qty"))
    rows = [dict(r, free=round(r["remaining"] - held.get(_batch_key(r["material_id"], r["batch_no"]), 0.0), 3))
            for r in batch_rows(material_id) if expired or r["status"] != "Expired"]
    return sorted((r for r in rows if r["free"] > 0.0005), key=_fefo_key)


def fefo_batch(material_id):
    """The batch of an item to use first, or None when nothing usable is left."""
    return next(iter(usable_batches(material_id)), None)


# --- Nonconforming Material Hold / Rejection Report (AFP-WH-FRM-003) -------
# Opened automatically for every box put on HOLD or REJECTED.  The receiving
# area records the containment (tag, segregate, block, notify supplier); QA
# or an authorized approver records the disposition, which is what finally
# releases a held box to stock or rejects it; then the report is closed.
@db.atomic
def raise_ncr(box, user_id, nc_types=None, nc_other="", save=True):
    """Open the hold / rejection report for a box (one per box).  With
    ``save=False`` it is only built (for the inspection's preview)."""
    existing = db.query("nonconformance_reports", box_id=box["id"])
    if existing:
        return existing[0]
    batch = db.get("receiving_batches", box.get("batch_id")) or {}
    types = [t for t in (nc_types or []) if t in NC_TYPES] or nc_types_for(box)
    other = (nc_other or "").strip()
    if not types and not other:
        other = "See findings"
    user = db.get("users", user_id) if user_id else None
    role = security.normalize_role((user or {}).get("role"))
    held = box_status(box) == BOX_HOLD
    findings = "; ".join(p for p in (
        (box.get("nonconformity") or "").strip(),
        "; ".join("%s: %s" % fp for fp in failed_points(box))) if p)
    record = {
        "report_no": _next_ref("NCR", "nonconformance_reports", "report_no"),
        "box_id": box["id"],
        "box_code": box.get("box_code"),
        "batch_id": box.get("batch_id"),
        "mrr_no": batch.get("ref_no"),
        "po_no": batch.get("po_no"),
        "supplier_id": batch.get("supplier_id"),
        "supplier_name": batch.get("supplier_name"),
        "material_id": box.get("material_id"),
        "material_name": box.get("material_name"),
        "lot_no": box.get("lot_no") or "",
        "unit": box.get("unit"),
        # On HOLD only the usable part waits (the rest is already written
        # off); a rejected box is rejected whole.
        "qty_affected": _to_float(box.get("good_qty") if held
                                  else box.get("declared_qty")),
        "raised_as": "Hold" if held else "Rejected",
        "reported_by": user_id,
        "department": security.ROLE_LABELS.get(role, ""),
        "nc_types": types,
        "nc_other": other,
        "findings": findings,
        "containment": [],
        "hold_location": "",
        "qty_segregated": None,
        "tag_no": "",
        "contained_by": None,
        "contained_at": None,
        "disposition": "",
        "disposition_details": "",
        "justification": "",
        "accepted_qty": None,
        "supplier_response": "",
        "disposed_by": None,
        "disposed_at": None,
        "qa_approved_by_name": "",
        "closure_verified_by_name": "",
        "closed_by": None,
        "closed_at": None,
        "status": NCR_OPEN,
        "created_at": now_iso(),
    }
    if not save:
        return record
    return db.insert("nonconformance_reports", record)


def backfill_ncrs():
    """Every box on HOLD or REJECTED must have its hold / rejection report
    (SOP sections 7 and 8) — open one for boxes from before the reports
    existed.  Safe to run on every start."""
    have = {r.get("box_id") for r in db.read("nonconformance_reports")}
    made = 0
    for box in db.read("receiving_boxes"):
        if box["id"] not in have and box_status(box) in (BOX_HOLD, BOX_REJECTED):
            raise_ncr(box, box.get("checked_by"))
            made += 1
    return made


@db.atomic
def ncr_for_box(box_id):
    """The box's hold / rejection report, opening one for a box held or
    rejected before these reports existed."""
    found = db.query("nonconformance_reports", box_id=int(box_id))
    if found:
        return found[0]
    box = db.get("receiving_boxes", box_id)
    if not box or box_status(box) not in (BOX_HOLD, BOX_REJECTED):
        return None
    return raise_ncr(box, box.get("checked_by"))


@db.atomic
def record_ncr_containment(ncr_id, user_id, actions, hold_location="",
                           qty_segregated=None, tag_no=""):
    """Section C — immediate containment, recorded by the receiving area."""
    ncr = db.get("nonconformance_reports", ncr_id)
    if not ncr:
        return None, "Report not found."
    if ncr.get("status") == NCR_CLOSED:
        return None, "This report is already closed."
    actions = [a for a in (actions or []) if a in NC_CONTAINMENT]
    missing = [a for a in _NC_CONTAINMENT_REQUIRED if a not in actions]
    if missing:
        return None, ("The SOP requires the material to be tagged, segregated "
                      "and blocked from production — still to do: %s."
                      % ", ".join(missing))
    if not (hold_location or "").strip():
        return None, "Say where the material is held (hold / quarantine location)."
    qty = (_to_float(qty_segregated) if qty_segregated not in (None, "")
           else _to_float(ncr.get("qty_affected")))
    if qty < 0:
        return None, "The quantity segregated cannot be negative."
    if qty > _to_float(ncr.get("qty_affected")) + 0.0005:
        return None, ("Only %s is affected, so no more than that can be segregated."
                      % fmt_qty(ncr.get("qty_affected"), ncr.get("unit") or ""))
    ncr = db.update("nonconformance_reports", ncr_id, {
        "containment": actions,
        "hold_location": hold_location.strip(),
        "qty_segregated": qty,
        "tag_no": (tag_no or "").strip() or ncr.get("box_code") or "",
        "contained_by": user_id,
        "contained_at": now_iso(),
    })
    return ncr, None


@db.atomic
def decide_ncr(ncr_id, user_id, disposition, details="", justification="",
               supplier_response="", accepted_qty=None, qa_approved_by_name=""):
    """Section D — the QA / authorized disposition.  For a box on HOLD this is
    the final decision: release, conditional acceptance or rework put its
    usable quantity into stock; anything else rejects it."""
    ncr = db.get("nonconformance_reports", ncr_id)
    if not ncr:
        return None, "Report not found."
    if ncr.get("status") != NCR_OPEN:
        return None, "A disposition is already recorded for %s." % ncr.get("report_no")
    if not ncr.get("contained_at"):
        return None, ("Record the containment first — the material must be "
                      "tagged, segregated and blocked before it is dispositioned.")
    if disposition not in NC_DISPOSITION_LABELS:
        return None, "Choose a disposition."
    if disposition in NC_NEEDS_JUSTIFICATION and not (justification or "").strip():
        return None, ("%s needs a documented technical justification."
                      % NC_DISPOSITION_LABELS[disposition])
    if not (qa_approved_by_name or "").strip():
        return None, "Enter the name of the QA / authorized approver."
    box = db.get("receiving_boxes", ncr.get("box_id")) or {}
    status = box_status(box)
    releases = disposition in NC_RELEASES
    if status == BOX_REJECTED and releases:
        return None, ("A rejected box can't be released — choose return, "
                      "replace, credit / refund or dispose.")
    expires = box.get("expiry_date") or ""
    if status == BOX_HOLD and disposition == "release" and expires and expires < today_iso():
        return None, ("It expired on %s: it no longer meets the requirements, so it can't simply be "
                      "released." % fmt_date(expires))
    if status == BOX_HOLD:
        note = "%s: %s" % (ncr.get("report_no"), NC_DISPOSITION_LABELS[disposition])
        if (details or "").strip():
            note += " — " + details.strip()
        box, err = decide_held_box(
            box["id"], "Accepted" if releases else "Rejected", user_id,
            note=note,
            # Only sorting splits a box: the others take all that is usable.
            accepted_qty=accepted_qty if disposition == "rework" and accepted_qty not in (None, "")
            else None)
        if err:
            return None, err
    elif status != BOX_REJECTED:
        return None, "Box %s is no longer on hold." % ncr.get("box_code")
    ncr = db.update("nonconformance_reports", ncr_id, {
        "disposition": disposition,
        "disposition_details": (details or "").strip(),
        "justification": (justification or "").strip(),
        "supplier_response": (supplier_response or "").strip()
                             or ncr.get("supplier_response") or "",
        "accepted_qty": _to_float(box.get("good_qty")) if releases else 0.0,
        "qa_approved_by_name": qa_approved_by_name.strip(),
        "disposed_by": user_id,
        "disposed_at": now_iso(),
        "status": NCR_DISPOSITIONED,
    })
    outcome = ("%s joins stock" % fmt_qty(ncr["accepted_qty"], ncr.get("unit") or "")
               if releases else "nothing joins stock")
    notify_team({"receiving_head", "production_head"},
                "%s (%s, %s): %s — %s." % (
                    ncr.get("report_no"), ncr.get("material_name"),
                    ncr.get("box_code"), NC_DISPOSITION_LABELS[disposition],
                    outcome),
                link="/receiving/ncr/%d" % int(ncr_id))
    return ncr, None


@db.atomic
def close_ncr(ncr_id, user_id, verified_by_name, supplier_response=""):
    """Section E — closure, once the disposition is carried out."""
    ncr = db.get("nonconformance_reports", ncr_id)
    if not ncr:
        return None, "Report not found."
    if ncr.get("status") == NCR_CLOSED:
        return None, "This report is already closed."
    if ncr.get("status") != NCR_DISPOSITIONED:
        return None, "Record the disposition before closing the report."
    if not (verified_by_name or "").strip():
        return None, "Enter who verified the closure."
    ncr = db.update("nonconformance_reports", ncr_id, {
        "supplier_response": (supplier_response or "").strip()
                             or ncr.get("supplier_response") or "",
        "closure_verified_by_name": verified_by_name.strip(),
        "closed_by": user_id,
        "closed_at": now_iso(),
        "status": NCR_CLOSED,
    })
    return ncr, None


def ncr_row(r):
    """A hold / rejection report shaped for the templates."""
    row = dict(r)
    row.update({
        "badge": NCR_BADGE.get(r.get("status"), "badge-muted"),
        "reported_by_name": user_name(r.get("reported_by")),
        "contained_by_name": user_name(r.get("contained_by")) if r.get("contained_by") else "",
        "disposed_by_name": user_name(r.get("disposed_by")) if r.get("disposed_by") else "",
        "closed_by_name": user_name(r.get("closed_by")) if r.get("closed_by") else "",
        "disposition_label": NC_DISPOSITION_LABELS.get(r.get("disposition"), ""),
        "created": fmt_dt(r.get("created_at")),
        "contained": fmt_dt(r.get("contained_at")),
        "disposed": fmt_dt(r.get("disposed_at")),
        "closed": fmt_dt(r.get("closed_at")),
    })
    return row


def ncr_rows(status=None):
    """Hold / rejection reports, newest first; ``status`` "open" = not closed."""
    rows = db.read("nonconformance_reports")
    if status == "open":
        rows = [r for r in rows if r.get("status") != NCR_CLOSED]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [ncr_row(r) for r in rows]


def box_qr_text(box, batch=None):
    """What a box's QR code carries: the code first (so any scanner finds it),
    then the item, quantity and delivery details, all on one line."""
    batch = batch or db.get("receiving_batches", box.get("batch_id")) or {}
    parts = [box.get("box_code") or box_token(box["id"]),
             box.get("material_name") or "",
             fmt_qty(box.get("declared_qty"), box.get("unit") or "")]
    if box.get("lot_no"):
        parts.append("Batch %s" % box.get("lot_no"))
    if box.get("expiry_date"):
        parts.append("Exp %s" % box.get("expiry_date"))
    parts += [batch.get("ref_no") or "",
              "Rcvd %s" % (batch.get("received_date") or ""),
              batch.get("supplier_name") or "",
              "Amamio Farm Products - Receiving Area"]
    return " | ".join(p for p in parts if p)


def box_track(box):
    """[(label, state)] for the flow track on a box's page."""
    status, stage = box_status(box), box_stage(box)
    if status == BOX_AWAITING:
        reached = 0
    elif status in (BOX_HOLD, BOX_REJECTED):
        reached = 1
    else:
        reached = {"Storage Area": 2, "Production Area": 3,
                   "Consumed": 4}.get(stage, 2)
    steps = []
    for i, label in enumerate(BOX_TRACK):
        if status == BOX_REJECTED and i > 1:
            break
        state = "done" if i < reached else ("now" if i == reached else "")
        steps.append((label, state))
    return steps


def receiving_box_rows(batch_id=None, status=None, limit=None):
    """Boxes shaped for the receiving templates."""
    boxes = db.read("receiving_boxes")
    if batch_id is not None:
        boxes = [b for b in boxes if b.get("batch_id") == int(batch_id)]
    if status:
        wanted = status if isinstance(status, (list, tuple, set)) else [status]
        boxes = [b for b in boxes if box_status(b) in wanted]
    boxes.sort(key=lambda b: (b.get("batch_id") or 0, b.get("seq") or 0))
    batches = {b["id"]: b for b in db.read("receiving_batches")}
    ncrs = {r.get("box_id"): r for r in db.read("nonconformance_reports")}
    materials = {m["id"]: m for m in db.read("raw_materials")}
    rows = []
    for b in boxes:
        batch = batches.get(b.get("batch_id"), {})
        status_now = box_status(b)
        ncr = ncrs.get(b["id"]) or {}
        rows.append({
            "id": b["id"], "box_code": b.get("box_code"), "seq": b.get("seq"),
            "lane": b.get("checklist_lane") if b.get("checklist_lane") in INSPECTION_LANES
                    else lane_for_material(materials.get(b.get("material_id"))),
            "material_id": b.get("material_id"),
            "material_name": b.get("material_name"), "unit": b.get("unit"),
            "track_mode": b.get("track_mode"),
            "track_label": TRACK_MODE_LABELS.get(b.get("track_mode"), ""),
            "declared_qty": b.get("declared_qty"),
            "lot_no": b.get("lot_no"), "expiry_date": b.get("expiry_date"),
            "supplier_lot": b.get("supplier_lot") or "", "mfg_date": b.get("mfg_date") or "",
            "packaging_condition": b.get("packaging_condition"),
            "temperature_c": b.get("temperature_c"),
            "good_qty": b.get("good_qty"),
            "unusable_qty": b.get("unusable_qty"),
            "unusable_reason": b.get("unusable_reason"),
            "damaged_qty": b.get("damaged_qty"),
            "damage_reason": b.get("damage_reason"),
            "cleaned": b.get("cleaned"),
            "visual_inspection": b.get("visual_inspection"),
            "coa_check": b.get("coa_check"),
            "sampling_test": b.get("sampling_test"),
            "acceptance_status": b.get("acceptance_status"),
            "nonconformity": b.get("nonconformity"),
            "action_taken": b.get("action_taken"),
            "verified_by_name": b.get("verified_by_name"),
            "visual_description": b.get("visual_description") or "",
            "inspection_no": b.get("inspection_no") or "",
            "short_qty": b.get("short_qty"),
            "checklist": b.get("checklist") or {},
            "photos": b.get("photos") or [],
            "test_parameter": b.get("test_parameter") or "",
            "test_spec": b.get("test_spec") or "",
            "test_result": b.get("test_result") or "",
            "test_method": b.get("test_method") or "",
            "ncr_id": ncr.get("id"), "ncr_no": ncr.get("report_no"),
            "ncr_status": ncr.get("status"),
            "status": status_now, "stage": box_stage(b),
            "badge": BOX_BADGE.get(status_now, "badge-muted"),
            "checked_by": user_name(b.get("checked_by")),
            "checked_at": fmt_dt(b.get("checked_at")),
            "received_at": fmt_dt(b.get("created_at")),
            "batch_ref": batch.get("ref_no"),
            "batch_id": b.get("batch_id"),
            "received_by_name": user_name(batch.get("received_by")),
            "po_no": batch.get("po_no"),
            "delivery_ref": batch.get("delivery_ref"),
            "supplier_name": batch.get("supplier_name"),
            "received_date": batch.get("received_date"),
        })
    if limit:
        rows = rows[-limit:]
    return rows


# --- Damage ledger ---------------------------------------------------------
def record_damage(source, reference, item_type, item_id, item_name, qty, unit,
                  reason, stage="", user_id=None, recorded_at=None):
    """One row per damage event, wherever in the flow it was spotted."""
    return db.insert("damage_records", {
        "source": source,
        "reference": reference,
        "item_type": item_type,
        "item_id": int(item_id) if item_id else None,
        "item_name": item_name,
        "qty": _to_float(qty),
        "unit": unit,
        "stage": stage,
        "reason": (reason or "").strip(),
        "recorded_by": user_id,
        "recorded_at": recorded_at or now_iso(),
    })


def damage_summary():
    """Totals per item, and per source {source: {unit: qty}} (kilos and
    pieces are never added together)."""
    by_item, by_source = {}, {}
    for d in db.read("damage_records"):
        qty = _to_float(d.get("qty"))
        key = (d.get("item_name") or "-", d.get("unit") or "")
        by_item[key] = by_item.get(key, 0.0) + qty
        src = d.get("source") or "other"
        units = by_source.setdefault(src, {})
        units[d.get("unit") or ""] = units.get(d.get("unit") or "", 0.0) + qty
    rows = [{"name": k[0], "unit": k[1], "qty": round(v, 3)}
            for k, v in by_item.items()]
    rows.sort(key=lambda r: r["qty"], reverse=True)
    return rows, by_source


# ===========================================================================
#  MODULE 2 - HONEY: containers, moisture / appearance QC, PASS or FAILED
# ===========================================================================
# Each honey container carries a QR code.  QC records moisture content and
# appearance; the result is PASS or FAILED only.
#   PASS   -> joins sellable honey stock and goes to the PASS products.
#   FAILED -> is never discarded: it is kept as "honey for processing" and
#             goes to the products that can still use it.
# Each container's honey is then allocated (in kg) to the products it went
# into, so every kilo can be traced.

# --- Product routing ------------------------------------------------------
# HONEY_PASS_PRODUCTS is what the "send honey to a product" form on a passed
# container offers; a production batch may use passed honey in any product
# whose recipe has it.  HONEY_FAIL_PRODUCTS are the products that may take
# honey for processing, by hand and in a batch.
HONEY_PASS_PRODUCTS = [
    "Pure Honey",
]
HONEY_FAIL_PRODUCTS = [
    "Honey Lemon Ginger Concentrate",
    "Honey Calamansi Concentrate",
    "Honey Infused Turmeric Ginger",
    "Honey Infused Ginger",
]

# What the inspection and container pages say about each result.
HONEY_GOES = {
    "Pass": "for selling, and for any product made with honey",
    "Failed": "kept as honey for processing: " + ", ".join(HONEY_FAIL_PRODUCTS),
}

HONEY_TRACK = ["Received", "Quality checked", "Routed", "Used in products"]
PROCESSING_HONEY = "Honey for Processing (QC failed)"


def honey_products_for(result):
    return HONEY_PASS_PRODUCTS if result == "Pass" else HONEY_FAIL_PRODUCTS


# Honey that left a container without going into a product.
HONEY_LOST = "Lost or spilled"


def _container_problem(net_weight_kg):
    """Why this can't be the net weight of one container, or None."""
    net = _to_float(net_weight_kg)
    if net <= 0:
        return "Net weight must be greater than zero."
    if net > 10000:
        return "%s in one container can't be right. Check the net weight." % fmt_qty(net, "kg")
    return None


@db.atomic
def create_honey_container(net_weight_kg, user_id, supplier_id=None,
                           source="Own harvest", harvest_date="",
                           received_date="", batch_ref="", gross_weight_kg=None,
                           tare_weight_kg=None, material_id=None,
                           receiving_batch_id=None, po_id=None, po_line_no=None,
                           harvest_location="", tree_type=""):
    net = _to_float(net_weight_kg)
    problem = _container_problem(net)
    if problem:
        return None, problem
    supplier = db.get("suppliers", supplier_id) if supplier_id else None
    container = db.insert("honey_containers", {
        "container_code": "",
        "batch_ref": (batch_ref or "").strip() or _next_ref(
            "HNY", "honey_containers", field="batch_ref"),
        "source": source,
        "supplier_id": int(supplier_id) if supplier_id else None,
        "supplier_name": supplier.get("name") if supplier else source,
        "harvest_date": harvest_date or "",
        "harvest_location": _origin_text(harvest_location),
        "tree_type": _origin_text(tree_type),
        "received_date": received_date or today_iso(),
        "gross_weight_kg": _to_float(gross_weight_kg) or None,
        "tare_weight_kg": _to_float(tare_weight_kg) or None,
        "net_weight_kg": net,
        "status": "Pending QC",
        "moisture_pct": None,
        "appearance": "",
        "qc_notes": "",
        "qc_by": None,
        "qc_at": None,
        "disposition": "",
        "allocated_to": "",
        "allocated_at": None,
        "allocated_kg": 0.0,
        "remaining_kg": net,
        "allocations": [],
        "material_id": int(material_id) if material_id else None,
        "created_by": user_id,
        "created_at": now_iso(),
        "receiving_batch_id": int(receiving_batch_id) if receiving_batch_id else None,
        "po_id": int(po_id) if po_id else None,
        "po_line_no": int(po_line_no) if po_line_no else None,
    })
    container = db.update("honey_containers", container["id"],
                          {"container_code": container_token(container["id"])})
    return container, None


def _origin_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:120]


def honey_origins():
    """(harvest locations, tree types) typed before, to suggest again."""
    found = {"harvest_location": {}, "tree_type": {}}
    for c in db.read("honey_containers"):
        for key, seen in found.items():
            text = (c.get(key) or "").strip()
            if text:
                seen.setdefault(text.lower(), text)
    return tuple(sorted(found[k].values(), key=str.lower)
                 for k in ("harvest_location", "tree_type"))


@db.atomic
def log_honey_containers(count, net_weight_kg, user_id, notify=True, **details):
    """Log ``count`` containers of the same weight in one go; one shared batch
    reference so they can be traced together.  Notifies production (unless
    a delivery sends its own notice)."""
    count, problem = box_count(count, "containers")
    problem = problem or _container_problem(net_weight_kg)
    for key, label in (("received_date", "the date received"), ("harvest_date", "the harvest date")):
        if details.get(key):
            details[key], bad_day = check_day(details[key], label, past=True)
            problem = problem or bad_day
    if details.get("received_date") and (details.get("harvest_date") or "") > details["received_date"]:
        problem = problem or "The harvest date can't be after the date received."
    if problem:
        return [], problem
    if not (details.get("batch_ref") or "").strip():
        details["batch_ref"] = _next_ref("HNY", "honey_containers",
                                         field="batch_ref")
    created = []
    for _ in range(count):
        container, err = create_honey_container(net_weight_kg, user_id,
                                                **details)
        if err:
            return created, err
        created.append(container)
    if not notify:
        return created, None
    notify_team({"production_head"},
                "Honey received — %d container(s), %s kg in total (%s). "
                "Ready for moisture & appearance check."
                % (len(created), fmt_qty(_to_float(net_weight_kg) * len(created)),
                   details["batch_ref"]),
                link="/honey/")
    return created, None


def log_honey_by_hand(form, user_id):
    """The "Log honey containers" form: (containers, error)."""
    source = form.get("source") or "Own harvest"
    if source not in ("Own harvest", "Supplier delivery", "Contract beekeeper"):
        return [], "Choose where the honey is from."
    supplier = None
    raw = (form.get("supplier_id") or "").strip()
    if source != "Own harvest" and raw:
        supplier = db.get("suppliers", raw) if raw.isdigit() else None
        if not supplier:
            return [], "Choose the supplier from the list."
    if source == "Supplier delivery":
        if not supplier:
            return [], "Choose the supplier this honey came from."
        if not supplier_approved(supplier):
            return [], ("%s is not on the Approved Supplier List — an Admin must approve the supplier "
                        "before its honey is received." % supplier.get("name"))
    net, weights = _to_float(form.get("net_weight_kg")), []
    for key, label in (("gross_weight_kg", "gross weight"), ("tare_weight_kg", "container (tare) weight")):
        typed = str(form.get(key) or "").strip()
        weights.append(_to_float(typed, -1.0) if typed else None)
        if weights[-1] is not None and weights[-1] < 0:
            return [], "Enter the %s as a number, zero or more." % label
    gross, tare = weights
    if gross is not None and tare is not None and abs(gross - tare - net) > 0.05:
        return [], ("%s gross less %s container is %s, not %s net. Check the weights."
                    % (fmt_qty(gross, "kg"), fmt_qty(tare, "kg"), fmt_qty(gross - tare, "kg"),
                       fmt_qty(net, "kg")))
    if gross is not None and gross < net - 0.05:
        return [], "The gross weight can't be less than the net weight."
    return log_honey_containers(
        form.get("count") or 1, net, user_id, supplier_id=supplier["id"] if supplier else None,
        source=source, harvest_date=form.get("harvest_date") or "",
        harvest_location=form.get("harvest_location") or "", tree_type=form.get("tree_type") or "",
        received_date=form.get("received_date") or today_iso(), batch_ref=form.get("batch_ref") or "",
        gross_weight_kg=gross, tare_weight_kg=tare)


def suggested_qc_result(moisture_pct, appearance):
    """The guide the checker sees before they confirm - never auto-applied."""
    moisture = _to_float(moisture_pct, -1)
    if moisture < 0:
        return ""
    if moisture > MOISTURE_PASS_MAX:
        return "Failed"
    if appearance in QC_FAIL_APPEARANCE:
        return "Failed"
    return "Pass"


@db.atomic
def record_honey_qc(container_id, result, moisture_pct, appearance, notes="",
                    user_id=None, harvest_location=None, tree_type=None):
    """Apply the Pass/Failed decision and route the container accordingly.
    The harvest location and tree type change only when they are given."""
    container = db.get("honey_containers", container_id)
    if not container:
        return None, "Container not found."
    if container.get("status") in QC_RESULTS:
        return None, ("Container %s was already checked (%s)."
                      % (container.get("container_code"),
                         container.get("status")))
    if result not in QC_RESULTS:
        return None, "The QC result must be Pass or Failed."
    moisture = _to_float(moisture_pct, -1)
    if moisture < 0 or moisture > 100:
        return None, "Enter a moisture content between 0 and 100 %."
    if not appearance:
        return None, "Select the appearance observed."

    disposition = DISPOSITION_PASS if result == "Pass" else DISPOSITION_FAIL
    origin = {key: _origin_text(value) for key, value in (
        ("harvest_location", harvest_location), ("tree_type", tree_type)) if value is not None}
    container = db.update("honey_containers", container_id, {
        **origin,
        "status": result,
        "moisture_pct": moisture,
        "appearance": appearance,
        "qc_notes": (notes or "").strip(),
        "qc_by": user_id,
        "qc_at": now_iso(),
        "disposition": disposition,
    })

    # Passed honey joins sellable raw-honey stock; failed honey is kept as its
    # own stock line for processing and is NOT added to the sellable pool.
    kg = _to_float(container.get("net_weight_kg"))
    if result == "Pass":
        material_id = container.get("material_id") or _honey_material_id()
        txn = "qc_passed"
    else:
        material_id = _processing_honey_id()
        txn = "qc_failed"
    if material_id:
        adjust_stock("material", material_id, kg, txn,
                     reference_id=container.get("container_code"),
                     user_id=user_id)
        db.update("honey_containers", container_id, {"material_id": material_id})
    # Received with a delivery / against a PO: both are brought up to date.
    if container.get("receiving_batch_id"):
        _refresh_batch_totals(container["receiving_batch_id"])
    if container.get("po_id"):
        import purchasing_service as pur
        pur.sync_po_receipts(container["po_id"])

    notify_team({"production_head", "receiving_head"},
                "Honey container %s %s QC (%.1f%% moisture, %s) — %s."
                % (container.get("container_code"),
                   "PASSED" if result == "Pass" else "FAILED", moisture,
                   appearance.lower(), disposition.lower()),
                link="/honey/%d" % int(container_id))
    return container, None


def _honey_material_id():
    """The raw material that sellable honey accumulates into."""
    for name in ("Raw Honey", "Honey"):
        found = db.query("raw_materials", name=name)
        if found:
            return found[0]["id"]
    return None


def _processing_honey_id():
    """Stock line for failed honey, created the first time it is needed."""
    found = db.query("raw_materials", name=PROCESSING_HONEY)
    if found:
        return found[0]["id"]
    return db.insert("raw_materials", {
        "name": PROCESSING_HONEY, "category": "raw", "subcategory": "Honey",
        "internal": True,       # made in the plant: never bought or received
        "unit": "kg", "track_mode": "weight", "stock_qty": 0.0,
        "reorder_level": 0, "supplier_id": None, "unit_cost": 0.0,
        "expiry_date": "", "storage_location": "Production Area",
        "created_at": now_iso(),
    })["id"]


def honey_remaining(container):
    """Kilos of a container not yet written off to a product."""
    return _to_float(container.get("remaining_kg", container.get("net_weight_kg")))


def honey_reserved(except_batch=None):
    """{container id: kg} promised to batches still in progress.  Read from
    the batches themselves, so a cancelled batch frees its honey at once."""
    held = {}
    for rec in db.read("batch_records"):
        if rec.get("status") != "In Progress" or rec["id"] == except_batch:
            continue
        for pick in rec.get("honey") or []:
            cid = pick.get("honey_container_id")
            held[cid] = held.get(cid, 0.0) + _to_float(pick.get("kg"))
    return held


def honey_batched():
    """{failed container id: kg} batches already used.  They take honey for
    processing from its total stock without naming a container, so what the
    stock lacks is counted off the containers received first."""
    failed = [c for c in db.read("honey_containers") if c.get("status") == "Failed"]
    material = db.query("raw_materials", name=PROCESSING_HONEY)
    if not failed or not material:
        return {}
    lacking = sum(honey_remaining(c) for c in failed) - _to_float(material[0].get("stock_qty"))
    used = {}
    for c in sorted(failed, key=lambda c: (c.get("received_date") or "", c["id"])):
        if lacking <= 0.0005:
            break
        used[c["id"]] = round(min(lacking, honey_remaining(c)), 3)
        lacking -= used[c["id"]]
    return used


def honey_available(container, reserved=None, batched=None):
    """What can still be taken from a container: left, minus what is reserved
    (passed honey) or what batches already used (failed honey)."""
    if container.get("status") == "Failed":
        taken = honey_batched() if batched is None else batched
    else:
        taken = honey_reserved() if reserved is None else reserved
    return round(max(0.0, honey_remaining(container) - taken.get(container["id"], 0.0)), 3)


def batch_loose_honey(rec, raw_id=None):
    """Kilos of Raw Honey a batch planned to take without naming a container.
    A batch started before containers were chosen has all of its honey so."""
    loose = rec.get("honey_unrecorded_kg")
    if loose is None:
        raw_id = raw_id or _honey_material_id()
        loose = sum(_to_float(l.get("theoretical_qty")) for l in rec.get("dispensing") or []
                    if raw_id and l.get("material_id") == raw_id) \
            - sum(_to_float(p.get("kg")) for p in rec.get("honey") or [])
    return round(max(0.0, _to_float(loose)), 3)


def honey_unrecorded_kg(except_batch=None):
    """Raw Honey in stock that is in no passed container (stock from before
    containers were logged), less what batches in progress already count on."""
    material = db.get("raw_materials", _honey_material_id())
    in_containers = sum(honey_remaining(c) for c in db.read("honey_containers")
                        if c.get("status") == "Pass")
    held = sum(batch_loose_honey(r, (material or {}).get("id")) for r in db.read("batch_records")
               if r.get("status") == "In Progress" and r["id"] != except_batch)
    return round(max(0.0, _to_float((material or {}).get("stock_qty")) - in_containers - held), 3)


def honey_floor():
    """The Raw Honey the passed containers still hold, plus what batches in
    progress take without naming a container: the stock can't go below it
    except through a container's page or a batch."""
    raw_id = _honey_material_id()
    return round(sum(honey_remaining(c) for c in db.read("honey_containers") if c.get("status") == "Pass")
                 + sum(batch_loose_honey(r, raw_id) for r in db.read("batch_records")
                       if r.get("status") == "In Progress"), 3)


def honey_floor_problem(material_id, new_qty):
    """Why Raw Honey can't be lowered to ``new_qty``, or None (any other
    material, or a stock that still covers its containers)."""
    if material_id != _honey_material_id() or new_qty >= current_stock("material", material_id):
        return None
    floor = honey_floor()
    if _to_float(new_qty) >= floor - 0.0005:
        return None
    return ("The checked honey containers and the batches in progress account for %s of the Raw Honey. "
            "Take honey out on its container's page (Honey Inspection), so the container and the stock "
            "stay the same." % fmt_qty(floor, "kg"))


def moisture_reading(container):
    """The reading that decides which containers may be mixed: 1 decimal."""
    return round(_to_float(container.get("moisture_pct")), 1)


def mergeable_honey():
    """Passed containers with honey free, grouped by moisture reading:
    [{"reading", "kg", "containers": [container + "available_kg"]}].  Only
    containers of one group may go into the same batch."""
    reserved = honey_reserved()
    groups = {}
    for c in db.read("honey_containers"):
        free = honey_available(c, reserved) if c.get("status") == "Pass" else 0
        if free > 0:
            groups.setdefault(moisture_reading(c), []).append(dict(c, available_kg=free))
    return [{"reading": reading, "kg": round(sum(c["available_kg"] for c in rows), 3),
             "containers": sorted(rows, key=lambda c: (c.get("received_date") or "", c["id"]))}
            for reading, rows in sorted(groups.items())]


def check_honey_picks(picks):
    """The containers and kilos chosen for a new batch: {container id: kg} ->
    (batch_honey rows, error).  They must have passed, share one moisture
    reading and still hold that much."""
    reserved = honey_reserved()
    rows, seen = [], set()
    for cid, kg in (picks or {}).items():
        kg = round(_to_float(kg, -1.0), 3)
        if kg == 0:
            continue
        container = db.get("honey_containers", cid)
        if not container:
            return None, "Choose the honey containers from the list."
        code = container.get("container_code")
        if container["id"] in seen:         # "2" and "02" are one container
            return None, "%s is listed twice. Enter its kilos once." % code
        seen.add(container["id"])
        if kg < 0:
            return None, "Enter how many kilos to take from %s." % code
        if container.get("status") != "Pass":
            return None, "%s has not passed the honey inspection, so it can't go into this batch." % code
        free = honey_available(container, reserved)
        if kg > free + 1e-6:
            return None, "Only %s is free in %s." % (fmt_qty(free, "kg"), code)
        rows.append({"honey_container_id": container["id"], "kg": kg, "used_kg": None,
                     "moisture_pct": container.get("moisture_pct"),
                     "_reading": moisture_reading(container)})
    readings = sorted({r.pop("_reading") for r in rows})
    if len(readings) > 1:
        return None, ("Only honey with the same moisture reading can be mixed. These containers "
                      "read %s." % ", ".join("%.1f%%" % r for r in readings))
    return rows, None


def _write_allocation(container, product, kg, user_id, **batch):
    allocations = list(container.get("allocations") or [])
    allocations.append(dict({"product": product, "kg": kg, "allocated_by": user_id,
                             "allocated_at": now_iso()}, **batch))
    names = []
    for a in allocations:
        if a["product"] not in names:
            names.append(a["product"])
    return db.update("honey_containers", container["id"], {
        "allocations": allocations,
        "allocated_kg": round(sum(_to_float(a.get("kg")) for a in allocations), 3),
        "remaining_kg": round(max(0.0, honey_remaining(container) - kg), 3),
        "allocated_to": ", ".join(names),
        "allocated_at": now_iso(),
    })


def allocate_batch_honey(container_id, kg, product, batch_id, batch_no, user_id=None):
    """Write what a finished batch took from a container.  The batch already
    checked the kilos and took the honey out of stock once, so any product
    may be named here and no stock moves."""
    container = db.get("honey_containers", container_id)
    if not container or kg <= 0:
        return None
    return _write_allocation(container, product, kg, user_id,
                             batch_record_id=batch_id, batch_no=batch_no)


def allocate_honey_container(container_id, product, kg, user_id=None):
    """Record how many kg of a checked container went into which product.

    A PASS container can only go to PASS products and a FAILED container to
    FAILED products.  Several allocations may be made until it is empty, but
    not of honey reserved for a batch in progress."""
    with db._lock:              # what is free is checked and taken in one go
        return _allocate_container(container_id, product, kg, user_id)


def _allocate_container(container_id, product, kg, user_id):
    container = db.get("honey_containers", container_id)
    if not container:
        return None, "Container not found."
    result = container.get("status")
    if result not in QC_RESULTS:
        return None, "Run the quality check before using this container."
    product = (product or "").strip()
    if product != HONEY_LOST and product not in honey_products_for(result):
        return None, ("Choose one of the products %s honey goes into."
                      % ("passed" if result == "Pass" else "failed"))
    free = honey_available(container)
    amount = _to_float(kg)          # "nan" is not a weight
    if amount <= 0:
        return None, "Enter how many kg were used."
    if amount > free + 1e-9:
        held = round(honey_remaining(container) - free, 3)
        why = "was already used by batches" if result == "Failed" else "is reserved for a batch in progress"
        return None, "Only %s kg is left in this container%s." % (
            fmt_qty(free), " (%s kg %s)" % (fmt_qty(held), why) if held > 0 else "")
    # The honey leaves the stock with the container (a batch takes its own).
    material = db.get("raw_materials", _honey_material_id() if result == "Pass" else _processing_honey_id())
    stock = _to_float((material or {}).get("stock_qty"))
    if amount > stock + 1e-6:
        return None, ("Only %s of %s is in stock, so %s can't be taken out. Check what batches already "
                      "used." % (fmt_qty(stock, "kg"), (material or {}).get("name") or "honey",
                                 fmt_qty(amount, "kg")))
    lost = product == HONEY_LOST
    adjust_stock("material", material["id"], -amount, "honey_lost" if lost else "honey_out",
                 reference_id=container.get("container_code"), user_id=user_id)
    if lost:
        record_damage("honey", container.get("container_code"), "material", material["id"],
                      material.get("name"), amount, "kg", HONEY_LOST, stage="Honey container",
                      user_id=user_id)
    return _write_allocation(container, product, amount, user_id), None


def honey_track(container):
    status = container.get("status")
    batched = honey_batched().get(container["id"], 0) if status == "Failed" else 0
    remaining = honey_remaining(container) - batched
    if status not in QC_RESULTS:
        reached = 1
    elif not container.get("allocations") and not batched:
        reached = 2
    else:
        reached = 3 if remaining > 0 else 4
    labels = list(HONEY_TRACK)
    if status in QC_RESULTS:
        labels[2] = "Routed: %s" % container.get("disposition")
    return [(label, "done" if i < reached else ("now" if i == reached else ""))
            for i, label in enumerate(labels)]


def honey_qr_text(container):
    parts = [container.get("container_code") or container_token(container["id"]),
             "Honey", fmt_qty(container.get("net_weight_kg"), "kg"),
             container.get("batch_ref") or "",
             "Rcvd %s" % (container.get("received_date") or ""),
             container.get("supplier_name") or container.get("source") or "",
             container.get("harvest_location") or "", container.get("tree_type") or "",
             "Amamio Farm Products - Honey"]
    return " | ".join(p for p in parts if p)


def honey_summary():
    containers = db.read("honey_containers")

    def _kg(rows):
        return round(sum(_to_float(c.get("net_weight_kg")) for c in rows), 2)

    pending = [c for c in containers if c.get("status") == "Pending QC"]
    passed = [c for c in containers if c.get("status") == "Pass"]
    failed = [c for c in containers if c.get("status") == "Failed"]
    checked = len(passed) + len(failed)
    batched = honey_batched()
    to_allocate = [c for c in passed + failed
                   if honey_remaining(c) - batched.get(c["id"], 0) > 0]
    return {
        "total": len(containers), "pending": len(pending),
        "passed": len(passed), "failed": len(failed),
        "pending_kg": _kg(pending), "passed_kg": _kg(passed),
        "failed_kg": _kg(failed),
        "to_allocate": len(to_allocate),
        "pass_rate": round(100.0 * len(passed) / checked, 1) if checked else 0.0,
        "avg_moisture": round(
            sum(_to_float(c.get("moisture_pct")) for c in passed + failed)
            / checked, 2) if checked else 0.0,
    }


def honey_origin_report(field):
    """Passed / failed kg by "harvest_location" or "tree_type", most first:
    [{"label", "passed", "failed", "total", "pass_rate", "containers"}]."""
    rows = {}
    for c in db.read("honey_containers"):
        if c.get("status") not in QC_RESULTS:
            continue
        label = (c.get(field) or "").strip()
        row = rows.setdefault(label.lower(), {
            "label": label or "Not recorded", "passed": 0.0, "failed": 0.0, "containers": 0})
        row["passed" if c["status"] == "Pass" else "failed"] += _to_float(c.get("net_weight_kg"))
        row["containers"] += 1
    out = []
    for row in rows.values():
        total = row["passed"] + row["failed"]
        out.append(dict(row, passed=round(row["passed"], 3), failed=round(row["failed"], 3),
                        total=round(total, 3),
                        pass_rate=round(100.0 * row["passed"] / total, 1) if total else 0.0))
    # Honey with no origin written down goes last, whatever its size.
    return sorted(out, key=lambda r: (r["label"] == "Not recorded", -r["total"], r["label"]))


def honey_product_totals():
    """kg of honey per destination product, split PASS / FAILED."""
    totals = {}
    for c in db.read("honey_containers"):
        for a in c.get("allocations") or []:
            key = (c.get("status"), a.get("product"))
            totals[key] = totals.get(key, 0.0) + _to_float(a.get("kg"))
    rows = [{"result": k[0], "product": k[1], "kg": round(v, 3)}
            for k, v in totals.items()]
    rows.sort(key=lambda r: (r["result"] != "Pass", -r["kg"]))
    return rows


# ===========================================================================
#  MODULE 4 - PACKING AREA: packed, then disbursed or handed to the courier
# ===========================================================================
# The packing team records, per run and channel (VIP / Shopee / TikTok /
# Lazada / Walk-in), how many items were PACKED, then whether the parcels
# were DISBURSED (handed straight to the customer, VIP buyer, walk-in or an
# internal requester) or DELIVERED TO THE LOGISTICS / COURIER (with the
# courier name and tracking number).
# Teams, their stock, packing requests, and making, packing or cancelling a run
# are in ``packing_service``.  Here: what a run's status means, sending it out,
# its label and the totals per channel.

DISPATCH_DISBURSED = "Disbursed"
DISPATCH_COURIER = "Handed to Courier"
DISPATCH_TYPES = [
    (DISPATCH_DISBURSED, "Disbursed",
     "Handed straight to the customer, VIP buyer, walk-in or another team"),
    (DISPATCH_COURIER, "Delivered to logistics / courier",
     "Picked up by J&T, SPX, Flash, LBC… with a tracking number"),
]
COURIERS = ["SPX Express (Shopee)", "J&T Express", "Flash Express", "LBC",
            "Ninja Van", "Lalamove", "Grab Express", "Own delivery", "Other"]
PACKING_FLOW = ["Packing", "Packed", "Disbursed / with courier"]
_LEGACY_PACKING_STATUS = {"Handed Over": DISPATCH_COURIER}


def packing_status(run):
    status = run.get("status")
    return _LEGACY_PACKING_STATUS.get(status, status)


def is_dispatched(run):
    return packing_status(run) in (DISPATCH_DISBURSED, DISPATCH_COURIER)


def dispatch_packing_run(run_id, dispatch_type, handed_to, user_id=None,
                         courier="", tracking_no="", parcel_count=None,
                         notes=""):
    """Record where packed parcels went: disbursed, or to the courier."""
    run = db.get("packing_runs", run_id)
    if not run:
        return None, "Packing run not found."
    if run.get("status") != "Packed":
        return None, "Only a packed run can be disbursed or handed over."
    if dispatch_type not in (DISPATCH_DISBURSED, DISPATCH_COURIER):
        return None, "Choose disbursed or delivered to the courier."
    if not (handed_to or "").strip():
        return None, ("Record who received the parcels."
                      if dispatch_type == DISPATCH_DISBURSED
                      else "Record the rider / courier staff who picked up.")
    if dispatch_type == DISPATCH_COURIER and not (courier or "").strip():
        return None, "Choose the courier."
    count = None
    if parcel_count not in (None, ""):
        try:
            count = int(parcel_count)
        except (TypeError, ValueError):
            return None, "The number of parcels must be a whole number."
        if count < 0 or too_large(count):
            return None, "Enter the number of parcels as a whole number, 0 or more."
    run = db.update("packing_runs", run_id, {
        "status": dispatch_type,
        "dispatch_type": dispatch_type,
        "handed_to": handed_to.strip(),
        "handed_at": now_iso(),
        "courier": (courier or "").strip() if dispatch_type == DISPATCH_COURIER
                   else "",
        "tracking_no": (tracking_no or run.get("tracking_no") or "").strip(),
        "parcel_count": count,
        "dispatch_notes": (notes or "").strip(),
        "dispatched_by": user_id,
    })
    where = ("disbursed to %s" % handed_to.strip()
             if dispatch_type == DISPATCH_DISBURSED
             else "handed to %s (%s)" % (courier.strip(), handed_to.strip()))
    # The Admin role can't open packing runs, so it isn't sent the link.
    notify_team({"packing_head", "super_admin"},
                "Packing run %s (%s, %s item(s)) %s."
                % (run.get("run_code"), run.get("channel"),
                   fmt_qty(run.get("total_qty")), where),
                link="/packing/%d" % int(run_id), admins=False)
    return run, None


def packing_track(run):
    status = packing_status(run)
    reached = {"In Progress": 0, "Packed": 1}.get(status, 2)
    labels = list(PACKING_FLOW)
    if is_dispatched(run):
        labels[2] = status
    return [(label, "done" if i < reached else ("now" if i == reached else ""))
            for i, label in enumerate(labels)]


def packing_qr_text(run):
    parts = [run.get("run_code") or packing_token(run["id"]),
             "Packed for %s" % (run.get("channel") or ""),
             "%s item(s)" % fmt_qty(run.get("total_qty")),
             run.get("order_ref") or "",
             run.get("pack_date") or "",
             "Packer %s" % (run.get("packer_name") or "-"),
             "Amamio Farm Products - Packing Area"]
    return " | ".join(p for p in parts if p)


def packing_summary(runs=None, date_from="", date_to=""):
    """Packed / disbursed / with-courier totals, per channel and overall.
    Damaged pieces of a run cancelled after it was packed still count: they
    stay written off, as on the damage report.
    The dates: packed and damaged by the day it was packed, disbursed and
    courier by the day it was sent out.  Waiting is of any date."""
    runs = db.read("packing_runs") if runs is None else runs

    def _between(day):
        return (not date_from or day >= date_from) and (not date_to or day <= date_to)

    sent = [r for r in runs if is_dispatched(r) and _between(
        local_day(r["handed_at"]) if r.get("handed_at") else r.get("pack_date") or "")]
    held = [r for r in runs if r.get("status") == "Packed"]
    runs = [r for r in runs if _between(r.get("pack_date") or "")]
    live = [r for r in runs if r.get("status") != "Cancelled"]
    lost = [r for r in runs if r.get("status") not in ("Cancelled", "In Progress")
            or r.get("packed_at")]

    def _qty(rows):
        return round(sum(_to_float(r.get("total_qty")) for r in rows), 2)

    def _split(rows, broken, out, waiting):
        packed = [r for r in rows if r.get("status") != "In Progress"]
        disbursed = [r for r in out if packing_status(r) == DISPATCH_DISBURSED]
        courier = [r for r in out if packing_status(r) == DISPATCH_COURIER]
        return {
            "runs": len(rows),
            "packed_qty": _qty(packed),
            "disbursed_qty": _qty(disbursed),
            "courier_qty": _qty(courier),
            "waiting_qty": _qty(waiting),
            "damaged": round(sum(_to_float(r.get("damaged_qty")) for r in broken), 2),
            "open": len([r for r in rows if r.get("status") == "In Progress"]),
            "waiting": len(waiting),
        }

    per_channel = []
    for channel in PACKING_CHANNELS:
        row = _split(*[[r for r in rows if r.get("channel") == channel]
                       for rows in (live, lost, sent, held)])
        row["channel"] = channel
        row["qty"] = row["packed_qty"]
        per_channel.append(row)
    overall = _split(live, lost, sent, held)
    return {
        "per_channel": per_channel,
        "total_runs": len(live),
        "total_qty": overall["packed_qty"],
        "packed_qty": overall["packed_qty"],
        "disbursed_qty": overall["disbursed_qty"],
        "courier_qty": overall["courier_qty"],
        "waiting_qty": overall["waiting_qty"],
        "open_runs": overall["open"],
        "packed_runs": overall["waiting"],
        "damaged": overall["damaged"],
    }


def qr_payload(token):
    """The full text a printed QR label carries for a code."""
    token = (token or "").strip().upper()
    prefix, _, rest = token.partition("-")
    try:
        if prefix == "RB":
            box = db.get("receiving_boxes", int(rest))
            return box_qr_text(box) if box else token
        if prefix == "HC":
            container = db.get("honey_containers", int(rest))
            return honey_qr_text(container) if container else token
        if prefix == "PK":
            run = db.get("packing_runs", int(rest))
            return packing_qr_text(run) if run else token
    except (TypeError, ValueError):
        pass
    return token


# ===========================================================================
#  ASSETS & MAINTENANCE
# ===========================================================================
MAINTENANCE_TYPES = ["Preventive", "Repair", "Inspection", "Calibration",
                     "Cleaning"]
MAINTENANCE_STATUS = ["Scheduled", "In Progress", "Completed", "Overdue"]
MAINTENANCE_BADGE = {
    "Scheduled": "badge-warn",
    "In Progress": "badge-warn",
    "Completed": "badge-ok",
    "Overdue": "badge-danger",
}
# Recording maintenance and what falls due live in assets_service.
