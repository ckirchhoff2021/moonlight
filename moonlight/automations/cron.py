"""Zero-dependency 5-field local-timezone Cron parser and next-run calculator for Automations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

ScheduleKind = Literal["cron", "interval", "once"]

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DOW_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

_DOW_LABELS: dict[int, str] = {
    0: "Sun",
    1: "Mon",
    2: "Tue",
    3: "Wed",
    4: "Thu",
    5: "Fri",
    6: "Sat",
}


@dataclass(frozen=True, slots=True)
class CronSchedule:
    """Parsed 5-field cron schedule (minute, hour, day-of-month, month, day-of-week)."""

    expr: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0=Sun .. 6=Sat
    day_wildcard: bool
    weekday_wildcard: bool

    def matches(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes:
            return False
        if dt.hour not in self.hours:
            return False
        if dt.month not in self.months:
            return False
        # Convert Python weekday (0=Mon..6=Sun) to cron weekday (0=Sun..6=Sat)
        cron_dow = (dt.weekday() + 1) % 7
        day_match = dt.day in self.days
        dow_match = cron_dow in self.weekdays
        if not self.day_wildcard and not self.weekday_wildcard:
            return day_match or dow_match
        return day_match and dow_match

    def next_after(self, after: datetime) -> datetime:
        """Return next local-timezone datetime strictly after `after` matching this cron."""
        local_tz = after.tzinfo or datetime.now().astimezone().tzinfo
        cur = after.astimezone(local_tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = cur + timedelta(days=366 * 4)

        while cur < limit:
            if cur.month not in self.months:
                next_month = cur.month + 1
                year = cur.year
                if next_month > 12:
                    next_month = 1
                    year += 1
                cur = cur.replace(year=year, month=next_month, day=1, hour=0, minute=0)
                continue

            cron_dow = (cur.weekday() + 1) % 7
            day_ok = cur.day in self.days
            dow_ok = cron_dow in self.weekdays
            date_matches = (
                (day_ok or dow_ok)
                if (not self.day_wildcard and not self.weekday_wildcard)
                else (day_ok and dow_ok)
            )
            if not date_matches:
                cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
                continue

            if cur.hour not in self.hours:
                cur = (cur + timedelta(hours=1)).replace(minute=0)
                continue

            if cur.minute not in self.minutes:
                cur += timedelta(minutes=1)
                continue

            return cur

        raise ValueError(f"Cron expression has no trigger within 4 years: {self.expr!r}")


def _parse_atom(
    token: str,
    *,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None = None,
    wrap_seven_to_zero: bool = False,
) -> int:
    clean = token.strip().lower()
    if names and clean in names:
        return names[clean]
    if not clean.isdigit():
        raise ValueError(f"Invalid cron token: {token!r}")
    val = int(clean)
    if wrap_seven_to_zero and val == 7:
        val = 0
    if val < min_val or val > max_val:
        raise ValueError(f"Cron value {val} out of range [{min_val}, {max_val}]")
    return val


def _parse_field(
    raw: str,
    *,
    min_val: int,
    max_val: int,
    names: dict[str, int] | None = None,
    wrap_seven_to_zero: bool = False,
) -> tuple[frozenset[int], bool]:
    text = raw.strip()
    if not text:
        raise ValueError("Empty cron field")
    is_wildcard = text == "*"
    values: set[int] = set()

    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Invalid empty list item in cron field: {raw!r}")

        step = 1
        base = part
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1].strip().isdigit():
                raise ValueError(f"Invalid step in cron field: {part!r}")
            base = pieces[0].strip()
            step = int(pieces[1].strip())
            if step <= 0:
                raise ValueError(f"Cron step must be > 0: {part!r}")

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid range in cron field: {part!r}")
            start = _parse_atom(
                bounds[0],
                min_val=min_val,
                max_val=max_val,
                names=names,
                wrap_seven_to_zero=wrap_seven_to_zero,
            )
            end = _parse_atom(
                bounds[1],
                min_val=min_val,
                max_val=max_val,
                names=names,
                wrap_seven_to_zero=wrap_seven_to_zero,
            )
            if start > end:
                raise ValueError(f"Cron range start > end: {part!r}")
        else:
            start = _parse_atom(
                base,
                min_val=min_val,
                max_val=max_val,
                names=names,
                wrap_seven_to_zero=wrap_seven_to_zero,
            )
            end = max_val if "/" in part else start

        for v in range(start, end + 1, step):
            values.add(0 if (wrap_seven_to_zero and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field matched no values: {raw!r}")
    return frozenset(values), is_wildcard


def parse_cron(expr: str) -> CronSchedule:
    """Parse a standard 5-field cron expression (`min hour dom month dow`)."""
    cleaned = " ".join((expr or "").strip().split())
    parts = cleaned.split(" ")
    if len(parts) != 5:
        raise ValueError(
            f"Cron expression must have exactly 5 fields (min hour dom month dow), got: {expr!r}"
        )
    minutes, _ = _parse_field(parts[0], min_val=0, max_val=59)
    hours, _ = _parse_field(parts[1], min_val=0, max_val=23)
    days, day_wildcard = _parse_field(parts[2], min_val=1, max_val=31)
    months, _ = _parse_field(parts[3], min_val=1, max_val=12, names=_MONTH_NAMES)
    weekdays, dow_wildcard = _parse_field(
        parts[4],
        min_val=0,
        max_val=6,
        names=_DOW_NAMES,
        wrap_seven_to_zero=True,
    )
    return CronSchedule(
        expr=cleaned,
        minutes=minutes,
        hours=hours,
        days=days,
        months=months,
        weekdays=weekdays,
        day_wildcard=day_wildcard,
        weekday_wildcard=dow_wildcard,
    )


def _parse_iso_datetime(raw: str) -> datetime:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        dt = dt.replace(tzinfo=local_tz)
    return dt


def compute_next_run_iso(
    *,
    schedule_kind: ScheduleKind,
    cron_expr: str = "",
    interval_minutes: int | None = None,
    run_at: str | None = None,
    after: datetime | None = None,
    enabled: bool = True,
) -> str | None:
    """Compute the next run UTC ISO timestamp for a schedule definition."""
    if not enabled:
        return None
    now = after or datetime.now().astimezone()

    if schedule_kind == "cron":
        sched = parse_cron(cron_expr)
        nxt = sched.next_after(now)
        return nxt.astimezone(UTC).isoformat()

    if schedule_kind == "interval":
        mins = int(interval_minutes or 0)
        if mins < 1 or mins > 60 * 24 * 30:
            raise ValueError("interval_minutes must be between 1 and 43200")
        nxt = now + timedelta(minutes=mins)
        return nxt.astimezone(UTC).isoformat()

    if schedule_kind == "once":
        if not run_at or not run_at.strip():
            raise ValueError("run_at ISO datetime is required for one-time automations")
        target = _parse_iso_datetime(run_at)
        return target.astimezone(UTC).isoformat()

    raise ValueError(f"Unsupported schedule_kind: {schedule_kind!r}")


def preview_next_runs(
    *,
    schedule_kind: ScheduleKind,
    cron_expr: str = "",
    interval_minutes: int | None = None,
    run_at: str | None = None,
    count: int = 3,
    after: datetime | None = None,
) -> list[str]:
    """Return the next `count` trigger times as UTC ISO timestamps."""
    count = max(1, min(count, 10))
    now = after or datetime.now().astimezone()
    out: list[str] = []

    if schedule_kind == "once":
        nxt = compute_next_run_iso(
            schedule_kind="once",
            run_at=run_at,
            after=now,
            enabled=True,
        )
        return [nxt] if nxt else []

    if schedule_kind == "interval":
        mins = int(interval_minutes or 0)
        if mins < 1:
            raise ValueError("interval_minutes must be >= 1")
        cur = now
        for _ in range(count):
            cur = cur + timedelta(minutes=mins)
            out.append(cur.astimezone(UTC).isoformat())
        return out

    sched = parse_cron(cron_expr)
    cur = now
    for _ in range(count):
        cur = sched.next_after(cur)
        out.append(cur.astimezone(UTC).isoformat())
    return out


def describe_schedule(
    *,
    schedule_kind: ScheduleKind,
    cron_expr: str = "",
    interval_minutes: int | None = None,
    run_at: str | None = None,
) -> str:
    """Return a concise human-readable English description of a schedule."""
    if schedule_kind == "interval":
        mins = int(interval_minutes or 0)
        if mins == 60:
            return "Every hour"
        if mins > 60 and mins % 60 == 0:
            hours = mins // 60
            return f"Every {hours} hours"
        return f"Every {mins} min"

    if schedule_kind == "once":
        if not run_at:
            return "One-time"
        try:
            dt = _parse_iso_datetime(run_at).astimezone()
            return f"Once at {dt.strftime('%Y-%m-%d %H:%M')}"
        except ValueError:
            return f"Once at {run_at}"

    # Cron friendly phrasing
    parts = " ".join((cron_expr or "").strip().split()).split(" ")
    if len(parts) != 5:
        return cron_expr or "Custom cron"
    m_s, h_s, dom_s, mon_s, dow_s = parts
    if m_s.startswith("*/") and h_s == "*" and dom_s == "*" and mon_s == "*" and dow_s == "*":
        return f"Every {m_s[2:]} min"
    if m_s.isdigit() and h_s.startswith("*/") and dom_s == "*" and mon_s == "*" and dow_s == "*":
        return f"Every {h_s[2:]} hours at :{int(m_s):02d}"
    if m_s.isdigit() and h_s.isdigit() and dom_s == "*" and mon_s == "*":
        hhmm = f"{int(h_s):02d}:{int(m_s):02d}"
        if dow_s == "*":
            return f"Daily at {hhmm}"
        if dow_s in {"1-5", "mon-fri"}:
            return f"Weekdays at {hhmm}"
        if dow_s in {"0,6", "6,0", "sat,sun"}:
            return f"Weekends at {hhmm}"
        try:
            parsed = parse_cron(cron_expr)
            days = ", ".join(_DOW_LABELS[d] for d in sorted(parsed.weekdays))
            return f"{days} at {hhmm}"
        except ValueError:
            pass
    return f"Cron: {cron_expr}"
