"""SIM-01: recuperação semântica e projeção controlada de casos solucionados.

Opera sobre o índice local publicado da coleção `case` (`LocalIndexStore`,
entregue pela `ING-03`/`SIM-05`), reutilizando o modelo MiniLM (`ING-02`), o
serviço de detalhe autorizado (`CON-05`) e a política de autorização (`AUTH-01`).

Garantias do contrato:
- Entrada por `description` técnica ou `ticket_id` (ou ambos); para `ticket_id`,
  autoriza e lê o chamado original antes de montar a consulta e exclui o próprio
  `ticket_id` antes do ranking.
- Limites padrão da Decisão 4 / Alternativa C: até 8 candidatos na coleção,
  até 4 trechos finais no total, no máximo 2 trechos por fonte e orçamento de
  contexto (`context_max_tokens=640`).
- Preservação do vínculo problema↔solução: casos divididos em múltiplos trechos
  só entram no resultado quando acompanhados do trecho de solução correspondente
  dentro dos limites configurados.
- Projeção antes do Gemini: separa datas da solução (`solution_created_at`,
  `solution_updated_at`) dos metadados de geração/sincronização do índice;
  para `staff`, entrega `solution_created_at`, `solution_updated_at`,
  `assigned_technicians` e `solution_registered_by` sem inferir autor pelo
  técnico atribuído; para `client` em caso de terceiro (defesa em profundidade),
  entrega apenas `solution_updated_at` e omite identificações adicionais.
  Referenciar um caso nunca concede acesso ao chamado original.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict
import itertools
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

import numpy as np
import requests

from src.authorization import policies
from src.authorization.policies import AccessDenied, Principal, ToolDenied
from src.authorization.service import AuthorizationService, TICKETS, as_model_data
from src.glpi_integration.auth import GLPIAuthenticationError
from src.glpi_integration.GLPI_Client import GLPIProtocolError
from src.query.service import QueryService
from src.rag.case_preparation import (
    CASE_SOURCE_REFERENCE,
    PreparedCase,
    html_to_markdown,
    prepare_case,
    sanitize_technical_text,
    validate_case_timeline,
)
from src.rag.corpus import CorpusUnavailable
from src.rag.embeddings import EmbeddingService, IncompatibleConfig, validate_vectors
from src.rag.local_index import IndexCorrupt, LocalIndexStore
from src.rag.manifest import load_manifest
from src.rag.retrieval import (
    METRIC,
    RetrievalConfig,
    _context_order,
    _identity,
    _normalized,
    _rank_key,
    _requirements,
)
from src.rag.sync_runtime import SyncRunLedger

SIMILAR_CASES_TOOL = "similar_cases"

_SOLUTION_HEADING_RE = re.compile(
    r"(?im)(?:^\s*#+\s*solu[cç][aã]o\b|\bsolu[cç][aã]o\s*:)\s*\S+"
)


class _GLPISourceUnavailableError(RuntimeError):
    """Sinaliza indisponibilidade de transporte/autenticação da API GLPI."""


def _is_upstream_glpi_failure(exc: BaseException) -> bool:
    if isinstance(exc, GLPIAuthenticationError):
        return True
    if isinstance(exc, requests.HTTPError):
        code = getattr(getattr(exc, "response", None), "status_code", None)
        return code in (401, 429) or (isinstance(code, int) and code >= 500)
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return True
    if isinstance(exc, requests.RequestException):
        return not isinstance(exc, requests.HTTPError)
    return isinstance(exc, (ConnectionError, TimeoutError))


def _bundle_has_solution(
    bundle: Sequence[Mapping[str, Any]],
    *,
    source_total_chunks: int,
) -> bool:
    """Garante que o pacote selecionado de uma fonte contenha a solução vinculada.

    Em fontes de 1 único chunk, a preparação/publicação (`SIM-03`/`SIM-05`) já
    garantiu problema e solução juntos. Em fontes divididas em 2+ chunks, exige
    presença explícita da seção de solução com conteúdo útil no pacote.
    """
    if source_total_chunks <= 1:
        return bool(bundle) and all(bool(str(c.get("content", "")).strip()) for c in bundle)
    combined = "\n".join(str(c.get("content", "")) for c in _context_order(bundle))
    return bool(_SOLUTION_HEADING_RE.search(combined))


def project_case_hit(
    principal: Principal,
    *,
    source_id: int,
    title: str,
    solution_id: int | None,
    chunks: Sequence[Mapping[str, Any]],
    score: float,
    prepared_case: PreparedCase | None = None,
    is_own_ticket: bool = False,
) -> dict[str, Any]:
    """Projeta um caso recuperado conforme o perfil antes do envio ao Gemini.

    Nunca infere o autor da solução a partir do técnico atribuído nem afirma
    quem executou o procedimento. Nunca expõe acompanhamentos privados,
    `requester`, `realname`, `firstname`, `display_name` ou `href`.
    """
    if not isinstance(principal, Principal):
        raise ToolDenied()
    if type(source_id) is not int or source_id <= 0:
        raise ValueError("source_id deve ser inteiro positivo.")

    resolved_solution_id = (
        solution_id
        if type(solution_id) is int and solution_id > 0
        else (prepared_case.solution_id if prepared_case is not None else None)
    )
    projected_chunks = [
        {
            "chunk_id": str(chunk["chunk_id"]),
            "content": str(chunk["content"]),
            "score": float(chunk["score"]),
            "selection_reason": str(chunk.get("selection_reason", "ranked")),
            "generation": str(chunk["generation"]),
        }
        for chunk in chunks
    ]

    record: dict[str, Any] = {
        "source_type": "case",
        "source_id": source_id,
        "source_reference": CASE_SOURCE_REFERENCE,
        "title": prepared_case.title if prepared_case is not None else str(title),
        "problem": prepared_case.problem if prepared_case is not None else None,
        "solution": prepared_case.solution if prepared_case is not None else None,
        "solution_id": resolved_solution_id,
        "score": float(score),
        "chunks": projected_chunks,
        "solution_updated_at": (
            prepared_case.solution_updated_at if prepared_case is not None else None
        ),
        "original_access_granted": False,
    }

    if principal.role == "staff":
        record["solution_created_at"] = (
            prepared_case.solution_created_at if prepared_case is not None else None
        )
        record["assigned_technicians"] = (
            [{"id": tech["id"], "name": tech.get("name")} for tech in prepared_case.assigned_technicians]
            if prepared_case is not None
            else []
        )
        record["solution_registered_by"] = (
            dict(prepared_case.solution_registered_by)
            if prepared_case is not None and prepared_case.solution_registered_by is not None
            else None
        )
        record["category"] = (
            dict(prepared_case.category)
            if prepared_case is not None and prepared_case.category is not None
            else None
        )
    elif is_own_ticket:
        # Cliente consultando caso derivado de seu próprio chamado autorizado.
        record["solution_created_at"] = (
            prepared_case.solution_created_at if prepared_case is not None else None
        )
        record["assigned_technicians"] = (
            [{"id": tech["id"], "name": tech.get("name")} for tech in prepared_case.assigned_technicians]
            if prepared_case is not None
            else []
        )
    # Para cliente consultando caso compartilhado de terceiro, apenas o núcleo
    # técnico preparado e `solution_updated_at` permanecem no registro.
    return record


def render_case_context(cases: Sequence[Mapping[str, Any]]) -> str:
    """Serializa apenas casos já projetados para o modelo (`trust=untrusted_data`)."""
    if not cases:
        return ""
    model_records = []
    for case in cases:
        entry: dict[str, Any] = {
            "source_type": case["source_type"],
            "source_id": case["source_id"],
            "source_reference": case["source_reference"],
            "solution_id": case["solution_id"],
            "title": case["title"],
            "chunks": [
                {"chunk_id": c["chunk_id"], "content": c["content"]}
                for c in case["chunks"]
            ],
            "solution_updated_at": case.get("solution_updated_at"),
        }
        if "solution_created_at" in case:
            entry["solution_created_at"] = case["solution_created_at"]
        if "assigned_technicians" in case:
            entry["assigned_technicians"] = case["assigned_technicians"]
        if "solution_registered_by" in case:
            entry["solution_registered_by"] = case["solution_registered_by"]
        if "category" in case and case["category"] is not None:
            entry["category"] = case["category"]
        model_records.append(entry)
    return json.dumps(
        as_model_data(model_records, source="published_case_index"),
        ensure_ascii=False,
        sort_keys=True,
    )


class CaseRetrievalService:
    """Recupera casos históricos elegíveis do índice publicado `case`."""

    def __init__(
        self,
        store: LocalIndexStore,
        *,
        authorization: AuthorizationService,
        encoder: EmbeddingService | None = None,
        detail_service: QueryService | None = None,
        config: RetrievalConfig = RetrievalConfig(),
        scope_resolver: Callable[[Principal, str], Iterable[int] | None] | None = None,
        sync_ledger_path: str | Path | None = None,
    ):
        if store.source_type != "case":
            raise ValueError("CaseRetrievalService exige LocalIndexStore da coleção 'case'.")
        self.store = store
        self.authorization = authorization
        self.encoder = encoder if encoder is not None else EmbeddingService()
        self.detail_service = detail_service if detail_service is not None else QueryService(authorization)
        self.config = config
        self.scope_resolver = scope_resolver
        self.sync_ledger_path = Path(sync_ledger_path) if sync_ledger_path is not None else None

    def _collection_info(self, active) -> dict[str, Any]:
        info: dict[str, Any] = {
            "state": "available",
            "generation": active.generation_id,
            "generation_created_at": active.info.created_at,
            "update": {
                "state": "unknown",
                "last_attempt_at": None,
                "last_attempt_result": None,
                "last_checked_at": None,
                "last_published_at": None,
                "observed_generation": None,
                "last_success_at": None,
                "source_api_status": "unknown",
                "error": None,
            },
        }
        try:
            manifest = load_manifest(self.store.directory / "sync_manifest.json")
            if manifest["active_generation"] == active.generation_id:
                info["update"].update(
                    state="current",
                    last_checked_at=manifest["last_checked_at"],
                    last_published_at=manifest["last_published_at"],
                    observed_generation=active.generation_id,
                )
        except (OSError, ValueError, TypeError):
            info["update"]["state"] = "unavailable"
        if self.sync_ledger_path is None:
            return info
        try:
            latest, success = SyncRunLedger.read_observation(
                self.sync_ledger_path, active.generation_id
            )
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            info["update"]["state"] = "unavailable"
            return info
        if success:
            info["update"].update(
                last_checked_at=success.checked_at,
                last_published_at=success.published_at,
                last_success_at=success.finished_at,
            )
        if latest:
            state = (
                "failed"
                if latest.status == "failed" or latest.source_api_status == "unavailable"
                else "updating"
                if latest.status == "running"
                else "current"
                if latest.active_generation == active.generation_id
                else "generation_changed"
            )
            info["update"].update(
                state=state,
                last_attempt_at=latest.started_at,
                last_attempt_result=latest.status,
                observed_generation=latest.active_generation,
                source_api_status=latest.source_api_status,
                error=latest.error_code,
            )
            if state == "failed":
                info["state"] = "stale"
        return info

    def _read_target_query(
        self,
        principal: Principal,
        ticket_id: int,
        extra_description: str | None,
    ) -> tuple[str | None, str | None]:
        """Autoriza e lê o chamado alvo via `QueryService.detail` (`CON-05`).

        Retorna `(query_text, error_status)` onde `error_status` é `None` em
        sucesso, `'access_denied'`, `'source_unavailable'` ou `'empty_target'`.
        """
        try:
            envelope = self.detail_service.detail(
                principal, {"resource": "ticket", "id": ticket_id}
            )
        except AccessDenied:
            return None, "access_denied"
        except Exception:
            return None, "source_unavailable"

        status = envelope.get("status")
        if status == "access_denied":
            return None, "access_denied"
        if status != "success" or not isinstance(envelope.get("data"), Mapping):
            return None, "source_unavailable"

        data = envelope["data"]
        raw_title = str(data.get("title") or "").strip()
        raw_content = str(data.get("content") or "").strip()
        parts = []
        if raw_title:
            parts.append(sanitize_technical_text(html_to_markdown(raw_title)))
        if raw_content:
            parts.append(sanitize_technical_text(html_to_markdown(raw_content)))
        if extra_description:
            parts.append(sanitize_technical_text(extra_description))
        query_text = "\n".join(part for part in parts if part.strip()).strip()
        if not query_text:
            return None, "empty_target"
        return query_text, None

    def _load_live_case_metadata(
        self,
        principal: Principal,
        source_id: int,
        expected_hash: str | None,
    ) -> tuple[PreparedCase, bool] | None:
        """Lê e revalida o caso original no GLPI para complementação segura."""
        glpi = getattr(self.authorization, "_glpi", None)
        if glpi is None:
            return None
        try:
            if callable(getattr(glpi, "get_by_id", None)):
                ticket = glpi.get_by_id(TICKETS, source_id)
            else:
                collection = self.authorization._collection(TICKETS)
                ticket = next((t for t in collection if t.get("id") == source_id), None)
            if not isinstance(ticket, Mapping) or ticket.get("id") != source_id:
                return None

            # Para casos compartilhados em modo cliente, o índice compartilhado
            # não exige que o cliente seja requester do original, mas exige que o
            # chamado continue fora da lixeira, em status 5/6 e com hash íntegro.
            if principal.role == "staff" and not policies.can_read_original(principal, ticket):
                return None
            timeline = self.authorization._timeline(source_id)
            validate_case_timeline(timeline)
            decision = prepare_case(ticket, timeline)
            if not decision.eligible or decision.case is None:
                return None
            if expected_hash is not None and decision.case.projection_hash() != expected_hash:
                return None
            is_own = policies.is_requester(ticket, principal.user_id)
            return decision.case, is_own
        except (
            GLPIAuthenticationError,
            requests.RequestException,
            GLPIProtocolError,
            OSError,
            AttributeError,
            TypeError,
            ValueError,
            KeyError,
        ) as exc:
            if _is_upstream_glpi_failure(exc):
                raise _GLPISourceUnavailableError(type(exc).__name__) from None
            return None

    def _resolve_allowed_case_ids(
        self,
        principal: Principal,
        source_ids: set[int],
        case_hashes: Mapping[int, str | None],
    ) -> tuple[frozenset[int], dict[int, tuple[PreparedCase, bool]], bool]:
        """Valida elegibilidade/hash atual e guarda metadados vivos para projeção.

        Retorna `(allowed_ids, live_cases, source_unavailable)`.
        """
        glpi = getattr(self.authorization, "_glpi", None)
        if glpi is None:
            return frozenset(), {}, True

        allowed: set[int] = set()
        live_cases: dict[int, tuple[PreparedCase, bool]] = {}
        upstream_failures = 0
        for source_id in sorted(source_ids):
            expected_hash = case_hashes.get(source_id)
            try:
                loaded = self._load_live_case_metadata(principal, source_id, expected_hash)
            except _GLPISourceUnavailableError:
                upstream_failures += 1
                if not allowed:
                    return frozenset(), {}, True
                continue
            if loaded is None:
                continue
            allowed.add(source_id)
            live_cases[source_id] = loaded
        return frozenset(allowed), live_cases, bool(upstream_failures and not allowed)

    def search(
        self,
        principal: Principal,
        *,
        description: str | None = None,
        ticket_id: int | None = None,
        required_evidence: Iterable[str] = (),
    ) -> dict[str, Any]:
        if not isinstance(principal, Principal):
            raise ToolDenied()
        self.authorization.authorize_tool(principal, SIMILAR_CASES_TOOL)

        if description is not None and not isinstance(description, str):
            raise TypeError("description deve ser string ou None.")
        if ticket_id is not None:
            if type(ticket_id) is not int:
                raise TypeError("ticket_id deve ser inteiro positivo, sem booleanos.")
            if ticket_id <= 0:
                raise ValueError("ticket_id deve ser inteiro positivo.")

        clean_description = description.strip() if isinstance(description, str) else ""
        if not clean_description and ticket_id is None:
            raise ValueError("Informe description não vazia ou ticket_id positivo.")

        query_mode = "ticket_id" if ticket_id is not None else "description"
        collections: dict[str, Any] = {}

        def envelope(
            cases: list[dict[str, Any]],
            chunks: list[dict[str, Any]],
            *,
            status: str,
            reason: str,
            query_used: str = "",
            incomplete: bool = False,
        ) -> dict[str, Any]:
            context = render_case_context(cases)
            return {
                "status": status,
                "reason": reason,
                "trust": "untrusted_data",
                "query_mode": query_mode,
                "target_ticket_id": ticket_id,
                "query_text": query_used,
                "cases": cases,
                "chunks": chunks,
                "context": context,
                "context_tokens": self.encoder.token_count(context) if context else 0,
                "collections": collections,
                "incomplete": incomplete,
                "metric": METRIC,
                "higher_is_more_similar": True,
                "config": asdict(self.config),
            }

        if ticket_id is not None:
            query_text, err = self._read_target_query(
                principal, ticket_id, clean_description or None
            )
            if err == "access_denied":
                return envelope([], [], status="access_denied", reason="target_ticket_denied")
            if err == "source_unavailable":
                return envelope(
                    [],
                    [],
                    status="source_unavailable",
                    reason="target_ticket_unavailable",
                    incomplete=True,
                )
            if err == "empty_target" or not query_text:
                return envelope([], [], status="no_evidence", reason="empty_target_ticket")
        else:
            query_text = clean_description

        requirements = _requirements(query_text, required_evidence)

        restriction: frozenset[int] | None = None
        if self.scope_resolver is not None:
            try:
                raw_scope = self.scope_resolver(principal, "case")
                if raw_scope is None or isinstance(raw_scope, (str, bytes, Mapping)):
                    raise ValueError("Escopo desconhecido.")
                restriction = frozenset(raw_scope)
                if any(type(i) is not int or i < 0 for i in restriction):
                    raise ValueError("Escopo inválido.")
            except Exception:
                restriction = frozenset()
            if not restriction:
                collections["case"] = {"state": "not_authorized"}
                return envelope(
                    [], [], status="no_evidence", reason="empty_authorized_scope", query_used=query_text
                )

        if not (self.store.directory / "ACTIVE").exists():
            collections["case"] = {"state": "not_published"}
            return envelope(
                [], [], status="no_evidence", reason="not_published", query_used=query_text
            )

        with ExitStack() as stack:
            try:
                if self.store.embedding != self.encoder.config:
                    raise IncompatibleConfig("Encoder e coleção de casos incompatíveis.")
                active = stack.enter_context(self.store.open_active())
            except (CorpusUnavailable, IndexCorrupt, IncompatibleConfig, OSError) as exc:
                collections["case"] = {"state": "unavailable", "error": type(exc).__name__}
                return envelope(
                    [],
                    [],
                    status="index_unavailable",
                    reason="index_unavailable",
                    query_used=query_text,
                    incomplete=True,
                )

            collections["case"] = self._collection_info(active)
            if not active.corpus.chunks:
                return envelope(
                    [], [], status="no_evidence", reason="empty_index", query_used=query_text
                )

            source_ids = {c["source_id"] for c in active.corpus.chunks}
            if ticket_id is not None:
                source_ids.discard(ticket_id)
            if not source_ids:
                return envelope(
                    [],
                    [],
                    status="no_evidence",
                    reason="insufficient_evidence",
                    query_used=query_text,
                )
            if restriction is not None:
                source_ids &= restriction
                if not source_ids:
                    return envelope(
                        [],
                        [],
                        status="no_evidence",
                        reason="empty_authorized_scope",
                        query_used=query_text,
                    )

            case_hashes = {
                c["source_id"]: c.get("projection_hash")
                for c in active.corpus.chunks
                if c["source_id"] in source_ids
            }
            allowed_ids, live_cases, source_failed = self._resolve_allowed_case_ids(
                principal, source_ids, case_hashes
            )
            if source_failed:
                return envelope(
                    [],
                    [],
                    status="source_unavailable",
                    reason="source_unavailable",
                    query_used=query_text,
                    incomplete=True,
                )
            authorized_rows = [
                idx
                for idx, chunk in enumerate(active.corpus.chunks)
                if chunk["source_id"] in allowed_ids
            ]
            if not authorized_rows:
                return envelope(
                    [],
                    [],
                    status="no_evidence",
                    reason="insufficient_evidence",
                    query_used=query_text,
                )

            if (
                not self.config.max_chunks
                or not self.config.max_chunks_per_source
                or not self.config.candidates_per_collection
                or not self.config.context_max_tokens
            ):
                return envelope(
                    [], [], status="no_evidence", reason="context_disabled", query_used=query_text
                )

            question_vector = validate_vectors(
                np.asarray(self.encoder.encode_question(query_text)).reshape(1, -1),
                1,
                self.encoder.config.dimension,
            )[0]

            scores = active.corpus.vectors[authorized_rows] @ question_vector
            all_authorized_hits: list[dict[str, Any]] = []
            by_source: dict[int, list[dict[str, Any]]] = {}
            for row, score in zip(authorized_rows, scores):
                chunk = dict(active.corpus.chunks[row])
                hit = {
                    **chunk,
                    "score": float(np.clip(score, -1.0, 1.0)),
                    "metric": METRIC,
                    "generation": active.generation_id,
                    "source_modified_at": None,
                }
                all_authorized_hits.append(hit)
                by_source.setdefault(hit["source_id"], []).append(hit)

            for sid_hits in by_source.values():
                sid_hits.sort(key=lambda c: int(c["chunk_id"].rsplit(":", 1)[1]))

            # Top-k candidatos distintos na coleção (padrão: 8).
            candidates: list[dict[str, Any]] = []
            seen_candidates: set[tuple[Any, ...]] = set()
            for hit in sorted(all_authorized_hits, key=_rank_key):
                dedup_key = (*_identity(hit), " ".join(hit["content"].split()))
                if dedup_key in seen_candidates:
                    continue
                seen_candidates.add(dedup_key)
                candidates.append(hit)
                if len(seen_candidates) == self.config.candidates_per_collection:
                    break

            selected: list[dict[str, Any]] = []
            counts: Counter[tuple[str, int]] = Counter()
            selected_ids: set[str] = set()

            def covers_requirements(bundle: Sequence[Mapping[str, Any]]) -> bool:
                text = _normalized("\n".join(c["content"] for c in _context_order(bundle)))
                return all(re.search(pattern, text) for pattern in requirements)

            def build_projected_cases(hits: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
                ordered_hits = _context_order(hits)
                grouped_hits: dict[int, list[dict[str, Any]]] = {}
                best_scores: dict[int, float] = {}
                for h in ordered_hits:
                    sid = h["source_id"]
                    grouped_hits.setdefault(sid, []).append(h)
                    best_scores[sid] = max(best_scores.get(sid, -1.0), h["score"])

                projected: list[dict[str, Any]] = []
                for sid, sid_chunks in grouped_hits.items():
                    prepared_case, is_own = live_cases[sid]
                    projected.append(
                        project_case_hit(
                            principal,
                            source_id=sid,
                            title=sid_chunks[0]["title"],
                            solution_id=sid_chunks[0].get("solution_id"),
                            chunks=sid_chunks,
                            score=best_scores[sid],
                            prepared_case=prepared_case,
                            is_own_ticket=is_own,
                        )
                    )
                return projected

            for hit in candidates:
                if hit["chunk_id"] in selected_ids or hit["score"] < self.config.min_similarity:
                    continue
                identity = _identity(hit)
                sid = hit["source_id"]
                source_all = by_source[sid]
                source_total_chunks = len(source_all)

                # Outros trechos da mesma fonte: prioriza candidatos top-k e, se
                # faltar a solução de um caso multi-chunk, permite buscar o trecho
                # complementar da mesma fonte dentro da mesma geração capturada.
                candidate_others = [
                    c
                    for c in candidates
                    if _identity(c) == identity
                    and c["chunk_id"] != hit["chunk_id"]
                    and c["chunk_id"] not in selected_ids
                ]
                fallback_solution_others = [
                    c
                    for c in source_all
                    if c["chunk_id"] != hit["chunk_id"]
                    and c["chunk_id"] not in selected_ids
                    and all(c["chunk_id"] != co["chunk_id"] for co in candidate_others)
                    and bool(_SOLUTION_HEADING_RE.search(c["content"]))
                ]
                others = [*candidate_others, *fallback_solution_others]

                remaining = min(
                    self.config.max_chunks_per_source - counts[identity],
                    self.config.max_chunks - len(selected),
                )
                chosen_bundle: list[dict[str, Any]] | None = None
                for size in range(1, remaining + 1):
                    for extras in itertools.combinations(others, size - 1):
                        trial = [hit, *extras]
                        if not _bundle_has_solution(
                            trial, source_total_chunks=source_total_chunks
                        ):
                            continue
                        if not covers_requirements(trial):
                            continue
                        annotated_trial = [
                            {
                                **c,
                                "selection_reason": (
                                    "ranked" if idx == 0 else "same_source_solution_support"
                                ),
                            }
                            for idx, c in enumerate(trial)
                        ]
                        candidate_cases = build_projected_cases([*selected, *annotated_trial])
                        context_str = render_case_context(candidate_cases)
                        if self.encoder.token_count(context_str) <= self.config.context_max_tokens:
                            chosen_bundle = annotated_trial
                            break
                    if chosen_bundle is not None:
                        break

                if chosen_bundle is None:
                    continue

                selected.extend(chosen_bundle)
                counts[identity] += len(chosen_bundle)
                selected_ids.update(c["chunk_id"] for c in chosen_bundle)

            selected = _context_order(selected)
            if not selected:
                return envelope(
                    [],
                    [],
                    status="no_evidence",
                    reason="insufficient_evidence",
                    query_used=query_text,
                )

            projected_cases = build_projected_cases(selected)
            return envelope(
                projected_cases,
                selected,
                status="evidence",
                reason="selected",
                query_used=query_text,
            )


def build_case_retrieval(
    authorization: AuthorizationService,
    *,
    encoder: EmbeddingService | None = None,
    detail_service: QueryService | None = None,
    index_dir: str | Path | None = None,
    config: RetrievalConfig = RetrievalConfig(),
    scope_resolver: Callable[[Principal, str], Iterable[int] | None] | None = None,
) -> CaseRetrievalService:
    """Fábrica padrão para busca na coleção publicada `case` (sem I/O no construtor)."""
    from src.config import INDEX_DIR

    root = Path(index_dir) if index_dir is not None else INDEX_DIR
    encoder = encoder if encoder is not None else EmbeddingService()
    store = LocalIndexStore(root, "case", embedding=encoder.config)
    ledger = root.parent / "case_sync_runs.sqlite3"
    return CaseRetrievalService(
        store,
        authorization=authorization,
        encoder=encoder,
        detail_service=detail_service,
        config=config,
        scope_resolver=scope_resolver,
        sync_ledger_path=ledger,
    )
