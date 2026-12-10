"""端到端流程：CLI、Web、用户编辑与确认、导出。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from checkup_reader.domain.analysis import build_draft, sha256_value
from checkup_reader.domain.engine import ConfirmError, confirm_bundle, review_case
from checkup_reader.domain.store import ReviewStore
from checkup_reader.iface.cli import app as cli_app
from checkup_reader.iface.web import app as web_app
from tests.conftest import SAMPLE_PATH, build_model_run, build_review

runner = CliRunner()


def bundle_for(sample_case: dict[str, Any]) -> dict[str, Any]:
    draft = build_draft(sample_case)
    review = build_review(draft)
    return {
        "bundle_version": "0.2",
        "status": "review_ready",
        "case": copy.deepcopy(sample_case),
        "draft": draft,
        "review": review,
        "model_run": build_model_run(review),
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": sha256_value(review),
        "edited": False,
        "notice": "合成草稿",
    }


def test_cli_intake_writes_facts(tmp_path: Path, isolated_db) -> None:
    out = tmp_path / "facts.json"
    result = runner.invoke(cli_app, ["intake", "--input", str(SAMPLE_PATH), "--out", str(out)])
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "facts_ready"
    assert data["hard_facts"]["counts"]["items_abnormal"] == 12


def test_cli_review_without_model_exits_3(tmp_path: Path, isolated_db) -> None:
    out = tmp_path / "bundle.json"
    result = runner.invoke(cli_app, ["review", "--input", str(SAMPLE_PATH), "--out", str(out)])
    assert result.exit_code == 3
    assert not out.exists()
    assert "未配置模型" in result.output


def test_cli_review_then_confirm(
    tmp_path: Path, isolated_db, sample_case: dict[str, Any], synthetic_model
) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    synthetic_model(json.dumps(review, ensure_ascii=False))
    bundle_path = tmp_path / "bundle.json"
    reviewed = runner.invoke(
        cli_app, ["review", "--input", str(SAMPLE_PATH), "--out", str(bundle_path)]
    )
    assert reviewed.exit_code == 0, reviewed.output
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert bundle["status"] == "review_ready"
    assert bundle["model_run"]["status"] == "validated"

    saved = runner.invoke(cli_app, ["confirm", "--bundle", str(bundle_path)])
    assert saved.exit_code == 0, saved.output
    assert ReviewStore().count() == 1

    again = runner.invoke(cli_app, ["confirm", "--bundle", str(bundle_path)])
    assert again.exit_code == 0
    assert ReviewStore().count() == 1


def test_confirm_rejects_tampered_case(sample_case: dict[str, Any], isolated_db) -> None:
    bundle = bundle_for(sample_case)
    bundle["case"]["items"][0]["value"] = 9.99
    with pytest.raises(ConfirmError, match="硬事实哈希不一致"):
        confirm_bundle(bundle)


def test_confirm_records_user_edits(sample_case: dict[str, Any], isolated_db) -> None:
    bundle = bundle_for(sample_case)
    target = bundle["review"]["questions"][0]
    new_text = "这项偏高需要隔多久再查一次？"
    record = confirm_bundle(bundle, question_edits={target["question_id"]: new_text})
    assert record["edited"] is True
    assert record["edited_question_ids"] == [target["question_id"]]
    assert record["question_edit_log"][0]["after"] == new_text
    assert record["final_output_sha256"] != record["model_output_sha256"]
    assert record["model_review"]["questions"][0]["question_text"] == target["question_text"]


def test_confirm_rejects_bad_edit(sample_case: dict[str, Any], isolated_db) -> None:
    bundle = bundle_for(sample_case)
    target = bundle["review"]["questions"][0]
    with pytest.raises(ConfirmError, match="未通过校验"):
        confirm_bundle(bundle, question_edits={target["question_id"]: "这项需要复查"})


def test_confirm_rejects_unknown_question_id(sample_case: dict[str, Any], isolated_db) -> None:
    bundle = bundle_for(sample_case)
    with pytest.raises(ConfirmError, match="不存在的问题编号"):
        confirm_bundle(bundle, question_edits={"Q404": "这项要怎么问？"})


def test_export_markdown_and_json(sample_case: dict[str, Any], isolated_db, tmp_path: Path) -> None:
    bundle = bundle_for(sample_case)
    record = confirm_bundle(bundle)
    md = tmp_path / "report.md"
    js = tmp_path / "report.json"
    md_result = runner.invoke(
        cli_app, ["export", record["review_id"], "--out", str(md), "--format", "md"]
    )
    json_result = runner.invoke(
        cli_app, ["export", record["review_id"], "--out", str(js), "--format", "json"]
    )
    assert md_result.exit_code == 0, md_result.output
    assert json_result.exit_code == 0, json_result.output
    text = md.read_text(encoding="utf-8")
    for heading in ("异常项一览", "逐项白话解读", "就诊问题单", "边界与免责"):
        assert heading in text
    assert json.loads(js.read_text(encoding="utf-8"))["review_id"] == record["review_id"]


def test_show_and_missing_record(isolated_db) -> None:
    missing = runner.invoke(cli_app, ["show", "no-such-id"])
    assert missing.exit_code == 1


def test_doctor_reports_sample(isolated_db) -> None:
    result = runner.invoke(cli_app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "sample=ok" in result.output


def test_web_home_and_sample(isolated_db) -> None:
    client = TestClient(web_app)
    home = client.get("/")
    assert home.status_code == 200
    assert "体检" in home.text
    sample = client.get("/api/sample")
    assert sample.status_code == 200
    assert sample.json()["synthetic"] is True
    assert client.get("/healthz").json()["status"] == "ok"


def test_web_intake_rejects_invalid(isolated_db) -> None:
    client = TestClient(web_app)
    response = client.post("/api/intake", json={"case_id": "x"})
    assert response.status_code == 422


def test_web_review_requires_model(isolated_db) -> None:
    client = TestClient(web_app)
    payload = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    response = client.post("/api/review", json=payload)
    assert response.status_code == 503


def test_web_review_confirm_export(
    isolated_db, sample_case: dict[str, Any], synthetic_model
) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    synthetic_model(json.dumps(review, ensure_ascii=False))
    client = TestClient(web_app)

    reviewed = client.post("/api/review", json=sample_case)
    assert reviewed.status_code == 200, reviewed.text
    bundle = reviewed.json()
    assert len(bundle["review"]["questions"]) >= 6

    edits = {bundle["review"]["questions"][0]["question_id"]: "按这个说法问医生可以吗？"}
    saved = client.post("/api/confirm", json={"bundle": bundle, "question_edits": edits})
    assert saved.status_code == 200, saved.text
    record = saved.json()
    assert record["edited"] is True

    fetched = client.get(f"/api/reviews/{record['review_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["case_id"] == record["case_id"]

    md = client.get(f"/api/reviews/{record['review_id']}/export.md")
    assert md.status_code == 200
    assert "就诊问题单" in md.text
    export = client.get(f"/api/reviews/{record['review_id']}/export.json")
    assert export.status_code == 200
    assert json.loads(export.text)["review_id"] == record["review_id"]


def test_web_confirm_rejects_tampered_bundle(
    isolated_db, sample_case: dict[str, Any]
) -> None:
    client = TestClient(web_app)
    bundle = bundle_for(sample_case)
    bundle["review"]["summary"] = bundle["review"]["summary"] + "补充一句说明。"
    response = client.post("/api/confirm", json={"bundle": bundle, "question_edits": {}})
    assert response.status_code == 422
    assert "哈希不一致" in response.json()["detail"]


def test_review_case_uses_runtime_model(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    server = synthetic_model(json.dumps(build_review(draft), ensure_ascii=False))
    bundle = review_case(sample_case)
    assert bundle["status"] == "review_ready"
    assert server.requests
    system_prompt = server.requests[0]["messages"][0]["content"]
    assert "不能改写" in system_prompt
    assert "诊断" in system_prompt


def test_write_synthetic_evidence(
    isolated_db, sample_case: dict[str, Any], synthetic_model
) -> None:
    """CI 用：把一次真实 HTTP 往返 + 确认的摘要落到证据文件。"""
    target = os.getenv("CHECKUP_READER_SYNTHETIC_EVIDENCE")
    if not target:
        return
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model(json.dumps(review, ensure_ascii=False))
    bundle = review_case(sample_case)
    record = confirm_bundle(bundle)
    evidence = {
        "case_id": record["case_id"],
        "synthetic": record["synthetic"],
        "review_id": record["review_id"],
        "input_sha256": record["input_sha256"],
        "hard_facts_sha256": record["hard_facts_sha256"],
        "model_output_sha256": record["model_output_sha256"],
        "final_output_sha256": record["final_output_sha256"],
        "model": record["model_run"]["model"],
        "provider": record["model_run"]["provider"],
        "model_run_status": record["model_run"]["status"],
        "transport": "synthetic-http-local",
        "http_requests": len(server.requests),
        "counts": record["hard_facts"]["counts"],
        "question_count": len(record["review"]["questions"]),
        "covered_topic_ids": record["covered_topic_ids"],
        "critical_candidate_ids": record["critical_candidate_ids"],
        "config_sha256": "synthetic-not-a-real-key",
        "notice": "合成端点证据，不代表真实模型效果，也不含任何真实密钥。",
    }
    Path(target).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
