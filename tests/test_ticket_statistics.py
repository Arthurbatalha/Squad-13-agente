from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.authorization.policies import Principal, ToolDenied
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPIClient, GLPICollection
from src.query import QueryContractError, QueryService
from src.query.dates import DatePolicy

STAFF = Principal.staff(10)
BASE = {"resource": "ticket"}


def member(id, role="assigned", type_="User"):
    return {"id": id, "name": "Mesmo nome", "role": role, "type": type_}


def ticket(id, status=1, **fields):
    return {"id": id, "status": status, "team": [], "is_deleted": False, **fields}


def service(rows, **options):
    glpi = SimpleNamespace(search_all=lambda endpoint: GLPICollection(endpoint, rows, len(rows), 1))
    return QueryService(AuthorizationService(glpi, **options), dates=DatePolicy(),
                        clock=lambda: datetime(2026, 1, 4, tzinfo=UTC))


def statistics(query, filters=None, metric="count", principal=STAFF):
    return query.statistics(principal, {**BASE, "metric": metric, "filters": filters or {}})


@pytest.mark.parametrize(("status", "count"), [
    ("abertos", 4), ("não fechados", 5), ("solucionados", 1), ("fechados", 1),
    (["Novo", 5, "closed"], 3),
])
def test_status_sets(status, count):
    raw = [1, {"id": "2", "name": "Em atendimento (atribuído)"},
           {"name": "Em atendimento (planejado)"}, "Pendente", {"id": 5}, "6"]
    query = service([ticket(i, value) for i, value in enumerate(raw, 1)])
    assert statistics(query, {"status": status})["data"]["value"] == count


def test_unknown_status_filter_is_contract_error_and_unknown_source_is_failure():
    query = service([ticket(1, {"name": "Desconhecido"})])
    with pytest.raises(QueryContractError, match="status"):
        statistics(query, {"status": "Desconhecido"})
    assert statistics(query, {"status": 1})["status"] == "query_failed"


def test_filters_share_full_count_and_apply_before_presentation():
    rows = [
        ticket(i, status={"id": 2}, date="2026-01-02T15:00:00Z",
               category={"id": 10, "name": "Rede"}, team=[member(20)])
        for i in range(1, 7)
    ]
    rows[1]["team"] = [member(20, type_="Group")]
    rows[2]["status"] = 6
    rows[3]["category"] = None
    rows[4]["date"] = "2026-01-03T03:00:00Z"
    filters = {"status": "abertos", "category_id": "Rede", "assignee_id": 20,
               "date_event": "date", "date_from": "2026-01-02", "date_to": "2026-01-02"}
    query = service(rows)
    listed = query.list(STAFF, {**BASE, "filters": filters, "limit": 1, "offset": 1})
    counted = statistics(query, filters)
    assert listed["data"]["total_matching"] == counted["data"]["value"] == 2
    assert listed["data"]["records"][0]["id"] == 6
    assert listed["period"] == counted["period"]
    assert counted["filters_applied"]["date_from"] == "2026-01-02"


def test_authorization_scope_empty_trash_and_blocked_ranking():
    hidden = ticket(2, team=[member(8, "requester")], date="malformada")
    deleted = ticket(3, team=[member(7, "requester")], is_deleted=True, date="malformada")
    visible = ticket(1, team=[member(7, "requester"), member(12)], date="2026-01-02T12:00:00Z")
    query = service([hidden, deleted, visible])
    filters = {"date_from": "2026-01-02", "date_event": "date"}
    assert statistics(query, filters, principal=Principal.client(7))["data"]["value"] == 1
    assert statistics(query, metric="by_assignee", principal=Principal.client(7))["data"]["leaders"][0]["id"] == 12
    assert statistics(query, {"assignee_id": "Mesmo nome"}, principal=Principal.client(9))["status"] == "empty"
    with pytest.raises(ToolDenied):
        query.authorization.ranking_global(STAFF)
    with pytest.raises(ToolDenied):
        statistics(service([], disabled_tools={"query_statistics"}))


@pytest.mark.parametrize(("metric", "ids"), [("by_category", [31, 32]), ("by_assignee", [10, 11])])
def test_groups_keep_duplicate_names_distinct_and_return_all_ties(metric, ids):
    query = service([
        ticket(1, team=[member(10), member(10), member(11)], category={"id": 31, "name": "Rede"}),
        ticket(2, team=[member(10, "requester"), member(11, "observer"),
                        member(10, "author"), member(10, type_="Group")],
               category={"id": 32, "name": "Rede"}),
        ticket(3),
    ])
    result = statistics(query, metric=metric)["data"]
    assert [item["id"] for item in result["leaders"]] == ids
    assert [item["count"] for item in result["leaders"]] == [1, 1]
    assert next(g for g in result["groups"] if g["id"] is None)["count"] == (2 if metric == "by_assignee" else 1)


def test_missing_solution_or_close_does_not_match_and_malformed_fails():
    query = service([ticket(1), ticket(2, date_close="2026-01-02T03:00:00Z",
                                      date_solve="2026-01-01T03:00:00Z")])
    filters = {"date_from": "2026-01-02", "date_event": "date_close"}
    assert statistics(query, filters)["data"]["value"] == 1
    assert statistics(query, {**filters, "date_event": "date_solve"})["status"] == "empty"
    failed = statistics(service([ticket(1, date_close="bogus")]), filters)
    assert failed["data"] is None and failed["completeness"] == {"complete": False}


@pytest.mark.parametrize("failure", [False, True])
def test_common_client_pages_from_zero_and_failure_returns_no_partial(monkeypatch, failure):
    glpi = GLPIClient("https://glpi.test", "", "", "", "")
    offsets = []

    def request(method, url, *, params):
        start = params["start"]
        offsets.append(start)
        assert method == "GET"
        if start == 1 and failure:
            raise ConnectionError("página intermediária indisponível")
        return SimpleNamespace(status_code=206, headers={"Content-Range": f"{start}-{start}/3"},
                               json=lambda: [ticket(start + 1)])

    monkeypatch.setattr(glpi, "_secure_request", request)
    result = statistics(QueryService(AuthorizationService(glpi), dates=DatePolicy()))
    assert offsets == ([0, 1] if failure else [0, 1, 2])
    assert result["completeness"]["complete"] is not failure
    assert result["data"] == (None if failure else {"metric": "count", "value": 3})


def test_incomplete_collection_even_with_complete_flag_is_rejected():
    glpi = SimpleNamespace(search_all=lambda endpoint: GLPICollection(endpoint, [ticket(1)], 3, 1))
    query = QueryService(AuthorizationService(glpi), dates=DatePolicy())
    result = statistics(query)
    assert result["status"] == "query_failed" and result["data"] is None
    detail = query.detail(STAFF, {**BASE, "id": 1})
    assert detail["status"] == "query_failed" and detail["completeness"] == {"complete": False}


def test_missing_opening_date_prevents_complete_period_count():
    result = statistics(service([ticket(1)]), {"date_event": "date", "period": "last_60_days"})
    assert result["status"] == "query_failed"
    assert result["data"] is None
    assert result["completeness"] == {"complete": False}
