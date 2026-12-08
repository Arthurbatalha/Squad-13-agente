"""SIM-03: validação real somente leitura de coleta de Timeline e preparação de casos.

Uso:
    python -m scripts.validar_sim03
    python -m scripts.validar_sim03 --output-json caminho.json

Executa somente leitura contra o GLPI do laboratório, sem alterar lab/ ou seed/
e sem chamadas ao Gemini.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.coletar_dados import create_client
from src.rag.case_preparation import collect_eligible_cases, prepare_case_chunks
from src.rag.chunk_contract import MINILM_MAX_TOKENS
from src.rag.embeddings import EmbeddingService, EmbeddingUnavailable, validate_chunks
from src.rag.sync import is_source_eligible


class _FallbackWordTokenizer:
    def encode(self, text: str, *, add_special_tokens: bool = True, truncation: bool = False) -> list[int]:
        return list(range(len(text.split()) + (2 if add_special_tokens else 0)))


def _error_chain(exc: BaseException) -> str:
    chain = []
    cur: BaseException | None = exc
    while cur is not None and len(chain) < 6:
        chain.append(type(cur).__name__)
        cur = cur.__cause__ or cur.__context__
    return " -> ".join(chain)


def _extract_directory_identities(client) -> list[str]:
    users = client.search_all("/Administration/User")
    identities: list[str] = []
    for user in users:
        if not isinstance(user, dict):
            continue
        username = user.get("username")
        if isinstance(username, str) and username.strip():
            identities.append(username.strip())
        first = str(user.get("firstname") or "").strip()
        real = str(user.get("realname") or "").strip()
        if first and real:
            identities.append(f"{first} {real}")
            identities.append(f"{real} {first}")
    return identities


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validação real somente leitura da SIM-03 no GLPI.")
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        client = create_client()
    except Exception as exc:
        print("Falha ao inicializar cliente GLPI:", _error_chain(exc), file=sys.stderr)
        return 1

    now = datetime.now(UTC)
    try:
        known_identities = _extract_directory_identities(client)
        collection = collect_eligible_cases(client, known_identities=known_identities)
    except Exception as exc:
        print("Falha na coleta de casos elegíveis:", _error_chain(exc), file=sys.stderr)
        return 1

    # Tenta usar o tokenizer real do MiniLM em cache local (sem download); fallback explícito se ausente.
    tokenizer_kind = "minilm_local"
    try:
        encoder = EmbeddingService(local_files_only=True)
        encoder.load()
        tokenizer = encoder._get_model().tokenizer
    except (EmbeddingUnavailable, Exception):
        tokenizer_kind = "fallback_word_tokenizer"
        tokenizer = _FallbackWordTokenizer()

    all_chunks = []
    single_chunk_cases = 0
    multi_chunk_cases = 0
    max_tokens_observed = 0
    solution_statuses = Counter()
    registered_by_names = Counter()
    assigned_counts = Counter()
    ing04_eligible = 0

    for case in collection.cases:
        source = case.to_preparation_source()
        if is_source_eligible(source, source_type="case"):
            ing04_eligible += 1
        solution_statuses[case.solution_status] += 1
        reg_name = (case.solution_registered_by or {}).get("name", "<ausente>")
        registered_by_names[reg_name] += 1
        assigned_counts[len(case.assigned_technicians)] += 1

        bundle = prepare_case_chunks(case, tokenizer=tokenizer, max_tokens=MINILM_MAX_TOKENS)
        if len(bundle.chunks) == 1:
            single_chunk_cases += 1
        else:
            multi_chunk_cases += 1
        for chunk in bundle.chunks:
            tok_len = len(tokenizer.encode(chunk["content"], add_special_tokens=True, truncation=False))
            if tok_len > max_tokens_observed:
                max_tokens_observed = tok_len
        all_chunks.extend(bundle.chunks)

    validated = validate_chunks(all_chunks)
    retained_reasons = Counter(reason for _, reason in collection.retained)

    summary = {
        "level": "real_glpi_integration_no_llm",
        "reference_utc": now.isoformat(),
        "tickets_scanned": collection.tickets_scanned,
        "candidates_checked": collection.candidates_checked,
        "eligible_cases": len(collection.cases),
        "retained_total": len(collection.retained),
        "retained_by_reason": dict(retained_reasons),
        "is_complete": collection.is_complete,
        "ing04_eligible_sources": ing04_eligible,
        "solution_statuses": dict(solution_statuses),
        "solution_registered_by": dict(registered_by_names),
        "assigned_technicians_per_case": dict(assigned_counts),
        "tokenizer_used": tokenizer_kind,
        "chunks_total": len(validated),
        "single_chunk_cases": single_chunk_cases,
        "multi_chunk_cases": multi_chunk_cases,
        "max_chunk_tokens_observed": max_tokens_observed,
        "minilm_max_tokens": MINILM_MAX_TOKENS,
    }

    print(
        f"[SIM-03 GLPI REAL] chamados={summary['tickets_scanned']} "
        f"candidatos_5_6={summary['candidates_checked']} "
        f"elegiveis={summary['eligible_cases']} "
        f"retidos={summary['retained_by_reason']}"
    )
    print(
        f"  soluções={summary['solution_statuses']} "
        f"solution_registered_by={summary['solution_registered_by']} "
        f"assigned_por_caso={summary['assigned_technicians_per_case']}"
    )
    print(
        f"  tokenizer={summary['tokenizer_used']} chunks={summary['chunks_total']} "
        f"(1-chunk={single_chunk_cases}, multi={multi_chunk_cases}, max_tokens={max_tokens_observed}/{MINILM_MAX_TOKENS})"
    )
    assert ing04_eligible == len(collection.cases)
    assert len(validated) == len(all_chunks)
    assert max_tokens_observed <= MINILM_MAX_TOKENS

    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Relatório JSON salvo em: {args.output_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
