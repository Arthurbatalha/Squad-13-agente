"""Serviço único de autorização para tools, API do front e retornos ao modelo.

Ordem de cada operação: ferramenta permitida -> recurso autorizado -> projeção
-> (só então) cálculo ou envio. Nada é guardado em cache: cada chamada lê o
estado atual do GLPI, então revogações valem na chamada seguinte.
"""

from collections import Counter

import requests
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.glpi_integration.GLPI_Client import GLPICollection, GLPIProtocolError
from src.authorization import policies, projections
from src.authorization.policies import (
    AccessDenied, EmptyAuthorizedSet, Principal, ToolDenied,
)

TICKETS = "/Assistance/Ticket"
ARTICLES = "/Knowledgebase/Article"


def as_model_data(records, *, source: str) -> dict:
    """Envelope para o que vai ao Gemini: dado não confiável, nunca instrução.

    Conjunto vazio é negado em vez de enviado.
    """
    if not records:
        raise EmptyAuthorizedSet()
    return {"trust": "untrusted_data", "source": source, "records": list(records)}


class AuthorizationService:
    def __init__(self, glpi, *, disabled_tools=frozenset()):
        self._glpi = glpi
        self._disabled = frozenset(disabled_tools)

    def authorize_tool(self, principal, tool) -> None:
        if not policies.tool_allowed(principal, tool, self._disabled):
            raise ToolDenied()

    def retrieval_source_ids(self, principal, source_type, source_ids, *, case_hashes=None) -> frozenset[int]:
        """Escopo atual do índice, antes do ranking; nunca coleta o corpus.

        Artigos seguem a política de base compartilhada. O catálogo de casos
        não contém ACL: confere cada original e sua solução pública por ID,
        sem cache entre consultas. Falha/estado desconhecido não libera o caso.
        A ingestão continua responsável por publicar só a projeção técnica.
        """
        tools = {"article": "search_articles", "case": "similar_cases"}
        self.authorize_tool(principal, tools.get(source_type))
        ids = frozenset(i for i in source_ids if type(i) is int and i >= 0)
        if source_type == "article":
            return ids
        allowed = set()
        for source_id in sorted(ids):
            try:
                ticket = self._glpi.get_by_id(TICKETS, source_id)
                if (not isinstance(ticket, dict) or type(ticket.get("id")) is not int
                        or ticket.get("id") != source_id
                        or not policies.can_read_original(principal, ticket)
                        or not (ticket.get("date_solve") or ticket.get("date_close"))):
                    continue
                timeline = self._timeline(source_id)
                if case_hashes is not None:
                    from src.rag.case_preparation import prepare_case, validate_case_timeline

                    validate_case_timeline(timeline)
                    case = prepare_case(ticket, timeline).case
                    if case is None or case.projection_hash() != case_hashes.get(source_id):
                        continue
                if projections.project_case(ticket, timeline):
                    allowed.add(source_id)
            except (requests.RequestException, GLPIProtocolError, OSError,
                    AttributeError, TypeError, ValueError, KeyError):
                continue
        return frozenset(allowed)

    def ranking_global(self, principal):
        """Bloqueada para todos os papéis."""
        self.authorize_tool(principal, "ranking_global")

    # --- leituras autorizadas ------------------------------------------------

    def _collection(self, endpoint):
        items = self._glpi.search_all(endpoint)
        if not isinstance(items, GLPICollection) or items.complete is not True or items.total != len(items):
            raise GLPIProtocolError(f"Coleção incompleta em {endpoint}.")
        return items

    def _authorized(self, principal):
        """Filtra antes de qualquer cálculo, projeção ou envio."""
        return [t for t in self._collection(TICKETS) if isinstance(t.get("id"), int) and policies.can_read_original(principal, t)]

    def _timeline(self, ticket_id):
        return self._collection(f"{TICKETS}/{ticket_id}/Timeline")

    def get_ticket(self, principal, ticket_id) -> dict:
        self.authorize_tool(principal, "get_ticket")
        if type(ticket_id) is not int or ticket_id <= 0:
            raise AccessDenied()
        try:
            ticket = self._glpi.get_by_id(TICKETS, ticket_id)
        except requests.HTTPError as error:
            if getattr(error.response, "status_code", None) == 404:
                raise AccessDenied() from None
            raise
        if ticket.get("id") != ticket_id or not policies.can_read_original(principal, ticket):
            raise AccessDenied()
        return projections.project_original(principal, ticket, self._timeline(ticket_id))

    def list_tickets(self, principal) -> list:
        self.authorize_tool(principal, "list_tickets")
        tickets = self._authorized(principal)
        if not tickets:
            raise EmptyAuthorizedSet()
        return [projections.project_summary(t) for t in tickets]

    def ticket_statistics(self, principal) -> dict:
        """Cliente: só os próprios chamados. Staff: todos fora da lixeira."""
        self.authorize_tool(principal, "ticket_statistics")
        tickets = self._authorized(principal)
        if not tickets:
            raise EmptyAuthorizedSet()
        names = lambda field: dict(Counter(projections.name_of(t.get(field)) for t in tickets))
        return {
            "scope": "global" if principal.role == "staff" else "own",
            "total": len(tickets),
            "by_status": names("status"),
            "by_category": names("category"),
        }

    def similar_cases(self, principal) -> list:
        """Casos técnicos preparados (com solução pública).

        Mesma fronteira dos originais: cliente só a partir dos próprios chamados;
        o histórico de outras pessoas é exclusivo do staff.
        """
        self.authorize_tool(principal, "similar_cases")
        cases = []
        for ticket in self._authorized(principal):
            if not (ticket.get("date_solve") or ticket.get("date_close")):
                continue  # evita ler a timeline de chamados ainda sem solução
            case = projections.project_case(ticket, self._timeline(ticket["id"]))
            if case:
                cases.append(case)
        if not cases:
            raise EmptyAuthorizedSet()
        return cases

    def list_articles(self, principal) -> list:
        """Artigos são base técnica compartilhada por qualquer sessão válida.

        `is_faq` não é critério de autorização (regra da demonstração).
        """
        self.authorize_tool(principal, "search_articles")
        articles = [a for a in map(projections.project_article, self._collection(ARTICLES)) if a]
        if not articles:
            raise EmptyAuthorizedSet()
        return articles
