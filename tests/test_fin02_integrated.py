"""Testes integrados da FIN-02 (20 perguntas de referência, turnos de esclarecimento e variações)."""

from scripts.avaliar_fin02 import run_evaluation


def test_fin02_integrated_evaluation_passes_all_scenarios():
    report = run_evaluation(mode="offline")
    failed = [r for r in report["results"] if not r["passed"]]
    assert report["summary"]["total_scenarios"] >= 28
    assert failed == [], f"Cenários reprovados na FIN-02: {failed}"
