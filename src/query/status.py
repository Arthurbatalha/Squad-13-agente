"""Códigos e rótulos aceitos para status de chamados GLPI."""
import unicodedata

STATUS_SETS = {
    "abertos": (1, 2, 3, 4),
    "nao fechados": (1, 2, 3, 4, 5),
    "solucionados": (5,),
    "fechados": (6,),
}

_LABELS = {
    1: ("novo", "new"),
    2: ("em atendimento (atribuido)", "processing (assigned)", "assigned"),
    3: ("em atendimento (planejado)", "processing (planned)", "planned"),
    4: ("pendente", "pending"),
    5: ("solucionado", "solved"),
    6: ("fechado", "closed"),
}
_CODES = {label: code for code, labels in _LABELS.items() for label in labels}


def _label(value):
    return " ".join("".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    ).replace("_", " ").split())


def status_code(value):
    if isinstance(value, dict):
        value = value["id"] if "id" in value else value.get("name")
    if type(value) is int and value in _LABELS:
        return value
    if isinstance(value, str):
        label = _label(value)
        if label in {"1", "2", "3", "4", "5", "6"}:
            return int(label)
        if label in _CODES:
            return _CODES[label]
    raise ValueError("status desconhecido")


def status_filter(value):
    items = value if isinstance(value, list) else [value]
    if not items:
        raise ValueError("status vazio")
    codes = set()
    for item in items:
        alias = STATUS_SETS.get(_label(item)) if isinstance(item, str) else None
        if isinstance(item, dict):
            raise ValueError("status do filtro deve ser código ou rótulo")
        codes.update(alias if alias is not None else (status_code(item),))
    return sorted(codes)
