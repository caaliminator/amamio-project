"""Module 5 — sales-platform uploads and sales analytics.

The client sells on several platforms (Shopee, TikTok Shop, Lazada, Shopify,
plus VIP and walk-in), each with its own export layout.  Rather than
hard-coding a parser per platform, the system keeps a **generic template**: a
saved mapping from the canonical fields below to whatever the platform calls
its columns.  Uploading a new export and confirming the preview is all an
operator has to do; adding a brand new marketplace is a mapping, not a code
change.  Excel (.xlsx) and CSV files are both accepted.

Canonical fields -> ``platform_sales`` rows, which every report reads from.
Re-uploading a newer export of the same orders updates their status and
amounts instead of counting them twice.
"""
import datetime
import json
import os
import re

import db
import services
import settings_service
import xlsx

# Where uploaded exports are kept: the ``sales-platform`` folder inside the
# project (override with AMAMIO_SALES_DIR, e.g. a shared network folder).
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.abspath(os.environ.get(
    "AMAMIO_SALES_DIR", os.path.join(BASE_DIR, "sales-platform")))
ALLOWED_EXT = (".xlsx", ".xlsm", ".csv")

PLATFORMS = ["Shopee", "TikTok", "Lazada", "Shopify", "VIP", "Walk-in", "Other"]

# One colour per platform, fixed — a platform keeps its colour on every chart
# whatever the filter.  The values are CSS variables so the light and dark
# themes each use steps validated for colour-blind separation on their own
# card surface (see --plat-* in static/css/style.css).
PLATFORM_COLORS = {
    "Shopee": "var(--plat-shopee)", "TikTok": "var(--plat-tiktok)",
    "Lazada": "var(--plat-lazada)", "Shopify": "var(--plat-shopify)",
    "VIP": "var(--plat-vip)", "Walk-in": "var(--plat-walk-in)",
    "Other": "var(--plat-other)",
}

# How each export describes an order's state, folded into five groups.
# Only Completed and In progress count as sales.
STATUS_GROUPS = ["Completed", "In progress", "Cancelled", "Returned",
                 "Adjustment"]
COUNTED_GROUPS = ("Completed", "In progress")
_STATUS_RULES = [
    ("Adjustment", ("withholding", "adjustment", "fee", "tax", "deduction",
                    "subsidy", "reimbursement")),
    ("Returned", ("return", "refund", "shipped back", "lost", "scrapped",
                  "damaged", "chargeback")),
    ("Cancelled", ("cancel", "unpaid", "failed", "void", "expired")),
    ("In progress", ("unfulfilled",)),          # it contains "fulfilled"
    ("Completed", ("complete", "delivered", "settled", "paid", "fulfilled",
                   "order")),
    ("In progress", ("to ship", "shipped", "shipping", "ready", "pending",
                     "processing", "packed", "in transit", "to receive",
                     "to confirm", "confirmed", "authorized", "on hold")),
]


# "Order received, but buyer can still place a Return/Refund request until ...":
# what can still come has not happened, so it says nothing about the order.
_NOT_YET_RE = re.compile(r"\b(?:can|may) still\b.*", re.S)


def _known_group(order_status):
    text = (order_status or "").strip().lower().replace("_", " ")
    text = _NOT_YET_RE.sub("", text)
    return next((group for group, words in _STATUS_RULES
                 if any(w in text for w in words)), None)


def status_group(order_status):
    return _known_group(order_status) or "In progress"


# (key, label, required, kind)  — kind drives parsing: text / number / money / date
CANONICAL_FIELDS = [
    ("order_ref",     "Order reference",   True,  "text"),
    ("order_date",    "Order date",        False, "date"),
    ("sku",           "Seller SKU",        False, "text"),
    ("product_name",  "Product name",      False, "text"),
    ("variation",     "Variation",         False, "text"),
    ("qty",           "Quantity",          False, "number"),
    ("unit_price",    "Unit price",        False, "money"),
    ("gross_amount",  "Gross amount",      False, "money"),
    ("discount",      "Discount",          False, "money"),
    ("shipping_fee",  "Shipping fee",      False, "money"),
    ("net_amount",    "Net / paid amount", False, "money"),
    ("order_status",  "Order status",      False, "text"),
    ("buyer_name",    "Buyer",             False, "text"),
    ("region",        "Region / province", False, "text"),
]
FIELD_KEYS = [f[0] for f in CANONICAL_FIELDS]
FIELD_LABELS = {f[0]: f[1] for f in CANONICAL_FIELDS}
FIELD_KINDS = {f[0]: f[3] for f in CANONICAL_FIELDS}

# Built-in templates matching the exports the client supplied (plus Shopify's
# standard order export).  Seeded once and editable in the UI.
BUILTIN_TEMPLATES = [
    {
        "platform": "Shopee",
        "name": "Shopee — Orders export",
        "sheet_index": 0,
        "header_row": 0,
        "notes": "Shopee Seller Centre > Orders > Export. One row per product "
                 "line; orders with several products repeat the Order ID. "
                 "'Grand Total' is per ORDER (repeated on every line), so the "
                 "line's 'Product Subtotal' is used as its sale amount.",
        "mapping": {
            "order_ref": "Order ID",
            "order_date": "Order Creation Date",
            "sku": "SKU Reference No.",
            "product_name": "Product Name",
            "variation": "Variation Name",
            "qty": "Quantity",
            "unit_price": "Deal Price",
            "gross_amount": "Product Subtotal",
            "discount": "Total Discount(PHP)",
            "shipping_fee": "Buyer Paid Shipping Fee",
            "net_amount": "Product Subtotal",
            "order_status": "Order Status",
            "buyer_name": "Username (Buyer)",
            "region": "Province",
        },
    },
    {
        "platform": "Lazada",
        "name": "Lazada — Orders export",
        "sheet_index": 0,
        "header_row": 0,
        "notes": "Lazada Seller Center > Orders > Export. One row per order "
                 "item; paidPrice already includes the shipping fee.",
        "mapping": {
            "order_ref": "orderNumber",
            "order_date": "createTime",
            "sku": "sellerSku",
            "product_name": "itemName",
            "variation": "variation",
            "qty": "",
            "unit_price": "unitPrice",
            "gross_amount": "unitPrice",
            "discount": "sellerDiscountTotal",
            "shipping_fee": "shippingFee",
            "net_amount": "paidPrice",
            "order_status": "status",
            "buyer_name": "customerName",
            "region": "shippingCity",
        },
    },
    {
        "platform": "TikTok",
        "name": "TikTok Shop — Order details (settlement)",
        "sheet_index": 0,
        "header_row": 0,
        "notes": "TikTok Shop > Finance > Settlements > Order details. This "
                 "export is settlement-level: revenue per order but no SKU or "
                 "quantity, so quantity defaults to 1 per order. Tax and fee "
                 "lines count as adjustments, not sales.",
        "mapping": {
            "order_ref": "Order/Adjustment ID",
            "order_date": "Order created time",
            "sku": "",
            "product_name": "",
            "variation": "",
            "qty": "",
            "unit_price": "",
            "gross_amount": "Total Revenue",
            "discount": "Seller discounts",
            "shipping_fee": "Customer shipping fee",
            "net_amount": "Total settlement amount",
            "order_status": "Transaction type",
            "buyer_name": "",
            "region": "",
        },
    },
    {
        "platform": "Shopify",
        "name": "Shopify — Orders export (CSV)",
        "sheet_index": 0,
        "header_row": 0,
        "notes": "Shopify admin > Orders > Export > CSV. One row per line "
                 "item; order totals appear on the first line only, so the "
                 "net is worked out per line from price, quantity and "
                 "discount.",
        "mapping": {
            "order_ref": "Name",
            "order_date": "Created at",
            "sku": "Lineitem sku",
            "product_name": "Lineitem name",
            "variation": "",
            "qty": "Lineitem quantity",
            "unit_price": "Lineitem price",
            "gross_amount": "",
            "discount": "Lineitem discount",
            "shipping_fee": "",
            "net_amount": "",
            "order_status": "Financial Status",
            "buyer_name": "Billing Name",
            "region": "Shipping Province",
        },
    },
    {
        "platform": "Other",
        "name": "Generic — blank template",
        "sheet_index": 0,
        "header_row": 0,
        "notes": "Start here for a new marketplace: upload the file, then pick "
                 "which of its columns feeds each field below.",
        "mapping": {key: "" for key in FIELD_KEYS},
    },
]


# --- Template storage ------------------------------------------------------
def _decode_mapping(template):
    raw = template.get("mapping_json") or "{}"
    try:
        mapping = json.loads(raw)
    except (ValueError, TypeError):
        mapping = {}
    return {key: (mapping.get(key) or "") for key in FIELD_KEYS}


def template_view(template):
    """A template dict with its mapping decoded, ready for templates/UI."""
    view = dict(template)
    view["mapping"] = _decode_mapping(template)
    view["mapped_count"] = sum(1 for v in view["mapping"].values() if v)
    return view


def all_templates(platform=None, active_only=False):
    rows = db.read("platform_templates")
    if platform:
        rows = [t for t in rows if t.get("platform") == platform]
    if active_only:
        rows = [t for t in rows if t.get("active", True)]
    rows.sort(key=lambda t: (t.get("platform") or "", t.get("name") or ""))
    return [template_view(t) for t in rows]


def get_template(template_id):
    template = db.get("platform_templates", template_id)
    return template_view(template) if template else None


def save_template(name, platform, mapping, sheet_index=0, header_row=0,
                  notes="", template_id=None, active=True):
    if not (name or "").strip():
        return None, "Give the template a name."
    if platform not in PLATFORMS:
        return None, "Choose a platform."
    clean = {key: (mapping.get(key) or "").strip() for key in FIELD_KEYS}
    if not clean.get("order_ref"):
        return None, "Map the order reference column — it identifies each sale."
    try:
        sheet_index, header_row = int(sheet_index or 0), int(header_row or 0)
    except (TypeError, ValueError):
        sheet_index = -1
    if not (0 <= sheet_index <= 999 and 0 <= header_row <= 999):
        return None, "The sheet number and the header row must be whole numbers, 0 or more."
    payload = {
        "platform": platform,
        "name": name.strip(),
        "sheet_index": sheet_index,
        "header_row": header_row,
        "date_format": "auto",
        "active": bool(active),
        "mapping_json": json.dumps(clean, ensure_ascii=False),
        "notes": (notes or "").strip(),
        "updated_at": services.now_iso(),
    }
    if template_id:
        existing = db.get("platform_templates", template_id)
        if not existing:
            return None, "Template not found."
        return template_view(db.update("platform_templates", template_id,
                                       payload)), None
    payload["created_at"] = services.now_iso()
    return template_view(db.insert("platform_templates", payload)), None


# Mappings shipped by earlier versions that turned out to be wrong:
# (platform, template name, field, wrong column, right column).
_TEMPLATE_FIXES = [
    ("Shopee", "Shopee — Orders export", "net_amount", "Grand Total",
     "Product Subtotal"),
]


def seed_builtin_templates():
    """Install the shipped templates once, keeping any operator edits: one
    that was renamed or removed since does not come back at the next start."""
    for platform, name, field, wrong, right in _TEMPLATE_FIXES:
        for t in db.query("platform_templates", platform=platform, name=name):
            mapping = _decode_mapping(t)
            if mapping.get(field) == wrong:
                mapping[field] = right
                db.update("platform_templates", t["id"], {
                    "mapping_json": json.dumps(mapping, ensure_ascii=False),
                    "updated_at": services.now_iso()})
    existing = {(t.get("platform"), t.get("name"))
                for t in db.read("platform_templates")}
    installed = list(settings_service.get(settings_service.SALES_TEMPLATES) or [])
    todo = [s for s in BUILTIN_TEMPLATES if s["name"] not in installed]
    if todo:
        settings_service.put(settings_service.SALES_TEMPLATES,
                             installed + [s["name"] for s in todo])
    for spec in todo:
        if (spec["platform"], spec["name"]) in existing:
            continue
        db.insert("platform_templates", {
            "platform": spec["platform"],
            "name": spec["name"],
            "sheet_index": spec["sheet_index"],
            "header_row": spec["header_row"],
            "date_format": "auto",
            "active": True,
            "mapping_json": json.dumps(
                {key: spec["mapping"].get(key, "") for key in FIELD_KEYS},
                ensure_ascii=False),
            "notes": spec["notes"],
            "created_at": services.now_iso(),
            "updated_at": services.now_iso(),
        })


def refresh_saved_lines():
    """At every start: lines saved by an earlier version get the status group
    of today's rules, and the total row of a file is no order."""
    with db._lock:
        rows, kept, changed = db.read("platform_sales"), [], False
        for row in rows:
            if _is_total(row.get("order_ref"), _day_of(row), row.get("sku") or row.get("product_name")):
                changed = True
                continue
            group = status_group(row.get("order_status"))
            if row.get("status_group") != group:
                row["status_group"], changed = group, True
            kept.append(row)
        if changed:
            db.write("platform_sales", kept)


def match_template(headers, platform=None):
    """The template whose mapped columns best fit a file's headers.

    Returns ``(template, score)`` where score is the share of the template's
    mapped columns present in the file (0..1)."""
    header_set = set(headers or [])
    best, best_score = None, 0.0
    for template in all_templates(active_only=True):
        mapped = [c for c in template["mapping"].values() if c]
        if not mapped:
            continue
        score = sum(1 for c in mapped if c in header_set) / float(len(set(mapped)))
        if platform and template.get("platform") == platform:
            score += 0.001          # prefer the chosen platform on a tie
        if score > best_score:
            best, best_score = template, score
    return best, min(best_score, 1.0)


# --- Value parsing ---------------------------------------------------------
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|\.\d+")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"])}
_ISO_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_SLASH_DATE_RE = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?!\d)")
_DAY_MONTH_RE = re.compile(r"^(\d{1,2})[\s-]+([A-Za-z]{3,})\.?,?[\s-]+(\d{4})(?!\d)")
_MONTH_DAY_RE = re.compile(r"^([A-Za-z]{3,})\.?\s+(\d{1,2}),?\s+(\d{4})(?!\d)")
_SERIAL_RE = re.compile(r"^\d{5}(?:\.\d+)?$")


def read_number(value):
    """'1,234.50 PHP' -> 1234.5; '(699.00)' -> -699.0; a blank -> 0.0; None
    when there is no usable number in it."""
    text = str("" if value is None else value).strip().replace(",", "")
    if not text:
        return 0.0
    minus = text.startswith("(") and text.endswith(")")
    try:
        number = float(text)
    except ValueError:
        match = _NUMBER_RE.search(text)
        if not match or re.match(r"[eE][+-]?\d", text[match.end():]):
            return None
        number = float(match.group(0))
        if minus or "-" in text[:match.start()]:
            number = -number
    if number != number or services.too_large(number) or abs(number) == float("inf"):
        return None
    return number


def parse_number(value):
    """``read_number`` with junk as 0.0."""
    return read_number(value) or 0.0


def _day(year, month, day):
    try:
        return datetime.date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return ""


def parse_date(value, month_first=False):
    """Normalise the many date spellings in platform exports to YYYY-MM-DD;
    "" for one that isn't a real date.  ``month_first``: how the file writes
    10/04/2026 (see ``_month_first``)."""
    text = str(value or "").strip()
    match = _ISO_DATE_RE.match(text)            # '2026-10-10', '2026/10/04 18:58'
    if match:
        return _day(*match.groups())
    match = _SLASH_DATE_RE.match(text)          # '10/04/2026'
    if match:
        first, second, year = match.groups()
        return _day(year, first, second) if month_first else _day(year, second, first)
    match = _DAY_MONTH_RE.match(text)           # '04 Oct 2026 18:58'
    if match:
        return _day(match.group(3), _MONTHS.get(match.group(2)[:3].lower(), 0), match.group(1))
    match = _MONTH_DAY_RE.match(text)           # 'Oct 4, 2026'
    if match:
        return _day(match.group(3), _MONTHS.get(match.group(1)[:3].lower(), 0), match.group(2))
    if _SERIAL_RE.match(text) and 36526 <= float(text) < 73051:     # Excel's own, 2000-2099
        return (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(float(text)))).isoformat()
    return ""


def _month_first(values):
    """How one file writes 10/04/2026 -> (month first?, sure?).  A number over
    12 settles it.  Without one, the reading with fewer dates in the future is
    taken, day first when that says nothing either."""
    pairs = [m.groups() for m in (_SLASH_DATE_RE.match(str(v or "").strip()) for v in values) if m]
    day_first = any(int(a) > 12 for a, _, _ in pairs)
    month_first = any(int(b) > 12 for _, b, _ in pairs)
    if day_first != month_first or not pairs or all(a == b for a, b, _ in pairs):
        return month_first and not day_first, True
    today = services.today_iso()
    late_day = sum(1 for a, b, y in pairs if _day(y, b, a) > today)
    late_month = sum(1 for a, b, y in pairs if _day(y, a, b) > today)
    return late_month < late_day, False


def _coerce(kind, value, month_first=False):
    if kind == "number":
        return parse_number(value)
    if kind == "money":
        return round(parse_number(value), 2)
    if kind == "date":
        return parse_date(value, month_first)
    return str(value or "").strip()


# --- Linking platform listings to the catalog ------------------------------
# Marketplace titles are free text ("Premium Raw Forest Honey - Pure Dark
# Honey - 100ml - Amamio Mini Honey"), so a listing is matched to a catalog
# family by keywords, then to a size by the first quantity in the variation
# or title.  Order matters: the most specific family comes first.
_FAMILY_KEYWORDS = [
    ("Honey Lemon Ginger Concentrate", ("lemon ginger", "hlgc")),
    ("Honey Calamansi Concentrate", ("calamansi concentrate", "honey calamansi")),
    ("Honey Infused Turmeric Ginger", ("turmeric ginger", "hit")),
    ("Honey Infused Ginger", ("infused ginger", "hig")),
    ("Honey Vinegar", ("vinegar",)),
    ("RFH with Comb", ("comb", "honeycomb")),
    ("Pure Tableya", ("tableya", "tablea")),
    ("Cacao Nibs", ("nibs",)),
    ("Cacao Powder", ("cacao powder", "cocoa powder")),
    ("Pure Corn Coffee", ("corn coffee",)),
    ("Robusta Coffee", ("robusta",)),
    ("Moringa Powder", ("moringa", "malunggay")),
    ("Turmeric Powder", ("turmeric powder",)),
    ("Banana Chips", ("banana",)),
    ("Uriel Liniment Oil", ("liniment", "uriel")),
]
# Tried last, after the names of the catalog's own families: nearly every
# title has "honey" in it, if only in the shop's name.
_ANY_HONEY = ("Pure Honey", ("raw forest honey", "pure honey", "rfh", "honey"))
# Before that: a flavoured honey whose words are in another order.
_FLAVOURED_HONEY = [
    ("Honey Calamansi Concentrate", ("calamansi",)),
    ("Honey Lemon Ginger Concentrate", ("lemon", "ginger")),
    ("Honey Infused Turmeric Ginger", ("turmeric", "ginger")),
    ("Honey Infused Ginger", ("ginger",)),
]
_NOT_PURE = ("calamansi", "lemon", "ginger", "turmeric", "infused")


def _has_words(text, words):
    """Whole words only: "hit" is not in "white", nor "comb" in "combo"."""
    return re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(words), text) is not None


def _family_of(text, products):
    for family, words in _FAMILY_KEYWORDS:
        if any(_has_words(text, w) for w in words):
            return family
    names = {p.get("family") for p in products if p.get("family")}
    for family in sorted(names, key=lambda n: (-len(n), n)):
        if _norm(family) and _has_words(text, _norm(family)):
            return family
    # The shop's own name for Pure Honey: a title may add what it goes well with.
    if _has_words(text, "raw forest honey") and not any(_has_words(text, w) for w in ("concentrate", "infused")):
        return _ANY_HONEY[0]
    if _has_words(text, "honey"):
        for family, words in _FLAVOURED_HONEY:
            if all(_has_words(text, w) for w in words):
                return family
    if any(_has_words(text, w) for w in _NOT_PURE):
        return None                             # shown as not matched
    return _ANY_HONEY[0] if any(_has_words(text, w) for w in _ANY_HONEY[1]) else None


_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|l|liter|litre|g|kg)\b", re.I)


def _norm(text):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.& ()]", " ",
                                       (text or "").lower())).strip()


def _size_key(text):
    """'1 jar of 500ml' -> (500, 'ml'); '1 liter' -> (1000, 'ml')."""
    match = _SIZE_RE.search(text or "")
    if not match:
        if re.search(r"\b(1|one)\s*(liter|litre|l)\b", (text or "").lower()):
            return (1000.0, "ml")
        return None
    amount, unit = float(match.group(1)), match.group(2).lower()
    if unit in ("l", "liter", "litre"):
        return (amount * 1000, "ml")
    if unit == "kg":
        return (amount * 1000, "g")
    return (amount, unit)


def _match_product(sku, name, variation="", products=None):
    """Best-effort link to the catalog so platform sales roll up per product.

    An exact SKU wins.  Then the size within the family, then any product of
    the family — each time one that is made now before an archived one (an old
    sale may well be of a size that is no longer made).  A size the family
    doesn't have is left unmatched, not counted as another size."""
    products = products if products is not None else db.read("products")
    sku_l = (sku or "").strip().lower()
    if sku_l:
        for product in products:
            if (product.get("sku") or "").strip().lower() == sku_l:
                return product["id"]
    text = " %s %s %s " % (_norm(name), _norm(variation), _norm(sku))
    family = _family_of(text, products)
    if not family:
        return None
    candidates = sorted((p for p in products if p.get("family") == family),
                        key=lambda p: not services.is_active(p))    # stable
    if not candidates:
        return None
    size = (_size_key(variation) or _size_key(sku) or _size_key(name))
    if size:
        for product in candidates:
            if _size_key(product.get("variant")) == size:
                return product["id"]
        if any(_size_key(p.get("variant")) for p in candidates):
            return None
    return candidates[0]["id"]


# --- Import ----------------------------------------------------------------
def preview_file(path, sheet_index=0, header_row=None, sample=5):
    """Read headers + a few rows so the operator can confirm the mapping."""
    try:
        sheets = xlsx.sheet_names(path)
        rows = xlsx.read_sheet(path, sheet_index, max_rows=60)
    except xlsx.XlsxError as exc:
        return None, str(exc)
    if not rows:
        return None, "That sheet is empty."
    if header_row is None:
        header_row = xlsx.detect_header_row(rows)
    headers, records = xlsx.read_rows(path, sheet_index, header_row,
                                      max_rows=sample + header_row + 1)
    return {
        "sheets": sheets,
        "sheet_index": sheet_index,
        "header_row": header_row,
        "headers": headers,
        "sample": records[:sample],
    }, None


def _has_product_column(template):
    mapping = template.get("mapping") or {}
    return bool(mapping.get("sku") or mapping.get("product_name"))


def _line_key(template, row):
    """What makes a line of an order that line.  Several lines may share a key
    (Lazada writes one row per piece): see ``_paired``."""
    key = [str(row.get(k) or "").strip().lower()
           for k in ("order_ref", "sku", "product_name", "variation")]
    if not _has_product_column(template):
        # A settlement: the sale, its refund and its fees are separate lines
        # with one order number.  A status that only moves on is not.
        kind, group = "", row.get("status_group") or status_group(row.get("order_status"))
        if "type" in ((template.get("mapping") or {}).get("order_status") or "").lower():
            kind = str(row.get("order_status") or "").strip().lower()
        elif group == "Adjustment" or (group == "Returned" and min(
                services._to_float(row.get("gross_amount")), services._to_float(row.get("net_amount"))) < 0):
            kind = group
        key.append(kind)
    return tuple(key)


# One number, one order: these marketplaces never use a number twice.  A
# Shopify store starts at #1001 like every other one, and so may a sheet.
_UNIQUE_NUMBERS = ("Shopee", "TikTok", "Lazada")


def order_key(row):
    """What makes two sales lines one order."""
    platform = row.get("platform") or "Other"
    return platform, row.get("order_ref"), _day_of(row) if platform == "Shopify" else ""


def _other_order(a, b):
    """Two Shopify orders with one number: the order date never changes, so
    another date is another store.  Not when it is a day off (time zone) or
    has day and month the other way round (a file saved again by Excel)."""
    one, two = _day_of(a), _day_of(b)
    if "Shopify" not in (a.get("platform"), b.get("platform")) or not one or not two:
        return False
    if one[:4] == two[:4] and (one[5:7], one[8:]) == (two[8:], two[5:7]):
        return False
    return abs((datetime.date.fromisoformat(one) - datetime.date.fromisoformat(two)).days) > 1


def _paired(template, rows, stored):
    """{index in ``rows``: the saved line it is}.  A file may hold only some
    of the lines with one key (an export of one status), so their position says
    nothing: a line that did not change is taken first, then one with the same
    status, then one that was not cancelled or returned, then any.  Among
    pieces that were paid differently, first one with the same amounts."""
    free, todo, out = {}, {}, {}
    for old in stored:
        free.setdefault(_line_key(template, old), []).append(old)
    for index, row in enumerate(rows):
        key = _line_key(template, row)
        if key in free:
            todo.setdefault(key, []).append(index)
    def paid_same(old, row):
        return all(services._to_float(old.get(k)) == services._to_float(row.get(k))
                   for k in ("unit_price", "gross_amount", "net_amount"))

    for key, indexes in todo.items():
        for fits in (lambda old, row: all(old.get(k) == row[k] for k in _REFRESHED),
                     lambda old, row: paid_same(old, row) and old.get("order_status") == row["order_status"],
                     lambda old, row: paid_same(old, row) and old.get("status_group") not in ("Cancelled", "Returned"),
                     lambda old, row: old.get("order_status") == row["order_status"],
                     lambda old, row: old.get("status_group") not in ("Cancelled", "Returned"),
                     lambda old, row: True):
            for index in [i for i in indexes if i not in out]:
                at = next((n for n, old in enumerate(free[key])
                           if not _other_order(old, rows[index]) and fits(old, rows[index])), None)
                if at is not None:
                    out[index] = free[key].pop(at)
    return out


# Shopify fills these in on the first line of an order only.
_ORDER_FIELDS = ("order_date", "order_status", "buyer_name", "region")


def _is_total(order_ref, day, product):
    """The total row at the bottom of a file, by the text where an order has
    its number.  A line with a date or a product may be a buyer's name."""
    text = str(order_ref or "").strip().lower()
    if re.search(r"\d", text):
        return False
    words = re.sub(r"[^a-z]+", " ", text).strip()
    if words in ("total", "totals", "grand total", "sub total", "subtotal", "sum"):
        return not (day and product)
    return not day and not product and bool(re.match(r"(grand |sub ?)?totals?\b", words))


def _explains_columns(row, given):
    """TikTok's own order export has a row under the headings that says what
    each column is.  Such a row has no digit in the order number, no date, and
    text without any number where the amounts are."""
    if re.search(r"\d", row["order_ref"]) or row["order_date"]:
        return False
    amounts = [str(given[k]) for k in FIELD_KEYS
               if FIELD_KINDS[k] in ("number", "money") and str(given[k]).strip()]
    return all(read_number(a) is None for a in amounts) \
        and any(len(re.findall(r"[A-Za-z]{2,}", a)) >= 3 for a in amounts)


def _share_order_discounts(template, records, rows):
    """Shopify writes a discount code on the order, not on its lines, with the
    order's 'Subtotal' after it.  What the lines come to above that subtotal is
    shared over them by amount.  Returns the orders whose figures don't explain
    each other: their lines stay as they are."""
    mapping = template.get("mapping") or {}
    if template.get("platform") != "Shopify" or mapping.get("net_amount"):
        return []
    orders, odd = {}, []
    for row in rows:
        orders.setdefault(order_key(row), []).append(row)
    for lines in orders.values():
        discount, subtotal = [next((read_number(r[column]) for r in (records[l["row_no"] - 1] for l in lines)
                                    if str(r.get(column) or "").strip()), None)
                              for column in ("Discount Amount", "Subtotal")]
        total, slip = round(sum(l["net_amount"] for l in lines), 2), 0.01 * len(lines) + 0.001
        off = None if subtotal is None else round(total - subtotal, 2)
        if off is None and not discount or off is not None and abs(off) <= slip:
            continue
        if off is None or off < 0 or off > abs(discount or 0) + slip:
            odd.append(lines[0]["order_ref"])
            continue
        so_far = shared = 0.0
        for line in lines:                  # adds up to the centavo
            so_far += line["net_amount"]
            share = round(off * so_far / total - shared, 2)
            shared = round(shared + share, 2)
            line["discount"] = round(abs(line["discount"]) + share, 2)
            line["net_amount"] = round(line["net_amount"] - share, 2)
    return odd


def _parse_records(template, records, products):
    """Template + raw records -> (canonical rows, what to know about them);
    nothing is stored."""
    mapping = template.get("mapping") or {}
    month_first, sure = _month_first(r.get(mapping.get("order_date")) for r in records)
    rows, first_line, unread, unknown, not_orders = [], {}, [], {}, []
    skipped = no_date = 0
    for index, record in enumerate(records, start=1):
        row, given = {}, {}
        for key in FIELD_KEYS:
            column = mapping.get(key)
            given[key] = record.get(column, "") if column else ""
            row[key] = _coerce(FIELD_KINDS[key], given[key], month_first)
        if not row.get("order_ref"):
            skipped += 1
            continue
        if _is_total(row["order_ref"], row["order_date"], row["sku"] or row["product_name"]) \
                or _explains_columns(row, given):
            amount = row["net_amount"] or row["gross_amount"]
            not_orders.append(row["order_ref"][:40] + (" (₱{:,.2f})".format(amount) if amount else ""))
            continue
        row["platform"] = template.get("platform")
        for key in FIELD_KEYS:
            if FIELD_KINDS[key] in ("number", "money") and read_number(given[key]) is None:
                unread.append("%s of order %s: %s" % (
                    FIELD_LABELS[key], row["order_ref"], str(given[key])[:30]))
        first = first_line.setdefault(row["order_ref"], row)
        if _other_order(first, row):
            first = first_line[row["order_ref"]] = row
        for key in _ORDER_FIELDS:
            row[key] = row[key] or first[key]
        # Sensible fall-backs so every row carries usable money and quantity.
        # A quantity of 0 (or below, a return) in the file stays as it is.
        if not str(given["qty"]).strip():
            row["qty"] = 1.0
        if row["gross_amount"] == 0 and row["unit_price"] > 0:
            row["gross_amount"] = round(row["unit_price"] * row["qty"], 2)
        if row["unit_price"] == 0 and row["qty"]:
            row["unit_price"] = round(row["gross_amount"] / row["qty"], 2)
        if row["net_amount"] == 0 and not mapping.get("net_amount"):
            row["net_amount"] = round(row["gross_amount"]
                                      - abs(row["discount"]), 2)
        row["status_group"] = status_group(row.get("order_status"))
        if row["order_status"] and not _known_group(row["order_status"]):
            unknown[row["order_status"]] = unknown.get(row["order_status"], 0) + 1
        no_date += not row["order_date"]
        row["product_id"] = _match_product(row.get("sku"),
                                           row.get("product_name"),
                                           row.get("variation"), products)
        row["row_no"] = index
        rows.append(row)
    # With a quantity column two pieces are one line of 2, so a line that is
    # the same in every column is the same line copied twice.
    copies = 0
    if mapping.get("qty"):
        seen, kept = set(), []
        for row in rows:
            same = tuple((k, row[k]) for k in FIELD_KEYS)
            if same in seen:
                copies += 1
                continue
            seen.add(same)
            kept.append(row)
        rows = kept
    return rows, {"skipped": skipped, "copies": copies, "no_date": no_date,
                  "not_orders": not_orders,
                  "discounts": _share_order_discounts(template, records, rows),
                  "unread": unread, "unknown": sorted(unknown.items()),
                  "date_order": "" if sure else ("month" if month_first else "day")}


# What a newer export of the same line changes.  The second group is never
# blanked: an export without the column says nothing about it.
_REFRESHED = ("order_status", "status_group", "net_amount", "gross_amount",
              "discount", "qty")
_REFRESHED_IF_GIVEN = ("product_id", "order_date", "unit_price", "region", "buyer_name")


def _without_counted(template, rows, sales):
    """TikTok's settlement has an order without its products, its orders export
    has it with them: from both files it would count twice.  Returns (the rows,
    what was left out because its order already counts from the other kind)."""
    saved = {}
    for old in sales:
        if old.get("platform") == template["platform"] and _group_of(old) in COUNTED_GROUPS:
            saved.setdefault(old.get("order_ref"), []).append(old)
    has_product = lambda r: bool(r.get("sku") or r.get("product_name"))     # noqa: E731
    kept, refs, uploads = [], [], set()
    for row in rows:
        same = [old for old in saved.get(row["order_ref"], ())
                if template["platform"] in _UNIQUE_NUMBERS
                or _day_of(old) and _day_of(old) == _day_of(row)]
        if row["status_group"] in COUNTED_GROUPS and same \
                and all(has_product(old) != has_product(row) for old in same):
            refs.append(row["order_ref"])
            uploads.update(old.get("import_id") for old in same)
        else:
            kept.append(row)
    return kept, {"lines": len(refs), "refs": list(dict.fromkeys(refs)), "files": [
        i.get("filename") for i in db.read("platform_imports") if i["id"] in uploads] if refs else []}


def _number_notes(template, new, known, sales):
    """Order numbers used more than once, for the preview: (Shopify orders
    saved beside one of another date, saved orders that get another date)."""
    mine = {}
    for old in sales:
        if old.get("platform") == template["platform"]:
            mine.setdefault(old.get("order_ref"), []).append(old)
    beside = [r["order_ref"] for r in new if any(_other_order(old, r) for old in mine.get(r["order_ref"], ()))]
    moved = [] if template["platform"] in _UNIQUE_NUMBERS else [
        "%s: %s → %s" % (old.get("order_ref"), _day_of(old), changes["order_date"])
        for old, changes in known if changes.get("order_date") and _day_of(old)]
    return list(dict.fromkeys(beside)), list(dict.fromkeys(moved))


def _plan(template, parsed, sales):
    """What saving ``parsed`` does -> (new rows, [(stored row, changes)]);
    the changes are empty for a line that is up to date."""
    mine = sorted((r for r in sales if r.get("platform") == template["platform"]),
                  key=lambda r: r.get("id") or 0)
    stored = _paired(template, parsed, mine)
    new, known = [], []
    for index, row in enumerate(parsed):
        old = stored.get(index)
        if old is None:
            new.append(row)
            continue
        changes = {k: row[k] for k in _REFRESHED if old.get(k) != row[k]}
        changes.update({k: row[k] for k in _REFRESHED_IF_GIVEN if row[k] and old.get(k) != row[k]})
        known.append((old, changes))
    return new, known


# What an upload says about a line, kept per upload: removing one goes back to
# the others.  (The status group follows from the status.)
_KEPT = ("order_status", "net_amount", "gross_amount", "discount", "qty",
         "order_date", "unit_price", "region", "buyer_name")


def _note_values(row, upload_id, first=False):
    """Add an upload to ``row["upload_values"]``: the first one with all its
    values, the next ones with what they changed."""
    said = {}
    for entry in row.get("upload_values") or []:
        said.update(entry)
    row["upload_values"] = list(row.get("upload_values") or []) + [dict(
        {k: row.get(k) for k in _KEPT if first or said.get(k) != row.get(k)}, upload=upload_id)]


def _drop_values(row, upload_id):
    """Take an upload out again and give the line the values of those that are
    left.  False when they are not known (saved before they were kept)."""
    entries, left, gone = row.get("upload_values") or [], [], {}
    for entry in entries:
        if entry.get("upload") == upload_id:
            gone = {k: v for k, v in entry.items() if k != "upload"}
        else:                               # the next one builds on what it changed
            left.append(dict(gone, **entry))
            gone = {}
    row["upload_values"] = left if len(left) > 1 else []
    for entry in left:
        row.update({k: v for k, v in entry.items() if k != "upload"})
    row["status_group"] = status_group(row.get("order_status"))
    return bool(left)


def upload_nets():
    """{upload id: net sales of the lines it contains, as they are now}."""
    nets = {}
    for row in db.read("platform_sales"):
        if _group_of(row) in COUNTED_GROUPS:
            for import_id in set(upload_ids(row)):
                nets[import_id] = nets.get(import_id, 0.0) + services._to_float(row.get("net_amount"))
    return {i: round(n, 2) for i, n in nets.items()}


def upload_ids(row):
    """The uploads that contained a saved line."""
    ids = [int(i) for i in str(row.get("upload_ids") or "").split(",") if i.strip().isdigit()]
    return ids or ([row["import_id"]] if row.get("import_id") else [])


def read_file(path, template):
    """Headers and records of a file, through a template's sheet settings."""
    try:
        return xlsx.read_rows(path, template.get("sheet_index") or 0,
                              template.get("header_row") or 0), None
    except xlsx.XlsxError as exc:
        return None, str(exc)


def dry_run(path, template_id):
    """What an import would do, without storing anything — for the preview."""
    template = get_template(template_id)
    if not template:
        return None, "Choose an import template."
    data, err = read_file(path, template)
    if err:
        return None, err
    headers, records = data
    if not records:
        return None, "No data rows were found below the header row."
    missing = [FIELD_LABELS[k] for k in FIELD_KEYS
               if template["mapping"].get(k)
               and template["mapping"][k] not in headers]
    rows, about = _parse_records(template, records, db.read("products"))
    sales = db.read("platform_sales")
    rows, about["counted"] = _without_counted(template, rows, sales)
    new, known = _plan(template, rows, sales)
    about["beside"], about["moved"] = _number_notes(template, new, known, sales)
    updated = sum(1 for _, changes in known if changes)
    counted = [r for r in rows if r["status_group"] in COUNTED_GROUPS]
    dates = sorted(r["order_date"] for r in rows if r.get("order_date"))
    groups = {}
    for r in rows:
        groups[r["status_group"]] = groups.get(r["status_group"], 0) + 1
    return {
        "template": template, "headers": headers, "missing": missing,
        "rows": len(rows), "new": len(new), "updated": updated,
        "already": len(known) - updated, "about": about,
        "orders": len({order_key(r) for r in counted}),
        "units": round(sum(r["qty"] for r in counted), 2),
        "net": round(sum(r["net_amount"] for r in counted), 2),
        "matched": sum(1 for r in rows if r.get("product_id")),
        "period_from": dates[0] if dates else "",
        "period_to": dates[-1] if dates else "",
        "groups": groups,
        "sample": rows[:6],
    }, None


@db.atomic
def import_file(path, template_id, user_id, filename=None):
    """Parse a file through a template and store the canonical rows.

    Rows already imported (same platform, order, product and variation, and
    the same one among several alike) are not added again; they are refreshed
    instead, so a newer export of the same orders keeps the reports current.
    Returns ``(import_record, None)`` or ``(None, message)``."""
    template = get_template(template_id)
    if not template:
        return None, "Choose an import template."
    if not os.path.isfile(path):
        return None, "That file could not be found."

    platform = template.get("platform")
    data, err = read_file(path, template)
    if err:
        return None, err
    headers, records = data
    if not records:
        return None, "No data rows were found below the header row."
    missing = [FIELD_LABELS[key] for key in FIELD_KEYS
               if template["mapping"].get(key)
               and template["mapping"][key] not in headers]
    if missing:
        return None, ("This file does not match the %s template — missing "
                      "column(s) for: %s." % (platform, ", ".join(missing)))

    parsed, about = _parse_records(template, records, db.read("products"))
    all_sales = db.read("platform_sales")
    parsed, counted_before = _without_counted(template, parsed, all_sales)
    imported, known = _plan(template, parsed, all_sales)
    updated = sum(1 for _, changes in known if changes)
    duplicates, skipped = len(known) - updated, about["skipped"]
    for old, changes in known:
        if not old.get("upload_values") and old.get("import_id"):
            _note_values(old, old["import_id"], first=True)
        old.update(changes)
    for row in imported:
        row.update({"platform": platform, "order_line": "", "created_at": services.now_iso()})

    counted = [r for r in imported if r["status_group"] in COUNTED_GROUPS]
    dates = [r["order_date"] for r in imported if r.get("order_date")]
    record = db.insert("platform_imports", {
        "platform": platform,
        "template_id": template["id"],
        "filename": filename or os.path.basename(path),
        "rows_read": len(records),
        "rows_imported": len(imported),
        "rows_skipped": skipped,
        "duplicates": duplicates,
        "gross_amount": round(sum(r["gross_amount"] for r in counted), 2),
        "net_amount": round(sum(r["net_amount"] for r in counted), 2),
        "period_from": min(dates) if dates else "",
        "period_to": max(dates) if dates else "",
        "status": "Imported" if (imported or updated) else "Nothing new",
        "message": ("%d new row(s), %d updated, %d already up to date, %d "
                    "without an order reference%s%s%s."
                    % (len(imported), updated, duplicates, skipped,
                       ", %d copied line(s) left out" % about["copies"] if about["copies"] else "",
                       ", %d row(s) left out (not an order)" % len(about["not_orders"])
                       if about["not_orders"] else "",
                       ", %d line(s) left out (their order already counts from another report)"
                       % counted_before["lines"] if counted_before["lines"] else "")),
        "imported_by": user_id,
        "imported_at": services.now_iso(),
    })
    # A line belongs to the newest upload that has it, and remembers the others.
    for row in imported:
        row["import_id"], row["upload_ids"] = record["id"], str(record["id"])
    for old, _ in known:
        old["upload_ids"] = ",".join(str(i) for i in upload_ids(old) + [record["id"]])
        old["import_id"] = record["id"]
        _note_values(old, record["id"])
    if known:
        db.write("platform_sales", all_sales)
    db.insert_many("platform_sales", imported)
    if imported or updated:
        services.notify_team(
            {"sales_marketing_admin"}, "%s sales uploaded (%s): %s"
            % (platform, record["filename"], record["message"]),
            link="/platforms/?platform=%s" % platform)
    return record, None


@db.atomic
def delete_import(import_id):
    """Undo one import: the rows no other upload has are removed, the others
    go back to what the newest upload that is left says."""
    record = db.get("platform_imports", import_id)
    if not record:
        return False, "Import not found."
    kept, gone, shared, back, unsure = [], 0, 0, 0, 0
    for row in db.read("platform_sales"):
        ids = upload_ids(row)
        if int(import_id) in ids:
            ids = [i for i in ids if i != int(import_id)]
            if not ids:
                gone += 1
                continue
            shared += 1
            newest, before = row.get("import_id") == int(import_id), {k: row.get(k) for k in _KEPT}
            if _drop_values(row, int(import_id)):
                back += any(row.get(k) != v for k, v in before.items())
            elif newest:
                unsure += 1
            row["import_id"], row["upload_ids"] = max(ids), ",".join(str(i) for i in ids)
        kept.append(row)
    db.write("platform_sales", kept)
    db.delete("platform_imports", import_id)
    return True, "Upload of %s removed with %d sales line(s).%s%s%s" % (
        record.get("filename"), gone,
        " %d other(s) stay: another upload has them too." % shared if shared else "",
        " %d of them went back to what that upload says." % back if back else "",
        " %d of them may still have the values of the removed file: upload the right file again."
        % unsure if unsure else "")


# --- Folder ----------------------------------------------------------------
def folder_files():
    """Exports sitting in sales-platform/, newest first."""
    if not os.path.isdir(UPLOAD_DIR):
        return []
    rows = []
    for name in os.listdir(UPLOAD_DIR):
        if name.startswith("~$") or not name.lower().endswith(ALLOWED_EXT):
            continue
        path = os.path.join(UPLOAD_DIR, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rows.append({
            "name": name,
            "size_kb": round(stat.st_size / 1024.0, 1),
            "modified": services.fmt_dt(
                datetime.datetime.fromtimestamp(stat.st_mtime).isoformat()),
        })
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return rows


def safe_upload_path(filename):
    """Resolve a name from the folder listing without escaping the folder."""
    name = os.path.basename(filename or "")
    if not name or name.startswith("~$"):
        return None
    path = os.path.abspath(os.path.join(UPLOAD_DIR, name))
    if os.path.dirname(path) != UPLOAD_DIR:
        return None
    return path


# --- Reporting -------------------------------------------------------------
GRAINS = [("day", "Daily"), ("week", "Weekly"), ("month", "Monthly"),
          ("year", "Yearly")]


def _day_of(row):
    """The order date of a saved line, "" when it isn't a real one."""
    day = (row.get("order_date") or "")[:10]
    return day if services.valid_day(day) else ""


def _group_of(row):
    return row.get("status_group") or status_group(row.get("order_status"))


def sales_rows(platform=None, date_from="", date_to="", limit=None,
               counted_only=False):
    rows = db.read("platform_sales")
    if platform:
        rows = [r for r in rows if r.get("platform") == platform]
    if date_from:
        rows = [r for r in rows if _day_of(r) >= date_from]
    if date_to:
        rows = [r for r in rows if _day_of(r) and _day_of(r) <= date_to]
    if counted_only:
        rows = [r for r in rows if _group_of(r) in COUNTED_GROUPS]
    rows.sort(key=lambda r: (_day_of(r), r.get("id") or 0),
              reverse=True)
    return rows[:limit] if limit else rows


def platform_summary(rows=None):
    """Per-platform totals of counted sales, plus a grand total."""
    rows = sales_rows() if rows is None else rows
    rows = [r for r in rows if _group_of(r) in COUNTED_GROUPS]
    buckets = {}
    for row in rows:
        bucket = buckets.setdefault(row.get("platform") or "Other", {
            "platform": row.get("platform") or "Other",
            "orders": set(), "qty": 0.0, "gross": 0.0, "net": 0.0, "lines": 0,
        })
        bucket["orders"].add(order_key(row))
        bucket["qty"] += services._to_float(row.get("qty"))
        bucket["gross"] += services._to_float(row.get("gross_amount"))
        bucket["net"] += services._to_float(row.get("net_amount"))
        bucket["lines"] += 1
    out = []
    for bucket in buckets.values():
        out.append({
            "platform": bucket["platform"],
            "color": PLATFORM_COLORS.get(bucket["platform"], PLATFORM_COLORS["Other"]),
            "orders": len(bucket["orders"]),
            "lines": bucket["lines"],
            "qty": round(bucket["qty"], 2),
            "gross": round(bucket["gross"], 2),
            "net": round(bucket["net"], 2),
        })
    out.sort(key=lambda r: r["net"], reverse=True)
    totals = {
        "orders": sum(r["orders"] for r in out),
        "lines": sum(r["lines"] for r in out),
        "qty": round(sum(r["qty"] for r in out), 2),
        "gross": round(sum(r["gross"] for r in out), 2),
        "net": round(sum(r["net"] for r in out), 2),
    }
    return out, totals


def _product_label(row, products):
    product = products.get(row.get("product_id"))
    if product:
        return product.get("name")
    return (row.get("product_name") or row.get("sku") or "").strip()


def top_products(rows=None, limit=10):
    rows = sales_rows() if rows is None else rows
    rows = [r for r in rows if _group_of(r) in COUNTED_GROUPS]
    products = {p["id"]: p for p in db.read("products")}
    buckets = {}
    for row in rows:
        name = _product_label(row, products)
        if not name:
            continue
        bucket = buckets.setdefault(name, {"name": name, "qty": 0.0,
                                           "net": 0.0, "platforms": set(),
                                           "linked": bool(row.get("product_id"))})
        bucket["qty"] += services._to_float(row.get("qty"))
        bucket["net"] += services._to_float(row.get("net_amount"))
        bucket["platforms"].add(row.get("platform"))
    out = [{"name": b["name"], "qty": round(b["qty"], 2),
            "net": round(b["net"], 2), "linked": b["linked"],
            "platforms": ", ".join(sorted(p for p in b["platforms"] if p))}
           for b in buckets.values()]
    out.sort(key=lambda r: r["net"], reverse=True)
    return out[:limit] if limit else out


def daily_series(rows=None, days=30):
    """[(date, net_amount), ...] oldest first — feeds the trend chart."""
    rows = sales_rows(counted_only=True) if rows is None else rows
    buckets = {}
    for row in rows:
        if _group_of(row) not in COUNTED_GROUPS:
            continue
        day = _day_of(row)
        if not day:
            continue
        buckets[day] = buckets.get(day, 0.0) + services._to_float(
            row.get("net_amount"))
    series = sorted(buckets.items())
    return series[-days:]


def period_of(day, grain):
    """('2026-10-14', 'week') -> ('2026-10-12', 'Week of 12 Oct')."""
    try:
        d = datetime.date.fromisoformat(day[:10])
    except (TypeError, ValueError):
        return None, None
    if grain == "day":
        return d.isoformat(), d.strftime("%d %b")
    if grain == "week":
        start = d - datetime.timedelta(days=d.weekday())
        return start.isoformat(), "Wk of %s" % start.strftime("%d %b")
    if grain == "month":
        return d.strftime("%Y-%m"), d.strftime("%b %Y")
    return d.strftime("%Y"), d.strftime("%Y")


def range_for(preset, today=None):
    """Named date ranges for the report filter -> (from, to, label)."""
    today = today or datetime.date.today()
    if preset == "week":
        start = today - datetime.timedelta(days=today.weekday())
        return start.isoformat(), today.isoformat(), "This week"
    if preset == "month":
        return today.replace(day=1).isoformat(), today.isoformat(), "This month"
    if preset == "last_month":
        first = today.replace(day=1)
        last_prev = first - datetime.timedelta(days=1)
        return (last_prev.replace(day=1).isoformat(), last_prev.isoformat(),
                "Last month")
    if preset == "90d":
        return ((today - datetime.timedelta(days=89)).isoformat(),
                today.isoformat(), "Last 90 days")
    if preset == "year":
        return today.replace(month=1, day=1).isoformat(), today.isoformat(), \
            "This year"
    return "", "", "All time"


def sales_report(platform="", date_from="", date_to="", grain="week"):
    """Everything the sales report shows, for one filter."""
    rows = sales_rows(platform or None, date_from, date_to)
    counted = [r for r in rows if _group_of(r) in COUNTED_GROUPS]
    products = {p["id"]: p for p in db.read("products")}

    # Per period, per platform.
    periods = {}
    for r in counted:
        key, label = period_of(r.get("order_date") or "", grain)
        if not key:                     # so the rows add up to the total
            key, label = "", "No date"
        p = periods.setdefault(key, {"key": key, "label": label, "net": 0.0,
                                     "orders": set(), "units": 0.0,
                                     "by_platform": {}})
        net = services._to_float(r.get("net_amount"))
        p["net"] += net
        p["orders"].add(order_key(r))
        p["units"] += services._to_float(r.get("qty"))
        name = r.get("platform") or "Other"
        p["by_platform"][name] = p["by_platform"].get(name, 0.0) + net
    period_rows = []
    for key in sorted(periods):
        p = periods[key]
        orders = len(p["orders"])
        period_rows.append({
            "key": key, "label": p["label"], "net": round(p["net"], 2),
            "orders": orders, "units": round(p["units"], 2),
            "aov": round(p["net"] / orders, 2) if orders else 0.0,
            "by_platform": {k: round(v, 2) for k, v in p["by_platform"].items()},
        })

    by_platform, totals = platform_summary(rows)
    present = [p for p in PLATFORMS if any(b["platform"] == p for b in by_platform)]

    status = {g: {"group": g, "lines": 0, "orders": set(), "amount": 0.0}
              for g in STATUS_GROUPS}
    for r in rows:
        bucket = status[_group_of(r)]
        bucket["lines"] += 1
        bucket["orders"].add(order_key(r))
        amount = (r.get("net_amount") if _group_of(r) in COUNTED_GROUPS
                  + ("Adjustment",) else r.get("gross_amount"))
        bucket["amount"] += services._to_float(amount)
    status_rows = [{"group": s["group"], "lines": s["lines"],
                    "orders": len(s["orders"]), "amount": round(s["amount"], 2)}
                   for s in status.values() if s["lines"]]

    regions = {}
    for r in counted:
        name = (r.get("region") or "").strip() or "Not given"
        reg = regions.setdefault(name, {"region": name, "orders": set(),
                                        "net": 0.0})
        reg["orders"].add(order_key(r))
        reg["net"] += services._to_float(r.get("net_amount"))
    region_rows = sorted(({"region": v["region"], "orders": len(v["orders"]),
                           "net": round(v["net"], 2)} for v in regions.values()),
                         key=lambda x: x["net"], reverse=True)

    lost = [r for r in rows if _group_of(r) in ("Cancelled", "Returned")]
    orders = totals["orders"]
    return {
        "periods": period_rows,
        "platforms": by_platform,
        "present": present,
        "totals": totals,
        "kpis": {
            "net": totals["net"], "orders": orders, "units": totals["qty"],
            "aov": round(totals["net"] / orders, 2) if orders else 0.0,
            "lost_orders": len({order_key(r) for r in lost}),
            "lost_amount": round(sum(abs(services._to_float(r.get("gross_amount")))
                                     for r in lost), 2),
            "unlinked": sum(1 for r in counted if not r.get("product_id")),
        },
        "products": top_products(counted, limit=None),
        "status": status_rows,
        "regions": region_rows,
        "rows": rows,
        "product_names": {pid: p.get("name") for pid, p in products.items()},
    }


def report_csv(report, grain):
    """The per-period table as CSV text (opens in Excel)."""
    table = []
    present = report["present"]
    label = {"day": "Date", "week": "Week starting", "month": "Month",
             "year": "Year"}.get(grain, "Period")
    table.append([label] + ["%s net (PHP)" % p for p in present]
                 + ["Total net (PHP)", "Orders", "Units", "Avg order (PHP)"])
    for p in report["periods"]:
        table.append([p["key"] or p["label"]] + [p["by_platform"].get(x, 0) for x in present]
                     + [p["net"], p["orders"], p["units"], p["aov"]])
    t = report["totals"]
    table.append(["Total"] + [next((b["net"] for b in report["platforms"]
                                    if b["platform"] == x), 0)
                              for x in present]
                 + [t["net"], t["orders"], t["qty"], report["kpis"]["aov"]])
    return xlsx.write_csv([("Sales", table)])
