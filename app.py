"""Application factory for the Amamio Farm Products Sales & Inventory
Management System.

Run with:  python run.py   (or  python app.py)  then open http://localhost:5000
"""
import os
import secrets
import sys
from datetime import date, timedelta
from urllib.parse import urlsplit

from flask import Flask, abort, g, jsonify, render_template, request
from markupsafe import escape
from werkzeug.exceptions import HTTPException

import db
import icons
import next_step
import page_notes
import platform_service
import profiles
import security
import services
import upgrades
from seed import seed_if_empty
from security import current_user

def secret_key():
    """What signs the sessions: AMAMIO_SECRET_KEY, else a random key made once
    and kept in the data folder (git-ignored).  Anyone who knows it can sign
    in as anybody, so there is none in the code."""
    key = (os.environ.get("AMAMIO_SECRET_KEY") or "").strip()
    if key:
        return key
    path = os.path.join(db.DATA_DIR, "secret.key")
    try:
        with open(path, "x", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path, "r", encoding="ascii") as f:
        key = f.read().strip()
    if len(key) < 32:
        raise RuntimeError("%s is not a usable key. Delete it: a new one is made at the next start." % path)
    return key


class OneSaveAtATime(Flask):
    """Every request that can change something runs by itself: two people (or
    two clicks) never both check a figure and then both change it."""

    def full_dispatch_request(self):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return super().full_dispatch_request()
        try:                    # receive a slow upload before anyone waits for it
            request.get_data(parse_form_data=True)
        except HTTPException:
            pass
        with db._lock:
            return super().full_dispatch_request()


def _error_page(title, text, code):
    """A page with the menu, so nobody is stuck; plain when even that fails."""
    if request.is_json or request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"message": text}), code
    try:
        return render_template("error.html", title=title, text=text), code
    except Exception:
        return "<!doctype html><title>%s</title><h1>%s</h1><p>%s</p><p><a href='/'>Home</a></p>" % (
            escape(title), escape(title), escape(text)), code


_ERRORS = {
    400: ("That did not work", "The page sent something the system can't read. Go back and try again."),
    403: ("This page is not for your role", "Your account can't open this page. If you need it, ask an Admin."),
    404: ("Page not found", "There is nothing at this address. The record may have another number."),
    405: ("That did not work", "This address can't be opened like this. Go back and use the button on the page."),
    413: ("The file is too large", "Choose a smaller file and try again."),
    500: ("Something went wrong", "The system ran into an error and may not have saved this. Check the record "
                                  "before you enter it again, and tell an Admin if it keeps happening."),
}


def _handle_errors(app):
    def show(error):
        return _error_page(*_ERRORS[error.code], error.code)
    for code in _ERRORS:
        app.register_error_handler(code, show)

    @app.errorhandler(db.DataError)
    def unreadable(error):
        app.logger.error("%s", error)
        return ("<!doctype html><meta charset='utf-8'><title>Data file problem</title>"
                "<body style='font-family:sans-serif;max-width:640px;margin:60px auto;padding:0 20px'>"
                "<h1>A data file can't be read</h1><p>%s</p><p><a href='/'>Try again</a></p>" % escape(error)), 500


def _same_site_only(app):
    """Another web site must not be able to send a form in a user's name."""
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    @app.before_request
    def refuse_other_sites():
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        came_from = request.headers.get("Origin") or request.headers.get("Referer")
        if came_from and urlsplit(came_from).netloc.lower() != request.host.lower():
            abort(403)


def create_app():
    app = OneSaveAtATime(__name__)
    # "Remember me" keeps the session for this long; otherwise it ends with
    # the browser.
    app.permanent_session_lifetime = timedelta(days=30)

    os.makedirs(db.DATA_DIR, exist_ok=True)
    app.secret_key = secret_key()
    _same_site_only(app)
    _handle_errors(app)
    seed_if_empty()
    # A data folder made by an earlier version is brought up to date once
    # (after a backup copy of it).
    upgrades.run()
    # Boxes held or rejected before the SOP's hold / rejection reports existed
    # get theirs now.
    services.backfill_ncrs()
    # Stock that left unnamed before this was kept: fix which batches it came off.
    services.settle_batches()
    # Shipped import templates are installed separately from the demo seed so
    # they also appear on a system that already holds real data.
    platform_service.seed_builtin_templates()
    platform_service.refresh_saved_lines()

    # --- Register all blueprints ------------------------------------------
    from auth import auth_bp
    from catalog import catalog_bp
    from inventory import inventory_bp
    from requests_bp import requests_bp
    from approvals import approvals_bp
    from qr_bp import qr_bp
    from production import production_bp
    from sales import sales_bp
    from notifications import notifications_bp
    from analytics_bp import analytics_bp
    from suppliers import suppliers_bp
    from customers import customers_bp
    from orders import orders_bp
    from deliveries import deliveries_bp
    from reports import reports_bp
    from chatbot import chatbot_bp
    from receiving import receiving_bp
    from honey import honey_bp
    from packing import packing_bp
    from packing_requests import packing_requests_bp
    from packing_teams import packing_teams_bp
    from packing_monitor import packing_monitor_bp
    from platforms import platforms_bp
    from assets import assets_bp
    from migration import migration_bp
    from supplies import supplies_bp
    from product_moves import product_moves_bp
    from facility import facility_bp
    from employees import employees_bp
    from additions import additions_bp
    from costing import costing_bp
    from expenses import expenses_bp
    from material_prices import material_prices_bp
    from purchasing import purchasing_bp
    from ledger import ledger_bp
    from finance import finance_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(catalog_bp, url_prefix="/catalog")
    app.register_blueprint(inventory_bp, url_prefix="/inventory")
    app.register_blueprint(requests_bp, url_prefix="/requests")
    app.register_blueprint(approvals_bp, url_prefix="/approvals")
    app.register_blueprint(purchasing_bp, url_prefix="/purchasing")
    app.register_blueprint(ledger_bp, url_prefix="/ledger")
    app.register_blueprint(finance_bp, url_prefix="/finance")
    app.register_blueprint(qr_bp, url_prefix="/qr")
    app.register_blueprint(production_bp, url_prefix="/production")
    app.register_blueprint(sales_bp, url_prefix="/sales")
    app.register_blueprint(notifications_bp, url_prefix="/notifications")
    app.register_blueprint(analytics_bp, url_prefix="/analytics")
    app.register_blueprint(suppliers_bp, url_prefix="/suppliers")
    app.register_blueprint(customers_bp, url_prefix="/customers")
    app.register_blueprint(orders_bp, url_prefix="/orders")
    app.register_blueprint(deliveries_bp, url_prefix="/deliveries")
    app.register_blueprint(reports_bp, url_prefix="/reports")
    app.register_blueprint(chatbot_bp, url_prefix="/chatbot")
    app.register_blueprint(receiving_bp, url_prefix="/receiving")
    app.register_blueprint(honey_bp, url_prefix="/honey")
    app.register_blueprint(packing_bp, url_prefix="/packing")
    app.register_blueprint(packing_requests_bp, url_prefix="/packing-requests")
    app.register_blueprint(packing_teams_bp, url_prefix="/packing-teams")
    app.register_blueprint(packing_monitor_bp, url_prefix="/packing-monitor")
    app.register_blueprint(platforms_bp, url_prefix="/platforms")
    app.register_blueprint(assets_bp, url_prefix="/assets")
    app.register_blueprint(migration_bp, url_prefix="/migration")
    app.register_blueprint(supplies_bp, url_prefix="/supplies")
    app.register_blueprint(product_moves_bp, url_prefix="/products-in-out")
    app.register_blueprint(facility_bp, url_prefix="/facility")
    app.register_blueprint(employees_bp, url_prefix="/employees")
    app.register_blueprint(additions_bp, url_prefix="/additions")
    app.register_blueprint(costing_bp, url_prefix="/costing")
    app.register_blueprint(expenses_bp, url_prefix="/expenses")
    app.register_blueprint(material_prices_bp, url_prefix="/material-prices")

    app.jinja_env.globals["icon"] = icons.icon
    # Printed forms: the e-signature and position of whoever signed.
    app.jinja_env.globals["signature_url"] = profiles.signature_url
    app.jinja_env.globals["position_of"] = profiles.position_of
    # Text fields: "Name (Position)"; the routes store the bare name.
    app.jinja_env.globals["with_position"] = profiles.with_position
    app.jinja_env.filters["qty"] = services.fmt_qty
    app.jinja_env.filters["peso"] = services.fmt_peso
    app.jinja_env.filters["centavos"] = services.centavos
    app.jinja_env.filters["unitprice"] = services.fmt_price
    # Moments are stored in UTC: a page shows the local day / time of one.
    app.jinja_env.filters["localday"] = services.local_day
    app.jinja_env.filters["localtime"] = services.fmt_dt
    app.jinja_env.filters["longdate"] = services.fmt_date
    app.jinja_env.filters["mdy"] = services.fmt_mdy

    # --- Global template context ------------------------------------------
    def _nav_active(user):
        """The one sidebar entry to highlight for this request.

        A view may name it via ``g.nav_endpoint``; otherwise an exact endpoint
        match wins, then the first entry from the same blueprint."""
        chosen = getattr(g, "nav_endpoint", None)
        if chosen:
            return chosen
        endpoints = [it[3] for _, items in security.nav_for(user)
                     for it in items]
        if request.endpoint in endpoints:
            return request.endpoint
        for endpoint in endpoints:
            if (request.blueprint and request.blueprint != "auth"
                    and endpoint.split(".")[0] == request.blueprint):
                return endpoint
        return None

    @app.context_processor
    def inject_globals():
        user = current_user()
        from auth import theme_of
        return {
            "theme_pref": theme_of(user),     # light when signed out / not chosen
            # "About this page" note (page_notes.py), unless the user hid them.
            "show_notes": bool(user) and not user.get("hide_notes"),
            "page_note": page_notes.for_endpoint(request.endpoint) if user else None,
            # "What's next"; a record's page passes its own (next_step.py).
            "page_next": next_step.for_page(request.endpoint, user),
            "nav_active": _nav_active(user) if user else None,
            "current_user": user,
            "nav_unread": services.unread_count(user["id"]) if user else 0,
            "can": (lambda module: security.can(user, module)),
            "nav_sections": security.nav_for(user),
            "nav_subtitle": security.nav_subtitle(user),
            "role_labels": security.ROLE_LABELS,
            "is_admin": security.is_admin(user),
            "is_super_admin": security.is_super_admin(user),
            "brand": {"name": "Amamio", "tagline": "Farm Products",
                      "system": "Sales & Inventory"},
            # e.g. "Wed, 14 Oct 2026" — shown in the top bar.
            "today_label": date.today().strftime("%a, %d %b %Y"),
        }

    return app


def claim_or_stop():
    """For the launchers: one copy of the system per data folder."""
    if not db.claim_data_folder():
        sys.exit("Amamio is already running on this data folder (%s).\n"
                 "Use the window that is open, or close it first." % db.DATA_DIR)


if __name__ == "__main__":
    claim_or_stop()

# Module-level WSGI application for production servers (gunicorn app:app, with
# ONE worker process: the data files belong to one program at a time).
app = create_app()


if __name__ == "__main__":
    app.run(debug=True, port=5000)
