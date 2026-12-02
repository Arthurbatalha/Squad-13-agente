"""ACO-03: monta a prévia de uma escrita a partir de um rascunho.

Somente leituras no GLPI. O resultado é `PreparedAction` (payload normalizado e
texto exato da prévia, ambos montados aqui, sem o modelo) ou
`NeedsClarification` quando falta ou não é válido algum dado.
"""

from dataclasses import dataclass, field
from typing import Mapping, Optional, Union

import requests

from src.api.schemas import FollowUpPayload, OpenTicketPayload
from src.authorization import policies, projections
from src.authorization.policies import AccessDenied, Principal
from src.glpi_integration.GLPI_Client import GLPICollection

CATEGORIES = "/Dropdowns/ITILCategory"
USERS = "/Administration/User"
TICKETS = "/Assistance/Ticket"

# Mesmo padrão de GLPIClient.add_ticket(); enviado explicitamente no payload.
DEFAULT_PRIORITY = 3
PRIORITIES = {1: "Muito baixa", 2: "Baixa", 3: "Média", 4: "Alta", 5: "Muito alta"}
MAX_TITLE_CHARS = 255
MAX_TEXT_CHARS = 4000

# Todos os usuários fictícios de seed/src/catalogo/usuarios.ts.
DEMO_USERS = frozenset({
    "ana.ribeiro", "bruno.tavares", "carla.menezes", "diego.fontes",
    "elisa.moraes", "fabio.andrade", "gisele.pires", "heitor.campos",
    "irene.duarte", "joana.vasques", "kleber.rocha", "lucia.barros",
    "marcos.leal", "nadia.correia", "otavio.simoes", "paula.nogueira",
})


class PreparationUnavailable(RuntimeError):
    """O GLPI não permitiu validar os dados; nenhuma prévia pode ser criada."""


@dataclass(frozen=True)
class NeedsClarification:
    field: str
    question: str
    options: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PreparedAction:
    operation: str
    payload: Union[OpenTicketPayload, FollowUpPayload]
    preview_text: str
    staff_user_id: int
    target: Optional[str] = None


Result = Union[PreparedAction, NeedsClarification]


def _require_staff(principal):
    if not isinstance(principal, Principal) or principal.role != "staff":
        raise AccessDenied()


def _require_followup_access(principal):
    if (not isinstance(principal, Principal)
            or not policies.tool_allowed(principal, "add_public_followup")):
        raise AccessDenied()


def _check_draft(draft, allowed):
    if not isinstance(draft, Mapping) or set(draft) - allowed:
        raise ValueError("Rascunho com campos não permitidos.")


def _missing(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _text(draft, key, label, limit, *, single_line=False):
    value = draft.get(key)
    if _missing(value):
        return None, NeedsClarification(key, f"Informe {label}.")
    if not isinstance(value, str):
        return None, NeedsClarification(key, f"Informe {label} em texto.")
    value = " ".join(value.split()) if single_line else "\n".join(value.strip().splitlines())
    if len(value) > limit:
        return None, NeedsClarification(
            key, f"Reduza {label} para no máximo {limit} caracteres."
        )
    return value, None


def _block(text):
    """Recua o texto livre para que ele não se passe por um campo da prévia."""
    return "\n".join(f"    {line}" for line in text.split("\n"))


def _collection(glpi, endpoint):
    if glpi is None:
        raise PreparationUnavailable("GLPI indisponível para validar a ação.")
    try:
        items = glpi.search_all(endpoint)
    except (requests.RequestException, OSError, RuntimeError, ValueError):
        raise PreparationUnavailable("Falha ao consultar o GLPI.") from None
    if (not isinstance(items, GLPICollection) or items.complete is not True
            or items.total != len(items)
            or not all(isinstance(item, dict) for item in items)):
        raise PreparationUnavailable("Leitura incompleta do GLPI.")
    return items


def _match(value, entries, key, label):
    """`entries`: {id: (rótulo, nomes aceitos)}. Nunca escolhe entre vários."""
    options = lambda ids: tuple(f"{entries[i][0]} (ID {i})" for i in sorted(ids))
    if _missing(value):
        return None, NeedsClarification(key, f"Informe {label}.", options(entries))
    found = []
    if type(value) is int or (isinstance(value, str) and value.strip().isdecimal()):
        found = [int(value)] if int(value) in entries else []
    elif isinstance(value, str):
        needle = " ".join(value.split()).casefold()
        for exact in (True, False):
            found = [
                i for i, (_, names) in entries.items()
                if any(needle == n.casefold() if exact else needle in n.casefold()
                       for n in names)
            ]
            if found:
                break
    if len(found) == 1:
        return found[0], None
    if found:
        return None, NeedsClarification(
            key, f"Há mais de uma opção para {label}. Qual delas?", options(found)
        )
    return None, NeedsClarification(
        key, f"Não encontrei {label} informado. Escolha uma opção válida.",
        options(entries),
    )


def _categories(glpi):
    entries = {}
    for item in _collection(glpi, CATEGORIES):
        name = item.get("name")
        if type(item.get("id")) is int and item["id"] > 0 and isinstance(name, str) and name:
            full = item.get("completename")
            entries[item["id"]] = (name, [name] + ([full] if isinstance(full, str) else []))
    if not entries:
        raise PreparationUnavailable("Nenhuma categoria disponível.")
    return entries


def _requesters(glpi):
    entries = {}
    for user in _collection(glpi, USERS):
        login = user.get("username")
        if (not isinstance(login, str) or login not in DEMO_USERS
                or type(user.get("id")) is not int or user["id"] <= 0
                or user.get("is_deleted", False) not in (False, "0")
                or user.get("is_active", True) not in (True, "1")):
            continue
        parts = [user.get("firstname"), user.get("realname")]
        full = " ".join(p for p in parts if isinstance(p, str) and p)
        display = full or " ".join(p.capitalize() for p in login.split("."))
        entries[user["id"]] = (f"{display} ({login})", [login, display])
    if not entries:
        raise PreparationUnavailable("Nenhum solicitante disponível.")
    return entries


def prepare_open_ticket(glpi, principal, draft) -> Result:
    """Rascunho: title, description, category, requester e priority (opcional)."""
    _require_staff(principal)
    _check_draft(draft, {"title", "description", "category", "requester", "priority"})

    title, pending = _text(draft, "title", "o título", MAX_TITLE_CHARS, single_line=True)
    if pending:
        return pending
    description, pending = _text(draft, "description", "a descrição", MAX_TEXT_CHARS)
    if pending:
        return pending

    priority = draft.get("priority")
    defaulted = _missing(priority)
    if defaulted:
        priority = DEFAULT_PRIORITY
    elif isinstance(priority, str) and priority.strip().isdecimal():
        priority = int(priority)
    if type(priority) is not int or priority not in PRIORITIES:
        return NeedsClarification(
            "priority", "Informe uma prioridade de 1 a 5.",
            tuple(f"{k} - {v}" for k, v in PRIORITIES.items()),
        )

    # O solicitante nunca é presumido a partir da identidade da sessão.
    requesters = _requesters(glpi)
    requester_id, pending = _match(
        draft.get("requester"), requesters, "requester", "o solicitante"
    )
    if pending:
        return pending
    categories = _categories(glpi)
    category_id, pending = _match(
        draft.get("category"), categories, "category", "a categoria"
    )
    if pending:
        return pending

    payload = OpenTicketPayload(
        title=title, description=description, category_id=category_id,
        priority=priority, requester_id=requester_id,
    )
    preview = "\n".join([
        "Abrir chamado",
        f"Título: {title}",
        "Descrição:",
        _block(description),
        f"Categoria: {categories[category_id][0]} (ID {category_id})",
        f"Prioridade: {priority} - {PRIORITIES[priority]}"
        + (" (padrão)" if defaulted else ""),
        f"Solicitante: {requesters[requester_id][0]}, ID {requester_id}",
    ])
    return PreparedAction("open_ticket", payload, preview, principal.user_id)


def prepare_followup(glpi, principal, draft) -> Result:
    """Rascunho: ticket_id e text. O acompanhamento é sempre público."""
    _require_followup_access(principal)
    _check_draft(draft, {"ticket_id", "text"})

    ticket_id = draft.get("ticket_id")
    if isinstance(ticket_id, str) and ticket_id.strip().isdecimal():
        ticket_id = int(ticket_id)
    if type(ticket_id) is not int or ticket_id <= 0:
        return NeedsClarification("ticket_id", "Informe o número do chamado.")
    text, pending = _text(draft, "text", "o texto do acompanhamento", MAX_TEXT_CHARS)
    if pending:
        return pending
    if glpi is None:
        raise PreparationUnavailable("GLPI indisponível para validar a ação.")

    unavailable = NeedsClarification(
        "ticket_id", "Chamado indisponível. Confira o número informado."
    )
    try:
        ticket = glpi.get_by_id(TICKETS, ticket_id)
    except requests.HTTPError as error:
        if getattr(error.response, "status_code", None) == 404:
            return unavailable
        raise PreparationUnavailable("Falha ao consultar o GLPI.") from None
    except (requests.RequestException, OSError, RuntimeError, ValueError):
        raise PreparationUnavailable("Falha ao consultar o GLPI.") from None
    if (not isinstance(ticket, dict) or ticket.get("id") != ticket_id
            or not policies.can_read_original(principal, ticket)):
        return unavailable
    title = ticket.get("name")
    status = projections.name_of(ticket.get("status"))
    if not isinstance(title, str) or not title or not status:
        raise PreparationUnavailable("Chamado sem título ou status legível.")

    payload = FollowUpPayload(ticket_id=ticket_id, text=text, is_private=False)
    preview = "\n".join([
        "Adicionar acompanhamento",
        f"Chamado: #{ticket_id}",
        f"Título: {' '.join(title.split())}",
        f"Status: {status}",
        "Visibilidade: Pública",
        "Texto:",
        _block(text),
    ])
    return PreparedAction(
        "add_public_followup", payload, preview, principal.user_id,
        target=str(ticket_id),
    )
