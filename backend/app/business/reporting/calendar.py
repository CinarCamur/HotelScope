"""Hotel-local calendar arithmetic, including ambiguous or skipped midnight."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..errors import BusinessError, InvalidInput
from .contracts import Changes, ReportRequest, Window

DAY = timedelta(days=1)
TICK = timedelta(microseconds=1)


def local_day(instant, zone, window):
    day = instant.astimezone(zone).date()
    if not window.first_day <= day <= window.last_day:
        raise BusinessError("Inconsistent reporting calendar")
    return day


def _boundary(day, zone):
    wall = datetime.combine(day, time.min)
    early, late = sorted(wall.replace(tzinfo=zone, fold=i).astimezone(UTC) for i in (0, 1))
    if early.astimezone(zone).date() == day:
        return early
    # Gap spanning midnight. Find the transition itself, even for a skipped day.
    while late - early > TICK:
        middle = early + (late - early) // 2
        if middle.astimezone(zone).date() < day:
            early = middle
        else:
            late = middle
    return late


def windows(request: ReportRequest, timezone: str, observed: datetime):
    try:
        zone = ZoneInfo(timezone)
        today = observed.astimezone(zone).date()
        if request.period == "custom":
            first, last = request.start, request.end
            if last > today:
                raise InvalidInput()
        else:
            days = {"today": 1, "last_7": 7, "last_30": 30}[request.period]
            first, last = today - DAY * (days - 1), today

        start = _boundary(first, zone)
        stop = min(_boundary(last + DAY, zone), observed + TICK)
        periods = [Window(first_day=first, last_day=last, start=start, stop=stop)]
        if request.compare:
            prior = first - (last - first + DAY)
            periods.append(Window(first_day=prior, last_day=first - DAY,
                                  start=_boundary(prior, zone), stop=start))
        return zone, periods
    except (ZoneInfoNotFoundError, OverflowError, ValueError):
        raise InvalidInput() from None


def _counts(period):
    return dict(reviews=period.reviews.submitted, complaints=period.intake.complaints,
                cancellations=period.performance.cancellations, resolutions=period.performance.resolutions,
                reopenings=period.performance.reopenings, reactivations=period.performance.reactivations,
                attempts=period.analysis.attempts, predictions=period.analysis.predictions)


def _rates(period):
    p, c, ai = period.performance, period.critical, period.analysis
    rates = {"reopened_tickets": p.reopened_tickets}
    for key, metric in (("response", p.response_sla), ("staff", p.staff_sla),
                        ("critical_response", c.response), ("action", c.action),
                        ("final", c.final), ("original_final", c.original_final)):
        rates[key + "_compliance"] = metric.compliance
        rates[key + "_breach"] = metric.breach
    for key in ("escalation", "human_acceptance", "human_rejection", "correction",
                "department_correction", "severity_correction"):
        rates[key] = getattr(ai, key)
    return {k: v.percent for k, v in rates.items()}


def compare(current, previous):
    baseline = _counts(previous)
    delta = {key: value - baseline[key] for key, value in _counts(current).items()}
    rates = _rates(previous)
    return Changes(
        count_difference=delta,
        percent_change={k: 100 * v / baseline[k] if baseline[k] else None for k, v in delta.items()},
        percentage_points={k: v - rates[k] if v is not None and rates[k] is not None else None
                           for k, v in _rates(current).items()},
    )
