"""SIM-01: validação real somente leitura com GLPI 11.0.8 + MiniLM em CPU.

Publica os casos elegíveis do laboratório em um diretório temporário (sem
alterar `lab/`, `seed/` ou `data/`) e avalia `CaseRetrievalService` nas
perguntas 14, 15 e 16 de `docs/perguntas-de-referencia.md`, em variação de
vocabulário e em pergunta fora do domínio (calibração de limiar).
Não realiza chamadas ao Gemini.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.coletar_dados import create_client
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService, TICKETS
from src.rag.case_retrieval import build_case_retrieval
from src.rag.embeddings import EmbeddingService
from src.rag.sync_runtime import build_case_sync_coordinator


def _error_chain(exc: BaseException) -> str:
    chain = []
    cur: BaseException | None = exc
    while cur is not None and len(chain) < 6:
        chain.append(type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
    return " -> ".join(chain)


class ReadThroughGLPISnapshot:
    """Lê dados reais do GLPI via GET e memoriza leituras idênticas na sessão."""

    def __init__(self, client):
        self._client = client
        self._collections: dict[str, object] = {}
        self._tickets_by_id: dict[int, dict] = {}
        self.http_calls = 0

    def search_all(self, endpoint: str):
        if endpoint not in self._collections:
            self.http_calls += 1
            col = self._client.search_all(endpoint)
            self._collections[endpoint] = col
            if endpoint == TICKETS:
                for row in col:
                    if isinstance(row, dict) and type(row.get("id")) is int:
                        self._tickets_by_id[row["id"]] = row
        return self._collections[endpoint]

    def get_by_id(self, endpoint: str, item_id: int):
        if endpoint == TICKETS:
            if TICKETS not in self._collections:
                self.search_all(TICKETS)
            if item_id in self._tickets_by_id:
                return dict(self._tickets_by_id[item_id])
        self.http_calls += 1
        return self._client.get_by_id(endpoint, item_id)

    def get_timeline(self, ticket_id: int):
        return self.search_all(f"{TICKETS}/{ticket_id}/Timeline")


def _summarize_case(case: dict) -> dict:
    return {
        "source_id": case["source_id"],
        "solution_id": case["solution_id"],
        "title": case["title"],
        "category": (case.get("category") or {}).get("name"),
        "score": round(case["score"], 4),
        "chunks_count": len(case["chunks"]),
        "has_solution_created_at": bool(case.get("solution_created_at")),
        "has_solution_updated_at": bool(case.get("solution_updated_at")),
        "assigned_count": len(case.get("assigned_technicians") or []),
        "registered_by": (case.get("solution_registered_by") or {}).get("name"),
        "original_access_granted": case.get("original_access_granted"),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validação real SIM-01 (GLPI + MiniLM CPU).")
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        raw_client = create_client()
    except Exception as exc:
        print("Falha ao inicializar cliente GLPI:", _error_chain(exc), file=sys.stderr)
        return 1

    glpi = ReadThroughGLPISnapshot(raw_client)
    now = datetime.now(UTC)

    try:
        encoder = EmbeddingService(local_files_only=True)
        t0 = perf_counter()
        encoder.load()
        load_ms = round((perf_counter() - t0) * 1000, 1)
    except Exception as exc:
        print("Falha ao carregar MiniLM local:", _error_chain(exc), file=sys.stderr)
        return 1

    with TemporaryDirectory() as tmp:
        index_dir = Path(tmp) / "index"
        t_sync = perf_counter()
        coordinator = build_case_sync_coordinator(index_dir, lambda: glpi, encoder)
        sync_run = coordinator.run("manual")
        sync_seconds = round(perf_counter() - t_sync, 2)
        if sync_run.status == "failed":
            print(f"Falha ao publicar índice temporário de casos: {sync_run.error_code}", file=sys.stderr)
            return 1

        auth = AuthorizationService(glpi)
        service = build_case_retrieval(auth, encoder=encoder, index_dir=index_dir)
        staff = Principal.staff(7)

        scenarios = [
            (
                "Q14_vpn_caindo",
                {"description": "Abri um chamado dizendo que a VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu?"},
            ),
            (
                "Q15_papel_atolando_impressora",
                {"description": "Estou com papel atolando na impressora. Como isso foi resolvido antes?"},
            ),
            (
                "Q16_parecidos_com_chamado_7",
                {"ticket_id": 7},
            ),
            (
                "VAR_vocabulario_tunel_remoto",
                {"description": "Túnel corporativo desconectando sozinho após poucos instantes fora da empresa"},
            ),
            (
                "FORA_DOMINIO_ferias",
                {"description": "Como solicito férias remuneradas no departamento pessoal?"},
            ),
        ]

        evaluations = []
        for name, kwargs in scenarios:
            t_q = perf_counter()
            res = service.search(staff, **kwargs)
            elapsed_ms = round((perf_counter() - t_q) * 1000, 1)

            if "ticket_id" in kwargs:
                target = kwargs["ticket_id"]
                assert target not in {c["source_id"] for c in res["cases"]}, (
                    f"Chamado alvo {target} não foi excluído dos resultados!"
                )
            assert len(res["chunks"]) <= 4
            assert res["context_tokens"] <= 640

            evaluations.append({
                "scenario": name,
                "input": kwargs,
                "status": res["status"],
                "reason": res["reason"],
                "elapsed_ms": elapsed_ms,
                "chunks_selected": len(res["chunks"]),
                "cases_selected": len(res["cases"]),
                "context_tokens": res["context_tokens"],
                "cases": [_summarize_case(c) for c in res["cases"]],
            })

        report = {
            "level": "real_glpi_and_minilm_cpu_no_llm",
            "reference_utc": now.isoformat(),
            "embedding_model": encoder.config.model,
            "embedding_revision": encoder.config.revision,
            "min_similarity": service.config.min_similarity,
            "model_load_ms": load_ms,
            "sync_status": sync_run.status,
            "sync_sources_total": sync_run.sources_total,
            "sync_chunks_total": sync_run.chunks_total,
            "sync_seconds": sync_seconds,
            "glpi_http_reads": glpi.http_calls,
            "evaluations": evaluations,
        }

    print(
        f"[SIM-01 REAL GLPI + MINILM] publicados={report['sync_sources_total']} casos / "
        f"{report['sync_chunks_total']} chunks (sync={report['sync_seconds']}s, load={report['model_load_ms']}ms)"
    )
    for ev in report["evaluations"]:
        top_summary = [
            f"#{c['source_id']}({c['category']}, score={c['score']}, sol={c['solution_id']})"
            for c in ev["cases"]
        ]
        print(
            f"  - {ev['scenario']}: status={ev['status']} ({ev['reason']}) "
            f"chunks={ev['chunks_selected']} tokens={ev['context_tokens']} "
            f"time={ev['elapsed_ms']}ms -> {top_summary}"
        )

    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Relatório JSON salvo em: {args.output_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
