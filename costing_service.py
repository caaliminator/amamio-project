"""What a production batch cost and what it could earn.

* :func:`clean_costs`  — labor, freight and other cost, as Production types
  them on the finish form.
* :func:`snapshot`     — the cost of a batch at today's prices.  finish_batch
  stores it on the record (``costed_at``), so later prices never change it.
* :func:`costing_of`   — one batch for the pages: the stored snapshot, or for a
  batch finished before snapshots an estimate at today's prices, marked so.
* :func:`correct_costs` — labor, freight and other cost corrected afterwards,
  with who, when and the old amount.
* :func:`fill_missing` — a price nobody had entered when a batch was finished
  joins it as soon as there is one.  A price it has never changes.
* :func:`price_suggestions` — sizes whose cost rose since their price was set.

A price or an amount nobody entered is never counted as free: it is named in
``missing`` and the figures are shown as incomplete.
"""
import db
import prices_service
import services
import settings_service
from services import _to_float, fmt_qty, now_iso

HONEY, INGREDIENT, PACKAGING = "honey", "ingredient", "packaging"
# The cost breakdown, in the order it is always shown.
PARTS = [("honey", "Honey"), ("ingredients", "Other ingredients"),
         ("packaging", "Packaging"), ("labor", "Labor"),
         ("freight", "Freight"), ("other", "Other")]
# What may be corrected after the finish: (field, label).
CORRECTABLE = [("labor_cost", "Labor"), ("freight_cost", "Freight"),
               ("other_cost", "Other cost")]


# --- What Production types at the finish -------------------------------------
def _amount(value):
    """A typed amount: None when blank, -1 when it isn't zero or more."""
    text = str(value if value is not None else "").replace(",", "").replace("₱", "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return -1.0
    return number if 0 <= number < 1e9 else -1.0


def clean_costs(costs):
    """The labor, freight and other cost of a batch -> (record fields, error).

    ``costs``: workers, basis (hour / day / batch), time (hours or days),
    rate, amount (labor as one sum, instead of the rest), freight, other,
    other_note.  A blank rate is the standard rate of the settings; for labor
    counted another way that rate means nothing, so one is asked for.
    ``labor_cost`` stays None when there is nothing to work it out from."""
    costs = costs or {}
    typed = {}
    for key, label in (("workers", "how many people worked"), ("time", "how long they worked"),
                       ("rate", "the labor rate"), ("amount", "the labor cost"),
                       ("freight", "the freight cost"), ("other", "the other cost")):
        typed[key] = _amount(costs.get(key))
        if typed[key] is not None and typed[key] < 0:
            return None, "Enter %s as a number, zero or more, or leave it blank." % label
    standard_basis = settings_service.get(settings_service.LABOR_BASIS)
    basis = (costs.get("basis") or "").strip() or standard_basis
    if basis not in [key for key, _, _ in settings_service.LABOR_BASES]:
        return None, "Choose how the labor is counted: hours, days or the whole batch."
    rate = typed["rate"]
    if rate is None and basis == standard_basis:
        rate = settings_service.get(settings_service.LABOR_RATE)
    people, time = typed["workers"], typed["time"]
    if basis != standard_basis and rate is None and typed["amount"] is None \
            and (basis == "batch" or people is not None or time is not None):
        words = {key: said for key, _, said in settings_service.LABOR_BASES}
        return None, ("There is no standard rate %s. Enter the rate, or the whole labor cost."
                      % words[basis])
    if typed["amount"] is not None:
        labor = typed["amount"]
    elif basis == "batch":
        labor = rate
    else:
        started = people is not None or time is not None or typed["rate"] is not None
        if started and (people is None or time is None):
            return None, "Enter how many people worked and for how many %ss." % basis
        labor = people * time * rate if started and rate is not None else None
    other_note = str(costs.get("other_note") or "").strip()[:200]
    if typed["other"] and not other_note:
        return None, "Say what the other cost was for."
    return {
        "labor_workers": people, "labor_basis": basis,
        "labor_time": None if basis == "batch" else time,
        "labor_rate": rate if labor is not None and typed["amount"] is None else None,
        "labor_cost": None if labor is None else round(labor, 2),
        "freight_cost": None if typed["freight"] is None else round(typed["freight"], 2),
        "other_cost": None if typed["other"] is None else round(typed["other"], 2),
        "other_cost_note": other_note,
    }, None


# --- The cost of a batch ---------------------------------------------------------
def _category(material):
    if material and services.is_any_honey(material):
        return HONEY
    return PACKAGING if material and services.material_category(material) == "packaging" \
        else INGREDIENT


def _cost_lines(rec, facts):
    rows = []
    for line in rec.get("dispensing") or []:
        material = facts.materials.get(line.get("material_id"))
        qty = services.used_qty(line)
        price = facts.cost(material) if material else None
        rows.append({
            "material_id": line.get("material_id"), "name": line.get("ingredient"),
            "category": _category(material), "qty": qty,
            "unit": line.get("unit") or (material or {}).get("unit") or "",
            "unit_cost": price,
            "amount": None if price is None else round(qty * price, 2),
            "no_price": price is None and qty > 0})
    return rows


def _split(amount, weights):
    """Share an amount by weight, to the centavo, adding up exactly."""
    total = sum(weights)
    if total <= 0:
        return [0.0] * len(weights)
    shares = [round(amount * w / total, 2) for w in weights]
    biggest = weights.index(max(weights))
    shares[biggest] = round(shares[biggest] + amount - sum(shares), 2)
    return shares


def _volumes(outputs, products):
    """How much of the batch went into each size: pieces x volume or weight
    (pieces alone when a size has none, or mL and g are mixed)."""
    sizes = [products.get(o["product_id"]) or {} for o in outputs]
    made = [_to_float(o.get("actual_qty")) for o in outputs]
    if all(_to_float(p.get("size_qty")) > 0 for p in sizes) \
            and len({p.get("size_unit") for p in sizes}) == 1:
        return [n * _to_float(p["size_qty"]) for n, p in zip(made, sizes)]
    return made


def _packaging_shares(outputs, lines, facts):
    """Packaging cost per size: a jar belongs to the size whose recipe has it;
    what is in none of them, or in several, is shared by the piece."""
    shares = [0.0] * len(outputs)
    made = [_to_float(o.get("actual_qty")) for o in outputs]
    for line in lines:
        if line["category"] != PACKAGING or not line["amount"]:
            continue
        owners = [any(l["material_id"] == line["material_id"] for l in facts.lines(o["product_id"]))
                  and n > 0 for o, n in zip(outputs, made)]
        weights = [n if own or not any(owners) else 0 for own, n in zip(owners, made)]
        shares = [round(a + b, 2) for a, b in zip(shares, _split(line["amount"], weights))]
    return shares


def _all_of(line, lines):
    """How much of an ingredient the batch took: it has a line for every batch
    number it was taken from."""
    if not line["material_id"]:
        return line["qty"]
    return round(sum(l["qty"] for l in lines if l["material_id"] == line["material_id"]), 3)


def _main_ingredient(lines):
    """The line that says how much the batch could make, and the amount of all
    its lines: (line, quantity), or (None, None)."""
    main = next((l for l in lines if l["category"] == HONEY and l["qty"] > 0), None)
    if main:
        return main, sum(l["qty"] for l in lines if l["category"] == HONEY)
    main = next((l for l in lines if l["category"] == INGREDIENT and l["qty"] > 0
                 and l["material_id"]), None)
    return (main, _all_of(main, lines)) if main else (None, None)


def _possible(outputs, lines, facts):
    """The pieces the batch's main ingredient could have filled, per size:
    [(whole pieces, not rounded down)]."""
    main, qty = _main_ingredient(lines)
    if not main:
        return [(None, None)] * len(outputs)
    # Recipes name Raw Honey, whichever was used.
    material_id = facts.raw_honey_id if main["category"] == HONEY else main["material_id"]
    out = []
    for o in outputs:
        weighed = any(l["material_id"] == material_id and l.get("ask")
                      for l in facts.lines(o["product_id"]))
        guide = [] if weighed else services.possible_output([o["product_id"]], material_id, qty, facts)
        each = guide[0]["each"] if guide else None
        out.append((guide[0]["pieces"], round(qty / each, 3)) if each else (None, None))
    return out


def _possible_corrected(rec, outputs, lines, facts):
    """The sizes of a finished batch.  Before ``possible_from`` was kept, only
    the first line of an ingredient from two batch numbers was counted: what
    was possible is raised to all of it, by the recipe it was costed with."""
    main, qty = _main_ingredient(lines)
    if not main or main["category"] == HONEY or rec.get("possible_from") or qty <= main["qty"]:
        return outputs
    more, rows = qty / main["qty"], []
    for o, (pieces, exact) in zip(outputs, _possible(outputs, lines, facts)):
        if o.get("possible_exact"):
            exact = o["possible_exact"] * more      # it was kept to 3 decimals
            pieces, exact = int(exact + 0.0006 * more), round(exact, 3)
        rows.append(dict(o, possible_qty=pieces, possible_exact=exact)
                    if o.get("possible_qty") is not None and pieces is not None else o)
    return rows


def possible_shares(outputs):
    """How much of the possible output each size made is: 41 of 44 jars = 0.93.
    None when that isn't known for one of them.  Several sizes are added up,
    so they are compared with what was possible before it was rounded down to
    whole pieces (batches from before that was kept: the whole pieces)."""
    made = [o for o in outputs if _to_float(o.get("actual_qty")) > 0]
    possible = [len(made) > 1 and o.get("possible_exact") or o.get("possible_qty") for o in made]
    return [_to_float(o["actual_qty"]) / p for o, p in zip(made, possible)] if made and all(possible) else None


def _with_totals(rec, outputs, lines, products=None):
    """The batch-level figures, from its lines, its sizes (each with its
    ``packaging_cost``) and the labor / freight / other of ``rec``."""
    products = products or {p["id"]: p for p in db.read("products")}
    known = lambda key: _to_float(rec.get(key))         # noqa: E731
    material = round(sum(l["amount"] or 0 for l in lines if l["category"] != PACKAGING), 2)
    packaging = round(sum(l["amount"] or 0 for l in lines if l["category"] == PACKAGING), 2)
    shared = round(material + known("labor_cost") + known("freight_cost") + known("other_cost"), 2)
    total = round(shared + packaging, 2)
    made = sum(_to_float(o.get("actual_qty")) for o in outputs)
    approved = rec.get("disposition") != "DISAPPROVED"
    shares = _split(shared, _volumes(outputs, products))
    rows = []
    for o, share in zip(outputs, shares):
        qty = _to_float(o.get("actual_qty"))
        cost = round(share + _to_float(o.get("packaging_cost")), 2) if qty > 0 else None
        rows.append(dict(o, cost=cost, unit_cost=round(cost / qty, 2) if qty > 0 else None))
    income = round(sum(_to_float(o.get("actual_qty")) * _to_float(o.get("price"))
                       for o in rows), 2) if approved else 0.0
    # Without a selling price there is no income to compare with: the profit
    # is not known, which is not the same as a loss.
    unpriced = [o for o in rows if approved and _unpriced(o)]
    if unpriced and income <= 0:
        income = None
    profit = None if unpriced else round(income - total, 2)
    return {
        "outputs": rows, "cost_lines": lines,
        "material_cost": material, "packaging_cost": packaging, "total_cost": total,
        "cost_per_piece": round(total / made, 2) if len(rows) == 1 and made > 0 else None,
        "possible_income": income, "possible_profit": profit,
        "margin_pct": round(100.0 * profit / income, 1) if profit is not None and income > 0 else None,
    }


def _unpriced(output):
    """Pieces were made of this size, and nobody has set its selling price."""
    return _to_float(output.get("actual_qty")) > 0 and output.get("price") is None


def snapshot(rec, facts=None):
    """The cost fields of a finished batch at today's prices, ready to be
    stored on it.  ``rec`` has its sizes with the pieces made, its lines with
    what was used, its disposition and its labor / freight / other cost."""
    import production_service as ps
    facts = facts or services.RecipeFacts()
    outputs = ps.outputs_of(rec)
    lines = _cost_lines(rec, facts)
    packaging = _packaging_shares(outputs, lines, facts)
    for o, share, (possible, exact) in zip(outputs, packaging, _possible(outputs, lines, facts)):
        price = _to_float((facts.products.get(o["product_id"]) or {}).get("price"))
        o.update(price=price if price > 0 else None, packaging_cost=share, possible_qty=possible,
                 possible_exact=exact)
    return dict(_with_totals(rec, outputs, lines, facts.products), costed_at=now_iso(),
                honey_kg_per_liter=facts.honey_kg_per_liter,
                possible_from=_main_ingredient(lines)[1])


def fill_missing():
    """Put a selling price or a material's cost that was not known yet when a
    batch was finished on that batch, now that there is one.  Called whenever
    a price or a cost is saved, so a batch keeps the first one entered; what
    it already had is never touched.  Returns how many batches changed."""
    with db._lock:
        records, facts, changed = db.read("batch_records"), None, 0
        for rec in records:
            if not rec.get("costed_at"):
                continue
            outputs = [o for o in rec.get("outputs") or [] if o.get("price") is None]
            lines = [l for l in rec.get("cost_lines") or [] if l.get("no_price")]
            if not outputs and not lines:
                continue
            facts, found = facts or services.RecipeFacts(), False
            for o in outputs:
                price = _to_float((facts.products.get(o["product_id"]) or {}).get("price"))
                if price > 0:
                    o["price"], found = price, True
            for line in lines:
                material = facts.materials.get(line.get("material_id"))
                cost = facts.cost(material) if material else None
                # A cost per box says nothing about a line in kilos.
                if cost is None or not prices_service.same_unit(line.get("unit"), material.get("unit")):
                    continue
                line.update(unit_cost=cost, amount=round(line["qty"] * cost, 2), no_price=False)
                shares = _packaging_shares(rec["outputs"], [line], facts)
                for o, share in zip(rec["outputs"], shares):
                    o["packaging_cost"] = round(_to_float(o.get("packaging_cost")) + share, 2)
                found = True
            if found:
                rec.update(_with_totals(rec, rec["outputs"], rec["cost_lines"], facts.products))
                changed += 1
        if changed:
            db.write("batch_records", records)
        return changed


def costing_of(rec, facts=None):
    """Everything the costing pages show about one finished batch."""
    import production_service as ps
    facts = facts or services.RecipeFacts()
    product = facts.products.get(rec.get("product_id")) or {}
    estimated = not rec.get("costed_at")
    data = snapshot(rec, facts) if estimated else rec
    lines = data.get("cost_lines") or []
    outputs = _possible_corrected(data, data.get("outputs") or ps.outputs_of(rec), lines, facts)
    made = sum(_to_float(o.get("actual_qty")) for o in outputs)
    planned = sum(_to_float(o.get("planned_qty")) for o in outputs)
    approved = rec.get("disposition") == ps.APPROVED
    parts = {"honey": sum(l["amount"] or 0 for l in lines if l["category"] == HONEY),
             "ingredients": sum(l["amount"] or 0 for l in lines if l["category"] == INGREDIENT),
             "packaging": _to_float(data.get("packaging_cost")),
             "labor": _to_float(rec.get("labor_cost")),
             "freight": _to_float(rec.get("freight_cost")),
             "other": _to_float(rec.get("other_cost"))}
    missing_cost = ["%s: no price yet" % l["name"] if l.get("material_id")
                    else "%s: not on the materials list, so it has no price" % l["name"]
                    for l in lines if l.get("no_price")]
    if rec.get("labor_cost") is None:
        missing_cost.append("labor: people and time entered, but no rate"
                            if rec.get("labor_workers") else "labor: not entered")
    missing_income = ["%s: no selling price yet" % o["product_name"] for o in outputs
                      if approved and _unpriced(o)]
    shares = possible_shares(outputs)
    # The litre weight it was costed with, so its text stays as it was.
    density = _to_float(data.get("honey_kg_per_liter")) or facts.honey_kg_per_liter
    return {
        "id": rec["id"], "batch_no": rec.get("batch_no"), "title": ps.title_of(rec, product),
        "family": product.get("family") or rec.get("product_name"),
        "production_date": rec.get("production_date") or "",
        "disposition": rec.get("disposition"), "approved": approved,
        "estimated": estimated, "costed_at": rec.get("costed_at"),
        "outputs": outputs, "lines": lines, "parts": {k: round(v, 2) for k, v in parts.items()},
        "made": made, "planned": planned,
        "made_text": ps.outputs_text(outputs, "actual_qty", facts.products),
        "yield_pct": round(100.0 * sum(shares), 1) if shares else None,
        "input_text": _input_text(lines, density),
        "sentence": _sentence(outputs, lines, shares, facts, density),
        "material_cost": data.get("material_cost"), "packaging_cost": data.get("packaging_cost"),
        "total_cost": _to_float(data.get("total_cost")),
        "cost_per_piece": data.get("cost_per_piece"),
        # None = not known: no selling price yet.
        "income": data.get("possible_income"), "profit": data.get("possible_profit"),
        "margin": data.get("margin_pct"),
        "missing_cost": missing_cost, "missing_income": missing_income,
    }


def _input_text(lines, kg_per_liter):
    """"22 L of honey (30.8 kg)", or the first ingredient of other products."""
    honey = sum(l["qty"] for l in lines if l["category"] == HONEY)
    if honey > 0:
        liters = honey / kg_per_liter
        return "%s of honey (%s)" % (fmt_qty(round(liters, 1), "L"), fmt_qty(honey, "kg"))
    first = next((l for l in lines if l["category"] == INGREDIENT and l["qty"] > 0), None)
    return "%s of %s" % (fmt_qty(_all_of(first, lines), first["unit"]), first["name"]) if first else ""


def plural(count, unit):
    unit = unit or "unit"
    if count == 1 or unit.endswith("s"):
        return unit
    return unit + ("es" if unit.endswith(("ch", "x")) else "s")


def _sentence(outputs, lines, shares, facts, kg_per_liter):
    """"22 L of honey -> 41 jars of 500 mL (93% of the possible 44)"."""
    made = []
    for o in outputs:
        qty = _to_float(o.get("actual_qty"))
        size = (facts.products.get(o["product_id"]) or {}).get("variant")
        made.append("%s %s%s" % (fmt_qty(qty), plural(qty, o.get("unit")),
                                 " of %s" % size if size else ""))
    text = "%s → %s" % (_input_text(lines, kg_per_liter) or "This batch", ", ".join(made))
    if shares:
        text += " (%d%% of the possible%s)" % (
            round(100 * sum(shares)),
            " %s" % fmt_qty(outputs[0]["possible_qty"]) if len(outputs) == 1 else " output")
    return text


# --- Lists, figures and charts -----------------------------------------------------
def finished_batches():
    """Costings of the finished batches, newest first."""
    import production_service as ps
    facts = services.RecipeFacts()
    rows = [costing_of(rec, facts) for rec in db.read("batch_records")
            if rec.get("status") == ps.COMPLETED]
    return sorted(rows, key=lambda r: (r["production_date"], r["id"]), reverse=True)


def within(rows, date_from="", date_to="", family=""):
    """The rows of some production dates and of one product family."""
    return [r for r in rows if (not date_from or r["production_date"] >= date_from)
            and (not date_to or r["production_date"] <= date_to)
            and (not family or r["family"] == family)]


def totals(rows):
    """The figures of a list.  Batches without a selling price are in the
    cost, but the profit and the margin can only be of the others."""
    cost, income = sum(r["total_cost"] for r in rows), sum(r["income"] or 0 for r in rows)
    known = [r for r in rows if r["profit"] is not None]
    profit, sold = sum(r["profit"] for r in known), sum(r["income"] for r in known)
    return {"batches": len(rows), "cost": round(cost, 2),
            "income": round(income, 2) if any(r["income"] is not None for r in rows) else None,
            "profit": round(profit, 2) if known else None,
            "margin": round(100.0 * profit / sold, 1) if sold > 0 else None,
            "unpriced": len(rows) - len(known),
            "incomplete": sum(1 for r in rows if r["missing_cost"] or r["missing_income"]),
            "estimated": sum(1 for r in rows if r["estimated"])}


def breakdown(rows):
    """[{"key", "label", "amount", "pct"}] in the fixed order of PARTS."""
    sums = {key: round(sum(r["parts"][key] for r in rows), 2) for key, _ in PARTS}
    total = sum(sums.values())
    return [{"key": key, "label": label, "amount": sums[key],
             "pct": round(100.0 * sums[key] / total, 1) if total else 0.0} for key, label in PARTS]


def channel_income(row):
    """What the batch could bring in per marketplace after its fee.  A fee
    nobody entered stays unknown (None), and so does the profit of a batch
    with no selling price."""
    fees = settings_service.get(settings_service.MARKETPLACE_FEES) or {}
    rows = [{"channel": "Sold direct", "fee": 0.0, "income": row["income"], "profit": row["profit"]}]
    for channel in settings_service.FEE_CHANNELS:
        fee = fees.get(channel)
        after = None if fee is None or row["income"] is None \
            else round(row["income"] * (1 - fee / 100.0), 2)
        rows.append({"channel": channel, "fee": fee, "income": after,
                     "profit": None if after is None or row["profit"] is None
                     else round(after - row["total_cost"], 2)})
    return rows


# --- Corrections ---------------------------------------------------------------------
def correct_costs(batch_id, changes, user, note=""):
    """Correct labor, freight or other cost of a finished batch.  A blank
    field keeps what is saved.  Returns (record, error)."""
    import production_service as ps
    with db._lock:
        rec = ps.get_batch(batch_id)
        if not rec or rec.get("status") != ps.COMPLETED:
            return None, "Only a finished batch has costs to correct."
        new, log = {}, [dict(c) for c in rec.get("cost_changes") or []]
        for field, label in CORRECTABLE:
            amount = _amount((changes or {}).get(field))
            if amount is None:
                continue
            if amount < 0:
                return None, "%s must be an amount in pesos, zero or more." % label
            amount = round(amount, 2)
            if rec.get(field) is not None and abs(_to_float(rec[field]) - amount) < 0.005:
                continue
            new[field] = amount
            log.append({"field": field, "old_value": rec.get(field), "new_value": amount,
                        "note": str(note or "").strip()[:300], "changed_by": user["id"],
                        "changed_by_name": user.get("name") or "", "changed_at": now_iso()})
        if not new:
            return None, "Nothing was changed: type the corrected amount."
        if "labor_cost" in new:
            new["labor_rate"] = None        # the amount no longer comes from a rate
        new["cost_changes"] = log
        if rec.get("costed_at"):            # the material lines stay as they were
            new.update(_with_totals(dict(rec, **new), rec.get("outputs") or [],
                                    rec.get("cost_lines") or []))
        return db.update("batch_records", rec["id"], new), None


# --- Selling prices ------------------------------------------------------------------
def price_suggestions():
    """Sizes whose latest batch cost more than the first one made at the same
    selling price: the price that would keep the margin they had then.  Only
    fully priced batches are compared."""
    import production_service as ps
    history = {}
    for rec in sorted(db.read("batch_records"), key=lambda r: r.get("completed_at") or ""):
        if not rec.get("costed_at") or rec.get("disposition") != ps.APPROVED \
                or any(l.get("no_price") for l in rec.get("cost_lines") or []):
            continue
        for o in rec.get("outputs") or []:
            if o.get("unit_cost") and o.get("price"):
                history.setdefault(o["product_id"], []).append(
                    {"batch_id": rec["id"], "batch_no": rec.get("batch_no"),
                     "cost": o["unit_cost"], "price": o["price"],
                     "labor": rec.get("labor_cost") is not None})
    rows = []
    for product in services.active_products():
        runs = history.get(product["id"]) or []
        if len(runs) < 2:
            continue
        last = runs[-1]
        first = last
        for run in reversed(runs[:-1]):
            if abs(run["price"] - last["price"]) > 0.004:
                break
            if run["labor"] == last["labor"]:   # with labor against without: no comparison
                first = run
        if last["cost"] <= first["cost"] or first["cost"] >= first["price"]:
            continue
        margin = 1 - first["cost"] / first["price"]
        suggested = round(last["cost"] / (1 - margin), 2)
        if suggested > _to_float(product.get("price")) + 0.004:
            rows.append({"product_id": product["id"], "name": product.get("name"),
                         "price": _to_float(product.get("price")), "suggested": suggested,
                         "old_cost": first["cost"], "new_cost": last["cost"],
                         "margin": round(100 * margin, 1),
                         "from_batch": first["batch_no"], "batch_id": last["batch_id"],
                         "batch_no": last["batch_no"]})
    return rows
