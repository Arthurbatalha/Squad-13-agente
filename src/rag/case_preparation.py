"""SIM-03: elegibilidade, extração de Solution e sanitização técnica de casos.

Pipeline somente leitura para preparar chamados solucionados ou fechados
(status 5/6, fora da lixeira e com item `Solution` válido na Timeline) em casos
técnicos sanitizados compatíveis com `ING-01`, `ING-02`, `ING-03` e `ING-04`.

Regras adotadas e documentadas (GLPI 11.0.8 + Decisão 4 + Alternativa C):
- Elegibilidade do chamado: `is_deleted` explicitamente falso (fail-closed),
  `status` em `{5, 6}` (Solucionado ou Fechado) e `team` bem formado.
- Seleção de `Solution` na Timeline:
  * Considera exclusivamente entradas com `type == "Solution"` e `item` dict;
    `Followup`, `Task` e demais tipos nunca substituem solução.
  * Status de solução no GLPI (`ITILSolution.status` / `CommonITILValidation`):
    `1` (NONE), `2` (WAITING — padrão observado nos registros do lab),
    `3` (ACCEPTED) e `None` (não informado) são aceitos como não rejeitados;
    `4` (`refused`/`rejected`/`rejeitada`) é descartado como solução rejeitada;
    status desconhecido falha fechado.
  * Soluções cujo HTML convertido resulte vazio/sem texto útil são descartadas.
  * Havendo múltiplas soluções válidas ou editadas, prioriza aprovadas
    (`status == 3`) sobre não aprovadas e, em seguida, seleciona a mais recente
    por `(date_mod ou date_creation em UTC, solution_id, posição na Timeline)`.
- Sanitização fail-closed: remove identificações pessoais em título, problema,
  solução e links (e-mails, `mailto:`, `/front/user.form.php`, URLs com
  credenciais, caminhos pessoais, CPFs, telefones e nomes/logins conhecidos),
  preservando contexto técnico explícito (software, versão, ambiente, comandos e
  links neutros). Casos que falhem na verificação pós-sanitização ou fiquem sem
  conteúdo técnico útil são retidos fora do corpus.
- Separação de autoria e datas: preserva `solution_created_at` (`date_creation`),
  `solution_updated_at` (`date_mod`), `assigned_technicians` (`team` com
  `role="assigned"` e `type="User"`) e `solution_registered_by` (`Solution.user`),
  sem confundir técnico atribuído, autor do registro e executor real.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import html as html_lib
import re
import unicodedata
from typing import Any

from src.authorization.policies import flag, team_members
from src.glpi_integration.GLPI_Client import GLPICollection, GLPIProtocolError
from src.query.status import status_code
from src.rag.chunk_contract import (
    MINILM_MAX_TOKENS,
    PreparationTokenizer,
    PreparedChunk,
)
from src.rag.preparation import _ListItemCounts, _NumberedHTML2Text, prepare_source

CASE_SOURCE_REFERENCE = "/Assistance/Ticket"
SANITIZATION_VERSION = "sim-03-v1"
ELIGIBLE_TICKET_STATUSES = frozenset({5, 6})

# Placeholders padronizados emitidos pela sanitização.
EMAIL_PLACEHOLDER = "[email removido]"
PATH_PLACEHOLDER = "[caminho pessoal]"
LINK_PLACEHOLDER = "[link removido]"
PERSON_PLACEHOLDER = "[usuário]"
PII_PLACEHOLDER = "[dado pessoal removido]"

_PLACEHOLDERS = (
    EMAIL_PLACEHOLDER,
    PATH_PLACEHOLDER,
    LINK_PLACEHOLDER,
    PERSON_PLACEHOLDER,
    PII_PLACEHOLDER,
)

# Contas de sistema / termos curtos comuns que não devem ser removidos como nome pessoal.
_NON_PERSONAL_LOGINS = frozenset({
    "glpi",
    "admin",
    "system",
    "sistema",
    "suporte",
    "support",
    "normal",
    "post-only",
    "tech",
})
_COMMON_SHORT_WORDS = frozenset({
    "com", "sem", "por", "para", "dos", "das", "nos", "nas", "que", "uma",
    "nao", "não", "sim", "rede", "vpn", "erp", "dns", "ssl", "tcp", "udp",
    "usb", "mac", "win", "web", "app", "api", "log", "pdf", "zip",
})

# Regexes de detecção e limpeza.
_EMAIL_RE = re.compile(r"(?i)\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b")
_WIN_PATH_RE = re.compile(
    r"(?i)(?:(?<![\w/\\])[A-Z]:\\Users\\[^\\\s\"'`<>|)\]]+(?:\\[^\s\"'`<>|)\]]*)*"
    r"|(?<![\w/\\])[A-Z]:/Users/[^/\s\"'`<>|)\]]+(?:/[^\s\"'`<>|)\]]*)*"
    r"|\\\\[^\\\s\"'`<>|)\]]+\\Users\\[^\\\s\"'`<>|)\]]+(?:\\[^\s\"'`<>|)\]]*)*)"
)
_UNIX_PATH_RE = re.compile(
    r"(?<![\w:/])/(?:home|Users)/[^/\s\"'`<>|)\]]+(?:/[^\s\"'`<>|)\]]*)*"
)
_CPF_RE = re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+55\s?)?\(?\d{2}\)?\s?9\d{4}[-\s]?\d{4}(?!\d)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+(?:\s+\"[^\"]*\")?)\)")
_BARE_URL_RE = re.compile(r"(?i)\b(?:https?://|mailto:|file://)[^\s<>)\]]+")
_DATA_URI_RE = re.compile(r"(?i)\bdata:[a-z0-9.+-]+/[a-z0-9.+-]+;base64,[a-z0-9+/=]{16,}")
_SCRIPT_TAG_RE = re.compile(r"(?i)<\s*script\b")
_SENSITIVE_URL_RE = re.compile(
    r"(?i)(?:^mailto:|^file://|/front/user\.form\.php|/administration/user/"
    r"|[?&](?:token|access_token|password|passwd|pwd|secret|api_?key|user|username|email)="
    r"|://[^/\s@]+@|/home/|/users/|\\users\\)"
)

_SOLUTION_STATUS_LABELS = {
    "1": (1, "none"),
    "none": (1, "none"),
    "2": (2, "waiting"),
    "waiting": (2, "waiting"),
    "aguardando": (2, "waiting"),
    "waiting for approval": (2, "waiting"),
    "3": (3, "accepted"),
    "accepted": (3, "accepted"),
    "approved": (3, "approved"),
    "aprovada": (3, "accepted"),
    "aprovado": (3, "accepted"),
    "4": (4, "refused"),
    "refused": (4, "refused"),
    "rejected": (4, "refused"),
    "rejeitada": (4, "refused"),
    "rejeitado": (4, "refused"),
}


@dataclass(frozen=True)
class SelectedSolution:
    """Solução válida selecionada a partir da Timeline de um chamado."""

    solution_id: int
    raw_html: str
    markdown: str
    status_code: int | None
    status_label: str
    created_at: str | None
    updated_at: str | None
    registered_by: dict[str, Any] | None


@dataclass(frozen=True)
class PreparedCase:
    """Caso técnico elegível, sanitizado e rastreável (pronto para indexação)."""

    id: int
    source_id: int
    source_reference: str
    title: str
    problem: str
    solution: str
    content_markdown: str
    solution_id: int
    solution_status: str
    solution_created_at: str | None
    solution_updated_at: str | None
    ticket_date: str | None
    ticket_date_solve: str | None
    ticket_date_close: str | None
    category: dict[str, Any] | None
    assigned_technicians: tuple[dict[str, Any], ...]
    solution_registered_by: dict[str, Any] | None
    sanitization_version: str = SANITIZATION_VERSION

    def projection_hash(self) -> str:
        import hashlib
        import json

        fields = [self.id, self.title, self.problem, self.solution, self.solution_id,
                  self.solution_status, self.solution_created_at, self.solution_updated_at,
                  self.sanitization_version]
        return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()

    def to_preparation_source(self) -> dict[str, Any]:
        """Dicionário compatível com `ING-01` (`prepare_source`) e `ING-04` (`is_source_eligible`)."""
        return {
            "id": self.id,
            "source_id": self.source_id,
            "title": self.title,
            "content": _case_sections_to_html(self.problem, self.solution),
            "problem": self.problem,
            "solution": self.solution,
            "source_reference": self.source_reference,
            "date_mod": self.solution_updated_at or self.solution_created_at,
            "solution_id": self.solution_id,
            "solution_status": self.solution_status,
            "solution_created_at": self.solution_created_at,
            "solution_updated_at": self.solution_updated_at,
            "ticket_date": self.ticket_date,
            "ticket_date_solve": self.ticket_date_solve,
            "ticket_date_close": self.ticket_date_close,
            "category": dict(self.category) if self.category else None,
            "assigned_technicians": [dict(t) for t in self.assigned_technicians],
            "solution_registered_by": (
                dict(self.solution_registered_by) if self.solution_registered_by else None
            ),
            "sanitization_version": self.sanitization_version,
        }


@dataclass(frozen=True)
class CaseDecision:
    """Resultado de elegibilidade/sanitização para um único chamado."""

    ticket_id: int | None
    eligible: bool
    reason: str
    case: PreparedCase | None = None


@dataclass(frozen=True)
class PreparedCaseChunks:
    """Trechos `ING-01` gerados para um caso, preservando o vínculo problema↔solução."""

    case: PreparedCase
    chunks: tuple[PreparedChunk, ...]

    @property
    def source_id(self) -> int:
        return self.case.source_id

    @property
    def solution_id(self) -> int:
        return self.case.solution_id

    @property
    def chunk_ids(self) -> tuple[str, ...]:
        return tuple(chunk["chunk_id"] for chunk in self.chunks)


@dataclass(frozen=True)
class CaseCollectionResult:
    """Saída da coleta completa de casos elegíveis, pronta para `SIM-05` / `ING-04`."""

    cases: tuple[PreparedCase, ...]
    retained: tuple[tuple[int | None, str], ...]
    candidates_checked: int
    tickets_scanned: int
    is_complete: bool

    def to_sources(self) -> list[dict[str, Any]]:
        """Converte todos os casos elegíveis para o formato consumido por `ING-01`/`ING-04`."""
        return [case.to_preparation_source() for case in self.cases]


# ---------------------------------------------------------------------------
# Conversão HTML <-> Markdown consistente com ING-01
# ---------------------------------------------------------------------------

def _normalize_fold(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(ch)
    )


def html_to_markdown(raw: str) -> str:
    """Converte HTML do GLPI em Markdown usando o conversor da ING-01 (`body_width=0`)."""
    if not isinstance(raw, str):
        raise TypeError("Conteúdo HTML deve ser string.")
    if not raw.strip():
        return ""
    counter = _ListItemCounts()
    counter.feed(raw)
    counter.close()
    converter = _NumberedHTML2Text(counter.counts)
    rendered = converter.handle(raw)
    lines = [line.rstrip() for line in rendered.splitlines()]
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def _inline_markdown_to_html(text: str) -> str:
    """Converte links Markdown neutros em `<a href>` escapando todo o restante."""
    parts: list[str] = []
    pos = 0
    for match in _MD_LINK_RE.finditer(text):
        parts.append(html_lib.escape(text[pos : match.start()]))
        label = html_lib.escape(match.group(1))
        url = match.group(2).split(maxsplit=1)[0]
        parts.append(f'<a href="{html_lib.escape(url, quote=True)}">{label}</a>')
        pos = match.end()
    parts.append(html_lib.escape(text[pos:]))
    return "".join(parts)


def _markdown_block_to_html(markdown: str) -> str:
    """Converte blocos sanitizados (parágrafos/listas) em HTML semântico para `ING-01`."""
    blocks: list[str] = []
    list_tag: str | None = None
    list_items: list[str] = []
    paragraph_lines: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            joined = " ".join(paragraph_lines)
            blocks.append(f"<p>{_inline_markdown_to_html(joined)}</p>")
            paragraph_lines.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if list_tag and list_items:
            items_html = "".join(f"<li>{_inline_markdown_to_html(item)}</li>" for item in list_items)
            blocks.append(f"<{list_tag}>{items_html}</{list_tag}>")
        list_tag = None
        list_items.clear()

    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            flush_paragraph()
            flush_list()
            continue
        ordered = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        unordered = re.match(r"^[-*+]\s+(.*)$", stripped)
        if ordered:
            flush_paragraph()
            if list_tag != "ol":
                flush_list()
                list_tag = "ol"
            list_items.append(ordered.group(2))
        elif unordered:
            flush_paragraph()
            if list_tag != "ul":
                flush_list()
                list_tag = "ul"
            list_items.append(unordered.group(1))
        else:
            flush_list()
            paragraph_lines.append(stripped)

    flush_paragraph()
    flush_list()
    return "\n".join(blocks)


def _case_sections_to_html(problem: str, solution: str) -> str:
    return (
        f"<h2>Problema</h2>\n{_markdown_block_to_html(problem)}\n"
        f"<h2>Solução</h2>\n{_markdown_block_to_html(solution)}"
    )


# ---------------------------------------------------------------------------
# Elegibilidade e extração de Solution da Timeline
# ---------------------------------------------------------------------------

def is_ticket_candidate(ticket: Any) -> tuple[bool, str]:
    """Verifica pré-elegibilidade do chamado antes de consultar sua Timeline."""
    if not isinstance(ticket, Mapping):
        return False, "invalid_ticket"
    ticket_id = ticket.get("id")
    if type(ticket_id) is not int or ticket_id <= 0:
        return False, "invalid_ticket_id"
    if flag(ticket.get("is_deleted")) is not False:
        return False, "deleted_or_unknown_trash"
    if team_members(ticket) is None:
        return False, "malformed_team"
    try:
        code = status_code(ticket.get("status"))
    except ValueError:
        return False, "unknown_status"
    if code not in ELIGIBLE_TICKET_STATUSES:
        return False, "ineligible_status"
    title = ticket.get("name") if "name" in ticket else ticket.get("title")
    if not isinstance(title, str) or not title.strip():
        return False, "missing_title"
    content = ticket.get("content")
    if not isinstance(content, str) or not content.strip():
        return False, "missing_problem_content"
    return True, "candidate"


def _parse_solution_status(raw: Any) -> tuple[int | None, str, bool]:
    """Retorna `(code, label, is_valid_non_rejected)`.

    Status 4 (`refused`) é rejeitado; 1/2/3 e None são aceitos; desconhecido falha fechado.
    """
    if raw is None:
        return None, "unspecified", True
    if isinstance(raw, Mapping):
        value = raw["id"] if "id" in raw else raw.get("name")
    else:
        value = raw
    if isinstance(value, bool):
        return None, "unknown", False
    if type(value) is int:
        if value in (1, 2, 3):
            return value, _SOLUTION_STATUS_LABELS[str(value)][1], True
        if value == 4:
            return 4, "refused", False
        return None, "unknown", False
    if isinstance(value, str):
        key = " ".join(_normalize_fold(value).split())
        if key in _SOLUTION_STATUS_LABELS:
            code, label = _SOLUTION_STATUS_LABELS[key]
            return code, label, code != 4
    return None, "unknown", False


def _timestamp_sort_key(raw: Any) -> float:
    if not isinstance(raw, str) or not raw.strip():
        return float("-inf")
    try:
        dt = datetime.fromisoformat(raw.strip())
        if dt.utcoffset() is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).timestamp()
    except ValueError:
        return float("-inf")


def _extract_user_ref(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        user_id = raw.get("id")
        name = raw.get("name")
        if (type(user_id) is int and user_id > 0) or (isinstance(name, str) and name.strip()):
            result: dict[str, Any] = {}
            if type(user_id) is int and user_id > 0:
                result["id"] = user_id
            if isinstance(name, str) and name.strip():
                result["name"] = name.strip()
            return result
    elif isinstance(raw, str) and raw.strip():
        return {"name": raw.strip()}
    return None


def _has_alphanumeric_content(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def select_valid_solution(timeline: Iterable[Any]) -> tuple[SelectedSolution | None, str]:
    """Seleciona a solução válida da Timeline (descarta Followup, vazias e rejeitadas)."""
    if not isinstance(timeline, Iterable) or isinstance(timeline, (str, bytes, Mapping)):
        return None, "invalid_timeline"

    saw_solution = False
    saw_rejected = False
    saw_empty = False
    valid_candidates: list[tuple[tuple[int, float, int, int], SelectedSolution]] = []

    for index, entry in enumerate(timeline):
        if not isinstance(entry, Mapping):
            continue
        if entry.get("type") != "Solution":
            continue
        item = entry.get("item")
        if not isinstance(item, Mapping):
            continue
        saw_solution = True

        sol_id = item.get("id")
        if type(sol_id) is not int or sol_id <= 0:
            continue

        sol_code, sol_label, accepted_or_open = _parse_solution_status(item.get("status"))
        if not accepted_or_open:
            saw_rejected = True
            continue

        raw_content = item.get("content")
        if not isinstance(raw_content, str) or not raw_content.strip():
            saw_empty = True
            continue

        markdown = html_to_markdown(raw_content)
        if not markdown or not _has_alphanumeric_content(markdown):
            saw_empty = True
            continue

        created_at = item.get("date_creation") if isinstance(item.get("date_creation"), str) else None
        updated_at = item.get("date_mod") if isinstance(item.get("date_mod"), str) else None
        effective_ts = _timestamp_sort_key(updated_at or created_at)
        priority = 1 if sol_code == 3 else 0

        candidate = SelectedSolution(
            solution_id=sol_id,
            raw_html=raw_content,
            markdown=markdown,
            status_code=sol_code,
            status_label=sol_label,
            created_at=created_at,
            updated_at=updated_at,
            registered_by=_extract_user_ref(item.get("user")),
        )
        valid_candidates.append(((priority, effective_ts, sol_id, index), candidate))

    if valid_candidates:
        valid_candidates.sort(key=lambda pair: pair[0])
        return valid_candidates[-1][1], "valid_solution"

    if not saw_solution:
        return None, "no_solution"
    if saw_rejected and not saw_empty:
        return None, "rejected_solution"
    if saw_empty:
        return None, "empty_solution"
    return None, "invalid_solution"


# ---------------------------------------------------------------------------
# Sanitização de texto livre e links + verificação fail-closed
# ---------------------------------------------------------------------------

def _extract_personal_tokens(
    ticket: Mapping[str, Any],
    solution: SelectedSolution,
    timeline: Iterable[Any],
    known_identities: Iterable[str] = (),
) -> tuple[list[str], list[str]]:
    """Extrai identificadores pessoais do chamado para limpeza e verificação pós-sanitização.

    Retorna `(tokens_to_scrub, strict_check_tokens)`:
    - `tokens_to_scrub`: nomes completos, logins, display_names e partes de nomes de
      participantes do chamado (ordenados do mais longo para o mais curto).
    - `strict_check_tokens`: logins e nomes completos que NÃO podem permanecer após limpeza.
    """
    scrub: set[str] = set()
    strict: set[str] = set()

    def register_person(obj: Any) -> None:
        if not isinstance(obj, Mapping):
            return
        login = obj.get("name")
        if isinstance(login, str) and login.strip():
            folded = _normalize_fold(login.strip())
            if folded not in _NON_PERSONAL_LOGINS and len(folded) >= 3:
                scrub.add(login.strip())
                strict.add(login.strip())
        display = obj.get("display_name")
        if isinstance(display, str) and display.strip():
            folded = _normalize_fold(display.strip())
            if folded not in _NON_PERSONAL_LOGINS and len(folded) >= 3:
                scrub.add(display.strip())
                strict.add(display.strip())
        first = obj.get("firstname")
        real = obj.get("realname")
        first_clean = first.strip() if isinstance(first, str) and first.strip() else ""
        real_clean = real.strip() if isinstance(real, str) and real.strip() else ""
        if first_clean and real_clean:
            for full in (f"{first_clean} {real_clean}", f"{real_clean} {first_clean}"):
                scrub.add(full)
                strict.add(full)
        for part in (first_clean, real_clean):
            folded = _normalize_fold(part)
            if len(folded) >= 3 and folded not in _NON_PERSONAL_LOGINS and folded not in _COMMON_SHORT_WORDS:
                scrub.add(part)

    for member in team_members(ticket) or ():
        register_person(member)
    register_person(ticket.get("user_recipient"))
    if solution.registered_by:
        register_person(solution.registered_by)
    for entry in timeline:
        if isinstance(entry, Mapping) and entry.get("type") == "Solution":
            item = entry.get("item")
            if isinstance(item, Mapping):
                for key in ("user", "user_editor", "approver"):
                    register_person(item.get(key))

    for identity in known_identities:
        if isinstance(identity, str) and identity.strip():
            folded = _normalize_fold(identity.strip())
            if len(folded) >= 3 and folded not in _NON_PERSONAL_LOGINS and folded not in _COMMON_SHORT_WORDS:
                scrub.add(identity.strip())
                if " " in identity.strip() or "." in identity.strip():
                    strict.add(identity.strip())

    ordered_scrub = sorted(scrub, key=len, reverse=True)
    ordered_strict = sorted(strict, key=len, reverse=True)
    return ordered_scrub, ordered_strict


def _build_diacritic_insensitive_pattern(term: str) -> re.Pattern[str]:
    """Cria regex case/diacritic-insensitive com fronteiras de palavra."""
    char_map = {
        "a": "[aàáâãäå]",
        "c": "[cç]",
        "e": "[eèéêë]",
        "i": "[iìíîï]",
        "n": "[nñ]",
        "o": "[oòóôõö]",
        "u": "[uùúûü]",
    }
    folded = _normalize_fold(term)
    pieces = []
    for ch in folded:
        if ch.isspace():
            pieces.append(r"\s+")
        elif ch in char_map:
            pieces.append(char_map[ch])
        else:
            pieces.append(re.escape(ch))
    body = "".join(pieces)
    return re.compile(rf"(?i)(?<!\w){body}(?!\w)")


def _sanitize_markdown_link(match: re.Match[str]) -> str:
    label = match.group(1)
    url_raw = match.group(2).split(maxsplit=1)[0]
    lowered = url_raw.casefold()
    if lowered.startswith("mailto:") or _EMAIL_RE.search(url_raw):
        return EMAIL_PLACEHOLDER
    if lowered.startswith("file://") or _WIN_PATH_RE.search(url_raw) or _UNIX_PATH_RE.search(url_raw):
        return PATH_PLACEHOLDER
    if _SENSITIVE_URL_RE.search(url_raw):
        # Se o rótulo não for o próprio link/email, preserva-o apenas como texto (a limpeza de nomes roda depois).
        if not _BARE_URL_RE.search(label) and not _EMAIL_RE.search(label):
            return f"{label} ({LINK_PLACEHOLDER})"
        return LINK_PLACEHOLDER
    return match.group(0)


def _sanitize_bare_url(match: re.Match[str]) -> str:
    url = match.group(0)
    lowered = url.casefold()
    if lowered.startswith("mailto:") or _EMAIL_RE.search(url):
        return EMAIL_PLACEHOLDER
    if lowered.startswith("file://"):
        return PATH_PLACEHOLDER
    if _SENSITIVE_URL_RE.search(url):
        return LINK_PLACEHOLDER
    return url


def sanitize_technical_text(text: str, *, personal_tokens: Sequence[str] = ()) -> str:
    """Remove identificações pessoais de texto livre e links, preservando dados técnicos."""
    cleaned = _MD_LINK_RE.sub(_sanitize_markdown_link, text)
    cleaned = _BARE_URL_RE.sub(_sanitize_bare_url, cleaned)
    cleaned = _EMAIL_RE.sub(EMAIL_PLACEHOLDER, cleaned)
    cleaned = _WIN_PATH_RE.sub(PATH_PLACEHOLDER, cleaned)
    cleaned = _UNIX_PATH_RE.sub(PATH_PLACEHOLDER, cleaned)
    cleaned = _CPF_RE.sub(PII_PLACEHOLDER, cleaned)
    cleaned = _PHONE_RE.sub(PII_PLACEHOLDER, cleaned)

    for token in personal_tokens:
        pattern = _build_diacritic_insensitive_pattern(token)
        cleaned = pattern.sub(PERSON_PLACEHOLDER, cleaned)

    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _text_without_placeholders(text: str) -> str:
    stripped = text
    for placeholder in _PLACEHOLDERS:
        stripped = stripped.replace(placeholder, " ")
    return stripped


def verify_sanitization(
    title: str,
    problem: str,
    solution: str,
    *,
    strict_tokens: Sequence[str] = (),
) -> tuple[bool, str]:
    """Conferência independente pós-sanitização (fail-closed)."""
    for field_name, value in (("title", title), ("problem", problem), ("solution", solution)):
        if not isinstance(value, str) or not value.strip():
            return False, f"empty_{field_name}_after_sanitization"
        if _DATA_URI_RE.search(value) or _SCRIPT_TAG_RE.search(value):
            return False, "unsafe_embedded_content"
        if re.search(r"(?i)\b(?:senha|password|passwd|token|api[_-]?key|secret)\s*[:=]\s*\S|\bbearer\s+[\w.-]+", value):
            return False, "residual_credential"
        if _EMAIL_RE.search(value):
            return False, "residual_email"
        if _WIN_PATH_RE.search(value) or _UNIX_PATH_RE.search(value):
            return False, "residual_personal_path"
        if _CPF_RE.search(value) or _PHONE_RE.search(value):
            return False, "residual_personal_data"
        for match in _MD_LINK_RE.finditer(value):
            url = match.group(2).split(maxsplit=1)[0]
            if _SENSITIVE_URL_RE.search(url):
                return False, "residual_sensitive_link"
        for match in _BARE_URL_RE.finditer(value):
            if _SENSITIVE_URL_RE.search(match.group(0)):
                return False, "residual_sensitive_link"
        for token in strict_tokens:
            if _build_diacritic_insensitive_pattern(token).search(value):
                return False, "residual_personal_identity"

        # Garante que sobrou conteúdo técnico real além dos placeholders.
        remaining = _text_without_placeholders(value)
        if not _has_alphanumeric_content(remaining):
            return False, f"empty_{field_name}_after_sanitization"

    return True, "verified"


# ---------------------------------------------------------------------------
# Preparação unitária, chunking ING-01 e coleta em lote
# ---------------------------------------------------------------------------

def prepare_case(
    ticket: Mapping[str, Any],
    timeline: Iterable[Any],
    *,
    known_identities: Iterable[str] = (),
    verifier: Callable[..., tuple[bool, str]] | None = None,
) -> CaseDecision:
    """Valida elegibilidade, seleciona `Solution` e sanitiza um chamado (sem mutar entrada)."""
    ticket_id = ticket.get("id") if isinstance(ticket, Mapping) and type(ticket.get("id")) is int else None
    is_cand, cand_reason = is_ticket_candidate(ticket)
    if not is_cand:
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason=cand_reason)

    solution, sol_reason = select_valid_solution(timeline)
    if solution is None:
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason=sol_reason)

    raw_title = ticket["name"] if "name" in ticket else ticket["title"]
    raw_problem = ticket["content"]
    if _DATA_URI_RE.search(raw_problem) or _DATA_URI_RE.search(solution.raw_html):
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason="unsafe_embedded_content")
    if _SCRIPT_TAG_RE.search(raw_title) or _SCRIPT_TAG_RE.search(raw_problem) or _SCRIPT_TAG_RE.search(solution.raw_html):
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason="unsafe_embedded_content")

    try:
        title_md = " ".join(html_to_markdown(raw_title).splitlines()).strip()
        problem_md = html_to_markdown(raw_problem)
    except Exception:
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason="html_conversion_failed")

    if not title_md or not _has_alphanumeric_content(title_md):
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason="empty_title")
    if not problem_md or not _has_alphanumeric_content(problem_md):
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason="empty_problem_content")

    personal_tokens, strict_tokens = _extract_personal_tokens(
        ticket, solution, timeline, known_identities=known_identities
    )

    clean_title = " ".join(
        sanitize_technical_text(title_md, personal_tokens=personal_tokens).splitlines()
    ).strip()
    clean_problem = sanitize_technical_text(problem_md, personal_tokens=personal_tokens)
    clean_solution = sanitize_technical_text(solution.markdown, personal_tokens=personal_tokens)

    check = verifier or verify_sanitization
    safe, verify_reason = check(
        clean_title, clean_problem, clean_solution, strict_tokens=strict_tokens
    )
    if not safe:
        return CaseDecision(ticket_id=ticket_id, eligible=False, reason=verify_reason)

    members = team_members(ticket) or []
    assigned = tuple(
        {"id": m["id"], "name": m.get("name")}
        for m in members
        if m["role"] == "assigned" and m["id"] > 0
    )
    raw_cat = ticket.get("category")
    category = (
        {"id": raw_cat["id"], "name": raw_cat.get("name")}
        if isinstance(raw_cat, Mapping) and type(raw_cat.get("id")) is int and raw_cat["id"] > 0
        else None
    )

    case = PreparedCase(
        id=ticket["id"],
        source_id=ticket["id"],
        source_reference=CASE_SOURCE_REFERENCE,
        title=clean_title,
        problem=clean_problem,
        solution=clean_solution,
        content_markdown=f"## Problema\n\n{clean_problem}\n\n## Solução\n\n{clean_solution}",
        solution_id=solution.solution_id,
        solution_status=solution.status_label,
        solution_created_at=solution.created_at,
        solution_updated_at=solution.updated_at,
        ticket_date=ticket.get("date") if isinstance(ticket.get("date"), str) else None,
        ticket_date_solve=ticket.get("date_solve") if isinstance(ticket.get("date_solve"), str) else None,
        ticket_date_close=ticket.get("date_close") if isinstance(ticket.get("date_close"), str) else None,
        category=category,
        assigned_technicians=assigned,
        solution_registered_by=solution.registered_by,
        sanitization_version=SANITIZATION_VERSION,
    )
    return CaseDecision(ticket_id=ticket["id"], eligible=True, reason="eligible", case=case)


def prepare_case_chunks(
    case: PreparedCase,
    *,
    tokenizer: PreparationTokenizer,
    max_tokens: int = MINILM_MAX_TOKENS,
) -> PreparedCaseChunks:
    """Segmenta um `PreparedCase` usando o contrato oficial `ING-01` (`source_type='case'`)."""
    if not isinstance(case, PreparedCase):
        raise TypeError("case deve ser uma instância de PreparedCase.")
    chunks = prepare_source(
        case.to_preparation_source(),
        source_type="case",
        tokenizer=tokenizer,
        max_tokens=max_tokens,
    )
    return PreparedCaseChunks(case=case, chunks=tuple(chunks))


def _read_complete_collection(result: Any, endpoint: str) -> GLPICollection:
    if not isinstance(result, GLPICollection) or result.complete is not True or result.total != len(result):
        raise GLPIProtocolError(f"Coleção incompleta ou inválida ao consultar {endpoint}.")
    return result


def validate_case_timeline(timeline):
    for entry in timeline:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("type"), str):
            raise GLPIProtocolError("Entrada da Timeline inválida.")
        if entry["type"] == "Solution":
            item = entry.get("item")
            if (not isinstance(item, Mapping) or type(item.get("id")) is not int
                    or item["id"] <= 0 or not isinstance(item.get("content"), str)
                    or _parse_solution_status(item.get("status"))[1] == "unknown"):
                raise GLPIProtocolError("Solution incompleta.")


def collect_eligible_cases(
    glpi: Any,
    *,
    known_identities: Iterable[str] = (),
    strict: bool = False,
) -> CaseCollectionResult:
    """Coleta chamados do GLPI, lê Timeline apenas de candidatos 5/6 e prepara casos elegíveis."""
    tickets = _read_complete_collection(
        glpi.search_all(CASE_SOURCE_REFERENCE), CASE_SOURCE_REFERENCE
    )

    read_timeline = getattr(glpi, "get_timeline", None)
    cases: list[PreparedCase] = []
    retained: list[tuple[int | None, str]] = []
    candidates_checked = 0
    seen_ids: set[int] = set()

    for ticket in tickets:
        ticket_id = ticket.get("id") if isinstance(ticket, Mapping) and type(ticket.get("id")) is int else None
        is_cand, reason = is_ticket_candidate(ticket)
        if strict:
            if ticket_id is None or ticket_id <= 0 or ticket_id in seen_ids:
                raise GLPIProtocolError("Identidade de chamado inconclusiva.")
            seen_ids.add(ticket_id)
            if not is_cand and reason != "ineligible_status" and flag(ticket.get("is_deleted")) is not True:
                raise GLPIProtocolError("Elegibilidade de chamado inconclusiva.")
        if not is_cand:
            retained.append((ticket_id, reason))
            continue
        if not strict and ticket["id"] in seen_ids:
            raise GLPIProtocolError(f"Chamado duplicado na coleta de casos: {ticket['id']}.")
        seen_ids.add(ticket["id"])
        candidates_checked += 1

        endpoint = f"{CASE_SOURCE_REFERENCE}/{ticket['id']}/Timeline"
        raw_timeline = (
            read_timeline(ticket["id"])
            if callable(read_timeline)
            else glpi.search_all(endpoint)
        )
        timeline = _read_complete_collection(raw_timeline, endpoint)

        if strict:
            validate_case_timeline(timeline)
        decision = prepare_case(ticket, timeline, known_identities=known_identities)
        if decision.eligible and decision.case is not None:
            cases.append(decision.case)
        else:
            if strict and decision.reason not in {"no_solution", "empty_solution", "rejected_solution"}:
                raise GLPIProtocolError("Validação de caso inconclusiva.")
            retained.append((decision.ticket_id, decision.reason))

    cases.sort(key=lambda item: item.source_id)
    return CaseCollectionResult(
        cases=tuple(cases),
        retained=tuple(retained),
        candidates_checked=candidates_checked,
        tickets_scanned=len(tickets),
        is_complete=True,
    )
