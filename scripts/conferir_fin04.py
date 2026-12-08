"""Apuração somente leitura do laboratório para a FIN-04, sem Gemini.

python -m scripts.conferir_fin04 --output /tmp/fin04-before.json
python -m scripts.conferir_fin04 --ticket-id ID --marker 'FIN-04 fixture ...' --output /tmp/fin04-after.json
"""
import argparse
from datetime import datetime, UTC
import json
from pathlib import Path
from urllib.parse import urlparse

from scripts.coletar_dados import create_client
from src.config import load_settings
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.query.service import QueryService
from src.sessions import SessionService


def run(ticket_id=None, marker=None):
    settings = load_settings(require_glpi=True)
    if urlparse(settings.glpi_base_url_v2).hostname not in {'localhost', '127.0.0.1'}:
        raise ValueError('Ensaio restrito ao laboratório local.')
    client = create_client()
    users = client.search_all('/Administration/User')
    sessions = SessionService(lambda: users, integration_username=settings.glpi_username)
    staff = Principal.staff(next(iter(sessions.staff_options())))
    tickets = client.search_all('/Assistance/Ticket')
    if not tickets.complete or len(tickets) != tickets.total:
        raise ValueError('Coleta incompleta.')
    rows = [t for t in tickets if t.get('is_deleted') in (False, 0, '0')]
    # Apuração independente: dropdown numérico conforme API, sem usar o motor de filtros.
    def code(ticket):
        value = ticket['status']
        return int(value['id'] if isinstance(value, dict) else value)
    expected = sum(code(t) in {1, 2, 3, 4} for t in rows)
    service = QueryService(AuthorizationService(client))
    stats = service.statistics(staff, {'resource': 'ticket', 'metric': 'count', 'filters': {'status': 'abertos'}})
    if stats['status'] != 'success' or stats['data']['value'] != expected:
        raise AssertionError('Divergência entre serviço e coleta completa.')
    clients = sessions.client_options()
    defensive = {'available': bool(clients)}
    if clients:
        principal = Principal.client(next(iter(clients)))
        foreign = next(t for t in rows if not any(m.get('type') == 'User' and m.get('role') == 'requester'
                       and m.get('id') == principal.user_id for m in t['team']))
        denied = service.detail(principal, {'resource': 'ticket', 'id': foreign['id']})
        assert denied['status'] == 'access_denied' and denied['data'] is None
        defensive.update({'profile': 'client', 'foreign_ticket_id': foreign['id'], 'original_denied': True,
                          'demonstration': 'serviço público QueryService, fora da UI staff'})
    result = {'checked_at': datetime.now(UTC).isoformat(), 'source': 'GLPI real, somente leitura',
              'total_collected': len(tickets), 'non_deleted': len(rows), 'open_count': expected,
              'service_matches_independent_count': True, 'client_defensive': defensive}
    if marker:
        result['cancelled_matches'] = sum(t.get('name') == marker+' CANCELADO' for t in tickets)
        assert result['cancelled_matches'] == 0
        result['created_matches'] = sum(t.get('name') == marker for t in tickets)
    if ticket_id:
        ticket = client.get_by_id('/Assistance/Ticket', ticket_id)
        members = client.get_team_members(ticket_id)
        followups = [e['item'] for e in client.get_timeline(ticket_id) if e.get('type') == 'Followup']
        requester = next(u['id'] for u in users if u.get('username') == 'fabio.andrade')
        assert any(m.get('id') == requester and m.get('role') == 'requester' and m.get('type') == 'User' for m in members)
        matching = [f for f in followups if f.get('content') == marker+' acompanhamento público.'] if marker else []
        assert len(matching) == 1 and matching[0]['is_private'] is False
        result['write_verification'] = {'ticket_id': ticket['id'], 'requester_id': requester,
                                       'requester_verified': True, 'followup_id': matching[0]['id'],
                                       'public': True, 'content_matches': True}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ticket-id', type=int)
    parser.add_argument('--marker')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = run(args.ticket_id, args.marker)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False))
