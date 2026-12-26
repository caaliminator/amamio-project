"""Settings an admin can change, kept in the ``settings`` collection.

One row per setting: ``key``, ``value``, who changed it and when.  A setting
nobody has changed is not stored: :func:`get` answers with its default.

To add one: put it in DEFAULTS and, if a page can change it, a cleaner in
CLEANERS (form text -> (value, error)).
"""
from datetime import datetime, timezone

import db

# Honey is measured in litres in the recipes and kept in kilos in stock.
HONEY_KG_PER_LITER = "honey_kg_per_liter"
# What Production's time costs when a batch gives no rate of its own, and what
# each marketplace keeps of a sale, in % (blank until an admin enters it).
LABOR_BASIS = "labor_basis"
LABOR_RATE = "labor_rate"
MARKETPLACE_FEES = "marketplace_fees"
LABOR_BASES = [
    ("hour", "Per hour", "per person per hour"),
    ("day", "Per day", "per person per day"),
    ("batch", "Per batch", "for the whole batch, however many people"),
]
FEE_CHANNELS = ["Shopee", "TikTok", "Lazada", "Shopify"]
# How far this data folder has been upgraded, and what the upgrade left alone
# (upgrades.py).
DATA_VERSION = "data_version"
UPGRADE_LOG = "upgrade_log"
UPGRADE_BACKUP = "upgrade_backup"       # the copy made before the upgrade
# The shipped sales templates this folder got, so one removed stays removed.
SALES_TEMPLATES = "sales_templates"

DEFAULTS = {
    HONEY_KG_PER_LITER: 1.4,
    LABOR_BASIS: "day",
    LABOR_RATE: None,
    MARKETPLACE_FEES: {},
    DATA_VERSION: 0,
    UPGRADE_LOG: [],
    UPGRADE_BACKUP: "",
    SALES_TEMPLATES: [],
}


def _clean_honey_density(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    # Water is 1.0 and the densest honey about 1.5: anything else is a typo
    # that would put every honey recipe out.
    if not 1.0 <= number <= 1.6:
        return None, "One liter of honey weighs between 1 and 1.6 kg."
    return round(number, 4), None


def _clean_labor_basis(value):
    if value not in [key for key, _, _ in LABOR_BASES]:
        return None, "Choose how labor is paid: per hour, per day or per batch."
    return value, None


def _number(value):
    """A typed number, None when blank; raises ValueError otherwise."""
    text = str(value if value is not None else "").replace(",", "").strip()
    if not text:
        return None
    number = float(text)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError
    return number


def _clean_labor_rate(value):
    """Blank = no standard rate: labor is then shown as not entered."""
    try:
        number = _number(value)
    except ValueError:
        number = -1.0
    if number is not None and not 0 <= number < 1e6:
        return None, "The labor rate must be an amount in pesos, or blank."
    return None if number is None else round(number, 2), None


def _clean_fees(value):
    """{channel: typed %} -> {channel: %}, leaving out the blank ones: a fee
    nobody entered is never guessed."""
    fees = {}
    for channel in FEE_CHANNELS:
        try:
            number = _number((value or {}).get(channel))
        except ValueError:
            number = -1.0
        if number is None:
            continue
        if not 0 <= number < 100:
            return None, "The %s fee must be a percentage from 0 to below 100, or blank." % channel
        fees[channel] = round(number, 3)
    return fees, None


CLEANERS = {HONEY_KG_PER_LITER: _clean_honey_density, LABOR_BASIS: _clean_labor_basis,
            LABOR_RATE: _clean_labor_rate, MARKETPLACE_FEES: _clean_fees}


def _row(key):
    return next((r for r in db.read("settings") if r.get("key") == key), None)


def get(key):
    """The saved value, else the default (None for an unknown key)."""
    row = _row(key)
    if row is None or row.get("value") is None:
        return DEFAULTS.get(key)
    return row["value"]


def put(key, value, user_id=None):
    """Store a value as it is (for code; a form goes through :func:`save`)."""
    changes = {"value": value, "updated_by": user_id,
               "updated_at": datetime.now(timezone.utc).isoformat()}
    with db._lock:
        row = _row(key)
        if row:
            return db.update("settings", row["id"], changes)
        return db.insert("settings", dict(changes, key=key))


def save(key, value, user_id=None):
    """Check what was typed, then store it.  Returns (value, error)."""
    cleaner = CLEANERS.get(key)
    if not cleaner:
        return None, "Unknown setting."
    value, err = cleaner(value)
    if err:
        return None, err
    if key == HONEY_KG_PER_LITER:
        # Finished batches keep the litre weight they were costed with, also
        # those from before it was written on them.
        was = honey_kg_per_liter()
        for rec in db.read("batch_records"):
            if rec.get("costed_at") and not rec.get("honey_kg_per_liter"):
                db.update("batch_records", rec["id"], {"honey_kg_per_liter": was})
    put(key, value, user_id)
    return value, None


def honey_kg_per_liter():
    """Kilos in one litre of honey (1.4 until an admin changes it)."""
    value, err = _clean_honey_density(get(HONEY_KG_PER_LITER))
    return DEFAULTS[HONEY_KG_PER_LITER] if err else value
