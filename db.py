"""JSON file storage layer for the Amamio Sales & Inventory Management System.

Each "table" lives in data/<collection>.json as a JSON list of dicts.  Access is
thread-safe via a module-level RLock; writes are atomic (temp file + os.replace).

DATA_DIR is a module global so it can be reassigned in tests / alternate
deployments before any read/write happens.

MIGRATION TO MySQL
------------------
``SCHEMA`` below declares every collection as a real relational table: column
names, SQL types, primary/foreign keys and which fields are embedded child
lists (which become their own tables).  ``mysql_export.py`` turns that
declaration into ``schema.sql`` + a full data dump, so moving off JSON is a
single command and requires no rewrite of the application code.
"""
import functools
import json
import os
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

# --- Column type shorthands used by SCHEMA ---------------------------------
ID = "INT UNSIGNED NOT NULL"
FK = "INT UNSIGNED NULL"
STR = "VARCHAR(255) NULL"
SHORT = "VARCHAR(64) NULL"
TEXT = "TEXT NULL"
NUM = "DECIMAL(14,3) NULL"
MONEY = "DECIMAL(14,2) NULL"
UNIT_MONEY = "DECIMAL(14,4) NULL"   # the price of one unit: a label at 0.4167
BOOL = "TINYINT(1) NOT NULL DEFAULT 0"
RATIO = "DECIMAL(14,6) NULL"        # recipe amounts: finer than stock
TS = "DATETIME NULL"
DATE = "DATE NULL"

# Every collection, declared as a table.  "children" entries are embedded JSON
# lists on the parent record that become separate MySQL tables on migration.
SCHEMA = {
    # --- Settings ----------------------------------------------------------
    # One row per setting (settings_service.py): the figures an admin can
    # change, and the version of the data folder (upgrades.py).
    "settings": {
        "columns": {
            "id": ID, "key": "VARCHAR(64) NOT NULL", "value": TEXT,
            "updated_by": FK, "updated_at": TS,
        },
        "unique": ["key"],
        "json_fields": ["value"],
        "foreign_keys": {"updated_by": "users"},
    },

    # --- People & access ---------------------------------------------------
    "users": {
        "columns": {
            "id": ID, "name": STR, "username": "VARCHAR(64) NOT NULL",
            "password_hash": "VARCHAR(255) NULL", "role": SHORT, "email": STR,
            "phone": SHORT, "team": SHORT, "theme": SHORT, "hide_notes": BOOL,
            "active": BOOL,
            # Staff profile (profiles.py) — printed on the forms.
            "first_name": STR, "middle_name": STR, "last_name": STR,
            "suffix": SHORT, "position": STR, "gender": SHORT,
            "birthdate": DATE, "employee_no": SHORT, "date_hired": DATE,
            "address": TEXT, "emergency_contact": STR,
            "photo": STR, "signature": STR,
            # The packing team a packing member works in (one at a time).
            "packing_team_id": FK,
            "session_no": "INT NULL", "last_login": TS, "created_at": TS,
        },
        "unique": ["username"],
        "foreign_keys": {"packing_team_id": "packing_teams"},
    },
    # Staff without a system account (Super Admin → Employees) — picked as
    # the requesting employee on a purchase request.
    "employees": {
        "columns": {
            "id": ID, "first_name": STR, "middle_name": STR, "last_name": STR,
            "suffix": SHORT, "name": STR, "position": STR, "department": SHORT,
            "employee_no": SHORT, "phone": SHORT, "created_at": TS,
        },
    },
    "roles": {
        "columns": {"id": ID, "key": SHORT, "name": STR, "description": TEXT},
    },

    # --- Partners ----------------------------------------------------------
    # The client's Supplier Directory spreadsheet: No., name, address,
    # mobile numbers (several, " / "-separated), contact person, items
    # supplied, email, TIN and supplier type ("Reference"), filed under
    # Raw / Production / Packing / Office.  The same name may appear twice
    # for two branches (different addresses).
    "suppliers": {
        "columns": {
            "id": ID, "ref_no": SHORT, "name": STR, "tin": SHORT,
            "category": SHORT, "supplier_type": SHORT,
            "contact_person": STR, "phone": STR, "email": STR,
            "address": TEXT, "materials_supplied": TEXT, "buy_from": STR,
            "lead_time_days": "INT NULL", "notes": TEXT,
            # On the Approved Supplier List (SOP AFP-WH-SOP-001 section 6)
            "approved": BOOL, "approved_by": FK, "approved_at": TS,
            "created_at": TS,
        },
        "foreign_keys": {"approved_by": "users"},
    },
    # New employees, suppliers, materials and supplies added by the Admin,
    # waiting for (or decided by) the Super Admin.  ``payload`` holds what
    # was filled in; ``record_id`` is the record created on approval, in the
    # table for its ``kind`` (employees / suppliers / raw_materials).
    "creation_requests": {
        "columns": {
            "id": ID, "kind": SHORT, "title": STR, "payload": TEXT,
            "status": SHORT, "requested_by": FK, "requested_by_name": STR,
            "decided_by": FK, "decided_by_name": STR, "decided_at": TS,
            "remarks": TEXT, "record_id": "INT NULL", "created_at": TS,
        },
        "foreign_keys": {"requested_by": "users", "decided_by": "users"},
    },
    # Which catalog items each supplier supplies (many-to-many).  The item's
    # usual supplier (raw_materials.supplier_id) is one of these.
    "supplier_items": {
        "columns": {
            "id": ID, "supplier_id": FK, "material_id": FK, "created_at": TS,
        },
        "foreign_keys": {"supplier_id": "suppliers",
                         "material_id": "raw_materials"},
    },
    "customers": {
        "columns": {
            "id": ID, "name": STR, "contact_person": STR, "phone": SHORT,
            "email": STR, "address": TEXT, "channel": SHORT, "notes": TEXT,
            "created_at": TS,
        },
    },

    # --- Catalog -----------------------------------------------------------
    # Every stocked item that is not equipment: raw materials, packaging
    # (jars / bottles / pouches / cap seals / packing supplies), cleaning and
    # office supplies.  ``category`` says which month-end report it is on,
    # ``subcategory`` the heading within that report.
    "raw_materials": {
        "columns": {
            "id": ID, "name": STR, "category": SHORT, "subcategory": SHORT,
            "unit": SHORT, "track_mode": SHORT, "stock_qty": NUM,
            "reorder_level": NUM, "supplier_id": FK, "unit_cost": UNIT_MONEY,
            "expiry_date": DATE, "storage_location": STR, "created_at": TS,
            # A stock line made in the plant (honey that failed QC, powder
            # left over after juicing): never bought, so not offered for
            # purchasing or receiving.
            "internal": BOOL,
        },
        "foreign_keys": {"supplier_id": "suppliers"},
    },
    # Finished goods, one row per size (as on the Daily Production Report):
    # ``product_group`` = Honey / Cacao / Coffee / Powder / Others,
    # ``family`` = e.g. "Pure Honey", ``variant`` = e.g. "250 mL" (the text),
    # ``size_qty`` + ``size_unit`` = the same size as a number, in mL or g.
    # ``active`` false = archived: no longer made, never deleted.
    # ``recipe_yield`` = the pieces one recipe batch makes.
    "products": {
        "columns": {
            "id": ID, "name": STR, "sku": SHORT, "product_group": SHORT,
            "family": STR, "variant": SHORT, "unit": SHORT, "stock_qty": NUM,
            "reorder_level": NUM, "price": MONEY, "location": STR,
            "category": SHORT, "sort_order": "INT NULL", "created_at": TS,
            "active": BOOL, "size_qty": NUM, "size_unit": SHORT,
            "recipe_yield": NUM, "recipe_note": TEXT,
        },
    },
    # A recipe line.  Ingredients are measured for a whole batch
    # (``batch_qty`` in ``batch_unit``, "" = the material's stock unit, for
    # ``products.recipe_yield`` pieces); packaging is per piece
    # (``qty_per_unit`` alone, as on recipes from before batches).
    # ``ask``: the amount is weighed and entered when a batch starts.
    # Read a line's amount through services.line_qty_per_unit: box / sack
    # and litres of honey are converted live, the stored figure is a copy.
    "bill_of_materials": {
        "columns": {
            "id": ID, "product_id": FK, "material_id": FK,
            "qty_per_unit": RATIO, "batch_qty": RATIO, "batch_unit": SHORT,
            "ask": BOOL, "notes": TEXT,
        },
        "foreign_keys": {"product_id": "products", "material_id": "raw_materials"},
    },

    # --- Module 1: receiving area, then inspection & cleaning ---------------
    # Part 1: the Receiving Team Head opens a delivery and labels every box /
    # crate with a QR code.  Part 2: each box is inspected and cleaned, and
    # its content split into usable / can't be used / damaged.  The columns
    # follow SOP AFP-WH-SOP-001: a delivery is the Material Receiving Report
    # (AFP-WH-FRM-001), a box inspection the Incoming Material Inspection
    # Checklist (AFP-WH-FRM-002).
    "receiving_batches": {
        "columns": {
            # ref_no is the MRR No.
            "id": ID, "ref_no": SHORT, "supplier_id": FK, "supplier_name": STR,
            "supplier_contact": STR,
            "po_id": FK, "po_no": SHORT, "delivery_ref": STR,
            "received_date": DATE, "received_time": SHORT,
            "delivered_by": STR, "vehicle_plate": SHORT,
            "receiving_area": STR, "docs_checked": TEXT, "docs_other": STR,
            "proof": STR,               # picture / PDF of the delivery receipt (uploads.py)
            "or_no": SHORT, "or_proof": STR,    # official receipt no. + its file
            "ar_no": SHORT, "ar_proof": STR,    # acknowledgement receipt no. + its file
            "received_by": FK, "status": SHORT,
            "remarks": TEXT, "discrepancies": TEXT,
            "box_count": "INT NULL", "container_count": "INT NULL", "total_declared": NUM, "total_good": NUM,
            "total_unusable": NUM, "total_damaged": NUM,
            "inventory_updated_by": FK, "inventory_updated_at": TS,
            # Quick Control Check, answered when the receipt is closed
            "control_check": TEXT,
            # checked_by_name = "Verified by"; approved_by_name = QA approval
            "checked_by_name": STR, "approved_by_name": STR,
            "closed_by": FK, "created_at": TS, "closed_at": TS,
        },
        "foreign_keys": {"supplier_id": "suppliers", "received_by": "users",
                         "po_id": "purchase_orders",
                         "inventory_updated_by": "users", "closed_by": "users"},
        "json_fields": ["docs_checked", "discrepancies", "control_check"],
    },
    "receiving_boxes": {
        "columns": {
            "id": ID, "batch_id": FK, "box_code": SHORT, "seq": "INT NULL",
            "material_id": FK, "material_name": STR, "unit": SHORT,
            # The purchase-order line this box was delivered against, if any
            "po_id": FK, "po_line_no": "INT NULL",
            # Each box counts as one on that line (an older record without
            # this may hold the whole order)
            "counted_by_box": BOOL,
            "track_mode": SHORT, "declared_qty": NUM,
            # lot_no: the batch no. the system gives (ITEM-YYYY-MM-NNN);
            # supplier_lot: the supplier's own lot no., if one was written.
            "lot_no": SHORT, "supplier_lot": SHORT, "mfg_date": DATE,
            "expiry_date": DATE, "packaging_condition": SHORT,
            "temperature_c": NUM,
            # Part 2 — inspection & cleaning
            "good_qty": NUM, "unusable_qty": NUM, "unusable_reason": TEXT,
            "damaged_qty": NUM, "damage_reason": TEXT, "cleaned": BOOL,
            "short_qty": NUM,           # declared but not in the box
            "visual_inspection": SHORT, "coa_check": SHORT,
            "sampling_test": SHORT, "acceptance_status": SHORT,
            "nonconformity": TEXT, "action_taken": TEXT,
            "verified_by_name": STR, "checked_by": FK, "checked_at": TS,
            # Incoming Material Inspection Checklist: {point: {result, remarks}}
            "inspection_no": SHORT, "checklist": TEXT,
            "checklist_lane": SHORT,    # "raw" / "supplies": which checklist was used
            "visual_description": TEXT,
            "test_parameter": STR, "test_spec": STR, "test_result": STR,
            "test_method": STR,
            "photos": TEXT,             # inspection photos (uploads.py), a list
            # Where the box is on the floor
            "status": SHORT, "stage": SHORT, "location": STR,
            "released_to": SHORT, "released_at": TS,
            "received_by": FK, "created_at": TS,
        },
        "foreign_keys": {"batch_id": "receiving_batches",
                         "material_id": "raw_materials", "checked_by": "users",
                         "received_by": "users", "po_id": "purchase_orders"},
        "json_fields": ["checklist", "photos"],
    },
    # Nonconforming Material Hold / Rejection Report (AFP-WH-FRM-003): one per
    # box put on HOLD or REJECTED — containment, disposition, closure.
    "nonconformance_reports": {
        "columns": {
            "id": ID, "report_no": SHORT, "box_id": FK, "box_code": SHORT,
            "batch_id": FK, "mrr_no": SHORT, "po_no": SHORT,
            "supplier_id": FK, "supplier_name": STR,
            "material_id": FK, "material_name": STR, "lot_no": SHORT,
            "unit": SHORT, "qty_affected": NUM, "raised_as": SHORT,
            "reported_by": FK, "department": STR,
            "nc_types": TEXT, "nc_other": STR, "findings": TEXT,
            "containment": TEXT, "hold_location": STR, "qty_segregated": NUM,
            "tag_no": SHORT, "contained_by": FK, "contained_at": TS,
            "disposition": SHORT, "disposition_details": TEXT,
            "justification": TEXT, "accepted_qty": NUM,
            "supplier_response": TEXT, "disposed_by": FK, "disposed_at": TS,
            "qa_approved_by_name": STR, "closure_verified_by_name": STR,
            "closed_by": FK, "closed_at": TS, "status": SHORT,
            "created_at": TS,
        },
        "foreign_keys": {"box_id": "receiving_boxes",
                         "batch_id": "receiving_batches",
                         "supplier_id": "suppliers",
                         "material_id": "raw_materials",
                         "reported_by": "users", "contained_by": "users",
                         "disposed_by": "users", "closed_by": "users"},
        "json_fields": ["nc_types", "containment"],
    },

    # --- Honey production: containers + moisture/appearance QC --------------
    "honey_containers": {
        "columns": {
            "id": ID, "container_code": SHORT, "batch_ref": SHORT,
            "source": SHORT, "supplier_id": FK, "supplier_name": STR, "harvest_date": DATE,
            "received_date": DATE, "gross_weight_kg": NUM, "tare_weight_kg": NUM,
            "net_weight_kg": NUM, "status": SHORT, "moisture_pct": NUM,
            "appearance": SHORT, "qc_notes": TEXT, "qc_by": FK, "qc_at": TS,
            "disposition": SHORT, "allocated_to": STR, "allocated_at": TS,
            "allocated_kg": NUM, "remaining_kg": NUM,
            # Where it was harvested and from which trees, in free text.
            "harvest_location": STR, "tree_type": STR,
            "material_id": FK, "created_by": FK, "created_at": TS,
            # Received at the Receiving Area as part of a delivery (and a PO
            # line): the same delivery as the PO's other items.
            "receiving_batch_id": FK, "po_id": FK, "po_line_no": "INT NULL",
        },
        "children": {"allocations": "honey_allocations"},
        "foreign_keys": {"supplier_id": "suppliers", "qc_by": "users",
                         "material_id": "raw_materials", "created_by": "users",
                         "receiving_batch_id": "receiving_batches",
                         "po_id": "purchase_orders"},
    },
    # Where a container's honey went: PASS honey to selling products, FAILED
    # honey to the products that can still use it.
    "honey_allocations": {
        "columns": {
            "id": ID, "honey_container_id": FK, "product": STR, "kg": NUM,
            "allocated_by": FK, "allocated_at": TS,
            # Written by a finished production batch (not by hand).
            "batch_record_id": FK, "batch_no": SHORT,
        },
        "foreign_keys": {"honey_container_id": "honey_containers",
                         "batch_record_id": "batch_records",
                         "allocated_by": "users"},
    },

    # --- Module 4: packing area (per sales channel) ------------------------
    # In Progress -> Packed -> Disbursed (handed straight to the customer /
    # VIP / walk-in) or Handed to Courier (logistics, with tracking number).
    # team_id is empty on runs from before teams.  stock_source: where the
    # products came from, "packing" (the team's stock), "finished" (finished
    # goods) or "" (a sales order's, taken out when it was confirmed).
    "packing_runs": {
        "columns": {
            "id": ID, "run_code": SHORT, "channel": SHORT, "team_id": FK,
            "team_name": STR, "packing_request_id": FK, "stock_source": SHORT,
            "packer_id": FK,
            "packer_name": STR, "pack_date": DATE, "order_ref": STR,
            "sales_order_id": FK, "status": SHORT, "total_qty": NUM,
            "damaged_qty": NUM, "stock_released": BOOL,
            "dispatch_type": SHORT, "handed_to": STR, "handed_at": TS,
            "courier": STR, "tracking_no": SHORT, "parcel_count": "INT NULL",
            "dispatch_notes": TEXT, "dispatched_by": FK,
            "remarks": TEXT, "created_by": FK, "created_at": TS,
            "packed_at": TS,
        },
        "children": {"items": "packing_items", "assistants": "packing_assistants",
                     "materials": "packing_run_materials"},
        "foreign_keys": {"packer_id": "users", "sales_order_id": "sales_orders",
                         "team_id": "packing_teams",
                         "packing_request_id": "packing_requests",
                         "created_by": "users"},
    },
    "packing_items": {
        "columns": {
            "id": ID, "packing_run_id": FK, "product_id": FK, "name": STR,
            "qty": NUM, "unit": SHORT, "damaged_qty": NUM,
            # Taken from the team's stock to replace damaged pieces of a sales
            # order (its own pieces left the stock when it was confirmed).
            "extra_qty": NUM, "notes": TEXT,
            # Sent out, and came back without reaching the customer.
            "back_qty": NUM,
        },
        "foreign_keys": {"packing_run_id": "packing_runs",
                         "product_id": "products"},
    },
    # Teammates who helped the main packer of a run.
    "packing_assistants": {
        "columns": {"id": ID, "packing_run_id": FK, "user_id": FK, "name": STR},
        "foreign_keys": {"packing_run_id": "packing_runs", "user_id": "users"},
    },
    # Boxes, tape… a run used, from the team's packing stock: one row per
    # batch no. it came from.
    "packing_run_materials": {
        "columns": {
            "id": ID, "packing_run_id": FK, "material_id": FK, "name": STR,
            "qty": NUM, "unit": SHORT, "lot_no": SHORT,
        },
        "foreign_keys": {"packing_run_id": "packing_runs",
                         "material_id": "raw_materials"},
    },
    # A team packs one or more platforms (packing_service.py).
    "packing_teams": {
        "columns": {
            "id": ID, "name": STR, "channels": TEXT, "active": BOOL,
            "created_by": "INT UNSIGNED NULL", "created_at": TS,
        },
        "json_fields": ["channels"],
    },
    # What a team holds, released by Production.  Every change is a row in
    # packing_stock_moves.  item_id is a product or a material (item_type).
    "packing_stock": {
        "columns": {
            "id": ID, "team_id": FK, "item_type": SHORT, "item_id": FK,
            "qty": NUM, "updated_at": TS,
        },
        "foreign_keys": {"team_id": "packing_teams"},
    },
    "packing_stock_moves": {
        "columns": {
            "id": ID, "team_id": FK, "item_type": SHORT, "item_id": FK,
            "item_name": STR, "unit": SHORT, "change_qty": NUM,
            "balance_after": NUM, "kind": SHORT, "reference": STR,
            "reason": TEXT, "lot_no": SHORT, "user_id": FK, "moved_at": TS,
        },
        "foreign_keys": {"team_id": "packing_teams", "user_id": "users"},
    },
    # Packing asks Production for the stock its orders need.
    # Waiting for release -> Partly released -> Released (or Rejected / Cancelled).
    "packing_requests": {
        "columns": {
            "id": ID, "request_no": SHORT, "team_id": FK, "team_name": STR,
            "channel": SHORT, "requested_on": DATE, "needed_by": DATE,
            "order_refs": TEXT, "notes": TEXT, "status": SHORT,
            "requested_by": FK, "requested_by_name": STR, "created_at": TS,
            "decided_by": FK, "decided_by_name": STR, "decided_at": TS,
            "decision_note": TEXT,
            "rest_of": FK,              # the closed request it asks the rest of
        },
        "children": {"items": "packing_request_items",
                     "changes": "packing_request_changes"},
        "foreign_keys": {"team_id": "packing_teams", "requested_by": "users",
                         "decided_by": "users", "rest_of": "packing_requests"},
    },
    "packing_request_items": {
        "columns": {
            "id": ID, "packing_request_id": FK, "item_type": SHORT,
            "item_id": FK, "name": STR, "unit": SHORT, "ordered_qty": NUM,
            "requested_qty": NUM, "reason": TEXT, "released_qty": NUM,
        },
        "foreign_keys": {"packing_request_id": "packing_requests"},
    },
    # The ordered quantity of a line lowered after the request was made (the
    # customer cancelled, or it was typed wrong): who, when and what it was.
    "packing_request_changes": {
        "columns": {
            "id": ID, "packing_request_id": FK, "product_id": FK, "name": STR,
            "old_ordered": NUM, "new_ordered": NUM, "old_requested": NUM,
            "new_requested": NUM, "reason": TEXT, "changed_by": FK,
            "changed_by_name": STR, "changed_at": TS,
        },
        "foreign_keys": {"packing_request_id": "packing_requests",
                         "product_id": "products", "changed_by": "users"},
    },

    # --- Sales platform imports (Shopee / TikTok / Lazada / ...) ------------
    "platform_templates": {
        "columns": {
            "id": ID, "platform": SHORT, "name": STR, "sheet_index": "INT NULL",
            "header_row": "INT NULL", "date_format": SHORT, "active": BOOL,
            "mapping_json": TEXT, "notes": TEXT, "created_at": TS,
            "updated_at": TS,
        },
    },
    "platform_imports": {
        "columns": {
            "id": ID, "platform": SHORT, "template_id": FK, "filename": STR,
            "rows_read": "INT NULL", "rows_imported": "INT NULL",
            "rows_skipped": "INT NULL", "duplicates": "INT NULL",
            "gross_amount": MONEY, "net_amount": MONEY, "period_from": DATE,
            "period_to": DATE, "status": SHORT, "message": TEXT,
            "imported_by": FK, "imported_at": TS,
        },
        "foreign_keys": {"template_id": "platform_templates",
                         "imported_by": "users"},
    },
    "platform_sales": {
        "columns": {
            "id": ID, "platform": SHORT, "import_id": FK, "order_ref": SHORT,
            "order_line": SHORT, "order_date": DATE, "sku": SHORT,
            "product_name": STR, "variation": STR, "product_id": FK,
            "qty": NUM, "unit_price": MONEY, "gross_amount": MONEY,
            "discount": MONEY, "shipping_fee": MONEY, "net_amount": MONEY,
            "order_status": SHORT, "status_group": SHORT, "buyer_name": STR,
            "region": STR, "row_no": "INT NULL",
            "upload_ids": TEXT,         # every upload that had it: "3,7"
            # What each of them said: the first in full, then the changes.
            # Only on a line that was in more than one.
            "upload_values": TEXT,
            "created_at": TS,
        },
        "json_fields": ["upload_values"],
        "foreign_keys": {"import_id": "platform_imports",
                         "product_id": "products"},
    },

    # --- Production --------------------------------------------------------
    "production_orders": {
        "columns": {
            "id": ID, "product_id": FK, "product_name": STR, "qty": NUM,
            "batch_no": SHORT, "status": SHORT, "output_qty": NUM,
            "rejected_qty": NUM, "damaged_qty": NUM, "notes": TEXT,
            "user_id": FK, "timestamp": TS,
        },
        "children": {"materials_used": "production_materials"},
        "foreign_keys": {"product_id": "products", "user_id": "users"},
    },
    "production_materials": {
        "columns": {
            "id": ID, "production_order_id": FK, "material_id": FK, "qty": NUM,
        },
        "foreign_keys": {"production_order_id": "production_orders",
                         "material_id": "raw_materials"},
    },

    # --- Module 3: equipment, supplies and every movement in and out ---------
    # The asset register follows the paper "Inventory of Assets" (AFP-001 …)
    # plus the header block of the "Equipment Maintenance Log".
    "assets": {
        "columns": {
            "id": ID, "item_no": SHORT, "name": STR, "category": SHORT,
            "cost_per_item": MONEY, "quantity": NUM, "unit": SHORT,
            "qty_out": NUM, "condition": SHORT, "years_in_use": NUM,
            "remarks": TEXT, "serial_number": SHORT, "model": SHORT,
            "manufacturer": STR, "date_of_purchase": DATE, "location": STR,
            "contact_details": STR, "active": BOOL, "created_at": TS,
        },
        "unique": ["item_no"],
    },
    "asset_movements": {
        "columns": {
            "id": ID, "asset_id": FK, "asset_name": STR, "direction": SHORT,
            "qty": NUM, "reason": SHORT, "person": STR, "destination": STR,
            "expected_return": DATE, "notes": TEXT, "recorded_by": FK,
            "moved_at": TS,
        },
        "foreign_keys": {"asset_id": "assets", "recorded_by": "users"},
    },
    "maintenance_logs": {
        "columns": {
            "id": ID, "asset_id": FK, "asset_name": STR, "type": SHORT,
            "performed_on": DATE, "performed_time": SHORT, "description": TEXT,
            "performed_by": STR,
            "cost": MONEY,
            # Its parts were bought on a PO: the cost is counted there.
            "parts_on_po": BOOL, "next_due": DATE, "status": SHORT,
            "downtime_hours": NUM, "notes": TEXT, "recorded_by": FK,
            "created_at": TS,
            # Who moved it on last (Scheduled -> In Progress -> Completed)
            "updated_by": FK, "updated_at": TS,
        },
        "foreign_keys": {"asset_id": "assets", "recorded_by": "users", "updated_by": "users"},
    },
    # Supplies (raw / packaging / cleaning / office) taken in or issued out.
    "stock_movements": {
        "columns": {
            "id": ID, "material_id": FK, "material_name": STR,
            "category": SHORT, "direction": SHORT, "qty": NUM, "unit": SHORT,
            "reason": SHORT, "person": STR, "reference": STR, "notes": TEXT,
            "balance_after": NUM, "recorded_by": FK, "moved_at": TS,
            # The batch it came from / went to; batch_new = this IN started
            # a batch of its own (stock that did not come through receiving).
            "batch_no": SHORT, "batch_new": BOOL, "expiry_date": DATE,
        },
        "foreign_keys": {"material_id": "raw_materials", "recorded_by": "users"},
    },
    # Stock that left without naming its batch (a count, a stock edit): which
    # batches it came off (services.settle_batches).  Blank batch no.: stock
    # that never had one.  Below zero: put back by a later count.  Zero: stock
    # came in.  fix: no stock left or came back, the batch's own records were
    # put right (it was named for more than it held).
    "batch_shortages": {
        "columns": {
            "id": ID, "material_id": FK, "batch_no": SHORT, "qty": NUM, "unit": SHORT,
            "reference": STR, "user_id": FK, "created_at": TS, "fix": BOOL,
        },
        "foreign_keys": {"material_id": "raw_materials", "user_id": "users"},
    },
    # What each material has cost over time (prices_service.py): one row per
    # accepted PO line, cost typed by hand, or price when tracking began.
    # price / landed_price are for one stock unit, without / with the PO's
    # freight, fees, tax and discount; po_price is per po_unit, as on the PO.
    "material_prices": {
        "columns": {
            "id": ID, "material_id": FK, "price": UNIT_MONEY, "landed_price": UNIT_MONEY,
            "unit": SHORT, "source": SHORT, "po_id": FK, "po_line_no": "INT NULL",
            "po_price": UNIT_MONEY, "po_unit": SHORT, "reference": STR,
            "supplier_id": FK, "supplier_name": STR,
            # needs_price: bought in another unit, the price per stock unit is
            # still to be typed.  history_only: never changed unit_cost.
            "needs_price": BOOL, "history_only": BOOL, "typed_by": FK,
            "effective_on": DATE, "recorded_by": FK, "created_at": TS,
        },
        "foreign_keys": {"material_id": "raw_materials", "po_id": "purchase_orders",
                         "supplier_id": "suppliers", "typed_by": "users",
                         "recorded_by": "users"},
    },
    # Money spent outside purchase orders (expenses_service.py): wages, bills,
    # deliveries, small purchases.  Voided, never deleted.
    "expenses": {
        "columns": {
            "id": ID, "spent_on": DATE, "category": SHORT, "description": STR,
            "qty": NUM, "unit": SHORT, "amount": MONEY, "payee": STR,
            "reference": STR, "notes": TEXT,
            # The receipt, a picture or PDF under uploads/expenses.
            "receipt_file": STR, "receipt_kind": SHORT, "receipt_name": STR,
            "recorded_by": FK, "created_at": TS,
            "voided": BOOL, "void_reason": TEXT, "voided_by": FK, "voided_at": TS,
        },
        "foreign_keys": {"recorded_by": "users", "voided_by": "users"},
    },
    # Finished goods taken IN or issued OUT by hand (Products In / Out).
    "product_movements": {
        "columns": {
            "id": ID, "product_id": FK, "product_name": STR,
            "product_group": SHORT, "direction": SHORT, "qty": NUM,
            "unit": SHORT, "reason": SHORT, "person": STR, "reference": STR,
            "notes": TEXT, "balance_after": NUM, "recorded_by": FK,
            "moved_at": TS,
        },
        "foreign_keys": {"product_id": "products", "recorded_by": "users"},
    },
    # The paper month-end reports: a physical count per category per month.
    "month_end_counts": {
        "columns": {
            "id": ID, "period": SHORT, "category": SHORT, "counted_by": FK,
            "counted_at": TS, "notes": TEXT, "adjusted": BOOL,
        },
        "children": {"lines": "month_end_count_lines"},
        "foreign_keys": {"counted_by": "users"},
    },
    "month_end_count_lines": {
        "columns": {
            "id": ID, "month_end_count_id": FK, "material_id": FK, "name": STR,
            "unit": SHORT, "system_qty": NUM, "physical_qty": NUM,
            "variance": NUM,
        },
        "foreign_keys": {"month_end_count_id": "month_end_counts",
                         "material_id": "raw_materials"},
    },

    # --- Facility records (paper forms) ------------------------------------
    "sanitation_records": {
        "columns": {
            "id": ID, "record_date": DATE, "phase": SHORT,
            "conducted_by": STR, "inspected_by": STR, "remarks": TEXT,
            "recorded_by": FK, "created_at": TS,
        },
        "children": {"areas": "sanitation_areas"},
        "foreign_keys": {"recorded_by": "users"},
    },
    "sanitation_areas": {
        "columns": {
            "id": ID, "sanitation_record_id": FK, "location": STR,
            "current_status": SHORT, "action": TEXT, "date_undertaken": DATE,
            "remarks": TEXT,
        },
        "foreign_keys": {"sanitation_record_id": "sanitation_records"},
    },
    "pest_control_records": {
        "columns": {
            "id": ID, "period": SHORT, "record_date": DATE,
            "monitored_by": STR, "remarks": TEXT, "recorded_by": FK,
            "created_at": TS,
        },
        "children": {"areas": "pest_control_areas"},
        "foreign_keys": {"recorded_by": "users"},
    },
    "pest_control_areas": {
        "columns": {
            "id": ID, "pest_control_record_id": FK, "area": STR,
            "pest_activity": BOOL, "observation": TEXT,
            "corrective_action": TEXT, "signed_by": STR,
        },
        "foreign_keys": {"pest_control_record_id": "pest_control_records"},
    },

    # --- Production records (paper forms) ----------------------------------
    # Batch Manufacturing Record: header, dispensing & weighing, procedure,
    # yield and the QA's final disposition.  One batch may fill several sizes
    # of a product: ``outputs`` lists them, while product_id / batch_size /
    # actual_yield hold the main size and the totals (records without outputs
    # are from before that: one size).
    "batch_records": {
        "columns": {
            "id": ID, "batch_no": SHORT, "product_id": FK, "product_name": STR,
            "batch_size": NUM, "production_date": DATE, "expiry_date": DATE,
            "start_at": TS, "end_at": TS, "theoretical_yield": NUM,
            "actual_yield": NUM, "test_date": DATE, "test_result_date": DATE,
            "yield_conducted_by": STR, "yield_checked_by": STR,
            "test_conducted_by": STR, "test_checked_by": STR,
            "disposition": SHORT, "qa_name": STR, "qa_date": DATE,
            "remarks": TEXT, "status": SHORT, "stock_posted": BOOL,
            "created_by": FK, "created_at": TS, "completed_at": TS,
            # Raw honey taken without naming its container: planned and used.
            "honey_unrecorded_kg": NUM, "honey_unrecorded_used_kg": NUM,
            # Labor as Production gave it: people x hours / days, or one
            # amount for the batch.  A blank rate = the standard rate.
            "labor_workers": NUM, "labor_basis": SHORT, "labor_time": NUM,
            "labor_rate": MONEY, "other_cost_note": STR,
            # Cost and possible income (costing_service.py), frozen when the
            # batch is finished (``costed_at``).
            "material_cost": MONEY, "packaging_cost": MONEY,
            "labor_cost": MONEY, "freight_cost": MONEY, "other_cost": MONEY,
            "total_cost": MONEY, "cost_per_piece": MONEY,
            "possible_income": MONEY, "possible_profit": MONEY,
            "margin_pct": NUM, "costed_at": TS,
            # What a litre of honey weighed when it was costed.
            "honey_kg_per_liter": NUM,
            # How much of the main ingredient the possible output is worked
            # out from: all its lines (missing: the first line only).
            "possible_from": NUM,
        },
        "children": {"dispensing": "batch_dispensing",
                     "steps": "batch_steps",
                     "byproducts": "batch_byproducts",
                     "outputs": "batch_outputs",
                     "honey": "batch_honey",
                     "cost_lines": "batch_cost_lines",
                     "cost_changes": "batch_cost_changes"},
        "foreign_keys": {"product_id": "products", "created_by": "users"},
    },
    # The sizes a batch fills.  ``possible_qty`` = what the main ingredient
    # really used could have filled of that size (whole pieces);
    # ``possible_exact`` = the same before rounding down.
    "batch_outputs": {
        "columns": {
            "id": ID, "batch_record_id": FK, "product_id": FK,
            "product_name": STR, "planned_qty": NUM, "actual_qty": NUM,
            "unit": SHORT, "price": MONEY, "possible_qty": NUM,
            "possible_exact": NUM, "packaging_cost": MONEY, "cost": MONEY, "unit_cost": MONEY,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "product_id": "products"},
    },
    # The passed containers combined in a batch.  ``kg`` is reserved while the
    # batch is in progress, ``used_kg`` is what it really took.
    "batch_honey": {
        "columns": {
            "id": ID, "batch_record_id": FK, "honey_container_id": FK,
            "kg": NUM, "used_kg": NUM, "moisture_pct": NUM,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "honey_container_id": "honey_containers"},
    },
    # What the batch used, at the prices of the day it was finished.
    # ``category``: honey / ingredient / packaging.
    "batch_cost_lines": {
        "columns": {
            "id": ID, "batch_record_id": FK, "material_id": FK, "name": STR,
            "category": SHORT, "qty": NUM, "unit": SHORT, "unit_cost": UNIT_MONEY,
            "amount": MONEY, "no_price": BOOL,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "material_id": "raw_materials"},
    },
    # Labor, freight or other cost corrected after the batch was finished.
    "batch_cost_changes": {
        "columns": {
            "id": ID, "batch_record_id": FK, "field": SHORT,
            "old_value": MONEY, "new_value": MONEY, "note": TEXT,
            "changed_by": FK, "changed_by_name": STR, "changed_at": TS,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "changed_by": "users"},
    },
    "batch_dispensing": {
        "columns": {
            "id": ID, "batch_record_id": FK, "material_id": FK,
            "ingredient": STR, "lot_no": SHORT, "expiry_date": DATE,
            # actual_qty: what was really used, entered at the finish.
            "theoretical_qty": NUM, "actual_qty": NUM, "unit": SHORT,
            "ask": BOOL,                # the recipe gives no amount: type it
            "conducted_by": STR, "checked_by": STR,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "material_id": "raw_materials"},
    },
    "batch_steps": {
        "columns": {
            "id": ID, "batch_record_id": FK, "process": STR,
            "conducted_by": STR, "checked_by": STR, "done": BOOL,
            "done_at": TS,
        },
        "foreign_keys": {"batch_record_id": "batch_records"},
    },
    # Powder left over from a batch, kept as an internal material (no cost:
    # the batch's own product carries it).
    "batch_byproducts": {
        "columns": {
            "id": ID, "batch_record_id": FK, "material_id": FK, "name": STR,
            "qty": NUM, "unit": SHORT,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "material_id": "raw_materials"},
    },
    "retention_samples": {
        "columns": {
            "id": ID, "batch_no": SHORT, "batch_record_id": FK,
            "product_id": FK, "product_name": STR, "description": TEXT,
            "prod_date": DATE, "exp_date": DATE, "qty": NUM,
            "disposal_date": DATE, "status": SHORT, "remarks": TEXT,
            "inspected_by": STR, "approved_by": STR, "created_by": FK,
            "created_at": TS,
        },
        "foreign_keys": {"batch_record_id": "batch_records",
                         "product_id": "products", "created_by": "users"},
    },

    # --- Sales / fulfilment -------------------------------------------------
    "sales_orders": {
        "columns": {
            "id": ID, "customer_id": FK, "customer_name": STR, "channel": SHORT,
            "status": SHORT, "order_date": TS, "subtotal": MONEY,
            "discount": MONEY, "total": MONEY, "payment_status": SHORT,
            "remarks": TEXT, "created_by": FK,
        },
        "children": {"items": "sales_order_items"},
        "foreign_keys": {"customer_id": "customers", "created_by": "users"},
    },
    "sales_order_items": {
        "columns": {
            "id": ID, "sales_order_id": FK, "product_id": FK, "name": STR,
            "qty": NUM, "unit_price": MONEY, "line_total": MONEY,
        },
        "foreign_keys": {"sales_order_id": "sales_orders",
                         "product_id": "products"},
    },
    "payments": {
        "columns": {
            "id": ID, "sales_order_id": FK, "amount": MONEY, "method": SHORT,
            "reference": STR, "paid_at": TS, "recorded_by": FK,
        },
        "foreign_keys": {"sales_order_id": "sales_orders",
                         "recorded_by": "users"},
    },
    "deliveries": {
        "columns": {
            "id": ID, "sales_order_id": FK, "packing_run_id": FK,
            "customer_name": STR, "status": SHORT, "scheduled_date": DATE,
            "driver": STR, "address": TEXT, "delivered_at": TS,
            "confirmed_by_customer": BOOL, "notes": TEXT, "created_by": FK,
            # The packing runs it brought, set when it is marked Delivered.
            "run_ids": TEXT,
        },
        "json_fields": ["run_ids"],
        "foreign_keys": {"sales_order_id": "sales_orders",
                         "packing_run_id": "packing_runs", "created_by": "users"},
    },
    "returns": {
        "columns": {
            "id": ID, "sales_order_id": FK, "product_id": FK,
            "product_name": STR, "qty": NUM, "reason": TEXT, "status": SHORT,
            "created_at": TS, "handled_by": FK,
            # Where the pieces were (packing_service.RETURN_SOURCES), how many
            # of them were never sent, and how many went back to stock (not
            # those damaged while packing).
            "source": SHORT, "unsent_qty": NUM, "restocked_qty": NUM,
        },
        "foreign_keys": {"sales_order_id": "sales_orders",
                         "product_id": "products", "handled_by": "users"},
    },
    "sales_requests": {
        "columns": {
            "id": ID, "product_id": FK, "product_name": STR,
            "product_unit": SHORT, "qty": NUM, "channel": SHORT,
            "requestor_id": FK, "requestor_name": STR, "status": SHORT,
            "remarks": TEXT, "decided_by": FK, "fulfilled_by": FK,
            "created_at": TS,
        },
        "foreign_keys": {"product_id": "products", "requestor_id": "users",
                         "decided_by": "users", "fulfilled_by": "users"},
    },

    # --- Requests & approvals ----------------------------------------------
    # Purchase Request Form (see purchasing_service.py for the paper fields).
    "purchase_requests": {
        "columns": {
            "id": ID, "type": SHORT, "pr_no": SHORT, "requestor_id": FK,
            "requested_by_name": STR, "department": SHORT, "purpose": TEXT,
            # The team head who raised it signs it as approved by the dept.
            "dept_head_id": FK, "dept_head_name": STR,
            "dept_head_position": STR, "dept_approved_at": DATE,
            "date_requested": DATE, "product_id": FK, "product_name": STR,
            "qty": NUM, "reason": TEXT, "needed_by": DATE, "urgency": SHORT,
            "notes": TEXT, "total_estimated": MONEY, "status": SHORT,
            "remarks": TEXT, "check_remarks": TEXT, "checked_by_name": STR,
            "checked_at": TS, "approved_by_name": STR,
            "purchasing_by_name": STR, "purchasing_date": DATE,
            "decided_by": FK, "decided_at": TS, "created_at": TS,
        },
        "children": {"items": "purchase_request_items"},
        "foreign_keys": {"requestor_id": "users", "product_id": "products",
                         "decided_by": "users", "dept_head_id": "users"},
    },
    "purchase_request_items": {
        "columns": {
            "id": ID, "purchase_request_id": FK, "item_id": "INT NULL",
            "name": STR, "purpose_use": STR, "unit": SHORT,
            "category": SHORT, "description": TEXT, "material_id": FK,
            "requested_qty": NUM, "est_unit_cost": UNIT_MONEY, "est_total": MONEY,
            "preferred_supplier": STR, "preferred_supplier_id": FK,
            "budget_category": SHORT,
            "remark": TEXT, "approved_qty": NUM, "received_qty": NUM,
            "status": SHORT, "note": TEXT, "qr_token": SHORT,
            "po_id": FK, "po_no": SHORT,
        },
        "foreign_keys": {"purchase_request_id": "purchase_requests",
                         "material_id": "raw_materials",
                         "preferred_supplier_id": "suppliers",
                         "po_id": "purchase_orders"},
    },
    # Purchase Order (paper form), prepared from an approved PR.
    "purchase_orders": {
        "columns": {
            "id": ID, "po_no": SHORT, "purchase_request_id": FK,
            "pr_no": SHORT, "po_date": DATE, "expected_delivery": DATE,
            "payment_terms": STR, "advance_amount": MONEY,
            "supplier_id": FK, "supplier_name": STR,
            "supplier_address": TEXT, "supplier_contact": STR,
            "supplier_tin": SHORT, "supplier_contact_person": STR,
            # Supplier type from the directory; supplier_reference is the
            # supplier's quotation / invoice no., typed on the PO.
            "supplier_type": SHORT, "supplier_reference": STR,
            "deliver_to": STR,
            "delivery_address": TEXT, "delivery_instructions": TEXT,
            "delivery_contact": STR, "subtotal": MONEY, "discount": MONEY,
            "freight": MONEY, "labor": MONEY, "other_fees": MONEY,
            "other_fees_note": STR, "vat_type": SHORT,   # "VAT" / "NON VAT"
            "vat_rate": NUM, "tax": MONEY,
            "grand_total": MONEY,
            "terms": TEXT, "prepared_by_name": STR, "prepared_at": DATE,
            "checked_by_name": STR, "checked_at": DATE, "approved_by_name": STR,
            "approved_at": DATE, "supplier_ack_name": STR,
            "supplier_ack_date": DATE, "status": SHORT, "delivered_at": DATE,
            "cancelled_at": DATE, "created_by": FK, "created_at": TS,
        },
        "children": {"items": "purchase_order_items"},
        "unique": ["po_no"],
        "foreign_keys": {"purchase_request_id": "purchase_requests",
                         "supplier_id": "suppliers", "created_by": "users"},
    },
    "purchase_order_items": {
        "columns": {
            "id": ID, "purchase_order_id": FK, "line_no": "INT NULL",
            "pr_item_id": "INT NULL", "material_id": FK, "description": STR,
            "brand_model": STR, "qty": NUM, "unit": SHORT,
            "unit_price": UNIT_MONEY, "amount": MONEY, "requested_delivery": DATE,
            "vat": SHORT, "remarks": TEXT,
        },
        "foreign_keys": {"purchase_order_id": "purchase_orders",
                         "material_id": "raw_materials"},
    },
    # Payments to suppliers; with the issued POs they make up each
    # supplier's ledger (purchasing_service.ledger_entries).
    "supplier_payments": {
        "columns": {
            "id": ID, "supplier_id": FK, "supplier_name": STR, "po_id": FK,
            "amount": MONEY, "paid_on": DATE, "kind": SHORT, "method": SHORT,
            "reference": STR, "notes": TEXT, "recorded_by": FK,
            "recorded_by_name": STR, "created_at": TS,
            "proof": STR,               # picture of the receipt (uploads.py)
            "account_id": FK,           # the cash / bank account it came from
            "account_name": STR,
        },
        # More files: official receipt, invoice, deposit slip, check copy …
        "children": {"attachments": "supplier_payment_attachments"},
        "foreign_keys": {"supplier_id": "suppliers", "po_id": "purchase_orders",
                         "recorded_by": "users", "account_id": "money_accounts"},
    },
    "supplier_payment_attachments": {
        "columns": {
            "id": ID, "supplier_payment_id": FK, "n": "INT NULL",
            "kind": SHORT,              # "image" / "pdf"
            "name": STR, "label": STR, "file": STR,
            "added_by_name": STR, "added_at": TS,
        },
        "foreign_keys": {"supplier_payment_id": "supplier_payments"},
    },
    # Finance's cash, bank and e-wallet accounts — added by Finance, not fixed
    # (finance_service.py).  Balance = opening balance + money in − money out,
    # where supplier payments are money out of the account they came from.
    "money_accounts": {
        "columns": {
            "id": ID, "name": STR, "kind": SHORT, "bank": STR,
            "account_no": SHORT, "opening_balance": MONEY, "opening_date": DATE,
            "notes": TEXT, "active": BOOL, "created_by": FK, "created_at": TS,
        },
        "foreign_keys": {"created_by": "users"},
    },
    # Deposits, withdrawals and transfers between accounts (a transfer is a
    # money-out and a money-in sharing one transfer_ref).
    "money_entries": {
        "columns": {
            "id": ID, "account_id": FK, "entry_date": DATE, "direction": SHORT,
            "kind": SHORT, "amount": MONEY, "reference": STR, "notes": TEXT,
            "transfer_ref": SHORT, "recorded_by": FK, "recorded_by_name": STR,
            "created_at": TS,
        },
        "foreign_keys": {"account_id": "money_accounts", "recorded_by": "users"},
    },

    # --- Ledgers & system ---------------------------------------------------
    "inventory_transactions": {
        "columns": {
            "id": ID, "item_type": SHORT, "item_id": FK, "change_qty": NUM,
            "txn_type": SHORT, "reference_id": STR, "user_id": FK,
            "timestamp": TS,
        },
        "foreign_keys": {"user_id": "users"},
    },
    "inventory_adjustments": {
        "columns": {
            "id": ID, "item_type": SHORT, "item_id": FK, "old_qty": NUM,
            "new_qty": NUM, "delta": NUM, "reason": TEXT, "user_id": FK,
            "timestamp": TS,
        },
        "foreign_keys": {"user_id": "users"},
    },
    "damage_records": {
        "columns": {
            "id": ID, "source": SHORT, "reference": STR, "item_type": SHORT,
            "item_id": FK, "item_name": STR, "qty": NUM, "unit": SHORT,
            "stage": SHORT, "reason": TEXT, "recorded_by": FK,
            "recorded_at": TS,
        },
        "foreign_keys": {"recorded_by": "users"},
    },
    "notifications": {
        "columns": {
            "id": ID, "user_id": FK, "message": TEXT, "link": STR,
            "is_read": BOOL, "created_at": TS,
        },
        "foreign_keys": {"user_id": "users"},
    },
    "ai_forecasts": {
        "columns": {
            "id": ID, "product_id": FK, "product_name": STR,
            "generated_at": TS, "horizon_weeks": "INT NULL", "model": SHORT,
            "forecast": TEXT, "future_labels": TEXT,
        },
        "foreign_keys": {"product_id": "products"},
        "json_fields": ["forecast", "future_labels"],
    },
    "ai_recommendations": {
        "columns": {
            "id": ID, "type": SHORT, "subject": STR, "message": TEXT,
            "severity": SHORT, "generated_at": TS, "acted_on": BOOL,
        },
    },
}

# Collections stored as their own JSON file (child tables are embedded).
_CHILD_TABLES = {child for spec in SCHEMA.values()
                 for child in spec.get("children", {}).values()}
COLLECTIONS = [name for name in SCHEMA if name not in _CHILD_TABLES]

_lock = threading.RLock()


def atomic(fn):
    """For a function that checks something and then writes: nobody else
    writes in between, so the same form sent twice is only saved once."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with _lock:
            return fn(*args, **kwargs)
    return run


def _path(name):
    return os.path.join(DATA_DIR, name + ".json")


class DataError(RuntimeError):
    """A data file is there but can't be read.  Never answered with "no
    records": the next save would then write an empty file over it."""


def _ensure_dir():
    if not os.path.isdir(DATA_DIR):
        os.makedirs(DATA_DIR, exist_ok=True)


def read(name):
    """Return the list of records for a collection (empty list if there is no
    such file yet).  Raises DataError when the file can't be read."""
    with _lock:
        _ensure_dir()
        path = _path(name)
        # An indexer, antivirus or backup can hold a file for a moment.
        for attempt in range(20):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                break
            except FileNotFoundError:
                return []
            except ValueError as exc:
                raise DataError("The data file %s is damaged and can't be read (%s). Nothing was changed. "
                                "Put back a copy of it from a backup." % (path, exc))
            except OSError as exc:
                if attempt == 19:
                    raise DataError("The data file %s can't be opened (%s). Nothing was changed. Close any "
                                    "program that has it open and try again." % (path, exc))
                time.sleep(0.05)
        if not isinstance(data, list):
            raise DataError("The data file %s doesn't hold a list of records. Nothing was changed. "
                            "Put back a copy of it from a backup." % path)
        return data


# --- One program per data folder -----------------------------------------------
# Two of them would each save over what the other wrote.
_LOCK_FILE = "in-use.lock"
_claimed = []                   # kept open for as long as the program runs


def claim_data_folder():
    """Take the data folder for this process.  False when another copy of the
    system already runs on it.  The system frees it when the process ends."""
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        return True             # the reloader's child: its parent has claimed it
    _ensure_dir()
    handle = open(os.path.join(DATA_DIR, _LOCK_FILE), "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            # Far past the end, so the file itself can still be copied.
            handle.seek(1 << 20)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _claimed.append(handle)
    return True


def write(name, records):
    """Atomically persist a list of records for a collection."""
    with _lock:
        _ensure_dir()
        path = _path(name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        # os.replace can transiently fail on Windows if an indexer / antivirus
        # holds a brief lock on the target; retry a few times before giving up.
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)


def next_id(name):
    """Return max existing id + 1, or 1 if empty."""
    with _lock:
        records = read(name)
        ids = [int(r.get("id", 0)) for r in records if r.get("id") is not None]
        return (max(ids) + 1) if ids else 1


def get(name, id):
    """Return the record whose id matches int(id), else None."""
    with _lock:
        try:
            target = int(id)
        except (TypeError, ValueError):
            return None
        for r in read(name):
            if int(r.get("id", 0)) == target:
                return r
        return None


def insert(name, obj):
    """Assign a new id, append, persist, and return the same object (mutated)."""
    with _lock:
        records = read(name)
        obj["id"] = next_id(name)
        records.append(obj)
        write(name, records)
        return obj


def insert_many(name, objs):
    """Assign sequential ids to all objs and persist them in a single write."""
    if not objs:
        return objs
    with _lock:
        records = read(name)
        ids = [int(r.get("id", 0)) for r in records if r.get("id") is not None]
        start = (max(ids) + 1) if ids else 1
        for i, obj in enumerate(objs):
            obj["id"] = start + i
            records.append(obj)
        write(name, records)
        return objs


def update(name, id, changes):
    """Merge changes into the matching record, persist, and return it (or None)."""
    with _lock:
        try:
            target = int(id)
        except (TypeError, ValueError):
            return None
        records = read(name)
        updated = None
        for r in records:
            if int(r.get("id", 0)) == target:
                r.update(changes)
                updated = r
                break
        if updated is not None:
            write(name, records)
        return updated


def delete(name, id):
    """Remove the record with the given id. Return True if one was removed."""
    with _lock:
        try:
            target = int(id)
        except (TypeError, ValueError):
            return False
        records = read(name)
        kept = [r for r in records if int(r.get("id", 0)) != target]
        if len(kept) != len(records):
            write(name, kept)
            return True
        return False


def query(collection, **filters):
    """Return records matching all given field==value filters (exact match)."""
    with _lock:
        results = []
        for r in read(collection):
            if all(r.get(k) == v for k, v in filters.items()):
                results.append(r)
        return results
