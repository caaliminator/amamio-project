"""Small server-rendered SVG charts for the reports.

Drawn to one set of rules: thin columns (max 24px) with a 4px rounded top
and a square base, a 2px card-coloured gap between stacked segments,
hairline solid gridlines, compact y-axis ticks, and every mark carrying a
``data-tip`` that the shared hover tooltip (static/js/app.js) shows.  Colour
belongs to the series (a platform keeps its colour everywhere); text always
uses the text colours, never the series colour.
"""
from datetime import date, timedelta

from markupsafe import Markup, escape

# Theme variables (static/css/style.css), so charts follow light / dark.
GRID = "var(--viz-grid)"
AXIS = "var(--viz-axis)"
MUTED = "var(--viz-text)"
OTHER = "var(--plat-other)"


def _nice_max(value, whole=False):
    """Round an axis maximum up to 1, 2, 2.5 or 5 x 10^n.  ``whole``: an axis
    of counts, whose quarters are whole numbers too."""
    if whole:
        step = 1
        while value > 4 * step:         # 1, 2, 5, 10, 20, 50 ...
            step = step * 5 // 2 if str(step)[0] == "2" else step * 2
        return 4.0 * step
    if value <= 0:
        return 1.0
    magnitude = 10 ** (len(str(int(value))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * magnitude:
            return step * magnitude
    return 10 * magnitude


def _compact(value):
    value = float(value)
    if abs(value) >= 1_000_000:
        return ("%.1fM" % (value / 1_000_000)).replace(".0M", "M")
    if abs(value) >= 1000:
        return ("%.1fK" % (value / 1000)).replace(".0K", "K")
    return "%g" % round(value, 1 if abs(value) >= 10 else 2)


def _peso(value):
    return "₱{:,.2f}".format(float(value or 0))


def _top_rounded_rect(x, y, w, h, r, fill, tip):
    """A column segment with rounded top corners and a square bottom."""
    r = min(r, w / 2.0, h)
    path = ("M{x0},{yb} L{x0},{yr} Q{x0},{yt} {xr0},{yt} L{xr1},{yt} "
            "Q{x1},{yt} {x1},{yr} L{x1},{yb} Z").format(
        x0=x, x1=x + w, yt=y, yb=y + h, yr=y + r, xr0=x + r, xr1=x + w - r)
    return ('<path d="%s" style="fill:%s" data-tip="%s" class="viz-mark"/>'
            % (path, fill, escape(tip)))


def _axis(width, height, left, right, top, bottom, peak, money, label):
    """The opening tag, gridlines and y ticks shared by the column charts."""
    plot_h = height - top - bottom
    out = ['<svg viewBox="0 0 %d %d" role="img" aria-label="%s" '
           'preserveAspectRatio="xMinYMin meet" class="viz">' % (width, height, escape(label))]
    for i in range(5):
        value = peak * i / 4.0
        y = top + plot_h - plot_h * value / peak
        out.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" style="stroke:%s" '
                   'stroke-width="1"/>' % (left, width - right, y, y,
                                           AXIS if i == 0 else GRID))
        out.append('<text x="%d" y="%.1f" text-anchor="end" font-size="11" '
                   'style="fill:%s" dominant-baseline="middle">%s</text>'
                   % (left - 8, y, MUTED, ("₱" if money else "") + _compact(value)))
    return out


def grouped_columns(groups, series, colors, height=260, money=True, label="Chart", unit=""):
    """Columns side by side, one per series, for each group.

    groups: [{"label", "values": {series: value or None}}]; a None value
    (not known) draws nothing and its tooltip says so."""
    if not groups:
        return Markup("")
    left, right, top, bottom = 56, 12, 14, 34
    longest = max(len(str(g["label"] or "")) for g in groups)
    need = max(46, 16 * len(series) + 22, min(80, 7.2 * longest + 8))
    width = max(820, left + right + need * len(groups))
    slot = min(110.0, (width - left - right) / float(len(groups)))
    plot_h = height - top - bottom
    peak = _nice_max(max(float(g["values"].get(s) or 0) for g in groups for s in series), whole=not money)
    bar_w = min(24.0, (slot * 0.62 - 2 * (len(series) - 1)) / len(series))
    fmt = _peso if money else (lambda v: "{:,g} {}".format(v, unit).strip())

    def said(value):
        return "not known" if value is None else fmt(value)

    out = _axis(width, height, left, right, top, bottom, peak, money, label)
    # Skip labels rather than let them run into each other.
    every = max(1, int(-(-(7.2 * longest + 8) // slot)))
    for i, g in enumerate(groups):
        start = left + slot * i
        # Hit target of the whole group first, so the columns stay on top.
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="transparent" '
                   'data-tip="%s" class="viz-hit"/>' % (start, top, slot, plot_h, escape(
                       "%s — %s" % (g["label"], ", ".join(
                           "%s %s" % (s.lower(), said(g["values"].get(s))) for s in series)))))
        x = start + (slot - bar_w * len(series) - 2 * (len(series) - 1)) / 2.0
        for s in series:
            value = float(g["values"].get(s) or 0)
            if value > 0:
                h = max(1.0, plot_h * value / peak)
                out.append(_top_rounded_rect(x, top + plot_h - h, bar_w, h, 4, colors.get(s, OTHER),
                                             "%s · %s: %s" % (g["label"], s, fmt(value))))
            x += bar_w + 2
        if i % every == 0:
            out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" '
                       'style="fill:%s">%s</text>' % (start + slot / 2.0, height - 12, MUTED,
                                                      escape(g["label"])))
    out.append("</svg>")
    return Markup("".join(out))


def paired_bars(rows, label_key, series, colors, unit=""):
    """Horizontal bars as HTML, one per series under each label, on one
    scale.  series: [(value key, name), ...]."""
    top = max([float(r.get(key) or 0) for r in rows for key, _ in series] or [0])
    if top <= 0:
        return Markup("")
    parts = ['<div class="bars bars-paired">']
    for r in rows:
        for n, (key, name) in enumerate(series):
            value = float(r.get(key) or 0)
            text = "{:,g} {}".format(round(value, 2), unit).strip()
            parts.append(
                '<div class="bar-row" data-tip="%s"><span class="bar-label" title="%s">%s</span>'
                '<span class="bar-track">%s</span><span class="bar-value">%s</span></div>'
                % (escape("%s · %s: %s" % (r[label_key], name, text)), escape(r[label_key]),
                   escape(r[label_key]) if n == 0 else "",
                   '<span class="bar-fill" style="width:%.1f%%;background:%s"></span>'
                   % (100.0 * value / top, colors[name]) if value > 0 else "", text))
    parts.append("</div>")
    return Markup("".join(parts))


def step_lines(points, colors, end, height=260, money=True, label="Chart"):
    """Values that hold until the next one (prices), as stepped lines on a
    time axis.  points: [{"date": ISO day, "note", "values": {series: value}}],
    oldest first; ``end``: the day the lines run to.  The last series drawn is
    the first of ``colors``, so it stays on top and carries the end label."""
    if not points:
        return Markup("")
    left, right, top, bottom, width = 64, 88, 18, 34, 820
    series = [s for s in colors if any(s in p["values"] for p in points)]
    days = [date.fromisoformat(p["date"][:10]) for p in points]
    first, last = days[0], max(days[-1], date.fromisoformat(end[:10]))
    span = max(1, (last - first).days)
    plot_w, plot_h = width - left - right, height - top - bottom
    peak = _nice_max(max(float(v or 0) for p in points for v in p["values"].values()))
    fmt = _peso if money else (lambda v: "{:,g}".format(v))

    def at(day):
        return left + plot_w * (day - first).days / float(span)

    def level(value):
        return top + plot_h - plot_h * float(value) / peak

    out = _axis(width, height, left, right, top, bottom, peak, money, label)
    marks = []
    for s in reversed(series):
        path, y = [], None
        for p, day in zip(points, days):
            if s not in p["values"]:
                continue
            x, y_new = at(day), level(p["values"][s])
            path.append("M%.1f,%.1f" % (x, y_new) if y is None else "H%.1f V%.1f" % (x, y_new))
            y = y_new
            marks.append('<circle cx="%.1f" cy="%.1f" r="4.5" style="fill:%s;stroke:var(--surface);'
                         'stroke-width:2" pointer-events="none"/>' % (x, y, colors[s]))
        out.append('<path d="%s H%.1f" fill="none" stroke-width="2" stroke-linejoin="round" '
                   'stroke-linecap="round" style="stroke:%s"/>' % (" ".join(path), at(last), colors[s]))
    out += marks
    value = next(p["values"][series[0]] for p in reversed(points) if series[0] in p["values"])
    out.append('<text x="%.1f" y="%.1f" font-size="12" font-weight="600" style="fill:var(--text)" '
               'dominant-baseline="middle">%s</text>' % (width - right + 8, level(value), fmt(value)))
    # One hit target per price, from its day to the next one's.
    for i, (p, day) in enumerate(zip(points, days)):
        x = at(day) - (6 if i == 0 else 0)
        stop = at(days[i + 1]) if i + 1 < len(days) else width - right + 6
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="transparent" '
                   'data-tip="%s" class="viz-hit"/>' % (x, top, max(6.0, stop - x), plot_h, escape(
                       "%s — %s%s" % (day.strftime("%d %b %Y"), ", ".join(
                           "%s %s" % (s.lower(), fmt(p["values"][s])) for s in series if s in p["values"]),
                           " · %s" % p["note"] if p.get("note") else ""))))
    # The first and last day, and as many in between as fit.
    ticks = min(5, span) or 1
    for i in range(ticks + 1):
        day = first + timedelta(days=round(span * i / float(ticks)))
        out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" style="fill:%s">%s</text>'
                   % (at(day), height - 12, MUTED, day.strftime("%d %b %y")))
    out.append("</svg>")
    return Markup("".join(out))


def stacked_columns(periods, series, colors, height=260, money=True, label="Net sales per period"):
    """periods: [{"label", "net", "by_platform": {series: value}}]
    series: ordered series names (fixed order, so colours never move)."""
    if not periods:
        return Markup("")
    left, right, top, bottom = 56, 12, 14, 34
    # A fixed drawing width: few periods keep thin columns rather than being
    # stretched; many periods get narrower slots (and a wider drawing).
    width = max(820, left + right + 22 * len(periods))
    slot = min(72.0, (width - left - right) / float(max(1, len(periods))))
    # Columns grow up from the zero line by what was sold; a series below zero
    # (more fees than sales) hangs under it.
    def side(p, sign):
        return sum(max(0.0, sign * p["by_platform"].get(s, 0.0)) for s in series)
    low = max(side(p, -1) for p in periods)
    peak = _nice_max(max([side(p, 1) for p in periods] + [low / 2.0]), whole=not money)
    plot_h = (height - top - bottom) * peak / (peak + low)
    bar_w = min(24.0, slot * 0.6)
    fmt = _peso if money else (lambda v: "%g" % v)

    out = _axis(width, height, left, right, top, height - top - plot_h, peak, money, label)
    if low:
        out.append('<text x="%d" y="%d" text-anchor="end" font-size="11" style="fill:%s">%s</text>'
                   % (left - 8, height - bottom, MUTED, "−" + ("₱" if money else "") + _compact(low)))
    # Label every period when they fit, otherwise every n-th.
    every = max(1, int(len(periods) / max(1, (width - left) / 70.0)) + 1)
    for i, p in enumerate(periods):
        cx = left + slot * i + slot / 2.0
        x = cx - bar_w / 2.0
        y_cursor = top + plot_h
        stack = [(s, p["by_platform"].get(s, 0.0)) for s in series
                 if p["by_platform"].get(s, 0.0) > 0]
        for j, (name, value) in enumerate(stack):
            h = plot_h * value / peak
            is_top = j == len(stack) - 1
            gap = 0 if j == 0 else 2          # surface gap between segments
            seg_h = max(0.0, h - gap)
            y = y_cursor - h
            tip = "%s · %s: %s" % (p["label"], name, fmt(value))
            if is_top:
                out.append(_top_rounded_rect(x, y, bar_w, seg_h, 4,
                                             colors.get(name, OTHER), tip))
            else:
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
                           'style="fill:%s" data-tip="%s" class="viz-mark"/>'
                           % (x, y, bar_w, seg_h, colors.get(name, OTHER),
                              escape(tip)))
            y_cursor -= h
        y_cursor = top + plot_h
        for name in series:
            value = p["by_platform"].get(name, 0.0)
            if value < 0:
                h = plot_h * -value / peak
                out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" style="fill:%s" data-tip="%s" '
                           'class="viz-mark"/>' % (x, y_cursor, bar_w, max(1.0, h - 2), colors.get(name, OTHER),
                                                   escape("%s · %s: %s" % (p["label"], name, fmt(value)))))
                y_cursor += h
        # Whole-column hit target, larger than the mark, with the total.
        out.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="transparent" '
                   'data-tip="%s" class="viz-hit"/>'
                   % (left + slot * i, top, slot, height - top - bottom,
                      escape("%s — total %s" % (p["label"], fmt(p["net"])))))
        if i % every == 0:
            out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" '
                       'style="fill:%s">%s</text>' % (cx, height - 12, MUTED,
                                                escape(p["label"])))
    out.append("</svg>")
    return Markup("".join(out))


def hbars(rows, label_key, value_key, color_key=None, color="var(--gold)",
          money=True, limit=10, wide_labels=False):
    """Horizontal bars as HTML (label · bar · value), one colour per row
    when ``color_key`` is given, else a single colour."""
    rows = [r for r in rows if float(r.get(value_key) or 0) > 0][:limit]
    if not rows:
        return Markup("")
    top = max(float(r[value_key]) for r in rows)
    fmt = _peso if money else (lambda v: "{:,.0f}".format(v))
    parts = ['<div class="bars%s">' % (" bars-wide" if wide_labels else "")]
    for r in rows:
        value = float(r[value_key])
        fill = r.get(color_key) if color_key else color
        parts.append(
            '<div class="bar-row" data-tip="%s"><span class="bar-label" title="%s">%s</span>'
            '<span class="bar-track"><span class="bar-fill" style="width:%.1f%%;'
            'background:%s"></span></span><span class="bar-value">%s</span></div>'
            % (escape("%s: %s" % (r[label_key], fmt(value))), escape(r[label_key]),
               escape(r[label_key]), 100.0 * value / top, fill, fmt(value)))
    parts.append("</div>")
    return Markup("".join(parts))
