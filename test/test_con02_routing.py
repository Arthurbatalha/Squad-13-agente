import json
import pytest
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
    
from src.model.gemini_adapter import GeminiAdapter, ModelUnavailable
from src.query.contracts import DetailQuery, ListQuery, StatisticsQuery


class FakeModel:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def invoke(self, prompt):
        self.calls.append(prompt)
        return type("Response", (), {"content": json.dumps(self.payload)})()


def test_gemini_proposes_mixed_routes_without_user_route_selector():
    model = FakeModel({
        "routes": ["articles", "structured"],
        "article_query": "procedimento de VPN",
        "case_query": None,
        "structured_operation": "query_statistics",
        "structured_arguments": {
            "resource": "ticket", "metric": "count", "filters": {}
        },
    })
    adapter = GeminiAdapter(model)
    plan = adapter.plan_tools("quantos chamados e como resolver VPN?")
    assert plan.routes == ("articles", "structured")
    assert plan.article_query == "procedimento de VPN"
    assert plan.structured_operation == "query_statistics"
    assert StatisticsQuery.parse(plan.structured_arguments).metric == "count"
    assert len(model.calls) == 1


def test_gemini_proposed_detail_arguments_are_contract_validated_by_consumer():
    model = FakeModel({
        "routes": ["structured"], "article_query": None, "case_query": None,
        "structured_operation": "query_detail",
        "structured_arguments": {"resource": "ticket", "id": 42},
    })
    plan = GeminiAdapter(model).plan_tools("detalhe do chamado 42")
    parsed = DetailQuery.parse(plan.structured_arguments)
    assert parsed.id == 42


def test_invalid_tool_route_is_rejected():
    model = FakeModel({
        "routes": ["write_ticket"], "article_query": None, "case_query": None,
        "structured_operation": None, "structured_arguments": None,
    })
    with pytest.raises(ModelUnavailable):
        GeminiAdapter(model).plan_tools("abra um chamado")


def test_malformed_structured_plan_is_rejected_before_execution():
    model = FakeModel({
        "routes": ["structured"], "article_query": None, "case_query": None,
        "structured_operation": "query_statistics", "structured_arguments": {"bad": "data"},
    })
    plan = GeminiAdapter(model).plan_tools("estatística")
    with pytest.raises(ValueError):
        StatisticsQuery.parse(plan.structured_arguments)


def test_list_query_arguments_reject_invalid_filter():
    with pytest.raises(ValueError):
        ListQuery.parse({
            "resource": "ticket", "filters": {"sql": "select *"},
            "limit": 10, "offset": 0,
        })


def test_api_source_contract_supports_structured_source_metadata():
    from src.api.schemas import Source

    source = Source(
        source_type="structured",
        source_id="query_statistics",
        title="Consulta atual ao GLPI",
        reference="API GLPI v2 • escopo authorized • atualizado em 2026-11-29",
        excerpt="42",
    )
    assert source.source_type == "structured"
    assert "escopo authorized" in source.reference
    assert source.excerpt == "42"
