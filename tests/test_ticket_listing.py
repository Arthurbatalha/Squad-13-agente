"""CON-05: listagem autorizada (QueryService.list) com paginação de saída."""
from datetime import UTC, datetime

import pytest
import requests

from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPICollection
from src.query import QueryContractError, QueryService
from src.query.dates import DatePolicy

CLIENT, OTHER, STAFF = Principal.client(7), Principal.client(8), Principal.staff(20)
BASE = {"resource": "ticket"}
SUMMARY_KEYS = {"id", "title", "status", "category", "priority", "date"}


def member(id, role="requester", type_="User"):
    return {"id": id, "role": role, "type": type_, "name": f"u{id}"}


def ticket(id, owner=7, status=1, category=3, day=2, **fields):
    return {"id": id, "name": f"Chamado {id}", "status": {"id": status, "name": "s"},
            "category": {"id": category, "name": "Rede" if category == 3 else "Outra"},
            "is_deleted": False, "content": "SENTINELA-CONTEUDO", "priority": 3,
            "date": f"2026-01-{day:02d}T12:00:00Z", "team": [member(owner), member(20, "assigned")],
            **fields}


def make(rows, fail=False):
    def search_all(endpoint):
        if fail:
            raise requests.ConnectionError("GLPI indisponível")
        return GLPICollection(endpoint, rows, len(rows), 1)

    glpi = type("Fake", (), {"search_all": staticmethod(search_all)})()
    return QueryService(AuthorizationService(glpi), dates=DatePolicy(),
                        clock=lambda: datetime(2026, 1, 4, tzinfo=UTC))


def listing(service, principal, filters=None, limit=50, offset=0):
    return service.list(principal, {**BASE, "filters": filters or {}, "limit": limit, "offset": offset})


def ids(result):
    return [record["id"] for record in result["data"]["records"]]


def test_client_lists_only_own_non_trashed_tickets():
    rows = [ticket(1), ticket(2, owner=8), ticket(3, is_deleted=True), ticket(4)]
    result = listing(make(rows), CLIENT)
    assert ids(result) == [1, 4] and result["data"]["total_matching"] == 2


def test_staff_lists_everyone_except_trash():
    rows = [ticket(1), ticket(2, owner=8), ticket(3, is_deleted=True)]
    assert ids(listing(make(rows), STAFF)) == [1, 2]


def test_output_pagination_happens_after_authorization():
    rows = [ticket(i, owner=8) for i in range(1, 6)] + [ticket(i, owner=7) for i in range(6, 9)]
    service = make(rows)
    first = listing(service, CLIENT, limit=2, offset=0)
    last = listing(service, CLIENT, limit=2, offset=2)
    assert ids(first) == [6, 7] and ids(last) == [8]
    assert first["data"]["total_matching"] == last["data"]["total_matching"] == 3


def test_offset_beyond_the_end_is_an_empty_page_not_an_error():
    result = listing(make([ticket(1)]), CLIENT, offset=10)
    assert result["status"] == "success" and ids(result) == []
    assert result["data"]["total_matching"] == 1


def test_pages_follow_a_stable_order_by_id():
    rows = [ticket(9), ticket(2), ticket(5)]
    service = make(rows)
    assert ids(listing(service, CLIENT)) == [2, 5, 9]
    assert ids(listing(service, CLIENT, limit=1, offset=1)) == [5]


def test_listing_and_statistics_share_filters_and_total():
    rows = [ticket(1, status=1, category=3), ticket(2, status=1, category=4),
            ticket(3, status=6, category=3), ticket(4, owner=8, status=1, category=3)]
    service = make(rows)
    filters = {"status": "abertos", "category_id": "Rede"}
    listed = listing(service, CLIENT, filters, limit=1)
    counted = service.statistics(CLIENT, {**BASE, "metric": "count", "filters": filters})
    assert listed["data"]["total_matching"] == counted["data"]["value"] == 1
    assert ids(listed) == [1]


def test_filters_never_reach_other_peoples_tickets():
    rows = [ticket(1, owner=8, category=3)]
    result = listing(make(rows), CLIENT, {"category_id": "Rede"})
    assert result["status"] == "empty" and result["data"] == []


def test_summary_is_compact_and_carries_no_content_or_people():
    record = listing(make([ticket(1)]), CLIENT)["data"]["records"][0]
    assert set(record) == SUMMARY_KEYS
    assert "SENTINELA-CONTEUDO" not in str(record)


def test_empty_authorized_scope_is_distinct_from_failure():
    result = listing(make([ticket(1, owner=8)]), CLIENT)
    assert result["status"] == "empty" and result["data"] == []
    assert result["completeness"] == {"complete": True}


def test_incomplete_or_failed_collection_returns_no_partial_listing():
    for service in (make([ticket(1)], fail=True),):
        result = listing(service, CLIENT)
        assert result["status"] == "query_failed" and result["data"] is None
        assert result["completeness"] == {"complete": False}
    glpi = type("Fake", (), {"search_all": staticmethod(
        lambda endpoint: GLPICollection(endpoint, [ticket(1)], 3, 1))})()
    short = QueryService(AuthorizationService(glpi), dates=DatePolicy())
    assert listing(short, CLIENT)["status"] == "query_failed"


def test_invalid_pagination_and_filters_are_contract_errors():
    service = make([ticket(1)])
    for limit, offset in ((0, 0), (101, 0), (10, -1), (True, 0), ("10", 0)):
        with pytest.raises(QueryContractError):
            listing(service, CLIENT, limit=limit, offset=offset)
    with pytest.raises(QueryContractError):
        listing(service, CLIENT, {"owner_id": 8})


def test_every_envelope_states_the_scope_explicitly():
    service = make([ticket(1), ticket(2, owner=8)])
    assert listing(service, CLIENT)["scope"] == "own"
    assert listing(service, STAFF)["scope"] == "global"
    assert listing(service, OTHER, {"status": "abertos"})["scope"] == "own"
    assert service.statistics(CLIENT, {**BASE, "metric": "count", "filters": {}})["scope"] == "own"
    assert service.detail(CLIENT, {**BASE, "id": 2})["scope"] == "own"  # negado, mas com alcance dito
    assert listing(make([ticket(1)], fail=True), CLIENT)["scope"] == "own"
