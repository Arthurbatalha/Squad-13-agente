import pytest
from src.actions.pending import PendingActionStore
from src.authorization.policies import Principal, tool_allowed
from src.session_store import claim_action_execution, save_ticket_receipt
from tests.test_confirmation_graph import GLPI, backend, preview, decide


def test_reopened_executing_record_is_never_resent(tmp_path):
    glpi = GLPI()
    h = backend(tmp_path, glpi)
    info, token = h.start()
    a = preview(h, info, token)
    assert not claim_action_execution(a.action_id, 1, h.db)[0]
    PendingActionStore(h.db).confirm(info.thread_id, info.character.id, a.action_id, 1)
    assert claim_action_execution(a.action_id, 1, h.db)[0]
    save_ticket_receipt(a.action_id, 432, h.db)
    h.close()
    h = backend(tmp_path, glpi)
    try:
        status = h.backend.get_session(info.thread_id, session_token=token)
        result = decide(h, info, token, a)
        assert result == status.last_write_result
        assert result.status == "uncertain" and result.ticket_id == 432
        assert not glpi.calls
    finally:
        h.close()


@pytest.mark.parametrize("tool", ["update_ticket","assign_technician","add_solution","add_private_followup"])
def test_extensions_disabled(tool):
    assert not tool_allowed(Principal.staff(42), tool)
    assert not tool_allowed(Principal.client(42), "open_ticket")


def test_confirmed_before_claim_keeps_preview_after_restart(tmp_path):
    glpi = GLPI()
    h = backend(tmp_path, glpi)
    info, token = h.start()
    a = preview(h, info, token)
    PendingActionStore(h.db).confirm(info.thread_id, info.character.id, a.action_id, 1, keep_preview=True)
    h.close()
    h = backend(tmp_path, glpi)
    try:
        assert h.backend.get_session(info.thread_id, session_token=token).pending_action == a
        assert not glpi.calls
        assert decide(h, info, token, a).status == "succeeded"
        assert decide(h, info, token, a).ticket_id == 456
        assert len(glpi.calls) == 2
    finally:
        h.close()


def test_followup_post_is_public_and_redirect_is_not_replayed(monkeypatch):
    from unittest.mock import Mock
    from src.glpi_integration.GLPI_Client import GLPIClient, GLPIWriteOutcomeUnknownError
    client = GLPIClient("http://fixture.invalid", "fixture", None, "fixture", "fixture")
    request = Mock(return_value=Mock(status_code=307))
    monkeypatch.setattr("requests.request", request)
    with pytest.raises(GLPIWriteOutcomeUnknownError):
        client.add_follow_up(45, "teste")
    assert request.call_count == 1
    assert request.call_args.kwargs["json"] == {"content":"teste", "is_private": False}
    assert request.call_args.kwargs["allow_redirects"] is False


def test_sqlite_claim_has_one_winner_without_graph_lock(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from hashlib import sha256

    h = backend(tmp_path, GLPI())
    try:
        info, token = h.start()
        a = preview(h, info, token)
        PendingActionStore(h.db).confirm(info.thread_id, info.character.id, a.action_id, 1)
        barrier = Barrier(2)

        def claim():
            barrier.wait(timeout=5)
            return claim_action_execution(a.action_id, 1, h.db, thread_id=info.thread_id,
                                          staff_user_id=info.character.id,
                                          token_hash=sha256(token.encode()).hexdigest())[0]

        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(claim) for _ in range(2)]
            assert sorted(job.result() for job in jobs) == [False, True]
    finally:
        h.close()
