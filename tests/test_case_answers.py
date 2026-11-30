"""SIM-02: conversa staff, projeção defensiva e orçamento com dados sintéticos."""
import json
import pytest
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.model.gemini_adapter import ToolPlan, GenerationResult
from src.rag.case_answers import case_answer
from src.rag.case_retrieval import build_case_retrieval
from tests.rag01_fixtures import make_harness
from tests.test_case_retrieval import CaseFakeGLPI, make_solution_timeline, make_ticket, publish_cases, semantic_encoder


class Picker:
    mode = "valid"

    def plan_tools(self, question, history):
        return ToolPlan(routes=("cases",), case_query=question)

    def generate(self, question, evidence, history):
        c = next(c for c in evidence if "## Solução" in c["content"])
        sid = c["chunk_id"]
        solution = c["content"].split("## Solução")[-1].strip()
        shown = [dict(x) for x in evidence]
        if self.mode == "omit":
            shown = [x for x in shown if x["chunk_id"] != sid]
        elif self.mode == "truncate":
            next(x for x in shown if x["chunk_id"] == sid)["content"] = c["content"][:-8]
        elif self.mode == "swap":
            sid = next(x["chunk_id"] for x in evidence if x["source_id"] != c["source_id"])
        elif self.mode == "invent":
            solution = "Formate o disco."
        return GenerationResult(json.dumps([dict(chunk_id=sid, solution=solution)]), "fixture", 10,
                                prompt_evidence=tuple(shown))


def setup_chat(tmp_path):
    tickets = {i: make_ticket(i, title="VPN Windows 11", problem="VPN desconecta no Windows 11.")
               for i in (21, 22)}
    timelines = {i: make_solution_timeline(i, i*10, solution) for i, solution in
                 [(21, "Atualizado o perfil VPN."), (22, "Restaurado o driver VPN.")]}
    glpi = CaseFakeGLPI(tickets, timelines)
    auth = AuthorizationService(glpi)
    adapter = Picker()
    harness = make_harness(tmp_path, authorization=auth, adapter=adapter)
    encoder = semantic_encoder()
    publish_cases(tmp_path/"index", glpi, encoder)
    harness.backend.case_retriever = build_case_retrieval(auth, encoder=encoder, index_dir=tmp_path/"index")
    return harness, glpi


@pytest.mark.parametrize("mode", ["valid", "omit", "truncate", "swap", "invent", "revoked", "ambiguous"])
def test_staff_chat(tmp_path, mode):
    h, glpi = setup_chat(tmp_path)
    try:
        info, token = h.start()
        h.adapter.mode = mode
        if mode == "revoked":
            glpi.timelines.clear()
        question = "Como configurar a VPN?" if mode == "ambiguous" else "Há casos de VPN no Windows 11?"
        reply = h.backend.handle_message(info.thread_id, question, session_token=token)
        if mode == "ambiguous":
            assert reply.type == "clarification"
        elif mode == "valid":
            assert reply.answer_status == "answered" and len(reply.sources) == 1
            assert reply.sources[0].excerpt in reply.text
            assert "Autor do registro" in reply.text and "Técnicos atribuídos" in reply.text
            assert "Registro da solução" in reply.text and "Geração do índice" in reply.text
        else:
            assert not reply.sources and reply.answer_status == "no_evidence"
    finally:
        h.close()


def test_client_split_and_missing_solution(tmp_path):
    h, _ = setup_chat(tmp_path)
    try:
        result = h.backend.case_retriever.search(Principal.client(1010), description="VPN Windows")
        case = result["cases"][0]
        c = result["chunks"][0]
        problem, solution = c["content"].split("## Solução")
        result["chunks"] = [dict(c, content=problem),
                            dict(c, content="## Solução"+solution, chunk_id=c["chunk_id"][:-1]+"1")]
        reply = case_answer("VPN", result, h.graph.invoke)
        assert reply.sources and reply.sources[0].chunk_id.endswith("1")
        assert "Edição da solução" in reply.text and "Autor do registro" not in reply.text
        assert "Registro da solução" not in reply.text and "Técnicos atribuídos" not in reply.text
        result["chunks"].pop()
        assert not case_answer("VPN", result, lambda _: pytest.fail("geração sem solução")).sources
    finally:
        h.close()


def test_mixed_preserves_article_when_case_generation_fails(tmp_path, monkeypatch):
    from src.model.gemini_adapter import ModelTimeout
    from tests.rag01_fixtures import CiteAdapter

    h, _ = setup_chat(tmp_path)
    plan = ToolPlan(routes=("articles", "cases"), article_query="VPN Windows",
                    case_query="VPN Windows")
    monkeypatch.setattr(h.adapter, "plan_tools", lambda *_: plan)

    def generate(question, evidence, history):
        if evidence[0]["source_type"] == "case":
            raise ModelTimeout("fixture")
        return CiteAdapter().generate(question, evidence, history)

    monkeypatch.setattr(h.adapter, "generate", generate)
    try:
        info, token = h.start()
        reply = h.backend.handle_message(info.thread_id, "Artigos e casos de VPN Windows?", session_token=token)
        assert reply.answer_status == "answered" and "Gemini" in reply.text
        assert {s.source_type for s in reply.sources} == {"article"}
        assert len(h.graph.history(info.thread_id)) == 2
    finally:
        h.close()


def test_target_id_from_reference_question():
    from src.rag.case_answers import target_ids
    assert target_ids("Encontre chamados parecidos com o 7 e diga o que foi feito neles.") == {7}
    assert target_ids("VPN no Windows 11") == set()
