"""Serviços de leitura CON-01 e CON-04: detalhe, listagem e estatísticas."""
from collections import Counter
from datetime import UTC, date
import requests
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.glpi_integration.GLPI_Client import GLPIProtocolError
from src.config import load_settings

from src.authorization import projections
from src.authorization.policies import AccessDenied
from src.query.contracts import DetailQuery, ListQuery, StatisticsQuery
from src.query.resolver import assignees, category, resolve_id
from src.query.dates import DatePolicy, utc_now
from src.query.status import status_code

TOOL_NAMES = {"detail": "query_detail", "list": "query_list", "statistics": "query_statistics"}

_READ_ERRORS = (requests.RequestException, GLPIProtocolError, OSError, ValueError, TypeError, KeyError)


class QueryService:
    def __init__(self, authorization, *, dates=None, clock=utc_now):
        self.authorization = authorization
        if dates is None:
            settings = load_settings()
            dates = DatePolicy(settings.timezone, settings.glpi_source_timezone)
        self.dates = dates
        self.clock = clock

    def _records(self, principal, operation):
        self.authorization.authorize_tool(principal, TOOL_NAMES[operation])
        return self.authorization._authorized(principal)

    @staticmethod
    def _scope(principal):
        """Alcance explícito (Decisão 1/6): cliente vê só os seus; staff, o conjunto autorizado."""
        return "own" if getattr(principal, "role", None) == "client" else "global"

    @staticmethod
    def _envelope(operation, data, *, filters=None, scope="authorized", status="success",
                  complete=True, period=None, reference=None):
        return {"status": status, "operation": operation, "scope": scope, "data": data,
                "filters_applied": {key: (value.strftime("%Y-%m") if key == "month" else value.isoformat())
                                    if isinstance(value, date) else value
                                    for key, value in (filters or {}).items()}, "completeness": {"complete": complete},
                "generated_at": (reference or utc_now()).isoformat(),
                **({"period": period.metadata()} if period else {})}

    def detail(self, principal, arguments):
        q = DetailQuery.parse(arguments)
        try:
            records = self._records(principal, "detail")
            ticket = next((t for t in records if t.get("id") == q.id), None)
            if ticket is None:
                return self._envelope("query_detail", None, status="access_denied", scope=self._scope(principal))
            timeline = self.authorization._timeline(q.id)
            result = projections.project_original(principal, ticket, timeline)
            # CON-05: todos os técnicos (assigned/User) ou ausência explícita.
            # Só id e nome, os mesmos de `assigned_to`; nada além disso.
            technicians = assignees(ticket)
            result["assignees"] = [{"id": m["id"], "name": m.get("name")} for m in technicians]
            result["assignee_status"] = "assigned" if technicians else "unassigned"
        except AccessDenied:
            raise
        except _READ_ERRORS:
            return self._envelope("query_detail", None, status="query_failed", complete=False, scope=self._scope(principal))
        return self._envelope("query_detail", result, scope=self._scope(principal))

    def _select(self, principal, operation, filters):
        reference = self.clock()
        if reference.utcoffset() is None:
            raise ValueError("o relógio da consulta deve fornecer offset")
        reference = reference.astimezone(UTC)
        try:
            records = self._records(principal, operation)
        except AccessDenied:
            raise
        except _READ_ERRORS:
            return self._envelope(TOOL_NAMES[operation], None, status="query_failed",
                                  complete=False, reference=reference, scope=self._scope(principal))

        filters = dict(filters)
        if records:
            for key in ("category_id", "assignee_id"):
                if key in filters and type(filters[key]) is not int:
                    filters[key] = resolve_id(records, key, filters[key])

        period = None
        try:
            period = self.dates.window(filters, reference)
            selected = [ticket for ticket in records if self._matches(ticket, filters, period)]
        except (ValueError, OverflowError):
            return self._envelope(TOOL_NAMES[operation], None, filters=filters,
                                  status="query_failed", complete=False, period=period,
                                  reference=reference, scope=self._scope(principal))
        return selected, filters, period, reference

    def list(self, principal, arguments):
        query = ListQuery.parse(arguments)
        selection = self._select(principal, "list", query.filters)
        if isinstance(selection, dict):
            return selection
        records, filters, period, reference = selection
        if not records:
            return self._envelope("query_list", [], filters=filters, status="empty",
                                  period=period, reference=reference, scope=self._scope(principal))
        # Ordem estável por ID: a paginação de saída não depende da ordem da API.
        records = sorted(records, key=lambda ticket: ticket["id"])
        page = records[query.offset:query.offset + query.limit]
        data = {"records": [projections.project_summary(ticket) for ticket in page],
                "total_matching": len(records), "limit": query.limit, "offset": query.offset}
        return self._envelope("query_list", data, filters=filters, period=period,
                              reference=reference, scope=self._scope(principal))

    def statistics(self, principal, arguments):
        query = StatisticsQuery.parse(arguments)
        selection = self._select(principal, "statistics", query.filters)
        if isinstance(selection, dict):
            return selection
        records, filters, period, reference = selection
        if not records:
            data = {}
        elif query.metric == "count":
            data = {"metric": "count", "value": len(records)}
        else:
            data = self._group(records, query.metric)
        return self._envelope("query_statistics", data, filters=filters, period=period,
                              reference=reference, status="success" if records else "empty",
                              scope=self._scope(principal))

    @staticmethod
    def _group(records, metric):
        counts = Counter()
        names = {}
        missing = "Sem categoria" if metric == "by_category" else "Sem responsável"
        for ticket in records:
            entities = [category(ticket)] if metric == "by_category" else assignees(ticket)
            keys = set()
            for entity in entities:
                if entity is None:
                    continue
                entity_id = entity["id"]
                keys.add(entity_id)
                name = entity.get("name")
                if isinstance(name, str) and name:
                    names[entity_id] = min(names.get(entity_id, name), name)
            counts.update(keys or {None})

        groups = [
            {"id": entity_id, "name": names.get(entity_id, str(entity_id)) if entity_id else missing,
             "count": count}
            for entity_id, count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0] is None, item[0] or 0)
            )
        ]
        values = Counter()
        for group in groups:
            values[group["name"]] += group["count"]
        ranked = [group for group in groups if group["id"] is not None]
        leaders = [group for group in ranked if group["count"] == ranked[0]["count"]]
        return {"metric": metric, "values": dict(values), "groups": groups,
                "leaders": leaders, "total_matching": len(records)}

    def _matches(self, ticket, filters, period):
        # Valida o evento no universo autorizado, inclusive nos registros que
        # seriam excluídos por outro filtro, para detectar dados incompletos.
        if period:
            raw = ticket.get(period.event)
            if period.event == "date" and raw is None:
                raise ValueError("data de abertura ausente em chamado existente")
            if not self.dates.matches(raw, period):
                return False
        if "status" in filters and status_code(ticket.get("status")) not in filters["status"]:
            return False
        if "category_id" in filters:
            entity = category(ticket)
            if entity is None or entity["id"] != filters["category_id"]:
                return False
        if "assignee_id" in filters:
            return any(member["id"] == filters["assignee_id"] for member in assignees(ticket))
        return True
