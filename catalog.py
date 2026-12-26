"""Catalog blueprint: finished products, raw materials, and Bills of Materials."""
from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   url_for)

import additions_service as adds
import db
import prices_service
import production_service
import services
import supplier_service
from security import current_user, is_admin, module_required

catalog_bp = Blueprint("catalog", __name__)

DEFAULT_CATEGORIES = ["raw", "cleaning", "asset"]


def _categories():
    cats = list(DEFAULT_CATEGORIES)
    for m in db.read("raw_materials"):
        c = m.get("category")
        if c and c not in cats:
            cats.append(c)
    return cats


@catalog_bp.route("/", methods=["GET", "POST"])
@module_required("catalog")
def index():
    user, form = current_user(), {}
    if request.method == "POST":
        pid = (request.form.get("id") or "").strip()
        product, err = services.save_product(request.form, pid or None,
                                             may_price=is_admin(user))
        if not err:
            if pid:
                flash("Product updated.", "success")
                return redirect(url_for("catalog.index"))
            flash("'%s' added. Now set its recipe: what one batch takes." % product["name"],
                  "success")
            return redirect(url_for("catalog.product_bom", product_id=product["id"]))
        # The page comes back with the dialog open and what was typed in it.
        flash(err, "error")
        form = request.form.to_dict()

    facts = services.RecipeFacts()
    rows = {"active": [], "archived": []}
    products = sorted(db.read("products"), key=lambda p: (int(p.get("sort_order") or 9999),
                                                          p.get("name") or ""))
    for p in products:
        rows["active" if services.is_active(p) else "archived"].append(
            dict(p, lines=len(facts.lines(p["id"]))))
    return render_template(
        "catalog/products.html", active=rows["active"], archived=rows["archived"],
        groups=[g for g, _ in production_service.product_groups()],
        families=sorted({p.get("family") for p in products if p.get("family")}),
        size_units=services.SIZE_UNITS, is_admin=is_admin(user), form=form), 400 if form else 200


def _set_active(product_id, active):
    if not is_admin(current_user()):
        abort(403)
    product, err = services.set_product_active(product_id, active)
    if err:
        abort(404)
    if active:
        flash("%s is made again. Check its recipe before the next batch." % product["name"],
              "success")
        return redirect(url_for("catalog.index"))
    left = services.fmt_qty(product.get("stock_qty"), product.get("unit") or "")
    flash("%s is archived.%s" % (
        product["name"], " The %s left can still be sold." % left
        if services._to_float(product.get("stock_qty")) > 0 else ""), "success")
    return redirect(url_for("catalog.index"))


@catalog_bp.route("/product/<int:product_id>/archive", methods=["POST"])
@module_required("catalog")
def archive(product_id):
    return _set_active(product_id, False)


@catalog_bp.route("/product/<int:product_id>/restore", methods=["POST"])
@module_required("catalog")
def restore(product_id):
    return _set_active(product_id, True)


def _processing_honey_id():
    found = db.query("raw_materials", name=services.PROCESSING_HONEY)
    return found[0]["id"] if found else None


@db.atomic
def _update_material(form):
    """Save the edit form.  Only what was sent is changed; a blank number
    keeps the saved one (a blank cost must not make a material free).
    Returns an error text or None."""
    material = db.get("raw_materials", form.get("id"))
    if not material:
        return "Material not found."
    changes = {}
    if "name" in form:
        changes["name"] = form["name"].strip()
        if not changes["name"]:
            return "Material name is required."
        if changes["name"] != material.get("name"):
            if material["id"] in (services._honey_material_id(), _processing_honey_id()):
                return ("'%s' can't be renamed: the honey pages and the batches look it up by this name."
                        % material.get("name"))
            # Upper case or spaces corrected on the item itself is no duplicate.
            if supplier_service.norm(changes["name"]) != supplier_service.norm(material.get("name")):
                problem = adds.problem("material", changes)
                if problem:
                    return problem
    for key in ("category", "unit"):
        if (form.get(key) or "").strip():
            changes[key] = form[key].strip()
    if form.get("track_mode") in services.TRACK_MODE_LABELS:
        changes["track_mode"] = form["track_mode"]
    numbers = {}
    for key, label in (("reorder_level", "reorder level"), ("unit_cost", "unit cost"),
                       ("stock_qty", "stock")):
        raw = (form.get(key) or "").strip()
        if not raw:
            continue
        numbers[key] = services._to_float(raw, -1.0)
        if not 0 <= numbers[key] <= services.MAX_NUMBER:
            return "The %s must be a number from zero to 1,000,000,000." % label
    stock = numbers.pop("stock_qty", None)
    changes.update(numbers)
    if "supplier_id" in form:
        raw = form["supplier_id"].strip()
        changes["supplier_id"] = int(raw) if raw.isdigit() else None
    if "expiry_date" in form:
        changes["expiry_date"], problem = services.check_day(form["expiry_date"], "the expiry date")
        # (A date from before the check stays as it was.)
        if problem and form["expiry_date"].strip() != (material.get("expiry_date") or ""):
            return problem
        if problem:
            del changes["expiry_date"]
    cost, was = changes.get("unit_cost"), services._to_float(material.get("unit_cost"))
    other_unit = "unit" in changes and not prices_service.same_unit(changes["unit"], material.get("unit"))
    # A cost belongs to its unit: the price of a piece is not the price of a
    # box.  The form says which unit its cost was typed for.
    if other_unit and was > 0 and (cost is None or not (
            prices_service.same_unit(form["cost_unit"], changes["unit"]) if form.get("cost_unit")
            else abs(cost - was) > 0.00004)):
        return "%s is counted by the %s now: enter its cost per %s too (it was %s per %s)." % (
            material.get("name"), changes["unit"], changes["unit"], services.fmt_peso(was),
            material.get("unit") or "pc")
    # The stock box starts with the stock of that moment: it only changes the
    # stock when another figure was typed, and never over a later movement.
    now = services._to_float(material.get("stock_qty"))
    if stock is not None and (form.get("stock_was") or "").strip():
        was_stock = services._to_float(form["stock_was"])
        if abs(stock - was_stock) < 1e-6:
            stock = None
        elif abs(was_stock - now) > 1e-6:
            return ("The stock of %s changed to %s while this form was open, so nothing was saved. Check "
                    "the stock and save again." % (material.get("name"),
                                                      services.fmt_qty(now, material.get("unit") or "")))
    if stock is not None and abs(stock - now) < 1e-9:
        stock = None
    if stock is not None:
        problem = services.honey_floor_problem(material["id"], stock)
        if problem:
            return problem
    if other_unit:
        if stock is not None:
            return "Change the unit first, then correct the stock in the new unit."
        problem = services.unit_change_problem(material, changes["unit"])
        if problem:
            return problem
        reorder = services.convert_unit(material, changes["unit"], (current_user() or {}).get("id"))
        if abs(changes.get("reorder_level", 0) - services._to_float(material.get("reorder_level"))) < 1e-9 \
                or "reorder_level" not in changes:
            changes["reorder_level"] = reorder
    db.update("raw_materials", material["id"], changes)
    if cost is not None and (other_unit and cost > 0 or abs(cost - was) > 0.00004):
        prices_service.log_manual(material["id"], cost, (current_user() or {}).get("id"),
                                  "Materials list")
        prices_service.cost_known()
    if other_unit:
        prices_service.unit_changed(material["id"])
    # The usual supplier is always one of the item's suppliers.
    if changes.get("supplier_id"):
        supplier_service.ensure_link(changes["supplier_id"], material["id"])
    if stock is not None:
        # Changing stock here records an inventory adjustment in the ledger.
        services.record_adjustment("material", material["id"], stock,
                                   reason="Stock edit via catalog",
                                   user_id=(current_user() or {}).get("id"))
    return None


@catalog_bp.route("/materials", methods=["GET", "POST"])
@module_required("catalog")
def materials():
    form = {}
    if request.method == "POST" and not (request.form.get("id") or "").strip():
        # A new material or supply: only the Admin adds one, and it joins the
        # materials list once the Super Admin approves it.
        user = current_user()
        if not adds.can_add(user):
            flash("New materials and supplies are added by the Admin and approved "
                  "by the Super Admin.", "error")
            return redirect(url_for("catalog.materials"))
        kind = "material" if request.form.get("category") == "raw" else "supply"
        payload, err = adds.clean_item(request.form, kind)
        req = None
        if not err:
            req, err = adds.submit(kind, payload, user)
        if err:
            flash(err, "error")
            return redirect(url_for("catalog.materials"))
        flash("'%s' sent to the Super Admin for approval." % payload["name"], "success")
        return redirect(url_for("additions.detail", req_id=req["id"]))
    if request.method == "POST":
        err = _update_material(request.form)
        flash(err or "Material updated.", "error" if err else "success")
        if not err:
            return redirect(url_for("catalog.materials"))
        form = request.form.to_dict()

    return render_template("catalog/materials.html",
                           materials=[dict(m, cost=services.material_unit_cost(m),
                                           byproduct=services.is_byproduct(m))
                                      for m in db.read("raw_materials")],
                           categories=_categories(),
                           suppliers=db.read("suppliers"),
                           track_modes=services.TRACK_MODES,
                           track_labels=services.TRACK_MODE_LABELS,
                           can_add=adds.can_add(current_user()), form=form), 400 if form else 200


def _recipe_from_form(form):
    """The rows typed on the recipe page, as services.save_recipe takes them."""
    lines = []
    for mid, qty, unit, when in zip(form.getlist("i_material_id"), form.getlist("i_qty"),
                                    form.getlist("i_unit"), form.getlist("i_when")):
        lines.append({"material_id": mid, "qty": "" if when == "ask" else qty, "unit": unit,
                      "ask": when == "ask", "per_piece": False})
    for mid, qty in zip(form.getlist("p_material_id"), form.getlist("p_qty")):
        lines.append({"material_id": mid, "qty": qty, "unit": "", "ask": False,
                      "per_piece": True})
    return lines


def _recipe_from_record(product, facts):
    """The saved recipe in the same shape.  A line from before batches (an
    amount per piece) is shown as the amount for one batch."""
    makes = services._to_float(product.get("recipe_yield")) or 1
    lines = []
    for line in facts.lines(product["id"]):
        packaging = services.is_packaging_line(line, facts.materials[line["material_id"]])
        qty = line.get("batch_qty")
        if qty in (None, "") and not line.get("ask"):
            qty = services._to_float(line.get("qty_per_unit")) * (1 if packaging else makes)
        lines.append({"material_id": str(line["material_id"]),
                      "qty": "" if qty in (None, "") else "%.10g" % qty,
                      "unit": line.get("batch_unit") or "", "ask": bool(line.get("ask")),
                      "per_piece": packaging})
    return lines


@catalog_bp.route("/product/<int:product_id>/bom", methods=["GET", "POST"])
@module_required("catalog")
def product_bom(product_id):
    product = db.get("products", product_id)
    if not product:
        abort(404)
    facts = services.RecipeFacts()
    if request.method == "POST":
        lines = _recipe_from_form(request.form)
        _, err = services.save_recipe(product_id, request.form.get("recipe_yield"), lines,
                                      note=request.form.get("recipe_note"))
        if not err:
            flash("Recipe saved.", "success")
            return redirect(url_for("catalog.product_bom", product_id=product_id))
        flash(err, "error")
        shown = {"makes": request.form.get("recipe_yield") or "",
                 "note": request.form.get("recipe_note") or "", "lines": lines}
    else:
        shown = {"makes": "%.10g" % services._to_float(product.get("recipe_yield"))
                 if product.get("recipe_yield") else ("1" if facts.lines(product_id) else ""),
                 "note": product.get("recipe_note") or "",
                 "lines": _recipe_from_record(product, facts)}
    choices = production_service.ingredient_materials()
    listed = {m["id"] for m in choices}
    choices += [facts.materials[l["material_id"]] for l in facts.lines(product_id)
                if l["material_id"] not in listed]
    materials = [dict(m, group=services.material_category(m), units=services.recipe_units(m))
                 for m in choices]
    return render_template(
        "catalog/bom.html", product=product, shown=shown, materials=materials,
        active=services.is_active(product), is_admin=is_admin(current_user()),
        rows=services.requirements_for(product_id, 1, facts))
