"""FIN-05: verificador somente leitura de release, gate do MVP e preflight da demonstração.

Uso:
    python -m scripts.verificar_release_fin05 --mode offline
    python -m scripts.verificar_release_fin05 --mode preflight
    python -m scripts.verificar_release_fin05 --mode offline --enforce-closure-gate

Garantias:
- Nunca grava no GLPI, nunca modifica `data/` e nunca expõe chaves, senhas ou tokens.
- Bloqueia o encerramento final (`--enforce-closure-gate`, exit code 2) enquanto
  critérios obrigatórios do MVP estiverem sem evidência completa.
- Mantém `EXT-01..04` e `OPT-01` (ensaio 10×) fora do gate obrigatório do MVP.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from time import perf_counter
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.verify_environment import IMPORTS, REQUIREMENTS
from src.api.real_backend import DISABLED_TOOLS, SESSION_COOKIE
from src.authorization.policies import BLOCKED_TOOLS, TOOL_ROLES
from src.config import INDEX_DIR, load_settings
from src.query.catalog import TOOL_CATALOG
from src.rag.chunk_contract import (
    MINILM_MAX_TOKENS,
    MINILM_MODEL,
    MINILM_REVISION,
    PREPARATION_VERSION,
)
from src.rag.corpus import CorpusUnavailable
from src.rag.embeddings import DEFAULT_CONFIG, EmbeddingService, IncompatibleConfig
from src.rag.local_index import FORMAT_VERSION, IndexCorrupt, LocalIndexStore
from src.rag.retrieval import RetrievalConfig
from src.sessions import SessionService


MANDATORY_EVIDENCE_DOCS: tuple[str, ...] = (
    "docs/diagnostico-glpi.md",
    "docs/SES-01.md",
    "docs/AUTH-01.md",
    "docs/ui-01-contrato-front-backend.md",
    "docs/UI-02.md",
    "docs/Conclusao_task_EST-01.md",
    "docs/ING-01.md",
    "docs/ING-02.md",
    "docs/ING-03.md",
    "docs/relat_rio_de_fix_ing_04.md",
    "docs/ING-05.md",
    "docs/RAG-01.md",
    "docs/RAG-02-relatorio.md",
    "docs/RAG-03.md",
    "docs/RAG-04.md",
    "docs/RAG-05-validacao-citacoes.md",
    "docs/CON-01.md",
    "docs/CON-02.md",
    "docs/CON-03.md",
    "docs/CON-04.md",
    "docs/CON-05.md",
    "docs/SIM-01.md",
    "docs/SIM-02.md",
    "docs/SIM-03.md",
    "docs/SIM-05.md",
    "docs/ACO-01.md",
    "docs/ACO-02.md",
    "docs/ACO-04.md",
    "docs/ACO-05.md",
    "docs/FIN-01.md",
    "docs/FIN-02.md",
    "docs/FIN-03.md",
)

EXPECTED_EXTENSIONS_BLOCKED = frozenset({
    "update_ticket",
    "assign_technician",
    "add_solution",
    "add_private_followup",
})


def _git_output(*args: str, root: Path = PROJECT_ROOT) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def inspect_environment_pins() -> dict[str, Any]:
    from importlib import import_module, metadata

    required_python = (PROJECT_ROOT / ".python-version").read_text(encoding="utf-8").strip()
    py_ok = f"{sys.version_info.major}.{sys.version_info.minor}" == required_python
    package_errors: list[str] = []
    pinned_total = 0
    pin_rx = re.compile(r"([a-zA-Z0-9_-]+)(?:\[[a-zA-Z0-9_,.-]+\])?==([a-zA-Z0-9_.+-]+)")
    for req_file in REQUIREMENTS:
        for raw_line in req_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            match = pin_rx.fullmatch(line)
            if not match:
                package_errors.append(f"invalid_spec:{line}")
                continue
            pkg, expected = match.groups()
            pinned_total += 1
            try:
                installed = metadata.version(pkg)
            except metadata.PackageNotFoundError:
                package_errors.append(f"missing:{pkg}=={expected}")
                continue
            if installed != expected:
                package_errors.append(f"mismatch:{pkg}:expected={expected},actual={installed}")

    import_errors: list[str] = []
    for mod_name in IMPORTS.values():
        try:
            import_module(mod_name)
        except Exception as exc:
            import_errors.append(f"{mod_name}:{type(exc).__name__}")

    return {
        "python_version": platform.python_version(),
        "required_python_series": required_python,
        "python_series_ok": py_ok,
        "pinned_packages_checked": pinned_total,
        "imports_checked": len(IMPORTS),
        "package_errors": package_errors,
        "import_errors": import_errors,
        "ok": py_ok and not package_errors and not import_errors,
    }


def inspect_version_identity(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    tracked_data_raw = _git_output("ls-files", "data", root=root)
    tracked_data = (
        [line.strip() for line in tracked_data_raw.splitlines() if line.strip()]
        if tracked_data_raw is not None
        else []
    )
    py_ver_file = root / ".python-version"
    declared_py = py_ver_file.read_text(encoding="utf-8").strip() if py_ver_file.is_file() else None
    retrieval_cfg = RetrievalConfig()

    return {
        "git_head": _git_output("rev-parse", "HEAD", root=root),
        "git_short_head": _git_output("rev-parse", "--short", "HEAD", root=root),
        "git_branch": _git_output("branch", "--show-current", root=root),
        "tracked_runtime_data_files": tracked_data,
        "declared_python_series": declared_py,
        "frozen_contracts": {
            "preparation_version": PREPARATION_VERSION,
            "local_index_format": FORMAT_VERSION,
            "minilm_model": MINILM_MODEL,
            "minilm_revision": MINILM_REVISION,
            "minilm_max_tokens": MINILM_MAX_TOKENS,
            "embedding_dimension": DEFAULT_CONFIG.dimension,
            "embedding_precision": DEFAULT_CONFIG.precision,
            "embedding_device": DEFAULT_CONFIG.device,
            "embedding_normalize": DEFAULT_CONFIG.normalize,
            "retrieval": asdict(retrieval_cfg),
            "session_cookie": SESSION_COOKIE,
            "structured_tools": sorted(entry["name"] for entry in TOOL_CATALOG),
            "enabled_writes": sorted(
                tool
                for tool in ("open_ticket", "add_public_followup")
                if tool in TOOL_ROLES and tool not in BLOCKED_TOOLS
            ),
            "blocked_tools": sorted(BLOCKED_TOOLS),
            "disabled_legacy_tools": sorted(DISABLED_TOOLS),
        },
    }


def evaluate_release_gate(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    """Avalia evidências obrigatórias do MVP sem incluir EXT-01..04 nem OPT-01 no gate."""
    present_docs: list[str] = []
    missing_docs: list[str] = []
    for rel in MANDATORY_EVIDENCE_DOCS:
        target = root / rel
        if target.is_file() and target.stat().st_size > 0:
            present_docs.append(rel)
        else:
            missing_docs.append(rel)

    pending_blockers: list[dict[str, str]] = []
    for rel in missing_docs:
        pending_blockers.append({
            "task": Path(rel).stem,
            "file": rel,
            "reason": "Documento obrigatório de evidência ausente ou vazio.",
        })

    # FIN-01: verificar preenchimento de segunda máquina e reexecução Gemini na UI.
    fin01_machine2 = root / "docs" / "FIN-01-registro-maquina.md"
    if fin01_machine2.is_file():
        m2_text = fin01_machine2.read_text(encoding="utf-8")
        integrante_match = re.search(r"^- Integrante e dupla:[ \t]*(.*)$", m2_text, re.M)
        if not integrante_match or not integrante_match.group(1).strip():
            pending_blockers.append({
                "task": "FIN-01",
                "file": "docs/FIN-01-registro-maquina.md",
                "reason": "Reprodução do README na 2ª máquina por outro integrante ainda não preenchida.",
            })
    else:
        pending_blockers.append({
            "task": "FIN-01",
            "file": "docs/FIN-01-registro-maquina.md",
            "reason": "Formulário/registro da 2ª máquina não encontrado.",
        })

    fin01_doc = root / "docs" / "FIN-01.md"
    if fin01_doc.is_file():
        fin01_text = fin01_doc.read_text(encoding="utf-8")
        if "Parcial:" in fin01_text or "jornadas Gemini também pendentes" in fin01_text:
            pending_blockers.append({
                "task": "FIN-01",
                "file": "docs/FIN-01.md",
                "reason": "Aceite da FIN-01 marcado como parcial; conferir pendências atuais e histórico no relatório.",
            })

    # SIM-04: verificar se restam placeholders [preencher] no registro manual.
    sim04_doc = root / "docs" / "sim-04-registro-de-validacao.md"
    if sim04_doc.is_file():
        sim04_text = sim04_doc.read_text(encoding="utf-8")
        if "[preencher" in sim04_text.casefold():
            pending_blockers.append({
                "task": "SIM-04",
                "file": "docs/sim-04-registro-de-validacao.md",
                "reason": "Tabela de ensaio real pelo front ainda contém campos '[preencher]'.",
            })

    # FIN-04: ensaio completo da demonstração pelo frontend React + FastAPI + Gemini.
    fin04_doc = root / "docs" / "FIN-04.md"
    if not fin04_doc.is_file() or fin04_doc.stat().st_size == 0:
        pending_blockers.append({
            "task": "FIN-04",
            "file": "docs/FIN-04.md",
            "reason": "Relatório do ensaio completo de demonstração pelo frontend (FIN-04) ainda não entregue na branch.",
        })

    if fin04_doc.is_file() and "FIN04_ACCEPTANCE_STATUS: pending" in fin04_doc.read_text(encoding="utf-8"):
        pending_blockers.append({
            "task": "FIN-04",
            "file": "docs/FIN-04.md",
            "reason": "Ensaio técnico entregue, mas participação/revisão e duração coletiva ainda não comprovadas.",
        })

    extensions_properly_blocked = EXPECTED_EXTENSIONS_BLOCKED <= BLOCKED_TOOLS
    if not extensions_properly_blocked:
        pending_blockers.append({
            "task": "SES-02/ACO-04",
            "file": "src/authorization/policies.py",
            "reason": "Extensões EXT-01..04 não estão integralmente bloqueadas em BLOCKED_TOOLS.",
        })

    out_of_gate = [
        {
            "id": "EXT-01..04",
            "items": sorted(EXPECTED_EXTENSIONS_BLOCKED),
            "status": "disabled_by_design" if extensions_properly_blocked else "misconfigured",
            "blocks_mvp_done": False,
            "note": "Editar chamado, atribuir técnico, registrar solução e acompanhamento privado permanecem desabilitados fora do MVP.",
        },
        {
            "id": "OPT-01",
            "items": ["corpus_10x_empirical_benchmark"],
            "status": "not_executed_optional",
            "blocks_mvp_done": False,
            "note": "Atividade opcional fora do gate interno do MVP (Decisão 7 / Alternativa C); justificativa arquitetural de contexto limitado documentada na FIN-03.",
        },
    ]

    return {
        "mandatory_docs_present": len(present_docs),
        "mandatory_docs_total": len(MANDATORY_EVIDENCE_DOCS),
        "missing_mandatory_docs": missing_docs,
        "pending_mandatory_blockers": pending_blockers,
        "out_of_mvp_gate": out_of_gate,
        "can_mark_area08_done": len(pending_blockers) == 0,
    }


def _inspect_local_index_readonly(root: Path, source_type: str) -> dict[str, Any]:
    store = LocalIndexStore(root, source_type, embedding=DEFAULT_CONFIG)
    active_ptr = store.directory / "ACTIVE"
    if not active_ptr.exists():
        return {"state": "not_published", "active_generation": None}
    try:
        with store.open_active() as active:
            return {
                "state": "available",
                "active_generation": active.generation_id,
                "created_at": active.info.created_at,
                "sources_total": active.info.source_count,
                "chunks_total": active.info.chunk_count,
            }
    except (CorpusUnavailable, IndexCorrupt, IncompatibleConfig, OSError) as exc:
        return {"state": "corrupt_or_incompatible", "error_code": type(exc).__name__}


def run_preflight_checks(index_dir: Path = INDEX_DIR) -> dict[str, Any]:
    """Sonda somente leitura: configuração sem segredos, GLPI real, MiniLM CPU e índices."""
    settings = load_settings(require_glpi=False)
    key = settings.gemini_api_key or ""
    config_summary = {
        "app_timezone": settings.app_timezone,
        "glpi_source_timezone": str(settings.glpi_source_timezone),
        "has_glpi_urls": bool(settings.glpi_base_url_v1 and settings.glpi_base_url_v2),
        "has_glpi_oauth_credentials": bool(settings.glpi_client_id and settings.glpi_client_secret),
        "has_gemini_api_key": bool(key),
        "gemini_key_format_valid": bool(key.startswith("AIza") and len(key) >= 35),
        "gemini_model": settings.gemini_model,
        "gemini_timeout_seconds": settings.gemini_timeout_seconds,
        "rag_max_prompt_tokens": settings.rag_max_prompt_tokens,
        "chat_backend": os.getenv("CHAT_BACKEND", "mock").strip().lower(),
        "chat_response_mode": os.getenv("CHAT_RESPONSE_MODE", "auto").strip().lower(),
        "chat_character_source": os.getenv("CHAT_CHARACTER_SOURCE", "glpi").strip().lower(),
    }

    # 1. GLPI OAuth2 login, refresh e paginação completa (somente leitura).
    glpi_check: dict[str, Any] = {"ok": False, "read_only": True}
    try:
        from src.glpi_integration.GLPI_Client import GLPIClient
        from src.glpi_integration.auth import fazer_login, renovar_token

        req_settings = load_settings(require_glpi=True)
        t0 = perf_counter()
        login_data = fazer_login(req_settings.glpi_client_id, req_settings.glpi_client_secret)
        refreshed = renovar_token(
            req_settings.glpi_client_id,
            req_settings.glpi_client_secret,
            login_data.get("refresh_token"),
        )
        client = GLPIClient(
            req_settings.glpi_base_url_v2,
            refreshed["access_token"],
            refreshed.get("refresh_token") or login_data.get("refresh_token"),
            req_settings.glpi_client_id,
            req_settings.glpi_client_secret,
        )
        collections_summary = {}
        for label, endpoint in (
            ("articles", "/Knowledgebase/Article"),
            ("tickets", "/Assistance/Ticket"),
            ("categories", "/Dropdowns/ITILCategory"),
            ("users", "/Administration/User"),
        ):
            coll = client.search_all(endpoint)
            collections_summary[label] = {
                "count": len(coll),
                "total": coll.total,
                "pages": coll.pages,
                "complete": coll.complete is True and coll.total == len(coll),
            }
        users_coll = client.search_all("/Administration/User")
        sess = SessionService(
            lambda: users_coll, integration_username=req_settings.glpi_username
        )
        staff_map = sess.staff_options()
        glpi_check.update({
            "ok": all(item["complete"] for item in collections_summary.values())
            and len(staff_map) >= 1,
            "oauth_login_and_refresh_ok": True,
            "elapsed_ms": round((perf_counter() - t0) * 1000, 1),
            "collections": collections_summary,
            "demo_staff_count": len(staff_map),
            "demo_staff_logins": sorted(staff_map.values()),
        })
    except Exception as exc:
        glpi_check["error_code"] = type(exc).__name__

    # 2. MiniLM local em CPU (sem download, somente cache local).
    minilm_check: dict[str, Any] = {"ok": False}
    try:
        t0 = perf_counter()
        encoder = EmbeddingService(local_files_only=True)
        encoder.load()
        load_ms = round((perf_counter() - t0) * 1000, 1)
        t1 = perf_counter()
        vec = encoder.encode_question("Como configurar a VPN corporativa no Windows?")
        encode_ms = round((perf_counter() - t1) * 1000, 1)
        info = encoder.runtime_info()
        norm = float(np.linalg.norm(vec))
        minilm_check.update({
            "ok": (
                vec.shape == (384,)
                and vec.dtype == np.float32
                and abs(norm - 1.0) < 1e-4
                and info["max_seq_length"] == 128
            ),
            "load_ms": load_ms,
            "probe_question_encode_ms": encode_ms,
            "max_seq_length": info["max_seq_length"],
            "dimension": info["dimension"],
            "l2_norm": round(norm, 6),
        })
    except Exception as exc:
        minilm_check["error_code"] = type(exc).__name__

    # 3. Índices publicados em data/index/ (somente leitura).
    indices_check = {
        "article": _inspect_local_index_readonly(index_dir, "article"),
        "case": _inspect_local_index_readonly(index_dir, "case"),
    }

    return {
        "public_configuration": config_summary,
        "glpi_live": glpi_check,
        "minilm_cpu_cache": minilm_check,
        "published_indices": indices_check,
        "preflight_infrastructure_ok": bool(glpi_check["ok"] and minilm_check["ok"]),
    }


def build_release_report(
    *,
    mode: str = "offline",
    root: Path = PROJECT_ROOT,
    index_dir: Path = INDEX_DIR,
) -> dict[str, Any]:
    env_report = inspect_environment_pins()
    version_report = inspect_version_identity(root)
    gate_report = evaluate_release_gate(root)
    fin05_checks_ok = (
        env_report["ok"]
        and version_report["tracked_runtime_data_files"] == []
        and EXPECTED_EXTENSIONS_BLOCKED <= BLOCKED_TOOLS
    )
    report: dict[str, Any] = {
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "mode": mode,
        "environment": env_report,
        "version_identity": version_report,
        "mvp_gate": gate_report,
        "fin05_offline_checks_ok": fin05_checks_ok,
    }
    if mode == "preflight":
        preflight = run_preflight_checks(index_dir=index_dir)
        report["preflight"] = preflight
        report["fin05_preflight_ok"] = bool(
            fin05_checks_ok and preflight["preflight_infrastructure_ok"]
        )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FIN-05: verifica versão congelada, gate do MVP e preflight somente leitura."
    )
    parser.add_argument(
        "--mode",
        choices=("offline", "preflight"),
        default="offline",
        help="offline: sem rede/GLPI; preflight: inclui GLPI real e MiniLM em cache.",
    )
    parser.add_argument(
        "--enforce-closure-gate",
        action="store_true",
        help="Retorna código 2 se ainda houver pendência obrigatória aberta no gate da Área 08.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Caminho opcional para gravar o relatório JSON sanitizado.",
    )
    args = parser.parse_args(argv)

    report = build_release_report(mode=args.mode)
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    v = report["version_identity"]
    env = report["environment"]
    gate = report["mvp_gate"]
    print(
        f"[FIN-05 RELEASE] branch={v['git_branch']} commit={v['git_short_head']} "
        f"python={env['python_version']} pins_ok={env['ok']} "
        f"tracked_data={v['tracked_runtime_data_files']}"
    )
    print(
        f"[FIN-05 GATE] docs={gate['mandatory_docs_present']}/{gate['mandatory_docs_total']} "
        f"can_mark_area08_done={gate['can_mark_area08_done']} "
        f"blockers={len(gate['pending_mandatory_blockers'])}"
    )
    for item in gate["pending_mandatory_blockers"]:
        print(f"  - [PENDENTE OBRIGATÓRIO] {item['task']} ({item['file']}): {item['reason']}")
    for ext in gate["out_of_mvp_gate"]:
        print(f"  - [FORA DO GATE MVP] {ext['id']}: status={ext['status']} blocks_done={ext['blocks_mvp_done']}")

    if args.mode == "preflight":
        pf = report["preflight"]
        glpi = pf["glpi_live"]
        ml = pf["minilm_cpu_cache"]
        idx = pf["published_indices"]
        print(
            f"[FIN-05 PREFLIGHT] glpi_ok={glpi['ok']} staff={glpi.get('demo_staff_count')} "
            f"minilm_ok={ml['ok']} article_idx={idx['article']['state']} case_idx={idx['case']['state']}"
        )

    if not report["fin05_offline_checks_ok"]:
        return 1
    if args.mode == "preflight" and not report.get("fin05_preflight_ok", False):
        return 1
    if args.enforce_closure_gate and not gate["can_mark_area08_done"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
