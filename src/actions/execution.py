"""Registro durável do envio. Depois do claim nenhum erro autoriza retry."""
from src.actions.pending import ActionError
from src.actions.preparation import prepare_open_ticket, prepare_followup
from src.glpi_integration.GLPI_Client import TicketRequesterAssignError
from src.api.schemas import WriteResultReply
from src.session_store import claim_action_execution, finish_action_execution, save_ticket_receipt

PREPARERS = {"open_ticket": prepare_open_ticket, "add_public_followup": prepare_followup}


def draft_from_payload(operation, payload):
    if operation == "open_ticket":
        return {"title": payload["title"], "description": payload["description"],
                "priority": payload["priority"], "requester": payload["requester_id"],
                "category": payload["category_id"]}
    if operation == "add_public_followup":
        return {"ticket_id": payload["ticket_id"], "text": payload["text"]}
    raise ActionError("write_disabled", "Operação desabilitada.")


def recorded(record):
    if record["status"] == "executing":
        return WriteResultReply(action_id=record["action_id"], status="uncertain",
                                ticket_id=(record["result"] or {}).get("ticket_id") or record["payload"].get("ticket_id"),
                                message="Envio iniciado. Confira o resultado no GLPI antes de qualquer nova ação.")
    if record["result"]:
        return WriteResultReply.model_validate(record["result"])
    raise ActionError("no_pending_action", "A ação não está disponível.")


def execute_once(record, thread, principal, token_hash, glpi, path):
    aid = record["action_id"]
    won, current = claim_action_execution(aid, record["version"], path, thread_id=thread,
                                          staff_user_id=principal.user_id, token_hash=token_hash,
                                          role=principal.role)
    if not won:
        return recorded(current)
    p = current["payload"]
    ticket_id = None
    followup_id = None
    try:
        if current["operation"] == "open_ticket":
            # open_ticket valida o solicitante antes do POST, cria uma única vez e
            # chama on_created logo após o ID confirmado (recibo durável).
            ticket = glpi.open_ticket(
                p["title"], p["description"], p["category_id"], p["requester_id"],
                priority=p["priority"],
                on_created=lambda new_id: save_ticket_receipt(aid, new_id, path),
            )
            ticket_id = ticket["id"]
        elif current["operation"] == "add_public_followup":
            ticket_id = p["ticket_id"]
            receipt = glpi.add_follow_up(ticket_id, p["text"])
            if isinstance(receipt, dict) and type(receipt.get("id")) is int:
                followup_id = receipt["id"]
        else:
            raise ActionError("write_disabled", "Operação desabilitada.")
    except TicketRequesterAssignError as exc:
        # Chamado já existe: preserva o ID, registra parcial e NÃO recria nem refaz POST.
        ticket_id = exc.ticket_id
        status = "partial"
        message = ("Chamado criado; confira o solicitante no GLPI. "
                   "Não abra outro chamado para corrigir o vínculo.")
    except Exception:
        status = "uncertain"
        message = "Resultado do envio incerto. Confira o chamado e sua Timeline no GLPI."
    else:
        status, message = "succeeded", "Operação registrada no GLPI."
    result = WriteResultReply(action_id=aid, status=status, ticket_id=ticket_id,
                              followup_id=followup_id, message=message)
    finish_action_execution(aid, status, result.model_dump(), path)
    return result
