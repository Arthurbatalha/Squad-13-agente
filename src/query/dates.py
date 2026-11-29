"""Períodos no fuso da aplicação e comparação de instantes em UTC."""
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

TEMPORAL_FILTERS = frozenset({"date_from", "date_to", "month", "period"})


def utc_now():
    return datetime.now(UTC)


@dataclass(frozen=True)
class QueryPeriod:
    event: str
    start: datetime | None
    end: datetime | None
    timezone: str
    reference: datetime

    def metadata(self):
        return {
            "event": self.event,
            "start_inclusive": self.start.isoformat() if self.start else None,
            "end_exclusive": self.end.isoformat() if self.end else None,
            "timezone": self.timezone,
            "reference": self.reference.isoformat(),
        }


@dataclass(frozen=True)
class DatePolicy:
    timezone: ZoneInfo = ZoneInfo("America/Fortaleza")
    source_timezone: ZoneInfo | None = None

    def window(self, filters, reference):
        if not TEMPORAL_FILTERS.intersection(filters):
            return None

        def midnight(day):
            return datetime.combine(day, time.min, self.timezone).astimezone(UTC)

        start = end = None
        if "period" in filters:
            start, end = reference - timedelta(days=60), reference
        elif "month" in filters:
            first = filters["month"]
            next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
            start, end = midnight(first), midnight(next_month)
        else:
            if "date_from" in filters:
                start = midnight(filters["date_from"])
            if "date_to" in filters:
                end = midnight(filters["date_to"] + timedelta(days=1))
        return QueryPeriod(filters["date_event"], start, end, self.timezone.key, reference)

    def matches(self, raw, period):
        if raw is None:
            return False
        if not isinstance(raw, str):
            raise ValueError("data GLPI inválida")
        instant = datetime.fromisoformat(raw)
        if instant.utcoffset() is None:
            if self.source_timezone is None:
                raise ValueError("data GLPI sem offset exige GLPI_SOURCE_TIMEZONE")
            first = instant.replace(tzinfo=self.source_timezone, fold=0)
            second = instant.replace(tzinfo=self.source_timezone, fold=1)
            if first.utcoffset() != second.utcoffset():
                raise ValueError("data GLPI local ambígua ou inexistente")
            instant = first
        instant = instant.astimezone(UTC)
        return ((period.start is None or instant >= period.start)
                and (period.end is None or instant < period.end))
