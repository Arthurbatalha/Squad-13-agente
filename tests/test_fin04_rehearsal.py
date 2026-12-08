"""Apuração do ensaio com fixtures; nenhuma gravação ou modelo real."""
from types import SimpleNamespace

import pytest

from scripts import conferir_fin04
from src.glpi_integration.GLPI_Client import GLPICollection


class LabReadOnly:
    def __init__(self):
        self.rows = [
            {'id': 1, 'name': 'fixture aberta', 'status': {'id': 1}, 'is_deleted': False, 'team': []},
            {'id': 2, 'name': 'fixture solucionada', 'status': {'id': 5}, 'is_deleted': False, 'team': []},
            {'id': 3, 'name': 'fixture lixo', 'status': {'id': 2}, 'is_deleted': True, 'team': []},
        ]

    def search_all(self, endpoint):
        if endpoint == '/Administration/User':
            rows = [{'id': 42, 'username': 'ana.ribeiro'}, {'id': 12, 'username': 'fabio.andrade'}]
        else:
            rows = self.rows
        return GLPICollection(endpoint, rows, len(rows), 1)


def settings():
    return SimpleNamespace(glpi_base_url_v2='http://localhost:8080/api.php/v2', glpi_username='glpi')


def test_independent_count_excludes_trash_and_solved_and_checks_original(monkeypatch):
    monkeypatch.setattr(conferir_fin04, 'load_settings', lambda **_: settings())
    monkeypatch.setattr(conferir_fin04, 'create_client', LabReadOnly)
    report = conferir_fin04.run(marker='fixture cancelada')
    assert report['total_collected'] == 3 and report['open_count'] == 1
    assert report['non_deleted'] == 2 and report['service_matches_independent_count']
    assert report['cancelled_matches'] == 0
    assert report['client_defensive']['original_denied']


def test_remote_lab_is_refused_before_any_request(monkeypatch):
    def remote(**_):
        value = settings()
        value.glpi_base_url_v2 = 'https://example.invalid/api.php/v2'
        return value
    monkeypatch.setattr(conferir_fin04, 'load_settings', remote)
    monkeypatch.setattr(conferir_fin04, 'create_client', lambda: pytest.fail('Não deve conectar'))
    with pytest.raises(ValueError, match='laboratório local'):
        conferir_fin04.run()
