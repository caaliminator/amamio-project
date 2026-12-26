"""Production records — the client's three paper forms, as guided flows.

* Batch Manufacturing Record (BMR)  -> ``batch_records`` (children
  ``dispensing`` and ``steps``).  A batch moves Dispensing -> Procedure ->
  Yield & QA -> Done; finishing it is the only place stock moves.
* Daily Production Report           -> computed from ``inventory_transactions``
  (item_type "product"): positive change = IN, negative = OUT.
* Retention Record                  -> ``retention_samples``.

All stock changes go through ``services.adjust_stock`` so the ledger stays the
single source of truth.
"""
import calendar
import sys
import traceback
from datetime import date, datetime, timedelta, timezone

import costing_service
import db
import services
from services import _to_float, now_iso, today_iso

# --- Constants -------------------------------------------------------------
IN_PROGRESS = "In Progress"
COMPLETED = "Completed"
CANCELLED = "Cancelled"
APPROVED = "APPROVED"
DISAPPROVED = "DISAPPROVED"
DISPOSITIONS = [APPROVED, DISAPPROVED]

RETAINED = "Retained"
DISPOSED = "Disposed"

GROUP_ORDER = ["Honey Products", "Cacao Products", "Coffee Products",
               "Powder", "Others"]

TRACK = ["Dispensing", "Procedure", "Yield & QA", "Done"]
STAGE_INDEX = {"dispensing": 0, "procedure": 1, "finish": 2, "done": 3}

SHELF_LIFE_MONTHS = 12

# Procedure templates, as the client writes them on the BMR (upper case).
MORINGA_STEPS = [
    "QUALITY INSPECTION", "WASHING OF MORINGA LEAVES",
    "DEHYDRATING MORINGA LEAVES", "GRINDING", "SIFTING", "OVEN HEATING",
    "PACKAGING", "LABELING & MARKING", "FINISHED PRODUCT",
]
_TAIL = ["LABELING & MARKING", "FINISHED PRODUCT"]
PROCEDURES = {
    "moringa": MORINGA_STEPS,
    "powder": ["QUALITY INSPECTION", "WASHING OF RAW MATERIALS",
               "PEELING & SLICING", "DEHYDRATING", "GRINDING", "SIFTING",
               "OVEN HEATING", "PACKAGING"] + _TAIL,
    "concentrate": ["QUALITY INSPECTION", "WASHING OF RAW MATERIALS",
                    "PEELING & SLICING", "EXTRACTION / JUICING",
                    "MIXING WITH HONEY", "HEATING / PASTEURIZATION", "COOLING",
                    "BOTTLE SANITATION", "FILLING / BOTTLING",
                    "CAPPING & SEALING"] + _TAIL,
    "pure_honey": ["QUALITY INSPECTION (MOISTURE & APPEARANCE)",
                   "STRAINING / FILTERING", "SETTLING", "BOTTLE SANITATION",
                   "FILLING", "CAPPING & SEALING"] + _TAIL,
    "comb_honey": ["QUALITY INSPECTION (MOISTURE & APPEARANCE)",
                   "STRAINING / FILTERING", "COMB CUTTING", "JAR SANITATION",
                   "PLACING OF COMB & FILLING", "CAPPING & SEALING"] + _TAIL,
    "vinegar": ["QUALITY INSPECTION", "MIXING", "FERMENTATION", "FILTERING",
                "BOTTLE SANITATION", "BOTTLING", "CAPPING & SEALING"] + _TAIL,
    "tableya": ["QUALITY INSPECTION OF CACAO BEANS", "SORTING", "ROASTING",
                "COOLING", "WINNOWING (DEHULLING)", "GRINDING", "MOLDING",
                "COOLING & SETTING", "PACKAGING"] + _TAIL,
    "cacao_powder": ["QUALITY INSPECTION OF CACAO BEANS", "SORTING", "ROASTING",
                     "COOLING", "WINNOWING (DEHULLING)", "GRINDING", "PRESSING",
                     "SIFTING", "PACKAGING"] + _TAIL,
    "cacao_nibs": ["QUALITY INSPECTION OF CACAO BEANS", "SORTING", "ROASTING",
                   "COOLING", "CRACKING & WINNOWING", "PACKAGING"] + _TAIL,
    "cacao_butter": ["QUALITY INSPECTION OF CACAO BEANS", "ROASTING",
                     "WINNOWING (DEHULLING)", "GRINDING", "PRESSING",
                     "FILTERING", "FILLING", "COOLING & SETTING"] + _TAIL,
    "coffee": ["QUALITY INSPECTION OF GREEN BEANS", "SORTING", "ROASTING",
               "COOLING", "GRINDING", "PACKAGING"] + _TAIL,
    "corn_coffee": ["QUALITY INSPECTION OF CORN", "WASHING", "SUN DRYING",
                    "ROASTING", "COOLING", "GRINDING", "SIFTING",
                    "PACKAGING"] + _TAIL,
    "chips": ["QUALITY INSPECTION", "PEELING & SLICING", "FRYING",
              "DRAINING & COOLING", "PACKAGING"] + _TAIL,
    "oil": ["QUALITY INSPECTION", "MIXING", "BOTTLE SANITATION", "FILLING",
            "CAPPING & SEALING"] + _TAIL,
    "lip": ["QUALITY INSPECTION", "MELTING OF BASE", "MIXING", "FILLING",
            "COOLING & SETTING", "CAPPING"] + _TAIL,
    "generic": ["QUALITY INSPECTION", "PREPARATION OF RAW MATERIALS",
                "PROCESSING", "PACKAGING"] + _TAIL,
}


def procedure_key(product):
    """Which procedure template fits this product (by family / name)."""
    if not product:
        return "generic"
    text = ("%s %s" % (product.get("family") or "", product.get("name") or "")).lower()
    group = (product.get("product_group") or "").lower()
    rules = [
        ("moringa", "moringa"),
        ("concentrate", "concentrate"), ("infused", "concentrate"),
        ("vinegar", "vinegar"), ("comb", "comb_honey"),
        ("tableya", "tableya"), ("nibs", "cacao_nibs"),
        ("cacao butter", "cacao_butter"), ("cacao powder", "cacao_powder"),
        ("corn coffee", "corn_coffee"), ("coffee", "coffee"),
        ("chips", "chips"), ("liniment", "oil"), ("lip", "lip"),
        ("powder", "powder"), ("honey", "pure_honey"),
    ]
    for needle, key in rules:
        if needle in text:
            return key
    if "honey" in group:
        return "pure_honey"
    if "coffee" in group:
        return "coffee"
    return "generic"


def procedure_for(product):
    return list(PROCEDURES[procedure_key(product)])


# --- Small helpers -----------------------------------------------------------
def _clean(value, limit=200):
    return (value or "").strip()[:limit]


def _date_or_blank(value):
    value = (value or "").strip()[:10]
    if not value:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return ""


def _dt_or_blank(value):
    """'2026-10-16T08:30' (datetime-local) or '' if unparseable."""
    value = (value or "").strip()[:16]
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return ""


def add_months(day, months):
    """Same day ``months`` later (clamped to the month's last day)."""
    if isinstance(day, str):
        day = date.fromisoformat(day)
    month0 = day.month - 1 + months
    year = day.year + month0 // 12
    month = month0 % 12 + 1
    return day.replace(year=year, month=month,
                       day=min(day.day, calendar.monthrange(year, month)[1]))


def default_expiry(production_date=None):
    base = production_date or today_iso()
    try:
        return add_months(base, SHELF_LIFE_MONTHS).isoformat()
    except ValueError:
        return add_months(date.today(), SHELF_LIFE_MONTHS).isoformat()


def local_date(timestamp):
    """Ledger timestamps are UTC ISO strings; report them on the local day."""
    return services.local_day(timestamp)


def fmt_local(value):
    """'2026-10-16T08:30' -> '2026-10-16 08:30'."""
    return (value or "")[:16].replace("T", " ")


# --- Catalog for the start wizard ---------------------------------------------
def _sorted_products():
    return sorted(db.read("products"),
                  key=lambda p: (int(p.get("sort_order") or 9999), p.get("name") or ""))


def product_groups():
    """[(group, [product, ...]), ...] in Daily Production Report order."""
    groups = {}
    for p in _sorted_products():
        groups.setdefault(p.get("product_group") or "Others", []).append(p)
    ordered = [g for g in GROUP_ORDER if g in groups]
    ordered += sorted(g for g in groups if g not in GROUP_ORDER)
    return [(g, groups[g]) for g in ordered]


def active_product_groups():
    """The groups with only the products made now — for starting a batch.
    (Reports and retention use product_groups: archived products have a
    history.)"""
    groups = [(g, [p for p in rows if services.is_active(p)])
              for g, rows in product_groups()]
    return [(g, rows) for g, rows in groups if rows]


def ingredient_materials():
    """Materials that can be dispensed into a batch (raw + packaging first)."""
    rank = {"raw": 0, "packaging": 1}
    rows = [m for m in db.read("raw_materials")
            if m.get("category") in ("raw", "packaging", "cleaning", None, "")]
    return sorted(rows, key=lambda m: (rank.get(m.get("category"), 2),
                                       m.get("name") or ""))


def wizard_data():
    """What the start wizard's page script needs to pre-fill lines and steps.
    A recipe line with ``ask`` starts blank; its ``qty_per_unit`` is then only
    an estimate (None = nothing to estimate from) and ``source`` says why.
    ``honey`` lists the passed containers that may be combined."""
    facts = services.RecipeFacts()
    boms = {}
    for product in facts.products.values():
        rows = [{"material_id": r["material_id"], "qty_per_unit": r["qty_per_unit"],
                 "ask": r["ask"], "source": r["source"]}
                for r in services.requirements_for(product["id"], 1, facts)]
        if rows:
            boms[str(product["id"])] = rows
    lots = {}
    for b in services.usable_batches():         # the one to use first on top
        lots.setdefault(b["material_id"], []).append(
            {"no": b["batch_no"], "expiry": b["expiry_date"] or "", "free": b["free"]})
    materials = {str(m["id"]): {"name": m.get("name"), "unit": m.get("unit") or "",
                                "stock": _to_float(m.get("stock_qty")), "source": _source(m),
                                "lots": lots.get(m["id"], []),
                                "packaging": services.material_category(m) == "packaging"}
                 for m in db.read("raw_materials")}
    products, sizes = {}, {}
    for p in sorted(db.read("products"), key=lambda p: (_to_float(p.get("size_qty")), p["id"])):
        products[str(p["id"])] = {
            "name": p.get("name"), "unit": p.get("unit") or "unit",
            "size": p.get("variant") or p.get("name"), "family": p.get("family") or "",
            "steps": procedure_for(p),
            "honey": procedure_key(p) in ("pure_honey", "comb_honey"),
            "processing": p.get("family") in services.HONEY_FAIL_PRODUCTS}
        if services.is_active(p) and p.get("family"):
            sizes.setdefault(p["family"], []).append(p["id"])
    honey = {
        "raw": services._honey_material_id(), "processing": processing_honey_id(),
        "kg_per_liter": facts.honey_kg_per_liter, "unrecorded": services.honey_unrecorded_kg(),
        "groups": [{"reading": g["reading"], "kg": g["kg"], "containers": [
            {"id": c["id"], "code": c.get("container_code"), "kg": c["available_kg"],
             "from": c.get("harvest_location") or c.get("supplier_name") or c.get("source") or "",
             "tree": c.get("tree_type") or "", "received": c.get("received_date") or ""}
            for c in g["containers"]]} for g in services.mergeable_honey()]}
    return {"boms": boms, "materials": materials, "products": products, "sizes": sizes,
            "honey": honey}


def processing_honey_id():
    """The stock line of honey that failed its check, or None when none did."""
    return next((m["id"] for m in db.read("raw_materials")
                 if m.get("name") == services.PROCESSING_HONEY), None)


def batch_requirements(outputs, facts=None):
    """What several sizes need together: each size's recipe x its own
    quantity, added up per material.  ``outputs``: [(product_id, qty), ...].
    Rows as services.requirements_for gives them."""
    facts = facts or services.RecipeFacts()
    rows = {}
    for product_id, qty in outputs:
        for r in services.requirements_for(product_id, qty, facts):
            seen = rows.get(r["material_id"])
            if not seen:
                rows[r["material_id"]] = dict(r)
                continue
            known = seen["required"] is not None and r["required"] is not None
            seen["required"] = seen["required"] + r["required"] if known else None
            seen["shortfall"] = max(0.0, seen["required"] - r["on_hand"]) if known else None
            seen["ask"] = seen["ask"] or r["ask"]
            if r["source"] and r["source"] not in (seen["source"] or ""):
                seen["source"] = "; ".join(s for s in (seen["source"], r["source"]) if s)
    return list(rows.values())


def default_dispensing(product_id, batch_size, outputs=None):
    """BOM x batch size as editable dispensing lines, added up over the sizes
    when the batch fills several (``outputs``: [(product_id, qty), ...]).  A
    line whose amount is weighed when the batch starts has no
    ``theoretical_qty`` (None) yet."""
    rows = []
    for r in batch_requirements(outputs or [(product_id, _to_float(batch_size))]):
        qty = None if r["ask"] or r["required"] is None else services.dispense_qty(r["required"], r["unit"])
        for lot, part in split_over_lots(r["material_id"], qty):
            rows.append({"material_id": r["material_id"], "ingredient": r["material_name"],
                         "lot_no": lot.get("batch_no") or "", "expiry_date": lot.get("expiry_date") or "",
                         "theoretical_qty": part, "ask": r["ask"], "unit": r["unit"] or ""})
    return rows


def split_over_lots(material_id, qty):
    """[(batch, qty), ...]: an amount taken from the batches to use first
    (FEFO), then from the next ones.  What no batch covers has none ({}): it
    is stock from before batch numbers, or not there yet."""
    lots = [] if material_id == services._honey_material_id() else services.usable_batches(material_id)
    if qty is None:                 # weighed when the batch starts
        return [(lots[0] if lots else {}, None)]
    out, left = [], qty
    for lot in lots:
        take = round(min(left, lot["free"]), 3)
        if take > 0:
            out.append((lot, take))
            left = round(left - take, 3)
        if left <= 0:
            break
    if left > 0 or not out:
        out.append(({}, left))
    return out


def _lot_lines(lines):
    """[(line index, batch row)] of the lines that name a batch the system
    knows (Batches & Expiry)."""
    raw_id = services._honey_material_id()
    wanted = {l.get("material_id") for l in lines if l.get("lot_no")} - {None, raw_id}
    known = {services._batch_key(b["material_id"], b["batch_no"]): b
             for b in (services.batch_rows() if wanted else [])}
    out = []
    for i, line in enumerate(lines):
        key = services._batch_key(line.get("material_id"), line.get("lot_no"))
        if key and key in known and line.get("material_id") != raw_id:
            out.append((i, known[key]))
    return out


def check_lots(lines, production_date):
    """Batches named on a new dispensing sheet: not expired (as typed or as
    recorded), accepted, and with enough left.  Returns an error text or
    None; a blank expiry is filled in from the batch."""
    for n, line in enumerate(lines, 1):
        if line.get("material_id") and line.get("expiry_date") and line["expiry_date"] < production_date:
            return "The %s on line %d expired on %s, so it can't be used." % (
                line.get("ingredient"), n, services.fmt_date(line["expiry_date"]))
    free = {services._batch_key(b["material_id"], b["batch_no"]): b["free"]
            for b in services.usable_batches(expired=True)}
    need = {}
    for i, batch in _lot_lines(lines):
        line, no = lines[i], batch["batch_no"]
        name, unit = line.get("ingredient"), batch["unit"]
        if batch["expiry_date"] and batch["expiry_date"] < production_date:
            return ("Batch %s of %s expired on %s, so it can't be used. Choose another batch."
                    % (no, name, services.fmt_date(batch["expiry_date"])))
        key = services._batch_key(batch["material_id"], no)
        need[key] = need.get(key, 0.0) + _to_float(line.get("theoretical_qty"))
        left = free.get(key, 0.0)
        if need[key] > left + 0.0005:
            return ("Batch %s of %s has only %s left%s. Enter that much on its line and add a line for "
                    "the rest, with the next batch." % (
                        no, name, services.fmt_qty(left, unit),
                        " (other batches in progress take some of it)" if left < batch["remaining"] - 0.0005
                        else ""))
        line["lot_no"] = no
        line["expiry_date"] = line.get("expiry_date") or batch["expiry_date"]
    return None


def lot_notes(rec):
    """What to tell the person about the batch numbers on a dispensing sheet
    that the system can't follow."""
    lines = rec.get("dispensing") or []
    known = {i for i, _ in _lot_lines(lines)}
    raw_id = services._honey_material_id()
    out = ["%s of %s" % (l["lot_no"], l.get("ingredient")) for i, l in enumerate(lines)
           if l.get("lot_no") and l.get("material_id") not in (None, raw_id) and i not in known]
    return ("Batch no. %s is not on Batches & Expiry, so it was kept as typed: its recorded expiry and what "
            "is left of it could not be checked." % ", ".join(out)) if out else ""


def overdrawn_lots(rec):
    """The batches a finishing sheet takes more from than is left of them."""
    lines, need, out = rec.get("dispensing") or [], {}, []
    for i, batch in _lot_lines(lines):
        need.setdefault(batch["batch_no"], [batch, 0.0])[1] += services.used_qty(lines[i])
    for no, (batch, qty) in need.items():
        if qty > batch["remaining"] + 0.0005:
            out.append("%s of %s had only %s left" % (
                no, batch["material_name"], services.fmt_qty(batch["remaining"], batch["unit"])))
    return out


# --- Batch records -------------------------------------------------------------
class StepError(str):
    """A message that also says which wizard step to go back to (``step``),
    and whether ticking a box there is enough to go on (``confirm``)."""
    step = ""
    confirm = False


def _stop(step, message, confirm=False):
    err = StepError(message)
    err.step, err.confirm = step, confirm
    return None, err


def _day(step, value, label, **limits):
    """services.check_day for a wizard step: (date, StepError or None)."""
    day, problem = services.check_day(value, label, **limits)
    return day, _stop(step, problem)[1] if problem else None


def outputs_of(rec):
    """The sizes a batch fills.  A record from before batches could fill
    several has one: its product."""
    if rec.get("outputs"):
        return [dict(o) for o in rec["outputs"]]
    planned = rec.get("theoretical_yield")
    return [{"product_id": rec.get("product_id"), "product_name": rec.get("product_name"),
             "planned_qty": rec.get("batch_size") if planned is None else planned,
             "actual_qty": rec.get("actual_yield"), "unit": product_unit(rec),
             "price": None, "cost": None, "unit_cost": None, "possible_qty": None}]


def parse_ids(form, prefix):
    """{id: text} of the fields named ``prefix`` + id, blank ones included."""
    return {key[len(prefix):]: (value or "").strip() for key, value in form.items()
            if key.startswith(prefix) and key[len(prefix):].isdigit()}


def _number(value):
    """A typed number, None when blank, -1 when it isn't one."""
    text = str(value if value is not None else "").replace(",", "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return -1.0
    return number if 0 <= number < 1e9 else -1.0


def _planned_outputs(product, batch_size, outputs):
    """The sizes to fill, from {product id: how many} (or just the batch
    size).  Returns (batch_outputs rows, error)."""
    typed = {str(k): v for k, v in (outputs or {}).items() if str(v or "").strip()}
    if not typed:
        size = _to_float(batch_size)
        if size <= 0:
            return _stop("mix", "Batch size must be more than zero.")
        typed = {str(product["id"]): size}
    rows = []
    for size in services.family_products(product, active_only=False):
        if str(size["id"]) not in typed:
            continue
        qty = _number(typed.pop(str(size["id"])))
        if qty is None or qty < 0 or (outputs and qty != int(qty)):
            return _stop("mix", "Enter how many of %s to make, as a whole number." % size.get("name"))
        if qty == 0:
            continue
        if not services.is_active(size):
            return _stop("mix", "%s is archived (%s)." % (size.get("name"), services.ARCHIVED_LABEL))
        rows.append({"product_id": size["id"], "product_name": size.get("name"),
                     "planned_qty": qty, "actual_qty": None, "unit": size.get("unit") or "unit",
                     "price": None, "possible_qty": None, "cost": None, "unit_cost": None})
    if typed:
        return _stop("mix", "One batch can only fill sizes of the same product.")
    if not rows:
        return _stop("mix", "Batch size must be more than zero: enter how many pieces of each size.")
    return rows, None


def _honey_for_batch(product, dispensing, honey, unrecorded):
    """Which honey a new batch takes.  The honey line decides: Raw Honey
    comes from passed containers of one moisture reading and / or honey that
    was never logged in containers; honey for processing has its own stock.

    Returns ((dispensing, batch_honey rows, kilos not recorded), error)."""
    raw_id, processing_id = services._honey_material_id(), processing_honey_id()
    lines = [dict(l) for l in dispensing]
    if processing_id and any(l.get("material_id") == processing_id for l in lines) \
            and product.get("family") not in services.HONEY_FAIL_PRODUCTS:
        return _stop("dispensing", "Honey that failed its check can't go into %s. It is for: %s."
                     % (product.get("name"), ", ".join(services.HONEY_FAIL_PRODUCTS)))
    raw = [l for l in lines if raw_id and l.get("material_id") == raw_id]
    picks, err = services.check_honey_picks(honey)
    if err:
        return _stop("mix", err)
    if not raw and not picks:
        return (lines, [], None), None
    if not raw and any(l.get("material_id") == processing_id for l in lines):
        return (lines, [], None), None      # switched to honey for processing
    if not raw:
        # Honey was chosen, but its line now names another material (it says
        # which containers it is from): that line goes back to the honey, or
        # the batch would take both.
        codes = [(db.get("honey_containers", p["honey_container_id"]) or {}).get("container_code")
                 for p in picks]
        name = ((db.get("raw_materials", raw_id) or {}).get("name") or "").strip().lower()
        changed = next((l for l in lines if (l.get("ingredient") or "").strip().lower() == name
                        or l.get("lot_no") and l["lot_no"] == ", ".join(c or "" for c in codes)[:60]), None)
        if changed:
            return _stop("dispensing", "The honey line of this batch was changed to another material. "
                         "Choose Raw Honey on it again, or go back and untick the honey containers.")
        material = db.get("raw_materials", raw_id)
        raw = [{"material_id": raw_id, "ingredient": material.get("name"), "lot_no": "",
                "expiry_date": "", "unit": material.get("unit") or "kg",
                "conducted_by": "", "checked_by": ""}]
        lines.insert(0, raw[0])
    if honey is None and unrecorded is None:
        # Nobody was asked about containers: all of it is "not recorded".
        loose = sum(_to_float(l.get("theoretical_qty")) for l in raw)
    else:
        loose = _number(unrecorded)
        if loose is not None and loose < 0:
            return _stop("mix", "Enter the kilos of honey not recorded in containers, or leave it blank.")
        loose = round(loose or 0.0, 3)
    free = services.honey_unrecorded_kg()
    if loose > free + 1e-6:
        return _stop("mix", "Only %s of the honey in stock is not in a logged container. Choose "
                     "the containers this batch uses%s." % (
                         services.fmt_qty(free, "kg"), " for the rest" if free > 0 else ""))
    total = round(sum(p["kg"] for p in picks) + loose, 3)
    if total <= 0:
        return _stop("mix", "Choose the honey containers this batch uses and the kilos from each, "
                            "or enter the kilos not recorded in containers.")
    typed = round(sum(_to_float(l.get("theoretical_qty")) for l in raw), 3)
    if len(raw) > 1 and abs(typed - total) > 0.0005:
        name = raw[0].get("ingredient") or "Raw Honey"
        return _stop("dispensing", "%s is on %d lines, %s together, but %s was chosen under Which honey? Choose all "
                     "of it there, and remove the extra line." % (
                         name, len(raw), services.fmt_qty(typed, "kg"), services.fmt_qty(total, "kg")))
    first, extra = raw[0], [id(l) for l in raw[1:]]
    first["theoretical_qty"] = total
    if picks and not first.get("lot_no"):
        codes = [(db.get("honey_containers", p["honey_container_id"]) or {}).get("container_code") or ""
                 for p in picks]
        first["lot_no"] = ", ".join(codes)[:60]
    return ([l for l in lines if id(l) not in extra], picks, loose), None


def stage(rec):
    """dispensing -> procedure -> finish -> done."""
    if rec.get("status") in (COMPLETED, CANCELLED):
        return "done"
    lines = rec.get("dispensing") or []
    if any(not (l.get("conducted_by") and l.get("checked_by")) for l in lines):
        return "dispensing"
    if any(not s.get("done") for s in rec.get("steps") or []):
        return "procedure"
    return "finish"


def current_step_index(rec):
    for i, s in enumerate(rec.get("steps") or []):
        if not s.get("done"):
            return i
    return None


def track(rec):
    now = STAGE_INDEX[stage(rec)]
    out = []
    for i, label in enumerate(TRACK):
        if rec.get("status") in (COMPLETED, CANCELLED):
            state = "done"
        else:
            state = "done" if i < now else ("now" if i == now else "todo")
        out.append((label, state))
    return out


def next_label(rec):
    """Short 'what to do next' line for queues."""
    st = stage(rec)
    if st == "dispensing":
        return "Sign off dispensing & weighing"
    if st == "procedure":
        i = current_step_index(rec)
        steps = rec.get("steps") or []
        return "Step %d of %d: %s" % (i + 1, len(steps), (steps[i].get("process") or "").title())
    if st == "finish":
        return "Record yield & QA disposition"
    return rec.get("disposition") or rec.get("status") or ""


def disposition_badge(rec):
    if rec.get("status") == CANCELLED:
        return "badge-muted"
    if rec.get("status") == IN_PROGRESS:
        return "badge-warn"
    return "badge-ok" if rec.get("disposition") == APPROVED else "badge-danger"


def status_label(rec):
    if rec.get("status") == COMPLETED:
        return rec.get("disposition") or COMPLETED
    return rec.get("status") or IN_PROGRESS


def product_unit(rec):
    product = db.get("products", rec.get("product_id")) if rec.get("product_id") else None
    return (product or {}).get("unit") or "unit"


def get_batch(batch_id):
    return db.get("batch_records", batch_id)


def find_batch_by_no(batch_no):
    batch_no = (batch_no or "").strip().upper()
    for r in db.read("batch_records"):
        if (r.get("batch_no") or "").upper() == batch_no:
            return r
    return None


def next_batch_no():
    return services._next_ref("BMR", "batch_records", "batch_no")


def _source(material):
    """Where more of a material comes from (:func:`shortage_advice`)."""
    if services.is_byproduct(material):
        return "leftover"
    return "bought" if services.is_purchasable(material) else "failed honey"


def material_shortages(lines):
    """Lines whose material does not have enough stock right now.

    Same material on several lines is added up first."""
    need = {}
    for l in lines:
        mid = l.get("material_id")
        if mid in (None, ""):
            continue
        need[int(mid)] = need.get(int(mid), 0.0) + services.used_qty(l)
    short = []
    for mid, qty in need.items():
        material = db.get("raw_materials", mid)
        if not material:
            continue
        have = _to_float(material.get("stock_qty"))
        if qty > have + 1e-9:
            short.append({"material_id": mid, "name": material.get("name"),
                          "unit": material.get("unit") or "", "required": qty,
                          "available": have, "shortfall": qty - have,
                          "source": _source(material)})
    return short


def shortage_advice(short, enter="enter"):
    """What to do about each shortage.  Leftover powder and honey for
    processing are made here: "receive more" would be advice nobody can
    follow.  ``enter``: how to say that the used amount can be typed."""
    def names(source):
        return " and ".join(s["name"] for s in short if s["source"] == source)
    out = []
    if names("bought"):
        out.append("Receive more %s, or %s what was really used." % (names("bought"), enter))
    if names("leftover"):
        out.append("%s can't be bought, only made here from what is left after juicing. Record it as "
                   "leftover powder when you finish the batch it came from, put powder that is already "
                   "on the shelf in the stock on the Materials page, or %s 0 if none was used."
                   % (names("leftover"), enter))
    if names("failed honey"):
        out.append("%s is honey that failed its check: more is added when another container fails. "
                   "Or %s what was really used." % (names("failed honey"), enter))
    return " ".join(out)


def shortage_message(short):
    return "Not enough stock: " + "; ".join(
        "%s needs %s, only %s on hand" % (s["name"], services.fmt_qty(s["required"], s["unit"]),
                                          services.fmt_qty(s["available"], s["unit"]))
        for s in short) + "."


def parse_dispensing(form):
    """Line arrays from the start wizard -> dispensing dicts (blank lines dropped)."""
    mids = form.getlist("d_material_id")
    names = form.getlist("d_ingredient")
    lots = form.getlist("d_lot_no")
    exps = form.getlist("d_expiry")
    qtys = form.getlist("d_qty")
    units = form.getlist("d_unit")
    lines = []
    for i in range(len(names)):
        def at(seq, default=""):
            return seq[i] if i < len(seq) else default
        mid = (at(mids) or "").strip()
        material = db.get("raw_materials", mid) if mid else None
        name = _clean(at(names), 120) or (material or {}).get("name", "")
        qty = _to_float(at(qtys), 0.0)
        if not name and qty <= 0:
            continue
        unit = _clean(at(units), 20)
        if material:
            # Always the unit the item is counted in: its stock goes down by
            # this number.  Grams typed for an item in kilos are turned into kilos.
            qty = round(services.in_unit(qty, unit, material.get("unit")), 6)
            unit = material.get("unit") or ""
        lines.append({
            "material_id": int(material["id"]) if material else None,
            "ingredient": name,
            "lot_no": _clean(at(lots), 60),
            "expiry_date": _date_or_blank(at(exps)),
            "theoretical_qty": qty,
            "unit": unit,
            "conducted_by": "", "checked_by": "",
        })
    return lines


def start_batch(user_id, product_id, batch_size, production_date, expiry_date,
                start_at, dispensing, steps, batch_no="", outputs=None, honey=None,
                honey_unrecorded=None):
    """Create a BMR in progress.  Returns (record, error); the error's
    ``step`` names the wizard step it belongs to.

    ``outputs``: {product id: planned pieces} when the batch fills one or
    more sizes of the product's family (else ``batch_size`` of the product).
    ``honey``: {container id: kg} from passed containers, and
    ``honey_unrecorded``: kilos of Raw Honey that is in no logged container.
    Together they are what the batch's Raw Honey line takes; both left out =
    none of it is recorded.  Nothing leaves stock until the finish."""
    product = db.get("products", product_id) if product_id else None
    if not product:
        return _stop("product", "Choose the product for this batch.")
    if not services.is_active(product):
        return _stop("product", "Choose the product for this batch: %s is archived (%s)." % (
            product.get("name"), services.ARCHIVED_LABEL))
    sizes, err = _planned_outputs(product, batch_size, outputs)
    if err:
        return None, err
    if not any(o["product_id"] == product["id"] for o in sizes):
        product = db.get("products", sizes[0]["product_id"])
    size = sum(o["planned_qty"] for o in sizes)
    production_date, err = _day("dates", production_date, "the production date", needed=True, past=True,
                                oldest=(date.today() - timedelta(days=366)).isoformat())
    if err:
        return None, err
    expiry_date, err = _day("dates", expiry_date, "the expiry date")
    if err:
        return None, err
    expiry_date = expiry_date or default_expiry(production_date)
    if expiry_date <= production_date:
        return _stop("dates", "The expiry date must be after the production date.")
    start_at = _dt_or_blank(start_at)
    if not start_at:
        return _stop("dates", "Enter when the batch started.")
    if start_at[:10] > today_iso():
        return _stop("dates", "The start of the batch can't be in the future.")
    if abs((date.fromisoformat(start_at[:10]) - date.fromisoformat(production_date)).days) > 7:
        return _stop("dates", "The start (%s) is too far from the production date (%s). Check both dates."
                     % (services.fmt_date(start_at[:10]), services.fmt_date(production_date)))
    if not dispensing:
        return _stop("dispensing", "Add at least one ingredient to dispense.")
    steps = [_clean(s, 120).upper() for s in steps if _clean(s)]
    batch_no = _clean(batch_no, 40).upper()
    with db._lock:
        if batch_no and find_batch_by_no(batch_no):
            return _stop("dates", "Batch number %s is already used." % batch_no)
        found, err = _honey_for_batch(product, dispensing, honey, honey_unrecorded)
        if err:
            return None, err
        dispensing, picks, loose = found
        for l in dispensing:
            if not l.get("ingredient"):
                return _stop("dispensing", "Every dispensing line needs an ingredient.")
            if _to_float(l.get("theoretical_qty")) <= 0:
                return _stop("dispensing", "Enter the weight / volume for %s." % l["ingredient"])
            if services.too_large(l.get("theoretical_qty")):
                return _stop("dispensing", "%s: %s" % (l["ingredient"], services.too_large(l["theoretical_qty"])))
        problem = check_lots(dispensing, production_date)
        if problem:
            return _stop("dispensing", problem)
        if not steps:
            return _stop("procedure", "Add at least one procedure step.")
        rec = db.insert("batch_records", {
            "batch_no": batch_no or next_batch_no(),
            "product_id": int(product["id"]),
            "product_name": product.get("name"),
            "batch_size": size,
            "production_date": production_date,
            "expiry_date": expiry_date,
            "start_at": start_at,
            "end_at": "",
            "theoretical_yield": size,
            "actual_yield": None,
            "test_date": "", "test_result_date": "",
            "disposition": "", "qa_name": "", "qa_date": "", "remarks": "",
            "status": IN_PROGRESS,
            "stock_posted": False,
            "dispensing": dispensing,
            "outputs": sizes,
            "honey": picks,
            "honey_unrecorded_kg": loose,
            "steps": [{"process": s, "conducted_by": "", "checked_by": "",
                       "done": False, "done_at": ""} for s in steps],
            "created_by": user_id,
            "created_at": now_iso(),
            "completed_at": "",
        })
    return rec, None


@db.atomic
def sign_dispensing(batch_id, signers, user_id=None):
    """signers: [(conducted_by, checked_by), ...] one per dispensing line."""
    rec = get_batch(batch_id)
    if not rec or rec.get("status") != IN_PROGRESS:
        return None, "This batch is not in progress."
    lines = [dict(l) for l in rec.get("dispensing") or []]
    if len(signers) != len(lines):
        return None, "Sign every dispensing line."
    for line, (conducted, checked) in zip(lines, signers):
        conducted, checked = _clean(conducted, 80), _clean(checked, 80)
        if not conducted or not checked:
            return None, "Each line needs who weighed it and who checked it."
        line["conducted_by"], line["checked_by"] = conducted, checked
    return db.update("batch_records", rec["id"], {"dispensing": lines}), None


@db.atomic
def sign_step(batch_id, index, conducted_by, checked_by, user_id=None):
    """Tick off the current procedure step (steps are done in order)."""
    rec = get_batch(batch_id)
    if not rec or rec.get("status") != IN_PROGRESS:
        return None, "This batch is not in progress."
    if stage(rec) != "procedure":
        return None, "Sign off dispensing first." if stage(rec) == "dispensing" \
            else "All procedure steps are already done."
    current = current_step_index(rec)
    try:
        index = int(index)
    except (TypeError, ValueError):
        index = -1
    if index != current:
        return None, "That step was already signed — showing the current one."
    conducted_by, checked_by = _clean(conducted_by, 80), _clean(checked_by, 80)
    if not conducted_by or not checked_by:
        return None, "Enter who conducted and who checked this step."
    steps = [dict(s) for s in rec.get("steps") or []]
    steps[index].update({"conducted_by": conducted_by, "checked_by": checked_by,
                         "done": True, "done_at": now_iso()})
    return db.update("batch_records", rec["id"], {"steps": steps}), None


@db.atomic
def undo_last_step(batch_id):
    """Re-open the most recently ticked step (before the batch is finished)."""
    rec = get_batch(batch_id)
    if not rec or rec.get("status") != IN_PROGRESS:
        return None, "This batch is not in progress."
    steps = [dict(s) for s in rec.get("steps") or []]
    done = [i for i, s in enumerate(steps) if s.get("done")]
    if not done:
        return None, "No step has been signed yet."
    steps[done[-1]].update({"done": False, "done_at": ""})
    return db.update("batch_records", rec["id"], {"steps": steps}), None


@db.atomic
def cancel_batch(batch_id, user_id=None):
    """Stop a batch.  Its honey is free again by itself: what is reserved is
    read from the batches in progress."""
    rec = get_batch(batch_id)
    if not rec or rec.get("status") != IN_PROGRESS:
        return None, "Only a batch in progress can be cancelled."
    return db.update("batch_records", rec["id"], {
        "status": CANCELLED, "completed_at": now_iso()}), None


BYPRODUCT_FIELD = "byproduct_"        # + material id, on the finish form


def parse_byproducts(form):
    """The leftover powder typed on the finish form: {material id: text}."""
    return {key[len(BYPRODUCT_FIELD):]: value for key, value in form.items()
            if key.startswith(BYPRODUCT_FIELD) and (value or "").strip()}


def _clean_byproducts(byproducts):
    """{material id: kg} -> (batch_byproducts rows, error)."""
    allowed = {str(m["id"]): m for m in services.byproduct_materials()}
    rows = []
    for mid, value in (byproducts or {}).items():
        material = allowed.get(str(mid))
        if not material:
            return None, "Leftover powder: choose one of the by-products on the list."
        try:
            qty = float(value)
        except (TypeError, ValueError):
            qty = -1.0
        if not 0 <= qty < 1e6:
            return None, "Leftover powder: enter how much %s was kept, or leave it blank." \
                % material.get("name")
        if qty > 0:
            rows.append({"material_id": material["id"], "name": material.get("name"),
                         "qty": round(qty, 3), "unit": material.get("unit") or ""})
    return rows, None


def packaging_rates(rec):
    """{line index: {product id: how many per piece}} for the packaging of a
    batch, so that what was used can follow the pieces really made.  Changed
    amounts keep their proportion; packaging in no recipe follows them all."""
    facts = services.RecipeFacts()
    outputs = outputs_of(rec)
    rates = {}
    for i, line in enumerate(rec.get("dispensing") or []):
        material = facts.materials.get(line.get("material_id"))
        if not material or services.material_category(material) != "packaging":
            continue
        per = {}
        for o in outputs:
            row = next((r for r in facts.lines(o["product_id"])
                        if r["material_id"] == material["id"]), None)
            per[o["product_id"]] = (services.line_qty_per_unit(row, facts)[0] or 0.0) if row else 0.0
        planned = sum(per[o["product_id"]] * _to_float(o.get("planned_qty")) for o in outputs)
        if planned <= 0:
            per = {pid: 1.0 for pid in per}
            planned = sum(_to_float(o.get("planned_qty")) for o in outputs)
        if planned > 0:
            scale = _to_float(line.get("theoretical_qty")) / planned
            rates[i] = {pid: rate * scale for pid, rate in per.items()}
    return rates


def _fill_lines(lines, indexes, left):
    """{index: amount}: an amount given to some lines in order, each up to
    what was weighed; the last one takes the rest."""
    out = {}
    for i in indexes:
        out[i] = left if i == indexes[-1] else round(min(left, _to_float(lines[i].get("theoretical_qty"))), 3)
        left = round(left - out[i], 3)
    return out


def default_used(rec, made, typed=None):
    """What each dispensing line took unless Production says otherwise:
    packaging by the pieces made ({product id: pieces}), the rest as weighed.
    An item on several lines (more than one batch no.) is rounded once and
    fills them in order.  ``typed``: {line index: amount} entered by hand;
    what such a line took less than its share goes to the item's other lines,
    and what broke is on top of it.  (The finish form does the same sum.)"""
    rates, lines = packaging_rates(rec), rec.get("dispensing") or []
    out = [_to_float(line.get("theoretical_qty")) for line in lines]
    same, typed = {}, typed or {}
    for i in rates:
        same.setdefault(lines[i].get("material_id"), []).append(i)
    for group in same.values():
        total = services.dispense_qty(sum(rate * made.get(pid, 0.0) for i in group
                                          for pid, rate in rates[i].items()), lines[group[0]].get("unit"))
        share = _fill_lines(lines, group, total)
        free = [i for i in group if i not in typed]
        if len(free) < len(group):
            total -= sum(min(typed[i], share[i]) for i in group if i in typed)
            share.update(_fill_lines(lines, free, round(total, 3)))
        for i, qty in share.items():
            out[i] = qty
    return out


def typed_lines(rec, used, outputs, actual_yield=None):
    """The packaging lines of a sent finish form ({index: text}) that were
    typed by hand, for a form that didn't say so (touched_<index>): their amount isn't what the yields sent with it give.  Only
    these stay as they are when the yield is corrected."""
    rows = outputs_of(rec)
    made = {o["product_id"]: max(_number(outputs.get(str(o["product_id"]), actual_yield if len(rows) == 1
                                                     else None)) or 0.0, 0.0) for o in rows}
    amounts = {i: _number(used[str(i)]) for i in packaging_rates(rec) if str(i) in used}
    typed = {}
    while True:
        share = default_used(rec, made, typed)
        i = next((i for i, qty in amounts.items() if i not in typed
                  and (qty is None or abs(qty - share[i]) > 0.0015)), None)   # (half a gram may round the other way)
        if i is None:
            return set(typed)
        typed[i] = max(amounts[i] or 0.0, 0.0)


def honey_plan(rec):
    """The Raw Honey of a batch, for its finish: {"lines": [index, ...],
    "picks": [{pick, "code", "max"}], "unrecorded", "unrecorded_max"}, or
    None when it takes none.  A batch started before containers were chosen
    has all of its honey "not recorded"."""
    raw_id = services._honey_material_id()
    lines = [i for i, l in enumerate(rec.get("dispensing") or [])
             if raw_id and l.get("material_id") == raw_id]
    if not lines:
        return None
    picks = []
    for p in rec.get("honey") or []:
        container = db.get("honey_containers", p.get("honey_container_id")) or {}
        free = services.honey_available(container) if container else 0.0
        picks.append(dict(p, code=container.get("container_code") or "—",
                          max=round(_to_float(p.get("kg")) + free, 3)))
    loose = services.batch_loose_honey(rec, raw_id)
    return {"lines": lines, "picks": picks, "unrecorded": loose,
            "unrecorded_max": round(loose + services.honey_unrecorded_kg(), 3)}


def _made(rec, actual_yield, outputs):
    """The pieces really made per size.  Returns (batch_outputs rows, error)."""
    rows = outputs_of(rec)
    typed = {str(k): v for k, v in (outputs or {}).items()}
    for o in rows:
        value = typed.get(str(o["product_id"])) if typed else \
            actual_yield if len(rows) == 1 else None
        qty = _number(value)
        if qty is None:
            return _stop("yield", "Enter the actual yield%s." % (
                " of %s" % o["product_name"] if len(rows) > 1 else ""))
        if qty < 0:
            return _stop("yield", "The actual yield cannot be negative."
                         if str(value).strip().startswith("-") else "Enter the actual yield as a number.")
        if qty != int(qty) and not services._goods_measure(o.get("unit")):
            return _stop("yield", "Enter the actual yield of %s as a whole number." % o["product_name"])
        o["actual_qty"] = qty
    return rows, None


def _too_much_made(sizes, costed):
    """Why the pieces typed can't be believed at once (a slip of the finger:
    410 for 41), or None.  ``costed``: the sizes with what the main
    ingredient really used could have filled."""
    made = sum(o["actual_qty"] for o in sizes)
    planned = sum(_to_float(o.get("planned_qty")) for o in sizes)
    if planned > 0 and made > planned * 1.25 + 1:
        return "%s made, but the batch planned %s." % (
            outputs_text(sizes, "actual_qty"), outputs_text(sizes))
    filled = [o for o in costed if _to_float(o.get("actual_qty")) > 0]
    shares = costing_service.possible_shares(costed)
    if shares and sum(shares) > 1.25 and made > planned + 1:
        return "%s made, but what was used could fill only about %s." % (
            outputs_text(sizes, "actual_qty"), outputs_text(filled, "possible_qty"))
    return None


def _used_lines(rec, made, used, honey_used, honey_unrecorded):
    """The dispensing lines with what they really took (``actual_qty``).
    Returns ((lines, batch_honey rows, kilos not recorded), error)."""
    lines = [dict(l) for l in rec.get("dispensing") or []]
    used = {str(k): v for k, v in (used or {}).items()}
    plan = honey_plan(rec)
    amounts = {i: _number(used.get(str(i))) for i in range(len(lines))}
    defaults = default_used(rec, made, {i: max(qty, 0.0) for i, qty in amounts.items() if qty is not None})
    for i, line in enumerate(lines):
        qty = amounts[i]
        if qty is not None and qty < 0:
            return _stop("used", "Enter how much %s was used." % line.get("ingredient"))
        line["actual_qty"] = round(defaults[i] if qty is None else qty, 3)
    if not plan:
        return (lines, [dict(p) for p in rec.get("honey") or []], None), None
    # Raw Honey: what was taken from each container, and the rest.
    typed = {str(k): v for k, v in (honey_used or {}).items()}
    picks = []
    for p in plan["picks"]:
        kg = _number(typed.get(str(p["honey_container_id"])))
        kg = round(_to_float(p.get("kg")) if kg is None else kg, 3)
        if kg < 0:
            return _stop("used", "Enter how many kilos came from %s." % p["code"])
        if kg > p["max"] + 1e-6:
            return _stop("used", "Only %s can be taken from %s for this batch."
                         % (services.fmt_qty(p["max"], "kg"), p["code"]))
        picks.append({"honey_container_id": p["honey_container_id"], "kg": p.get("kg"),
                      "used_kg": kg, "moisture_pct": p.get("moisture_pct")})
    loose = _number(honey_unrecorded)
    loose = plan["unrecorded"] if loose is None else round(loose, 3)
    if loose < 0:
        return _stop("used", "Enter the kilos of honey not recorded in containers.")
    if loose > plan["unrecorded_max"] + 1e-6:
        return _stop("used", "Only %s of the honey in stock is not in a logged container."
                     % services.fmt_qty(plan["unrecorded_max"], "kg"))
    for n, i in enumerate(plan["lines"]):
        lines[i]["actual_qty"] = 0.0 if n else round(sum(p["used_kg"] for p in picks) + loose, 3)
    return (lines, picks, loose), None


def finish_batch(batch_id, user_id, end_at, actual_yield, disposition, qa_name,
                 qa_date="", test_date="", test_result_date="", remarks="",
                 yield_conducted_by="", yield_checked_by="",
                 test_conducted_by="", test_checked_by="", byproducts=None,
                 outputs=None, used=None, honey_used=None, honey_unrecorded=None,
                 costs=None, confirm_yield=False):
    """Record yield & QA and post stock — exactly once.  Returns (rec, error);
    the error's ``step`` names the wizard step it belongs to.

    ``outputs``: {product id: pieces made}, needed when the batch fills more
    than one size (else ``actual_yield``).  ``used``: {line index: amount}
    really used; left out = packaging by the pieces made, the rest as weighed.
    ``honey_used``: {container id: kg} and ``honey_unrecorded``: kg, which
    together are what the Raw Honey line used.  ``costs``: labor, freight
    and other cost as typed (costing_service.clean_costs).

    ``confirm_yield``: the person said that a yield far above the plan is
    right (without it the finish stops once and asks).

    ``byproducts``: {material id: kg} of powder kept from what was left over.
    It joins that internal material's stock at no cost; the batch's own
    product carries the whole cost.

    What the batch cost is worked out here at today's prices and kept on it
    (costing_service.snapshot), so a later price never changes it.

    APPROVED: finished goods +actual yield, dispensed materials consumed.
    DISAPPROVED: materials still consumed, no finished goods; the yield is
    logged as damage at the Production Area."""
    with db._lock:
        rec = get_batch(batch_id)
        if not rec:
            return None, "Batch record not found."
        if rec.get("stock_posted") or rec.get("status") != IN_PROGRESS:
            return None, "This batch is already finished."
        if stage(rec) != "finish":
            return None, "Finish the dispensing sign-off and every procedure step first."
        end_at = _dt_or_blank(end_at)
        if not end_at:
            return _stop("end", "Enter when the batch ended.")
        if rec.get("start_at") and end_at < rec["start_at"]:
            return _stop("end", "The end must be after the start (%s)." % fmt_local(rec["start_at"]))
        if end_at[:10] > today_iso():
            return _stop("end", "The end of the batch can't be in the future.")
        sizes, err = _made(rec, actual_yield, outputs)
        if err:
            return None, err
        yield_qty = sum(o["actual_qty"] for o in sizes)
        found, err = _used_lines(rec, {o["product_id"]: o["actual_qty"] for o in sizes},
                                 used, honey_used, honey_unrecorded)
        if err:
            return None, err
        lines, picks, loose = found
        costs, err = costing_service.clean_costs(costs)
        if err:
            return _stop("costs", err)
        disposition = (disposition or "").strip().upper()
        if disposition not in DISPOSITIONS:
            return _stop("disposition", "Choose APPROVED or DISAPPROVED.")
        qa_name = _clean(qa_name, 80)
        if not qa_name:
            return _stop("qa", "Enter the name of the QA.")
        remarks = _clean(remarks, 500)
        if disposition == DISAPPROVED and not remarks:
            return _stop("qa", "Say why the batch was disapproved (remarks).")
        test_date, err = _day("testing", test_date, "the test date", past=True)
        test_result_date, err2 = _day("testing", test_result_date, "the test result date", past=True)
        qa_date, err3 = _day("qa", qa_date, "the QA date", past=True)
        if err or err2 or err3:
            return None, err or err2 or err3
        made_on = rec.get("production_date") or ""
        for where, day, what in (("testing", test_date, "test"), ("testing", test_result_date, "test result"),
                                 ("qa", qa_date, "QA")):
            if day and day < made_on:
                return _stop(where, "The %s date can't be before the production date (%s)."
                             % (what, services.fmt_date(made_on)))
        if test_date and test_result_date and test_result_date < test_date:
            return _stop("testing", "The test result date cannot be before the test date.")
        kept, err = _clean_byproducts(byproducts)
        if err:
            return _stop("leftover", err)
        batch_no = rec["batch_no"]
        approved = disposition == APPROVED
        cost = costing_service.snapshot(dict(rec, dispensing=lines, outputs=sizes,
                                             disposition=disposition, **costs))
        odd = None if confirm_yield else _too_much_made(sizes, cost["outputs"])
        if odd:
            return _stop("yield", odd + " Correct the number, or tick that it is right.", confirm=True)
        # (After the yield: 800 typed for 80 also asks for 800 pouches.)
        short = material_shortages(lines)
        if short:
            return _stop("used", "%s %s" % (shortage_message(short), shortage_advice(short)))

        rec = db.update("batch_records", rec["id"], {
            **costs, **cost, "dispensing": lines, "honey": picks,
            "honey_unrecorded_used_kg": loose,
            "end_at": end_at, "actual_yield": yield_qty,
            "test_date": test_date, "test_result_date": test_result_date,
            "disposition": disposition, "qa_name": qa_name,
            "qa_date": qa_date or today_iso(),
            "remarks": remarks, "status": COMPLETED, "stock_posted": True,
            "yield_conducted_by": _clean(yield_conducted_by, 80),
            "yield_checked_by": _clean(yield_checked_by, 80),
            "test_conducted_by": _clean(test_conducted_by, 80),
            "test_checked_by": _clean(test_checked_by, 80),
            "byproducts": [dict(b, id=i, batch_record_id=rec["id"])
                           for i, b in enumerate(kept, start=1)],
            "completed_at": now_iso(),
        })

        taken = []
        for l in lines:
            if l.get("material_id") in (None, ""):
                continue
            qty = services.used_qty(l)
            if qty <= 0:
                continue
            services.adjust_stock("material", l["material_id"], -qty, "consumed",
                                  reference_id=batch_no, user_id=user_id)
            taken.append({"material_id": int(l["material_id"]), "qty": qty})
        for b in kept:
            services.adjust_stock("material", b["material_id"], b["qty"], "byproduct",
                                  reference_id=batch_no, user_id=user_id)
        # What came out of each container: the kilos the Raw Honey line took.
        family = (db.get("products", rec.get("product_id")) or {}).get("family") \
            or rec.get("product_name")
        for p in picks:
            services.allocate_batch_honey(p["honey_container_id"], _to_float(p.get("used_kg")),
                                          family, rec["id"], batch_no, user_id)
        for n, o in enumerate([o for o in sizes if o["actual_qty"] > 0] or sizes[:1]):
            qty = o["actual_qty"]
            if approved and qty > 0 and db.get("products", o["product_id"]):
                services.adjust_stock("product", o["product_id"], qty, "produced",
                                      reference_id=batch_no, user_id=user_id)
            if not approved and qty > 0:
                services.record_damage("production", batch_no, "product",
                                       o["product_id"], o["product_name"],
                                       qty, o["unit"], "Batch disapproved: %s" % remarks,
                                       stage="Production Area", user_id=user_id)
            db.insert("production_orders", {
                "product_id": o["product_id"],
                "product_name": o["product_name"],
                "qty": qty, "batch_no": batch_no,
                "status": "Completed" if approved else "Rejected",
                "output_qty": qty if approved else 0.0,
                "rejected_qty": 0.0 if approved else qty,
                "damaged_qty": 0.0,
                "notes": "BMR %s · %s%s" % (batch_no, disposition,
                                            (" · " + remarks) if remarks else ""),
                # The materials belong to the whole batch: listed once.
                "materials_used": [] if n else taken,
                "user_id": user_id, "timestamp": now_iso(),
            })

    services.notify_team(
        {"production_head"},
        "Batch %s (%s) finished — %s, %s." % (
            batch_no, family, disposition, outputs_text(sizes, "actual_qty")),
        link="/production/batch/%d" % rec["id"])
    return rec, None


def batch_rows(status=None):
    rows = sorted(db.read("batch_records"),
                  key=lambda r: (r.get("completed_at") or r.get("created_at") or ""),
                  reverse=True)
    if status:
        rows = [r for r in rows if r.get("status") == status]
    return rows


def outputs_text(outputs, key="planned_qty", products=None):
    """"41 jars" for one size, "200 x 100 mL, 88 x 250 mL" for several.
    ``products``: {id: product}, when they were read already."""
    if len(outputs) == 1:
        return services.fmt_qty(outputs[0].get(key), outputs[0].get("unit") or "unit")
    products = products or {p["id"]: p for p in db.read("products")}
    names = {pid: p.get("variant") or p.get("name") for pid, p in products.items()}
    return ", ".join("%s x %s" % (services.fmt_qty(o.get(key)),
                                  names.get(o["product_id"]) or o.get("product_name"))
                     for o in outputs)


def title_of(rec, product=None):
    """What a batch makes: its product, or "Pure Honey, 2 sizes"."""
    sizes = len(rec.get("outputs") or [])
    if sizes < 2:
        return rec.get("product_name")
    product = product or db.get("products", rec.get("product_id")) or {}
    return "%s, %d sizes" % (product.get("family") or rec.get("product_name"), sizes)


def decorate(rec):
    """Add display-only keys used by templates."""
    row = dict(rec)
    row["sizes"] = outputs_of(rec)
    row["title"] = title_of(rec)
    row["planned_text"] = outputs_text(row["sizes"])
    row["made_text"] = outputs_text(row["sizes"], "actual_qty") \
        if rec.get("actual_yield") is not None else ""
    row["containers"] = [
        dict(p, code=(db.get("honey_containers", p.get("honey_container_id")) or {})
             .get("container_code") or "—") for p in rec.get("honey") or []]
    row["stage"] = stage(rec)
    row["next_label"] = next_label(rec)
    row["badge"] = disposition_badge(rec)
    row["status_label"] = status_label(rec)
    row["unit"] = product_unit(rec)
    steps = rec.get("steps") or []
    row["steps_done"] = sum(1 for s in steps if s.get("done"))
    row["steps_total"] = len(steps)
    return row


def batch_summary():
    month = services.this_month()
    rows = db.read("batch_records")
    done_month = [r for r in rows if r.get("status") == COMPLETED
                  and local_date(r.get("completed_at")).startswith(month)]
    return {
        "in_progress": sum(1 for r in rows if r.get("status") == IN_PROGRESS),
        "completed_month": len(done_month),
        "approved": sum(1 for r in done_month if r.get("disposition") == APPROVED),
        "disapproved": sum(1 for r in done_month if r.get("disposition") == DISAPPROVED),
    }


def last_signers(rec):
    """Names most recently used on this batch, to pre-fill the next sign-off."""
    conducted = checked = ""
    for l in rec.get("dispensing") or []:
        conducted = l.get("conducted_by") or conducted
        checked = l.get("checked_by") or checked
    for s in rec.get("steps") or []:
        if s.get("done"):
            conducted = s.get("conducted_by") or conducted
            checked = s.get("checked_by") or checked
    return conducted, checked


# --- Daily Production Report ---------------------------------------------------
def _month_bounds(month):
    try:
        year, mon = (int(x) for x in (month or "").split("-")[:2])
        first = date(year, mon, 1)
        if not 2000 <= year <= 2100:    # a typing mistake
            raise ValueError
    except (TypeError, ValueError):
        first = date.today().replace(day=1)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return first, last


def report_periods(first, last, view="week"):
    """[(label, start, end), ...] — weeks are days 1–7, 8–14, … of the month."""
    periods = []
    if view == "day":
        d = first
        while d <= last:
            periods.append(("%d" % d.day, d, d))
            d += timedelta(days=1)
        return periods
    start = first
    n = 1
    while start <= last:
        end = min(start + timedelta(days=6), last)
        periods.append(("Week %d · %d–%d" % (n, start.day, end.day), start, end))
        start = end + timedelta(days=1)
        n += 1
    return periods


def daily_report(month=None, view="week", show_all=False):
    """Rows exactly like the paper Daily Production Report.

    Bal. Fwd = stock at the start of the month = current stock minus every
    ledger change since then.  Each period shows IN / OUT / BAL."""
    first, last = _month_bounds(month)
    view = "day" if view == "day" else "week"
    periods = report_periods(first, last, view)
    today = date.today()
    first_iso = first.isoformat()

    moves = {}       # product_id -> [(day_iso, change)]
    since = {}       # product_id -> total change since month start (to now)
    for t in db.read("inventory_transactions"):
        if t.get("item_type") != "product":
            continue
        day = local_date(t.get("timestamp"))
        if day < first_iso:
            continue
        pid = int(t.get("item_id") or 0)
        change = _to_float(t.get("change_qty"))
        since[pid] = since.get(pid, 0.0) + change
        if day <= last.isoformat():
            moves.setdefault(pid, []).append((day, change))

    groups = []
    for group, products in product_groups():
        families = []
        by_family = {}
        for p in products:
            fam = p.get("family") or p.get("name")
            if fam not in by_family:
                by_family[fam] = {"family": fam, "rows": [], "active": False}
                families.append(by_family[fam])
            pid = int(p["id"])
            fwd = _to_float(p.get("stock_qty")) - since.get(pid, 0.0)
            bal = fwd
            cells = []
            total_in = total_out = 0.0
            pmoves = moves.get(pid, [])
            for label, start, end in periods:
                s, e = start.isoformat(), end.isoformat()
                qin = sum(c for d, c in pmoves if s <= d <= e and c > 0)
                qout = -sum(c for d, c in pmoves if s <= d <= e and c < 0)
                bal += qin - qout
                total_in += qin
                total_out += qout
                cells.append({"in": qin, "out": qout, "bal": bal,
                              "future": start > today})
            row = {"product": p, "label": p.get("variant") or p.get("name"),
                   "fwd": fwd, "cells": cells, "total_in": total_in,
                   "total_out": total_out, "bal": bal,
                   "moved": bool(pmoves)}
            if pmoves or abs(fwd) > 1e-9 or abs(bal) > 1e-9:
                by_family[fam]["active"] = True
            by_family[fam]["rows"].append(row)
        shown = [f for f in families if show_all or f["active"]]
        for f in shown:
            # A family with one unnamed size is a single row on the paper.
            f["single"] = len(f["rows"]) == 1 and not f["rows"][0]["product"].get("variant")
        if shown:
            groups.append({"group": group, "families": shown})
    return {"first": first, "last": last, "month": first.strftime("%Y-%m"),
            "month_label": first.strftime("%B %Y"), "view": view,
            "periods": periods, "groups": groups, "show_all": show_all}


# --- Retention samples -----------------------------------------------------------
def retention_due(sample):
    return (sample.get("status") != DISPOSED and bool(sample.get("exp_date"))
            and sample["exp_date"] < today_iso())


def retention_rows(show="retained"):
    rows = sorted(db.read("retention_samples"),
                  key=lambda r: (r.get("prod_date") or "", r.get("id") or 0), reverse=True)
    out = []
    for r in rows:
        row = dict(r)
        row["due"] = retention_due(r)
        product = db.get("products", r.get("product_id")) if r.get("product_id") else None
        row["unit"] = (product or {}).get("unit") or ""
        out.append(row)
    if show == "due":
        return [r for r in out if r["due"]]
    if show == "disposed":
        return [r for r in out if r.get("status") == DISPOSED]
    if show == "all":
        return out
    return [r for r in out if r.get("status") != DISPOSED]


def retention_summary():
    rows = db.read("retention_samples")
    return {
        "retained": sum(1 for r in rows if r.get("status") != DISPOSED),
        "due": sum(1 for r in rows if retention_due(r)),
        "disposed": sum(1 for r in rows if r.get("status") == DISPOSED),
    }


@db.atomic
def add_retention(user_id, qty, prod_date, exp_date, batch_record_id=None,
                  batch_no="", product_id=None, description="", remarks="",
                  inspected_by="", approved_by=""):
    """Keep a retention sample.  Returns (sample, error).  ``product_id``
    with a batch: which of its sizes the sample is."""
    batch = get_batch(batch_record_id) if batch_record_id else None
    if batch_record_id and not batch:
        return None, "Choose a batch record."
    made = None
    if batch:
        if batch.get("status") != COMPLETED:
            return None, "Choose a finished batch: %s is %s." % (
                batch.get("batch_no"), "still in progress" if batch.get("status") == IN_PROGRESS else "cancelled")
        batch_no = batch.get("batch_no")
        sizes = [o for o in outputs_of(batch) if _to_float(o.get("actual_qty")) > 0] or outputs_of(batch)
        if len(sizes) == 1:
            product_id = sizes[0]["product_id"]
        found = next((o for o in sizes if str(o["product_id"]) == str(product_id or "")), None)
        if not found:
            return None, "Choose the size of the sample: this batch filled %d sizes." % len(sizes)
        made = found
    batch_no = _clean(batch_no, 40).upper()
    if not batch_no:
        return None, "Enter the batch number."
    product = db.get("products", product_id) if product_id else None
    if not product:
        return None, "Choose the product."
    qty = _to_float(qty)
    if qty <= 0:
        return None, "Enter how many units are kept as a sample."
    if qty != int(qty) and not services._goods_measure(product.get("unit")):
        return None, "Enter how many units are kept as a whole number."
    if services.too_large(qty):
        return None, services.too_large(qty)
    if made:
        kept = sum(_to_float(s.get("qty")) for s in db.query("retention_samples", batch_record_id=batch["id"])
                   if s.get("product_id") == made["product_id"])
        if qty + kept > _to_float(made.get("actual_qty")) + 1e-9:
            return None, "Batch %s made %s of %s%s: a sample can't be more than that." % (
                batch_no, services.fmt_qty(made.get("actual_qty"), made.get("unit") or ""),
                product.get("name"), ", and %s are kept already" % services.fmt_qty(kept) if kept else "")
    if not (prod_date and exp_date):
        return None, "Enter the production and expiry dates."
    prod_date, err = services.check_day(prod_date, "the production date", past=True)
    exp_date, err2 = services.check_day(exp_date, "the expiry date")
    if err or err2:
        return None, err or err2
    if exp_date <= prod_date:
        return None, "The expiry date must be after the production date."
    inspected_by, approved_by = _clean(inspected_by, 80), _clean(approved_by, 80)
    if not inspected_by or not approved_by:
        return None, "Enter who inspected and who approved the sample."
    sample = db.insert("retention_samples", {
        "batch_no": batch_no,
        "batch_record_id": int(batch["id"]) if batch else None,
        "product_id": int(product["id"]),
        "product_name": product.get("name"),
        "description": _clean(description, 300),
        "prod_date": prod_date, "exp_date": exp_date, "qty": qty,
        "disposal_date": "", "status": RETAINED,
        "remarks": _clean(remarks, 500),
        "inspected_by": inspected_by, "approved_by": approved_by,
        "created_by": user_id, "created_at": now_iso(),
    })
    return sample, None


@db.atomic
def dispose_retention(sample_id, disposal_date, remarks="", user_id=None):
    sample = db.get("retention_samples", sample_id)
    if not sample:
        return None, "Retention sample not found."
    if sample.get("status") == DISPOSED:
        return None, "This sample was already disposed."
    disposal_date, err = services.check_day(disposal_date, "the disposal date", past=True, needed=True)
    if err:
        return None, err
    if sample.get("prod_date") and disposal_date < sample["prod_date"]:
        return None, "The disposal date cannot be before the production date."
    note = _clean(remarks, 300)
    merged = sample.get("remarks") or ""
    if note:
        merged = (merged + "\n" if merged else "") + "Disposal: " + note
    return db.update("retention_samples", sample["id"], {
        "status": DISPOSED, "disposal_date": disposal_date, "remarks": merged}), None


# --- Demo data -------------------------------------------------------------------
def _fit_size(product_id, wanted):
    """Largest batch size <= wanted that the materials on hand allow."""
    size = int(wanted)
    while size > 1:
        if all((r["shortfall"] or 0) <= 0
               for r in services.requirements_for(product_id, size)):
            return size
        size -= 1
    return size


def _backdate(rec, when):
    """Move a seeded batch's timestamps (and its ledger rows) into the past."""
    stamp = when.astimezone(timezone.utc).isoformat()
    db.update("batch_records", rec["id"], {"created_at": stamp, "completed_at": stamp})
    txns = db.read("inventory_transactions")
    changed = False
    for t in txns:
        if t.get("reference_id") == rec["batch_no"]:
            t["timestamp"] = stamp
            changed = True
    if changed:
        db.write("inventory_transactions", txns)
    orders = db.read("production_orders")
    for o in orders:
        if o.get("batch_no") == rec["batch_no"]:
            o["timestamp"] = stamp
    db.write("production_orders", orders)
    damages = db.read("damage_records")
    for d in damages:
        if d.get("reference") == rec["batch_no"]:
            d["recorded_at"] = stamp
    if damages:
        db.write("damage_records", damages)


def _seed_batch(products, name, size, days_ago, conducted, checked, qa, uid,
                lots=None, finish=True, steps_done=None, weighed=None):
    """``weighed``: material name -> amount per piece, for the lines a recipe
    leaves to be weighed when the batch starts."""
    product = products.get(name)
    if not product:
        return None
    size = _fit_size(product["id"], size)
    day = date.today() - timedelta(days=days_ago)
    lines = default_dispensing(product["id"], size)
    for i, l in enumerate(lines):
        if lots and i < len(lots):
            l["lot_no"], l["expiry_date"] = lots[i]
        l["conducted_by"] = l["checked_by"] = ""
        if l.pop("ask", False) and (weighed or {}).get(l["ingredient"]):
            l["theoretical_qty"] = round(weighed[l["ingredient"]] * size, 3)
    rec, err = start_batch(uid, product["id"], size, day.isoformat(),
                           default_expiry(day.isoformat()),
                           "%sT08:00" % day.isoformat(), lines, procedure_for(product))
    if err:
        print("production_service.seed_demo: %s — %s" % (name, err), file=sys.stderr)
        return None
    sign_dispensing(rec["id"], [(conducted, checked)] * len(lines), uid)
    steps = rec.get("steps") or []
    upto = len(steps) if steps_done is None else min(steps_done, len(steps))
    for i in range(upto):
        sign_step(rec["id"], i, conducted, checked, uid)
    if finish:
        rec, err = finish_batch(
            rec["id"], uid, "%sT16:30" % day.isoformat(), size, APPROVED, qa,
            qa_date=(day + timedelta(days=3)).isoformat(),
            test_date=(day + timedelta(days=1)).isoformat(),
            test_result_date=(day + timedelta(days=3)).isoformat(),
            remarks="Passed QA — released for selling.",
            yield_conducted_by=conducted, yield_checked_by=checked,
            test_conducted_by=conducted, test_checked_by=qa)
        if err:
            print("production_service.seed_demo: %s — %s" % (name, err), file=sys.stderr)
            return get_batch_by_name(products, name)
        _backdate(rec, datetime.combine(day, datetime.min.time()).astimezone()
                  + timedelta(hours=16, minutes=30))
        rec = get_batch(rec["id"])
    else:
        db.update("batch_records", rec["id"], {
            "created_at": datetime.combine(day, datetime.min.time()).astimezone()
            .astimezone(timezone.utc).isoformat()})
        rec = get_batch(rec["id"])
    return rec


def get_batch_by_name(products, name):
    product = products.get(name)
    if not product:
        return None
    rows = [r for r in db.read("batch_records") if r.get("product_id") == product["id"]]
    return rows[-1] if rows else None


def seed_demo(users):
    """Example BMRs and retention samples (called by seed.py on a fresh install)."""
    try:
        _seed_demo(users)
    except Exception:  # demo data must never stop the app from starting
        traceback.print_exc()


def _seed_demo(users):
    if db.read("batch_records"):
        return
    head = users.get("production_head") or users.get("admin") or {}
    admin = users.get("admin") or users.get("super_admin") or head
    uid = head.get("id")
    conducted = head.get("name") or "Production Team Head"
    checked = admin.get("name") or "Amamio Admin"
    qa = checked
    products = {p.get("name"): p for p in db.read("products")}

    moringa = _seed_batch(products, "Moringa Powder 100 g", 12, 10, conducted,
                          checked, qa, uid,
                          lots=[("MOR-1009", ""), ("PCH-W-0412", "")],
                          weighed={"Moringa": 0.6})
    hlgc = _seed_batch(products, "Honey Lemon Ginger Concentrate 300 mL", 24, 6,
                       conducted, checked, qa, uid,
                       lots=[("RH-1003", ""), ("LEM-1016", ""), ("GIN-1004", ""),
                             ("SQB-0920", "")])
    _seed_batch(products, "Pure Tableya 200 g", 20, 0, conducted, checked, qa, uid,
                lots=[("CAC-0930", "")], finish=False, steps_done=2)

    for rec, qty, past in ((moringa, 2, False), (hlgc, 1, True)):
        if not rec or rec.get("status") != COMPLETED:
            continue
        exp = rec.get("expiry_date")
        remarks = "Kept in the retention cabinet."
        if past:
            exp = (date.today() - timedelta(days=2)).isoformat()
            remarks = "Opened-bottle stability sample — keep until test is closed."
        add_retention(uid, qty, rec.get("production_date"), exp,
                      batch_record_id=rec["id"],
                      description="%s, sealed as sold" % (rec.get("product_name") or ""),
                      remarks=remarks, inspected_by=conducted, approved_by=checked)
