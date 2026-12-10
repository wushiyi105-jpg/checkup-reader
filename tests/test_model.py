"""模型输出门禁与运行时调用测试。"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from checkup_reader.domain.analysis import build_draft, sha256_value
from checkup_reader.domain.model import (
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    model_config,
    model_status,
    run_model,
    validate_model_output,
)
from tests.conftest import build_review


def make_broken(draft: dict[str, Any], mutate) -> dict[str, Any]:
    review = copy.deepcopy(build_review(draft))
    mutate(review)
    return review


def first_question(review: dict[str, Any], topic: str) -> dict[str, Any]:
    return [entry for entry in review["questions"] if entry["topic_id"] == topic][0]


def test_valid_review_passes(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    assert set(review) == {"summary", "plain_language", "combination_notes", "questions"}
    assert validate_model_output(review, draft) == review


def test_extra_top_level_key(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(verdict="正常"))
    with pytest.raises(ModelOutputError, match="键必须只有"):
        validate_model_output(broken, draft)


def test_summary_too_short(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(summary="一切正常"))
    with pytest.raises(ModelOutputError, match="至少"):
        validate_model_output(broken, draft)


def test_summary_with_dismiss_word(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(
        draft,
        lambda review: review.update(summary=review["summary"] + "总体一切正常，不用担心。"),
    )
    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(broken, draft)


def test_plain_language_missing_item(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["plain_language"].pop())
    with pytest.raises(ModelOutputError, match="应为 12 条"):
        validate_model_output(broken, draft)


def test_plain_language_covers_normal_item(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][0]["item_id"] = "L03"

    with pytest.raises(ModelOutputError, match="只能解释异常项"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_plain_language_duplicate_item(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][1]["item_id"] = review["plain_language"][0]["item_id"]

    with pytest.raises(ModelOutputError, match="重复解释"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_band_downgrade_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        index = [entry["item_id"] for entry in review["plain_language"]].index("L05")
        review["plain_language"][index]["deviation_band"] = "mild"

    with pytest.raises(ModelOutputError, match="必须等于程序基线"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_combination_band_downgrade_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        index = [entry["pattern_id"] for entry in review["combination_notes"]].index("P2")
        review["combination_notes"][index]["deviation_band"] = "low"

    with pytest.raises(ModelOutputError, match="分档必须等于程序基线"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_diagnosis_word_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][0]["meaning"] = "这项偏高说明你已经确诊脂肪肝，需要重视。"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_advice_word_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][0]["meaning"] = "这项偏高可以服用降脂药，先吃两周再复查。"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_alarm_word_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][0]["meaning"] = "这项偏高提示可能有肿瘤风险，需要马上处理。"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_fabricated_number_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["plain_language"][0]["meaning"] = "这项偏高的比例大约是 88.8%，需要注意。"

    with pytest.raises(ModelOutputError, match="不存在的数字"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_combination_missing(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["combination_notes"].pop())
    with pytest.raises(ModelOutputError, match="应为 6 条"):
        validate_model_output(broken, draft)


def test_combination_unknown_pattern(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["combination_notes"][0]["pattern_id"] = "P9"

    with pytest.raises(ModelOutputError, match="未命中的组合"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_combination_department_outside_whitelist(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["combination_notes"][0]["suggested_department"] = "营养科"

    with pytest.raises(ModelOutputError, match="建议科室必须是"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_too_few_questions(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(questions=review["questions"][:5]))
    with pytest.raises(ModelOutputError, match="6-10 条"):
        validate_model_output(broken, draft)


def test_too_many_questions(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        size = len(review["questions"])
        for offset in (1, 2):
            extra = copy.deepcopy(review["questions"][0])
            extra["question_id"] = f"Q9{offset}"
            extra["priority"] = size + offset
            review["questions"].append(extra)

    with pytest.raises(ModelOutputError, match="6-10 条"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_question_without_question_mark(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][0]["question_text"] = "这项指标需要复查一下"

    with pytest.raises(ModelOutputError, match="必须是问句"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_question_topic_not_hit(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][0]["topic_id"] = "L03"

    with pytest.raises(ModelOutputError, match="只能挂在已命中项"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_question_department_outside_whitelist(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][0]["ask_department"] = "网络问诊"

    with pytest.raises(ModelOutputError, match="科室白名单"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_priority_must_be_contiguous(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][1]["priority"] = 1

    with pytest.raises(ModelOutputError, match="priority"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_critical_topic_must_be_covered(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        first_question(review, "L05")["topic_id"] = "P1"

    with pytest.raises(ModelOutputError, match="未被问诊问题覆盖"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_question_with_medication_advice(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][0]["question_text"] = "这项偏高要不要停药观察一段时间？"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_why_ask_number_must_be_traceable(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["questions"][0]["why_ask"] = "这项需要按 77 天的间隔复查。"

    with pytest.raises(ModelOutputError, match="不存在的数字"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_model_config_missing(isolated_db) -> None:
    with pytest.raises(ModelConfigError, match="未配置"):
        model_config()
    status = model_status()
    assert status["configured"] is False
    assert status["model"] is None


def test_model_config_invalid_timeout(isolated_db, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("LLM_TIMEOUT", "abc")
    with pytest.raises(ModelConfigError, match="LLM_TIMEOUT"):
        model_config()


def test_run_model_success(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model(json.dumps(review, ensure_ascii=False))
    result, run = run_model(draft)
    assert result == review
    assert run["status"] == "validated"
    assert run["output_sha256"] == sha256_value(review)
    assert server.requests and server.requests[0]["temperature"] == 0
    assert server.requests[0]["messages"][0]["role"] == "system"


def test_run_model_http_error(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("{}", status=500)
    with pytest.raises(ModelCallError, match="HTTP"):
        run_model(draft)


def test_run_model_bad_envelope(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("{}", envelope=False)
    with pytest.raises(ModelCallError, match="外壳"):
        run_model(draft)


def test_run_model_non_json_content(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("这不是 JSON")
    with pytest.raises(ModelOutputError, match="不是合法 JSON"):
        run_model(draft)


def test_run_model_invalid_output(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    review["plain_language"][0]["deviation_band"] = "mild"
    synthetic_model(json.dumps(review, ensure_ascii=False))
    with pytest.raises(ModelOutputError, match="必须等于程序基线"):
        run_model(draft)
