from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.query.contracts import ListQuery, QueryContractError, StatisticsQuery
from src.query.dates import DatePolicy

NOW = datetime(2026, 1, 15, 12, tzinfo=UTC)


def window(**filters):
    query = ListQuery.parse({"resource": "ticket", "filters": {"date_event": "date", **filters}})
    return DatePolicy().window(query.filters, NOW)


def test_contracts_share_normalization():
    args = {"resource": "ticket", "filters": {
        "date_event": "date_solve", "date_from": "2024-02-01", "date_to": "2024-02-29",
        "status": ["Solucionado", 5],
    }}
    selected = StatisticsQuery.parse({**args, "metric": "count"}).filters
    assert selected == ListQuery.parse(args).filters
    assert selected["date_from"] == date(2024, 2, 1)
    assert selected["date_to"] == date(2024, 2, 29)
    assert selected["status"] == [5]


@pytest.mark.parametrize("filters", [
    {"month": "2026-02", "date_from": "2026-01-01"},
    {"month": "2026-13"}, {"period": "last_30_days"},
    {"date_from": "20260101"}, {"date_to": "9999-12-31"},
    {"date_from": "2024-01-01", "date_to": "2025-01-02"},
])
def test_invalid_periods(filters):
    with pytest.raises(QueryContractError):
        window(**filters)


def test_fortaleza_boundary_and_equivalent_offsets():
    period = window(date_from="2026-01-01", date_to="2026-01-01")
    policy = DatePolicy()
    assert not policy.matches("2026-01-01T02:59:59Z", period)
    assert policy.matches("2026-01-01T03:00:00Z", period)
    assert policy.matches("2026-01-01T00:00:00-03:00", period)
    assert policy.matches("2026-01-02T02:59:59Z", period)
    assert not policy.matches("2026-01-02T03:00:00Z", period)
    assert period.metadata() == {
        "event": "date", "start_inclusive": "2026-01-01T03:00:00+00:00",
        "end_exclusive": "2026-01-02T03:00:00+00:00",
        "timezone": "America/Fortaleza", "reference": NOW.isoformat(),
    }


@pytest.mark.parametrize(("month", "last", "next_day"), [
    ("2024-02", "2024-02-29", "2024-03-01"),
    ("2025-02", "2025-02-28", "2025-03-01"),
    ("2025-12", "2025-12-31", "2026-01-01"),
])
def test_month_limits(month, last, next_day):
    period = window(month=month)
    policy = DatePolicy()
    assert policy.matches(last + "T23:59:59-03:00", period)
    assert not policy.matches(next_day + "T00:00:00-03:00", period)


def test_rolling_window_edges():
    period = window(period="last_60_days")
    start = NOW - timedelta(days=60)
    policy = DatePolicy()
    assert not policy.matches((start - timedelta(microseconds=1)).isoformat(), period)
    assert policy.matches(start.isoformat(), period)
    assert policy.matches((NOW - timedelta(microseconds=1)).isoformat(), period)
    assert not policy.matches(NOW.isoformat(), period)


def test_naive_timestamp_requires_configured_source_and_missing_event_is_excluded():
    period = window(date_to="2026-01-01")
    with pytest.raises(ValueError, match="GLPI_SOURCE_TIMEZONE"):
        DatePolicy().matches("2026-01-01 23:59:00", period)
    configured = DatePolicy(source_timezone=ZoneInfo("America/Fortaleza"))
    assert configured.matches("2026-01-01 23:59:00", period)
    assert not configured.matches(None, period)
    with pytest.raises(ValueError):
        configured.matches("invalid", period)
