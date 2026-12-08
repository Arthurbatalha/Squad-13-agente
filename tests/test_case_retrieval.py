"""SIM-01: testes automatizados de recuperação de casos semelhantes.

Valida busca por descrição e por ID de chamado, exclusão do próprio alvo,
ranking por conteúdo semântico (não só categoria), limites 8/4/2, orçamento de
contexto, vínculo problema↔solução em casos multi-chunk, conjunto permitido
vazio e invalidação por alteração remota (`projection_hash`).
Todos os testes rodam sem chamadas reais ao GLPI nem ao Gemini.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import requests

import pytest

from src.authorization.policies import Principal, ToolDenied
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPICollection
from src.rag.case_retrieval import CaseRetrievalService, build_case_retrieval
from src.rag.embeddings import EmbeddingService
from src.rag.local_index import LocalIndexStore
from src.rag.retrieval import RetrievalConfig
from src.rag.sync_runtime import build_case_sync_coordinator
from test.embedding_fakes import ModelSpy, unit

STAFF = Principal.staff(7)
CLIENT_A = Principal.client(101)
CLIENT_B = Principal.client(102)


def _member(user_id: int, role: str, login: str, *, member_type: str = "User") -> dict:
    return {
        "id": user_id,
        "role": role,
        "type": member_type,
        "name": login,
        "firstname": f"Nome{user_id}",
        "realname": f"Sobrenome{user_id}",
        "display_name": f"Sobrenome{user_id} Nome{user_id}",
        "href": f"/front/user.form.php?id={user_id}",
    }


def make_ticket(
    ticket_id: int,
    *,
    title: str,
    problem: str,
    category_id: int = 1,
    category_name: str = "Rede e Conectividade",
    status: int = 6,
    is_deleted: bool = False,
    requester_id: int = 101,
    assigned_id: int | None = 7,
) -> dict:
    team = [_member(requester_id, "requester", f"cli.{requester_id}")]
    if assigned_id is not None:
        team.append(_member(assigned_id, "assigned", f"tec.{assigned_id}"))
    return {
        "id": ticket_id,
        "name": title,
        "content": f"<p>{problem}</p>",
        "status": {"id": status, "name": "Fechado" if status == 6 else ("Solucionado" if status == 5 else "Em atendimento")},
        "category": {"id": category_id, "name": category_name},
        "priority": 3,
        "is_deleted": is_deleted,
        "date": "2026-01-10T10:00:00+00:00",
        "date_solve": "2026-01-11T12:00:00+00:00" if status in (5, 6) else None,
        "date_close": "2026-01-12T12:00:00+00:00" if status == 6 else None,
        "team": team,
    }


def make_solution_timeline(
    ticket_id: int,
    sol_id: int,
    solution_text: str,
    *,
    created_at: str = "2026-01-11T12:00:00+00:00",
    updated_at: str = "2026-01-11T14:00:00+00:00",
    private_note: str | None = None,
) -> list[dict]:
    entries = []
    if private_note:
        entries.append({
            "type": "Followup",
            "item": {
                "id": sol_id * 10,
                "content": f"<p>{private_note}</p>",
                "is_private": 1,
                "date": "2026-01-11T11:00:00+00:00",
                "user": {"id": 7, "name": "tec.7"},
            },
        })
    entries.append({
        "type": "Solution",
        "item": {
            "id": sol_id,
            "itemtype": "Ticket",
            "items_id": ticket_id,
            "content": f"<p>{solution_text}</p>",
            "status": 2,
            "date_creation": created_at,
            "date_mod": updated_at,
            "user": {"id": 2, "name": "glpi"},
        },
    })
    return entries


class CaseFakeGLPI:
    def __init__(self, tickets: dict[int, dict], timelines: dict[int, list[dict]]):
        self.tickets = deepcopy(tickets)
        self.timelines = deepcopy(timelines)
        self.fail_reads = False

    def get_by_id(self, endpoint: str, item_id: int) -> dict:
        if self.fail_reads:
            raise requests.ConnectionError("GLPI indisponível")
        assert endpoint == "/Assistance/Ticket"
        if item_id not in self.tickets:
            resp = requests.Response()
            resp.status_code = 404
            raise requests.HTTPError("404", response=resp)
        return deepcopy(self.tickets[item_id])

    def get_timeline(self, ticket_id: int) -> GLPICollection:
        if self.fail_reads:
            raise requests.ConnectionError("GLPI indisponível")
        rows = deepcopy(self.timelines.get(ticket_id, []))
        return GLPICollection(f"/Assistance/Ticket/{ticket_id}/Timeline", rows, len(rows), 1)

    def search_all(self, endpoint: str) -> GLPICollection:
        if self.fail_reads:
            raise requests.ConnectionError("GLPI indisponível")
        if endpoint == "/Assistance/Ticket":
            rows = [deepcopy(self.tickets[k]) for k in sorted(self.tickets)]
            return GLPICollection(endpoint, rows, len(rows), 1)
        if endpoint.endswith("/Timeline"):
            tid = int(endpoint.split("/")[-2])
            return self.get_timeline(tid)
        raise AssertionError(f"Endpoint inesperado: {endpoint}")


def semantic_encoder() -> EmbeddingService:
    """Encoder determinístico que mapeia temas semânticos por conteúdo (não categoria)."""

    def vector_for(text: str):
        lower = text.casefold()
        has_vpn = any(term in lower for term in ("vpn", "túnel", "tunel", "udp 500"))
        has_wifi = any(term in lower for term in ("wi-fi", "visitantes", "ssid"))
        has_print = any(term in lower for term in ("papel", "atolando", "atolamento", "rolete", "impressora"))
        has_erp = any(term in lower for term in ("erp", "fiscal", "nota"))
        if has_vpn:
            return unit(0)
        if has_print:
            return unit(1)
        if has_wifi:
            return unit(2)
        if has_erp:
            return unit(3)
        return unit(10)

    return EmbeddingService(model=ModelSpy(vector_for))


def publish_cases(root: Path, glpi: CaseFakeGLPI, encoder: EmbeddingService) -> str:
    coordinator = build_case_sync_coordinator(root, lambda: glpi, encoder)
    run = coordinator.run("manual")
    assert run.status in {"published", "no_changes"}
    assert run.active_generation is not None
    return run.active_generation


def build_standard_fixture() -> CaseFakeGLPI:
    tickets = {
        # ID 7: chamado ABERTO de queda de VPN (alvo da pergunta 16 — não está no índice!).
        7: make_ticket(
            7,
            title="Túnel corporativo desconectando em home office",
            problem="O túnel corporativo cai após alguns segundos conectado.",
            category_id=1,
            category_name="Rede e Conectividade",
            status=2,
            requester_id=101,
        ),
        # ID 21: caso solucionado de VPN (mesma categoria Rede, conteúdo de VPN).
        21: make_ticket(
            21,
            title="Conexão VPN caindo fora do escritório",
            problem="A VPN desconecta sozinha após poucos segundos.",
            category_id=1,
            category_name="Rede e Conectividade",
            status=6,
            requester_id=102,
        ),
        # ID 22: caso solucionado de Wi-Fi visitantes (MESMA categoria Rede, sintoma DIFERENTE!).
        22: make_ticket(
            22,
            title="Convidado sem acesso ao Wi-Fi de visitantes",
            problem="O SSID de visitantes recusa a senha da recepção.",
            category_id=1,
            category_name="Rede e Conectividade",
            status=6,
            requester_id=102,
        ),
        # ID 31: caso solucionado de atolamento de impressora (pergunta 15).
        31: make_ticket(
            31,
            title="Folha presa na bandeja da impressora",
            problem="Papel atolando repetidamente ao puxar da bandeja 2.",
            category_id=4,
            category_name="Impressão",
            status=5,
            requester_id=102,
        ),
    }
    timelines = {
        7: [],
        21: make_solution_timeline(
            21, 210, "Porta UDP 500 bloqueada na origem; ajustado perfil VPN para TCP 443."
        ),
        22: make_solution_timeline(
            22, 220, "Voucher do portal cativo de visitantes renovado."
        ),
        31: make_solution_timeline(
            31, 310, "Rolete de tração substituído; testes sem atolamento."
        ),
    }
    return CaseFakeGLPI(tickets, timelines)


# ---------------------------------------------------------------------------
# 1. Busca por descrição, busca por ID (excluindo o próprio alvo) e conteúdo vs categoria
# ---------------------------------------------------------------------------

def test_search_by_description_ranks_by_content_not_just_category(tmp_path):
    """Perguntas 14 e 15: encontra por sintoma/conteúdo mesmo com vocabulário distinto; ignora Wi-Fi da mesma categoria."""
    glpi = build_standard_fixture()
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)

    service = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )

    # Pergunta 14 (VPN com vocabulário diferente: "túnel" em vez de "VPN").
    vpn_res = service.search(
        STAFF, description="O túnel corporativo cai depois de alguns segundos."
    )
    assert vpn_res["status"] == "evidence" and vpn_res["query_mode"] == "description"
    assert [c["source_id"] for c in vpn_res["cases"]] == [21]
    assert vpn_res["cases"][0]["solution_id"] == 210
    assert "UDP 500" in vpn_res["cases"][0]["solution"]
    # Caso 22 compartilha a categoria "Rede e Conectividade", mas tem sintoma de Wi-Fi -> não entra!
    assert 22 not in {c["source_id"] for c in vpn_res["cases"]}

    # Pergunta 15 (papel atolando na impressora).
    print_res = service.search(
        STAFF, description="Estou com papel atolando na impressora. O que resolveu?"
    )
    assert print_res["status"] == "evidence"
    assert [c["source_id"] for c in print_res["cases"]] == [31]
    assert "Rolete de tração" in print_res["cases"][0]["solution"]


def test_search_by_ticket_id_authorizes_target_and_excludes_self_open_or_closed(tmp_path):
    """Pergunta 16: lê o chamado alvo autorizado (aberto ou fechado) e exclui o próprio ID."""
    glpi = build_standard_fixture()
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)
    service = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )

    # Alvo aberto (ID 7) encontra o caso solucionado 21.
    open_target = service.search(STAFF, ticket_id=7)
    assert open_target["status"] == "evidence"
    assert open_target["query_mode"] == "ticket_id" and open_target["target_ticket_id"] == 7
    assert [c["source_id"] for c in open_target["cases"]] == [21]

    # Alvo fechado que JÁ ESTÁ no índice (ID 21): adiciona outro caso de VPN (ID 25) e comprova que 21 é excluído!
    glpi.tickets[25] = make_ticket(
        25,
        title="Queda constante na VPN corporativa",
        problem="Conexão VPN cai após 20 segundos.",
        status=6,
    )
    glpi.timelines[25] = make_solution_timeline(25, 250, "Atualizado cliente VPN e liberada UDP 500.")
    publish_cases(index_dir, glpi, encoder)

    closed_target = service.search(STAFF, ticket_id=21)
    assert closed_target["status"] == "evidence"
    returned_ids = [c["source_id"] for c in closed_target["cases"]]
    assert 21 not in returned_ids
    assert returned_ids == [25]


def test_search_by_ticket_id_denies_unauthorized_or_trashed_and_reports_source_failure(tmp_path):
    glpi = build_standard_fixture()
    glpi.tickets[99] = make_ticket(
        99, title="Na lixeira", problem="VPN cai", status=6, is_deleted=True
    )
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)
    service = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )

    # Chamado inexistente (999) e na lixeira (99) para staff -> access_denied.
    for denied_id in (99, 999):
        res = service.search(STAFF, ticket_id=denied_id)
        assert res["status"] == "access_denied"
        assert res["cases"] == [] and res["chunks"] == [] and res["context"] == ""

    # Cliente A (101) tentando buscar parecidos com o chamado 21 (cujo requester é 102) -> access_denied!
    foreign = service.search(CLIENT_A, ticket_id=21)
    assert foreign["status"] == "access_denied" and foreign["cases"] == []

    # Falha de comunicação com GLPI ao ler o chamado alvo -> source_unavailable (incomplete=True).
    glpi.fail_reads = True
    unavailable = service.search(STAFF, ticket_id=7)
    assert unavailable["status"] == "source_unavailable"
    assert unavailable["incomplete"] is True
    assert unavailable["cases"] == []


# ---------------------------------------------------------------------------
# 2. Limites 8/4/2, orçamento de contexto e vínculo problema↔solução multi-chunk
# ---------------------------------------------------------------------------

def test_enforces_8_candidates_4_final_chunks_2_per_source_and_context_budget(tmp_path):
    tickets = {}
    timelines = {}
    for idx in range(1, 11):
        tickets[idx] = make_ticket(
            idx,
            title=f"Queda de VPN filial {idx}",
            problem=f"Conexão VPN desconecta após {idx} segundos.",
            status=6,
        )
        timelines[idx] = make_solution_timeline(
            idx, 1000 + idx, f"Reconfigurada porta UDP 500 na filial {idx}."
        )
    glpi = CaseFakeGLPI(tickets, timelines)
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)

    cfg = RetrievalConfig(
        candidates_per_collection=8,
        max_chunks=4,
        max_chunks_per_source=2,
        context_max_tokens=640,
        min_similarity=0.45,
    )
    service = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir, config=cfg
    )
    result = service.search(STAFF, description="VPN desconectando após segundos")

    assert result["status"] == "evidence"
    assert len(result["chunks"]) == 4
    assert len(result["cases"]) == 4
    assert result["context_tokens"] <= 640


def test_multichunk_case_preserves_problem_solution_link_or_skips_when_solution_cannot_fit(tmp_path):
    """Em caso longo (2+ chunks), o problema não entra sem o chunk de solução vinculado."""
    long_problem = " ".join(["queda de túnel corporativo em rede externa"] * 18)
    long_solution = " ".join(["ajustar mtu para 1400 e trocar porta tcp 443 no cliente"] * 18)

    tickets = {
        50: make_ticket(50, title="Falha longa no túnel corporativo", problem=long_problem, status=6),
    }
    timelines = {
        50: make_solution_timeline(50, 500, long_solution),
    }
    glpi = CaseFakeGLPI(tickets, timelines)

    # O chunk de problema terá vetor unit(0) (igual à pergunta: score=1.0),
    # enquanto o chunk de solução terá vetor unit(4) (score=0.0 < min_similarity!).
    def split_vector(text: str):
        if "túnel" in text.casefold():
            return unit(0)
        return unit(4)

    encoder = EmbeddingService(model=ModelSpy(split_vector))
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)

    with LocalIndexStore(index_dir, "case", embedding=encoder.config).open_active() as active:
        assert len(active.corpus.chunks) >= 2

    # Com max_chunks_per_source=2, puxa automaticamente o chunk complementar com ## Solução!
    svc_ok = build_case_retrieval(
        AuthorizationService(glpi),
        encoder=encoder,
        index_dir=index_dir,
        config=RetrievalConfig(max_chunks=4, max_chunks_per_source=2, context_max_tokens=640),
    )
    res_ok = svc_ok.search(STAFF, description="queda de túnel corporativo")
    assert res_ok["status"] == "evidence"
    assert len(res_ok["cases"]) == 1
    case_chunks = res_ok["cases"][0]["chunks"]
    assert len(case_chunks) == 2
    assert any("## Solução" in c["content"] for c in case_chunks)
    assert any(c["selection_reason"] == "same_source_solution_support" for c in case_chunks)

    # Com max_chunks_per_source=1, não cabe o par problema+solução -> NÃO entrega problema solto!
    svc_strict = build_case_retrieval(
        AuthorizationService(glpi),
        encoder=encoder,
        index_dir=index_dir,
        config=RetrievalConfig(max_chunks=4, max_chunks_per_source=1, context_max_tokens=640),
    )
    res_strict = svc_strict.search(STAFF, description="queda de túnel corporativo")
    assert res_strict["status"] == "no_evidence"
    assert res_strict["cases"] == []


# ---------------------------------------------------------------------------
# 3. Conjunto permitido vazio, revogação remota (projection_hash), índice e tools
# ---------------------------------------------------------------------------

def test_empty_allowed_scope_remote_mutation_unpublished_corrupt_and_disabled_tool(tmp_path):
    glpi = build_standard_fixture()
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"

    # Antes da publicação -> not_published (no_evidence, sem falha).
    unpublished_svc = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )
    unpub = unpublished_svc.search(STAFF, description="VPN caindo")
    assert unpub["status"] == "no_evidence" and unpub["reason"] == "not_published"
    assert unpub["collections"]["case"]["state"] == "not_published"

    publish_cases(index_dir, glpi, encoder)

    # Conjunto permitido vazio via scope_resolver nunca amplia a busca.
    empty_scope_svc = build_case_retrieval(
        AuthorizationService(glpi),
        encoder=encoder,
        index_dir=index_dir,
        scope_resolver=lambda principal, kind: frozenset(),
    )
    empty_res = empty_scope_svc.search(STAFF, description="VPN caindo")
    assert empty_res["status"] == "no_evidence" and empty_res["reason"] == "empty_authorized_scope"
    assert empty_res["cases"] == []

    # Alteração remota da solução antes de novo sync invalida projection_hash e remove o caso do resultado!
    glpi.timelines[21] = make_solution_timeline(21, 210, "Texto alterado no GLPI sem reindexar.")
    live_svc = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )
    stale_res = live_svc.search(STAFF, description="VPN caindo")
    assert 21 not in {c["source_id"] for c in stale_res["cases"]}

    # Ferramenta similar_cases desabilitada ou entradas inválidas.
    disabled_svc = build_case_retrieval(
        AuthorizationService(glpi, disabled_tools={"similar_cases"}),
        encoder=encoder,
        index_dir=index_dir,
    )
    with pytest.raises(ToolDenied):
        disabled_svc.search(STAFF, description="VPN caindo")

    for bad_kwargs in (
        {"description": ""},
        {"description": "   "},
        {"ticket_id": 0},
        {"ticket_id": -3},
    ):
        with pytest.raises(ValueError):
            live_svc.search(STAFF, **bad_kwargs)
    for bad_type in ({"ticket_id": True}, {"ticket_id": "7"}, {"description": 123}):
        with pytest.raises(TypeError):
            live_svc.search(STAFF, **bad_type)

    # Corrupção do ponteiro ACTIVE -> index_unavailable (incomplete=True).
    (index_dir / "case" / "ACTIVE").write_text("corrompido", encoding="utf-8")
    corrupt_res = live_svc.search(STAFF, description="VPN caindo")
    assert corrupt_res["status"] == "index_unavailable" and corrupt_res["incomplete"] is True
