"""SIM-04: elegibilidade, Solution, privacidade e coleta de casos (testes de regra).

Sem GLPI real, sem Gemini e sem pesos do MiniLM: usa fixtures sintéticas e o
tokenizer espião de `test/embedding_fakes.py`. O índice local real, a
recuperação e a revogação ficam em `test/integration/test_case_index.py`.
"""

import copy
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.glpi_integration.GLPI_Client import GLPICollection, GLPIProtocolError
from src.rag.case_preparation import (
    PreparedCase,
    collect_eligible_cases,
    prepare_case,
    prepare_case_chunks,
    select_valid_solution,
    verify_sanitization,
)
from src.rag.chunk_contract import PREPARATION_VERSION
from test.embedding_fakes import TokenizerSpy

SOLUTION_TEXT = "Atualize o Office para a versão 2410 e reinicie o Windows 11."


def make_ticket(**overrides):
    base = {
        "id": 501,
        "name": "Excel 365 trava ao abrir planilha grande",
        "content": "<p>O Excel 365 versão 2408 trava ao abrir planilha grande no Windows 11.</p>",
        "status": {"id": 5, "name": "Solucionado"},
        "is_deleted": False,
        "category": {"id": 3, "name": "Software"},
        "date": "2026-02-01 09:00:00",
        "date_solve": "2026-02-02 10:00:00",
        "date_close": None,
        "team": [
            {"type": "User", "role": "requester", "id": 101, "name": "a.cliente"},
            {"type": "User", "role": "assigned", "id": 7, "name": "ana.ribeiro"},
        ],
    }
    base.update(overrides)
    return base


def make_solution(sol_id=15, content=f"<p>{SOLUTION_TEXT}</p>", **item_overrides):
    item = {
        "id": sol_id,
        "content": content,
        "status": 2,
        "date_creation": "2026-02-02 10:00:00",
        "date_mod": "2026-02-02 10:00:00",
        "user": {"id": 8, "name": "carlos.souza"},
    }
    item.update(item_overrides)
    return {"type": "Solution", "item": item}


def followup(text="resolvido"):
    return {"type": "Followup", "item": {"id": 11, "content": f"<p>{text}</p>", "is_private": False}}


def all_case_text(case: PreparedCase) -> str:
    source = case.to_preparation_source()
    return "\n".join([case.title, case.problem, case.solution, case.content_markdown, source["content"]])


# --- Elegibilidade do chamado ---------------------------------------------------


def test_caso_valido_e_elegivel_com_solucao_vinculada():
    decision = prepare_case(make_ticket(), [followup(), make_solution()])
    assert decision.eligible and decision.reason == "eligible"
    case = decision.case
    assert case.source_id == 501 and case.solution_id == 15
    assert "2410" in case.solution
    assert "2408" in case.problem  # contexto técnico (versão) preservado


@pytest.mark.parametrize("status_id,name", [(1, "Novo"), (2, "Em atendimento"), (3, "Planejado"), (4, "Pendente")])
def test_chamado_fora_de_solucionado_ou_fechado_e_inelegivel(status_id, name):
    ticket = make_ticket(status={"id": status_id, "name": name})
    decision = prepare_case(ticket, [make_solution()])
    assert not decision.eligible and decision.reason == "ineligible_status"
    assert decision.case is None


def test_chamado_fechado_tambem_e_elegivel():
    decision = prepare_case(make_ticket(status={"id": 6, "name": "Fechado"}), [make_solution()])
    assert decision.eligible


def test_chamado_na_lixeira_e_inelegivel_mesmo_com_solution():
    decision = prepare_case(make_ticket(is_deleted=True), [make_solution()])
    assert not decision.eligible and decision.reason == "deleted_or_unknown_trash"


def test_is_deleted_ausente_falha_fechado():
    ticket = make_ticket()
    del ticket["is_deleted"]
    decision = prepare_case(ticket, [make_solution()])
    assert not decision.eligible and decision.reason == "deleted_or_unknown_trash"


def test_chamado_sem_conteudo_do_problema_e_inelegivel():
    decision = prepare_case(make_ticket(content="  "), [make_solution()])
    assert not decision.eligible and decision.reason == "missing_problem_content"


# --- Solution na Timeline --------------------------------------------------------


def test_sem_solution_na_timeline():
    decision = prepare_case(make_ticket(), [])
    assert not decision.eligible and decision.reason == "no_solution"


def test_followup_com_texto_resolvido_nao_vira_solucao():
    decision = prepare_case(make_ticket(), [followup("Problema resolvido, pode fechar.")])
    assert not decision.eligible and decision.reason == "no_solution"


@pytest.mark.parametrize("content", ["", "   ", "<p> </p>", "<p>&nbsp;</p>", "<br>"])
def test_solution_vazia_ou_so_html(content):
    decision = prepare_case(make_ticket(), [make_solution(content=content)])
    assert not decision.eligible and decision.reason == "empty_solution"


def test_solution_rejeitada_nao_e_usada():
    decision = prepare_case(make_ticket(), [make_solution(status=4)])
    assert not decision.eligible and decision.reason == "rejected_solution"


def test_solution_rejeitada_nao_substitui_outra_valida():
    timeline = [make_solution(sol_id=20, content="<p>Procedimento rejeitado.</p>", status=4),
                make_solution(sol_id=21)]
    solution, reason = select_valid_solution(timeline)
    assert reason == "valid_solution" and solution.solution_id == 21


def test_solution_editada_prefere_a_versao_mais_recente():
    timeline = [
        make_solution(sol_id=20, content="<p>Reiniciar o computador.</p>", date_mod="2026-02-02 10:00:00"),
        make_solution(sol_id=21, content="<p>Atualizar o Office para 2410.</p>", date_mod="2026-02-05 09:00:00"),
    ]
    solution, _ = select_valid_solution(timeline)
    assert solution.solution_id == 21 and "2410" in solution.markdown


def test_solution_aprovada_tem_prioridade_sobre_aguardando_mais_nova():
    timeline = [
        make_solution(sol_id=20, content="<p>Solução aprovada pelo solicitante.</p>", status=3,
                      date_mod="2026-02-02 10:00:00"),
        make_solution(sol_id=21, content="<p>Solução nova ainda aguardando.</p>", status=2,
                      date_mod="2026-02-09 10:00:00"),
    ]
    solution, _ = select_valid_solution(timeline)
    assert solution.solution_id == 20


def test_edicao_da_solucao_muda_o_hash_de_projecao():
    first = prepare_case(make_ticket(), [make_solution()]).case
    again = prepare_case(make_ticket(), [make_solution()]).case
    edited = prepare_case(
        make_ticket(), [make_solution(content="<p>Outro procedimento.</p>", date_mod="2026-03-01 08:00:00")]
    ).case
    assert first.projection_hash() == again.projection_hash()
    assert first.projection_hash() != edited.projection_hash()


def test_autoria_nao_confunde_tecnico_atribuido_com_autor_da_solucao():
    case = prepare_case(make_ticket(), [make_solution()]).case
    assert [t["id"] for t in case.assigned_technicians] == [7]
    assert case.solution_registered_by["id"] == 8
    assert case.solution_created_at == "2026-02-02 10:00:00"
    assert case.solution_updated_at == "2026-02-02 10:00:00"


def test_entrada_nao_e_mutada():
    ticket, timeline = make_ticket(), [followup(), make_solution()]
    before = copy.deepcopy((ticket, timeline))
    prepare_case(ticket, timeline)
    assert (ticket, timeline) == before


# --- Privacidade -----------------------------------------------------------------

PII_PROBLEM = (
    "<p>O Excel 365 versão 2408 trava no Windows 11. Contato: joao.silva@empresa.com, "
    "CPF 123.456.789-09, telefone (85) 99999-1234.</p>"
    "<p>Arquivo em C:\\Users\\joao\\Documentos\\relatorio e em /home/joao/planilhas.</p>"
    '<p>Perfil: <a href="https://glpi.local/front/user.form.php?id=7">Ana Ribeiro</a></p>'
)
PII_SOLUTION = (
    "<p>Ana Ribeiro (ana.ribeiro) atualizou o Office para 2410. "
    "Dúvidas: suporte.pessoal@empresa.com.</p>"
)
FORBIDDEN = (
    "joao.silva@empresa.com", "suporte.pessoal@empresa.com", "123.456.789-09", "99999-1234",
    "joao", "user.form.php", "Ana Ribeiro", "ana.ribeiro",
)


def test_dados_pessoais_saem_de_titulo_problema_solucao_e_links():
    ticket = make_ticket(name="Excel de joao.silva@empresa.com trava", content=PII_PROBLEM)
    decision = prepare_case(ticket, [make_solution(content=PII_SOLUTION)], known_identities=["Ana Ribeiro"])
    assert decision.eligible, decision.reason
    text = all_case_text(decision.case)
    for forbidden in FORBIDDEN:
        assert forbidden.casefold() not in text.casefold(), forbidden
    # contexto técnico permanece
    assert "2408" in decision.case.problem and "2410" in decision.case.solution
    assert "Windows 11" in decision.case.problem


def test_sanitizacao_acontece_antes_dos_trechos_que_viram_embedding():
    decision = prepare_case(
        make_ticket(content=PII_PROBLEM), [make_solution(content=PII_SOLUTION)],
        known_identities=["Ana Ribeiro"],
    )
    prepared = prepare_case_chunks(decision.case, tokenizer=TokenizerSpy(), max_tokens=128)
    joined = "\n".join(chunk["content"] for chunk in prepared.chunks)
    for forbidden in FORBIDDEN:
        assert forbidden.casefold() not in joined.casefold(), forbidden


def test_credencial_residual_retém_o_caso_fora_do_corpus():
    decision = prepare_case(make_ticket(), [make_solution(content="<p>Use a senha: Abc12345 no login.</p>")])
    assert not decision.eligible and decision.reason == "residual_credential"


def test_conteudo_embutido_inseguro_retém_o_caso():
    image = '<img src="data:image/png;base64,AAAAAAAAAAAAAAAAAAAAAAAAAAAA">'
    decision = prepare_case(make_ticket(content=f"<p>Erro no Excel.</p>{image}"), [make_solution()])
    assert not decision.eligible and decision.reason == "unsafe_embedded_content"


def test_verificador_independente_falha_fechado():
    decision = prepare_case(
        make_ticket(), [make_solution()], verifier=lambda *a, **k: (False, "residual_personal_identity")
    )
    assert not decision.eligible and decision.reason == "residual_personal_identity"


def test_verify_sanitization_detecta_residuos():
    ok, reason = verify_sanitization("Título", "Problema com a.pessoa@x.com", "Solução")
    assert not ok and reason == "residual_email"
    ok, reason = verify_sanitization("Título", "Problema", "Solução", strict_tokens=["ana.ribeiro"])
    assert ok
    ok, reason = verify_sanitization("Título", "Problema", "Falar com ana.ribeiro", strict_tokens=["ana.ribeiro"])
    assert not ok and reason == "residual_personal_identity"


# --- Vínculo problema <-> solução nos trechos --------------------------------------


def test_trechos_preservam_fonte_e_solucao():
    case = prepare_case(make_ticket(), [make_solution()]).case
    prepared = prepare_case_chunks(case, tokenizer=TokenizerSpy(), max_tokens=128)
    assert prepared.chunks
    ids = [chunk["chunk_id"] for chunk in prepared.chunks]
    assert len(set(ids)) == len(ids)
    assert all(i.startswith(f"{PREPARATION_VERSION}:case:501:") for i in ids)
    assert all(chunk["source_id"] == 501 and chunk["source_type"] == "case" for chunk in prepared.chunks)
    assert "2410" in "\n".join(chunk["content"] for chunk in prepared.chunks)


# --- Coleta em lote ----------------------------------------------------------------


class FakeGLPI:
    def __init__(self, tickets, timelines, *, total_offset=0):
        self.tickets = tickets
        self.timelines = timelines
        self.timeline_reads = []
        self.total_offset = total_offset

    def search_all(self, endpoint, start=0, limit=25):
        if endpoint == "/Assistance/Ticket":
            rows = copy.deepcopy(self.tickets)
        elif endpoint.startswith("/Assistance/Ticket/") and endpoint.endswith("/Timeline"):
            ticket_id = int(endpoint.split("/")[3])
            self.timeline_reads.append(ticket_id)
            rows = copy.deepcopy(self.timelines[ticket_id])
        else:
            raise AssertionError(f"endpoint inesperado: {endpoint}")
        return GLPICollection(endpoint, rows, len(rows) + self.total_offset, 1)


def build_lab():
    tickets = [
        make_ticket(id=501),
        make_ticket(id=502, is_deleted=True),
        make_ticket(id=503, status={"id": 2, "name": "Em atendimento"}),
        make_ticket(id=504, status={"id": 6, "name": "Fechado"}),
        make_ticket(id=505),
        make_ticket(id=506),
    ]
    timelines = {
        501: [make_solution(sol_id=1)],
        502: [make_solution(sol_id=2)],
        503: [make_solution(sol_id=3)],
        504: [followup()],
        505: [followup("resolvido")],
        506: [make_solution(sol_id=6, status=4)],
    }
    return tickets, timelines


def test_coleta_so_inclui_casos_elegiveis_e_nao_le_timeline_de_inelegiveis():
    tickets, timelines = build_lab()
    glpi = FakeGLPI(tickets, timelines)
    result = collect_eligible_cases(glpi)
    assert [case.source_id for case in result.cases] == [501]
    assert result.tickets_scanned == 6 and result.is_complete
    # lixeira (502) e status fora de 5/6 (503) nunca têm a Timeline consultada
    assert sorted(glpi.timeline_reads) == [501, 504, 505, 506]
    reasons = dict(result.retained)
    assert reasons[502] == "deleted_or_unknown_trash"
    assert reasons[503] == "ineligible_status"
    assert reasons[504] == "no_solution" and reasons[505] == "no_solution"
    assert reasons[506] == "rejected_solution"


def test_coleta_incompleta_nao_vira_resultado_parcial():
    tickets, timelines = build_lab()
    with pytest.raises(GLPIProtocolError):
        collect_eligible_cases(FakeGLPI(tickets, timelines, total_offset=1))


def test_coleta_estrita_exige_solution_completa():
    tickets, timelines = build_lab()
    timelines[501] = [{"type": "Solution", "item": {"id": 1, "status": 2}}]  # sem content
    with pytest.raises(GLPIProtocolError):
        collect_eligible_cases(FakeGLPI(tickets, timelines), strict=True)
