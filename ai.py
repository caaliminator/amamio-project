"""Offline, dependency-free AI/analytics engine for the IMS.

Everything here is pure Python (no numpy / scikit-learn / network) so the system
runs fully offline.  It provides:

  * server-rendered inline-SVG charts (no JS chart libraries),
  * heuristic weekly demand forecasting with confidence bands,
  * material stockout-risk projection through the BOM,
  * reorder / production / stockout-overstock / trend / anomaly recommendations,
  * a keyword-routed natural-language chatbot over live data.

Weekly series use ISO year-week labels ('YYYY-Www') and are gap-filled with 0.
"""
import re
import math
from datetime import date

import charts
import db
import services

# --- Palette (Amamio brand: black and white, gold as the accent) ----------
# Series use gold, white/ink and muted golds only — no other hues — so the
# charts read as part of the brand.  The values are CSS variables (--ai-*,
# --viz-* in static/css/style.css) so each theme gets steps that read on its
# own card colour; _themed() moves them into style attributes.
PALETTE = ["var(--ai-1)", "var(--ai-2)", "var(--ai-3)", "var(--ai-4)",
           "var(--ai-5)", "var(--ai-6)", "var(--ai-7)"]
GREEN = "var(--ai-1)"          # default line accent (gold)
AMBER = "var(--ai-4)"
VIOLET = "var(--ai-3)"         # production series (deep gold)
BLUE = "var(--ai-7)"
MAGENTA = "var(--ai-4)"
GRID = "var(--viz-grid)"
AXIS = "var(--viz-text)"
BAND_FILL = "rgba(212,175,55,.16)"
DANGER = "var(--danger)"
WARN = "var(--ai-4)"
OK = "var(--ai-1)"

_TAG_RE = re.compile(r"<[a-zA-Z][^<>]*>")
_ATTR_RE = re.compile(r'\s(fill|stroke|stop-color)="(var\([^"]*\))"')


def _themed(svg):
    """SVG presentation attributes can't hold var(); move them into style."""
    def tag(m):
        text = m.group(0)
        found = _ATTR_RE.findall(text)
        if not found:
            return text
        text = _ATTR_RE.sub("", text)
        style = ";".join("%s:%s" % (k, v) for k, v in found)
        end = "/>" if text.endswith("/>") else ">"
        return text[: -len(end)].rstrip() + ' style="%s"%s' % (style, end)
    return _TAG_RE.sub(tag, svg)

PERIODS = 4          # forecast horizon (weeks)
Z = 1.96             # 95% confidence


def model_backend():
    return "heuristic (naive / moving-average / linear-trend)"


# ==========================================================================
#  Small helpers
# ==========================================================================
def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _esc(s):
    return (str("" if s is None else s)
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _fmt(n):
    n = _f(n)
    r = round(n, 3)
    return ("%g" % r)


def _parse_day(s):
    """The local calendar day of a stored moment, or None."""
    try:
        return date.fromisoformat(services.local_day(s))
    except (TypeError, ValueError):
        return None


def _week_monday(dt):
    y, w, _ = dt.isocalendar()
    return date.fromisocalendar(y, w, 1)


def _week_label(d):
    y, w, _ = d.isocalendar()
    return "%04d-W%02d" % (y, w)


def _weekly_series(records, date_key, value_fn, full_weeks=False):
    """Bucket records into gap-filled weekly (label, value) pairs, up to this
    week: a week without any is a 0, not the end of the series.
    ``full_weeks``: leave out this week, which isn't over yet."""
    end = _week_monday(date.today())
    if full_weeks:
        end = date.fromordinal(end.toordinal() - 7)
    buckets = {}
    for r in records:
        day = _parse_day(r.get(date_key))
        if day is None:
            continue
        monday = _week_monday(day)
        if monday <= end:
            buckets[monday] = buckets.get(monday, 0.0) + _f(value_fn(r))
    if not buckets:
        return []
    start = min(buckets)
    series = []
    cur = start
    guard = 0
    while cur <= end and guard < 5000:
        series.append((_week_label(cur), round(buckets.get(cur, 0.0), 6)))
        cur = date.fromordinal(cur.toordinal() + 7)
        guard += 1
    return series


def _next_week_labels(last_label, periods):
    try:
        y, w = last_label.split("-W")
        d = date.fromisocalendar(int(y), int(w), 1)
    except (ValueError, AttributeError):
        return ["W+%d" % k for k in range(1, periods + 1)]
    out = []
    for _ in range(periods):
        d = date.fromordinal(d.toordinal() + 7)
        out.append(_week_label(d))
    return out


# ==========================================================================
#  Data series
# ==========================================================================
def weekly_demand(product_id, full_weeks=False):
    """Weekly demand for a product from sales_requests (non-rejected); falls
    back to negated 'sold' inventory transactions if there are no requests."""
    reqs = [r for r in db.read("sales_requests")
            if r.get("product_id") == product_id and r.get("status") != "Rejected"]
    if reqs:
        return _weekly_series(reqs, "created_at", lambda r: r.get("qty", 0), full_weeks)
    sold = [t for t in db.read("inventory_transactions")
            if t.get("item_type") == "product" and t.get("item_id") == product_id
            and t.get("txn_type") == "sold"]
    return _weekly_series(sold, "timestamp", lambda t: -_f(t.get("change_qty")), full_weeks)


def demand_series():
    reqs = [r for r in db.read("sales_requests") if r.get("status") != "Rejected"]
    return _weekly_series(reqs, "created_at", lambda r: r.get("qty", 0))


def production_series():
    prod = [t for t in db.read("inventory_transactions")
            if t.get("item_type") == "product" and t.get("txn_type") == "produced"]
    return _weekly_series(prod, "timestamp", lambda t: _f(t.get("change_qty")))


def movement_totals():
    """How many stock movements of each kind there were.  Entries, not
    quantities: kilos, pieces and liters can't be added up.  Honey comes into
    stock at its quality check."""
    totals = {"Received": 0, "Consumed": 0, "Produced": 0, "Sold": 0}
    key = {"received": "Received", "qc_passed": "Received",
           "qc_failed": "Received", "consumed": "Consumed",
           "produced": "Produced", "sold": "Sold"}
    for t in db.read("inventory_transactions"):
        label = key.get(t.get("txn_type"))
        if label:
            totals[label] += 1
    return totals


def top_products_by_demand(n=6):
    """Products made now: an archived one is nothing to act on."""
    pairs = []
    for p in services.active_products():
        total = sum(v for _, v in weekly_demand(p["id"]))
        pairs.append((p.get("name"), round(total, 3)))
    pairs.sort(key=lambda x: x[1], reverse=True)
    return pairs[:n]


def category_breakdown():
    counts = {}
    for m in db.read("raw_materials"):
        c = m.get("category") or "other"
        counts[c] = counts.get(c, 0) + 1
    order = {"raw": 0, "cleaning": 1, "asset": 2, "other": 3}
    return sorted(counts.items(), key=lambda kv: (order.get(kv[0], 9), kv[0]))


def materials_to_watch(n=12):
    """The materials closest to (or below) their reorder level: all of them
    at once would be too many bars to read."""
    rows = [m for m in db.read("raw_materials") if _f(m.get("reorder_level")) > 0]
    rows.sort(key=lambda m: (_f(m.get("stock_qty")) / _f(m.get("reorder_level")), m.get("name") or ""))
    return rows[:n]


def material_stock_pairs():
    """Stock as a % of the reorder level, so kilos and pieces share a scale."""
    return [(m.get("name"), round(_f(m.get("stock_qty")) / _f(m.get("reorder_level")) * 100))
            for m in materials_to_watch()]


# ==========================================================================
#  KPIs
# ==========================================================================
def production_batches(runs):
    return len({r.get("batch_no") or "row %s" % r["id"] for r in runs})


def kpis():
    products = db.read("products")
    runs = db.read("production_orders")
    materials = db.read("raw_materials")
    txns = db.read("inventory_transactions")
    sreqs = db.read("sales_requests")
    preqs = db.read("purchase_requests")

    def low(m):
        r = _f(m.get("reorder_level"))
        return r > 0 and _f(m.get("stock_qty")) <= r

    sold = sum(abs(_f(t.get("change_qty"))) for t in txns
               if t.get("item_type") == "product" and t.get("txn_type") == "sold")
    produced = [t for t in txns if t.get("item_type") == "product"
                and t.get("txn_type") == "produced"]
    return {
        "products": len(services.active_products()),
        "materials": len(materials),
        "low_stock": sum(1 for m in materials if low(m)),
        "finished_units_in_stock": round(sum(_f(p.get("stock_qty"))
                                             for p in products), 3),
        "total_units_produced": round(sum(_f(t.get("change_qty"))
                                          for t in produced), 3),
        "total_units_sold": round(sold, 3),
        "total_sales_requests": len(sreqs),
        "fulfilled_sales": sum(1 for r in sreqs if r.get("status") == "Fulfilled"),
        "pending_sales_approvals": sum(1 for r in sreqs
                                       if r.get("status") == "Pending Approval"),
        "pending_purchase_approvals": sum(1 for r in preqs
                                          if r.get("status") in ("Pending Approval",
                                                                 "For Final Approval")),
        # A batch of two sizes is one run with two rows.
        "production_runs": production_batches(runs) or len(produced),
    }


# ==========================================================================
#  SVG charts
# ==========================================================================
_W = 640


def _theme_output(fn):
    """Decorator: run a chart builder's SVG through _themed()."""
    def wrapper(*args, **kwargs):
        return _themed(fn(*args, **kwargs))
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _placeholder(height, msg="No data yet"):
    return (
        '<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="%s" '
        'xmlns="http://www.w3.org/2000/svg">'
        '<rect x="1" y="1" width="%d" height="%d" rx="10" fill="var(--surface)" '
        'stroke="%s"/>'
        '<text x="%d" y="%d" text-anchor="middle" fill="%s" font-size="14" '
        'font-family="Montserrat,Century Gothic,Segoe UI,sans-serif">%s</text></svg>'
        % (_W, height, _esc(msg), _W - 2, height - 2, GRID,
           _W // 2, height // 2, AXIS, _esc(msg))
    )


def _axis_grid(x0, y0, x1, y1, vmax, vmin=0.0):
    parts = []
    steps = 4
    for i in range(steps + 1):
        y = y1 - (y1 - y0) * i / steps
        val = vmin + (vmax - vmin) * i / steps
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s"/>'
                     % (x0, y, x1, y, GRID))
        parts.append('<text x="%d" y="%.1f" text-anchor="end" fill="%s" '
                     'font-size="10" font-family="Montserrat,Century Gothic,Segoe UI,sans-serif">%s</text>'
                     % (x0 - 6, y + 3, AXIS, _fmt(val)))
    return "".join(parts)


@_theme_output
def svg_line_chart(series, color=GREEN, label="", height=260):
    if not series:
        return _placeholder(height)
    pad_l, pad_r, pad_t, pad_b = 44, 16, 16, 30
    x0, y0, x1, y1 = pad_l, pad_t, _W - pad_r, height - pad_b
    vals = [v for _, v in series]
    vmax = charts._nice_max(max(vals + [1.0]))
    n = len(series)

    def px(i):
        return x0 if n == 1 else x0 + (x1 - x0) * i / (n - 1)

    def py(v):
        return y1 - (y1 - y0) * (v / vmax if vmax else 0)

    pts = " ".join("%.1f,%.1f" % (px(i), py(v)) for i, (_, v) in enumerate(series))
    dots = "".join(
        '<circle cx="%.1f" cy="%.1f" r="3" fill="%s"><title>%s: %s</title></circle>'
        % (px(i), py(v), color, _esc(lbl), _fmt(v))
        for i, (lbl, v) in enumerate(series))
    step = max(1, n // 8)
    xlabels = "".join(
        '<text x="%.1f" y="%d" text-anchor="middle" fill="%s" font-size="9" '
        'font-family="Montserrat,Century Gothic,Segoe UI,sans-serif">%s</text>'
        % (px(i), height - 10, AXIS, _esc(series[i][0]))
        for i in range(0, n, step))
    # Area under the line, fading from translucent gold to nothing.  The
    # gradient id is unique per chart so several charts can share a page.
    grad_id = "area%d" % (abs(hash((label, pts))) % 10 ** 8)
    area = "%.1f,%.1f %s %.1f,%.1f" % (px(0), y1, pts, px(n - 1), y1)
    return (
        '<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="%s" '
        'xmlns="http://www.w3.org/2000/svg">'
        '<defs><linearGradient id="%s" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="%s" stop-opacity=".38"/>'
        '<stop offset="1" stop-color="%s" stop-opacity="0"/>'
        '</linearGradient></defs>%s'
        '<polygon fill="url(#%s)" stroke="none" points="%s"/>'
        '<polyline fill="none" stroke="%s" stroke-width="2.5" '
        'stroke-linejoin="round" stroke-linecap="round" points="%s"/>'
        '%s%s</svg>'
        % (_W, height, _esc(label or "line chart"), grad_id, color, color,
           _axis_grid(x0, y0, x1, y1, vmax), grad_id, area, color, pts,
           dots, xlabels)
    )


@_theme_output
def svg_bar_chart(pairs, colors=None, height=260, value_suffix=""):
    if not pairs:
        return _placeholder(height)
    pad_l, pad_r, pad_t, pad_b = 44, 16, 16, 34
    x0, y0, x1, y1 = pad_l, pad_t, _W - pad_r, height - pad_b
    vals = [v for _, v in pairs]
    vmin = min(vals + [0.0])
    vmax = max(vals + [1.0])
    if vmin == 0:
        vmax = charts._nice_max(vmax)
    span = (vmax - vmin) or 1.0
    n = len(pairs)
    # Many bars: narrower gaps first, and never a bar too thin to see.
    gap = min(10.0, (x1 - x0) / (3.0 * n + 1))
    bw = max(2.0, (x1 - x0 - gap * (n + 1)) / n)
    short = max(4, int((bw + gap) / 4.8))           # what fits under a bar

    def zero_y():
        return y1 - (y1 - y0) * (0 - vmin) / span

    zy = zero_y()
    bars = []
    for i, (lbl, v) in enumerate(pairs):
        bx = x0 + gap + i * (bw + gap)
        vy = y1 - (y1 - y0) * (v - vmin) / span
        top = min(vy, zy)
        h = abs(vy - zy)
        if isinstance(colors, list):
            col = colors[i] if i < len(colors) else PALETTE[i % len(PALETTE)]
        elif isinstance(colors, str):
            col = colors
        else:
            col = GREEN
        if v < 0:
            col = DANGER
        bars.append(
            '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="4" fill="%s">'
            '<title>%s: %s%s</title></rect>'
            % (bx, top, bw, max(1.0, h), col, _esc(lbl), _fmt(v), value_suffix))
        bars.append(
            '<text x="%.1f" y="%d" text-anchor="middle" fill="%s" font-size="9" '
            'font-family="Montserrat,Century Gothic,Segoe UI,sans-serif">%s</text>'
            % (bx + bw / 2, height - 12, AXIS,
               _esc(lbl if len(str(lbl)) <= short else str(lbl)[:short - 1] + "…")))
    baseline = ('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="%s"/>'
                % (x0, zy, x1, zy, AXIS))
    return (
        '<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="bar chart" '
        'xmlns="http://www.w3.org/2000/svg">%s%s%s</svg>'
        % (_W, height, _axis_grid(x0, y0, x1, y1, vmax, vmin), "".join(bars),
           baseline)
    )


@_theme_output
def svg_forecast_chart(history, future_labels, forecast, lower, upper, height=280):
    combined = list(history) + list(zip(future_labels, forecast))
    if not combined:
        return _placeholder(height)
    pad_l, pad_r, pad_t, pad_b = 44, 16, 16, 30
    x0, y0, x1, y1 = pad_l, pad_t, _W - pad_r, height - pad_b
    allvals = [v for _, v in history] + list(forecast) + list(upper)
    vmax = charts._nice_max(max(allvals + [1.0]))
    n = len(combined)

    def px(i):
        return x0 if n == 1 else x0 + (x1 - x0) * i / (n - 1)

    def py(v):
        return y1 - (y1 - y0) * (v / vmax if vmax else 0)

    hlen = len(history)
    band_pts = []
    for k in range(len(forecast)):
        band_pts.append((px(hlen + k), py(upper[k])))
    for k in range(len(forecast) - 1, -1, -1):
        band_pts.append((px(hlen + k), py(lower[k])))
    band = ""
    if band_pts:
        band = ('<polygon points="%s" fill="%s" stroke="none"/>'
                % (" ".join("%.1f,%.1f" % p for p in band_pts), BAND_FILL))
    hist_pts = " ".join("%.1f,%.1f" % (px(i), py(v))
                        for i, (_, v) in enumerate(history))
    fc_pairs = [(px(hlen - 1), py(history[-1][1]))] if history else []
    fc_pairs += [(px(hlen + k), py(forecast[k])) for k in range(len(forecast))]
    fc_pts = " ".join("%.1f,%.1f" % p for p in fc_pairs)
    dots = "".join(
        '<circle cx="%.1f" cy="%.1f" r="3" fill="%s"><title>%s: %s</title></circle>'
        % (px(hlen + k), py(forecast[k]), GREEN, _esc(future_labels[k]),
           _fmt(forecast[k]))
        for k in range(len(forecast)))
    step = max(1, n // 8)
    xlabels = "".join(
        '<text x="%.1f" y="%d" text-anchor="middle" fill="%s" font-size="9" '
        'font-family="Montserrat,Century Gothic,Segoe UI,sans-serif">%s</text>'
        % (px(i), height - 10, AXIS, _esc(combined[i][0]))
        for i in range(0, n, step))
    hist_line = ('<polyline fill="none" stroke="%s" stroke-width="2.5" points="%s"/>'
                 % (VIOLET, hist_pts)) if hist_pts else ""
    fc_line = ('<polyline fill="none" stroke="%s" stroke-width="2.5" '
               'stroke-dasharray="6 4" points="%s"/>' % (GREEN, fc_pts)) if fc_pts else ""
    return (
        '<svg viewBox="0 0 %d %d" width="100%%" role="img" '
        'aria-label="forecast chart" xmlns="http://www.w3.org/2000/svg">%s%s%s%s%s%s</svg>'
        % (_W, height, _axis_grid(x0, y0, x1, y1, vmax), band, hist_line,
           fc_line, dots, xlabels)
    )


def stock_status_colors():
    return [DANGER if share <= 100 else WARN if share <= 150 else OK for _, share in material_stock_pairs()]


def threshold_colors(values, low=0.34, mid=0.67):
    vmax = max(values) if values else 0
    out = []
    for v in values:
        if vmax <= 0:
            out.append(OK)
        else:
            frac = v / vmax
            out.append(DANGER if frac < low else WARN if frac < mid else OK)
    return out


def overview_charts():
    top = top_products_by_demand()
    mats = material_stock_pairs()
    mv = movement_totals()
    return {
        "demand": svg_line_chart(demand_series(), label="Units requested / week"),
        "production": svg_line_chart(production_series(), color=VIOLET,
                                     label="Units produced / week"),
        "movements": svg_bar_chart(list(mv.items()),
                                   colors=[OK, WARN, VIOLET, MAGENTA]),
        "top_products": svg_bar_chart(top,
                                      colors=threshold_colors([v for _, v in top])),
        "materials": svg_bar_chart(mats, colors=stock_status_colors(), value_suffix="% of its reorder level"),
        "categories": svg_bar_chart(category_breakdown(), colors=PALETTE),
    }


# ==========================================================================
#  Forecasting core (pure, never raises)
# ==========================================================================
def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _linfit(values):
    """Least-squares slope/intercept over index 0..n-1."""
    n = len(values)
    xs = list(range(n))
    mx, my = _mean(xs), _mean(values)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0:
        return 0.0, my
    slope = sum((xs[i] - mx) * (values[i] - my) for i in range(n)) / denom
    return slope, my - slope * mx


def _errors(actual, fitted):
    n = len(actual)
    if n == 0:
        return 0.0, 0.0
    mae = sum(abs(actual[i] - fitted[i]) for i in range(n)) / n
    pcts = [abs(actual[i] - fitted[i]) / actual[i] for i in range(n) if actual[i]]
    mape = (sum(pcts) / len(pcts) * 100.0) if pcts else 0.0
    return mae, mape


def _forecast_series(values, periods=PERIODS):
    """Pure heuristic forecast.  Never raises; always returns a dict with
    forecast/lower/upper (len == periods, clamped >= 0), model, mae, mape, n,
    low_data."""
    values = [_f(v) for v in values]
    n = len(values)
    if n == 0:
        return {"forecast": [0.0] * periods, "lower": [0.0] * periods,
                "upper": [0.0] * periods, "model": "naive-mean", "mae": 0.0,
                "mape": 0.0, "n": 0, "low_data": True}
    if n < 2:
        base = max(0.0, values[-1])
        return {"forecast": [base] * periods, "lower": [base] * periods,
                "upper": [base] * periods, "model": "naive-mean", "mae": 0.0,
                "mape": 0.0, "n": n, "low_data": True}

    # Candidate 1: naive mean
    mean = _mean(values)
    fit_mean = [mean] * n

    # Candidate 2: moving average (window up to 4)
    w = min(4, n)
    fit_ma = []
    for i in range(n):
        window = values[max(0, i - w):i] or values[:1]
        fit_ma.append(_mean(window))
    ma_next = _mean(values[-w:])

    # Candidate 3: linear trend
    slope, intercept = _linfit(values)
    fit_lin = [intercept + slope * i for i in range(n)]

    candidates = {
        "naive-mean": (fit_mean, [mean] * periods),
        "moving-average": (fit_ma, [ma_next] * periods),
        "linear-trend": (fit_lin, [intercept + slope * (n - 1 + k)
                                   for k in range(1, periods + 1)]),
    }
    scored = {}
    for name, (fitted, fut) in candidates.items():
        mae, mape = _errors(values, fitted)
        scored[name] = (mae, mape, fitted, fut)

    variance = sum((v - mean) ** 2 for v in values) / n
    if variance == 0:
        best = "naive-mean"
        model_label = "constant"
    else:
        # prefer lowest MAPE, break ties on MAE
        best = min(scored, key=lambda k: (scored[k][1], scored[k][0]))
        model_label = best

    mae, mape, fitted, fut = scored[best]
    resid = [values[i] - fitted[i] for i in range(n)]
    std = math.sqrt(sum(r * r for r in resid) / n) if n else 0.0
    band = Z * std
    forecast = [max(0.0, round(v, 6)) for v in fut]
    lower = [max(0.0, round(v - band, 6)) for v in fut]
    upper = [round(v + band, 6) for v in fut]
    return {"forecast": forecast, "lower": lower, "upper": upper,
            "model": model_label, "mae": round(mae, 3), "mape": round(mape, 1),
            "n": n, "low_data": n < 4}


def forecast_demand(product_id, periods=PERIODS):
    product = db.get("products", product_id)
    # Full weeks up to last week, so the forecast starts with this week.
    history = weekly_demand(product_id, full_weeks=True)
    values = [v for _, v in history]
    res = _forecast_series(values, periods)
    last_week = date.fromordinal(date.today().toordinal() - 7)
    future_labels = _next_week_labels(_week_label(last_week), periods)
    res.update({
        "product_id": product_id,
        "product_name": product.get("name") if product else "Product #%s" % product_id,
        "history": history,
        "future_labels": future_labels,
    })
    if res["n"] == 0:
        res["note"] = "No full week of sales yet — there is nothing to forecast from."
    elif res["low_data"]:
        res["note"] = ("Limited history (%d week%s) — treat the forecast as indicative."
                       % (res["n"], "" if res["n"] == 1 else "s"))
    else:
        res["note"] = ""
    return res


def next_week(card):
    """The forecast starts with this week, so next week is its second."""
    weeks = card["forecast"]
    return round(weeks[1] if len(weeks) > 1 else weeks[0] if weeks else 0)


def forecast_all_products(periods=PERIODS):
    """Products made now: an archived one has no demand to plan for."""
    cards = [forecast_demand(p["id"], periods) for p in services.active_products()]
    cards.sort(key=lambda c: sum(c["forecast"]), reverse=True)
    return cards


def forecast_cards_from(cards):
    """Shape already-computed forecast dicts for the analytics/forecast template."""
    out = []
    for c in cards:
        out.append({
            "product_name": c["product_name"],
            "chart": svg_forecast_chart(c["history"], c["future_labels"],
                                        c["forecast"], c["lower"], c["upper"]),
            "model": c["model"], "mae": c["mae"], "mape": c["mape"],
            "n": c["n"], "low_data": c["low_data"], "note": c["note"],
        })
    return out


def forecast_cards(periods=PERIODS):
    """Shaped for the analytics/forecast template."""
    return forecast_cards_from(forecast_all_products(periods))


def material_risk(periods=PERIODS):
    # forecast every product once, keep per-week list
    fc = {c["product_id"]: c["forecast"] for c in forecast_all_products(periods)}
    facts = services.RecipeFacts()
    used_by = {}
    for product_id, weekly in fc.items():
        for line in facts.lines(product_id):
            used_by.setdefault(line["material_id"], []).append(
                (product_id, sum(weekly) / periods, services.line_qty_per_unit(line, facts)[0]))
    rows = []
    for m in db.read("raw_materials"):
        per_week_total, unknown = 0.0, []
        for product_id, per_week, qpu in used_by.get(m["id"], []):
            if qpu is None:         # not known: the figures below are too low
                if per_week > 0:
                    unknown.append(facts.products[product_id].get("name"))
            else:
                per_week_total += qpu * per_week
        horizon = per_week_total * periods
        stock = _f(m.get("stock_qty"))
        reorder = _f(m.get("reorder_level"))
        weeks_to = (stock / per_week_total) if per_week_total > 1e-9 else None
        recommended = max(0.0, horizon + reorder - stock)
        if (weeks_to is not None and weeks_to <= 1) or (reorder > 0 and stock <= reorder):
            risk = "high"
        elif weeks_to is not None and weeks_to <= periods:
            risk = "medium"
        else:
            risk = "low"
        rows.append({
            "name": m.get("name"), "category": m.get("category"),
            "unit": m.get("unit"), "current_stock": round(stock, 3),
            "reorder_level": round(reorder, 3),
            "per_week_consumption": round(per_week_total, 3),
            "horizon_consumption": round(horizon, 3),
            "weeks_to_stockout": (round(weeks_to, 2) if weeks_to is not None else None),
            "recommended_reorder": round(recommended, 3) if services.is_purchasable(m) else 0.0,
            "risk": risk,
            # Products whose recipe doesn't say how much of it they take.
            "amount_needed": unknown,
        })
    order = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda r: (order[r["risk"]], -r["horizon_consumption"]))
    return rows


# ==========================================================================
#  Recommendations (AI insights)
# ==========================================================================
def reorder_recommendations(periods=PERIODS):
    out = []
    for r in material_risk(periods):
        if r["risk"] in ("high", "medium") and r["recommended_reorder"] > 0:
            when = ("may run low in ~%g weeks" % r["weeks_to_stockout"]
                    if r["weeks_to_stockout"] is not None
                    and r["current_stock"] > r["reorder_level"] else
                    "is at or below its reorder level" if r["reorder_level"] > 0 else "may run low soon")
            out.append({
                "type": "reorder", "severity": r["risk"], "subject": r["name"],
                "message": ("%s %s. Recommended reorder: %g %s."
                            % (r["name"], when, r["recommended_reorder"],
                               r["unit"] or "units")),
            })
    return out


def production_plan_suggestions(periods=PERIODS):
    """What to make next week: nothing while the stock covers the forecast,
    and never more than what is missing."""
    out = []
    for c in forecast_all_products(periods):
        product = db.get("products", c["product_id"])
        stock = _f(product.get("stock_qty")) if product else 0.0
        short = math.ceil(round(sum(c["forecast"]) - stock, 6))
        nxt = min(next_week(c), short)
        if nxt <= 0:
            continue
        out.append({
            "type": "production", "severity": "info", "subject": c["product_name"],
            "message": ("Based on recent demand, plan to produce ~%g units of %s next week (%g in stock)."
                        % (nxt, c["product_name"], round(stock, 1))),
        })
    return out


def stockout_overstock_predictions(periods=PERIODS):
    out = []
    for c in forecast_all_products(periods):
        product = db.get("products", c["product_id"])
        stock = _f(product.get("stock_qty")) if product else 0.0
        horizon_demand = sum(c["forecast"])
        if horizon_demand > stock and horizon_demand > 0:
            out.append({
                "type": "stockout", "severity": "high", "subject": c["product_name"],
                "message": ("%s may stock out within %d weeks — projected demand %g > %g in stock."
                            % (c["product_name"], periods, round(horizon_demand, 1),
                               round(stock, 1))),
            })
        elif stock > 0 and horizon_demand < stock * 0.25:
            out.append({
                "type": "overstock", "severity": "low", "subject": c["product_name"],
                "message": ("%s is slow moving — %g in stock vs only %g projected demand over %d weeks."
                            % (c["product_name"], round(stock, 1),
                               round(horizon_demand, 1), periods)),
            })
    return out


def sales_trend():
    out = []
    for p in services.active_products():
        hist = weekly_demand(p["id"], full_weeks=True)
        if len(hist) < 4:
            continue
        recent = sum(v for _, v in hist[-2:]) / 2
        prev = sum(v for _, v in hist[-4:-2]) / 2
        if prev <= 0:
            continue
        change = (recent - prev) / prev * 100
        if change >= 15:
            out.append({"type": "trend", "severity": "info", "subject": p.get("name"),
                        "message": "%s demand up %.0f%% recently — fast-moving item."
                        % (p.get("name"), change)})
        elif change <= -15:
            out.append({"type": "trend", "severity": "low", "subject": p.get("name"),
                        "message": "%s demand down %.0f%% recently — slow-moving item."
                        % (p.get("name"), abs(change))})
    return out


def anomaly_detection():
    out = []
    adjustments = db.read("inventory_adjustments")
    deltas = [abs(_f(a.get("delta"))) for a in adjustments]
    if len(deltas) >= 3:
        avg = _mean(deltas)
        for a in adjustments:
            if abs(_f(a.get("delta"))) > max(3 * avg, 1) and avg > 0:
                out.append({
                    "at": a.get("timestamp") or "",
                    "type": "anomaly", "severity": "high",
                    "subject": item_label(a.get("item_type"), a.get("item_id")),
                    "message": ("Unusual stock adjustment of %g for %s — please verify."
                                % (_f(a.get("delta")),
                                   item_label(a.get("item_type"), a.get("item_id")))),
                })
    # abnormally large single transactions
    txns = db.read("inventory_transactions")
    mags = [abs(_f(t.get("change_qty"))) for t in txns] or [0]
    avg_t = _mean(mags)
    for t in txns:
        if avg_t > 0 and abs(_f(t.get("change_qty"))) > 6 * avg_t:
            out.append({
                "at": t.get("timestamp") or "",
                "type": "anomaly", "severity": "medium",
                "subject": item_label(t.get("item_type"), t.get("item_id")),
                "message": ("Large %s movement of %g detected — verify the transaction."
                            % (t.get("txn_type"), _f(t.get("change_qty")))),
            })
    # The newest first; ``at`` was only for sorting.
    out.sort(key=lambda a: a.pop("at"), reverse=True)
    return out[:8]


def item_label(item_type, item_id):
    coll = "raw_materials" if item_type == "material" else "products"
    it = db.get(coll, item_id)
    return it.get("name") if it else "%s #%s" % (item_type, item_id)


def all_recommendations(periods=PERIODS):
    recs = (reorder_recommendations(periods) + production_plan_suggestions(periods)
            + stockout_overstock_predictions(periods) + sales_trend()
            + anomaly_detection())
    return recs


# ==========================================================================
#  Chatbot (keyword routing over live data)
# ==========================================================================
def _words(text):
    """Lower case, without punctuation, sizes written one way:
    'Pure Honey 1 Liter' -> 'pure honey 1l'."""
    text = re.sub(r"[^a-z0-9.]+", " ", (text or "").lower())
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = re.sub(r"(\d)\s*(?:liters?|litres?|l)\b", r"\1l", text)
    text = re.sub(r"(\d)\s*(ml|g|kg)\b", r"\1\2", text)
    return " ".join(text.split())


# Words of a question that are not (part of) a name.
_ASKING = set("""a about all am and any are at available best can current currently did do does down earlier ever
far find finished for from get give goods got had has have how i in inventory is item items know last left less
level list many material materials me month months more much my now number of on ones or our out overall
packed pieces piece please product products qty quantity raw reached reorder right sale sales say
see sell selling show sold so stock stocks stocked tell than that the their them there this to today total totals
type types until units unit up us was we week weeks were what whats which will with year yesterday you
january february march april may june july august september october november december""".split())


def _singular(text):
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in text.split())


def _means(word, name_word):
    """The same word, also in the plural, or a size without its unit:
    "powders" for "powder", "125" for "125g"."""
    return _singular(word) == _singular(name_word) or (
        word.replace(".", "").isdigit() and name_word in [word + u for u in ("g", "kg", "ml", "l")])


def _named(question, items):
    """The record a question names -> (record, similar records, the words that
    name nothing known).  The longest name wins, so "Ginger Powder" is not
    answered with "Ginger"; part of a name does when only one item has it."""
    asked = " %s " % _singular(_words(question))
    left = [w for w in _words(question).split() if w not in _ASKING and w != "s"]
    for it in sorted(items, key=lambda x: (-len(_words(x.get("name"))), not services.is_active(x))):
        if _words(it.get("name")) and " %s " % _singular(_words(it["name"])) in asked:
            # Not when the question holds more words of a name: "Honey Lemon
            # Ginger 300 mL" is not "Ginger".
            own = set(_words(it["name"]).split()) | {(it.get("unit") or "").lower()}
            names = [set(_words(x.get("name")).split()) for x in items]
            known = {w for name in names for w in name}
            # Loosely only the words of names like it: "ginger powders".
            near = {w for name in names if set(_words(it["name"]).split()) < name for w in name}
            if not any((w in known or any(_means(w, n) for n in near))
                       and not any(_means(w, n) for n in own) for w in left):
                return it, [], ""
            break
    if not left:
        return None, [], ""
    like = [it for it in items
            if all(any(_means(w, n) for n in _words(it.get("name")).split()) for w in left)]
    if len(like) == 1:
        return like[0], [], ""
    return None, like, " ".join(left)


def _not_known(similar, words):
    if similar:
        return "Which one do you mean: %s%s?" % (
            ", ".join(s["name"] for s in similar[:6]), " …" if len(similar) > 6 else "")
    return "I don't know a product or material called \"%s\". Use its name as on the stock list." % words


def _example_names():
    names = [n for n, v in top_products_by_demand(2) if n] or ["Pure Honey 250 mL"]
    return names[0], names[-1]


def chatbot_answer(question):
    q = str(question or "").lower().strip()
    if not q:
        return "Ask me about stock, low materials, sales, forecasts or reorders."

    def has(*words):
        """Whole words: "low" is not in "allow"."""
        return any(re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(w), q) for w in words)

    # low stock / reorder
    if has("low", "reorder", "reordered", "reordering", "run out", "running out", "restock"):
        lows = [m for m in db.read("raw_materials")
                if _f(m.get("reorder_level")) > 0
                and _f(m.get("stock_qty")) <= _f(m.get("reorder_level"))]
        soon = [r for r in reorder_recommendations()
                if r["subject"] not in {m.get("name") for m in lows}]
        lines = ["Materials at/below reorder level:"] if lows else \
            ["Good news — no materials are at or below their reorder level."]
        for m in lows:
            lines.append("• %s — %g %s (reorder at %g)"
                         % (m.get("name"), _f(m.get("stock_qty")), m.get("unit") or "",
                            _f(m.get("reorder_level"))))
        for r in soon[:5]:
            lines.append("↳ %s" % r["message"])
        return "\n".join(lines)

    # best-selling / top products
    if has("best", "best-selling", "bestselling", "top", "fast-moving", "fast moving", "popular"):
        top = top_products_by_demand()
        if not top or all(v == 0 for _, v in top):
            return "No sales demand recorded yet."
        return "Top products by demand:\n" + "\n".join(
            "• %s — %g units" % (n, v) for n, v in top if v > 0)

    # forecast / demand
    if has("forecast", "forecasts", "demand", "predict", "prediction", "next week", "next month"):
        cards = [c for c in forecast_all_products() if next_week(c) > 0]
        if not cards:
            return "No demand is expected: there were no sales in the last weeks to forecast from."
        lines = ["Demand forecast (the coming %d weeks):" % PERIODS]
        for c in cards[:6]:
            lines.append("• %s — ~%g units next week (%s model)"
                         % (c["product_name"], next_week(c), c["model"]))
        return "\n".join(lines)

    # production plan
    if has("produce", "production", "make", "manufacture"):
        plan = production_plan_suggestions()
        if not plan:
            if any(sum(c["forecast"]) > 0 for c in forecast_all_products()):
                return ("Nothing to produce for now: the stock on hand covers the demand "
                        "expected in the coming %d weeks." % PERIODS)
            return "No production suggestions — not enough demand history yet."
        return "Production suggestions:\n" + "\n".join("• " + p["message"] for p in plan)

    # sold
    if has("sold", "sales", "sell", "selling"):
        txns = [t for t in db.read("inventory_transactions")
                if t.get("item_type") == "product" and t.get("txn_type") == "sold"]
        covers = ("\nThat is what left stock through sales orders and stock releases since the start. "
                  "Uploaded platform sales are on the Sales Reports page.")
        product, similar, words = _named(q, db.read("products"))
        if words:
            return _not_known(similar, words)
        if product:
            units = sum(abs(_f(t.get("change_qty"))) for t in txns
                        if t.get("item_id") == product["id"])
            return "%s: %g units sold in total.%s" % (product.get("name"), units, covers)
        total = sum(abs(_f(t.get("change_qty"))) for t in txns)
        return "Total units sold across all products: %g.%s" % (total, covers)

    # stock of a named product/material
    if has("stock", "stocks", "how many", "how much", "available"):
        item, similar, words = _named(q, db.read("products") + db.read("raw_materials"))
        if item:
            return "%s: %g %s in stock." % (item.get("name"), _f(item.get("stock_qty")), item.get("unit") or "")
        if words:
            return _not_known(similar, words)
        return ("I track %d products and %d materials. Ask e.g. \"stock of %s\" "
                "or \"what's low in stock?\"."
                % (len(services.active_products()), len(db.read("raw_materials")), _example_names()[0]))

    # anomalies
    if has("anomaly", "anomalies", "unusual", "suspicious", "wrong"):
        anoms = anomaly_detection()
        if not anoms:
            return "No unusual inventory or sales activity detected."
        return "Possible anomalies:\n" + "\n".join("• " + a["message"] for a in anoms)

    return ("I can answer questions like:\n"
            "• What products are low in stock?\n"
            "• How many units of %s were sold?\n"
            "• What raw materials need to be reordered?\n"
            "• Show the best-selling products.\n"
            "• What's the demand forecast?" % _example_names()[1])
