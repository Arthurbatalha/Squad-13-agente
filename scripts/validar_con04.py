"""Validação CON-04 em leitura. Execute python -m scripts.validar_con04."""
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from scripts.coletar_dados import create_client
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService, TICKETS
from src.config import load_settings
from src.query import QueryService


def main():
    try:
        settings = load_settings(require_glpi=True)
        rows = create_client().search_all(TICKETS)
    except Exception as exc:
        # Mensagens do transporte podem conter URLs e dados do ambiente.
        chain = []
        while exc is not None and len(chain) < 6:
            chain.append(type(exc).__name__)
            exc = exc.__cause__ or exc.__context__
        print("Falha ao coletar do GLPI:", " → ".join(chain))
        return 1

    now = datetime.now(UTC)
    print("referência:", now.isoformat(), "fuso:", settings.app_timezone,
          "fuso de origem configurado:", settings.glpi_source_timezone)
    print("coleção:", len(rows), "total:", rows.total, "páginas:", rows.pages,
          "completa:", rows.complete)
    print("status:", Counter((value.get("id"), value.get("name")) if isinstance(value, dict)
                             else value for value in (row.get("status") for row in rows)))
    print("categoria:", Counter(tuple(sorted(value)) if isinstance(value, dict)
                                else type(value).__name__ for value in (row.get("category") for row in rows)))
    print("team:", Counter((member.get("role"), member.get("type"))
                          for row in rows for member in row.get("team") or []))
    for field in ("date", "date_solve", "date_close"):
        counts = Counter()
        for row in rows:
            raw = row.get(field)
            try:
                key = "ausente" if raw is None else str(datetime.fromisoformat(raw).utcoffset())
            except (TypeError, ValueError):
                key = "malformada"
            counts[key] += 1
        print(field, dict(counts))
        if counts["None"] or counts["malformada"]:
            print("Verifique a origem dos timestamps antes de prosseguir.")
            return 1

    # Reutiliza exatamente a coleta observada, sem segunda leitura do GLPI.
    def snapshot(endpoint):
        assert endpoint == TICKETS
        return rows

    query = QueryService(AuthorizationService(SimpleNamespace(search_all=snapshot)), clock=lambda: now)
    staff = Principal.staff(1)  # Identidade sintética do ensaio, mesmo escopo staff.
    allowed = [
        row for row in rows if type(row.get("id")) is int and row.get("is_deleted") in (False, 0, "0")
        and isinstance(row.get("team"), list)
        and all(isinstance(member.get("role"), str)
                and (member.get("type") != "User" or type(member.get("id")) is int)
                for member in row["team"])
    ]
    print("universo staff:", len(allowed))
    start = now - timedelta(days=60)
    expected_open = sum(row["status"]["id"] in (1, 2, 3, 4) for row in allowed)
    expected_recent = sum(
        start <= datetime.fromisoformat(row["date"]) < now for row in allowed if row.get("date")
    )
    categories = Counter((row.get("category") or {}).get("id") or None for row in allowed)
    assignees = Counter()
    for row in allowed:
        assignees.update({member["id"] for member in row["team"]
                          if member["role"] == "assigned" and member["type"] == "User"
                          and member["id"] > 0} or {None})

    for metric, filters, expected in (
        ("count", {"status": "abertos"}, expected_open),
        ("count", {"date_event": "date", "period": "last_60_days"}, expected_recent),
        ("by_category", {}, categories),
        ("by_assignee", {}, assignees),
    ):
        result = query.statistics(staff, {"resource": "ticket", "metric": metric, "filters": filters})
        data = result["data"]
        assert result["completeness"]["complete"]
        observed = data.get("value", 0) if metric == "count" else {
            group["id"]: group["count"] for group in data.get("groups", ())
        }
        assert observed == expected
        # Imprime apenas totais, sem identidades ou texto dos chamados.
        summary = observed if metric == "count" else sorted(observed.values(), reverse=True)
        print(metric, filters, summary, result.get("period", ""), "confere")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
