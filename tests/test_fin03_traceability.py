"""FIN-03: testes determinísticos de aderência entre documentação de arquitetura e código."""

from __future__ import annotations

from pathlib import Path
import re
import sqlite3

from fastapi.routing import APIRoute

from src.api.app import create_app
from src.api.real_backend import DISABLED_TOOLS, SESSION_COOKIE
from src.authorization.policies import BLOCKED_TOOLS, TOOL_ROLES
from src.config import PROJECT_ROOT
from src.query.catalog import TOOL_CATALOG
from src.rag.chunk_contract import (
    MINILM_MAX_TOKENS,
    MINILM_MODEL,
    MINILM_REVISION,
    PREPARATION_VERSION,
)
from src.rag.embeddings import DEFAULT_CONFIG
from src.rag.local_index import FORMAT_VERSION
from src.rag.retrieval import RetrievalConfig
from src.session_store import VALID_STATES, init_db


FIN03_DOC = PROJECT_ROOT / "docs" / "FIN-03.md"
ARMAZENAMENTO_DOC = PROJECT_ROOT / "docs" / "armazenamento-indice.md"
JUSTIFICATIVA_DOC = PROJECT_ROOT / "docs" / "justificativa-arquitetura.md"
README_DOC = PROJECT_ROOT / "README.md"


def test_fin03_referenced_backend_paths_exist():
    """Garante que todos os caminhos explícitos do backend citados em FIN-03.md existem."""
    text = FIN03_DOC.read_text(encoding="utf-8")
    pattern = re.compile(
        r"`((?:src|scripts|docs|test|tests)/[A-Za-z0-9_./-]+\.(?:py|md|json|txt))`"
    )
    found = set()
    for match in pattern.findall(text):
        if ".." in match or "*" in match:
            continue
        found.add(match)

    assert len(found) >= 25, "FIN-03.md deve referenciar os módulos e evidências reais do backend."
    missing = sorted(rel for rel in found if not (PROJECT_ROOT / rel).is_file())
    assert missing == [], f"Caminhos citados em FIN-03.md não encontrados: {missing}"


def test_fin03_documented_constants_and_policies_match_code():
    """Confere limites de preparação, MiniLM, recuperação, orçamento e bloqueios."""
    text = FIN03_DOC.read_text(encoding="utf-8")

    # Preparação e MiniLM (ING-01 / ING-02)
    assert PREPARATION_VERSION == "ing-01-v2"
    assert MINILM_MODEL == "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    assert MINILM_REVISION == "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
    assert MINILM_MAX_TOKENS == 128
    assert DEFAULT_CONFIG.dimension == 384
    assert DEFAULT_CONFIG.normalize is True
    assert DEFAULT_CONFIG.precision == "float32"
    assert DEFAULT_CONFIG.device == "cpu"
    assert FORMAT_VERSION == "ing-03-v1"

    # Recuperação (RAG-03 / SIM-01)
    cfg = RetrievalConfig()
    assert cfg.candidates_per_collection == 8
    assert cfg.max_chunks == 4
    assert cfg.max_chunks_per_source == 2
    assert cfg.context_max_tokens == 640
    assert cfg.min_similarity == 0.45

    # Sessão, ferramentas e extensões desligadas (SES-01 / AUTH-01 / CON-01 / ACO)
    assert SESSION_COOKIE == "rag01_session"
    assert BLOCKED_TOOLS == frozenset({
        "ranking_global",
        "update_ticket",
        "assign_technician",
        "add_solution",
        "add_private_followup",
    })
    assert DISABLED_TOOLS == frozenset({
        "get_ticket",
        "list_tickets",
        "ticket_statistics",
        "ranking_global",
    })
    assert {entry["name"] for entry in TOOL_CATALOG} == {
        "query_detail",
        "query_list",
        "query_statistics",
    }
    assert TOOL_ROLES["open_ticket"] == {"staff"}
    assert "staff" in TOOL_ROLES["add_public_followup"]

    for expected_token in (
        PREPARATION_VERSION,
        MINILM_REVISION,
        str(MINILM_MAX_TOKENS),
        str(DEFAULT_CONFIG.dimension),
        FORMAT_VERSION,
        "640",
        "0.45",
        "8192",
        SESSION_COOKIE,
        "OPT-01",
        "sem ChromaDB e sem E5",
    ):
        assert expected_token in text, f"Item obrigatório ausente em FIN-03.md: {expected_token!r}"


def test_fin03_documented_http_endpoints_match_fastapi_routes(tmp_path: Path):
    """Confere se a tabela de endpoints da seção 6.1 reflete exatamente as rotas /api da aplicação."""
    text = FIN03_DOC.read_text(encoding="utf-8")
    documented = set(
        re.findall(r"`(GET|POST)\s+(/api/[A-Za-z0-9_{}/-]+)`", text)
    )

    app = create_app(state_file=tmp_path / "fin03_routes.sqlite3")
    try:
        registered = {
            (method, route.path)
            for route in app.routes
            if isinstance(route, APIRoute) and route.path.startswith("/api/")
            for method in route.methods
            if method in {"GET", "POST"}
        }
    finally:
        app.state.sqlite_conn.close()

    assert documented == registered


def test_fin03_sqlite_schema_and_cross_references(tmp_path: Path):
    """Confere tabelas/estados do SQLite e reconciliação de documentos históricos."""
    db_file = tmp_path / "fin03_schema.sqlite3"
    init_db(db_file)
    with sqlite3.connect(db_file) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        ui_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(ui_sessions)")
        }
        exec_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(action_executions)")
        }

    assert {"ui_sessions", "action_executions"} <= tables
    assert {
        "thread_id",
        "character_id",
        "role",
        "session_token_hash",
        "pending_action",
        "last_write_result",
    } <= ui_cols
    assert {
        "action_id",
        "thread_id",
        "version",
        "operation",
        "payload_json",
        "staff_user_id",
        "status",
        "result_json",
    } <= exec_cols
    assert VALID_STATES == frozenset({
        "pending",
        "confirmed",
        "executing",
        "succeeded",
        "partial",
        "uncertain",
        "cancelled",
    })

    assert "FIN-03.md" in README_DOC.read_text(encoding="utf-8")
    assert "FIN-03.md" in JUSTIFICATIVA_DOC.read_text(encoding="utf-8")
    armazenamento_text = ARMAZENAMENTO_DOC.read_text(encoding="utf-8")
    assert "LocalIndexStore" in armazenamento_text
    assert "FIN-03.md" in armazenamento_text
