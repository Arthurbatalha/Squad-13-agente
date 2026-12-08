"""ACO-01: novas instâncias HTTP reabrem SQLite; nenhum POST é repetido."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from src.actions.pending import PendingActionStore
from src.api.real_backend import SESSION_COOKIE
from src.session_store import claim_action_execution, save_ticket_receipt
from tests.test_write_guards import WriteFactory, OPEN, FOLLOW, start, show, decide


@pytest.mark.parametrize('message', [OPEN, FOLLOW])
@pytest.mark.parametrize('failure', [None, 'partial', 'timeout'])
def test_terminal_result_survives_restart_and_lost_http_response(tmp_path, message, failure):
    f = WriteFactory(tmp_path)
    f.glpi.fail = failure
    if message == FOLLOW and failure:
        def fail_followup(ticket, text):
            f.glpi.calls.append(('followup', ticket, text))
            raise TimeoutError('segredo não deve aparecer')
        f.glpi.add_follow_up = fail_followup
    with TestClient(f.app()) as c:
        t = start(c)
        a = show(c, t, message)
        token = c.cookies.get(SESSION_COOKIE)
        assert not f.glpi.calls
    # Reinício com prévia pendente, sem depender de memória do backend anterior.
    with TestClient(f.app()) as c:
        c.cookies.set(SESSION_COOKIE, token)
        assert c.get(f'/api/sessions/{t}').json()['pending_action'] == a
        r = decide(c, t, a).json()['reply']
        expected = 'succeeded' if failure is None else ('partial' if failure == 'partial' and message == OPEN else 'uncertain')
        assert r['status'] == expected
        assert 'segredo' not in str(r)
        if expected == 'partial':
            assert r['ticket_id'] == 456
        sent = list(f.glpi.calls)
    # Cliente perdeu a resposta: GET e confirmação repetida recuperam o resultado.
    with TestClient(f.app()) as c:
        c.cookies.set(SESSION_COOKIE, token)
        assert c.get(f'/api/sessions/{t}').json()['last_write_result'] == r
        assert decide(c, t, a).json()['reply'] == r
        assert f.glpi.calls == sent


def test_restart_executing_with_receipt_never_sends(tmp_path):
    f = WriteFactory(tmp_path)
    with TestClient(f.app()) as c:
        t = start(c)
        a = show(c, t)
        token = c.cookies.get(SESSION_COOKIE)
        assert not claim_action_execution(a['action_id'], a['version'], f.db)[0]
        PendingActionStore(f.db).confirm(t, 42, a['action_id'], a['version'])
        assert claim_action_execution(a['action_id'], a['version'], f.db)[0]
        save_ticket_receipt(a['action_id'], 765, f.db)
    with TestClient(f.app()) as c:
        c.cookies.set(SESSION_COOKIE, token)
        r = decide(c, t, a).json()['reply']
        assert r['status'] == 'uncertain' and r['ticket_id'] == 765
        assert not f.glpi.calls


def test_simultaneous_http_confirmations_independent_connections(tmp_path):
    f = WriteFactory(tmp_path)
    with TestClient(f.app()) as one, TestClient(f.app()) as two:
        t = start(one)
        a = show(one, t)
        two.cookies.set(SESSION_COOKIE, one.cookies.get(SESSION_COOKIE))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda c: decide(c, t, a), [one, two]))
        assert all(r.status_code == 200 for r in results)
        assert all(r.json()['reply']['status'] in {'succeeded', 'uncertain'} for r in results)
        assert f.glpi.calls == [('ticket', ('Sem rede', 'Cabo ok.\nSem acesso.', 1, 3)), ('requester', 456, 12)]
