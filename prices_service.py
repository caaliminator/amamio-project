"""What each material has cost over time (``material_prices``).

A price is recorded when goods from a purchase order pass their check, once
per PO line.  Two figures are kept, both for one stock unit:

    price         what the supplier charged
    landed_price  the same with the line's share (by amount) of the PO's
                  freight, labor, other fees and tax, less its discount

The landed price becomes the material's ``unit_cost``: what batches, the value
of the stock and the cost of goods use.  Requests and new POs are filled in
with the price alone (``last_purchase_price``), as the fees are added to each
PO on their own.

When a PO line is in another unit than the stock (a box of an item counted in
pieces) the price of one stock unit can't be worked out: the row waits, marked
``needs_price``, until Finance or an Admin types it.

Every row keeps the unit it is a price of.  When a material is counted in
another unit from now on, its older prices stay on record but are never used
as its cost or compared with the new ones (``unit_changed``).
"""
import db
import services
from services import _to_float

PO, MANUAL, OPENING = "PO", "Manual", "Opening"
SOURCE_LABELS = {PO: "Purchase order", MANUAL: "Typed in", OPENING: "Price when tracking began"}
_SAME_UNIT = {"pcs": "pc", "piece": "pc", "pieces": "pc", "liter": "l", "litre": "l",
              "liters": "l", "litres": "l", **{u: "kg" for u in services.HONEY_KG_UNITS}}


def _unit(text):
    text = (text or "").strip().lower().rstrip(".")
    return _SAME_UNIT.get(text, text)


def same_unit(a, b):
    """The same unit, however it is spelled (pc / pcs; a blank one is pc)."""
    return _unit(a or "pc") == _unit(b or "pc")


def _order(row):
    return (row.get("effective_on") or "", row.get("id") or 0)


def history(material_id):
    """Every price of a material, oldest first."""
    return sorted(db.query("material_prices", material_id=int(material_id)), key=_order)


def by_material():
    """{material id: its rows, oldest first} — read once for a whole list."""
    out = {}
    for row in sorted(db.read("material_prices"), key=_order):
        out.setdefault(row.get("material_id"), []).append(row)
    return out


# --- What a purchase order says ----------------------------------------------
def landed_factor(po):
    """What the PO costs in all for each peso of goods on it."""
    goods = sum(_to_float(l.get("amount")) for l in po.get("items") or [])
    if goods <= 0:
        return 1.0
    extra = sum(_to_float(po.get(k)) for k in ("freight", "labor", "other_fees", "tax")) \
        - _to_float(po.get("discount"))
    return max(0.0, (goods + extra) / goods)


def _stock_unit_price(po, line, material):
    """The line's price for one stock unit, or None when it can't be told."""
    price = _to_float(line.get("unit_price"))
    if _unit(line.get("unit")) == _unit(material.get("unit") or "pc"):
        return round(price, 4)
    if services.is_honey_material(material) \
            and _unit(line.get("unit")) in services.HONEY_CONTAINER_UNITS:
        # Bought by the container, stocked by the kilo: all containers that
        # came, whatever their check said, as all of them are paid for.
        kilos = [_to_float(c.get("net_weight_kg")) for c in db.query("honey_containers", po_id=po["id"])
                 if c.get("po_line_no") == line.get("line_no")]
        if sum(kilos) > 0:
            return round(price * len(kilos) / sum(kilos), 4)
    return None


def _use(row):
    """The row's landed price becomes the material's cost, unless a newer
    price is already there or the material is counted in another unit now."""
    unit = (db.get("raw_materials", row["material_id"]) or {}).get("unit")
    if _to_float(row.get("landed_price")) <= 0 or not same_unit(row.get("unit"), unit):
        return
    newer = [r for r in history(row["material_id"]) if _order(r) > _order(row)
             and _to_float(r.get("landed_price")) > 0 and same_unit(r.get("unit"), unit)]
    if not newer:
        db.update("raw_materials", row["material_id"], {"unit_cost": row["landed_price"]})
        cost_known()


def cost_known():
    """A material's cost was saved: batches that used it before it had one
    can be costed now."""
    import costing_service
    costing_service.fill_missing()


def record_po(po, receipts, history_only=False):
    """Record the price of every line of ``po`` with something accepted
    (``receipts``: purchasing_service.po_receipts).  Safe to call again: a
    line has one row, corrected while more of its honey comes in.
    ``history_only`` rows (from before prices were kept) never touch the
    material's cost."""
    with db._lock:              # two boxes of one PO accepted at the same moment
        _record_lines(po, receipts, history_only)


def _record_lines(po, receipts, history_only):
    factor = landed_factor(po)
    for line in po.get("items") or []:
        if (receipts.get(line.get("line_no")) or {}).get("received", 0) <= 0 \
                or _to_float(line.get("unit_price")) <= 0:
            continue
        material = db.get("raw_materials", line["material_id"]) if line.get("material_id") else None
        if not material:
            continue
        price = _stock_unit_price(po, line, material)
        landed = round(price * factor, 4) if price is not None else None
        row = next((r for r in db.query("material_prices", po_id=po["id"])
                    if r.get("po_line_no") == line.get("line_no")), None)
        if row:
            if row.get("history_only") or row.get("needs_price") or row.get("typed_by") \
                    or price is None or not same_unit(row.get("unit"), material.get("unit")) \
                    or (row.get("price"), row.get("landed_price")) == (price, landed):
                continue
            _use(db.update("material_prices", row["id"], {"price": price, "landed_price": landed}))
            continue
        row = db.insert("material_prices", {
            "material_id": material["id"], "price": price, "landed_price": landed,
            "unit": material.get("unit") or "pc", "source": PO,
            "po_id": po["id"], "po_line_no": line.get("line_no"),
            "po_price": _to_float(line.get("unit_price")), "po_unit": line.get("unit") or "",
            "reference": "PO %s" % (po.get("po_no") or po["id"]),
            "supplier_id": po.get("supplier_id"), "supplier_name": po.get("supplier_name") or "",
            "needs_price": price is None, "history_only": history_only, "typed_by": None,
            "effective_on": _accepted_on(po, line) if history_only else services.today_iso(),
            "recorded_by": None, "created_at": services.now_iso(),
        })
        if history_only:
            continue
        if price is None:
            services.notify_team(
                ["finance_admin"], "PO %s: %s was bought by the %s but is counted by the %s. "
                "Enter its price per %s." % (po.get("po_no"), material.get("name"),
                                             line.get("unit") or "pack", row["unit"], row["unit"]),
                link="/material-prices/")
        else:
            _use(row)


def _accepted_on(po, line):
    """The day the last goods of an old PO line passed their check."""
    days = [b.get("checked_at") for b in db.query("receiving_boxes", po_id=po["id"])
            if b.get("po_line_no") == line.get("line_no")]
    days += [c.get("qc_at") for c in db.query("honey_containers", po_id=po["id"])
             if c.get("po_line_no") == line.get("line_no")]
    return max([services.local_day(d) for d in days if d]
               or [(po.get("approved_at") or services.today_iso())[:10]])


# --- Prices typed by hand -----------------------------------------------------
def log_manual(material_id, cost, user_id=None, reference=""):
    """A cost typed on the materials list (or with a new material)."""
    material = db.get("raw_materials", material_id)
    cost = round(_to_float(cost), 4)
    return db.insert("material_prices", {
        "material_id": material["id"], "price": cost, "landed_price": cost,
        "unit": material.get("unit") or "pc", "source": MANUAL, "po_id": None, "po_line_no": None,
        "po_price": None, "po_unit": "", "reference": reference, "supplier_id": None,
        "supplier_name": "", "needs_price": False, "history_only": False, "typed_by": user_id,
        "effective_on": services.today_iso(), "recorded_by": user_id,
        "created_at": services.now_iso(),
    })


def unit_changed(material_id):
    """The material is counted in another unit now: a PO line still waiting
    for a price is asked for in the new unit, or is settled when that is the
    unit it was bought in."""
    material = db.get("raw_materials", material_id)
    unit = material.get("unit") or "pc"
    for row in history(material_id):
        if not row.get("needs_price") or same_unit(row.get("unit"), unit):
            continue
        changes = {"unit": unit}
        if same_unit(row.get("po_unit"), unit) and _to_float(row.get("po_price")) > 0:
            po = db.get("purchase_orders", row.get("po_id")) or {}
            changes.update(price=_to_float(row["po_price"]), needs_price=False,
                           landed_price=round(_to_float(row["po_price"]) * landed_factor(po), 4))
        row = db.update("material_prices", row["id"], changes)
        if not row.get("needs_price") and not row.get("history_only"):
            _use(row)


@db.atomic
def set_needed_price(row_id, price, user, unit=None):
    """Type the price of one stock unit for a PO line bought in another unit.
    ``unit`` is the unit the form asked for: a price typed for another one
    than the material is counted in now is refused.  Returns (row, error)."""
    row = db.get("material_prices", row_id)
    if row:
        counted = (db.get("raw_materials", row["material_id"]) or {}).get("unit") or "pc"
        if not same_unit(row.get("unit"), counted):
            unit = unit or row.get("unit") or "pc"
            unit_changed(row["material_id"])
            row = db.get("material_prices", row_id)
        if row.get("needs_price") and unit and not same_unit(unit, counted):
            return None, "It is counted by the %s now, not by the %s. Enter the price per %s." % (
                counted, unit, counted)
    if not row or not row.get("needs_price"):
        return None, "This price was already entered."
    price = round(_to_float(price), 4)
    if not 0 < price < 1e9:
        return None, "Enter the price per %s, more than zero." % (row.get("unit") or "unit")
    po = db.get("purchase_orders", row.get("po_id")) or {}
    row = db.update("material_prices", row["id"], {
        "price": price, "landed_price": round(price * landed_factor(po), 4),
        "needs_price": False, "typed_by": user["id"], "recorded_by": user["id"]})
    if not row.get("history_only"):
        _use(row)
    return row, None


def needed():
    """PO lines waiting for a price per stock unit, oldest first."""
    materials = {m["id"]: m for m in db.read("raw_materials")}
    return [dict(r, material=materials[r["material_id"]]) for r in
            sorted(db.read("material_prices"), key=_order)
            if r.get("needs_price") and r["material_id"] in materials]


# --- What to expect to pay ----------------------------------------------------
def last_paid(material_id, rows=None):
    """The latest PO row of a material (its po_price per po_unit), or None."""
    rows = history(material_id) if rows is None else rows
    return next((r for r in reversed(rows) if r.get("source") == PO), None)


def last_purchase_price(material_id, rows=None):
    """The price of one stock unit before freight, fees and tax: the last one
    paid or typed in, else the material's cost."""
    rows = history(material_id) if rows is None else rows
    material = db.get("raw_materials", material_id) or {}
    for r in reversed(rows):
        if r.get("source") != OPENING and _to_float(r.get("price")) > 0 \
                and _unit(r.get("unit")) == _unit(material.get("unit") or "pc"):
            return _to_float(r["price"])
    return _to_float(material.get("unit_cost"))


def price_in_unit(material, unit, rows=None):
    """What to expect to pay for one ``unit`` of a material on a request or a
    PO; 0 when it isn't known in that unit (never the price of another)."""
    if not material:
        return 0.0
    rows = history(material["id"]) if rows is None else rows
    if _unit(unit) == _unit(material.get("unit") or "pc"):
        return last_purchase_price(material["id"], rows)
    return next((_to_float(r.get("po_price")) for r in reversed(rows)
                 if r.get("source") == PO and _unit(r.get("po_unit")) == _unit(unit)), 0.0)


# --- The page -----------------------------------------------------------------
def _change(now, before):
    return round(100.0 * (now - before) / before, 1) if now and before else None


def with_changes(rows):
    """History rows with the change of the landed price against the one before
    it in the same unit (a price per box says nothing about one per piece)."""
    out, before = [], {}
    for r in rows:
        landed, unit = _to_float(r.get("landed_price")), _unit(r.get("unit") or "pc")
        out.append(dict(r, label=SOURCE_LABELS.get(r.get("source"), r.get("source")),
                        change=_change(landed, before.get(unit))))
        before[unit] = landed or before.get(unit)
    return out


def summary(material, rows):
    """Current and previous cost of a material and the change between them."""
    # (A material now counted in another unit can't be compared with before.)
    known = [r for r in rows if _to_float(r.get("landed_price")) > 0
             and _unit(r.get("unit")) == _unit(material.get("unit") or "pc")]
    current = services.material_unit_cost(material)
    # The cost may have been set outside this list: then the last row is
    # already the previous one.
    if known and current is not None and abs(_to_float(known[-1]["landed_price"]) - current) < 0.005:
        earlier, since = known[:-1], known[-1].get("effective_on")
    else:
        earlier, since = known, ""
    previous = _to_float(earlier[-1]["landed_price"]) if earlier else None
    return {"id": material["id"], "name": material.get("name"), "unit": material.get("unit") or "pc",
            "category": dict(services.MATERIAL_CATEGORIES).get(services.material_category(material), "Other"),
            "current": current, "since": since, "previous": previous,
            "change": _change(current, previous), "paid": last_paid(material["id"], rows),
            "waiting": any(r.get("needs_price") for r in rows)}


def overview():
    index = by_material()
    return [summary(m, index.get(m["id"], [])) for m in services.purchasable_materials()]


# --- Starting the history -----------------------------------------------------
def begin():
    """The first rows: PO lines accepted before prices were kept, as history
    only, and one opening price for each material that is bought.  Safe to run
    again.  Returns (opening rows, PO rows) added."""
    import purchasing_service as pur
    before = len(db.read("material_prices"))
    for po in sorted(db.read("purchase_orders"), key=lambda p: p["id"]):
        if po.get("approved_at"):
            record_po(po, pur.po_receipts(po), history_only=True)
    from_pos = len(db.read("material_prices")) - before
    opened = {r["material_id"] for r in db.read("material_prices") if r.get("source") == OPENING}
    rows = []
    for m in db.read("raw_materials"):
        if m["id"] in opened or not services.is_purchasable(m):
            continue
        cost = _to_float(m.get("unit_cost"))
        rows.append({
            "material_id": m["id"], "price": cost or None, "landed_price": cost or None,
            "unit": m.get("unit") or "pc", "source": OPENING, "po_id": None, "po_line_no": None,
            "po_price": None, "po_unit": "", "reference": "", "supplier_id": None,
            "supplier_name": "", "needs_price": False, "history_only": True, "typed_by": None,
            "effective_on": services.today_iso(), "recorded_by": None,
            "created_at": services.now_iso(),
        })
    db.insert_many("material_prices", rows)
    return len(rows), from_pos
