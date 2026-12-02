"""Validação controlada da ACO-02 no GLPI de laboratório.

Este ensaio registra um único acompanhamento público no chamado fechado #126,
usando o fluxo da API real (prévia e decisão) e depois confere a Timeline.
Requer o backend real em execução na porta 8000 e configuração GLPI em .env.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.coletar_dados import create_client


API_BASE = "http://127.0.0.1:8000"
TICKET_ID = 126
CLIENT_LOGIN = "fabio.andrade"
FOLLOWUP_TEXT = "Teste ACO-02: validação de gravação de acompanhamento público."
TIMEOUT_SECONDS = 15


def _status_id(ticket):
    status = ticket.get("status")
    return status.get("id") if isinstance(status, dict) else status


def _plain_text(value):
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", value)).split())


def _fail(message):
    print(f"ACO-02 interrompida: {message}")
    raise SystemExit(1)


def main():
    glpi = create_client()
    users = glpi.search_all("/Administration/User")
    client_ids = [
        user.get("id") for user in users
        if isinstance(user, dict) and user.get("username") == CLIENT_LOGIN
        and type(user.get("id")) is int
    ]
    if len(client_ids) != 1:
        _fail("não foi possível identificar unicamente o personagem cliente no GLPI.")
    client_id = client_ids[0]

    ticket_before = glpi.get_by_id("/Assistance/Ticket", TICKET_ID)
    team = ticket_before.get("team")
    is_requester = isinstance(team, list) and any(
        isinstance(member, dict)
        and member.get("type") == "User"
        and member.get("role") == "requester"
        and member.get("id") == client_id
        for member in team
    )
    if ticket_before.get("is_deleted") not in (False, 0, "0"):
        _fail(f"o chamado #{TICKET_ID} está na lixeira ou sem estado válido.")
    if str(_status_id(ticket_before)) != "6":
        _fail(f"o chamado #{TICKET_ID} não está mais fechado.")
    if not is_requester:
        _fail(f"o personagem cliente não é solicitante do chamado #{TICKET_ID}.")

    initial_timeline = glpi.get_timeline(TICKET_ID)
    initial_followup_ids = {
        item.get("id")
        for entry in initial_timeline
        if isinstance(entry, dict) and entry.get("type") == "Followup"
        and isinstance((item := entry.get("item")), dict)
        and type(item.get("id")) is int
    }
    if any(
        isinstance(entry, dict)
        and entry.get("type") == "Followup"
        and isinstance(entry.get("item"), dict)
        and FOLLOWUP_TEXT in _plain_text(entry["item"].get("content"))
        for entry in initial_timeline
    ):
        _fail("o texto exclusivo do ensaio já existe na Timeline; nada foi enviado.")

    session = requests.Session()
    try:
        characters_response = session.get(
            f"{API_BASE}/api/characters", params={"role": "client"},
            timeout=TIMEOUT_SECONDS,
        )
        characters_response.raise_for_status()
        characters = characters_response.json().get("characters", [])
        if not any(c.get("id") == client_id for c in characters if isinstance(c, dict)):
            _fail("a API não oferece o personagem cliente encontrado no GLPI; confira CHAT_BACKEND=real.")

        session_response = session.post(
            f"{API_BASE}/api/sessions",
            json={"role": "client", "character_id": client_id},
            timeout=TIMEOUT_SECONDS,
        )
        session_response.raise_for_status()
        session_info = session_response.json()
        if session_info.get("role") != "client":
            _fail("a API não iniciou uma sessão cliente.")
        thread_id = session_info["thread_id"]

        draft = {"ticket_id": TICKET_ID, "text": FOLLOWUP_TEXT}
        preview_response = session.post(
            f"{API_BASE}/api/sessions/{thread_id}/messages",
            json={"text": "adicionar acompanhamento: " + json.dumps(draft, ensure_ascii=False)},
            timeout=TIMEOUT_SECONDS,
        )
        preview_response.raise_for_status()
        reply = preview_response.json().get("reply", {})
        if reply.get("type") != "preview":
            _fail("a API não retornou uma prévia; nenhum acompanhamento foi enviado.")
        action = reply.get("action", {})
        payload = action.get("payload", {})
        preview_text = action.get("preview_text", "")
        if (
            action.get("operation") != "add_public_followup"
            or payload.get("ticket_id") != TICKET_ID
            or payload.get("text") != FOLLOWUP_TEXT
            or payload.get("is_private") is not False
            or "Status: Fechado" not in preview_text
            or "Visibilidade: Pública" not in preview_text
        ):
            _fail("a prévia divergiu do alvo, status, texto ou visibilidade aprovados.")

        print("Prévia conferida:")
        print(preview_text)
        result = {}
        try:
            decision_response = session.post(
                f"{API_BASE}/api/sessions/{thread_id}/decisions",
                json={
                    "action_id": action["action_id"],
                    "version": action["version"],
                    "decision": "yes",
                },
                timeout=TIMEOUT_SECONDS,
            )
            decision_response.raise_for_status()
            result = decision_response.json().get("reply", {})
        except requests.RequestException:
            print("Resposta da decisão indisponível; vou conferir a Timeline sem reenviar.")
        print(f"Resultado da API: {result.get('status', 'sem confirmação recebida')}")
        print(f"ID de acompanhamento retornado: {result.get('followup_id')}")
    except requests.RequestException as exc:
        _fail(f"falha de comunicação com a API ({type(exc).__name__}); confira o backend.")

    # Uma falha ou timeout no POST nunca é repetida. A verificação abaixo é só leitura.
    matches = []
    for attempt in range(3):
        timeline = glpi.get_timeline(TICKET_ID)
        matches = [
            entry["item"]
            for entry in timeline
            if isinstance(entry, dict)
            and entry.get("type") == "Followup"
            and isinstance(entry.get("item"), dict)
            and entry["item"].get("items_id") == TICKET_ID
            and FOLLOWUP_TEXT in _plain_text(entry["item"].get("content"))
            and entry["item"].get("is_private") in (False, 0, "0")
            and entry["item"].get("id") not in initial_followup_ids
        ]
        if matches:
            break
        if attempt < 2:
            time.sleep(1)

    ticket_after = glpi.get_by_id("/Assistance/Ticket", TICKET_ID)
    status_unchanged = (
        str(_status_id(ticket_after)) == str(_status_id(ticket_before)) == "6"
    )
    if not matches:
        _fail("não encontrei o acompanhamento público novo na Timeline; não repita o envio.")
    if not status_unchanged:
        _fail("o acompanhamento apareceu, mas o status mudou; confira manualmente o chamado.")

    followup_id = result.get("followup_id")
    if followup_id is not None and all(item.get("id") != followup_id for item in matches):
        _fail("o ID retornado pela API não corresponde ao item verificado na Timeline.")
    print(f"Timeline: acompanhamentos públicos novos encontrados = {len(matches)}")
    print(f"Status antes/depois: {_status_id(ticket_before)} / {_status_id(ticket_after)} (inalterado)")
    print("ACO-02: integração real verificada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
