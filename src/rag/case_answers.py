"""SIM-02: seleção extrativa de soluções autorizadas no contexto efetivo da RAG-04."""
import json
import re

from src.api.schemas import Source, TextReply
from src.rag.evidence_policy import finalize_answer, KIND_ANSWERED

TICKET = re.compile(r"\b(?:chamado|ticket)\s*(?:n[º°.]?\s*)?#?\s*(\d+)\b|\bcom o\s+(\d+)\b", re.I)
INSUFFICIENT = "Não há solução registrada com evidência suficiente para sugerir um procedimento."


def target_ids(query):
    if re.fullmatch(r"#?\d+", query.strip()):
        return {int(query.strip().lstrip("#"))}
    return {int(a or b) for a, b in TICKET.findall(query)}


def failure(text=INSUFFICIENT, status="no_evidence"):
    return TextReply(text=text, sources=[], answer_status=status)


def case_answer(question, result, invoke):
    status = result["status"]
    if status == "access_denied" or result["reason"] == "empty_authorized_scope":
        return failure("A consulta de casos está restrita para esta sessão.")
    if status in {"source_unavailable", "index_unavailable"} or result["reason"] == "not_published":
        return failure("A consulta de casos ainda não está disponível.", "index_unavailable")
    if status != "evidence":
        return failure()

    cases = {c["source_id"]: c for c in result["cases"]}
    supported = {}
    for chunk in result["chunks"]:
        case = cases.get(chunk["source_id"])
        if not case or not case["solution_id"] or chunk.get("solution_id") != case["solution_id"]:
            continue
        # A seção completa evita apresentar como instrução uma frase truncada
        # antes de uma ressalva ou uma negação.
        section = re.split(r"(?im)^\s*#+\s*solução\s*$", chunk["content"], maxsplit=1)
        if (len(section) == 2 and case["solution"] and
                section[1].split() == case["solution"].split()):
            supported[chunk["chunk_id"]] = (chunk, case)
    if not supported:
        return failure()

    prompt = (question + '\nSelecione soluções registradas aplicáveis. Responda apenas com um array JSON '
              'de objetos {"chunk_id":"...", "solution":"texto integral da seção Solução"}. '
              'Use [] se faltar suporte. Preserve as palavras e as ressalvas de cada solução.')
    output = invoke({"question": prompt, "evidence": result["chunks"], "history": []})
    try:
        picks = json.loads(output["answer"])
    except (ValueError, TypeError):
        return failure()
    if not isinstance(picks, list) or not picks or len(picks) > len(supported):
        return failure()
    shown = output.get("prompt_evidence") or ()
    messages, sources, used = [], [], set()
    for pick in picks:
        if not isinstance(pick, dict) or set(pick) != {"solution", "chunk_id"}:
            return failure()
        cid, quote = pick["chunk_id"], pick["solution"]
        if not isinstance(cid, str) or cid not in supported or not isinstance(quote, str):
            return failure()
        chunk, case = supported[cid]
        if (cid in used or quote.split() != case["solution"].split()
                or not any(c["chunk_id"] == cid and c["content"] == chunk["content"] for c in shown)):
            return failure()
        used.add(cid)
        outcome = finalize_answer(question, result, f"{quote} [{cid}]", prompt_evidence=shown)
        if outcome.kind != KIND_ANSWERED:
            return failure()
        problem = case.get("problem")
        same_source = " ".join(" ".join(c["content"].split()) for c in shown
                               if str(c["source_id"]) == str(case["source_id"]))
        description = problem if problem and " ".join(problem.split()) in same_source else case["title"]
        lines = [f"Chamado #{case['source_id']}", f"Problema: {description}",
                 f"Solução registrada: {case['solution']}"]
        for field, label in (("solution_created_at", "Registro da solução"),
                             ("solution_updated_at", "Edição da solução")):
            if case.get(field):
                lines.append(f"{label}: {case[field]}")
        for field, label in (("assigned_technicians", "Técnicos atribuídos"),
                             ("solution_registered_by", "Autor do registro")):
            people = case.get(field)
            if people:
                if isinstance(people, dict):
                    people = [people]
                lines.append(label + ": " + ", ".join(str(p.get("name") or p["id"]) for p in people))
        publication = result["collections"]["case"].get("generation_created_at")
        if publication:
            lines.append(f"Geração do índice criada em: {publication}")
        messages.append("\n".join(lines))
        sources.append(Source(source_type="case", source_id=str(chunk["source_id"]), title=chunk["title"],
                              reference=f"{chunk['source_reference']}/{chunk['source_id']}",
                              chunk_id=cid, excerpt=case["solution"]))
    messages.append("Antes de aplicar, confira se o sintoma, o software e a versão correspondem ao seu ambiente.")
    return TextReply(text="\n\n".join(messages), sources=sources)
