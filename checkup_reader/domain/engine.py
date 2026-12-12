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
    chat_json,
    model_config,
    planner_messages,
    validate_model_output,
)
from checkup_reader.domain.plan import (
    PlanError,
    PlanStepLimitError,
    explain_trace,
    plan_summary,
    run_plan,
    validate_plan,
)
from checkup_reader.domain.render import render_markdown
from checkup_reader.domain.store import ReviewStore
from checkup_reader.domain.tools import TOOL_STEP_LIMIT, TOOL_VERSION, ToolRegistry

__all__ = [
    "ARTIFACT_KIND",
    "MODEL_TASK",
    "CaseValidationError",
    "ConfirmError",
    "ModelCallError",
    "ModelConfigError",
    "ModelOutputError",
    "PlanError",
    "PlanStepLimitError",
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
    "run_agent_review",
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


def run_agent_review(case: dict[str, Any], decide: Any = None) -> dict[str, Any]:
    """Runtime model must query read-only tools before writing the reading and questions."""
    draft = build_facts_draft(case)
    config = model_config()
    if decide is None:

        def decide(state: dict[str, Any], trace: list[dict[str, Any]]) -> dict[str, Any]:
            return chat_json(planner_messages(draft, state), config=config)

    review, trace = run_plan(draft, case, decide)
    summary = plan_summary(trace)
    summary["output_sha256"] = sha256_value(review)
    capabilities = {
        "judgement": {
            "where": (
                "plain_language 覆盖每个异常项、分档等于基线；"
                "combination_notes 只解释已命中组合"
            ),
            "evidence": "abnormal_items + patterns + critical_candidate_ids",
        },
        "explanation": {
            "where": "explanation 逐步说明查了哪个工具、看到什么、为何如此解读",
            "step_count": len(trace),
        },
        "generation": {
            "where": "summary + plain_language + combination_notes + questions 中文成文",
            "points": len(review["questions"]),
            "departments": sorted(
                {question["ask_department"] for question in review["questions"]}
            ),
        },
        "planning": {
            "where": "run_plan 的 tool-or-final 协议",
            "tool_version": TOOL_VERSION,
            "step_limit": TOOL_STEP_LIMIT,
            "tool_calls": summary["tool_calls"],
        },
    }
    probe_state = {"step": 1, "tools": ToolRegistry(draft, case).describe(), "trace": []}
    run_id = str(uuid.uuid4())
    model_run = {
        "run_id": run_id,
        "provider": "openai-compatible",
        "model": config["model"],
        "host": request_host(config),
        "temperature": 0,
        "response_format": "json_object",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "request_sha256": sha256_value(planner_messages(draft, probe_state)),
        "output_sha256": summary["output_sha256"],
        "status": "validated",
        "decisions": len(trace),
    }
    return {
        "bundle_version": "0.3",
        "stage": "agent",
        "status": "review_ready",
        "case": copy.deepcopy(case),
        "draft": draft,
        "review": review,
        "explanation": explain_trace(trace),
        "plan": {"trace": trace, "summary": summary},
        "capabilities": capabilities,
        "model_run": model_run,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": summary["output_sha256"],
        "edited": False,
        "notice": (
            "这是待确认的异常解读与就诊问题单草稿；问题文本可按自己的说法修改，"
            "修改后仍要通过问句、长度、数字与措辞校验才能确认保存。"
        ),
    }


def request_host(config: dict[str, str]) -> str:
    from urllib.parse import urlparse

    endpoint = _endpoint(config["base_url"])
    return urlparse(endpoint).netloc


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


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

    plan_doc = None
    if bundle.get("stage") == "agent" or "plan" in bundle:
        plan_doc = bundle.get("plan")
        if not isinstance(plan_doc, dict) or not isinstance(plan_doc.get("trace"), list):
            raise ConfirmError("agent bundle must carry plan.trace")
        try:
            validate_plan(plan_doc["trace"], bundle["review"], rebuilt)
        except (PlanError, ModelOutputError) as exc:
            raise ConfirmError(f"plan validation failed: {exc}") from exc
        summary = plan_doc.get("summary")
        if not isinstance(summary, dict) or summary.get("output_sha256") != model_sha:
            raise ConfirmError("plan summary output_sha256 does not match review")
        if not isinstance(bundle.get("capabilities"), dict) or not bundle["capabilities"]:
            raise ConfirmError("agent bundle must carry capabilities")
        registry = ToolRegistry(rebuilt, case)
        for step in plan_doc["trace"]:
            if not isinstance(step, dict) or step.get("action") != "tool" or not step.get("ok"):
                continue
            try:
                replayed = registry.call(step["tool"], step["args"])
            except Exception as exc:  # noqa: BLE001
                raise ConfirmError(f"plan tool replay failed: {exc}") from exc
            if replayed["observation_sha256"] != step.get("observation_sha256"):
                raise ConfirmError("plan observation_sha256 does not match replayed tool result")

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
    if plan_doc is not None:
        record["stage"] = "agent"
        record["plan"] = plan_doc
        record["capabilities"] = bundle["capabilities"]
        record["explanation"] = str(bundle.get("explanation", ""))
    return (store or ReviewStore()).save(record)


def export_json(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_markdown(record: dict[str, Any]) -> str:
    return render_markdown(record)
