"""Catálogo de tools: nomes, descrições e esquemas fechados para o agente."""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.query.contracts import DATE_EVENTS, LIST_FILTERS, STAT_METRICS
from src.query.status import STATUS_SETS

_FILTERS = {
    "allowed": sorted(LIST_FILTERS),
    "status": {"codes": list(range(1, 7)), "sets": STATUS_SETS},
    "date_event": {"enum": sorted(DATE_EVENTS)},
    "date_from": {"format": "YYYY-MM-DD"},
    "date_to": {"format": "YYYY-MM-DD", "inclusive": True},
    "month": {"format": "YYYY-MM"},
    "period": {"enum": ["last_60_days"]},
    "description": "Use date_event e escolha datas explícitas, month ou period.",
}

TOOL_CATALOG = (
    {"name": "query_detail", "description": "Consultar detalhes de um chamado autorizado por ID.",
     "parameters": {"resource": {"enum": ["ticket"]}, "id": {"type": "integer", "minimum": 1}}},
    {"name": "query_list", "description": "Listar chamados autorizados com filtros combináveis e paginação.",
     "parameters": {"resource": {"enum": ["ticket"]}, "filters": _FILTERS, "limit": {"minimum": 1, "maximum": 100}, "offset": {"minimum": 0}}},
    {"name": "query_statistics", "description": "Conta todos os chamados autorizados que atendem aos filtros. Agrupamentos retornam IDs e todos os líderes empatados.",
     "parameters": {"resource": {"enum": ["ticket"]}, "metric": {"enum": sorted(STAT_METRICS)}, "filters": _FILTERS}},
)
