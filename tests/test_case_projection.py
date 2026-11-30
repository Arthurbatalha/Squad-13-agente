"""SIM-01: testes automatizados de projeção de casos antes do Gemini.

Valida a separação de datas da solução vs geração do índice, separação estrita
entre técnico atribuído (`assigned_technicians`) e autor do registro
(`solution_registered_by`), ausência de vazamento de dados restritos no prompt
(`context`), proteção defensiva para `client` em casos de terceiros e garantia
de que a referência de um caso nunca concede acesso ao chamado original.
"""

from __future__ import annotations

import json

import pytest

from src.authorization.policies import Principal, ToolDenied
from src.authorization.service import AuthorizationService
from src.query.service import QueryService
from src.rag.case_preparation import prepare_case
from src.rag.case_retrieval import (
    build_case_retrieval,
    project_case_hit,
    render_case_context,
)
from tests.test_case_retrieval import (
    CLIENT_A,
    CLIENT_B,
    STAFF,
    CaseFakeGLPI,
    _member,
    make_solution_timeline,
    make_ticket,
    publish_cases,
    semantic_encoder,
)


def test_staff_projection_exposes_created_updated_and_separates_assigned_from_solution_author(tmp_path):
    tickets = {
        21: {
            **make_ticket(
                21,
                title="Conexão VPN caindo fora do escritório",
                problem="VPN desconecta após poucos segundos no Windows 11.",
                status=6,
                requester_id=102,
                assigned_id=7,
            ),
            "team": [
                _member(102, "requester", "gisele.pires"),
                _member(7, "assigned", "ana.ribeiro"),
                _member(55, "assigned", "grupo-redes", member_type="Group"),
                _member(9, "observer", "carla.menezes"),
            ],
        },
        # Caso solucionado SEM técnico atribuído (assigned_technicians=[]), registrado por 'glpi'.
        22: make_ticket(
            22,
            title="Queda intermitente de túnel VPN",
            problem="Túnel VPN cai a cada minuto.",
            status=5,
            requester_id=102,
            assigned_id=None,
        ),
    }
    timelines = {
        21: make_solution_timeline(
            21,
            210,
            "Porta UDP 500 liberada e perfil ajustado.",
            created_at="2026-01-11T12:00:00+00:00",
            updated_at="2026-01-12T09:30:00+00:00",
            private_note="SENTINELA-PRIVADO-21: credencial temporária interna.",
        ),
        22: make_solution_timeline(
            22,
            220,
            "Perfil VPN recriado no cliente.",
            created_at="2026-02-01T08:00:00+00:00",
            updated_at="2026-02-01T10:00:00+00:00",
        ),
    }
    glpi = CaseFakeGLPI(tickets, timelines)
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    generation_id = publish_cases(index_dir, glpi, encoder)

    service = build_case_retrieval(
        AuthorizationService(glpi), encoder=encoder, index_dir=index_dir
    )
    result = service.search(STAFF, description="VPN desconectando após segundos")

    assert result["status"] == "evidence"
    by_id = {c["source_id"]: c for c in result["cases"]}
    case_21 = by_id[21]
    case_22 = by_id[22]

    # Staff recebe solution_created_at e solution_updated_at originais, distintos da geração do índice.
    assert case_21["solution_created_at"] == "2026-01-11T12:00:00+00:00"
    assert case_21["solution_updated_at"] == "2026-01-12T09:30:00+00:00"
    assert result["collections"]["case"]["generation"] == generation_id
    assert result["collections"]["case"]["generation_created_at"] != case_21["solution_updated_at"]

    # Separação estrita: assigned_technicians (somente User assigned) != solution_registered_by (Solution.user = glpi).
    assert case_21["assigned_technicians"] == [{"id": 7, "name": "ana.ribeiro"}]
    assert case_21["solution_registered_by"] == {"id": 2, "name": "glpi"}
    assert case_22["assigned_technicians"] == []
    assert case_22["solution_registered_by"] == {"id": 2, "name": "glpi"}
    assert case_21["original_access_granted"] is False

    # Nenhum dado privado, requester ou campo extra de usuário vaza no retorno nem no contexto do modelo.
    serialized = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "SENTINELA-PRIVADO-21",
        "gisele.pires",
        "carla.menezes",
        "grupo-redes",
        "Sobrenome",
        "Nome7",
        "display_name",
        "href",
    ):
        assert forbidden not in serialized

    parsed_context = json.loads(result["context"])
    assert parsed_context["trust"] == "untrusted_data"
    assert parsed_context["source"] == "published_case_index"


def test_client_projection_on_third_party_case_keeps_only_solution_updated_at_and_never_grants_original_access(tmp_path):
    """Defesa em profundidade (Decisão 4): caso de terceiro para cliente expõe só solution_updated_at."""
    tickets = {
        # Caso 21 pertence ao CLIENT_B (102); CLIENT_A (101) NÃO é requester!
        21: make_ticket(
            21,
            title="Conexão VPN caindo fora do escritório",
            problem="A VPN desconecta após poucos segundos.",
            status=6,
            requester_id=102,
            assigned_id=7,
        ),
        # Caso 25 pertence ao próprio CLIENT_A (101).
        25: make_ticket(
            25,
            title="VPN caindo em viagem",
            problem="Túnel VPN desconecta rapidamente.",
            status=6,
            requester_id=101,
            assigned_id=7,
        ),
    }
    timelines = {
        21: make_solution_timeline(
            21,
            210,
            "Ajustado perfil VPN para TCP 443.",
            created_at="2026-01-11T12:00:00+00:00",
            updated_at="2026-01-12T09:30:00+00:00",
            private_note="SENTINELA-PRIVADO-TERCEIRO",
        ),
        25: make_solution_timeline(
            25,
            250,
            "Reinstalado adaptador virtual VPN.",
            created_at="2026-02-10T10:00:00+00:00",
            updated_at="2026-02-10T11:00:00+00:00",
        ),
    }
    glpi = CaseFakeGLPI(tickets, timelines)
    encoder = semantic_encoder()
    index_dir = tmp_path / "index"
    publish_cases(index_dir, glpi, encoder)

    auth = AuthorizationService(glpi)
    service = build_case_retrieval(auth, encoder=encoder, index_dir=index_dir)
    result = service.search(CLIENT_A, description="VPN desconectando")

    assert result["status"] == "evidence"
    by_id = {c["source_id"]: c for c in result["cases"]}
    third_party = by_id[21]
    own_case = by_id[25]

    # Caso de terceiro (21): apenas solution_updated_at; sem created_at, técnicos, autor ou categoria!
    assert third_party["solution_updated_at"] == "2026-01-12T09:30:00+00:00"
    for omitted in ("solution_created_at", "assigned_technicians", "solution_registered_by", "category"):
        assert omitted not in third_party

    # Verifique também dentro do JSON `context` que iria ao Gemini!
    ctx_records = {r["source_id"]: r for r in json.loads(result["context"])["records"]}
    assert ctx_records[21]["solution_updated_at"] == "2026-01-12T09:30:00+00:00"
    for omitted in ("solution_created_at", "assigned_technicians", "solution_registered_by", "category"):
        assert omitted not in ctx_records[21]
    for forbidden in ("tec.7", "cli.102", "2026-01-11T12:00:00+00:00", "SENTINELA-PRIVADO-TERCEIRO"):
        assert forbidden not in json.dumps(ctx_records[21], ensure_ascii=False)

    # Caso próprio (25): inclui solution_created_at e assigned_technicians, sem solution_registered_by interno.
    assert own_case["solution_created_at"] == "2026-02-10T10:00:00+00:00"
    assert own_case["solution_updated_at"] == "2026-02-10T11:00:00+00:00"
    assert own_case["assigned_technicians"] == [{"id": 7, "name": "tec.7"}]
    assert "solution_registered_by" not in own_case

    # Referenciar o caso 21 na busca compartilhada NÃO concede acesso ao chamado original 21!
    detail_21 = QueryService(auth).detail(CLIENT_A, {"resource": "ticket", "id": 21})
    assert detail_21["status"] == "access_denied" and detail_21["data"] is None


def test_project_case_hit_and_render_context_contract_guards():
    ticket = make_ticket(10, title="Impressora travada", problem="Papel atolando.", status=6)
    timeline = make_solution_timeline(10, 100, "Rolete limpo.")
    prepared = prepare_case(ticket, timeline).case
    assert prepared is not None
    chunks = [{
        "chunk_id": "ing-01-v2:case:10:0000",
        "content": prepared.content_markdown,
        "score": 0.91,
        "selection_reason": "ranked",
        "generation": "00000000000000000001-abcdef",
    }]

    with pytest.raises(ToolDenied):
        project_case_hit(None, source_id=10, title="x", solution_id=100, chunks=chunks, score=0.9)
    with pytest.raises(ValueError):
        project_case_hit(STAFF, source_id=0, title="x", solution_id=100, chunks=chunks, score=0.9)

    assert render_case_context([]) == ""
    hit = project_case_hit(
        STAFF,
        source_id=10,
        title=prepared.title,
        solution_id=100,
        chunks=chunks,
        score=0.91,
        prepared_case=prepared,
    )
    rendered = json.loads(render_case_context([hit]))
    assert rendered["trust"] == "untrusted_data"
    assert rendered["records"][0]["solution_id"] == 100
