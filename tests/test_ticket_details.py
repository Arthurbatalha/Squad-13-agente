"""CON-05: detalhe de chamado autorizado (QueryService.detail), com GLPI simulado."""
import json
from datetime import UTC, datetime

import pytest
import requests

from src.authorization.policies import AccessDenied, Principal
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPICollection
from src.query import QueryContractError, QueryService
from src.query.dates import DatePolicy

CLIENT, OTHER_CLIENT = Principal.client(7), Principal.client(8)
TECH_ON_TEAM, TECH_OFF_TEAM = Principal.staff(20), Principal.staff(30)
BASE = {"resource": "ticket"}


def member(id, role, name, type_="User"):
    return {"id": id, "role": role, "type": type_, "name": name, "realname": "Sobrenome",
            "firstname": "Nome", "display_name": "Sobrenome Nome",
            "href": f"/front/user.form.php?id={id}"}


def ticket(id, team, **fields):
    return {"id": id, "name": f"Chamado {id}", "status": {"id": 2, "name": "Em atendimento"},
            "category": {"id": 3, "name": "Rede"}, "is_deleted": False, "content": "<p>Sem rede</p>",
            "date": "2026-01-01T10:00:00Z", "team": team, **fields}


TIMELINE = [
    {"type": "Followup", "item": {"id": 1, "content": "<b>Publico</b>", "is_private": 0,
                                  "user": {"id": 20, "name": "tec1"}, "date": "2026-01-02"}},
    {"type": "Followup", "item": {"id": 2, "content": "SENTINELA-PRIVADO", "is_private": 1,
                                  "user": {"id": 20, "name": "tec1"}, "date": "2026-01-02"}},
    {"type": "Followup", "item": {"id": 3, "content": "SENTINELA-SEM-FLAG", "user": {"id": 20}}},
    {"type": "Solution", "item": {"id": 4, "content": "<p>Reiniciar</p>", "date_creation": "2026-01-03"}},
]

ROWS = [
    ticket(1, [member(7, "requester", "cli"), member(20, "assigned", "tec1"),
               member(21, "assigned", "tec2")]),
    ticket(2, [member(8, "requester", "outro")]),
    ticket(3, [member(7, "requester", "cli")], is_deleted=True),
    ticket(4, [member(7, "requester", "cli")]),
    ticket(5, [member(7, "requester", "cli"), member(40, "assigned", "grupo", "Group"),
               member(7, "observer", "cli")]),
]


class FakeGLPI:
    def __init__(self, rows=ROWS, timeline=TIMELINE, fail=None):
        self.rows, self.timeline, self.fail, self.calls = rows, timeline, fail, []

    def search_all(self, endpoint):
        self.calls.append(endpoint)
        if self.fail and self.fail in endpoint:
            raise requests.ConnectionError("GLPI indisponível")
        data = self.timeline if endpoint.endswith("/Timeline") else self.rows
        return GLPICollection(endpoint, data, len(data), 1)


def make(glpi=None, **options):
    glpi = glpi or FakeGLPI()
    service = QueryService(AuthorizationService(glpi, **options), dates=DatePolicy(),
                           clock=lambda: datetime(2026, 1, 4, tzinfo=UTC))
    return service, glpi


def detail(service, principal, ticket_id):
    return service.detail(principal, {**BASE, "id": ticket_id})


def test_client_reads_own_original_with_all_technicians():
    service, _ = make()
    result = detail(service, CLIENT, 1)
    assert result["status"] == "success" and result["completeness"] == {"complete": True}
    data = result["data"]
    assert data["id"] == 1 and data["category"] == "Rede" and data["status"] == "Em atendimento"
    assert data["assignee_status"] == "assigned"
    assert data["assignees"] == [{"id": 20, "name": "tec1"}, {"id": 21, "name": "tec2"}]
    assert data["solution"]["content"] == "Reiniciar"


def test_absence_of_technician_is_explicit():
    service, _ = make()
    data = detail(service, CLIENT, 4)["data"]
    assert data["assignees"] == [] and data["assignee_status"] == "unassigned"


def test_only_user_type_assigned_members_count_as_technicians():
    service, _ = make()
    data = detail(service, CLIENT, 5)["data"]
    assert data["assignees"] == [] and data["assignee_status"] == "unassigned"


def test_foreign_missing_and_trashed_ids_are_indistinguishable():
    service, glpi = make()
    answers = []
    for ticket_id in (2, 3, 999):
        result = detail(service, CLIENT, ticket_id)
        assert result["status"] == "access_denied" and result["data"] is None
        answers.append({k: v for k, v in result.items() if k != "generated_at"})
    assert answers[0] == answers[1] == answers[2]
    assert not any(call.endswith("/Timeline") for call in glpi.calls)  # nada lido do alvo negado


def test_client_never_receives_private_or_unflagged_items_or_extra_user_data():
    service, _ = make()
    raw = json.dumps(detail(service, CLIENT, 1)["data"], ensure_ascii=False)
    for forbidden in ("SENTINELA-PRIVADO", "SENTINELA-SEM-FLAG", "href", "realname",
                      "firstname", "display_name", "is_private", "team"):
        assert forbidden not in raw
    assert "Publico" in raw


def test_private_followups_only_for_staff_on_the_ticket_team():
    service, _ = make()
    on_team = json.dumps(detail(service, TECH_ON_TEAM, 1)["data"])
    off_team = json.dumps(detail(service, TECH_OFF_TEAM, 1)["data"])
    assert "SENTINELA-PRIVADO" in on_team and "SENTINELA-SEM-FLAG" not in on_team
    assert "SENTINELA-PRIVADO" not in off_team
    assert detail(service, TECH_OFF_TEAM, 1)["status"] == "success"  # staff lê o original


def test_staff_does_not_read_trash():
    service, _ = make()
    assert detail(service, TECH_ON_TEAM, 3)["status"] == "access_denied"


def test_invalid_ids_and_arguments_are_contract_errors():
    service, glpi = make()
    for bad in (0, -1, "1", True, 1.5, None):
        with pytest.raises(QueryContractError):
            service.detail(CLIENT, {**BASE, "id": bad})
    with pytest.raises(QueryContractError):
        service.detail(CLIENT, {**BASE, "id": 1, "principal": "staff"})
    with pytest.raises(QueryContractError):
        service.detail(CLIENT, {"resource": "user", "id": 1})
    assert glpi.calls == []


def test_timeline_failure_returns_no_partial_data():
    service, _ = make(FakeGLPI(fail="/Timeline"))
    result = detail(service, CLIENT, 1)
    assert result["status"] == "query_failed" and result["data"] is None
    assert result["completeness"] == {"complete": False}


def test_glpi_unavailable_is_failure_not_denial():
    service, _ = make(FakeGLPI(fail="/Assistance/Ticket"))
    result = detail(service, CLIENT, 1)
    assert result["status"] == "query_failed" and result["data"] is None


def test_disabled_tool_is_denied():
    service, _ = make(disabled_tools={"query_detail"})
    with pytest.raises(AccessDenied):
        detail(service, CLIENT, 1)


def test_revocation_applies_on_the_next_call_without_cache():
    glpi = FakeGLPI(rows=[dict(ROWS[0])])
    service, _ = make(glpi)
    assert detail(service, CLIENT, 1)["status"] == "success"
    glpi.rows = [ticket(1, [member(8, "requester", "outro")])]
    assert detail(service, CLIENT, 1)["status"] == "access_denied"
