"""SIM-03: testes automatizados de elegibilidade, extração de Solution e sanitização.

Todos os testes rodam sem chamadas reais ao GLPI nem ao Gemini.
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from src.glpi_integration.GLPI_Client import GLPIClient, GLPICollection, GLPIProtocolError
from src.rag.case_preparation import (
    CASE_SOURCE_REFERENCE,
    EMAIL_PLACEHOLDER,
    LINK_PLACEHOLDER,
    PATH_PLACEHOLDER,
    PERSON_PLACEHOLDER,
    PII_PLACEHOLDER,
    SANITIZATION_VERSION,
    collect_eligible_cases,
    prepare_case,
    prepare_case_chunks,
    select_valid_solution,
    verify_sanitization,
)
from src.rag.chunk_contract import MINILM_MAX_TOKENS
from src.rag.embeddings import validate_chunks
from src.rag.sync import is_source_eligible


class WordTokenizer:
    """Tokenizer determinístico para testar orçamento de tokens sem carregar pesos."""

    def encode(self, text: str, *, add_special_tokens: bool = True, truncation: bool = False) -> list[int]:
        tokens = text.split()
        extra = 2 if add_special_tokens else 0
        return list(range(len(tokens) + extra))


def _member(
    user_id: int,
    role: str,
    login: str,
    firstname: str = "",
    realname: str = "",
    *,
    member_type: str = "User",
) -> dict:
    display = f"{realname} {firstname}".strip() or login
    return {
        "id": user_id,
        "role": role,
        "type": member_type,
        "name": login,
        "firstname": firstname,
        "realname": realname,
        "display_name": display,
        "href": f"/front/user.form.php?id={user_id}",
    }


def _ticket(
    ticket_id: int = 42,
    *,
    status=6,
    is_deleted=False,
    name: str = "VPN OpenVPN 2.6.8 desconecta no Windows 11",
    content: str = "<p>A conexão VPN cai após 30 segundos na rede externa.</p>",
    team=None,
    date: str = "2026-01-10T10:00:00+00:00",
    date_solve: str | None = "2026-01-11T15:00:00+00:00",
    date_close: str | None = "2026-01-12T16:00:00+00:00",
    category=None,
    **extra,
) -> dict:
    return {
        "id": ticket_id,
        "name": name,
        "content": content,
        "status": {"id": status, "name": "Fechado" if status == 6 else "Solucionado"} if type(status) is int else status,
        "is_deleted": is_deleted,
        "date": date,
        "date_solve": date_solve,
        "date_close": date_close,
        "category": category if category is not None else {"id": 1, "name": "Rede e Conectividade"},
        "team": (
            team
            if team is not None
            else [
                _member(101, "requester", "fabio.andrade", "Fábio", "Andrade"),
                _member(7, "assigned", "ana.ribeiro", "Ana", "Ribeiro"),
            ]
        ),
        **extra,
    }


def _solution_entry(
    sol_id: int = 501,
    content: str = "<p>Porta UDP 500 bloqueada. Reconfigurado perfil OpenVPN 2.6.8.</p>",
    *,
    status=2,
    date_creation: str = "2026-01-11T15:00:00+00:00",
    date_mod: str = "2026-01-11T16:30:00+00:00",
    user=None,
    **extra,
) -> dict:
    return {
        "type": "Solution",
        "item": {
            "id": sol_id,
            "itemtype": "Ticket",
            "items_id": 42,
            "content": content,
            "status": status,
            "date_creation": date_creation,
            "date_mod": date_mod,
            "user": user if user is not None else {"id": 2, "name": "glpi"},
            **extra,
        },
    }


def _followup_entry(fid: int = 10, content: str = "<p>Problema resolvido pelo suporte.</p>") -> dict:
    return {
        "type": "Followup",
        "item": {
            "id": fid,
            "content": content,
            "is_private": 0,
            "date": "2026-01-11T14:00:00+00:00",
            "user": {"id": 7, "name": "ana.ribeiro"},
        },
    }


# ---------------------------------------------------------------------------
# 1. Elegibilidade: status 5/6, lixeira, Followup vs Solution, Solution vazia
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", [5, 6])
def test_solved_and_closed_tickets_with_valid_solution_are_eligible(status):
    ticket = _ticket(42, status=status)
    timeline = [_followup_entry(), _solution_entry()]
    decision = prepare_case(ticket, timeline)

    assert decision.eligible is True and decision.reason == "eligible"
    assert decision.case is not None
    assert decision.case.source_id == 42
    assert decision.case.solution_id == 501
    assert decision.case.source_reference == CASE_SOURCE_REFERENCE
    assert decision.case.sanitization_version == SANITIZATION_VERSION
    assert "OpenVPN 2.6.8" in decision.case.title
    assert "Windows 11" in decision.case.title
    assert "UDP 500" in decision.case.solution
    # Followup nunca substitui nem entra na solução do caso.
    assert "resolvido pelo suporte" not in decision.case.content_markdown


@pytest.mark.parametrize("open_status", [1, 2, 3, 4])
def test_open_ticket_is_rejected_even_with_old_solution_in_timeline(open_status):
    ticket = _ticket(15, status=open_status)
    timeline = [_solution_entry(510, "<p>Solução antiga antes de reabrir.</p>", status=3)]
    decision = prepare_case(ticket, timeline)

    assert decision.eligible is False
    assert decision.reason == "ineligible_status"
    assert decision.case is None


@pytest.mark.parametrize("trash_value", [True, 1, "1", None, "sim"])
def test_deleted_or_unknown_trash_ticket_fails_closed(trash_value):
    ticket = _ticket(20, status=6, is_deleted=trash_value)
    decision = prepare_case(ticket, [_solution_entry()])

    assert decision.eligible is False
    assert decision.reason == "deleted_or_unknown_trash"
    assert decision.case is None


def test_closed_ticket_with_only_followup_or_empty_solution_is_rejected():
    # Apenas Followup dizendo "resolvido" NÃO substitui Solution.
    only_followup = prepare_case(_ticket(30, status=6), [_followup_entry(1, "<p>Resolvido!</p>")])
    assert only_followup.eligible is False and only_followup.reason == "no_solution"

    # Solution vazia ou apenas HTML vazio / espaços / pontuação.
    for empty_html in ("", "   ", "<p></p>", "<p>&nbsp;</p>", "<br><p>---</p>"):
        dec = prepare_case(_ticket(31, status=6), [_solution_entry(511, empty_html)])
        assert dec.eligible is False and dec.reason == "empty_solution"


# ---------------------------------------------------------------------------
# 2. Múltiplas soluções, alteradas e rejeitadas (contrato GLPI 11.0.8)
# ---------------------------------------------------------------------------

def test_solution_selection_rules_for_rejected_waiting_accepted_and_multiple_edits():
    # Solução rejeitada (status=4 ou label refused) é descartada.
    for bad_status in (4, "4", "refused", "Rejeitada", {"id": 4, "name": "Refused"}):
        sol, reason = select_valid_solution([_solution_entry(601, status=bad_status)])
        assert sol is None and reason == "rejected_solution"

    # Solução status=2 (WAITING — padrão observado no GLPI 11.0.8 do lab) é aceita.
    sol_waiting, reason = select_valid_solution([_solution_entry(602, status=2)])
    assert sol_waiting is not None and sol_waiting.solution_id == 602 and sol_waiting.status_label == "waiting"

    # Rejeitada + válida -> escolhe a válida.
    sol_mixed, _ = select_valid_solution([
        _solution_entry(603, "<p>Tentativa incorreta.</p>", status=4, date_mod="2026-01-12T10:00:00+00:00"),
        _solution_entry(604, "<p>Solução corrigida aplicada.</p>", status=2, date_mod="2026-01-12T11:00:00+00:00"),
    ])
    assert sol_mixed is not None and sol_mixed.solution_id == 604

    # Múltiplas editadas com mesma prioridade -> escolhe a mais recente por date_mod (comparado em UTC).
    sol_edited, _ = select_valid_solution([
        _solution_entry(605, "<p>Versão 1.</p>", status=2, date_creation="2026-01-10T10:00:00+00:00", date_mod="2026-01-10T12:00:00+00:00"),
        _solution_entry(606, "<p>Versão 2 atualizada.</p>", status=2, date_creation="2026-01-10T10:00:00+00:00", date_mod="2026-01-10T11:00:00-03:00"),
    ])
    # 11:00-03:00 = 14:00+00:00 > 12:00+00:00 -> 606 vence.
    assert sol_edited is not None and sol_edited.solution_id == 606

    # Aprovada (status=3) tem prioridade sobre aguardando aprovação (status=2).
    sol_approved, _ = select_valid_solution([
        _solution_entry(607, "<p>Aprovada.</p>", status=3, date_mod="2026-01-10T10:00:00+00:00"),
        _solution_entry(608, "<p>Pendente.</p>", status=2, date_mod="2026-01-11T10:00:00+00:00"),
    ])
    assert sol_approved is not None and sol_approved.solution_id == 607 and sol_approved.status_label == "accepted"


# ---------------------------------------------------------------------------
# 3. Sanitização de texto livre, links e retenção fail-closed
# ---------------------------------------------------------------------------

def test_sanitization_strips_emails_names_paths_and_sensitive_links_preserving_technical_context():
    ticket = _ticket(
        77,
        status=6,
        name="Erro de VPN para Fábio Andrade (fabio.andrade@empresa.local)",
        content=(
            "<p>Solicitante Fabio Andrade (login fabio.andrade) relatou queda no Windows 11 "
            "com OpenVPN 2.6.8. Logs em C:\\Users\\fabio.andrade\\AppData\\Local\\vpn.log e "
            "/home/fabio.andrade/.vpn/client.ovpn. Contato: (79) 99988-7766, CPF 123.456.789-00.</p>"
            '<p>Perfil no <a href="http://localhost:8080/front/user.form.php?id=101">Fábio</a> e '
            '<a href="https://docs.empresa.local/vpn/windows-11">Guia oficial VPN Windows 11</a>.</p>'
        ),
    )
    timeline = [
        _solution_entry(
            770,
            (
                "<p>Ana Ribeiro ajustou o perfil no GLPI e orientou seguir:</p>"
                "<ol><li>Abrir OpenVPN 2.6.8</li>"
                "<li>Remover cache em /Users/ana.ribeiro/Library/Caches/vpn</li>"
                '<li>Baixar perfil sem credencial (antigo <a href="https://vpn.empresa.local/cfg?token=SECRET123">link</a>)</li></ol>'
                '<p>Dúvidas enviadas por <a href="mailto:ana.ribeiro@empresa.local">email</a>.</p>'
            ),
        )
    ]

    decision = prepare_case(ticket, timeline)
    assert decision.eligible is True and decision.case is not None
    case = decision.case
    combined = f"{case.title}\n{case.problem}\n{case.solution}"

    # Nenhuma identificação pessoal ou link sensível pode sobreviver.
    for forbidden in (
        "Fábio",
        "Fabio",
        "Andrade",
        "fabio.andrade",
        "fabio.andrade@empresa.local",
        "Ana Ribeiro",
        "ana.ribeiro",
        "ana.ribeiro@empresa.local",
        "C:\\Users\\fabio.andrade",
        "/home/fabio.andrade",
        "/Users/ana.ribeiro",
        "/front/user.form.php",
        "token=SECRET123",
        "mailto:",
        "99988-7766",
        "123.456.789-00",
    ):
        assert forbidden not in combined

    # Placeholders aplicados e contexto técnico + link neutro preservados (inclusive "GLPI"!).
    assert EMAIL_PLACEHOLDER in combined
    assert PATH_PLACEHOLDER in combined
    assert LINK_PLACEHOLDER in combined
    assert PERSON_PLACEHOLDER in combined
    assert PII_PLACEHOLDER in combined
    assert "Windows 11" in combined
    assert "OpenVPN 2.6.8" in combined
    assert "GLPI" in case.solution
    assert "https://docs.empresa.local/vpn/windows-11" in case.problem
    assert "1. Abrir OpenVPN 2.6.8" in case.solution


def test_unreliable_or_empty_after_sanitization_cases_are_retained_out_of_corpus():
    # Solução que vira apenas placeholder sem conteúdo técnico útil -> retida.
    ticket_only_pii = _ticket(80, status=6)
    dec_empty = prepare_case(
        ticket_only_pii,
        [_solution_entry(801, "<p>fabio.andrade@empresa.local</p>")],
    )
    assert dec_empty.eligible is False and dec_empty.reason == "empty_solution_after_sanitization"

    # Conteúdo embutido inseguro (<script> ou data URI base64) -> retido.
    dec_script = prepare_case(
        _ticket(81, status=6, content="<p>Erro</p><script>alert(1)</script>"),
        [_solution_entry(802)],
    )
    assert dec_script.eligible is False and dec_script.reason == "unsafe_embedded_content"

    dec_data_uri = prepare_case(
        _ticket(82, status=6),
        [_solution_entry(803, "<p>Anexo data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA</p>")],
    )
    assert dec_data_uri.eligible is False and dec_data_uri.reason == "unsafe_embedded_content"

    # Falha explícita do verificador pós-sanitização -> fail-closed.
    dec_fail_verify = prepare_case(
        _ticket(83, status=6),
        [_solution_entry(804)],
        verifier=lambda t, p, s, strict_tokens=(): (False, "residual_personal_identity"),
    )
    assert dec_fail_verify.eligible is False and dec_fail_verify.reason == "residual_personal_identity"

    # verify_sanitization detecta vazamento residual de forma independente.
    ok, reason = verify_sanitization(
        "Erro VPN", "Problema em C:\\Users\\joao\\doc.txt", "Reiniciar serviço"
    )
    assert ok is False and reason == "residual_personal_path"


# ---------------------------------------------------------------------------
# 4. Datas originais, separação de autoria e imutabilidade da entrada
# ---------------------------------------------------------------------------

def test_preserves_original_dates_separates_authorship_and_does_not_mutate_input():
    ticket = _ticket(
        90,
        status=6,
        date="2025-08-01T10:00:00+00:00",
        date_solve="2026-08-27T02:08:50+00:00",
        date_close="2026-08-27T02:08:50+00:00",
        team=[
            _member(101, "requester", "fabio.andrade", "Fábio", "Andrade"),
            _member(7, "assigned", "ana.ribeiro", "Ana", "Ribeiro"),
            _member(50, "assigned", "equipe-rede", member_type="Group"),
            _member(9, "observer", "carla.menezes", "Carla", "Menezes"),
        ],
    )
    timeline = [
        _solution_entry(
            901,
            "<p>Switch reiniciado e porta reconfigurada.</p>",
            date_creation="2026-08-27T02:08:50+00:00",
            date_mod="2026-08-28T05:00:00+00:00",
            user={"id": 2, "name": "glpi"},
        )
    ]
    ticket_snapshot = deepcopy(ticket)
    timeline_snapshot = deepcopy(timeline)

    decision = prepare_case(ticket, timeline)
    assert decision.eligible is True and decision.case is not None
    case = decision.case

    # Datas da solução preservadas sem substituir por ticket.date.
    assert case.solution_created_at == "2026-08-27T02:08:50+00:00"
    assert case.solution_updated_at == "2026-08-28T05:00:00+00:00"
    assert case.ticket_date == "2025-08-01T10:00:00+00:00"
    assert case.solution_created_at != case.ticket_date

    # Separação estrita entre técnico atribuído (assigned/User) e autor do registro Solution.user (glpi).
    assert case.assigned_technicians == ({"id": 7, "name": "ana.ribeiro"},)
    assert case.solution_registered_by == {"id": 2, "name": "glpi"}
    assert ticket == ticket_snapshot and timeline == timeline_snapshot


# ---------------------------------------------------------------------------
# 5. Integração com GLPIClient.get_timeline(), ING-01, ING-02 e ING-04
# ---------------------------------------------------------------------------

def test_glpi_client_get_timeline_validates_id_and_returns_collection(monkeypatch):
    glpi = GLPIClient("https://glpi.lab.local/api.php/v2", "tok", "ref", "cid", "csec")
    seen_urls = []

    def fake_request(method, url, *, params=None):
        assert method == "GET"
        seen_urls.append(url)
        items = [_followup_entry(), _solution_entry()]
        return SimpleNamespace(
            status_code=200,
            headers={"Content-Range": f"0-{len(items) - 1}/{len(items)}"},
            json=lambda: items,
        )

    monkeypatch.setattr(glpi, "_secure_request", fake_request)
    for bad_id in (0, -5, True, "42", None):
        with pytest.raises(ValueError):
            glpi.get_timeline(bad_id)

    timeline = glpi.get_timeline(42)
    assert isinstance(timeline, GLPICollection) and timeline.complete is True
    assert len(timeline) == 2
    assert seen_urls == ["https://glpi.lab.local/api.php/v2/Assistance/Ticket/42/Timeline"]


def test_collect_eligible_cases_reads_timeline_only_for_solved_candidates_and_rejects_incomplete():
    tickets = [
        _ticket(10, status=2),  # aberto -> NÃO deve ler Timeline
        _ticket(11, status=6, is_deleted=True),  # lixeira -> NÃO deve ler Timeline
        _ticket(12, status=5),  # solucionado válido
        _ticket(13, status=6),  # fechado sem Solution -> retido após Timeline
    ]
    timelines = {
        12: [_solution_entry(1201, "<p>Rolete substituído e testes ok.</p>")],
        13: [_followup_entry(1301, "<p>Fechado sem solução.</p>")],
    }
    timeline_calls: list[int] = []

    class FakeGLPI:
        def search_all(self, endpoint):
            assert endpoint == CASE_SOURCE_REFERENCE
            return GLPICollection(endpoint, deepcopy(tickets), len(tickets), 1)

        def get_timeline(self, ticket_id):
            timeline_calls.append(ticket_id)
            items = deepcopy(timelines[ticket_id])
            return GLPICollection(f"{CASE_SOURCE_REFERENCE}/{ticket_id}/Timeline", items, len(items), 1)

    result = collect_eligible_cases(FakeGLPI())
    assert result.is_complete is True
    assert result.tickets_scanned == 4
    assert result.candidates_checked == 2
    assert timeline_calls == [12, 13]  # zero chamadas para aberto (10) ou lixeira (11)
    assert [c.source_id for c in result.cases] == [12]
    assert dict(result.retained) == {
        10: "ineligible_status",
        11: "deleted_or_unknown_trash",
        13: "no_solution",
    }

    # Coleta incompleta levanta GLPIProtocolError (nunca publica parcial).
    incomplete_glpi = SimpleNamespace(
        search_all=lambda ep: GLPICollection(ep, tickets[:2], total=4, pages=1)
    )
    with pytest.raises(GLPIProtocolError):
        collect_eligible_cases(incomplete_glpi)


def test_prepare_case_chunks_integrates_with_ing01_ing02_and_ing04_short_and_long_cases():
    tokenizer = WordTokenizer()

    # Caso curto: problema + solução cabem juntos em 1 único chunk <= 128 tokens.
    short_decision = prepare_case(_ticket(42, status=6), [_solution_entry(501)])
    assert short_decision.eligible and short_decision.case is not None
    short_source = short_decision.case.to_preparation_source()
    assert is_source_eligible(short_source, source_type="case") is True

    short_bundle = prepare_case_chunks(short_decision.case, tokenizer=tokenizer)
    assert len(short_bundle.chunks) == 1
    assert short_bundle.source_id == 42 and short_bundle.solution_id == 501
    assert "## Problema" in short_bundle.chunks[0]["content"]
    assert "## Solução" in short_bundle.chunks[0]["content"]
    assert len(validate_chunks(short_bundle.chunks)) == 1

    # Caso longo: segmentado em múltiplos chunks <= MINILM_MAX_TOKENS, todos válidos na ING-02.
    long_problem = "<p>" + " ".join(f"sintoma{i}" for i in range(90)) + "</p>"
    long_solution = "<p>" + " ".join(f"procedimento{i}" for i in range(90)) + "</p>"
    long_decision = prepare_case(
        _ticket(99, status=5, content=long_problem),
        [_solution_entry(990, long_solution)],
    )
    assert long_decision.eligible and long_decision.case is not None
    long_bundle = prepare_case_chunks(
        long_decision.case, tokenizer=tokenizer, max_tokens=MINILM_MAX_TOKENS
    )
    assert len(long_bundle.chunks) >= 2
    assert long_bundle.source_id == 99 and long_bundle.solution_id == 990
    assert len(validate_chunks(long_bundle.chunks)) == len(long_bundle.chunks)
    for chunk in long_bundle.chunks:
        assert len(tokenizer.encode(chunk["content"], add_special_tokens=True, truncation=False)) <= MINILM_MAX_TOKENS
    joined = "\n".join(c["content"] for c in long_bundle.chunks)
    assert "sintoma0" in joined and "procedimento89" in joined
