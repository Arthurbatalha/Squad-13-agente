"""Resolução segura de nomes de categoria e responsável para IDs do GLPI."""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.query.contracts import QueryAmbiguousError, QueryContractError


from src.authorization.policies import team_members


def category(ticket):
    value = ticket.get("category")
    if isinstance(value, dict) and type(value.get("id")) is int and value["id"] > 0:
        return value
    return None


def assignees(ticket):
    return [member for member in team_members(ticket) or []
            if member["role"] == "assigned" and member["id"] > 0]


def resolve_id(tickets, field: str, value):
    """Resolve nomes usando somente registros já autorizados. ID numérico é validado."""
    if field not in {"category_id", "assignee_id"}: raise QueryContractError("campo de resolução inválido")
    if type(value) is int and value > 0: return value
    if not isinstance(value, str) or not value.strip(): raise QueryContractError("informe nome ou ID")
    needle = value.strip().casefold()
    found = {}
    for ticket in tickets:
        entities = (category(ticket),) if field == "category_id" else assignees(ticket)
        for entity in entities:
            if entity and isinstance(entity.get("name"), str) and entity["name"]:
                found[entity["id"]] = entity["name"]
    matches = {i: name for i, name in found.items() if name.casefold() == needle}
    if not matches:
        matches = {i: name for i, name in found.items() if needle in name.casefold()}
    if len(matches) > 1: raise QueryAmbiguousError("nome corresponde a mais de uma entidade; especifique melhor")
    if not matches: raise QueryContractError("entidade não encontrada no escopo autorizado")
    return next(iter(matches))
