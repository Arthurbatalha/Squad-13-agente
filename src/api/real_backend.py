"""RAG-01: backend real (React → FastAPI → agente → índice → Gemini).

A identidade vem do vínculo durável thread/personagem/token emitido pelo
servidor. O token é entregue apenas em cookie HttpOnly; o ``thread_id``
sozinho não autoriza leitura, mensagem ou troca. O histórico canônico fica no
checkpoint do agente; a recuperação usa a geração publicada da RAG-03 e a
política/validação da RAG-05.

Abertura e acompanhamento público exigem prévia e decisão explícita.
"""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import hmac
import logging
import os
from pathlib import Path
from threading import RLock
from typing import Any, Callable
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.actions.pending import PendingActionStore, ActionError
from src.actions.confirmation import Confirmation, checkpoint_lock
from src.actions.execution import PREPARERS, draft_from_payload, execute_once, recorded
from src.actions.preparation import NeedsClarification, PreparationUnavailable
from src.session_store import get_action_record, latest_execution
from src.api.backend import ChatBackendError
from src.api.schemas import (
    ChatReply,
    ClarificationReply,
    DecisionRequest,
    PreviewReply,
    WriteResultReply,
    SessionInfo,
    Source,
    StaffCharacter,
    TextReply,
)
from src.authorization.policies import AccessDenied, Principal
from src.authorization.service import AuthorizationService
from src.config import load_settings
from src.glpi_integration.auth import GLPIAuthenticationError
from src.query.service import QueryService
from src.query.contracts import QueryAmbiguousError, QueryContractError
from src.model.gemini_adapter import (
    ModelAdapterError,
    ModelNotConfigured,
    ModelRateLimited,
    ModelTimeout,
    ModelUnavailable,
    PromptBudgetExceeded,
)
from src.rag.case_answers import case_answer, failure, target_ids
from src.rag.case_retrieval import build_case_retrieval
from src.rag.corpus import CorpusUnavailable
from src.rag.embeddings import (
    EmbeddingService,
    EmbeddingUnavailable,
    IncompatibleConfig,
)
from src.rag.evidence_policy import (
    INCOMPLETE_NOTE,
    KIND_ANSWERED,
    KIND_CLARIFICATION,
    PolicyOutcome,
    detect_ambiguity,
    effective_question,
    outcome_without_answer,
    respond,
)
from src.rag.local_index import IndexCorrupt
from src.rag.retrieval import RetrievalConfig, build_published_retrieval
from src.session_store import (
    create_ui_session,
    get_ui_session_by_token_hash,
    switch_ui_session,
)
from src.sessions import (
    DirectoryUnavailable,
    InvalidCharacter,
    SessionService,
    SessionUnavailable,
)

logger = logging.getLogger(__name__)

SESSION_COOKIE = "rag01_session"

# As consultas estruturadas usam os contratos query_detail/list/statistics.
DISABLED_TOOLS = frozenset({
    "get_ticket",
    "list_tickets",
    "ticket_statistics",
    "ranking_global",
})

# Falhas esperadas da recuperação: a política RAG-05 transforma em
# `index_unavailable`; nunca em "não encontrei".
_INDEX_ERRORS = (
    EmbeddingUnavailable,
    CorpusUnavailable,
    IndexCorrupt,
    IncompatibleConfig,
    OSError,
    ValueError,
    KeyError,
    TypeError,
)


def _token_hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _display_name(login: str) -> str:
    parts = [part for part in login.replace("_", ".").split(".") if part]
    return " ".join(part[:1].upper() + part[1:] for part in parts) or login


def _model_error(exc: BaseException) -> ChatBackendError:
    """Converte falhas do provedor em erro estável e sanitizado."""
    if isinstance(exc, ModelNotConfigured):
        return ChatBackendError(
            "model_not_configured",
            "O modelo de linguagem não está configurado no servidor.",
            status_code=503,
            retryable=False,
        )
    if isinstance(exc, ModelTimeout):
        return ChatBackendError(
            "model_timeout",
            "O modelo de linguagem excedeu o tempo limite. Tente novamente.",
            status_code=503,
            retryable=True,
        )
    if isinstance(exc, ModelRateLimited):
        return ChatBackendError(
            "model_rate_limited",
            "O limite ou a cota do modelo foi atingido. Tente novamente mais tarde.",
            status_code=503,
            retryable=True,
        )
    if isinstance(exc, PromptBudgetExceeded):
        return ChatBackendError(
            "prompt_budget_exceeded",
            "O contexto da pergunta excede o limite configurado.",
            status_code=503,
            retryable=False,
        )
    return ChatBackendError(
        "model_unavailable",
        "O modelo de linguagem está indisponível no momento.",
        status_code=503,
        retryable=True,
    )


class _ResilientGLPIClient:
    """Conecta sob demanda ao GLPI e renova sessão em leituras após reset de tokens.

    - Se o Uvicorn subir antes do container GLPI, conecta na primeira operação real.
    - Se o laboratório for reiniciado/recriado e até o refresh_token expirar
      (`GLPIAuthenticationError`), recria o cliente OAuth2 uma vez APENAS para
      leituras (`GET`). Operações de escrita nunca são repetidas automaticamente.
    """

    def __init__(self, client_factory: Callable[[], Any], initial_client: Any = None):
        self._factory = client_factory
        self._client = initial_client
        self._lock = RLock()

    def _get_or_connect(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._factory()
            return self._client

    def _reconnect_if_same(self, failed_client: Any) -> Any:
        with self._lock:
            if self._client is failed_client or self._client is None:
                self._client = self._factory()
            return self._client

    def _invalidate_if_same(self, failed_client: Any) -> None:
        with self._lock:
            if self._client is failed_client:
                self._client = None

    def _read_call(self, method_name: str, *args, **kwargs):
        client = self._get_or_connect()
        try:
            return getattr(client, method_name)(*args, **kwargs)
        except GLPIAuthenticationError:
            fresh = self._reconnect_if_same(client)
            return getattr(fresh, method_name)(*args, **kwargs)

    def _write_call(self, method_name: str, *args, **kwargs):
        client = self._get_or_connect()
        try:
            return getattr(client, method_name)(*args, **kwargs)
        except GLPIAuthenticationError:
            self._invalidate_if_same(client)
            raise

    def search_all(self, *args, **kwargs):
        return self._read_call("search_all", *args, **kwargs)

    def get_by_id(self, *args, **kwargs):
        return self._read_call("get_by_id", *args, **kwargs)

    def get_timeline(self, *args, **kwargs):
        return self._read_call("get_timeline", *args, **kwargs)

    def get_team_members(self, *args, **kwargs):
        return self._read_call("get_team_members", *args, **kwargs)

    def open_ticket(self, *args, **kwargs):
        return self._write_call("open_ticket", *args, **kwargs)

    def add_follow_up(self, *args, **kwargs):
        return self._write_call("add_follow_up", *args, **kwargs)

    def add_ticket(self, *args, **kwargs):
        return self._write_call("add_ticket", *args, **kwargs)

    def assign_member(self, *args, **kwargs):
        return self._write_call("assign_member", *args, **kwargs)


class RealChatBackend:
    """Contrato da UI-01 sobre os componentes da Alternativa C."""

    adapter = "real"

    def __init__(
        self,
        *,
        graph,
        state_file: str | Path,
        session_service: SessionService | None = None,
        session_service_factory: Callable[[], SessionService] | None = None,
        encoder: EmbeddingService | None = None,
        authorization: AuthorizationService | None = None,
        retriever=None,
        case_retriever=None,
        retrieval_config: RetrievalConfig | None = None,
        response_mode: str = "gemini",
    ):
        if response_mode == "auto":
            response_mode = "gemini" if os.getenv("GEMINI_API_KEY", "").strip() else "excerpts"
        if response_mode not in {"gemini", "excerpts"}:
            raise ValueError("CHAT_RESPONSE_MODE deve ser auto, gemini ou excerpts.")
        self.response_mode = response_mode
        self.graph = graph
        self.state_file = Path(state_file)
        self.session_service = session_service
        self.session_service_factory = session_service_factory
        self.encoder = encoder
        self.authorization = authorization
        self.case_retriever = case_retriever
        self.retriever = retriever
        self.retrieval_config = retrieval_config or RetrievalConfig()
        self._started = False
        self._startup_error: str | None = None
        self._startup_lock = RLock()
        self._locks: dict[str, RLock] = {}
        self._locks_lock = RLock()

    # ----- ciclo de vida -------------------------------------------------
    @property
    def available(self) -> bool:
        return self._startup_error is None

    def startup(self) -> None:
        """Monta os serviços compartilhados uma vez por processo."""
        if self._started:
            return
        with self._startup_lock:
            if self._started:
                return
            try:
                if self.session_service is None:
                    factory = self.session_service_factory
                    if factory is None:
                        from src.main import build_session_service

                        factory = build_session_service
                    self.session_service = factory()
                if self.encoder is None:
                    self.encoder = EmbeddingService(local_files_only=True)
                if self.authorization is None:
                    glpi_client = None
                    if (
                        self.session_service_factory is None
                        and os.getenv("CHAT_CHARACTER_SOURCE", "glpi").strip().lower() == "glpi"
                    ):
                        from scripts.coletar_dados import create_client

                        initial_client = None
                        try:
                            initial_client = create_client()
                        except Exception as exc:
                            logger.warning(
                                "Cliente GLPI indisponível no startup (%s); conexão ocorrerá sob demanda.",
                                type(exc).__name__,
                            )
                        glpi_client = _ResilientGLPIClient(
                            create_client, initial_client=initial_client
                        )
                    self.authorization = AuthorizationService(
                        glpi_client, disabled_tools=DISABLED_TOOLS
                    )
                if self.retriever is None:
                    self.retriever = build_published_retrieval(
                        self.authorization,
                        encoder=self.encoder,
                        config=self.retrieval_config, collections=("article",),
                    )
                if self.case_retriever is None:
                    self.case_retriever = build_case_retrieval(self.authorization, encoder=self.encoder, config=self.retrieval_config)
                self._started = True
                self._startup_error = None
            except Exception as exc:
                # Nunca expor caminho, URL, token ou mensagem do provedor.
                self._startup_error = type(exc).__name__
                logger.warning(
                    "Backend real indisponível no startup (%s).",
                    self._startup_error,
                )

    def close(self) -> None:
        """O checkpointer/conexão SQLite pertencem ao lifespan da API."""
        return None

    def _require_ready(self) -> None:
        if not self._started:
            self.startup()
        if self._startup_error is not None:
            raise ChatBackendError(
                "backend_unavailable",
                "O backend real não pôde ser inicializado.",
                status_code=503,
                retryable=True,
            )

    def _lock_for(self, thread_id: str) -> RLock:
        with self._locks_lock:
            return self._locks.setdefault(thread_id, RLock())

    def _forget_lock(self, thread_id: str) -> None:
        with self._locks_lock:
            self._locks.pop(thread_id, None)

    # ----- personagens e sessão -----------------------------------------
    def _characters(self, role: str = "staff") -> dict[int, StaffCharacter]:
        try:
            options = self.session_service.character_options(role)
        except DirectoryUnavailable:
            raise ChatBackendError(
                "directory_unavailable",
                "O diretório de personagens do laboratório está indisponível.",
                status_code=503,
                retryable=True,
            ) from None
        return {
            user_id: StaffCharacter(id=user_id, name=_display_name(login))
            for user_id, login in options.items()
        }

    def list_characters(self, role: str = "staff") -> list[StaffCharacter]:
        self._require_ready()
        return sorted(self._characters(role).values(), key=lambda item: item.id)

    def _character(self, character_id: int, role: str = "staff") -> StaffCharacter:
        character = self._characters(role).get(character_id)
        if character is None:
            raise ChatBackendError(
                "character_not_found",
                "Personagem desconhecido.",
                status_code=404,
            )
        return character

    def _info(self, record: dict) -> SessionInfo:
        executing = latest_execution(record["thread_id"], self.state_file)
        return SessionInfo(
            thread_id=record["thread_id"],
            role=record.get("role", "staff"),
            character=StaffCharacter(
                id=record["character_id"],
                name=record["character_name"] or f"Técnico {record['character_id']}",
            ),
            adapter=self.adapter,
            response_mode=self.response_mode,
            pending_action=record.get("pending_action"),
            last_write_result=recorded(executing) if executing else record.get("last_write_result"),
        )

    def _authorized(self, thread_id: str, session_token: str | None) -> dict:
        self._require_ready()
        if not isinstance(session_token, str) or not session_token:
            raise ChatBackendError(
                "session_not_found", "Sessão não encontrada.", status_code=404
            )
        record = get_ui_session_by_token_hash(
            _token_hash(session_token), db_path=self.state_file
        )
        if (
            record is None
            or not hmac.compare_digest(str(record["thread_id"]), str(thread_id))
            or record.get("role") not in {"client", "staff"}
        ):
            raise ChatBackendError(
                "session_not_found", "Sessão não encontrada.", status_code=404
            )
        try:
            self.session_service.restore(
                session_token,
                record["thread_id"],
                staff_user_id=record["character_id"],
                role=record.get("role", "staff"),
            )
        except (SessionUnavailable, InvalidCharacter):
            raise ChatBackendError(
                "session_not_found", "Sessão não encontrada.", status_code=404
            ) from None
        return record

    def create_session_credential(
        self, character_id: int, role: str = "staff"
    ) -> tuple[SessionInfo, str]:
        self._require_ready()
        character = self._character(character_id, role)
        try:
            token, view = self.session_service.start(staff_user_id=character.id, role=role)
        except InvalidCharacter:
            raise ChatBackendError(
                "character_not_found", "Personagem desconhecido.", status_code=404
            ) from None
        except DirectoryUnavailable:
            raise ChatBackendError(
                "directory_unavailable",
                "O diretório de personagens do laboratório está indisponível.",
                status_code=503,
                retryable=True,
            ) from None
        create_ui_session(
            view["thread_id"],
            character.id,
            character.name,
            _token_hash(token),
            db_path=self.state_file,
            role=role,
        )
        info = SessionInfo(
            thread_id=view["thread_id"],
            role=role,
            character=character,
            adapter=self.adapter,
            response_mode=self.response_mode,
        )
        return info, token

    def create_session(self, character_id: int, role: str = "staff") -> SessionInfo:
        return self.create_session_credential(character_id, role)[0]

    def get_session(
        self, thread_id: str, *, session_token: str | None = None
    ) -> SessionInfo:
        with self._lock_for(thread_id):
            return self._info(self._authorized(thread_id, session_token))

    def switch_session_credential(
        self, thread_id: str, character_id: int, *, role: str = "staff",
        session_token: str | None = None
    ) -> tuple[SessionInfo, str]:
        with self._lock_for(thread_id):
            self._authorized(thread_id, session_token)
            character = self._character(character_id, role)
            try:
                new_token, view = self.session_service.switch(
                    session_token,
                    thread_id,
                    staff_user_id=character.id,
                    role=role,
                )
            except InvalidCharacter:
                raise ChatBackendError(
                    "character_not_found", "Personagem desconhecido.", status_code=404
                ) from None
            except DirectoryUnavailable:
                raise ChatBackendError(
                    "directory_unavailable",
                    "O diretório de personagens do laboratório está indisponível.",
                    status_code=503,
                    retryable=True,
                ) from None
            except SessionUnavailable:
                raise ChatBackendError(
                    "session_not_found", "Sessão não encontrada.", status_code=404
                ) from None
            switch_ui_session(
                thread_id,
                view["thread_id"],
                character.id,
                character.name,
                _token_hash(new_token),
                db_path=self.state_file,
                role=role,
            )
            # A conversa anterior deixa de existir também no checkpoint. A
            # troca espera qualquer resposta em andamento desta thread.
            self.graph.discard_thread(thread_id)
            self._forget_lock(thread_id)
            info = SessionInfo(
                thread_id=view["thread_id"],
                role=role,
                character=character,
                adapter=self.adapter,
                response_mode=self.response_mode,
            )
            return info, new_token

    def switch_session(
        self, thread_id: str, character_id: int, *, role: str = "staff",
        session_token: str | None = None
    ) -> SessionInfo:
        return self.switch_session_credential(
            thread_id, character_id, role=role, session_token=session_token
        )[0]

    # ----- consultas estruturadas CON-01/02 ------------------------------
    def _structured_service(self):
        """Cria o serviço de leitura com a autorização da sessão atual."""
        if self.authorization is None:
            raise RuntimeError("Serviço de autorização indisponível.")
        return QueryService(self.authorization)

    @staticmethod
    def _structured_call(service, principal, operation, arguments):
        methods = {
            "query_detail": service.detail,
            "query_list": service.list,
            "query_statistics": service.statistics,
        }
        method = methods.get(operation)
        if method is None:
            raise QueryContractError("Operação estruturada não permitida.")
        return method(principal, arguments)

    @staticmethod
    def _format_local_timestamp(raw: str | None) -> str:
        """Apresenta instantes ISO no fuso configurado em APP_TIMEZONE (CON-05)."""
        if not isinstance(raw, str) or not raw:
            return "data não informada"
        try:
            instant = datetime.fromisoformat(raw)
            if instant.utcoffset() is None:
                return raw
            tz = load_settings().timezone
            return instant.astimezone(tz).isoformat(timespec="seconds")
        except Exception:
            return raw

    @classmethod
    def _render_structured(cls, result):
        """Renderiza dados retornados pelo GLPI sem criar fatos adicionais."""
        status = result.get("status")
        data = result.get("data")
        operation = result.get("operation", "consulta")
        scope = result.get("scope", "authorized")
        period = result.get("period")
        period_note = ""
        if isinstance(period, dict):
            start_local = cls._format_local_timestamp(period.get("start_inclusive"))
            end_local = cls._format_local_timestamp(period.get("end_exclusive"))
            tz_name = period.get("timezone") or load_settings().app_timezone
            period_note = f" | período ({tz_name}, evento {period.get('event')}): {start_local} até {end_local}"
        if status == "query_failed":
            return "A API GLPI não concluiu a consulta. Nenhum resultado foi inferido."
        if status == "access_denied":
            return "O chamado não está disponível no escopo autorizado desta sessão."
        if status == "empty":
            return (
                "A consulta ao GLPI foi concluída e não encontrou registros no escopo "
                f"({scope}) e filtros informados{period_note}."
            )
        if status != "success":
            return "A consulta GLPI retornou um estado não reconhecido; resultado não apresentado como válido."
        return f"Resultado da consulta ({operation}), escopo {scope}{period_note}:\n{data!r}"

    # ----- conversa ------------------------------------------------------
    def handle_message(
        self, thread_id: str, text: str, *, session_token: str | None = None
    ) -> ChatReply:
        with self._lock_for(thread_id):
            self._authorized(thread_id, session_token)
            try:
                principal = Principal.from_session(
                    self.session_service, session_token, thread_id
                )
            except (AccessDenied, SessionUnavailable):
                raise ChatBackendError(
                    "session_not_found", "Sessão não encontrada.", status_code=404
                ) from None

            # Entrada explícita de preparação. Uma mensagem nunca confirma a versão.
            prefix, _, body = text.partition(":")
            operations = {"abrir chamado": "open_ticket", "adicionar acompanhamento": "add_public_followup"}
            operation = operations.get(prefix.strip().casefold())
            store = PendingActionStore(self.state_file)
            try:
                if operation:
                    self.authorization.authorize_tool(principal, operation)
                    try:
                        draft = json.loads(body)
                    except ValueError:
                        return ClarificationReply(question="Informe os campos do rascunho em JSON após os dois-pontos.")
                    prepared = PREPARERS[operation](self.authorization._glpi, principal, draft)
                    if isinstance(prepared, NeedsClarification):
                        return ClarificationReply(question=prepared.question, options=list(prepared.options))
                    pending = store.create(thread_id, principal.user_id, prepared)
                else:
                    pending = store.current(thread_id, principal.user_id)
                if pending:
                    flow = self._confirmation(thread_id, pending.action_id, pending.version, session_token)
                    with checkpoint_lock(self.state_file, thread_id):
                        if store.current(thread_id, principal.user_id) != pending:
                            raise ActionError("stale_action_version", "A prévia mudou.")
                        return PreviewReply(action=flow.show(pending))
            except (ActionError, PreparationUnavailable, AccessDenied, ValueError) as exc:
                raise self._decision_error(exc) from None

            history = self.graph.history(thread_id)
            generation: dict[str, Any] = {}

            def retrieve(question: str):
                try:
                    return self.retriever.retrieve(question, principal)
                except PermissionError:
                    raise
                except _INDEX_ERRORS as exc:
                    logger.warning(
                        "Índice indisponível durante a consulta (%s).",
                        type(exc).__name__,
                    )
                    return {
                        "status": "index_unavailable",
                        "reason": "index_unavailable",
                        "chunks": [],
                        "incomplete": True,
                    }

            def generate(question: str, chunks: list):
                result = self.graph.generate(
                    question, chunks, thread_id=thread_id
                )
                generation["result"] = result.result
                generation["assistant_message_id"] = result.assistant_message_id
                return result.result

            def retrieve_excerpts():
                """Entrega apenas os trechos publicados; não sintetiza resposta factual."""
                ambiguity = detect_ambiguity(text, history)
                if ambiguity is not None:
                    return ambiguity
                question = effective_question(text, history)
                try:
                    result = retrieve(question)
                except PermissionError:
                    result = {
                        "status": "no_evidence",
                        "reason": "empty_authorized_scope",
                        "chunks": [],
                    }
                early = outcome_without_answer(question, result)
                if early is not None:
                    return early
                sources = [
                    Source(
                        source_type=chunk["source_type"],
                        source_id=str(chunk["source_id"]),
                        title=chunk["title"],
                        reference=chunk["source_reference"],
                        chunk_id=chunk["chunk_id"],
                        excerpt=chunk["content"],
                    )
                    for chunk in result["chunks"]
                ]
                message = (
                    "Encontrei estes trechos na base de conhecimento. "
                    "Confira as fontes abaixo; esta consulta ainda não gera uma resposta com IA."
                )
                if result.get("incomplete"):
                    message += INCOMPLETE_NOTE
                reply = TextReply(text=message, sources=sources, answer_status="answered")
                return PolicyOutcome(KIND_ANSWERED, reply, "published_excerpts", question)

            # Modo excerpts opera sem chamadas ao Gemini (RAG-01/05).
            if self.response_mode == "excerpts":
                outcome = retrieve_excerpts()
                logger.info("Resposta RAG-01 (excerpts): %s", outcome.to_log())
                if outcome.kind == KIND_CLARIFICATION:
                    self.graph.append_turn(
                        thread_id,
                        text,
                        outcome.reply.question,
                        assistant_metadata={"clarification": True},
                    )
                else:
                    metadata: dict[str, Any] = {"policy": outcome.kind}
                    if outcome.kind == KIND_ANSWERED:
                        metadata["sources"] = [
                            source.model_dump() for source in outcome.reply.sources
                        ]
                    self.graph.append_turn(
                        thread_id,
                        text,
                        outcome.reply.text,
                        assistant_metadata=metadata,
                    )
                return outcome.reply

            # CON-02: o modelo propõe as rotas; contratos e autorização validam
            # a execução. O front não envia um seletor de ferramenta.
            try:
                plan = self.graph.plan_tools(text, history)
            except (ModelAdapterError, PromptBudgetExceeded) as exc:
                logger.warning("Falha de planejamento (%s).", type(exc).__name__)
                raise _model_error(exc) from None
            except QueryContractError as exc:
                logger.info("Plano estruturado recusado (%s).", type(exc).__name__)
                reply = TextReply(
                    text="A consulta estruturada proposta não passou pela validação de contrato. "
                         "Reformule a pergunta indicando chamado, filtros ou período válidos.",
                    sources=[],
                    answer_status="no_evidence",
                )
                self.graph.append_turn(
                    thread_id,
                    text,
                    reply.text,
                    assistant_metadata={"routing": "contract_rejected"},
                )
                return reply

            if not plan.routes:
                reply = TextReply(
                    text="Não consegui identificar com segurança quais dados consultar. "
                         "Reformule a pergunta indicando o chamado, período ou assunto.",
                    sources=[],
                    answer_status="no_evidence",
                )
                self.graph.append_turn(
                    thread_id,
                    text,
                    reply.text,
                    assistant_metadata={"routing": "clarification"},
                )
                return reply

            # Cada ramo registra: (nome, texto, fontes, sucesso, answer_status)
            branch_results: list[tuple[str, str, list[Source], bool, str]] = []
            if "articles" in plan.routes:
                article_question = plan.article_query or text
                try:
                    article_outcome = respond(
                        article_question,
                        history=history,
                        retrieve=retrieve,
                        generate=generate,
                    )
                except (ModelAdapterError, PromptBudgetExceeded) as exc:
                    logger.warning("Falha de geração (%s).", type(exc).__name__)
                    if len(plan.routes) == 1:
                        raise _model_error(exc) from None
                    branch_results.append(("articles", "O Gemini ficou indisponível ao avaliar os artigos.",
                                           [], False, "no_evidence"))
                except PermissionError:
                    branch_results.append((
                        "articles",
                        "Não há evidência disponível no escopo autorizado.",
                        [],
                        False,
                        "no_evidence",
                    ))
                except _INDEX_ERRORS:
                    branch_results.append((
                        "articles",
                        "A base de artigos está indisponível nesta consulta.",
                        [],
                        False,
                        "index_unavailable",
                    ))
                else:
                    if article_outcome.kind == KIND_CLARIFICATION:
                        if len(plan.routes) == 1:
                            self.graph.append_turn(
                                thread_id,
                                text,
                                article_outcome.reply.question,
                                assistant_metadata={"clarification": True},
                            )
                            return article_outcome.reply
                        branch_results.append(("articles", article_outcome.reply.question, [], False, "no_evidence"))
                    else:
                        branch_results.append((
                            "articles",
                            article_outcome.reply.text,
                            article_outcome.reply.sources,
                            article_outcome.kind == KIND_ANSWERED,
                            article_outcome.reply.answer_status,
                        ))

            if "cases" in plan.routes:
                query = plan.case_query or effective_question(text, history)
                ids = target_ids(query)
                if plan.routes == ("cases",):
                    ids |= target_ids(text)
                ambiguity = detect_ambiguity(query, history) if not ids else None
                if len(ids) > 1 or ambiguity:
                    clarify = (ambiguity.reply if ambiguity else
                               ClarificationReply(question="Qual chamado devo usar como referência?"))
                    if plan.routes == ("cases",):
                        self.graph.append_turn(thread_id, text, clarify.question,
                                               assistant_metadata={"clarification": True})
                        return clarify
                    case_reply = failure(clarify.question)
                else:
                    try:
                        result = self.case_retriever.search(principal, description=query, ticket_id=next(iter(ids), None))
                        case_reply = case_answer(text, result, self.graph.invoke)
                    except AccessDenied:
                        case_reply = failure("A consulta de casos está restrita para esta sessão.")
                    except PromptBudgetExceeded:
                        case_reply = failure()
                    except ModelAdapterError as exc:
                        if len(plan.routes) == 1:
                            raise _model_error(exc) from None
                        case_reply = failure("O Gemini ficou indisponível ao avaliar as soluções.")
                    except _INDEX_ERRORS:
                        case_reply = failure("A consulta de casos ainda não está disponível.", "index_unavailable")
                branch_results.append(("cases", case_reply.text, case_reply.sources,
                                       case_reply.answer_status == "answered", case_reply.answer_status))

            if "structured" in plan.routes:
                try:
                    query_service = self._structured_service()
                    structured = self._structured_call(
                        query_service,
                        principal,
                        plan.structured_operation,
                        plan.structured_arguments,
                    )
                    rendered = self._render_structured(structured)
                    generated_local = self._format_local_timestamp(structured.get("generated_at"))
                    complete = structured.get("completeness", {}).get("complete", False)
                    ok = structured.get("status") in {"success", "empty"} and complete is True
                    structured_sources = []
                    if ok:
                        structured_sources.append(
                            Source(
                                source_type="structured",
                                source_id=str(structured.get("operation", "glpi-query")),
                                title="Consulta atual ao GLPI",
                                reference=(
                                    f"API GLPI v2 • escopo {structured.get('scope', 'não informado')} • "
                                    f"atualizado em {generated_local}"
                                ),
                                chunk_id=None,
                                excerpt=str(structured.get("data")),
                            )
                        )
                    branch_status = (
                        "answered"
                        if ok
                        else (
                            "index_unavailable"
                            if structured.get("status") == "query_failed"
                            else "no_evidence"
                        )
                    )
                    branch_results.append((
                        "structured",
                        rendered,
                        structured_sources,
                        ok,
                        branch_status,
                    ))
                except QueryAmbiguousError:
                    clarification_msg = (
                        "O filtro de categoria ou técnico informado corresponde a mais de uma "
                        "entidade no escopo autorizado. Especifique melhor o nome ou ID desejado."
                    )
                    if plan.routes == ("structured",):
                        clarification = ClarificationReply(question=clarification_msg)
                        self.graph.append_turn(
                            thread_id,
                            text,
                            clarification.question,
                            assistant_metadata={"clarification": True, "routing": ["structured"]},
                        )
                        return clarification
                    branch_results.append((
                        "structured",
                        clarification_msg,
                        [],
                        False,
                        "no_evidence",
                    ))
                except AccessDenied:
                    branch_results.append((
                        "structured",
                        "A consulta estruturada não está autorizada para esta sessão ou ferramenta.",
                        [],
                        False,
                        "no_evidence",
                    ))
                except (QueryContractError, ValueError, TypeError, KeyError) as exc:
                    logger.info("Plano estruturado recusado (%s).", type(exc).__name__)
                    branch_results.append((
                        "structured",
                        "A consulta estruturada foi recusada porque os argumentos propostos "
                        "não passaram pela validação.",
                        [],
                        False,
                        "no_evidence",
                    ))
                except Exception as exc:
                    logger.warning("Falha de consulta GLPI (%s).", type(exc).__name__)
                    branch_results.append((
                        "structured",
                        "A consulta estruturada ao GLPI ficou indisponível.",
                        [],
                        False,
                        "index_unavailable",
                    ))

            combined_text = "\n\n".join(result[1] for result in branch_results)
            combined_sources = [source for result in branch_results for source in result[2]]
            successes = sum(1 for result in branch_results if result[3])
            partial = bool(branch_results) and 0 < successes < len(branch_results)
            if partial:
                combined_text += (
                    "\n\nAviso: uma das fontes solicitadas ficou indisponível ou "
                    "não retornou evidência suficiente; o resultado não foi preenchido."
                )
            if successes > 0:
                status = "answered"
            elif len(branch_results) == 1:
                status = branch_results[0][4]
            elif any(result[4] == "index_unavailable" for result in branch_results):
                status = "index_unavailable"
            else:
                status = "no_evidence"
            reply = TextReply(
                text=combined_text or "Não foi possível consultar as fontes solicitadas.",
                sources=combined_sources,
                answer_status=status,
            )
            metadata = {
                "routing": list(plan.routes),
                "partial": partial,
                "sources": [source.model_dump() for source in combined_sources],
            }
            if "assistant_message_id" in generation:
                self.graph.replace_assistant(
                    thread_id,
                    generation["assistant_message_id"],
                    reply.text,
                    metadata=metadata,
                )
            else:
                self.graph.append_turn(
                    thread_id,
                    text,
                    reply.text,
                    assistant_metadata=metadata,
                )
            return reply

    @staticmethod
    def _decision_error(exc):
        if isinstance(exc, ActionError):
            return ChatBackendError(exc.code, exc.message, status_code=409)
        if isinstance(exc, PreparationUnavailable):
            return ChatBackendError("upstream_unavailable", "Não foi possível revalidar no GLPI.", status_code=503)
        if isinstance(exc, AccessDenied):
            return ChatBackendError("write_disabled", "Escrita não autorizada.", status_code=403)
        return ChatBackendError("invalid_request", "Rascunho inválido.", status_code=422)

    def _owned_record(self, thread, principal, aid, version):
        record = get_action_record(aid, self.state_file)
        if not record or (record["thread_id"], record["staff_user_id"]) != (thread, principal.user_id):
            raise ActionError("no_pending_action", "Não há ação pendente.")
        if record["version"] != version:
            raise ActionError("stale_action_version", "A versão mudou. Confira a nova prévia.")
        return record

    def _confirmation(self, thread, aid, version, token):
        def apply(preview, request):
            self._authorized(thread, token)
            principal = Principal.from_session(self.session_service, token, thread)
            if (request.action_id, request.version) != (aid, version):
                raise ActionError("stale_action_version", "Confirme a prévia atual.")
            record = self._owned_record(thread, principal, aid, version)
            if record["status"] not in {"pending", "confirmed"}:
                return recorded(record)
            store = PendingActionStore(self.state_file)
            args = thread, principal.user_id, aid, version
            if request.decision == "no":
                return store.cancel(*args)
            operation, payload = record["operation"], record["payload"]
            self.authorization.authorize_tool(principal, operation)
            if (operation not in PREPARERS or operation != preview.operation
                    or principal.user_id != preview.staff_user_id or payload != preview.payload.model_dump()
                    or (operation == "add_public_followup" and record["target"] != str(payload["ticket_id"]))):
                raise ActionError("invalid_request", "A ação diverge da prévia.")
            draft = draft_from_payload(operation, payload)
            if request.decision == "edit":
                field = "text" if operation == "add_public_followup" else "description"
                if request.text.lstrip().startswith("{"):
                    changes = json.loads(request.text)
                    if not isinstance(changes, dict):
                        raise ValueError("Edição inválida.")
                    draft.update(changes)
                else:
                    draft[field] = request.text
            prepared = PREPARERS[operation](self.authorization._glpi, principal, draft)
            if isinstance(prepared, NeedsClarification):
                return ClarificationReply(question=prepared.question, options=list(prepared.options))
            if request.decision == "edit" or prepared.payload.model_dump() != payload:
                return PreviewReply(action=store.revise(*args, prepared))
            self._character(principal.user_id, principal.role)
            record = store.confirm(*args, keep_preview=True)
            return execute_once(record, thread, principal, _token_hash(token),
                                self.authorization._glpi, self.state_file)

        return Confirmation(self.graph.checkpointer, thread, aid, version, apply)

    def handle_decision(self, thread_id: str, request: DecisionRequest, *, session_token=None) -> ChatReply:
        with self._lock_for(thread_id):
            self._authorized(thread_id, session_token)
            principal = Principal.from_session(self.session_service, session_token, thread_id)
            try:
                record = self._owned_record(thread_id, principal, request.action_id, request.version)
                if record["status"] not in {"pending", "confirmed"}:
                    return recorded(record)
                with checkpoint_lock(self.state_file, thread_id):
                    self._authorized(thread_id, session_token)
                    return self._resume_decision(thread_id, principal, request, session_token)
            except (ActionError, PreparationUnavailable, AccessDenied, ValueError) as exc:
                raise self._decision_error(exc) from None

    def _resume_decision(self, thread_id, principal, request, session_token):
        record = self._owned_record(thread_id, principal, request.action_id, request.version)
        if record["status"] not in {"pending", "confirmed"}:
            return recorded(record)
        flow = self._confirmation(thread_id, request.action_id, request.version, session_token)
        pending = PendingActionStore(self.state_file).current(thread_id, principal.user_id)
        if pending:
            flow.show(pending)
        result = flow.resume(request)
        if result["type"] == "preview":
            action = PreviewReply.model_validate(result).action
            flow = self._confirmation(thread_id, action.action_id, action.version, session_token)
            return PreviewReply(action=flow.show(action))
        if result["type"] == "clarification":
            return ClarificationReply.model_validate(result)
        return WriteResultReply.model_validate(result)
