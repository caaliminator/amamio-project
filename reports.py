"""Reports & Analytics hub (proposal section 8) + AI recommendations."""
from flask import Blueprint, render_template

import ai
import assets_service
import db
import expenses_service
import packing_service
import platform_service as ps
import services
from security import module_required

reports_bp = Blueprint("reports", __name__)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _cost_of_goods(sold_by_product, products):
    """Estimated material cost of what was sold: (cost, [products whose cost
    is incomplete — an amount or a price is missing])."""
    facts = services.RecipeFacts()
    total, incomplete = 0.0, []
    for p in products:
        sold = sold_by_product.get(p["id"], 0)
        if not sold:
            continue
        cost, missing = services.recipe_unit_cost(p["id"], facts)
        total += sold * cost
        if missing:
            incomplete.append({"name": p.get("name"), "missing": missing})
    return total, incomplete


@reports_bp.route("/")
@module_required("reports")
def index():
    materials = db.read("raw_materials")
    products = db.read("products")
    txns = db.read("inventory_transactions")
    orders = db.read("sales_orders")
    customers = db.read("customers")
    suppliers = db.read("suppliers")
    prod_orders = db.read("production_orders")

    # Inventory report
    inv_materials = []
    for m in materials:
        stock = _f(m.get("stock_qty"))
        reorder = _f(m.get("reorder_level"))
        inv_materials.append({
            "name": m.get("name"), "category": m.get("category"),
            "unit": m.get("unit"), "stock": stock, "reorder": reorder,
            "value": stock * (services.material_unit_cost(m) or 0.0),
            "low": reorder > 0 and stock <= reorder,
        })
    inv_products = []
    for p in products:
        stock = _f(p.get("stock_qty"))
        inv_products.append({
            "name": p.get("name"), "sku": p.get("sku"), "stock": stock,
            "price": _f(p.get("price")), "value": stock * _f(p.get("price")),
        })

    # Revenue of the confirmed orders, and the cost of what is on those same
    # orders (stock releases bring in no revenue here).
    sold_by_product, revenue = {}, 0.0
    for o in orders:
        if o.get("status") in services.SOLD_ORDERS:
            revenue += _f(o.get("total"))
            for it in o.get("items") or []:
                pid = it.get("product_id")
                sold_by_product[pid] = sold_by_product.get(pid, 0.0) + _f(it.get("qty"))
    paid_total = sum(_f(p.get("amount")) for p in db.read("payments"))
    outstanding, spend_by_customer = services.customer_sales()
    est_cogs, cogs_incomplete = _cost_of_goods(sold_by_product, products)
    profit = {
        "revenue": round(revenue, 2), "paid": round(paid_total, 2),
        "outstanding": outstanding,
        "est_cogs": round(est_cogs, 2),
        "gross_profit": round(revenue - est_cogs, 2),
        "incomplete": cogs_incomplete,
    }

    # Production report
    prod_rows = sorted(prod_orders, key=lambda o: o.get("timestamp", ""),
                       reverse=True)[:30]
    prod_summary = {
        "runs": ai.production_batches(prod_orders),
        "output": round(sum(_f(o.get("output_qty")) for o in prod_orders), 2),
        "rejected": round(sum(_f(o.get("rejected_qty")) for o in prod_orders), 2),
        "damaged": round(sum(_f(o.get("damaged_qty")) for o in prod_orders), 2),
    }
    damaged = [o for o in prod_orders
               if _f(o.get("damaged_qty")) or _f(o.get("rejected_qty"))]

    # Fast / slow movers
    top = ai.top_products_by_demand(n=50)
    movers = []
    if top:
        vmax = max((v for _, v in top), default=0)
        for name, v in top:
            if vmax <= 0:
                cls = "—"
            elif v >= vmax * 0.66:
                cls = "Fast"
            elif v >= vmax * 0.33:
                cls = "Medium"
            else:
                cls = "Slow"
            movers.append({"name": name, "demand": v, "class": cls})

    # Supplier report
    received = {}
    for b in db.read("receiving_batches"):
        received[b.get("supplier_id")] = received.get(b.get("supplier_id"), 0) + 1
    supplier_rows = [{
        "name": s.get("name"), "materials": s.get("materials_supplied"),
        "lead": s.get("lead_time_days"), "received": received.get(s["id"], 0),
    } for s in suppliers]

    # Customer purchase history
    cust_rows = []
    for c in customers:
        c_orders = [o for o in orders if o.get("customer_id") == c["id"]]
        cust_rows.append({
            "name": c.get("name"), "orders": len(c_orders),
            "spend": spend_by_customer.get(c["id"], 0.0),
        })
    cust_rows.sort(key=lambda r: r["spend"], reverse=True)

    # --- Receiving report -------------------------------------------------
    boxes = db.read("receiving_boxes")
    batches = db.read("receiving_batches")
    # Honey comes in containers: those of a delivery count like its boxes.
    cans = [c for c in db.read("honey_containers") if c.get("receiving_batch_id")]
    receiving = {
        "batches": len(batches),
        "boxes": len(boxes) + len(cans),
        "pending": len([b for b in boxes if services.box_status(b)
                        in (services.BOX_AWAITING, services.BOX_HOLD)])
        + len([c for c in cans if c.get("status") not in services.QC_RESULTS]),
        **services.received_figures(boxes, cans),
    }
    boxes_of, cans_of = {}, {}
    for b in boxes:
        boxes_of.setdefault(b.get("batch_id"), []).append(b)
    for c in cans:
        cans_of.setdefault(c["receiving_batch_id"], []).append(c)
    receiving_rows = sorted(
        [{"ref_no": b.get("ref_no"), "supplier": b.get("supplier_name"),
          "date": b.get("received_date"), "boxes": (b.get("box_count") or 0) + len(cans_of.get(b["id"], [])),
          **services.received_figures(boxes_of.get(b["id"], []), cans_of.get(b["id"], [])),
          "status": b.get("status"),
          "badge": services.RECEIVING_BADGE.get(b.get("status"), "badge-muted")}
         for b in batches],
        key=lambda r: r["date"] or "", reverse=True)[:20]

    damage_rows, damage_by_source = services.damage_summary()

    # --- Honey QC report --------------------------------------------------
    honey = services.honey_summary()
    honey_rows = sorted(
        [{"code": c.get("container_code"), "date": c.get("received_date"),
          "kg": c.get("net_weight_kg"), "moisture": c.get("moisture_pct"),
          "appearance": c.get("appearance"), "status": c.get("status"),
          "badge": services.QC_BADGE.get(c.get("status"), "badge-muted"),
          "disposition": c.get("disposition"), "used_for": c.get("allocated_to")}
         for c in db.read("honey_containers")],
        key=lambda r: r["date"] or "", reverse=True)[:25]

    # --- Packing report ---------------------------------------------------
    packing = services.packing_summary()
    packers = packing_service.top_packers(limit=10)

    # --- Sales platform report -------------------------------------------
    platform_rows, platform_totals = ps.platform_summary()
    platform_top = ps.top_products(limit=10)
    platform_series = ps.daily_series(days=14)

    # --- Maintenance report -----------------------------------------------
    maint_logs = db.read("maintenance_logs")
    done = [l for l in maint_logs if l.get("status") in expenses_service.MAINTENANCE_DONE]
    maintenance = {
        "logs": len(maint_logs),
        # As on the Expenses page: planned work isn't paid for yet, and parts
        # bought on a PO are counted there.
        "spend": expenses_service.maintenance_spend(maint_logs),
        "on_po": sum(1 for l in done if l.get("parts_on_po") and _f(l.get("cost"))),
        "downtime": round(sum(_f(l.get("downtime_hours"))
                              for l in maint_logs), 1),
        "due": assets_service.maintenance_due(),
    }

    # AI recommendations grouped (persist the latest snapshot -> AI_Recommendations)
    recs = ai.all_recommendations()
    services.save_ai_recommendations(recs)

    return render_template(
        "reports/index.html", kpis=ai.kpis(), inv_materials=inv_materials,
        inv_products=inv_products, profit=profit, prod_rows=prod_rows,
        prod_summary=prod_summary, damaged=damaged, movers=movers,
        supplier_rows=supplier_rows, cust_rows=cust_rows, recommendations=recs,
        receiving=receiving, receiving_rows=receiving_rows,
        damage_rows=damage_rows, damage_by_source=damage_by_source,
        honey=honey, honey_rows=honey_rows,
        packing=packing, packers=packers,
        platform_rows=platform_rows, platform_totals=platform_totals,
        platform_top=platform_top, platform_series=platform_series,
        maintenance=maintenance)
