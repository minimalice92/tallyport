# SPDX-License-Identifier: Apache-2.0
"""Plain-word times and durations: "data as of 9:14 AM", never a raw timestamp."""

from __future__ import annotations

import datetime as dt
from typing import Final

from tallyport.ui.glossary import t

# Windows caps a tray tooltip (NOTIFYICONDATA.szTip) at 128 characters, terminator
# included (plan: How progress reaches the screen).
TOOLTIP_MAX: Final = 127


def parse_utc(text: str | None) -> dt.datetime | None:
    """A UTC ISO time from the database ('...Z' or with an offset), or None."""
    if not text:
        return None
    try:
        value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value


def clock_time(value: dt.datetime) -> str:
    """'9:14 AM' in local time, without a leading zero."""
    local = value.astimezone()
    hour = local.hour % 12 or 12
    suffix = "AM" if local.hour < 12 else "PM"  # glossary: ok (clock notation)
    return f"{hour}:{local.minute:02d} {suffix}"


def short_date(value: dt.date) -> str:
    """'Dec 14' this year, 'Dec 14, 2025' otherwise."""
    month = value.strftime("%b")
    return f"{month} {value.day}"


def when(value: dt.datetime | None, now: dt.datetime | None = None) -> str:
    """'9:14 AM' today, 'yesterday at 9:14 AM', or 'Dec 14 at 9:14 AM'."""
    if value is None:
        return t("time.never")
    now = (now or dt.datetime.now(dt.UTC)).astimezone()
    local = value.astimezone()
    time_text = clock_time(local)
    if local.date() == now.date():
        return t("time.today_at", time=time_text)
    if local.date() == now.date() - dt.timedelta(days=1):
        return t("time.yesterday_at", time=time_text)
    date_text = short_date(local.date())
    if local.year != now.year:
        date_text = f"{date_text}, {local.year}"
    return t("time.date_at", date=date_text, time=time_text)


def duration(seconds: float) -> str:
    """'40 seconds', '1 minute', '3 hours', '2 days': the largest whole unit."""
    s = max(0, round(seconds))
    if s < 60:
        return t("time.seconds", n=s)
    minutes = s // 60
    if minutes < 60:
        return t("time.minute") if minutes == 1 else t("time.minutes", n=minutes)
    hours = minutes // 60
    if hours < 48:
        return t("time.hour") if hours == 1 else t("time.hours", n=hours)
    days = hours // 24
    return t("time.day") if days == 1 else t("time.days", n=days)


def trim(text: str, limit: int = TOOLTIP_MAX) -> str:
    """Cut to `limit` characters with an ellipsis, for tray tooltips."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def percent(value: float) -> int:
    """Whole percent for labels; never 100 unless it is exactly 100."""
    whole = int(value)
    return 100 if value >= 100 else min(whole, 99)
