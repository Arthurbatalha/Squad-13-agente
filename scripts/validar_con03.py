"""CON-03: ensaios reais separados (integração GLPI sem LLM e ensaio Gemini + GLPI).

Uso:
    python -m scripts.validar_con03 --mode glpi
    python -m scripts.validar_con03 --mode gemini
    python -m scripts.validar_con03 --mode all

Este script NÃO usa fixtures simuladas nem altera registros no GLPI (somente leitura).
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.coletar_dados import create_client
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService, TICKETS
from src.config import load_settings
from src.glpi_integration.GLPI_Client import GLPICollection
from src.model.gemini_adapter import GeminiAdapter, ModelAdapterError
from src.query import QueryAmbiguousError, QueryContractError, QueryService
from src.query.contracts import DetailQuery, ListQuery, StatisticsQuery
from src.query.dates import DatePolicy


def _error_chain(exc: BaseException) -> str:
    chain = []
    cur: BaseException | None = exc
    while cur is not None and len(chain) < 6:
        chain.append(type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
    return " -> ".join(chain)


def _oracle_visible(rows, *, role: str, user_id: int):
    visible = []
    for row in rows:
        if type(row.get("id")) is not int:
            continue
        if row.get("is_deleted") not in (False, 0, "0"):
            continue
        team = row.get("team")
        if not isinstance(team, list):
            continue
        if not all(
            isinstance(m, dict)
            and isinstance(m.get("role"), str)
            and (m.get("type") != "User" or type(m.get("id")) is int)
            for m in team
        ):
            continue
        if role == "staff":
            visible.append(row)
        elif any(
            m.get("type") == "User" and m.get("role") == "requester" and m.get("id") == user_id
            for m in team
        ):
            visible.append(row)
    return visible


def _oracle_categories(rows) -> dict[int | None, int]:
    return dict(Counter(((r.get("category") or {}).get("id") or None) for r in rows))


def _oracle_assignees(rows) -> dict[int | None, int]:
    counts: Counter[int | None] = Counter()
    for row in rows:
        assigned = {
            m["id"]
            for m in row.get("team") or []
            if m.get("type") == "User" and m.get("role") == "assigned" and m.get("id", 0) > 0
        }
        counts.update(assigned or {None})
    return dict(counts)


def _oracle_leaders(counts: dict[int | None, int]) -> list[tuple[int, int]]:
    ranked = [(eid, cnt) for eid, cnt in counts.items() if eid is not None]
    if not ranked:
        return []
    top = max(cnt for _, cnt in ranked)
    return sorted((eid, cnt) for eid, cnt in ranked if cnt == top)


def _snapshot_glpi(client, tickets: GLPICollection):
    """Reaproveita a mesma coleta paginada de chamados e consulta Timelines reais sob demanda."""
    timelines_cache: dict[str, GLPICollection] = {}

    def search_all(endpoint: str):
        if endpoint == TICKETS:
            return tickets
        if endpoint.endswith("/Timeline"):
            if endpoint not in timelines_cache:
                timelines_cache[endpoint] = client.search_all(endpoint)
            return timelines_cache[endpoint]
        raise AssertionError(f"Endpoint inesperado no ensaio: {endpoint}")

    return SimpleNamespace(search_all=search_all)


def _pick_month_for(rows, field: str, tz: ZoneInfo) -> str:
    """Seleciona um mês YYYY-MM real com eventos presentes no corpus (sem hardcode)."""
    months = Counter()
    for row in rows:
        raw = row.get(field)
        if isinstance(raw, str):
            dt = datetime.fromisoformat(raw).astimezone(tz)
            months[dt.strftime("%Y-%m")] += 1
    return months.most_common(1)[0][0] if months else "2026-01"


def _month_bounds_utc(month_str: str, tz: ZoneInfo) -> tuple[datetime, datetime]:
    year, month = map(int, month_str.split("-"))
    start = datetime(year, month, 1, 0, 0, 0, tzinfo=tz).astimezone(UTC)
    next_dt = (datetime(year, month, 28, tzinfo=tz) + timedelta(days=4)).replace(day=1)
    end = datetime(next_dt.year, next_dt.month, 1, 0, 0, 0, tzinfo=tz).astimezone(UTC)
    return start, end


def run_glpi_integration(client, settings) -> dict:
    """Nível 2 (Alternativa C): integração real staff contra o GLPI, sem chamar Gemini."""
    now = datetime.now(UTC)
    tickets = client.search_all(TICKETS)
    assert tickets.complete is True and tickets.total == len(tickets)

    snapshot = _snapshot_glpi(client, tickets)
    dates = DatePolicy(settings.timezone, settings.glpi_source_timezone)
    service = QueryService(AuthorizationService(snapshot), dates=dates, clock=lambda: now)

    staff = Principal.staff(7)
    staff_other = Principal.staff(8)
    staff_rows = _oracle_visible(tickets, role="staff", user_id=staff.user_id)
    cats = _oracle_categories(staff_rows)
    assignees = _oracle_assignees(staff_rows)

    rede_id = next(
        (
            r["category"]["id"]
            for r in staff_rows
            if isinstance(r.get("category"), dict) and "rede" in str(r["category"].get("name", "")).casefold()
        ),
        None,
    )
    active_month = _pick_month_for(staff_rows, "date", settings.timezone)
    solve_month = _pick_month_for(staff_rows, "date_solve", settings.timezone)
    close_month = _pick_month_for(staff_rows, "date_close", settings.timezone)

    m_start, m_end = _month_bounds_utc(active_month, settings.timezone)
    s_start, s_end = _month_bounds_utc(solve_month, settings.timezone)
    c_start, c_end = _month_bounds_utc(close_month, settings.timezone)

    start_60 = now - timedelta(days=60)
    expected_q8 = sum(r["status"]["id"] in (1, 2, 3, 4) for r in staff_rows)
    expected_q10 = sum(
        (r.get("category") or {}).get("id") == rede_id
        and start_60 <= datetime.fromisoformat(r["date"]).astimezone(UTC) < now
        for r in staff_rows
        if r.get("date")
    )
    expected_not_closed = sum(r["status"]["id"] in (1, 2, 3, 4, 5) for r in staff_rows)
    expected_month = sum(
        m_start <= datetime.fromisoformat(r["date"]).astimezone(UTC) < m_end
        for r in staff_rows
        if r.get("date")
    )
    expected_solve_month = sum(
        s_start <= datetime.fromisoformat(r["date_solve"]).astimezone(UTC) < s_end
        for r in staff_rows
        if r.get("date_solve")
    )
    expected_close_month = sum(
        c_start <= datetime.fromisoformat(r["date_close"]).astimezone(UTC) < c_end
        for r in staff_rows
        if r.get("date_close")
    )
    expected_open_rede = [
        r["id"]
        for r in sorted(staff_rows, key=lambda x: x["id"])
        if r["status"]["id"] in (1, 2, 3, 4) and (r.get("category") or {}).get("id") == rede_id
    ]
    top_tech_id = _oracle_leaders(assignees)[0][0]
    expected_top_tech_open = sum(
        r["status"]["id"] in (1, 2, 3, 4)
        and any(m["type"] == "User" and m["role"] == "assigned" and m["id"] == top_tech_id for m in r["team"])
        for r in staff_rows
    )

    checks: list[dict] = []

    def record(name: str, operation: str, params: dict, observed, expected, ok: bool):
        checks.append({
            "case": name,
            "operation": operation,
            "params": params,
            "observed": observed,
            "expected": expected,
            "match": ok,
        })

    # Q8
    p_q8 = {"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}}
    r_q8 = service.statistics(staff, p_q8)
    obs_q8 = r_q8["data"].get("value", 0)
    record("Q8_abertos_staff", "query_statistics", p_q8, obs_q8, expected_q8, obs_q8 == expected_q8 and r_q8["scope"] == "global")

    # Q9
    p_q9 = {"resource": "ticket", "metric": "by_category", "filters": {}}
    r_q9 = service.statistics(staff, p_q9)
    obs_cats = {g["id"]: g["count"] for g in r_q9["data"]["groups"]}
    obs_cat_leaders = [(g["id"], g["count"]) for g in r_q9["data"]["leaders"]]
    record(
        "Q9_categoria_lider_staff",
        "query_statistics",
        p_q9,
        {"leaders": obs_cat_leaders, "groups_count": len(obs_cats)},
        {"leaders": _oracle_leaders(cats), "groups_count": len(cats)},
        obs_cats == cats and obs_cat_leaders == _oracle_leaders(cats),
    )

    # Q10
    p_q10 = {
        "resource": "ticket",
        "metric": "count",
        "filters": {"category_id": "Rede", "date_event": "date", "period": "last_60_days"},
    }
    r_q10 = service.statistics(staff, p_q10)
    obs_q10 = r_q10["data"].get("value", 0) if r_q10["status"] == "success" else 0
    record(
        "Q10_rede_60d_staff",
        "query_statistics",
        p_q10,
        {"status": r_q10["status"], "value": obs_q10},
        {"value": expected_q10},
        obs_q10 == expected_q10 and r_q10["completeness"]["complete"] is True,
    )

    # Q11 (chamado 42)
    t42 = next((r for r in staff_rows if r["id"] == 42), None)
    p_q11 = {"resource": "ticket", "id": 42}
    r_q11 = service.detail(staff, p_q11)
    exp_42_status = t42["status"]["name"] if t42 else None
    obs_42_status = r_q11["data"]["status"] if r_q11["status"] == "success" else None
    record(
        "Q11_status_chamado_42_staff",
        "query_detail",
        p_q11,
        {"status": obs_42_status, "assignee_status": r_q11["data"]["assignee_status"] if r_q11["data"] else None},
        {"status": exp_42_status},
        obs_42_status == exp_42_status and r_q11["scope"] == "global",
    )

    # Q12 (chamado 13)
    t13 = next((r for r in staff_rows if r["id"] == 13), None)
    exp_13_techs = (
        sorted(m["id"] for m in t13["team"] if m["type"] == "User" and m["role"] == "assigned")
        if t13
        else []
    )
    p_q12 = {"resource": "ticket", "id": 13}
    r_q12 = service.detail(staff, p_q12)
    obs_13_techs = sorted(m["id"] for m in (r_q12["data"]["assignees"] if r_q12["data"] else []))
    record(
        "Q12_tecnico_chamado_13_staff",
        "query_detail",
        p_q12,
        {"assignee_ids": obs_13_techs, "assignee_status": r_q12["data"]["assignee_status"] if r_q12["data"] else None},
        {"assignee_ids": exp_13_techs, "assignee_status": "assigned" if exp_13_techs else "unassigned"},
        obs_13_techs == exp_13_techs,
    )

    # Q13 (técnico com mais atribuições)
    p_q13 = {"resource": "ticket", "metric": "by_assignee", "filters": {}}
    r_q13 = service.statistics(staff, p_q13)
    obs_ass = {g["id"]: g["count"] for g in r_q13["data"]["groups"]}
    obs_ass_leaders = [(g["id"], g["count"]) for g in r_q13["data"]["leaders"]]
    record(
        "Q13_tecnico_mais_atribuicoes_staff",
        "query_statistics",
        p_q13,
        {"leaders": obs_ass_leaders, "groups_count": len(obs_ass)},
        {"leaders": _oracle_leaders(assignees), "groups_count": len(assignees)},
        obs_ass == assignees and obs_ass_leaders == _oracle_leaders(assignees),
    )

    # Variação 1: não fechados (1-5)
    p_nc = {"resource": "ticket", "metric": "count", "filters": {"status": "não fechados"}}
    r_nc = service.statistics(staff, p_nc)
    obs_nc = r_nc["data"].get("value", 0)
    record("VAR_nao_fechados_staff", "query_statistics", p_nc, obs_nc, expected_not_closed, obs_nc == expected_not_closed)

    # Variação 2: mês real do corpus (foram abertos no mês)
    p_month = {"resource": "ticket", "metric": "count", "filters": {"date_event": "date", "month": active_month}}
    r_month = service.statistics(staff, p_month)
    obs_month = r_month["data"].get("value", 0)
    record(
        f"VAR_abertos_mes_{active_month}_staff",
        "query_statistics",
        p_month,
        obs_month,
        expected_month,
        obs_month == expected_month,
    )

    # Variação 3: listagem paginada consistente com contagem e ordem estável por ID
    p_list = {
        "resource": "ticket",
        "filters": {"status": "abertos", "category_id": "Rede"},
        "limit": 5,
        "offset": 5,
    }
    r_list = service.list(staff, p_list)
    obs_ids = [rec["id"] for rec in r_list["data"]["records"]] if r_list["status"] == "success" else []
    obs_total = r_list["data"]["total_matching"] if r_list["status"] == "success" else 0
    record(
        "VAR_listagem_paginada_rede_abertos",
        "query_list",
        p_list,
        {"total_matching": obs_total, "page_ids": obs_ids},
        {"total_matching": len(expected_open_rede), "page_ids": expected_open_rede[5:10]},
        obs_total == len(expected_open_rede) and obs_ids == expected_open_rede[5:10],
    )

    # Variação 4: chamado sem técnico (se houver no corpus)
    unassigned_ticket = next(
        (
            r for r in staff_rows
            if not any(m["type"] == "User" and m["role"] == "assigned" for m in r["team"])
        ),
        None,
    )
    if unassigned_ticket is not None:
        p_un = {"resource": "ticket", "id": unassigned_ticket["id"]}
        r_un = service.detail(staff, p_un)
        record(
            f"VAR_detalhe_sem_tecnico_id_{unassigned_ticket['id']}",
            "query_detail",
            p_un,
            {"assignees": r_un["data"]["assignees"], "assignee_status": r_un["data"]["assignee_status"]},
            {"assignees": [], "assignee_status": "unassigned"},
            r_un["data"]["assignees"] == [] and r_un["data"]["assignee_status"] == "unassigned",
        )

    # Variação 5: solucionados e fechados em meses reais do corpus (date_solve e date_close)
    p_solve = {"resource": "ticket", "metric": "count", "filters": {"date_event": "date_solve", "month": solve_month}}
    r_solve = service.statistics(staff, p_solve)
    obs_solve = r_solve["data"].get("value", 0)
    record(
        f"VAR_solucionados_mes_{solve_month}_staff",
        "query_statistics",
        p_solve,
        obs_solve,
        expected_solve_month,
        obs_solve == expected_solve_month,
    )

    p_close = {"resource": "ticket", "metric": "count", "filters": {"date_event": "date_close", "month": close_month}}
    r_close = service.statistics(staff, p_close)
    obs_close = r_close["data"].get("value", 0)
    record(
        f"VAR_fechados_mes_{close_month}_staff",
        "query_statistics",
        p_close,
        obs_close,
        expected_close_month,
        obs_close == expected_close_month,
    )

    # Variação 6: composição técnico líder + status abertos (carga de trabalho atual)
    p_load = {
        "resource": "ticket",
        "metric": "count",
        "filters": {"assignee_id": top_tech_id, "status": "abertos"},
    }
    r_load = service.statistics(staff, p_load)
    obs_load = r_load["data"].get("value", 0)
    record(
        f"VAR_carga_abertos_tecnico_{top_tech_id}_staff",
        "query_statistics",
        p_load,
        obs_load,
        expected_top_tech_open,
        obs_load == expected_top_tech_open,
    )

    # Escopo staff (Alternativa C): dois personagens staff compartilham escopo global; ID inexistente retorna access_denied
    r_other = service.statistics(staff_other, {"resource": "ticket", "metric": "count", "filters": {"status": "abertos"}})
    record(
        "SCOPE_staff_dois_personagens_escopo_global",
        "query_statistics",
        {"staff_ids": [staff.user_id, staff_other.user_id], "metric": "count", "status": "abertos"},
        {"scope": r_other["scope"], "value": r_other["data"].get("value", 0)},
        {"scope": "global", "value": expected_q8},
        r_other["scope"] == "global" and r_other["data"].get("value", 0) == expected_q8,
    )

    r_missing = service.detail(staff, {"resource": "ticket", "id": 999999})
    record(
        "SCOPE_staff_id_inexistente_negado",
        "query_detail",
        {"resource": "ticket", "id": 999999},
        {"status": r_missing["status"], "scope": r_missing["scope"], "data": r_missing["data"]},
        {"status": "access_denied", "scope": "global", "data": None},
        r_missing["status"] == "access_denied" and r_missing["scope"] == "global" and r_missing["data"] is None,
    )

    return {
        "level": "real_glpi_integration_no_llm",
        "reference_utc": now.isoformat(),
        "app_timezone": settings.app_timezone,
        "glpi_source_timezone": str(settings.glpi_source_timezone),
        "tickets_collected": len(tickets),
        "pages": tickets.pages,
        "complete": tickets.complete,
        "staff_universe": len(staff_rows),
        "all_passed": all(c["match"] for c in checks),
        "checks": checks,
    }


def _execute_structured_plan(service: QueryService, principal: Principal, op: str | None, args: dict | None):
    if op == "query_detail":
        DetailQuery.parse(args)
        return service.detail(principal, args)
    if op == "query_list":
        ListQuery.parse(args)
        return service.list(principal, args)
    if op == "query_statistics":
        StatisticsQuery.parse(args)
        return service.statistics(principal, args)
    raise QueryContractError(f"Operação estruturada inválida: {op!r}")


def _summarize_envelope(env: dict) -> dict:
    data = env.get("data")
    summary: dict = {
        "status": env.get("status"),
        "operation": env.get("operation"),
        "scope": env.get("scope"),
        "complete": (env.get("completeness") or {}).get("complete"),
        "filters_applied": env.get("filters_applied"),
    }
    if "period" in env:
        summary["period"] = env["period"]
    if isinstance(data, dict):
        if "value" in data:
            summary["value"] = data["value"]
        elif "leaders" in data:
            summary["leaders"] = data["leaders"]
            summary["total_matching"] = data.get("total_matching")
        elif "total_matching" in data and "records" in data:
            summary["total_matching"] = data["total_matching"]
            summary["returned_ids"] = [r["id"] for r in data["records"]]
        elif "id" in data and "status" in data:
            summary["ticket_id"] = data["id"]
            summary["ticket_status"] = data["status"]
            summary["assignee_status"] = data.get("assignee_status")
            summary["assignees"] = data.get("assignees")
    return summary


def run_gemini_trial(client, settings) -> dict:
    """Nível 3: ensaio real com Gemini (interpretação/roteamento) + GLPI real."""
    now = datetime.now(UTC)
    tickets = client.search_all(TICKETS)
    assert tickets.complete is True and tickets.total == len(tickets)
    snapshot = _snapshot_glpi(client, tickets)
    dates = DatePolicy(settings.timezone, settings.glpi_source_timezone)
    service = QueryService(AuthorizationService(snapshot), dates=dates, clock=lambda: now)
    staff = Principal.staff(7)
    staff_rows = _oracle_visible(tickets, role="staff", user_id=staff.user_id)
    solve_month = _pick_month_for(staff_rows, "date_solve", settings.timezone)

    adapter = GeminiAdapter.from_env()

    prompts = [
        ("ref_Q8", "Quantos chamados estão abertos no momento?"),
        ("ref_Q9", "Qual categoria concentra mais chamados?"),
        ("ref_Q10", "Quantos chamados de rede foram abertos nos últimos 60 dias?"),
        ("ref_Q11", "Qual o status do chamado 42?"),
        ("ref_Q12", "Quem é o técnico responsável pelo chamado 13?"),
        ("ref_Q13", "Quantos chamados o técnico com mais atribuições tem?"),
        ("parafrase_Q8", "Me diga quantos tickets ainda estão em aberto atualmente."),
        ("parafrase_Q9", "Qual área concentra o maior volume de tickets?"),
        ("variacao_novo_id", "Qual é a situação atual do chamado 100?"),
        ("variacao_composicao", f"Quantos chamados foram solucionados em {solve_month}?"),
        ("variacao_listagem", "Liste os 5 primeiros chamados abertos da categoria Impressão."),
        ("estado_historico", "Quantos chamados estavam abertos exatamente no dia 15/01/2026?"),
        ("mista_estatistica_artigo", "Quantos chamados de rede estão abertos e como configuro a VPN no Windows?"),
        ("mista_detalhe_artigo", "Qual o status do chamado 42 e como instalo a impressora do meu andar?"),
    ]

    results = []
    for tag, question in prompts:
        entry: dict = {"case": tag, "question": question}
        try:
            plan = adapter.plan_tools(question)
            entry["plan"] = {
                "routes": list(plan.routes),
                "article_query": plan.article_query,
                "case_query": plan.case_query,
                "structured_operation": plan.structured_operation,
                "structured_arguments": plan.structured_arguments,
            }
        except (ModelAdapterError, Exception) as exc:
            entry["plan_error"] = f"{type(exc).__name__}: {exc}"
            results.append(entry)
            continue

        if "structured" in plan.routes:
            try:
                env = _execute_structured_plan(
                    service, staff, plan.structured_operation, plan.structured_arguments
                )
                entry["contract_valid"] = True
                entry["structured_result"] = _summarize_envelope(env)
            except (QueryContractError, QueryAmbiguousError) as exc:
                entry["contract_valid"] = False
                entry["contract_error"] = f"{type(exc).__name__}: {exc}"
        else:
            entry["contract_valid"] = None
            entry["structured_result"] = None
        results.append(entry)

    return {
        "level": "real_gemini_and_glpi_trial",
        "model": adapter.model_name,
        "reference_utc": now.isoformat(),
        "app_timezone": settings.app_timezone,
        "tickets_collected": len(tickets),
        "cases": results,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ensaios reais CON-03 (GLPI e Gemini).")
    parser.add_argument("--mode", choices=("glpi", "gemini", "all"), default="glpi")
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        settings = load_settings(require_glpi=True)
        client = create_client()
    except Exception as exc:
        print("Falha ao inicializar cliente GLPI:", _error_chain(exc), file=sys.stderr)
        return 1

    report: dict = {}
    exit_code = 0

    if args.mode in ("glpi", "all"):
        try:
            glpi_report = run_glpi_integration(client, settings)
            report["glpi"] = glpi_report
            print(f"[GLPI REAL] universo staff={glpi_report['staff_universe']} "
                  f"({glpi_report['tickets_collected']} chamados em {glpi_report['pages']} páginas)")
            for item in glpi_report["checks"]:
                mark = "OK" if item["match"] else "FALHA"
                print(f"  - [{mark}] {item['case']}: {item['observed']}")
            if not glpi_report["all_passed"]:
                exit_code = 1
        except Exception as exc:
            print("Falha no ensaio GLPI:", _error_chain(exc), file=sys.stderr)
            return 1

    if args.mode in ("gemini", "all"):
        try:
            gemini_report = run_gemini_trial(client, settings)
            report["gemini"] = gemini_report
            print(f"\n[GEMINI REAL] modelo={gemini_report['model']}")
            for item in gemini_report["cases"]:
                if "plan_error" in item:
                    print(f"  - [PLAN_ERROR] {item['case']}: {item['plan_error']}")
                else:
                    p = item["plan"]
                    res = item.get("structured_result") or item.get("contract_error") or "sem ramo structured"
                    print(
                        f"  - {item['case']}: routes={p['routes']} op={p['structured_operation']} "
                        f"args={p['structured_arguments']} -> {res}"
                    )
        except Exception as exc:
            print("Falha no ensaio Gemini:", _error_chain(exc), file=sys.stderr)
            return 1

    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRelatório JSON salvo em: {args.output_json}")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
