"""Agent 路径：工具先行、规划轨迹、确认重校验与多页渲染。"""

from __future__ import annotations

import copy

import pytest
from conftest import build_review
from fastapi.testclient import TestClient

from checkup_reader.domain.analysis import build_draft
from checkup_reader.domain.engine import ConfirmError, confirm_bundle, run_agent_review
from checkup_reader.domain.plan import PlanError
from checkup_reader.iface.web import app as web_app


def _plan(draft, review):
    first = draft["candidates"][0]["candidate_id"]
    return [
        {"action": "tool", "tool": "case_profile", "args": {}, "reason": "先看整体判读与分档"},
        {
            "action": "tool",
            "tool": "candidate_detail",
            "args": {"candidate_id": first},
            "reason": "核对关键候选的数值与证据",
        },
        {"action": "final", "output": review, "reason": "证据足够，给出问题单"},
    ]


def test_agent_review_runs_tools_first(sample_case, synthetic_model):
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model("{}", queue=_plan(draft, review))
    bundle = run_agent_review(sample_case)
    assert bundle["stage"] == "agent"
    assert bundle["status"] == "review_ready"
    assert bundle["plan"]["summary"]["step_count"] == 3
    assert bundle["plan"]["summary"]["tool_calls"] == 2
    assert len(server.requests) == 3
    assert bundle["plan"]["trace"][0]["observation_sha256"]
    assert (
        bundle["plan"]["summary"]["output_sha256"]
        == bundle["model_run"]["output_sha256"]
    )


def test_agent_review_rejects_final_before_tool(sample_case, synthetic_model):
    draft = build_draft(sample_case)
    review = build_review(draft)
    synthetic_model("{}", queue=[{"action": "final", "output": review, "reason": "直接给"}])
    with pytest.raises(PlanError):
        run_agent_review(sample_case)


def test_confirmed_agent_bundle_rechecks_plan(sample_case, synthetic_model, isolated_db):
    draft = build_draft(sample_case)
    review = build_review(draft)
    synthetic_model("{}", queue=_plan(draft, review))
    bundle = run_agent_review(sample_case)
    record = confirm_bundle(bundle)
    assert record["stage"] == "agent"
    assert record["review"]["questions"]

    tampered = copy.deepcopy(bundle)
    tampered["plan"]["trace"][0]["observation_sha256"] = "0" * 64
    with pytest.raises(ConfirmError):
        confirm_bundle(tampered)


def test_pages_render():
    client = TestClient(web_app)
    for path in ("/", "/app", "/records", "/assistant", "/settings/ai", "/help"):
        response = client.get(path)
        assert response.status_code == 200
        assert "体检解读" in response.text
    assert client.get("/app").text.count("工作台") >= 1
    assert client.get("/healthz").json()["status"] == "ok"


def test_agent_api_requires_model(sample_case):
    client = TestClient(web_app)
    response = client.post("/api/agent", json=sample_case)
    assert response.status_code in {502, 503}

