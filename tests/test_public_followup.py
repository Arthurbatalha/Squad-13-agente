"""ACO-02: autorização por personagem e confirmação do acompanhamento público."""

import json

import pytest

from src.actions.preparation import NeedsClarification, prepare_followup
from src.authorization.policies import AccessDenied, Principal
from tests.test_confirmation_graph import GLPI, backend, decide
from test.test_action_preview import ReadOnlyGLPI


def closed_ticket(requester_id=12):
    return {
        "id": 45,
        "name": "Acesso VPN",
        "status": {"id": 6, "name": "Fechado"},
        "is_deleted": False,
        "team": [{"type": "User", "role": "requester", "id": requester_id}],
    }


@pytest.mark.parametrize(
    "principal,allowed",
    [(Principal.client(12), True), (Principal.client(13), False),
     (Principal.staff(42), True)],
)
def test_followup_authorization_is_requester_scoped_for_client(principal, allowed):
    result = prepare_followup(
        ReadOnlyGLPI(ticket=closed_ticket()), principal,
        {"ticket_id": 45, "text": "A VPN voltou a funcionar."},
    )
    if allowed:
        assert not isinstance(result, NeedsClarification)
        assert result.payload.is_private is False
    else:
        assert isinstance(result, NeedsClarification)
        assert result.field == "ticket_id"


def test_client_followup_on_closed_ticket_requires_confirmation_and_stays_public(tmp_path):
    glpi = GLPI()
    glpi.ticket = closed_ticket()
    h = backend(tmp_path, glpi)
    info, token = h.start(12, role="client")
    body = {"ticket_id": 45, "text": "A VPN voltou a funcionar."}
    try:
        reply = h.backend.handle_message(
            info.thread_id,
            "adicionar acompanhamento: " + json.dumps(body),
            session_token=token,
        )
        action = reply.action
        assert info.role == "client"
        assert action.preview_text == (
            "Adicionar acompanhamento\nChamado: #45\nTítulo: Acesso VPN\n"
            "Status: Fechado\nVisibilidade: Pública\nTexto:\n"
            "    A VPN voltou a funcionar."
        )
        assert action.payload.model_dump() == {
            "ticket_id": 45,
            "text": "A VPN voltou a funcionar.",
            "is_private": False,
        }
        assert glpi.calls == []

        result = decide(h, info, token, action)
        assert result.status == "succeeded"
        assert result.ticket_id == 45 and result.followup_id == 12
        assert glpi.calls == [("followup", 45, "A VPN voltou a funcionar.")]
        assert glpi.ticket["status"] == {"id": 6, "name": "Fechado"}
    finally:
        h.close()


def test_client_cannot_preview_another_requesters_ticket(tmp_path):
    glpi = GLPI()
    glpi.ticket = closed_ticket(requester_id=99)
    h = backend(tmp_path, glpi)
    info, token = h.start(12, role="client")
    try:
        reply = h.backend.handle_message(
            info.thread_id,
            'adicionar acompanhamento: {"ticket_id":45,"text":"Não autorizado."}',
            session_token=token,
        )
        assert reply.type == "clarification"
        assert "indisponível" in reply.question.casefold()
        assert glpi.calls == []
    finally:
        h.close()


def test_edit_and_cancel_client_followup_never_post(tmp_path):
    glpi = GLPI()
    glpi.ticket = closed_ticket()
    h = backend(tmp_path, glpi)
    info, token = h.start(12, role="client")
    try:
        reply = h.backend.handle_message(
            info.thread_id,
            'adicionar acompanhamento: {"ticket_id":45,"text":"Texto inicial."}',
            session_token=token,
        )
        original = reply.action
        edited = decide(h, info, token, original, "edit", "Texto corrigido.").action
        assert edited.version == original.version + 1
        assert edited.payload.text == "Texto corrigido."
        assert glpi.calls == []

        result = decide(h, info, token, edited, "no")
        assert result.status == "cancelled"
        assert glpi.calls == []
    finally:
        h.close()


def test_uncertain_followup_is_not_retried_when_confirmation_is_replayed(tmp_path):
    class UncertainGLPI(GLPI):
        def add_follow_up(self, ticket_id, text):
            self.calls.append(("followup", ticket_id, text))
            raise TimeoutError("a resposta do servidor foi perdida")

    glpi = UncertainGLPI()
    glpi.ticket = closed_ticket()
    h = backend(tmp_path, glpi)
    info, token = h.start(12, role="client")
    try:
        preview = h.backend.handle_message(
            info.thread_id,
            'adicionar acompanhamento: {"ticket_id":45,"text":"Possível envio."}',
            session_token=token,
        ).action
        first = decide(h, info, token, preview)
        replay = decide(h, info, token, preview)
        assert first.status == replay.status == "uncertain"
        assert glpi.calls == [("followup", 45, "Possível envio.")]
    finally:
        h.close()


def test_client_cannot_open_ticket():
    from src.actions.preparation import prepare_open_ticket
    from test.test_action_preview import draft

    with pytest.raises(AccessDenied):
        prepare_open_ticket(ReadOnlyGLPI(), Principal.client(12), draft())
