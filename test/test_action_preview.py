"""ACO-03: preparação da prévia e ação pendente versionada (sem GLPI real)."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from src.actions.pending import ActionError, PendingActionStore
from src.actions.preparation import (
    NeedsClarification, PreparationUnavailable, PreparedAction,
    prepare_followup, prepare_open_ticket,
)
from src.authorization.policies import AccessDenied, Principal
from src.glpi_integration.GLPI_Client import GLPICollection
from src.session_store import (
    create_ui_session, get_action_record, get_session, init_db,
)

STAFF = Principal.staff(7)
USERS = [
    {"id": 7, "username": "ana.ribeiro", "firstname": "Ana", "realname": "Ribeiro"},
    {"id": 12, "username": "fabio.andrade", "firstname": "Fábio", "realname": "Andrade"},
    {"id": 13, "username": "gisele.pires"},
    {"id": 2, "username": "glpi"},
    {"id": 20, "username": "irene.duarte", "is_active": False},
]
CATEGORIES = [
    {"id": 1, "name": "Rede e Conectividade"},
    {"id": 2, "name": "Acessos e Senhas"},
]
TICKET = {"id": 45, "name": "VPN não conecta", "status": {"id": 2, "name": "Em atendimento"},
          "is_deleted": False, "team": []}


class ReadOnlyGLPI:
    """Só expõe leituras: qualquer tentativa de escrita quebraria o teste."""

    def __init__(self, ticket=TICKET, error=None):
        self.ticket, self.error = ticket, error

    def search_all(self, endpoint):
        if self.error:
            raise self.error
        items = {"/Administration/User": USERS, "/Dropdowns/ITILCategory": CATEGORIES}[endpoint]
        return GLPICollection(endpoint, items, len(items), 1)

    def get_by_id(self, endpoint, item_id):
        if self.error:
            raise self.error
        return self.ticket


def draft(**changes):
    return {"title": "Sem rede", "description": "Cabo ok.\nSem acesso.",
            "category": "rede", "requester": "fabio.andrade", **changes}


def ticket_action(**changes):
    result = prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(**changes))
    assert isinstance(result, PreparedAction), result
    return result


# --- preparação ------------------------------------------------------------

def test_preview_shows_every_effective_field_including_default():
    action = ticket_action()
    assert action.payload.model_dump() == {
        "title": "Sem rede", "description": "Cabo ok.\nSem acesso.",
        "category_id": 1, "priority": 3, "requester_id": 12,
    }
    assert action.preview_text == (
        "Abrir chamado\nTítulo: Sem rede\nDescrição:\n    Cabo ok.\n    Sem acesso.\n"
        "Categoria: Rede e Conectividade (ID 1)\nPrioridade: 3 - Média (padrão)\n"
        "Solicitante: Fábio Andrade (fabio.andrade), ID 12"
    )


@pytest.mark.parametrize("missing", ["title", "description", "category", "requester"])
def test_missing_field_asks_before_preview(missing):
    result = prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(**{missing: " "}))
    assert isinstance(result, NeedsClarification) and result.field == missing


def test_requester_is_not_assumed_from_session():
    data = draft()
    del data["requester"]
    assert prepare_open_ticket(ReadOnlyGLPI(), STAFF, data).field == "requester"


@pytest.mark.parametrize("requester", [2, 20, 999, "glpi", "irene.duarte", True])
def test_invalid_requester_is_rejected(requester):
    result = prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(requester=requester))
    assert result.field == "requester"


def test_requester_by_id_name_or_login():
    for value in (13, "13", "Gisele Pires", "gisele.pires"):
        assert ticket_action(requester=value).payload.requester_id == 13


def test_ambiguous_category_lists_options():
    result = prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(category=" e "))
    assert result.options == ("Rede e Conectividade (ID 1)", "Acessos e Senhas (ID 2)")


@pytest.mark.parametrize("priority", [0, 6, True, "alta", 2.5])
def test_invalid_priority(priority):
    result = prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(priority=priority))
    assert result.field == "priority"


def test_free_text_cannot_pose_as_preview_field():
    action = ticket_action(title="A\nPrioridade: 5", description="x\nSolicitante: outro")
    assert action.payload.title == "A Prioridade: 5"
    assert "\n    Solicitante: outro\n" in action.preview_text


def test_followup_preview_has_target_text_and_visibility():
    result = prepare_followup(ReadOnlyGLPI(), STAFF, {"ticket_id": "45", "text": "Testado."})
    assert result.payload.model_dump() == {"ticket_id": 45, "text": "Testado.", "is_private": False}
    assert result.preview_text == (
        "Adicionar acompanhamento\nChamado: #45\nTítulo: VPN não conecta\n"
        "Status: Em atendimento\nVisibilidade: Pública\nTexto:\n    Testado."
    )
    assert result.target == "45"


def test_followup_rejects_trashed_ticket():
    glpi = ReadOnlyGLPI(ticket={**TICKET, "is_deleted": True})
    assert prepare_followup(glpi, STAFF, {"ticket_id": 45, "text": "x"}).field == "ticket_id"


def test_followup_not_found():
    response = requests.Response()
    response.status_code = 404
    glpi = ReadOnlyGLPI(error=requests.HTTPError(response=response))
    assert prepare_followup(glpi, STAFF, {"ticket_id": 99, "text": "x"}).field == "ticket_id"


def test_glpi_failure_creates_no_preview():
    glpi = ReadOnlyGLPI(error=requests.ConnectionError())
    with pytest.raises(PreparationUnavailable):
        prepare_open_ticket(glpi, STAFF, draft())
    with pytest.raises(PreparationUnavailable):
        prepare_followup(glpi, STAFF, {"ticket_id": 45, "text": "x"})


def test_only_staff_and_known_fields():
    with pytest.raises(AccessDenied):
        prepare_open_ticket(ReadOnlyGLPI(), Principal.client(7), draft())
    with pytest.raises(ValueError):
        prepare_open_ticket(ReadOnlyGLPI(), STAFF, draft(is_private=True))


# --- ação pendente ---------------------------------------------------------

@pytest.fixture
def db(tmp_path):
    path = tmp_path / "state.sqlite3"
    init_db(path)
    create_ui_session("t1", 7, "Ana", "hash-1", db_path=path)
    return path


@pytest.fixture
def store(db):
    return PendingActionStore(db)


def code_of(call, *args):
    with pytest.raises(ActionError) as error:
        call(*args)
    return error.value.code


def test_pending_survives_restart_with_exact_payload(db, store):
    action = store.create("t1", 7, ticket_action())
    assert PendingActionStore(db).current("t1", 7) == action
    assert get_action_record(action.action_id, db)["payload"] == action.payload.model_dump()


def test_one_open_action_per_conversation(store):
    action = store.create("t1", 7, ticket_action())
    assert code_of(store.create, "t1", 7, ticket_action()) == "action_pending"
    store.confirm("t1", 7, action.action_id, 1)
    # Confirmada e ainda não executada continua bloqueando outra escrita.
    assert code_of(store.create, "t1", 7, ticket_action()) == "action_pending"


def test_edit_invalidates_previous_version(store):
    first = store.create("t1", 7, ticket_action())
    second = store.revise("t1", 7, first.action_id, 1, ticket_action(priority=5))
    assert (second.action_id, second.version, second.payload.priority) == (first.action_id, 2, 5)
    assert code_of(store.confirm, "t1", 7, first.action_id, 1) == "stale_action_version"
    assert code_of(store.cancel, "t1", 7, first.action_id, 1) == "stale_action_version"
    assert store.confirm("t1", 7, first.action_id, 2)["payload"] == second.payload.model_dump()


def test_confirm_is_idempotent_and_keeps_payload(db, store):
    action = store.create("t1", 7, ticket_action())
    first = store.confirm("t1", 7, action.action_id, 1)
    assert store.confirm("t1", 7, action.action_id, 1) == first
    assert first["status"] == "confirmed"
    assert first["payload"] == action.payload.model_dump()
    assert get_session("t1", db)["pending_action"] is None
    assert code_of(store.cancel, "t1", 7, action.action_id, 1) == "no_pending_action"


def test_cancel_is_recorded_and_blocks_confirmation(db, store):
    action = store.create("t1", 7, ticket_action())
    result = store.cancel("t1", 7, action.action_id, 1)
    assert result.status == "cancelled"
    assert store.cancel("t1", 7, action.action_id, 1) == result
    assert get_session("t1", db)["last_write_result"] == json.loads(result.model_dump_json())
    assert code_of(store.confirm, "t1", 7, action.action_id, 1) == "no_pending_action"
    assert store.create("t1", 7, ticket_action()).action_id != action.action_id


def test_other_identity_or_thread_cannot_decide(db, store):
    action = store.create("t1", 7, ticket_action())
    create_ui_session("t2", 7, "Ana", "hash-2", db_path=db)
    assert code_of(store.confirm, "t1", 8, action.action_id, 1) == "session_not_found"
    assert code_of(store.confirm, "t2", 7, action.action_id, 1) == "no_pending_action"
    assert code_of(store.create, "t1", 8, ticket_action()) == "session_not_found"


@pytest.mark.parametrize("confirmed", [False, True])
def test_invalidate_revokes_authorization(db, store, confirmed):
    action = store.create("t1", 7, ticket_action())
    if confirmed:
        store.confirm("t1", 7, action.action_id, 1)
    store.invalidate("t1")
    assert get_action_record(action.action_id, db)["status"] == "cancelled"
    assert code_of(store.confirm, "t1", 7, action.action_id, 1) == "no_pending_action"


def test_concurrent_creation_keeps_only_one(store):
    prepared = ticket_action()

    def attempt(_):
        try:
            store.create("t1", 7, prepared)
            return "created"
        except ActionError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sorted(results) == ["action_pending"] * 7 + ["created"]
