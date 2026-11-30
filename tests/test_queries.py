"""CON-03: validação determinística de consultas estruturadas, datas e perguntas mistas.

Todos os testes deste arquivo rodam sem chamadas reais ao Gemini nem ao GLPI
(nível 1 da estratégia da Decisão 7). Simulações de planejamento de ferramentas
verificam roteamento, contratos e composição de respostas no backend; não
substituem os ensaios reais com Gemini (ver scripts/validar_con03.py).
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import requests

from src.api.real_backend import DISABLED_TOOLS
from src.api.schemas import ClarificationReply, TextReply
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.glpi_integration.GLPI_Client import GLPIClient, GLPICollection
from src.model.gemini_adapter import ToolPlan
from src.query import QueryAmbiguousError, QueryContractError, QueryService
from src.query.dates import DatePolicy
from tests.rag01_fixtures import CiteAdapter, make_harness

# Relógio fixo em UTC: 2026-03-15 15:00:00 UTC = 2026-03-15 12:00:00 America/Fortaleza.
FIXED_NOW = datetime(2026, 3, 15, 15, 0, 0, tzinfo=UTC)
FORTALEZA = ZoneInfo("America/Fortaleza")

STAFF = Principal.staff(7)


def _user(user_id: int, role: str, name: str, *, member_type: str = "User") -> dict:
    return {
        "id": user_id,
        "role": role,
        "type": member_type,
        "name": name,
        "realname": f"Sobrenome-{user_id}",
        "firstname": f"Nome-{user_id}",
        "display_name": f"Nome-{user_id} Sobrenome-{user_id}",
        "href": f"/front/user.form.php?id={user_id}",
    }


def build_reference_dataset() -> tuple[list[dict], dict[int, list[dict]]]:
    """Corpus sintético pequeno com múltiplos técnicos, empates, bordas e lixeira.

    Inclui os IDs 13 e 42 das perguntas de referência (seção C) e datas
    escolhidas para testar America/Fortaleza, janela móvel de 60 dias,
    date_creation irrelevante, date_solve, date_close e estados históricos.
    """
    tickets = [
        # ID 13 (Q12): Rede, aberto (status 2), dentro dos 60 dias, DOIS técnicos atribuídos.
        {
            "id": 13,
            "name": "VPN desconectando na filial",
            "content": "<p>VPN cai após 30 segundos.</p>",
            "status": {"id": 2, "name": "Em atendimento (atribuído)"},
            "category": {"id": 10, "name": "Rede e Conectividade"},
            "priority": 4,
            "date": "2026-02-20T14:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": False,
            "team": [
                _user(101, "requester", "fabio.andrade"),
                _user(7, "assigned", "ana.ribeiro"),
                _user(8, "assigned", "bruno.tavares"),
            ],
        },
        # ID 42 (Q11): Impressão, aberto (status 4 Pendente), 00:00:00-03:00 em Fortaleza.
        {
            "id": 42,
            "name": "Fila de impressão travada",
            "content": "<p>Impressora do 3º andar não responde.</p>",
            "status": {"id": 4, "name": "Pendente"},
            "category": {"id": 20, "name": "Impressão"},
            "priority": 3,
            "date": "2026-01-20T03:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": False,
            "team": [
                _user(102, "requester", "gisele.pires"),
                _user(7, "assigned", "ana.ribeiro"),
            ],
        },
        # ID 101: Rede, aberto (status 1 Novo), SEM técnico User (apenas Group + menção em texto).
        {
            "id": 101,
            "name": "Sem acesso ao Wi-Fi corporativo",
            "content": "<p>O técnico bruno.tavares comentou sobre o roteador.</p>",
            "status": {"id": 1, "name": "Novo"},
            "category": {"id": 10, "name": "Rede e Conectividade"},
            "priority": 3,
            "date": "2026-03-10T12:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": False,
            "team": [
                _user(101, "requester", "fabio.andrade"),
                _user(50, "assigned", "equipe-redes", member_type="Group"),
            ],
        },
        # ID 102: Rede, Solucionado (status 5). Aberto em 2026-01-31 23:59:59-03:00
        # (= 2026-02-01T02:59:59Z -> janeiro em Fortaleza, NÃO fevereiro!).
        # Entra em "foram abertos nos últimos 60 dias", mas NÃO em "estão abertos".
        {
            "id": 102,
            "name": "Oscilação no link principal",
            "content": "<p>Perda de pacotes intermitente.</p>",
            "status": {"id": 5, "name": "Solucionado"},
            "category": {"id": 10, "name": "Rede e Conectividade"},
            "priority": 5,
            "date": "2026-02-01T02:59:59+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": "2026-02-10T18:00:00+00:00",
            "date_close": None,
            "is_deleted": 0,
            "team": [
                _user(101, "requester", "fabio.andrade"),
                _user(8, "assigned", "bruno.tavares"),
            ],
        },
        # ID 103: Rede, Fechado (status 6). Aberto 1s ANTES da janela de 60 dias
        # (2026-01-14T14:59:59Z); date_solve no último segundo de fev/2026 em Fortaleza;
        # date_close no primeiro segundo de mar/2026 em Fortaleza. Técnico 7 duplicado.
        {
            "id": 103,
            "name": "Switch do rack reiniciando",
            "content": "<p>Troca de fonte concluída.</p>",
            "status": {"id": 6, "name": "Fechado"},
            "category": {"id": 10, "name": "Rede e Conectividade"},
            "priority": 4,
            "date": "2026-01-14T14:59:59+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": "2026-02-28T23:59:59-03:00",
            "date_close": "2026-03-01T03:00:00+00:00",
            "is_deleted": "0",
            "team": [
                _user(102, "requester", "gisele.pires"),
                _user(7, "assigned", "ana.ribeiro"),
                _user(7, "assigned", "ana.ribeiro"),
            ],
        },
        # ID 104: Impressão, aberto (status 3 Planejado), aberto há >60 dias.
        # Carla é observer (não deve contar como técnica atribuída).
        {
            "id": 104,
            "name": "Manutenção preventiva de plotter",
            "content": "<p>Agendada para próxima semana.</p>",
            "status": {"id": 3, "name": "Em atendimento (planejado)"},
            "category": {"id": 20, "name": "Impressão"},
            "priority": 2,
            "date": "2025-11-10T15:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": False,
            "team": [
                _user(102, "requester", "gisele.pires"),
                _user(8, "assigned", "bruno.tavares"),
                _user(9, "observer", "carla.menezes"),
            ],
        },
        # ID 105: Acessos e Senhas, Fechado (status 6), em fev/2026.
        {
            "id": 105,
            "name": "Reset de senha do ERP",
            "content": "<p>Usuário bloqueado após tentativas.</p>",
            "status": {"id": 6, "name": "Fechado"},
            "category": {"id": 30, "name": "Acessos e Senhas"},
            "priority": 3,
            "date": "2026-02-15T15:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": "2026-02-16T15:00:00+00:00",
            "date_close": "2026-02-17T15:00:00+00:00",
            "is_deleted": False,
            "team": [
                _user(101, "requester", "fabio.andrade"),
                _user(9, "assigned", "carla.menezes"),
            ],
        },
        # ID 106: Sem categoria, Solucionado (status 5), em mar/2026.
        {
            "id": 106,
            "name": "Solicitação genérica de suporte",
            "content": "<p>Orientação concluída.</p>",
            "status": {"id": 5, "name": "Solucionado"},
            "category": None,
            "priority": 2,
            "date": "2026-03-05T15:00:00+00:00",
            "date_creation": "2026-03-14T10:00:00+00:00",
            "date_solve": "2026-03-06T15:00:00+00:00",
            "date_close": None,
            "is_deleted": False,
            "team": [
                _user(102, "requester", "gisele.pires"),
                _user(9, "assigned", "carla.menezes"),
            ],
        },
        # ID 107: LIXEIRA (is_deleted=True) — nunca deve entrar em contagens/rankings.
        {
            "id": 107,
            "name": "Chamado excluído de rede",
            "content": "<p>Duplicado na lixeira.</p>",
            "status": {"id": 1, "name": "Novo"},
            "category": {"id": 10, "name": "Rede e Conectividade"},
            "priority": 3,
            "date": "2026-03-14T15:00:00+00:00",
            "date_creation": "2026-03-14T15:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": True,
            "team": [
                _user(101, "requester", "fabio.andrade"),
                _user(9, "assigned", "carla.menezes"),
            ],
        },
        # ID 108: LIXEIRA (is_deleted="1") — formato string também deve ser excluído.
        {
            "id": 108,
            "name": "Chamado excluído de impressão",
            "content": "<p>Teste descartado.</p>",
            "status": {"id": 2, "name": "Em atendimento (atribuído)"},
            "category": {"id": 20, "name": "Impressão"},
            "priority": 3,
            "date": "2026-03-14T15:00:00+00:00",
            "date_creation": "2026-03-14T15:00:00+00:00",
            "date_solve": None,
            "date_close": None,
            "is_deleted": "1",
            "team": [
                _user(102, "requester", "gisele.pires"),
                _user(9, "assigned", "carla.menezes"),
            ],
        },
    ]

    timelines = {
        13: [
            {
                "type": "Followup",
                "item": {
                    "id": 1301,
                    "content": "<p>Solicitado log do cliente VPN.</p>",
                    "is_private": 0,
                    "user": {"id": 7, "name": "ana.ribeiro"},
                    "date": "2026-02-20T15:00:00+00:00",
                },
            },
            {
                "type": "Followup",
                "item": {
                    "id": 1302,
                    "content": "<p>SENTINELA-PRIVADO-13: checar firewall interno.</p>",
                    "is_private": 1,
                    "user": {"id": 7, "name": "ana.ribeiro"},
                    "date": "2026-02-20T16:00:00+00:00",
                },
            },
        ],
        42: [
            {
                "type": "Followup",
                "item": {
                    "id": 4201,
                    "content": "<p>Aguardando retorno do usuário sobre o modelo.</p>",
                    "is_private": False,
                    "user": {"id": 7, "name": "ana.ribeiro"},
                    "date": "2026-01-21T12:00:00+00:00",
                },
            }
        ],
    }
    return tickets, timelines


# ---------------------------------------------------------------------------
# Oráculo independente de referência (não chama QueryService nem DatePolicy)
# ---------------------------------------------------------------------------

def oracle_visible_tickets(raw_tickets: list[dict], *, role: str, user_id: int) -> list[dict]:
    """Calcula independentemente o universo autorizado de chamados."""
    visible = []
    for row in raw_tickets:
        if row.get("is_deleted") not in (False, 0, "0"):
            continue
        team = row.get("team")
        if not isinstance(team, list):
            continue
        if role == "staff":
            visible.append(row)
        elif any(
            m.get("type") == "User" and m.get("role") == "requester" and m.get("id") == user_id
            for m in team
        ):
            visible.append(row)
    return visible


def oracle_filter(
    rows: list[dict],
    *,
    statuses: set[int] | None = None,
    category_id: int | None = None,
    assignee_id: int | None = None,
    event: str | None = None,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
) -> list[dict]:
    """Filtra registros de forma independente da implementação testada."""
    matched = []
    for row in rows:
        if statuses is not None and row["status"]["id"] not in statuses:
            continue
        if category_id is not None:
            cat = row.get("category")
            if not cat or cat.get("id") != category_id:
                continue
        if assignee_id is not None:
            assigned_ids = {
                m["id"] for m in row["team"]
                if m.get("type") == "User" and m.get("role") == "assigned"
            }
            if assignee_id not in assigned_ids:
                continue
        if event is not None:
            raw_dt = row.get(event)
            if raw_dt is None:
                continue
            instant = datetime.fromisoformat(raw_dt).astimezone(UTC)
            if start_utc is not None and instant < start_utc:
                continue
            if end_utc is not None and instant >= end_utc:
                continue
        matched.append(row)
    return matched


def oracle_by_category(rows: list[dict]) -> dict[int | None, int]:
    return dict(Counter((r["category"]["id"] if r.get("category") else None) for r in rows))


def oracle_by_assignee(rows: list[dict]) -> dict[int | None, int]:
    counts: Counter[int | None] = Counter()
    for row in rows:
        unique_techs = {
            m["id"] for m in row["team"]
            if m.get("type") == "User" and m.get("role") == "assigned"
        }
        counts.update(unique_techs or {None})
    return dict(counts)


def oracle_leaders(counts: dict[int | None, int]) -> list[tuple[int, int]]:
    ranked = [(eid, cnt) for eid, cnt in counts.items() if eid is not None]
    if not ranked:
        return []
    top = max(cnt for _, cnt in ranked)
    return sorted((eid, cnt) for eid, cnt in ranked if cnt == top)


# ---------------------------------------------------------------------------
# Cliente GLPIClient real com transporte HTTP paginado simulado (206 / 200)
# ---------------------------------------------------------------------------

def make_paged_glpi_client(
    monkeypatch,
    tickets: list[dict],
    timelines: dict[int, list[dict]] | None = None,
    *,
    page_size: int = 3,
    fail_on_start: int | None = None,
    fail_error: Exception | None = None,
    truncate_total: int | None = None,
    fail_timeline_id: int | None = None,
):
    """Cria um GLPIClient real cuja camada HTTP pagina com 206/200 e Content-Range."""
    timelines = timelines or {}
    glpi = GLPIClient("https://glpi.lab.local/api.php/v2", "tok", "ref", "cid", "csec")
    calls: list[tuple[str, int | None]] = []

    def fake_request(method, url, *, params=None):
        assert method == "GET"
        start = (params or {}).get("start", 0)
        calls.append((url, start))

        if url.endswith("/Timeline"):
            ticket_id = int(url.split("/")[-2])
            if fail_timeline_id == ticket_id:
                raise requests.ConnectionError("Falha ao consultar Timeline")
            items = deepcopy(timelines.get(ticket_id, []))
            if not items:
                return SimpleNamespace(status_code=200, headers={}, json=lambda: [])
            return SimpleNamespace(
                status_code=200,
                headers={"Content-Range": f"0-{len(items) - 1}/{len(items)}"},
                json=lambda: items,
            )

        assert url.endswith("/Assistance/Ticket")
        if fail_on_start is not None and start == fail_on_start:
            raise (fail_error or requests.ConnectionError("Página intermediária falhou"))

        total = len(tickets)
        if total == 0:
            return SimpleNamespace(status_code=200, headers={}, json=lambda: [])

        slice_items = deepcopy(tickets[start : start + page_size])
        end = start + len(slice_items) - 1
        advertised_total = truncate_total if truncate_total is not None else total
        status_code = 206 if end + 1 < advertised_total else 200
        return SimpleNamespace(
            status_code=status_code,
            headers={"Content-Range": f"{start}-{end}/{advertised_total}"},
            json=lambda: slice_items,
        )

    monkeypatch.setattr(glpi, "_secure_request", fake_request)
    return glpi, calls


def make_query_service(
    glpi,
    *,
    now: datetime = FIXED_NOW,
    timezone: ZoneInfo = FORTALEZA,
    source_timezone: ZoneInfo | None = None,
) -> QueryService:
    return QueryService(
        AuthorizationService(glpi),
        dates=DatePolicy(timezone=timezone, source_timezone=source_timezone),
        clock=lambda: now,
    )


# ---------------------------------------------------------------------------
# 1. Paginação real (múltiplas páginas 206/200), lixeira, empates e múltiplos técnicos
# ---------------------------------------------------------------------------

def test_multipage_collection_matches_independent_oracle_for_reference_questions_8_to_13(monkeypatch):
    """Automatiza perguntas 8–13 (docs/perguntas-de-referencia.md, seção C) em staff."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, calls = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=3)
    service = make_query_service(glpi)

    staff_universe = oracle_visible_tickets(raw_tickets, role="staff", user_id=STAFF.user_id)
    assert len(staff_universe) == 8  # 10 registros - 2 na lixeira

    # Q8: Quantos chamados estão abertos no momento? (status 1–4)
    q8 = service.statistics(STAFF, {"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}})
    expected_q8 = len(oracle_filter(staff_universe, statuses={1, 2, 3, 4}))
    assert q8["status"] == "success" and q8["scope"] == "global"
    assert q8["completeness"] == {"complete": True}
    assert q8["data"]["value"] == expected_q8 == 4
    # Comprova que paginou todas as 4 páginas (0, 3, 6, 9) sobre 10 registros.
    assert [start for url, start in calls if url.endswith("/Assistance/Ticket")] == [0, 3, 6, 9]

    # Q9: Qual categoria concentra mais chamados? (todos os status e todo o período)
    q9 = service.statistics(STAFF, {"resource": "ticket", "metric": "by_category", "filters": {}})
    expected_cats = oracle_by_category(staff_universe)
    assert q9["status"] == "success"
    assert {g["id"]: g["count"] for g in q9["data"]["groups"]} == expected_cats
    assert [(g["id"], g["count"]) for g in q9["data"]["leaders"]] == oracle_leaders(expected_cats) == [(10, 4)]
    assert q9["data"]["total_matching"] == len(staff_universe) == 8

    # Q10: Quantos chamados de rede foram abertos nos últimos 60 dias? (date, sem restringir status)
    q10 = service.statistics(
        STAFF,
        {
            "resource": "ticket",
            "metric": "count",
            "filters": {"category_id": "Rede", "date_event": "date", "period": "last_60_days"},
        },
    )
    expected_q10 = len(
        oracle_filter(
            staff_universe,
            category_id=10,
            event="date",
            start_utc=FIXED_NOW - timedelta(days=60),
            end_utc=FIXED_NOW,
        )
    )
    assert q10["status"] == "success"
    assert q10["filters_applied"]["category_id"] == 10
    assert q10["data"]["value"] == expected_q10 == 3  # IDs 13 (status 2), 101 (status 1) e 102 (status 5)

    # Q11: Qual o status do chamado 42?
    q11 = service.detail(STAFF, {"resource": "ticket", "id": 42})
    assert q11["status"] == "success" and q11["scope"] == "global"
    assert q11["data"]["id"] == 42
    assert q11["data"]["status"] == "Pendente"
    assert q11["data"]["assignee_status"] == "assigned"
    assert q11["data"]["assignees"] == [{"id": 7, "name": "ana.ribeiro"}]

    # Q12: Quem é o técnico responsável pelo chamado 13? (múltiplos técnicos)
    q12 = service.detail(STAFF, {"resource": "ticket", "id": 13})
    assert q12["status"] == "success"
    assert q12["data"]["assignee_status"] == "assigned"
    assert q12["data"]["assignees"] == [
        {"id": 7, "name": "ana.ribeiro"},
        {"id": 8, "name": "bruno.tavares"},
    ]
    assert q12["data"]["assigned_to"] == ["ana.ribeiro", "bruno.tavares"]

    # Q13: Quantos chamados o técnico com mais atribuições tem? (empate 7 e 8 + deduplicação)
    q13 = service.statistics(STAFF, {"resource": "ticket", "metric": "by_assignee", "filters": {}})
    expected_assignees = oracle_by_assignee(staff_universe)
    assert q13["status"] == "success"
    assert {g["id"]: g["count"] for g in q13["data"]["groups"]} == expected_assignees
    assert [(g["id"], g["count"]) for g in q13["data"]["leaders"]] == oracle_leaders(expected_assignees) == [
        (7, 3),
        (8, 3),
    ]
    # Soma das atribuições (3+3+2+1=9) supera total de chamados (8) porque ticket 13 tem 2 técnicos.
    assert sum(g["count"] for g in q13["data"]["groups"]) == 9 > q13["data"]["total_matching"] == 8


def test_category_tie_and_unassigned_ticket_never_infers_technician_from_text(monkeypatch):
    """Empate em categorias devolve todos os líderes; texto nunca vira técnico."""
    raw_tickets, timelines = build_reference_dataset()
    # Ajusta fixture controlada para empate entre Rede (2) e Impressão (2).
    subset = [t for t in raw_tickets if t["id"] in {13, 42, 101, 104, 107}]
    glpi, _ = make_paged_glpi_client(monkeypatch, subset, timelines, page_size=2)
    service = make_query_service(glpi)

    stats = service.statistics(STAFF, {"resource": "ticket", "metric": "by_category", "filters": {}})
    assert [(g["id"], g["count"]) for g in stats["data"]["leaders"]] == [(10, 2), (20, 2)]

    # Chamado 101 menciona "bruno.tavares" na descrição e tem Group em team, mas 0 assigned/User.
    detail_101 = service.detail(STAFF, {"resource": "ticket", "id": 101})
    assert detail_101["status"] == "success"
    assert detail_101["data"]["assignees"] == []
    assert detail_101["data"]["assignee_status"] == "unassigned"
    assert detail_101["data"]["assigned_to"] == []


def test_empty_collection_is_distinct_from_api_failure(monkeypatch):
    glpi, _ = make_paged_glpi_client(monkeypatch, [], page_size=2)
    service = make_query_service(glpi)

    stat = service.statistics(STAFF, {"resource": "ticket", "metric": "count", "filters": {}})
    listed = service.list(STAFF, {"resource": "ticket", "filters": {}, "limit": 10, "offset": 0})
    assert stat["status"] == "empty" and stat["data"] == {} and stat["completeness"] == {"complete": True}
    assert listed["status"] == "empty" and listed["data"] == [] and listed["completeness"] == {"complete": True}


# ---------------------------------------------------------------------------
# 2. Relógio, fuso, date/date_solve/date_close, limites e estados históricos
# ---------------------------------------------------------------------------

def test_clock_and_fortaleza_timezone_for_date_solve_close_and_month_boundaries(monkeypatch):
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=4)
    service = make_query_service(glpi)
    staff_universe = oracle_visible_tickets(raw_tickets, role="staff", user_id=STAFF.user_id)

    # 2026-02-01T02:59:59Z (ID 102) é 2026-01-31 23:59:59 em Fortaleza -> pertence a 2026-01!
    jan_opened = service.list(
        STAFF,
        {"resource": "ticket", "filters": {"date_event": "date", "month": "2026-01"}},
    )
    assert [r["id"] for r in jan_opened["data"]["records"]] == [42, 102, 103]
    assert jan_opened["period"]["timezone"] == "America/Fortaleza"
    assert jan_opened["period"]["start_inclusive"] == "2026-01-01T03:00:00+00:00"
    assert jan_opened["period"]["end_exclusive"] == "2026-02-01T03:00:00+00:00"

    # Fevereiro de 2026 em Fortaleza contém apenas 13 e 105 (102 ficou em janeiro).
    feb_opened = service.list(
        STAFF,
        {"resource": "ticket", "filters": {"date_event": "date", "month": "2026-02"}},
    )
    assert [r["id"] for r in feb_opened["data"]["records"]] == [13, 105]

    # date_solve em fevereiro de 2026 inclui 102, 103 (23:59:59-03:00) e 105; 106 foi em março.
    feb_solved = service.list(
        STAFF,
        {"resource": "ticket", "filters": {"date_event": "date_solve", "month": "2026-02"}},
    )
    assert [r["id"] for r in feb_solved["data"]["records"]] == [102, 103, 105]

    # date_close em março de 2026 inclui apenas 103 (00:00:00-03:00 = 03:00:00Z); 105 foi em fev.
    mar_closed = service.list(
        STAFF,
        {"resource": "ticket", "filters": {"date_event": "date_close", "month": "2026-03"}},
    )
    assert [r["id"] for r in mar_closed["data"]["records"]] == [103]

    # date_creation recente (2026-03-14) em todos os chamados NÃO engana o filtro por date.
    mar_opened = service.list(
        STAFF,
        {"resource": "ticket", "filters": {"date_event": "date", "date_from": "2026-03-14", "date_to": "2026-03-15"}},
    )
    assert mar_opened["status"] == "empty"

    # Confere consistência contra oráculo independente para janela explícita de dias.
    explicit_start = datetime(2026, 2, 1, 3, 0, 0, tzinfo=UTC)
    explicit_end = datetime(2026, 3, 11, 3, 0, 0, tzinfo=UTC)
    expected_window = oracle_filter(
        staff_universe, event="date", start_utc=explicit_start, end_utc=explicit_end
    )
    counted = service.statistics(
        STAFF,
        {
            "resource": "ticket",
            "metric": "count",
            "filters": {"date_event": "date", "date_from": "2026-02-01", "date_to": "2026-03-10"},
        },
    )
    assert counted["data"]["value"] == len(expected_window) == 4  # IDs 13, 101, 105, 106


def test_abertos_versus_foram_abertos_and_historical_state_without_evidence(monkeypatch):
    """Distingue 'estão abertos' de 'foram abertos' e bloqueia estado histórico sem evidência."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    service = make_query_service(glpi)

    # "Foram abertos" nos últimos 60 dias (sem filtro de status): inclui solucionados/fechados (102, 105, 106).
    opened_60d = service.statistics(
        STAFF,
        {"resource": "ticket", "metric": "count", "filters": {"date_event": "date", "period": "last_60_days"}},
    )
    assert opened_60d["data"]["value"] == 6  # IDs 13, 42, 101, 102, 105, 106

    # "Estão abertos" (status atual 1–4) dentre os abertos nos últimos 60 dias: só 13, 42, 101.
    currently_open_60d = service.statistics(
        STAFF,
        {
            "resource": "ticket",
            "metric": "count",
            "filters": {"status": "abertos", "date_event": "date", "period": "last_60_days"},
        },
    )
    assert currently_open_60d["data"]["value"] == 3

    # "Não fechados" (status 1–5) inclui solucionados (102, 106), excluindo fechados (103, 105).
    not_closed = service.statistics(
        STAFF,
        {"resource": "ticket", "metric": "count", "filters": {"status": "não fechados"}},
    )
    assert not_closed["data"]["value"] == 6

    # Estados históricos sem evidência (ex.: "quantos chamados estavam abertos em 2026-02-05?"):
    # 1) O contrato rejeita eventos históricos inexistentes.
    for bogus_event in ("status_at", "historical_status", "was_open_on", "date_creation"):
        with pytest.raises(QueryContractError):
            service.statistics(
                STAFF,
                {
                    "resource": "ticket",
                    "metric": "count",
                    "filters": {"date_event": bogus_event, "date_from": "2026-02-05", "date_to": "2026-02-05"},
                },
            )
    # 2) Os chamados 102 (aberto 31/01, solucionado 10/02) e 103 (aberto 14/01, fechado 01/03)
    #    ESTAVAM abertos em 05/02, mas status="abertos" reflete apenas o estado ATUAL (não os inclui).
    cohort = service.list(
        STAFF,
        {
            "resource": "ticket",
            "filters": {"status": "abertos", "date_event": "date", "date_from": "2026-01-01", "date_to": "2026-02-05"},
        },
    )
    cohort_ids = [r["id"] for r in cohort["data"]["records"]]
    assert 102 not in cohort_ids and 103 not in cohort_ids
    assert cohort_ids == [42]


def test_day_month_and_366_day_limits_and_naive_source_timezone(monkeypatch):
    """Valida teto de 366 dias, ano bissexto e datas sem offset com/sem GLPI_SOURCE_TIMEZONE."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    service = make_query_service(glpi)

    # Diferença exatamente de 366 dias é aceita; 367 dias levanta QueryContractError.
    ok = service.statistics(
        STAFF,
        {
            "resource": "ticket",
            "metric": "count",
            "filters": {"date_event": "date", "date_from": "2025-03-15", "date_to": "2026-03-16"},
        },
    )
    assert ok["status"] == "success"
    with pytest.raises(QueryContractError):
        service.statistics(
            STAFF,
            {
                "resource": "ticket",
                "metric": "count",
                "filters": {"date_event": "date", "date_from": "2025-03-15", "date_to": "2026-03-17"},
            },
        )

    # Data sem offset sem GLPI_SOURCE_TIMEZONE -> query_failed (jamais presume UTC silenciosamente).
    naive_ticket = deepcopy(raw_tickets[0])
    naive_ticket["date"] = "2026-02-20 11:00:00"
    glpi_naive, _ = make_paged_glpi_client(monkeypatch, [naive_ticket], timelines)
    failed = make_query_service(glpi_naive, source_timezone=None).statistics(
        STAFF,
        {"resource": "ticket", "metric": "count", "filters": {"date_event": "date", "month": "2026-02"}},
    )
    assert failed["status"] == "query_failed" and failed["data"] is None
    assert failed["completeness"] == {"complete": False}

    # Com GLPI_SOURCE_TIMEZONE explícito, interpreta corretamente e conta.
    configured = make_query_service(glpi_naive, source_timezone=FORTALEZA).statistics(
        STAFF,
        {"resource": "ticket", "metric": "count", "filters": {"date_event": "date", "month": "2026-02"}},
    )
    assert configured["status"] == "success" and configured["data"]["value"] == 1


# ---------------------------------------------------------------------------
# 3. Variações, composições combinadas e consistência lista <-> estatística
# ---------------------------------------------------------------------------

def test_variations_and_combined_filters_consistent_between_list_and_statistics(monkeypatch):
    """Variações com novos IDs, combinações de filtros e paginação estável por ID."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=3)
    service = make_query_service(glpi)

    # Composição: categoria + técnico + status múltiplos + período.
    filters = {
        "category_id": "Rede",
        "assignee_id": "bruno.tavares",
        "status": ["Em atendimento (atribuído)", "Solucionado"],
        "date_event": "date",
        "date_from": "2026-01-31",
        "date_to": "2026-02-28",
    }
    listed = service.list(STAFF, {"resource": "ticket", "filters": filters, "limit": 1, "offset": 0})
    page_2 = service.list(STAFF, {"resource": "ticket", "filters": filters, "limit": 1, "offset": 1})
    beyond = service.list(STAFF, {"resource": "ticket", "filters": filters, "limit": 1, "offset": 5})
    counted = service.statistics(STAFF, {"resource": "ticket", "metric": "count", "filters": filters})

    assert listed["data"]["total_matching"] == counted["data"]["value"] == 2
    assert [r["id"] for r in listed["data"]["records"]] == [13]
    assert [r["id"] for r in page_2["data"]["records"]] == [102]
    assert beyond["status"] == "success" and beyond["data"]["records"] == []
    assert beyond["data"]["total_matching"] == 2

    # Novo ID (105) não presente nas perguntas 8–13 fixas.
    detail_105 = service.detail(STAFF, {"resource": "ticket", "id": 105})
    assert detail_105["status"] == "success"
    assert detail_105["data"]["category"] == "Acessos e Senhas"
    assert detail_105["data"]["status"] == "Fechado"
    assert detail_105["data"]["assignees"] == [{"id": 9, "name": "carla.menezes"}]

    # Nome ambíguo de técnico ou categoria exige esclarecimento (QueryAmbiguousError).
    with pytest.raises(QueryAmbiguousError):
        service.list(STAFF, {"resource": "ticket", "filters": {"assignee_id": "a"}})


# ---------------------------------------------------------------------------
# 4. Coleta incompleta / falha de API nunca vira zero ou total parcial
# ---------------------------------------------------------------------------

def test_mid_pagination_failure_and_truncated_collection_never_become_zero_or_partial(monkeypatch):
    raw_tickets, timelines = build_reference_dataset()

    # Caso A: falha na página intermediária (start=3).
    glpi_fail, calls = make_paged_glpi_client(
        monkeypatch, raw_tickets, timelines, page_size=3, fail_on_start=3
    )
    service_fail = make_query_service(glpi_fail)
    for result in (
        service_fail.statistics(STAFF, {"resource": "ticket", "metric": "count", "filters": {}}),
        service_fail.statistics(STAFF, {"resource": "ticket", "metric": "by_category", "filters": {}}),
        service_fail.list(STAFF, {"resource": "ticket", "filters": {}}),
        service_fail.detail(STAFF, {"resource": "ticket", "id": 13}),
    ):
        assert result["status"] == "query_failed"
        assert result["data"] is None
        assert result["completeness"] == {"complete": False}
    assert any(start == 3 for _, start in calls)

    # Caso B: Content-Range promete total maior que o recebido (coleção truncada).
    glpi_trunc = SimpleNamespace(
        search_all=lambda ep: GLPICollection(ep, raw_tickets[:3], total=10, pages=1, complete=True)
    )
    service_trunc = make_query_service(glpi_trunc)
    trunc_result = service_trunc.statistics(STAFF, {"resource": "ticket", "metric": "count", "filters": {}})
    assert trunc_result["status"] == "query_failed" and trunc_result["data"] is None
    assert trunc_result["completeness"] == {"complete": False}

    # Caso C: falha na Timeline durante query_detail não devolve detalhe parcial.
    glpi_tl, _ = make_paged_glpi_client(
        monkeypatch, raw_tickets, timelines, page_size=5, fail_timeline_id=13
    )
    detail_fail = make_query_service(glpi_tl).detail(STAFF, {"resource": "ticket", "id": 13})
    assert detail_fail["status"] == "query_failed" and detail_fail["data"] is None
    assert detail_fail["completeness"] == {"complete": False}


# ---------------------------------------------------------------------------
# 5. Roteamento, perguntas mistas, falha parcial e zero contagem por similaridade
# ---------------------------------------------------------------------------

class PlannedAdapter(CiteAdapter):
    """Adaptador determinístico com plano de rotas injetado (não prova Gemini real)."""

    def __init__(self, plans: list[ToolPlan]):
        super().__init__()
        self._plans = list(plans)
        self.planned_questions: list[str] = []

    def plan_tools(self, question: str, history=None) -> ToolPlan:
        self.planned_questions.append(question)
        if not self._plans:
            raise AssertionError(f"Plano inesperado para: {question!r}")
        return self._plans.pop(0)


class CountingRetriever:
    """Envolve um retriever real para comprovar se a busca por similaridade foi chamada."""

    def __init__(self, inner, *, fail: bool = False):
        self.inner = inner
        self.fail = fail
        self.calls: list[str] = []

    def retrieve(self, question, principal):
        self.calls.append(question)
        if self.fail:
            raise OSError("Índice indisponível nesta consulta")
        return self.inner.retrieve(question, principal)


def test_structured_question_queries_api_fresh_and_never_uses_text_similarity(tmp_path, monkeypatch):
    """Nenhuma contagem é obtida por similaridade de texto; cada pergunta consulta a API."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, calls = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    plans = [
        ToolPlan(
            routes=("structured",),
            structured_operation="query_statistics",
            structured_arguments={"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}},
        ),
        ToolPlan(
            routes=("structured",),
            structured_operation="query_statistics",
            structured_arguments={"resource": "ticket", "metric": "by_category", "filters": {}},
        ),
    ]
    harness = make_harness(tmp_path, adapter=PlannedAdapter(plans), authorization=auth)
    spy_retriever = CountingRetriever(harness.retriever)
    harness.backend.retriever = spy_retriever
    try:
        info, token = harness.start(42)
        reply1 = harness.backend.handle_message(
            info.thread_id, "Quantos chamados estão abertos no momento?", session_token=token
        )
        reads_after_first = len(calls)
        reply2 = harness.backend.handle_message(
            info.thread_id, "Qual categoria concentra mais chamados?", session_token=token
        )

        assert isinstance(reply1, TextReply) and reply1.answer_status == "answered"
        assert isinstance(reply2, TextReply) and reply2.answer_status == "answered"
        # Busca vetorial/RAG nunca foi chamada para responder perguntas estruturadas.
        assert spy_retriever.calls == []
        # A segunda pergunta voltou a consultar a API (sem cache de estatística entre perguntas).
        assert reads_after_first > 0 and len(calls) > reads_after_first
        assert [s.source_type for s in reply1.sources] == ["structured"]
        assert "escopo global" in reply1.sources[0].reference
        assert "atualizado em" in reply1.sources[0].reference
        assert "'value': 4" in reply1.text
    finally:
        harness.close()


def test_mixed_questions_combine_structured_and_articles_with_separate_sources(tmp_path, monkeypatch):
    """Perguntas mistas (estatística+artigo e detalhe+artigo) comprovam uso dos dois caminhos."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, calls = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    plans = [
        # Mista 1: quantidade de chamados de rede abertos + procedimento de VPN no Windows.
        ToolPlan(
            routes=("articles", "structured"),
            article_query="Como configuro a VPN no Windows?",
            structured_operation="query_statistics",
            structured_arguments={
                "resource": "ticket",
                "metric": "count",
                "filters": {"category_id": "Rede", "status": "abertos"},
            },
        ),
        # Mista 2: status do chamado 42 + procedimento de VPN no Windows.
        ToolPlan(
            routes=("articles", "structured"),
            article_query="Como configuro a VPN no Windows?",
            structured_operation="query_detail",
            structured_arguments={"resource": "ticket", "id": 42},
        ),
    ]
    harness = make_harness(tmp_path, adapter=PlannedAdapter(plans), authorization=auth)
    spy_retriever = CountingRetriever(harness.retriever)
    harness.backend.retriever = spy_retriever
    try:
        info, token = harness.start(42)

        mixed_stats = harness.backend.handle_message(
            info.thread_id,
            "Quantos chamados de rede estão abertos e como configuro a VPN no Windows?",
            session_token=token,
        )
        assert isinstance(mixed_stats, TextReply) and mixed_stats.answer_status == "answered"
        assert {s.source_type for s in mixed_stats.sources} == {"article", "structured"}
        assert "'value': 2" in mixed_stats.text  # IDs 13 e 101 (Rede + abertos)
        assert len(spy_retriever.calls) == 1
        assert len(calls) > 0

        mixed_detail = harness.backend.handle_message(
            info.thread_id,
            "Qual o status do chamado 42 e o procedimento da VPN no Windows?",
            session_token=token,
        )
        assert isinstance(mixed_detail, TextReply) and mixed_detail.answer_status == "answered"
        assert {s.source_type for s in mixed_detail.sources} == {"article", "structured"}
        assert "Pendente" in mixed_detail.text
        assert len(spy_retriever.calls) == 2
    finally:
        harness.close()


def test_mixed_question_partial_failure_when_glpi_fails(tmp_path, monkeypatch):
    """Falha no ramo estruturado de pergunta mista preserva artigos e avisa indisponibilidade."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(
        monkeypatch, raw_tickets, timelines, page_size=3, fail_on_start=3
    )
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    plan = ToolPlan(
        routes=("articles", "structured"),
        article_query="Como configuro a VPN no Windows?",
        structured_operation="query_statistics",
        structured_arguments={"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}},
    )
    harness = make_harness(tmp_path, adapter=PlannedAdapter([plan]), authorization=auth)
    try:
        info, token = harness.start(42)
        reply = harness.backend.handle_message(
            info.thread_id,
            "Quantos chamados abertos há e como configuro a VPN no Windows?",
            session_token=token,
        )
        assert isinstance(reply, TextReply) and reply.answer_status == "answered"
        assert any(s.source_type == "article" for s in reply.sources)
        assert "não concluiu a consulta" in reply.text
        assert "uma das fontes solicitadas ficou indisponível" in reply.text
        assert "'value': 0" not in reply.text
    finally:
        harness.close()


def test_mixed_question_partial_failure_when_articles_index_fails_or_cases_unavailable(tmp_path, monkeypatch):
    """Falha no índice de artigos ou ramo cases indisponível preserva o cálculo estruturado."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    plans = [
        ToolPlan(
            routes=("articles", "structured"),
            article_query="Como configuro a VPN no Windows?",
            structured_operation="query_statistics",
            structured_arguments={"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}},
        ),
        ToolPlan(
            routes=("cases", "structured"),
            case_query="VPN desconectando",
            structured_operation="query_detail",
            structured_arguments={"resource": "ticket", "id": 42},
        ),
    ]
    harness = make_harness(tmp_path, adapter=PlannedAdapter(plans), authorization=auth)
    harness.backend.retriever = CountingRetriever(harness.retriever, fail=True)
    try:
        info, token = harness.start(42)

        # Ramo de artigos falha; ramo estruturado é entregue com aviso de falha parcial.
        r1 = harness.backend.handle_message(
            info.thread_id,
            "Quantos chamados estão abertos e como configuro a VPN no Windows?",
            session_token=token,
        )
        assert isinstance(r1, TextReply) and r1.answer_status == "answered"
        assert [s.source_type for s in r1.sources] == ["structured"]
        assert "'value': 4" in r1.text
        assert "uma das fontes solicitadas ficou indisponível" in r1.text

        # Ramo cases ainda indisponível (depende de SIM-01..05); detalhe do chamado 42 é entregue.
        r2 = harness.backend.handle_message(
            info.thread_id,
            "Qual o status do chamado 42 e há casos semelhantes de VPN?",
            session_token=token,
        )
        assert isinstance(r2, TextReply) and r2.answer_status == "answered"
        assert [s.source_type for s in r2.sources] == ["structured"]
        assert "Pendente" in r2.text
        assert "ainda não está disponível" in r2.text
        assert "uma das fontes solicitadas ficou indisponível" in r2.text
    finally:
        harness.close()


def test_historical_question_without_routes_requests_reformulation_without_calling_glpi(tmp_path, monkeypatch):
    """Quando o planejador recusa (routes=[]), o backend não inventa dados nem consulta GLPI."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, calls = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    harness = make_harness(
        tmp_path, adapter=PlannedAdapter([ToolPlan(routes=())]), authorization=auth
    )
    try:
        info, token = harness.start(42)
        reply = harness.backend.handle_message(
            info.thread_id,
            "Quantos chamados estavam abertos em 05/02/2026?",
            session_token=token,
        )
        assert isinstance(reply, TextReply)
        assert reply.answer_status == "no_evidence"
        assert reply.sources == []
        assert calls == []
    finally:
        harness.close()


def test_backend_refinement_handles_contract_error_ambiguity_access_denied_and_local_timezone(tmp_path, monkeypatch):
    """Valida tratamento de QueryContractError, QueryAmbiguousError, AccessDenied e fuso local na resposta."""
    raw_tickets, timelines = build_reference_dataset()
    glpi, _ = make_paged_glpi_client(monkeypatch, raw_tickets, timelines, page_size=5)
    auth = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS)
    plans = [
        # 1) Argumento estruturado inválido proposto pelo planejador -> recusado sem erro 500.
        ToolPlan(
            routes=("structured",),
            structured_operation="query_statistics",
            structured_arguments={"resource": "ticket", "metric": "count", "filters": {"date_event": "status_at"}},
        ),
        # 2) Nome ambíguo de técnico -> pede esclarecimento (ClarificationReply).
        ToolPlan(
            routes=("structured",),
            structured_operation="query_list",
            structured_arguments={"resource": "ticket", "filters": {"assignee_id": "a"}},
        ),
        # 3) Período com datas -> exibe período convertido no fuso America/Fortaleza (-03:00).
        ToolPlan(
            routes=("structured",),
            structured_operation="query_statistics",
            structured_arguments={
                "resource": "ticket",
                "metric": "count",
                "filters": {"date_event": "date", "month": "2026-02"},
            },
        ),
    ]
    harness = make_harness(tmp_path, adapter=PlannedAdapter(plans), authorization=auth)
    try:
        info, token = harness.start(42)

        rejected = harness.backend.handle_message(
            info.thread_id, "Quantos estavam abertos ontem?", session_token=token
        )
        assert isinstance(rejected, TextReply) and rejected.answer_status == "no_evidence"
        assert "validação de contrato" in rejected.text

        clarification = harness.backend.handle_message(
            info.thread_id, "Liste chamados do técnico a", session_token=token
        )
        assert isinstance(clarification, ClarificationReply)
        assert "mais de uma entidade" in clarification.question

        period_reply = harness.backend.handle_message(
            info.thread_id, "Quantos chamados foram abertos em fevereiro de 2026?", session_token=token
        )
        assert isinstance(period_reply, TextReply) and period_reply.answer_status == "answered"
        assert "America/Fortaleza" in period_reply.text
        assert "2026-02-01T00:00:00-03:00" in period_reply.text
        assert "-03:00" in period_reply.sources[0].reference
    finally:
        harness.close()

    # 4) Ferramenta estruturada desabilitada retorna recusa explícita (no_evidence), não indisponibilidade.
    auth_denied = AuthorizationService(glpi, disabled_tools=DISABLED_TOOLS | {"query_statistics"})
    plan_denied = ToolPlan(
        routes=("structured",),
        structured_operation="query_statistics",
        structured_arguments={"resource": "ticket", "metric": "count", "filters": {}},
    )
    harness_denied = make_harness(
        tmp_path / "denied", adapter=PlannedAdapter([plan_denied]), authorization=auth_denied
    )
    try:
        info_d, token_d = harness_denied.start(42)
        denied_reply = harness_denied.backend.handle_message(
            info_d.thread_id, "Quantos chamados existem?", session_token=token_d
        )
        assert isinstance(denied_reply, TextReply)
        assert denied_reply.answer_status == "no_evidence"
        assert "não está autorizada" in denied_reply.text
        assert denied_reply.sources == []
    finally:
        harness_denied.close()
