"""运行时模型调用与严格输出门禁。"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from checkup_reader.domain.analysis import DEPARTMENTS, sha256_value

MIN_QUESTIONS = 6
MAX_QUESTIONS = 10
MIN_MEANING = 10
MAX_MEANING = 90
MAX_EXPLANATION = 140
MIN_EXPLANATION = 20
MAX_SUMMARY = 300
MIN_SUMMARY = 30

NUMBER_PATTERN = re.compile(r"[-+]?\d+(?:\.\d+)?")

# 诊断断言：模型只描述“偏离”，不得下疾病结论。
DIAGNOSIS_WORDS = (
    "确诊",
    "患有",
    "说明你有",
    "可以诊断为",
    "提示你已",
    "属于",
    "就是",
    "肯定是",
)
# 治疗处置：本单只生成问诊问题，不给建议。
ADVICE_WORDS = (
    "服用",
    "口服",
    "停药",
    "换药",
    "加量",
    "减量",
    "开药",
    "处方",
    "吃点",
    "买点",
    "打针",
    "手术",
    "治疗方案",
)
# 面向非专业读者，禁止恐吓性断言。
ALARM_WORDS = ("癌", "肿瘤", "恶性", "坏死", "衰竭", "猝死", "危急值", "马上住院")
# 反向误导：不得把异常说成没问题。
DISMISS_WORDS = ("没有问题", "不用担心", "无需处理", "不必管", "完全正常", "一切正常")

QUESTION_KEYS = {
    "question_id",
    "topic_id",
    "question_text",
    "why_ask",
    "ask_department",
    "priority",
}
PLAIN_KEYS = {"item_id", "deviation_band", "meaning"}
COMBO_KEYS = {"pattern_id", "deviation_band", "explanation", "suggested_department"}
TOP_KEYS = {"summary", "plain_language", "combination_notes", "questions"}


class ModelConfigError(RuntimeError):
    """运行时模型未配置。"""


class ModelCallError(RuntimeError):
    """模型接口失败。"""


class ModelOutputError(ValueError):
    """模型输出违反 schema、覆盖、数值或措辞规则。"""


def _text(value: Any, field: str, *, max_len: int, min_len: int = 1) -> str:
    if not isinstance(value, str):
        raise ModelOutputError(f"{field} 必须是字符串")
    result = value.strip()
    if len(result) < min_len:
        raise ModelOutputError(f"{field} 至少 {min_len} 字")
    if len(result) > max_len:
        raise ModelOutputError(f"{field} 超过 {max_len} 字")
    return result


def _norm(token: str) -> str:
    token = token.strip().lstrip("+")
    if "." in token:
        token = token.rstrip("0").rstrip(".")
    return token


def _collect_numbers(value: Any, bucket: set[str]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        bucket.add(_norm(str(value)))
        return
    if isinstance(value, str):
        for match in NUMBER_PATTERN.finditer(value):
            bucket.add(_norm(match.group(0)))
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, bucket)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, bucket)


def allowed_numbers(draft: dict[str, Any]) -> set[str]:
    """只允许业务事实中的数字；摘要与统计字段不得成为数字白名单。"""
    bucket: set[str] = set()
    facts = {
        key: value
        for key, value in draft["hard_facts"].items()
        if not key.endswith("sha256") and key != "source_refs"
    }
    _collect_numbers(facts, bucket)
    _collect_numbers(draft["candidates"], bucket)
    _collect_numbers(draft["evidence"], bucket)
    for source in draft["source_refs"]:
        _collect_numbers(source["name"], bucket)
        _collect_numbers(source["version"], bucket)
        if source.get("effective_from"):
            _collect_numbers(source["effective_from"], bucket)
    return bucket


def _check_numbers(text: str, allowed: set[str], field: str) -> None:
    for match in NUMBER_PATTERN.finditer(text):
        token = _norm(match.group(0))
        if token not in allowed:
            raise ModelOutputError(f"{field} 出现事实中不存在的数字：{match.group(0)}")


def _check_wording(text: str, field: str, *buckets: tuple[str, ...]) -> None:
    for words in buckets:
        for word in words:
            if word in text:
                raise ModelOutputError(f"{field} 不能出现“{word}”")


def _check_all(
    text: str, field: str, allowed: set[str], *, phrasing: bool = True
) -> None:
    if phrasing:
        _check_wording(text, field, DIAGNOSIS_WORDS, ADVICE_WORDS, ALARM_WORDS, DISMISS_WORDS)
    _check_numbers(text, allowed, field)


def _baseline_band(candidate_map: dict[str, dict[str, Any]], item_id: str) -> str:
    for candidate in candidate_map.values():
        if candidate["kind"] == "item" and candidate["item_id"] == item_id:
            return candidate["band_base"]
    raise ModelOutputError(f"异常项 {item_id} 不在候选中")


def validate_model_output(output: Any, draft: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(output, dict):
        raise ModelOutputError("模型输出必须是 JSON 对象")
    if set(output) != TOP_KEYS:
        raise ModelOutputError(
            "模型输出键必须只有 summary / plain_language / combination_notes / questions"
        )

    allowed = allowed_numbers(draft)
    facts = draft["hard_facts"]
    candidates = draft["candidates"]
    candidate_map = {item["candidate_id"]: item for item in candidates}
    abnormal = list(facts["abnormal_items"])
    patterns = {item["pattern_id"]: item for item in facts["patterns"]}
    topic_map: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        topic = candidate["item_id"] or candidate["pattern_id"]
        topic_map[topic] = candidate

    summary = _text(output["summary"], "summary", max_len=MAX_SUMMARY, min_len=MIN_SUMMARY)
    _check_all(summary, "summary", allowed)

    plain = output["plain_language"]
    if not isinstance(plain, list):
        raise ModelOutputError("plain_language 必须是数组")
    if len(plain) != len(abnormal):
        raise ModelOutputError(
            "plain_language 必须为每个异常项各写一条，应为 "
            f"{len(abnormal)} 条，实际 {len(plain)} 条"
        )
    seen_items: list[str] = []
    for index, entry in enumerate(plain):
        if not isinstance(entry, dict) or set(entry) != PLAIN_KEYS:
            raise ModelOutputError(f"plain_language[{index}] 键必须正好是 {sorted(PLAIN_KEYS)}")
        item_id = _text(entry["item_id"], f"plain_language[{index}].item_id", max_len=20)
        if item_id not in abnormal:
            raise ModelOutputError(f"plain_language 只能解释异常项，收到：{item_id}")
        if item_id in seen_items:
            raise ModelOutputError(f"plain_language 重复解释同一项：{item_id}")
        band = _text(entry["deviation_band"], f"plain_language[{index}].deviation_band", max_len=12)
        baseline = _baseline_band(candidate_map, item_id)
        if band != baseline:
            raise ModelOutputError(
                f"{item_id} 的偏离分档必须等于程序基线 {baseline}，不得下调或改写"
            )
        meaning = _text(
            entry["meaning"], f"plain_language[{index}].meaning",
            max_len=MAX_MEANING, min_len=MIN_MEANING,
        )
        _check_all(meaning, f"plain_language[{index}].meaning", allowed)
        seen_items.append(item_id)
    if set(seen_items) != set(abnormal):
        missing = sorted(set(abnormal) - set(seen_items))
        raise ModelOutputError(f"plain_language 未覆盖异常项：{missing}")

    combos = output["combination_notes"]
    if not isinstance(combos, list):
        raise ModelOutputError("combination_notes 必须是数组")
    if len(combos) != len(patterns):
        raise ModelOutputError(
            "combination_notes 必须覆盖全部命中组合，应为 "
            f"{len(patterns)} 条，实际 {len(combos)} 条"
        )
    seen_patterns: list[str] = []
    for index, entry in enumerate(combos):
        if not isinstance(entry, dict) or set(entry) != COMBO_KEYS:
            raise ModelOutputError(f"combination_notes[{index}] 键必须正好是 {sorted(COMBO_KEYS)}")
        pattern_id = _text(
            entry["pattern_id"], f"combination_notes[{index}].pattern_id", max_len=10
        )
        if pattern_id not in patterns:
            raise ModelOutputError(f"combination_notes 引用了未命中的组合：{pattern_id}")
        if pattern_id in seen_patterns:
            raise ModelOutputError(f"combination_notes 重复说明同一组合：{pattern_id}")
        band = _text(
            entry["deviation_band"], f"combination_notes[{index}].deviation_band", max_len=12
        )
        if band != patterns[pattern_id]["band"]:
            raise ModelOutputError(
                f"{pattern_id} 的分档必须等于程序基线 {patterns[pattern_id]['band']}"
            )
        explanation = _text(
            entry["explanation"], f"combination_notes[{index}].explanation",
            max_len=MAX_EXPLANATION, min_len=MIN_EXPLANATION,
        )
        _check_all(explanation, f"combination_notes[{index}].explanation", allowed)
        department = _text(
            entry["suggested_department"], f"combination_notes[{index}].suggested_department",
            max_len=20,
        )
        allowed_departments = patterns[pattern_id]["allowed_departments"]
        if department not in allowed_departments:
            raise ModelOutputError(
                f"{pattern_id} 的建议科室必须是 {'/'.join(allowed_departments)} 之一"
            )
        seen_patterns.append(pattern_id)

    questions = output["questions"]
    if not isinstance(questions, list) or not (MIN_QUESTIONS <= len(questions) <= MAX_QUESTIONS):
        raise ModelOutputError(f"questions 必须是 {MIN_QUESTIONS}-{MAX_QUESTIONS} 条")
    seen_question_ids: list[str] = []
    priorities: list[int] = []
    covered_topics: set[str] = set()
    for index, entry in enumerate(questions):
        if not isinstance(entry, dict) or set(entry) != QUESTION_KEYS:
            raise ModelOutputError(f"questions[{index}] 键必须正好是 {sorted(QUESTION_KEYS)}")
        question_id = _text(entry["question_id"], f"questions[{index}].question_id", max_len=12)
        if question_id in seen_question_ids:
            raise ModelOutputError(f"question_id 重复：{question_id}")
        topic_id = _text(entry["topic_id"], f"questions[{index}].topic_id", max_len=20)
        if topic_id not in topic_map:
            raise ModelOutputError(f"问题只能挂在已命中项或组合上，收到：{topic_id}")
        text = _text(entry["question_text"], f"questions[{index}].question_text", max_len=80)
        if len(text) < 8:
            raise ModelOutputError(f"questions[{index}].question_text 至少 8 字")
        if not text.endswith(("？", "?")):
            raise ModelOutputError(f"questions[{index}].question_text 必须是问句")
        why = _text(entry["why_ask"], f"questions[{index}].why_ask", max_len=60)
        department = _text(
            entry["ask_department"], f"questions[{index}].ask_department", max_len=20
        )
        if department not in DEPARTMENTS:
            raise ModelOutputError(f"questions[{index}].ask_department 不在科室白名单内")
        priority = entry["priority"]
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ModelOutputError(f"questions[{index}].priority 必须是整数")
        _check_all(text, f"questions[{index}].question_text", allowed)
        _check_all(why, f"questions[{index}].why_ask", allowed)
        seen_question_ids.append(question_id)
        priorities.append(priority)
        covered_topics.add(topic_id)

    if priorities != list(range(1, len(questions) + 1)):
        raise ModelOutputError("priority 必须从 1 开始连续升序且不重复")

    critical_topics = set()
    for candidate_id in draft["critical_candidate_ids"]:
        candidate = candidate_map[candidate_id]
        critical_topics.add(candidate["item_id"] or candidate["pattern_id"])
    missing = sorted(critical_topics - covered_topics)
    if missing:
        raise ModelOutputError(f"重点项未被问诊问题覆盖：{missing}")

    return {
        "summary": summary,
        "plain_language": plain,
        "combination_notes": combos,
        "questions": questions,
    }


PLANNER_SYSTEM = (
    "你是体检报告解读助手的规划器。每一轮只能输出一个 JSON 决策："
    '{"action":"tool","tool":"工具名","args":{...},"reason":"为什么查"} 或 '
    '{"action":"final","output":{...},"reason":"为什么可以收口"}。'
    "只读工具返回的是程序已算好的硬事实、候选、证据或来源，不得改写、不得新增候选、不得下调分档。"
    "最多 5 轮；给出 final 之前必须至少成功调用一次工具；工具返回错误时改查其他工具。"
    "final 的 output 必须严格符合：summary（30-300 字）、plain_language（每个异常项一条，"
    "deviation_band 等于该候选 band_base）、combination_notes（每个命中组合一条，"
    "deviation_band 等于组合 band，suggested_department 在该组合 allowed_departments 内）、"
    "questions（6-10 条，topic_id 只能挂在已命中项或组合上，priority 从 1 连续升序）。"
    "禁止诊断、治疗用药建议、恐吓词与“没问题”式否定；所有数字逐字来自事实。只输出 JSON。"
)


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def chat_json(
    messages: list[dict[str, str]],
    *,
    config: dict[str, str] | None = None,
    retries: int = 0,
) -> dict[str, Any]:
    """One JSON chat call; planner and probe share it."""
    config = config or model_config()
    payload = {
        "model": config["model"],
        "messages": messages,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    endpoint = _endpoint(config["base_url"])
    attempts = retries + 1
    for attempt in range(attempts):
        request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=float(config["timeout"])) as response:
                raw = response.read()
            break
        except urllib.error.HTTPError as exc:
            raise ModelCallError(f"模型接口返回 HTTP 错误：{exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt + 1 >= attempts:
                raise ModelCallError(f"模型接口网络错误：{exc}") from exc
            time.sleep(0.5 * (attempt + 1))
    try:
        envelope = json.loads(raw.decode("utf-8"))
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ModelCallError("模型响应外壳不合法") from exc
    if not isinstance(content, str):
        raise ModelCallError("模型消息体必须是 JSON 字符串")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"模型输出不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ModelOutputError("模型输出必须是 JSON 对象")
    return parsed


def probe_model() -> dict[str, Any]:
    config = model_config()
    started = time.monotonic()
    try:
        chat_json(
            [{"role": "user", "content": "只回复 {\"status\":\"ok\"} 的 JSON。"}],
            config=config,
        )
    except (ModelCallError, ModelOutputError) as exc:
        return {"status": "failed", "detail": str(exc), "model": config["model"]}
    return {
        "status": "ok",
        "model": config["model"],
        "host": urlparse(config["base_url"]).netloc,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _trace_view(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    view = []
    for item in trace[-4:]:
        observation = item.get("observation")
        if isinstance(observation, dict):
            text = json.dumps(observation, ensure_ascii=False, separators=(",", ":"))
            if len(text) > 1600:
                observation = {"truncated": text[:1600]}
        view.append(
            {
                "step": item.get("step"),
                "action": item.get("action"),
                "tool": item.get("tool"),
                "args": item.get("args"),
                "reason": item.get("reason"),
                "ok": item.get("ok"),
                "error": item.get("error"),
                "observation": observation,
                "observation_sha256": item.get("observation_sha256"),
            }
        )
    return view


def planner_messages(draft: dict[str, Any], state: dict[str, Any]) -> list[dict[str, str]]:
    payload = {
        "task": draft["model_task"],
        "artifact_kind": draft["artifact_kind"],
        "counts": draft["hard_facts"]["counts"],
        "abnormal_items": draft["hard_facts"]["abnormal_items"],
        "patterns": [
            {
                "pattern_id": p["pattern_id"],
                "name": p["name"],
                "band": p["band"],
                "allowed_departments": p["allowed_departments"],
            }
            for p in draft["hard_facts"]["patterns"]
        ],
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "step": state["step"],
        "tools": state["tools"],
        "trace": _trace_view(state["trace"]),
        "departments": list(DEPARTMENTS),
    }
    return [
        {"role": "system", "content": PLANNER_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def model_config() -> dict[str, str]:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not base_url or not model:
        raise ModelConfigError("未配置运行时模型：LLM_BASE_URL 与 LLM_MODEL 必填")
    timeout_raw = os.getenv("LLM_TIMEOUT", "60").strip()
    try:
        timeout = float(timeout_raw)
    except ValueError as exc:
        raise ModelConfigError("LLM_TIMEOUT 必须是数字") from exc
    if timeout <= 0:
        raise ModelConfigError("LLM_TIMEOUT 必须大于 0")
    return {
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "timeout": str(timeout),
    }


def model_status() -> dict[str, Any]:
    try:
        config = model_config()
    except ModelConfigError as exc:
        return {"configured": False, "reason": str(exc), "model": None}
    return {
        "configured": True,
        "reason": None,
        "model": config["model"],
        "host": urlparse(config["base_url"]).netloc,
    }


def build_messages(draft: dict[str, Any]) -> list[dict[str, str]]:
    system = (
        "你是体检报告解读助手，服务对象是没有医学背景的受检者本人。"
        "程序已经按参考区间算出每项的高/低、偏离幅度、分档、异常聚类与组合线索，"
        "这些数值和分档是事实，你不能改写、不能下调分档、不能新增或删除项目。"
        "你只做三件事：用白话解释每个异常项偏高或偏低一般意味着什么；"
        "解释每组异常组合为什么要一起看、该带上什么信息去问医生；"
        "生成受检者可以直接拿去问医生的问题单。"
        "严格禁止：诊断或暗示具体疾病（不说确诊/患有/就是某病）、"
        "给治疗或用药建议（不说服药/停药/加减量/手术）、"
        "使用恐吓性表述（不用癌/肿瘤/恶性/衰竭等词）、"
        "把异常说成没问题。所有数字必须逐字来自给定事实，不得自行计算或编造。"
        "输出严格 JSON，键必须是 summary、plain_language、combination_notes、questions。"
        "summary 为 30-300 字总述，说明本单能做什么、不能做什么。"
        "plain_language 每个异常项一条：item_id、deviation_band（必须等于该候选的 band_base）、"
        "meaning（10-90 字白话）。"
        "combination_notes 每个命中组合一条：pattern_id、deviation_band（等于该组合 band）、"
        "explanation（20-140 字）、suggested_department（必须是该组合 allowed_departments 内）。"
        "questions 6-10 条：question_id、topic_id（必须是已命中项的 item_id 或组合的 pattern_id）、"
        "question_text（8-80 字，以问号结尾）、why_ask（<=60 字）、"
        "ask_department（科室白名单内）、priority（从 1 连续升序）。"
        "每个重点候选至少被一条问题覆盖。只输出 JSON，不要 Markdown。"
    )
    payload = {
        "task": draft["model_task"],
        "artifact_kind": draft["artifact_kind"],
        "hard_facts": draft["hard_facts"],
        "candidates": draft["candidates"],
        "evidence": draft["evidence"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "departments": list(DEPARTMENTS),
        "notice": draft["notice"],
    }
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def run_model(draft: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    config = model_config()
    base = config["base_url"].rstrip("/")
    endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": config["model"],
        "messages": build_messages(draft),
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    run_id = str(uuid.uuid4())
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=float(config["timeout"])) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise ModelCallError(f"模型接口返回 HTTP 错误：{exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelCallError(f"模型接口网络错误：{exc}") from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)
    try:
        envelope = json.loads(raw.decode("utf-8"))
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ModelCallError("模型响应外壳不合法") from exc
    if not isinstance(content, str):
        raise ModelCallError("模型消息体必须是 JSON 字符串")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"模型输出不是合法 JSON：{exc}") from exc
    review = validate_model_output(parsed, draft)
    run = {
        "run_id": run_id,
        "provider": "openai-compatible",
        "model": config["model"],
        "host": urlparse(endpoint).netloc,
        "endpoint_path": urlparse(endpoint).path,
        "temperature": 0,
        "response_format": "json_object",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": elapsed_ms,
        "request_sha256": sha256_value(payload),
        "output_sha256": sha256_value(review),
        "status": "validated",
    }
    return review, run
