import re
import unicodedata


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        char for char in text
        if unicodedata.category(char) != "Mn"
    )
    return text.strip().lower()


def parse_decision(text: str):
    normalized = normalize(text).rstrip(".!?")

    if normalized in {
        "sim",
        "confirmo",
        "confirmar",
        "pode confirmar",
    }:
        return {
            "decision": "yes",
            "text": None,
        }

    if normalized in {
        "nao",
        "cancela",
        "cancelar",
        "cancelo",
        "desisto",
    }:
        return {
            "decision": "no",
            "text": None,
        }

    match = re.match(
        r"^(editar|alterar|corrigir|modificar)\s*:\s*(.+)$",
        text.strip(),
        flags=re.IGNORECASE | re.DOTALL,
    )

    if match:
        return {
            "decision": "edit",
            "text": match.group(2).strip(),
        }

    return None