"""Contratos fechados para as ferramentas gerais de leitura CON-01."""
from dataclasses import dataclass
from datetime import date
from typing import Any
import re

from src.query.dates import TEMPORAL_FILTERS
from src.query.status import status_filter

RESOURCES = frozenset({"ticket"})
LIST_FILTERS = frozenset({"status", "category_id", "assignee_id", "date_from", "date_to", "date_event", "month", "period"})
STAT_METRICS = frozenset({"count", "by_category", "by_assignee"})
DATE_EVENTS = frozenset({"date", "date_solve", "date_close"})
MAX_LIMIT = 100
MAX_PERIOD_DAYS = 366

class QueryContractError(ValueError):
    """Argumento fora do contrato da ferramenta."""

class QueryAmbiguousError(ValueError):
    """Nome informado corresponde a mais de uma entidade."""

@dataclass(frozen=True)
class DetailQuery:
    resource: str
    id: int

    @classmethod
    def parse(cls, value: Any):
        _exact_keys(value, {"resource", "id"})
        if value["resource"] != "ticket": raise QueryContractError("resource inválido")
        if type(value["id"]) is not int or value["id"] <= 0: raise QueryContractError("id deve ser inteiro positivo")
        return cls(value["resource"], value["id"])

@dataclass(frozen=True)
class ListQuery:
    resource: str
    filters: dict
    limit: int = 50
    offset: int = 0

    @classmethod
    def parse(cls, value: Any):
        _exact_keys(value, {"resource", "filters", "limit", "offset"}, {"resource", "filters"})
        if value["resource"] != "ticket": raise QueryContractError("resource inválido")
        filters = value["filters"]
        if not isinstance(filters, dict) or set(filters) - LIST_FILTERS: raise QueryContractError("filtros inválidos")
        filters = dict(filters)
        if "status" in filters:
            try:
                filters["status"] = status_filter(filters["status"])
            except ValueError as exc:
                raise QueryContractError(str(exc)) from None
        for key in ("category_id", "assignee_id"):
            if key in filters:
                item = filters[key]
                if not ((type(item) is int and item > 0) or (isinstance(item, str) and item.strip() and len(item) <= 120)):
                    raise QueryContractError(f"{key} deve ser ID positivo ou nome válido")
        for key, pattern in (("date_from", r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
                             ("date_to", r"[0-9]{4}-[0-9]{2}-[0-9]{2}"),
                             ("month", r"[0-9]{4}-[0-9]{2}")):
            if key not in filters:
                continue
            raw = filters[key]
            try:
                if isinstance(raw, str) and re.fullmatch(pattern, raw):
                    raw = date.fromisoformat(raw + "-01" if key == "month" else raw)
                if (type(raw) is not date or (key == "month" and raw.day != 1)
                        or (key == "month" and raw.year == 9999 and raw.month == 12)
                        or (key == "date_to" and raw == date.max)):
                    raise ValueError
            except ValueError:
                expected = "YYYY-MM" if key == "month" else "YYYY-MM-DD"
                raise QueryContractError(f"{key} deve ser {expected} válido") from None
            filters[key] = raw
        if "period" in filters and filters["period"] != "last_60_days":
            raise QueryContractError("period inválido")
        if (sum(key in filters for key in ("month", "period"))
                + bool({"date_from", "date_to"}.intersection(filters)) > 1):
            raise QueryContractError("use somente um tipo de período")
        if "date_event" in filters and (
            not isinstance(filters["date_event"], str) or filters["date_event"] not in DATE_EVENTS
        ):
            raise QueryContractError("date_event inválido")
        if TEMPORAL_FILTERS.intersection(filters) and "date_event" not in filters:
            raise QueryContractError("date_event é obrigatório para período")
        if "date_from" in filters and "date_to" in filters:
            days = (filters["date_to"] - filters["date_from"]).days
            if days < 0:
                raise QueryContractError("período invertido")
            if days > MAX_PERIOD_DAYS:
                raise QueryContractError("a diferença entre as datas excede 366 dias")
        limit, offset = value.get("limit", 50), value.get("offset", 0)
        if type(limit) is not int or not 1 <= limit <= MAX_LIMIT: raise QueryContractError("limit deve estar entre 1 e 100")
        if type(offset) is not int or offset < 0: raise QueryContractError("offset deve ser inteiro não negativo")
        return cls(value["resource"], filters, limit, offset)

@dataclass(frozen=True)
class StatisticsQuery:
    resource: str
    metric: str
    filters: dict

    @classmethod
    def parse(cls, value: Any):
        _exact_keys(value, {"resource", "metric", "filters"}, {"resource", "metric", "filters"})
        if value["resource"] != "ticket": raise QueryContractError("resource inválido")
        if not isinstance(value["metric"], str) or value["metric"] not in STAT_METRICS: raise QueryContractError("metric inválida")
        query = ListQuery.parse({"resource": value["resource"], "filters": value["filters"]})
        return cls(query.resource, value["metric"], query.filters)


def _exact_keys(value, allowed, required=None):
    if not isinstance(value, dict): raise QueryContractError("argumentos devem ser objeto")
    required = allowed if required is None else required
    if set(value) - allowed or required - set(value): raise QueryContractError("campos ausentes ou não permitidos")
