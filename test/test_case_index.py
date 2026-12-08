"""SIM-04: integração de casos com LocalIndexStore real (Alternativa C: MiniLM, sem Chroma/E5).

Camadas reais: `collect_eligible_cases` -> `EmbeddingService.prepare_case` ->
`run_sync` -> `LocalIndexStore` (geração, ACTIVE, manifesto) ->
`CaseRetrievalService` / `PublishedRetrieval` com `AuthorizationService` real.
Simulados: GLPI (FakeGLPI em memória) e o modelo MiniLM (`ModelSpy`, vetores por
marcador, sem pesos nem rede). Ver o registro de limites em
docs/perguntas-de-referencia.md: este arquivo NÃO prova qualidade semântica do
MiniLM real nem funcionamento com o GLPI ao vivo.
"""

import copy
import json
from pathlib import Path
import sys

import pytest
import requests

PROJECT_ROOT = next(
    parent for parent in Path(__file__).resolve().parents if (parent / "src").is_dir()
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.authorization import AuthorizationService, Principal
from src.glpi_integration.GLPI_Client import GLPICollection
from src.rag.case_preparation import collect_eligible_cases
from src.rag.case_retrieval import CaseRetrievalService
from src.rag.embeddings import EmbeddingService, EmbeddingUnavailable
from src.rag.local_index import LocalIndexStore
from src.rag.retrieval import PublishedRetrieval, RetrievalConfig
from src.rag.sync import CollectionBatch, run_sync
from test.embedding_fakes import ModelSpy, unit

STAFF = Principal.staff(7)

# --- Modelo sintético: vetor por marcador de assunto --------------------------------

TOPICS = {"MARCA_VPN": 0, "MARCA_EXCEL": 1, "MARCA_IMPRESSORA": 2, "CONSULTA_SEM_RELACAO": 20}


def topic_vector(text):
    for marker, axis in TOPICS.items():
        if marker in text:
            return unit(axis)
    return unit(10)


# --- GLPI em memória (mesma superfície de leitura usada pela autorização) -------------


class FakeGLPI:
    def __init__(self):
        self.tickets: dict[int, dict] = {}
        self.timelines: dict[int, list] = {}
        self.articles: list[dict] = []

    def add_ticket(self, ticket, timeline):
        self.tickets[ticket["id"]] = ticket
        self.timelines[ticket["id"]] = timeline

    def _ticket(self, ticket_id):
        try:
            return self.tickets[int(ticket_id)]
        except (KeyError, ValueError):
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError("404", response=response)

    def get_by_id(self, endpoint, item_id):
        assert endpoint == "/Assistance/Ticket"
        return copy.deepcopy(self._ticket(item_id))

    def search_all(self, endpoint, start=0, limit=25):
        if endpoint == "/Assistance/Ticket":
            rows = list(self.tickets.values())
        elif endpoint == "/Knowledgebase/Article":
            rows = self.articles
        elif endpoint.startswith("/Assistance/Ticket/") and endpoint.endswith("/Timeline"):
            rows = self.timelines[int(endpoint.split("/")[3])]
        else:
            raise AssertionError(f"endpoint inesperado: {endpoint}")
        return GLPICollection(endpoint, copy.deepcopy(rows), len(rows), 1)


class FakeDetail:
    """Detalhe do chamado-alvo (CON-05) sem depender da camada de consulta."""

    def __init__(self, glpi):
        self.glpi = glpi

    def detail(self, principal, query):
        ticket = self.glpi.tickets.get(query["id"])
        if ticket is None or ticket.get("is_deleted"):
            return {"status": "access_denied"}
        return {"status": "success", "data": {"title": ticket["name"], "content": ticket["content"]}}


def make_ticket(ticket_id, marker, *, solution_text, status=(5, "Solucionado"), **overrides):
    ticket = {
        "id": ticket_id,
        "name": f"Falha recorrente {marker.lower()}",
        "content": f"<p>{marker}: falha reproduzível no Windows 11 versão 23H2.</p>",
        "status": {"id": status[0], "name": status[1]},
        "is_deleted": False,
        "category": {"id": 3, "name": "Software"},  # mesma categoria para todos
        "date": "2026-02-01 09:00:00",
        "date_solve": "2026-02-02 10:00:00",
        "date_close": None,
        "team": [
            {"type": "User", "role": "requester", "id": 101, "name": "a.cliente"},
            {"type": "User", "role": "assigned", "id": 7, "name": "ana.ribeiro"},
        ],
    }
    ticket.update(overrides)
    return ticket, [solution_entry(ticket_id * 10, solution_text)]


def solution_entry(sol_id, text, **item):
    base = {
        "id": sol_id, "content": f"<p>{text}</p>", "status": 2,
        "date_creation": "2026-02-02 10:00:00", "date_mod": "2026-02-02 10:00:00",
        "user": {"id": 8, "name": "carlos.souza"},
    }
    base.update(item)
    return {"type": "Solution", "item": base}


def seed(glpi):
    glpi.add_ticket(*make_ticket(601, "MARCA_VPN", solution_text="Reinstale o cliente VPN 5.3 e reinicie o serviço."))
    glpi.add_ticket(*make_ticket(602, "MARCA_VPN", solution_text="Limpe o cache do cliente VPN e reconecte."))
    glpi.add_ticket(*make_ticket(603, "MARCA_EXCEL", solution_text="Atualize o Excel para a build 2410."))
    glpi.add_ticket(*make_ticket(604, "MARCA_IMPRESSORA", solution_text="Reinstale o driver da impressora."))
    # Inelegíveis que NUNCA podem entrar no índice
    glpi.add_ticket(*make_ticket(605, "MARCA_VPN", solution_text="Solução de chamado na lixeira.", is_deleted=True))
    glpi.add_ticket(*make_ticket(606, "MARCA_VPN", solution_text="Solução de chamado em atendimento.",
                                 status=(2, "Em atendimento")))
    glpi.add_ticket(
        {**make_ticket(607, "MARCA_VPN", solution_text="x")[0]},
        [{"type": "Followup", "item": {"id": 70, "content": "<p>resolvido</p>", "is_private": False}}],
    )
    glpi.add_ticket(*make_ticket(608, "MARCA_VPN", solution_text="Solução rejeitada."))
    glpi.timelines[608] = [solution_entry(6080, "Solução rejeitada.", status=4)]


def case_items(glpi):
    result = collect_eligible_cases(glpi, strict=True)
    return CollectionBatch(
        [{"id": c.id, "title": c.title, "problem": c.problem,
          "source_reference": c.source_reference, "case": c} for c in result.cases],
        result.is_complete,
    )


def sync_cases(glpi, store, encoder, *, encode_fn=None):
    return run_sync(
        store=store,
        collect_fn=lambda: case_items(glpi),
        prepare_fn=lambda item: encoder.prepare_case(item["case"]),
        encode_fn=encode_fn or encoder.encode_chunks,
    )


@pytest.fixture
def lab(tmp_path):
    glpi = FakeGLPI()
    seed(glpi)
    encoder = EmbeddingService(model=ModelSpy(vector_for_text=topic_vector))
    store = LocalIndexStore(tmp_path, "case", embedding=encoder.config)
    report = sync_cases(glpi, store, encoder)
    authorization = AuthorizationService(glpi)
    service = CaseRetrievalService(
        store, authorization=authorization, encoder=encoder, detail_service=FakeDetail(glpi)
    )
    return type("Lab", (), {
        "glpi": glpi, "encoder": encoder, "store": store, "report": report,
        "authorization": authorization, "service": service, "root": tmp_path,
    })


def found_ids(result):
    return [case["source_id"] for case in result["cases"]]


VPN_QUERY = "MARCA_VPN o cliente VPN cai ao conectar no Windows 11"


# --- Publicação: só entram casos elegíveis ------------------------------------------


def test_indice_contem_somente_casos_elegiveis(lab):
    with lab.store.open_active() as active:
        ids = {chunk["source_id"] for chunk in active.corpus.chunks}
        assert all(chunk["source_type"] == "case" for chunk in active.corpus.chunks)
        assert all("solution_id" in chunk and "projection_hash" in chunk for chunk in active.corpus.chunks)
    # lixeira (605), em atendimento (606), sem Solution (607) e rejeitada (608) ficam de fora
    assert ids == {601, 602, 603, 604}


def test_indice_de_casos_e_separado_do_de_artigos(lab):
    assert (lab.root / "case").is_dir() and not (lab.root / "article").exists()


# --- Busca por descrição -------------------------------------------------------------


def test_busca_devolve_casos_semelhantes_com_solucao_e_metadados_staff(lab):
    result = lab.service.search(STAFF, description=VPN_QUERY)
    assert result["status"] == "evidence" and result["trust"] == "untrusted_data"
    assert set(found_ids(result)) == {601, 602}
    for case in result["cases"]:
        assert case["solution_id"] and case["solution"]
        assert case["original_access_granted"] is False  # citar o caso não abre o chamado original
        assert case["source_reference"] == "/Assistance/Ticket"
        assert case["solution_created_at"] and case["solution_updated_at"]
        assert [t["id"] for t in case["assigned_technicians"]] == [7]
        assert case["solution_registered_by"]["id"] == 8  # autor da Solution != técnico atribuído
    solutions = {c["source_id"]: c["solution"] for c in result["cases"]}
    assert "VPN 5.3" in solutions[601] and "cache" in solutions[602]


def test_mesma_categoria_com_outro_problema_nao_e_sugerida(lab):
    result = lab.service.search(STAFF, description=VPN_QUERY)
    assert 603 not in found_ids(result) and 604 not in found_ids(result)
    excel = lab.service.search(STAFF, description="MARCA_EXCEL o Excel trava ao abrir")
    assert found_ids(excel) == [603]


def test_ausencia_de_evidencia_nao_inventa_sugestao(lab):
    result = lab.service.search(STAFF, description="CONSULTA_SEM_RELACAO assunto desconhecido")
    assert result["status"] == "no_evidence" and result["reason"] == "insufficient_evidence"
    assert result["cases"] == [] and result["chunks"] == []


def test_limites_de_trechos_e_de_contexto(lab):
    result = lab.service.search(STAFF, description=VPN_QUERY)
    config = result["config"]
    assert len(result["chunks"]) <= config["max_chunks"]
    assert result["context_tokens"] <= config["context_max_tokens"]
    per_source = {}
    for chunk in result["chunks"]:
        per_source[chunk["source_id"]] = per_source.get(chunk["source_id"], 0) + 1
    assert max(per_source.values()) <= config["max_chunks_per_source"]


@pytest.mark.parametrize("kwargs,error", [
    ({}, ValueError), ({"description": "  "}, ValueError),
    ({"ticket_id": 0}, ValueError), ({"ticket_id": True}, TypeError), ({"ticket_id": "601"}, TypeError),
])
def test_entrada_invalida_e_rejeitada(lab, kwargs, error):
    with pytest.raises(error):
        lab.service.search(STAFF, **kwargs)


# --- Busca por ID: exclui o próprio chamado ------------------------------------------


def test_busca_por_id_exclui_o_proprio_caso_e_acha_o_semelhante(lab):
    result = lab.service.search(STAFF, ticket_id=601)
    assert result["query_mode"] == "ticket_id" and result["target_ticket_id"] == 601
    assert 601 not in found_ids(result)
    assert all(chunk["source_id"] != 601 for chunk in result["chunks"])
    assert 602 in found_ids(result)


def test_busca_por_id_inexistente_ou_negado(lab):
    result = lab.service.search(STAFF, ticket_id=999)
    assert result["status"] == "access_denied" and result["reason"] == "target_ticket_denied"
    assert result["cases"] == []


# --- Privacidade ponta a ponta ---------------------------------------------------------


def test_dados_pessoais_nao_chegam_ao_indice_nem_ao_contexto(lab):
    ticket, timeline = make_ticket(
        610, "MARCA_VPN",
        solution_text="Contato maria.souza@empresa.com CPF 123.456.789-09 trocou o certificado.",
    )
    lab.glpi.add_ticket(ticket, timeline)
    sync_cases(lab.glpi, lab.store, lab.encoder)
    with lab.store.open_active() as active:
        indexed = "\n".join(chunk["content"] for chunk in active.corpus.chunks)
    result = lab.service.search(STAFF, description=VPN_QUERY)
    everything = indexed + result["context"] + json.dumps(result, ensure_ascii=False, default=str)
    for forbidden in ("maria.souza@empresa.com", "123.456.789-09"):
        assert forbidden not in everything


# --- Revogação conhecida: bloqueio imediato, sem esperar reindexação ----------------------


def test_caso_enviado_para_a_lixeira_apos_publicar_e_bloqueado(lab):
    lab.glpi.tickets[602]["is_deleted"] = True
    result = lab.service.search(STAFF, description=VPN_QUERY)
    assert 602 not in found_ids(result) and 601 in found_ids(result)


def test_chamado_reaberto_apos_publicar_e_bloqueado(lab):
    lab.glpi.tickets[602]["status"] = {"id": 2, "name": "Em atendimento"}
    assert 602 not in found_ids(lab.service.search(STAFF, description=VPN_QUERY))


def test_solution_editada_apos_publicar_e_bloqueada_ate_reindexar(lab):
    lab.glpi.timelines[602] = [solution_entry(6020, "Novo procedimento VPN.", date_mod="2026-03-01 08:00:00")]
    result = lab.service.search(STAFF, description=VPN_QUERY)
    assert 602 not in found_ids(result) and 601 in found_ids(result)
    assert "Limpe o cache" not in result["context"]  # texto antigo não é exibido


def test_solution_removida_apos_publicar_e_bloqueada(lab):
    lab.glpi.timelines[602] = []
    assert 602 not in found_ids(lab.service.search(STAFF, description=VPN_QUERY))


def test_falha_de_publicacao_mantem_geracao_anterior_e_o_bloqueio(lab):
    before = lab.store.active_generation_id()
    lab.glpi.timelines[602] = [solution_entry(6020, "Novo procedimento VPN.", date_mod="2026-03-01 08:00:00")]

    def broken_encoder(chunks):
        raise EmbeddingUnavailable("falha simulada no encoder MiniLM")

    with pytest.raises(EmbeddingUnavailable):
        sync_cases(lab.glpi, lab.store, lab.encoder, encode_fn=broken_encoder)

    assert lab.store.active_generation_id() == before  # nada foi publicado pela metade
    result = lab.service.search(STAFF, description=VPN_QUERY)
    assert 602 not in found_ids(result)  # o texto antigo continua bloqueado
    assert result["collections"]["case"]["generation"] == before


def test_atualizacao_publica_a_nova_solucao_e_remove_inelegiveis(lab):
    before = lab.store.active_generation_id()
    lab.glpi.timelines[602] = [solution_entry(6020, "Novo procedimento VPN com certificado.",
                                              date_mod="2026-03-01 08:00:00")]
    lab.glpi.tickets[603]["is_deleted"] = True
    report = sync_cases(lab.glpi, lab.store, lab.encoder)
    assert report.status == "published" and lab.store.active_generation_id() != before

    with lab.store.open_active() as active:
        ids = {chunk["source_id"] for chunk in active.corpus.chunks}
    assert ids == {601, 602, 604}  # 603 saiu da lixeira para fora do índice

    result = lab.service.search(STAFF, description=VPN_QUERY)
    solutions = {c["source_id"]: c["solution"] for c in result["cases"]}
    assert "certificado" in solutions[602] and 602 in found_ids(result)


# --- Caso longo: o trecho recuperado precisa trazer a solução -------------------------------


def test_caso_longo_nao_devolve_so_o_problema(lab):
    long_problem = " ".join(f"detalhe{i}" for i in range(260))
    ticket, timeline = make_ticket(620, "MARCA_IMPRESSORA", solution_text="Troque o rolo de tração do modelo X.")
    ticket["content"] = f"<p>MARCA_IMPRESSORA {long_problem}</p>"
    lab.glpi.add_ticket(ticket, timeline)
    sync_cases(lab.glpi, lab.store, lab.encoder)
    with lab.store.open_active() as active:
        assert len([c for c in active.corpus.chunks if c["source_id"] == 620]) > 1  # realmente dividido

    result = lab.service.search(STAFF, description="MARCA_IMPRESSORA atolamento no modelo X")
    assert 620 in found_ids(result), result["reason"]
    joined = "\n".join(c["content"] for c in result["chunks"] if c["source_id"] == 620)
    assert "rolo de tração" in joined  # a Solution acompanha o trecho do problema


# --- Limite total ao combinar artigos e casos --------------------------------------------------


def test_limite_total_ao_combinar_artigos_e_casos(lab):
    for i in range(6):
        lab.glpi.articles.append({
            "id": 900 + i, "name": f"Procedimento VPN {i}", "is_faq": False, "date_mod": "2026-01-01 00:00:00",
            "content": f"<p>MARCA_VPN procedimento {i}: abra o cliente e reconecte.</p>",
        })
    article_store = LocalIndexStore(lab.root, "article", embedding=lab.encoder.config)
    run_sync(
        store=article_store,
        collect_fn=lambda: CollectionBatch(
            [{"id": a["id"], "title": a["name"], "content": a["content"],
              "source_reference": "/Knowledgebase/Article"} for a in lab.glpi.articles], True),
        prepare_fn=lambda item: lab.encoder.prepare_source(item, source_type="article"),
        encode_fn=lab.encoder.encode_chunks,
    )
    config = RetrievalConfig()
    combined = PublishedRetrieval(
        {"article": article_store, "case": lab.store},
        authorization=lab.authorization, encoder=lab.encoder, config=config,
    )
    result = combined.retrieve(VPN_QUERY, STAFF)
    assert result["status"] == "evidence"
    assert len(result["chunks"]) <= config.max_chunks  # teto único, não 4 + 4
    assert result["context_tokens"] <= config.context_max_tokens
    assert {c["source_type"] for c in result["chunks"]} <= {"article", "case"}
    assert all(c["source_id"] not in {605, 606, 607, 608} for c in result["chunks"] if c["source_type"] == "case")
