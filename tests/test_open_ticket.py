"""ACO-05: open_ticket (cliente) e abertura completa (executor).

Rodar: python -m pytest -q tests/test_open_ticket.py
Tudo aqui é mock: não prova integração real com o GLPI.
"""
import unittest
from unittest.mock import MagicMock, patch

import requests

from src.authorization.policies import Principal
from src.glpi_integration.GLPI_Client import (
    GLPIClient,
    GLPITicketUnconfirmedError,
    GLPIWriteOutcomeUnknownError,
    TicketRequesterAssignError,
)


class FakeResponse:
    def __init__(self, payload=None, text=None, invalid_json=False):
        self._payload = payload
        self._invalid = invalid_json
        self.text = text if text is not None else ("" if payload is None else "{...}")

    def json(self):
        if self._invalid:
            raise requests.exceptions.JSONDecodeError("inválido", "", 0)
        return self._payload


def make_client(*responses_or_errors):
    client = GLPIClient("http://glpi.test", "tok", "ref", "cid", "sec")
    client._secure_request = MagicMock(side_effect=list(responses_or_errors))
    return client


CREATED = {"id": 42, "name": "T", "category": {"id": 3, "name": "Rede"}}


class AddTicketTests(unittest.TestCase):
    def test_respostas_nao_confirmadas(self):
        casos = {
            "vazia": FakeResponse(text=""),
            "nao_json": FakeResponse(text="<html>", invalid_json=True),
            "lista": FakeResponse([{"id": 1}]),
            "string": FakeResponse("ok", text="ok"),
            "sem_id": FakeResponse({"name": "x"}),
            "id_bool": FakeResponse({"id": True}),
            "id_zero": FakeResponse({"id": 0}),
            "id_negativo": FakeResponse({"id": -3}),
            "id_texto": FakeResponse({"id": "42"}),
        }
        for nome, resp in casos.items():
            with self.subTest(nome):
                client = make_client(resp)
                with self.assertRaises(GLPITicketUnconfirmedError) as ctx:
                    client.add_ticket("t", "c", 3)
                # incerto => mesma família de "resultado desconhecido", sem retry
                self.assertIsInstance(ctx.exception, GLPIWriteOutcomeUnknownError)
                self.assertEqual(client._secure_request.call_count, 1)

    def test_preserva_campos_do_retorno(self):
        client = make_client(FakeResponse(CREATED))
        self.assertEqual(client.add_ticket("t", "c", 3), CREATED)


class OpenTicketTests(unittest.TestCase):
    def test_user_id_invalido_nao_faz_post(self):
        for user_id in (None, 0, -1, True, "7", 1.0):
            with self.subTest(user_id=user_id):
                client = make_client()
                with self.assertRaises(ValueError):
                    client.open_ticket("t", "c", 3, user_id)
                client._secure_request.assert_not_called()

    def test_caminho_completo(self):
        client = make_client(FakeResponse(CREATED), FakeResponse({}, text=""))
        ordem = []
        ticket = client.open_ticket(
            "t", "c", 3, 7, priority=2, on_created=lambda tid: ordem.append(("receipt", tid))
        )
        self.assertEqual(ticket, CREATED)  # category segue objeto com id
        self.assertEqual(client._secure_request.call_count, 2)
        criar, vincular = client._secure_request.call_args_list
        self.assertTrue(criar.args[1].endswith("/Assistance/Ticket"))
        self.assertEqual(criar.kwargs["json"]["category"], {"id": 3})
        self.assertTrue(vincular.args[1].endswith("/Assistance/Ticket/42/TeamMember"))
        self.assertEqual(vincular.kwargs["json"], {"type": "User", "id": 7, "role": "requester"})
        self.assertEqual(ordem, [("receipt", 42)])

    def test_criacao_nao_confirmada_nao_vincula(self):
        client = make_client(FakeResponse({"name": "sem id"}))
        with self.assertRaises(GLPITicketUnconfirmedError):
            client.open_ticket("t", "c", 3, 7)
        self.assertEqual(client._secure_request.call_count, 1)

    def test_falha_no_vinculo_preserva_id_e_nao_recria(self):
        client = make_client(FakeResponse(CREATED), requests.exceptions.HTTPError("500"))
        with self.assertRaises(TicketRequesterAssignError) as ctx:
            client.open_ticket("t", "c", 3, 7)
        self.assertEqual(ctx.exception.ticket_id, 42)
        self.assertFalse(ctx.exception.outcome_uncertain)
        self.assertEqual(client._secure_request.call_count, 2)  # 1 criação, 1 vínculo

    def test_vinculo_com_resultado_incerto(self):
        client = make_client(FakeResponse(CREATED), GLPIWriteOutcomeUnknownError("queda"))
        with self.assertRaises(TicketRequesterAssignError) as ctx:
            client.open_ticket("t", "c", 3, 7)
        self.assertEqual(ctx.exception.ticket_id, 42)
        self.assertTrue(ctx.exception.outcome_uncertain)

    def test_falha_no_recibo_nao_perde_o_id(self):
        client = make_client(FakeResponse(CREATED))
        with self.assertRaises(TicketRequesterAssignError) as ctx:
            client.open_ticket("t", "c", 3, 7, on_created=MagicMock(side_effect=OSError("db")))
        self.assertEqual(ctx.exception.ticket_id, 42)
        self.assertEqual(client._secure_request.call_count, 1)  # não tentou o vínculo


class GetTeamMembersTests(unittest.TestCase):
    def test_valida_ticket_id(self):
        client = make_client()
        for bad in (None, 0, True, "42"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                client.get_team_members(bad)

    def test_usa_endpoint_teammember(self):
        client = make_client()
        client.search_all = MagicMock(return_value=[])
        client.get_team_members(42)
        client.search_all.assert_called_once_with("/Assistance/Ticket/42/TeamMember")


class ExecutorTests(unittest.TestCase):
    PAYLOAD = {"title": "T", "description": "D", "priority": 3, "requester_id": 7, "category_id": 3}

    def run_exec(self, glpi):
        from src.actions import execution

        current = {"payload": self.PAYLOAD, "operation": "open_ticket"}
        record = {"action_id": "a1", "version": 1}
        mocks = {
            "claim_action_execution": MagicMock(return_value=(True, current)),
            "finish_action_execution": MagicMock(),
            "save_ticket_receipt": MagicMock(),
        }
        with patch.multiple(execution, **mocks):
            result = execution.execute_once(
                record, "thread", Principal.staff(1), "hash", glpi, "db.sqlite"
            )
        return result, mocks

    def test_sucesso_grava_recibo_pelo_callback(self):
        glpi = MagicMock()

        def fake_open(*args, on_created=None, **kwargs):
            on_created(7001)
            return {"id": 7001}

        glpi.open_ticket.side_effect = fake_open
        result, mocks = self.run_exec(glpi)
        self.assertEqual((result.status, result.ticket_id), ("succeeded", 7001))
        mocks["save_ticket_receipt"].assert_called_once_with("a1", 7001, "db.sqlite")
        glpi.add_ticket.assert_not_called()

    def test_falha_no_vinculo_vira_parcial_com_id(self):
        glpi = MagicMock()
        glpi.open_ticket.side_effect = TicketRequesterAssignError(42, "falhou")
        result, mocks = self.run_exec(glpi)
        self.assertEqual((result.status, result.ticket_id), ("partial", 42))
        glpi.open_ticket.assert_called_once()  # nunca recria
        glpi.add_ticket.assert_not_called()
        self.assertEqual(mocks["finish_action_execution"].call_args.args[1], "partial")

    def test_criacao_nao_confirmada_vira_incerta_sem_retry(self):
        glpi = MagicMock()
        glpi.open_ticket.side_effect = GLPITicketUnconfirmedError("sem id")
        result, _ = self.run_exec(glpi)
        self.assertEqual((result.status, result.ticket_id), ("uncertain", None))
        glpi.open_ticket.assert_called_once()

    def test_queda_abrupta_vira_incerta(self):
        glpi = MagicMock()
        glpi.open_ticket.side_effect = GLPIWriteOutcomeUnknownError("queda")
        result, _ = self.run_exec(glpi)
        self.assertEqual(result.status, "uncertain")
        glpi.open_ticket.assert_called_once()


if __name__ == "__main__":
    unittest.main()
