"""业务编排：硬事实、模型解读、用户编辑、确认、导出。"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from checkup_reader.domain import model as model_module
from checkup_reader.domain.analysis import (
    ARTIFACT_KIND,
    MODEL_TASK,
    CaseValidationError,
    canonical_digest,
    sha256_value,
)
from checkup_reader.domain.analysis import (
    build_draft as build_facts_draft,
)
from checkup_reader.domain.analysis import (
    load_case as load_case_file,
)
from checkup_reader.domain.model import (
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    validate_model_output,
)
from checkup_reader.domain.render import render_markdown
from checkup_reader.domain.store import ReviewStore

__all__ = [
    "ARTIFACT_KIND",
    "MODEL_TASK",
    "CaseValidationError",
    "ConfirmError",
    "ModelCallError",
    "ModelConfigError",
    "ModelOutputError",
    "apply_question_edits",
    "build_draft",
    "canonical_digest",
    "confirm_bundle",
    "export_json",
    "export_markdown",
    "load_case",
    "load_review_bundle",
    "make_review_bundle",
    "review_case",
]


class ConfirmError(ValueError):
    """问题单无法确认：事实、模型输出或用户编辑不合法。"""


def load_case(path: Path) -> dict[str, Any]:
    return load_case_file(path)


def build_draft(case: dict[str, Any]) -> dict[str, Any]:
    return build_facts_draft(case)


def make_review_bundle(
    case: dict[str, Any], review: dict[str, Any], model_run: dict[str, Any]
) -> dict[str, Any]:
    draft = build_facts_draft(case)
    checked = validate_model_output(review, draft)
    output_sha = sha256_value(checked)
    if model_run.get("output_sha256") != output_sha:
        raise ModelOutputError("model_run.output_sha256 与校验后的模型输出不一致")
    return {
        "bundle_version": "0.2",
        "status": "review_ready",
        "case": copy.deepcopy(case),
        "draft": draft,
        "review": checked,
        "model_run": model_run,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": output_sha,
        "edited": False,
        "notice": (
            "这是待确认的异常解读与就诊问题单草稿；问题文本可按自己的说法修改，"
            "修改后仍要通过问句、长度、数字与措辞校验才能确认保存。"
        ),
    }


def review_case(case: dict[str, Any], *, runner=None) -> dict[str, Any]:
    draft = build_facts_draft(case)
    review, model_run = (runner or model_module.run_model)(draft)
    return make_review_bundle(case, review, model_run)


def load_review_bundle(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfirmError(f"问题单草稿 JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise ConfirmError("问题单草稿根节点必须是对象")
    return data


def _question_index(review: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["question_id"]: item for item in review.get("questions", [])}


def apply_question_edits(
    review: dict[str, Any], edits: dict[str, str] | None
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """只允许改 question_text，返回新 review 与编辑留痕。"""
    if not edits:
        return review, []
    if not isinstance(edits, dict):
        raise ConfirmError("question_edits 必须是问题编号到新文本的对象")
    index = _question_index(review)
    updated = copy.deepcopy(review)
    log: list[dict[str, str]] = []
    for question_id, new_text in edits.items():
        if question_id not in index:
            raise ConfirmError(f"编辑引用了不存在的问题编号：{question_id}")
        if not isinstance(new_text, str) or not new_text.strip():
            raise ConfirmError(f"{question_id} 的新问题文本必须是非空字符串")
        if len(new_text) > 400:
            raise ConfirmError(f"{question_id} 的新问题文本过长")
        for entry in updated["questions"]:
            if entry["question_id"] == question_id:
                before = entry["question_text"]
                entry["question_text"] = new_text.strip()
                log.append(
                    {"question_id": question_id, "before": before, "after": new_text.strip()}
                )
                break
    return updated, log


def _validate_model_run(run: Any) -> dict[str, Any]:
    if not isinstance(run, dict):
        raise ConfirmError("model_run 必须是对象")
    required = ("run_id", "provider", "model", "request_sha256", "output_sha256", "status")
    for field in required:
        if not isinstance(run.get(field), str) or not run[field].strip():
            raise ConfirmError(f"model_run.{field} 必须是非空字符串")
    if run["status"] != "validated":
        raise ConfirmError("model_run.status 必须是 validated")
    return run


def confirm_bundle(
    bundle: dict[str, Any],
    store: ReviewStore | None = None,
    question_edits: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not isinstance(bundle, dict):
        raise ConfirmError("问题单草稿必须是对象")
    if bundle.get("status") != "review_ready":
        raise ConfirmError("问题单草稿 status 必须是 review_ready")
    required = (
        "case",
        "draft",
        "review",
        "model_run",
        "input_sha256",
        "hard_facts_sha256",
        "model_output_sha256",
    )
    for field in required:
        if field not in bundle:
            raise ConfirmError(f"问题单草稿缺少字段：{field}")
    case = bundle["case"]
    if not isinstance(case, dict):
        raise ConfirmError("bundle.case 必须是对象")

    rebuilt = build_facts_draft(case)
    if rebuilt["input_sha256"] != bundle["input_sha256"]:
        raise ConfirmError("重算硬事实后输入哈希不一致")
    if rebuilt["hard_facts_sha256"] != bundle["hard_facts_sha256"]:
        raise ConfirmError("硬事实哈希不一致：确认前报告数值或参考区间已变化")
    if (bundle["draft"] or {}).get("hard_facts_sha256") != rebuilt["hard_facts_sha256"]:
        raise ConfirmError("草稿中的硬事实哈希不一致")

    review = validate_model_output(bundle["review"], rebuilt)
    model_sha = sha256_value(review)
    if bundle["model_output_sha256"] != model_sha:
        raise ConfirmError("模型输出哈希不一致：确认前解读内容已变化")
    run = _validate_model_run(bundle["model_run"])
    if run["output_sha256"] != model_sha:
        raise ConfirmError("model_run.output_sha256 与模型解读内容不一致")

    edited_review, edit_log = apply_question_edits(review, question_edits)
    try:
        final_review = validate_model_output(edited_review, rebuilt)
    except ModelOutputError as exc:
        raise ConfirmError(f"用户改后的问题未通过校验：{exc}") from exc
    final_sha = sha256_value(final_review)

    facts = rebuilt["hard_facts"]
    covered_topics = [item["topic_id"] for item in final_review["questions"]]
    record = {
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "review_id": str(uuid.uuid4()),
        "status": "confirmed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "case_id": facts["case_id"],
        "title": facts["title"],
        "report_date": facts["report_date"],
        "synthetic": facts["synthetic"],
        "input_sha256": rebuilt["input_sha256"],
        "hard_facts_sha256": rebuilt["hard_facts_sha256"],
        "model_output_sha256": model_sha,
        "final_output_sha256": final_sha,
        "edited": bool(edit_log),
        "edited_question_ids": [entry["question_id"] for entry in edit_log],
        "question_edit_log": edit_log,
        "hard_facts": facts,
        "evidence": rebuilt["evidence"],
        "candidates": rebuilt["candidates"],
        "critical_candidate_ids": rebuilt["critical_candidate_ids"],
        "covered_topic_ids": covered_topics,
        "review": final_review,
        "model_review": review if edit_log else None,
        "model_run": run,
        "sources": facts["source_refs"],
        "notice": facts["notice"],
        "boundary": (
            "本单只对给定体检数值做偏离描述、异常聚合与就诊问题整理，"
            "不构成诊断，不替代医生面诊；参考区间以报告标注的来源版本为准。"
        ),
    }
    return (store or ReviewStore()).save(record)


def export_json(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_markdown(record: dict[str, Any]) -> str:
    return render_markdown(record)
