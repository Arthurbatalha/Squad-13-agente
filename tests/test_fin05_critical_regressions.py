"""FIN-05: suíte consolidada de regressões críticas para congelamento da versão de apresentação.

Todos os testes desta suíte executam de forma determinística, sem chamadas à API real
do Gemini e sem depender de contêineres externos do GLPI.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest
import requests

from src.api.backend import ChatBackendError
from src.api.real_backend import SESSION_COOKIE, _ResilientGLPIClient
from src.authorization.policies import AccessDenied, Principal, ToolDenied
from src.authorization.service import AuthorizationService
from src.config import PROJECT_ROOT
from src.glpi_integration import GLPI_Client as client_module
from src.glpi_integration.GLPI_Client import GLPIClient
from src.glpi_integration.auth import GLPIAuthenticationError, GLPIProtocolError
from src.model.gemini_adapter import (
    GenerationResult,
    ModelRateLimited,
    ModelTimeout,
    ModelUnavailable,
    ToolPlan,
)
from src.query.service import QueryService
from src.rag.case_retrieval import build_case_retrieval
from src.rag.embeddings import EmbeddingUnavailable
from src.rag.local_index import LocalIndexStore
from src.rag.sync import CollectionBatch, run_sync
from src.session_store import claim_action_execution, save_ticket_receipt
from src.actions.pending import PendingActionStore
from tests.rag01_fixtures import make_harness
from tests.test_case_retrieval import (
    CaseFakeGLPI,
    make_solution_timeline,
    make_ticket,
    publish_cases,
    semantic_encoder,
)
from tests.test_write_guards import FOLLOW, OPEN, WriteFactory, decide, show, start


def _http_response(status_code=200, body=None, headers=None):
    resp = Mock()
    resp.status_code = status_code
    resp.json.return_value = body
    resp.text = "ok" if body is not None else ""
    resp.headers = dict(headers or {})
    if status_code >= 400 and status_code != 401:
        http_err = requests.HTTPError(f"HTTP {status_code}")
        err_resp = requests.Response()
        err_resp.status_code = status_code
        http_err.response = err_resp
        resp.raise_for_status.side_effect = http_err
    else:
        resp.raise_for_status.return_value = None
    return resp


def test_oauth_401_refresh_and_resilient_client_reconnects_reads_never_retries_writes(
    monkeypatch, caplog
):
    """Revalida expiração de token 401, falha após refresh e reconexão segura apenas em leituras."""
    client = GLPIClient(
        "http://glpi.test/api.php/v2",
        "expired-bearer-secret",
        "valid-refresh-secret",
        "cid",
        "csecret",
    )
    req = Mock(side_effect=[_http_response(401), _http_response(200, body={"id": 42})])
    refresh = Mock(
        return_value={"access_token": "fresh-bearer-secret", "refresh_token": "fresh-refresh-secret"}
    )
    monkeypatch.setattr(client_module.requests, "request", req)
    monkeypatch.setattr(client_module, "renovar_token", refresh)

    item = client.get_by_id("/Assistance/Ticket", 42)
    assert item == {"id": 42}
    assert req.call_count == 2
    assert client.token == "fresh-bearer-secret"
    for secret in ("expired-bearer-secret", "fresh-bearer-secret", "valid-refresh-secret"):
        assert secret not in caplog.text

    # Se continuar 401 após renovar, falha fechado sem entrar em loop.
    req_fail = Mock(side_effect=[_http_response(401), _http_response(401)])
    monkeypatch.setattr(client_module.requests, "request", req_fail)
    with pytest.raises(GLPIAuthenticationError):
        client.get_by_id("/Assistance/Ticket", 42)
    assert req_fail.call_count == 2

    # _ResilientGLPIClient: conecta sob demanda quando startup iniciou sem GLPI,
    # reconecta 1x em leitura após reset de refresh_token, mas NUNCA repete escrita!
    created_clients = []

    class StubClient:
        def __init__(self, fail_auth=False):
            self.fail_auth = fail_auth
            self.read_calls = 0
            self.write_calls = 0

        def search_all(self, endpoint):
            self.read_calls += 1
            if self.fail_auth:
                raise GLPIAuthenticationError("refresh token invalidado após reset do container")
            return ["ok", endpoint]

        def open_ticket(self, *args, **kwargs):
            self.write_calls += 1
            if self.fail_auth:
                raise GLPIAuthenticationError("token expirado durante escrita")
            return {"id": 777}

    queue = [StubClient(fail_auth=True), StubClient(fail_auth=False), StubClient(fail_auth=True)]

    def factory():
        inst = queue.pop(0)
        created_clients.append(inst)
        return inst

    resilient = _ResilientGLPIClient(factory, initial_client=None)
    # 1ª leitura: primeiro cliente falha com GLPIAuthenticationError -> reconecta no segundo e sucede.
    assert resilient.search_all("/Assistance/Ticket") == ["ok", "/Assistance/Ticket"]
    assert len(created_clients) == 2
    assert created_clients[0].read_calls == 1 and created_clients[1].read_calls == 1

    # Escrita com falha de autenticação: invalida cliente mas NUNCA reexecuta open_ticket!
    created_clients[1].fail_auth = True
    with pytest.raises(GLPIAuthenticationError):
        resilient.open_ticket("Título", "Corpo", 1, 12)
    assert created_clients[1].write_calls == 1
    assert len(created_clients) == 2


def test_pagination_200_206_and_incomplete_collection_never_returns_partial_count(monkeypatch):
    """Revalida paginação 206 completa e bloqueio de página truncada/perdida sem subtotal falso."""
    client = GLPIClient("http://glpi.test/api.php/v2", "tok", "ref", "cid", "sec")

    pages_ok = Mock(
        side_effect=[
            _http_response(
                206,
                body=[{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
                headers={"Content-Range": "0-1/3"},
            ),
            _http_response(
                206,
                body=[{"id": 3, "name": "C"}],
                headers={"Content-Range": "2-2/3"},
            ),
        ]
    )
    monkeypatch.setattr(client_module.requests, "request", pages_ok)
    coll = client.search_all("/Assistance/Ticket", limit=2)
    assert coll.complete is True and coll.total == 3 and coll.pages == 2 and len(coll) == 3

    # Página 200 cujo Content-Range revela truncamento -> GLPIProtocolError.
    truncated = Mock(
        return_value=_http_response(
            200,
            body=[{"id": 1, "name": "A"}],
            headers={"Content-Range": "0-0/5"},
        )
    )
    monkeypatch.setattr(client_module.requests, "request", truncated)
    with pytest.raises(GLPIProtocolError):
        client.search_all("/Assistance/Ticket", limit=2)

    # Queda na 2ª página durante contagem estruturada -> query_failed (nunca subtotal parcial!).
    lost_second_page = Mock(
        side_effect=[
            _http_response(
                206,
                body=[
                    {
                        "id": 1,
                        "is_deleted": False,
                        "status": {"id": 1, "name": "Novo"},
                        "team": [{"type": "User", "role": "requester", "id": 12}],
                    }
                ],
                headers={"Content-Range": "0-0/2"},
            ),
            requests.ConnectionError("conexão caiu na página 2"),
        ]
    )
    monkeypatch.setattr(client_module.requests, "request", lost_second_page)
    service = QueryService(AuthorizationService(client))
    stats = service.statistics(
        Principal.staff(7),
        {"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}},
    )
    assert stats["status"] == "query_failed"
    assert stats["data"] is None
    assert stats["completeness"]["complete"] is False


def test_glpi_and_gemini_outages_produce_controlled_errors_not_false_permission_denial(tmp_path):
    """Regressão A + falhas do Gemini: queda do GLPI em cases por descrição retorna index_unavailable."""
    tickets = {
        idx: make_ticket(idx, title=f"VPN filial {idx}", problem="A VPN cai após poucos segundos.")
        for idx in (21, 22, 23)
    }
    timelines = {
        idx: make_solution_timeline(idx, idx * 10, f"Ajustado perfil UDP 500 na filial {idx}.")
        for idx in (21, 22, 23)
    }

    class CountingCaseGLPI(CaseFakeGLPI):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.get_by_id_calls = 0

        def get_by_id(self, endpoint: str, item_id: int) -> dict:
            self.get_by_id_calls += 1
            return super().get_by_id(endpoint, item_id)

    glpi = CountingCaseGLPI(tickets, timelines)
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)

    auth = AuthorizationService(glpi)
    case_service = build_case_retrieval(auth, encoder=encoder, index_dir=index_dir)

    # 1. Queda do GLPI na busca por descrição: aborta na 1ª tentativa com source_unavailable!
    glpi.fail_reads = True
    glpi.get_by_id_calls = 0
    outage = case_service.search(Principal.staff(7), description="VPN cai após segundos")
    assert outage["status"] == "source_unavailable"
    assert outage["incomplete"] is True
    assert glpi.get_by_id_calls == 1

    # No backend real, a mensagem deve informar indisponibilidade (index_unavailable),
    # NUNCA "restrita para esta sessão"!
    class CasePlannerAdapter:
        def plan_tools(self, question, history):
            return ToolPlan(routes=("cases",), case_query=question)

        def generate(self, question, evidence, history):
            raise AssertionError("Não deve chamar Gemini sem evidência recuperada")

    harness = make_harness(tmp_path, authorization=auth, adapter=CasePlannerAdapter())
    harness.backend.case_retriever = case_service
    try:
        info, token = harness.start()
        reply = harness.backend.handle_message(
            info.thread_id,
            "A VPN cai depois de alguns segundos. O que resolveu antes?",
            session_token=token,
        )
        assert reply.answer_status == "index_unavailable"
        assert "restrita para esta sessão" not in reply.text
        assert "não está disponível" in reply.text

        # 2. GLPI voltou, mas todas as soluções foram revogadas -> no_evidence / insufficient_evidence
        # (também sem acusar falsa restrição de sessão para staff!).
        glpi.fail_reads = False
        glpi.timelines.clear()
        revoked = case_service.search(Principal.staff(7), description="VPN cai após segundos")
        assert revoked["status"] == "no_evidence"
        assert revoked["reason"] == "insufficient_evidence"
        revoked_reply = harness.backend.handle_message(
            info.thread_id,
            "A VPN cai depois de alguns segundos. O que resolveu antes?",
            session_token=token,
        )
        assert revoked_reply.answer_status == "no_evidence"
        assert "restrita para esta sessão" not in revoked_reply.text

        # 3. Falhas do Gemini em planejamento são convertidas em 503 sanitizado, sem vazar segredo.
        for raw_exc, expected_code in (
            (ModelTimeout("chave AIzaSySECRET timeout"), "model_timeout"),
            (ModelRateLimited("429 AIzaSySECRET quota"), "model_rate_limited"),
            (ModelUnavailable("503 AIzaSySECRET internal"), "model_unavailable"),
        ):
            harness.adapter.plan_tools = lambda *_, exc=raw_exc: (_ for _ in ()).throw(exc)
            with pytest.raises(ChatBackendError) as caught:
                harness.backend.handle_message(
                    info.thread_id, "Como configuro VPN no Windows?", session_token=token
                )
            assert caught.value.status_code == 503
            assert caught.value.code == expected_code
            assert "AIzaSySECRET" not in caught.value.message
    finally:
        harness.close()


def test_failed_candidate_preserves_active_generation_and_blocks_fabricated_citations(tmp_path):
    """Revalida preservação da geração ativa em falha de sync e bloqueio de citações inventadas."""
    encoder = semantic_encoder()
    store = LocalIndexStore(tmp_path / "idx", "article", embedding=encoder.config)
    manifest_path = store.directory / "sync_manifest.json"

    articles_v1 = [
        {
            "id": 101,
            "title": "Configuração de VPN no Windows",
            "content": "<p>Passo 1: instale o cliente VPN corporativo e conecte via TCP 443.</p>",
            "source_reference": "/Knowledgebase/Article",
        }
    ]
    first = run_sync(
        store=store,
        collect_fn=lambda: CollectionBatch(articles_v1, True),
        prepare_fn=lambda item: encoder.prepare_source(item, source_type="article"),
        encode_fn=encoder.encode_chunks,
        manifest_path=manifest_path,
    )
    assert first.status == "published"
    gen_v1 = store.active_generation_id()

    # Tentativa de atualização com falha no encoder não troca ACTIVE nem perde os dados v1.
    articles_v2 = [
        {
            "id": 101,
            "title": "Configuração de VPN no Windows v2",
            "content": "<p>Passo 1: texto modificado que falhará antes de publicar.</p>",
            "source_reference": "/Knowledgebase/Article",
        }
    ]
    with pytest.raises(EmbeddingUnavailable):
        run_sync(
            store=store,
            collect_fn=lambda: CollectionBatch(articles_v2, True),
            prepare_fn=lambda item: encoder.prepare_source(item, source_type="article"),
            encode_fn=lambda _chunks: (_ for _ in ()).throw(EmbeddingUnavailable("falha CPU")),
            manifest_path=manifest_path,
        )
    assert store.active_generation_id() == gen_v1
    with store.open_active() as active:
        assert active.generation_id == gen_v1
        assert "TCP 443" in active.corpus.chunks[0]["content"]

    # Citação fabricada (artigo inexistente 999) e código sem suporte (VPN-ERR-999) são bloqueados!
    class HallucinatingAdapter:
        bad_answer = "Siga o artigo 999 para corrigir."

        def plan_tools(self, question, history):
            return ToolPlan(routes=("articles",), article_query=question)

        def generate(self, question, evidence, history):
            return GenerationResult(
                self.bad_answer, "fixture", 20, prompt_evidence=tuple(dict(e) for e in evidence)
            )

    adapter = HallucinatingAdapter()
    harness = make_harness(tmp_path / "chat", adapter=adapter)
    try:
        info, token = harness.start()
        for hallucination in (
            "Consulte o artigo 999 para configurar a VPN.",
            "Aplique o código VPN-HACK-999 conforme [ing-01-v2:article:1:0000].",
            "Basta reiniciar o computador (sem nenhuma citação).",
        ):
            adapter.bad_answer = hallucination
            reply = harness.backend.handle_message(
                info.thread_id, "Como configurar a VPN no Windows?", session_token=token
            )
            assert reply.answer_status == "no_evidence"
            assert reply.sources == []
            assert hallucination not in reply.text
    finally:
        harness.close()


def test_write_guards_extensions_blocked_concurrency_partial_uncertain_and_profile_isolation(
    tmp_path,
):
    """Revalida bloqueio de EXT-01..04, concorrência, partial/uncertain, retomada e troca de perfil."""
    auth = AuthorizationService(None)
    staff = Principal.staff(7)
    client_p = Principal.client(12)

    for blocked in (
        "ranking_global",
        "update_ticket",
        "assign_technician",
        "add_solution",
        "add_private_followup",
    ):
        for principal in (staff, client_p):
            with pytest.raises(ToolDenied):
                auth.authorize_tool(principal, blocked)
    with pytest.raises(ToolDenied):
        auth.authorize_tool(client_p, "open_ticket")
    with pytest.raises(AccessDenied):
        auth.ranking_global(staff)

    # Concorrência + isolamento de sessão/troca de perfil via HTTP.
    factory = WriteFactory(tmp_path / "conc")
    with TestClient(factory.app()) as c1, TestClient(factory.app()) as c2:
        thread = start(c1)
        preview = show(c1, thread, OPEN)
        assert not factory.glpi.calls

        # Troca de perfil em outra sessão; confirmação simultânea na mesma sessão gera só 1 criação.
        c2.cookies.set(SESSION_COOKIE, c1.cookies.get(SESSION_COOKIE))
        with ThreadPoolExecutor(2) as pool:
            res = list(pool.map(lambda c: decide(c, thread, preview), [c1, c2]))
        assert all(r.status_code == 200 for r in res)
        assert factory.glpi.calls == [
            ("ticket", ("Sem rede", "Cabo ok.\nSem acesso.", 1, 3)),
            ("requester", 456, 12),
        ]

    # Falha parcial preserva ticket_id sem recriar; reinício em executing com recibo vira uncertain sem POST.
    partial_factory = WriteFactory(tmp_path / "partial")
    partial_factory.glpi.fail = "partial"
    with TestClient(partial_factory.app()) as c:
        t = start(c)
        p = show(c, t, OPEN)
        r = decide(c, t, p).json()["reply"]
        assert r["status"] == "partial" and r["ticket_id"] == 456
        calls_after_partial = list(partial_factory.glpi.calls)
        # Repetir confirmação devolve o mesmo resultado parcial sem novo POST.
        assert decide(c, t, p).json()["reply"] == r
        assert partial_factory.glpi.calls == calls_after_partial

    uncertain_factory = WriteFactory(tmp_path / "uncertain")
    with TestClient(uncertain_factory.app()) as c:
        t = start(c)
        p = show(c, t, FOLLOW)
        tok = c.cookies.get(SESSION_COOKIE)
        PendingActionStore(uncertain_factory.db).confirm(t, 42, p["action_id"], p["version"])
        claimed, _ = claim_action_execution(p["action_id"], p["version"], uncertain_factory.db)
        assert claimed is True
        save_ticket_receipt(p["action_id"], 45, uncertain_factory.db)
    with TestClient(uncertain_factory.app()) as c_restarted:
        c_restarted.cookies.set(SESSION_COOKIE, tok)
        resumed = decide(c_restarted, t, p).json()["reply"]
        assert resumed["status"] == "uncertain" and resumed["ticket_id"] == 45
        assert not uncertain_factory.glpi.calls


def test_runtime_sqlite_state_is_not_tracked_in_git():
    """Garante que nenhum banco/índice mutável de runtime em data/ está versionado no Git."""
    proc = subprocess.run(
        ["git", "ls-files", "data"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip("Git indisponível no ambiente de teste.")
    tracked = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert tracked == [], f"Arquivos mutáveis de runtime em data/ não devem ser versionados: {tracked}"


def test_release_gate_blocks_missing_mandatory_evidence_and_keeps_ext_and_10x_outside_gate(
    tmp_path: Path,
):
    """Confere o gate da FIN-05: pendências obrigatórias bloqueiam Done; EXT-01..04 e OPT-01 não bloqueiam."""
    from scripts.verificar_release_fin05 import (
        MANDATORY_EVIDENCE_DOCS,
        build_release_report,
        evaluate_release_gate,
        main as release_main,
    )

    # 1. No repositório atual, verificações offline da FIN-05 passam, e EXT/OPT-01 não bloqueiam gate.
    live_report = build_release_report(mode="offline")
    assert live_report["fin05_offline_checks_ok"] is True
    out_ids = {item["id"]: item for item in live_report["mvp_gate"]["out_of_mvp_gate"]}
    assert set(out_ids) == {"EXT-01..04", "OPT-01"}
    assert all(item["blocks_mvp_done"] is False for item in out_ids.values())

    # 2. Árvore sintética: bloqueia quando há [preencher] ou falta FIN-04 / 2ª máquina,
    # e libera imediatamente quando todos os critérios obrigatórios têm evidência,
    # mesmo sem executar OPT-01 (10×) e mantendo EXT-01..04 desabilitadas!
    for rel in (*MANDATORY_EVIDENCE_DOCS, "docs/FIN-04.md"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Evidência verificada\n", encoding="utf-8")

    (tmp_path / "docs" / "FIN-01-registro-maquina.md").write_text(
        "- Integrante e dupla:\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "sim-04-registro-de-validacao.md").write_text(
        "Resultado: [preencher]\n", encoding="utf-8"
    )
    blocked = evaluate_release_gate(tmp_path)
    assert blocked["can_mark_area08_done"] is False
    blocker_tasks = {b["task"] for b in blocked["pending_mandatory_blockers"]}
    assert {"FIN-01", "SIM-04"} <= blocker_tasks

    # Preenchendo as evidências obrigatórias (sem OPT-01 e com EXT desligadas) -> gate liberado!
    (tmp_path / "docs" / "FIN-01-registro-maquina.md").write_text(
        "- Integrante e dupla: Dupla 2 — Máquina 2 validada\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "sim-04-registro-de-validacao.md").write_text(
        "Resultado: 100% validado e revisado.\n", encoding="utf-8"
    )
    cleared = evaluate_release_gate(tmp_path)
    assert cleared["can_mark_area08_done"] is True
    assert cleared["pending_mandatory_blockers"] == []

    # A mera existência do roteiro FIN-04 não conclui a participação coletiva.
    (tmp_path / "docs" / "FIN-04.md").write_text(
        "FIN04_ACCEPTANCE_STATUS: pending\n", encoding="utf-8"
    )
    partial = evaluate_release_gate(tmp_path)
    assert partial["can_mark_area08_done"] is False
    assert any(b["task"] == "FIN-04" for b in partial["pending_mandatory_blockers"])

    # CLI em modo offline retorna 0 para os checks da FIN-05 e 2 quando --enforce-closure-gate
    # encontra pendências obrigatórias reais ainda abertas na Área 08.
    assert release_main(["--mode", "offline"]) == 0
    if not live_report["mvp_gate"]["can_mark_area08_done"]:
        assert release_main(["--mode", "offline", "--enforce-closure-gate"]) == 2

