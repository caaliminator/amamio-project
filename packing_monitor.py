"""Packing Monitor: what is packed and what is not yet, and who packed it."""
from datetime import date, timedelta

from flask import Blueprint, render_template, request

import charts
import packing_service as svc
import platform_service
import services
from security import module_required

packing_monitor_bp = Blueprint("packing_monitor", __name__)

PACKED, NOT_PACKED = "Packed", "Not yet packed"
# What is left is a quiet grey; the platforms keep their own colour everywhere.
STATE_COLORS = {PACKED: "var(--plat-other)", NOT_PACKED: "var(--muted-2)"}
# Lazada and Walk-in are both green: they are never stacked side by side.
STACK_ORDER = ["Shopee", "TikTok", "Lazada", "VIP", "Walk-in"]
PERIODS = [("today", "Today"), ("week", "This week"), ("month", "This month"),
           ("year", "This year"), ("all", "All time")]


def _iso(value):
    try:
        return date.fromisoformat((value or "").strip()).isoformat()
    except ValueError:
        return ""


def _dates():
    """(period key, from, to).  Typed dates win over a period."""
    start, end = _iso(request.args.get("from")), _iso(request.args.get("to"))
    if start or end:
        return "", min(start, end) if start and end else start, max(start, end) if start and end else end
    today = date.today()
    key = request.args.get("period")
    first = {"today": today, "week": today - timedelta(days=today.weekday()),
             "month": today.replace(day=1), "year": today.replace(month=1, day=1)}
    if key == "all":
        return key, "", ""
    key = key if key in first else "month"
    return key, first[key].isoformat(), today.isoformat()


@packing_monitor_bp.route("/")
@module_required("packing_monitor")
def index():
    period, date_from, date_to = _dates()
    channel = request.args.get("channel")
    channel = channel if channel in services.PACKING_CHANNELS else ""
    channels = [channel] if channel else None
    m = svc.monitor(date_from, date_to, channels)
    packers = svc.top_packers(date_from, date_to, channels)
    days, weekly = svc.packed_per_day(date_from, date_to, channels)
    colors = {c: platform_service.PLATFORM_COLORS[c] for c in STACK_ORDER}
    state = [{"label": r["channel"], "net": r["ordered"],
              "by_platform": {PACKED: r["packed"], NOT_PACKED: r["not_packed"]}} for r in m["per_channel"]]
    return render_template(
        "packing_monitor/index.html", m=m, periods=PERIODS, period=period, date_from=date_from,
        date_to=date_to, channel=channel, channels=services.PACKING_CHANNELS, packers=packers,
        state_colors=STATE_COLORS, colors=colors, weekly=weekly, days=days, today=services.today_iso(),
        day_series=[c for c in STACK_ORDER if any(c in d["by_platform"] for d in days)],
        state_chart=charts.stacked_columns(state, [PACKED, NOT_PACKED], STATE_COLORS, money=False,
                                           label="Packed and not yet packed per platform")
        if m["total"]["ordered"] else "",
        packer_chart=charts.hbars(packers, "name", "qty", color=STATE_COLORS[PACKED], money=False,
                                  wide_labels=True),
        day_chart=charts.stacked_columns(days, STACK_ORDER, colors, money=False,
                                         label="Pieces packed per %s by platform" % ("week" if weekly else "day")))
