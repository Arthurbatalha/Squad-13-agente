"""ACO-04: caminho público, sessão real, checkpoint e registro em SQLite temporário."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from src.api.backend import ChatBackendError
from src.api.schemas import DecisionRequest
from src.authorization.service import AuthorizationService
from src.session_store import get_action_record
from tests.rag01_fixtures import make_harness
from test.test_action_preview import ReadOnlyGLPI, draft
from src.glpi_integration.GLPI_Client import GLPIClient


class GLPI(ReadOnlyGLPI):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail = None

    def add_ticket(self, *args):
        self.calls.append(("ticket", args))
        if self.fail == "timeout":
            raise TimeoutError("dado confidencial")
        return {"id": 456}

    def assign_member(self, ticket, requester, role):
        self.calls.append((role, ticket, requester))
        if self.fail == "partial":
            raise OSError("dado confidencial")

    def add_follow_up(self, ticket, text):
        self.calls.append(("followup", ticket, text))
        return {"id": 12}


    open_ticket = GLPIClient.open_ticket


def backend(root, glpi):
    return make_harness(root, authorization=AuthorizationService(glpi), with_index=False)


def decide(h, info, token, action, decision="yes", text=None):
    return h.backend.handle_decision(info.thread_id, DecisionRequest(
        action_id=action.action_id, version=action.version, decision=decision, text=text), session_token=token)


def preview(h, info, token, message=None):
    reply = h.backend.handle_message(info.thread_id, message or "abrir chamado: "+json.dumps(draft()),
                                     session_token=token)
    return reply.action


@pytest.mark.parametrize("fail,status", [(None,"succeeded"),("timeout","uncertain"),("partial","partial")])
def test_restart_then_execute_and_replay(tmp_path, fail, status):
    glpi = GLPI()
    glpi.fail = fail
    h = backend(tmp_path, glpi)
    info, token = h.start()
    action = preview(h, info, token)
    paused = h.backend._confirmation(info.thread_id, action.action_id, 1, token)
    assert paused.graph.get_state(paused.config).interrupts[0].value == action.model_dump()
    assert preview(h, info, token, "sim, mas altere") == action
    assert not glpi.calls
    h.close()
    h = backend(tmp_path, glpi)
    try:
        assert h.backend.get_session(info.thread_id, session_token=token).pending_action == action
        result = decide(h, info, token, action)
        assert result.status == status
        assert result.ticket_id == (None if fail == "timeout" else 456)
        assert "confidencial" not in str(result)
        assert h.backend.get_session(info.thread_id, session_token=token).last_write_result == result
        assert decide(h, info, token, action) == result
        expected = [("ticket", ("Sem rede", "Cabo ok.\nSem acesso.", 1, 3))]
        if fail != "timeout":
            expected.append(("requester",456,12))
        assert glpi.calls == expected
    finally:
        h.close()


def test_edit_stale_cancel_and_invalid_target(tmp_path):
    glpi = GLPI()
    h = backend(tmp_path, glpi)
    info, token = h.start()
    msg = 'adicionar acompanhamento: {"ticket_id":45,"text":"primeiro"}'
    try:
        first = preview(h, info, token, msg)
        second = decide(h, info, token, first, "edit", "corrigido").action
        assert second.version == 2 and second.payload.text == "corrigido"
        with pytest.raises(ChatBackendError, match="versão"):
            decide(h, info, token, first)
        glpi.ticket = dict(glpi.ticket, is_deleted=True)
        assert decide(h, info, token, second).type == "clarification"
        assert decide(h, info, token, second, "no").status == "cancelled"
        assert not glpi.calls
        glpi.ticket["is_deleted"] = False
        third = preview(h, info, token, msg)
        assert decide(h, info, token, third).followup_id == 12
        assert glpi.calls == [("followup",45,"primeiro")]
    finally:
        h.close()


def test_concurrent_backends_only_one_post(tmp_path):
    glpi = GLPI()
    first, second = backend(tmp_path, glpi), backend(tmp_path, glpi)
    info, token = first.start()
    action = preview(first, info, token)
    other, foreign = second.start()
    try:
        for thread, credential in [(other,foreign),(info,foreign)]:
            with pytest.raises(ChatBackendError):
                decide(second, thread, credential, action)
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(decide,h,info,token,action) for h in (first,second)]
            assert {j.result().status for j in jobs} <= {"succeeded","uncertain"}
        assert len(glpi.calls) == 2
        assert get_action_record(action.action_id, first.db)["status"] == "succeeded"
    finally:
        first.close()
        second.close()
