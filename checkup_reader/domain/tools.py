"""Read-only tool registry over deterministic checkup facts and candidates."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

TOOL_VERSION = "1.0"
TOOL_STEP_LIMIT = 5


class ToolError(ValueError):
    """A tool name, argument or selection is invalid."""


class ToolNotFoundError(ToolError):
    """The requested tool is not registered."""


class ToolArgumentError(ToolError):
    """The arguments do not match the tool contract."""


def _sha(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_str(args: dict[str, Any], key: str) -> str:
    if key not in args:
        raise ToolArgumentError(f"missing argument: {key}")
    value = args[key]
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"argument {key} must be a non-empty string")
    return value.strip()


def _require_one(args: dict[str, Any], keys: tuple[str, ...]) -> None:
    extra = [key for key in args if key not in keys]
    if extra:
        raise ToolArgumentError(f"unexpected arguments: {sorted(extra)}")


class ToolRegistry:
    def __init__(self, draft: dict[str, Any], case: dict[str, Any]) -> None:
        self.draft = draft
        self.case = case
        self.facts = draft["hard_facts"]
        self._tools: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
            "case_profile": (
                "报告与判读概况：案号、标题、报告日期、年龄性别、项目总数、异常数、无法判读数、命中组合数与重点候选",
                self._case_profile,
            ),
            "patient_profile": (
                "年龄、性别、体重指数、妊娠、吸烟饮酒、已知病史、家族史、症状与用药",
                self._patient_profile,
            ),
            "item_detail": (
                "按项目编号读取名称、类别、数值、单位、参考区间、高低、偏离量、偏离百分比、分档与是否近边界",
                self._item_detail,
            ),
            "pattern_detail": (
                "按组合编号读取组合名称、命中项、命中数、分档、可建议科室与理由",
                self._pattern_detail,
            ),
            "candidate_detail": (
                "按候选编号读取类型、标签、分档、事实、允许证据与可建议科室",
                self._candidate_detail,
            ),
            "evidence_lookup": (
                "按 E 编号读取证据类型、引用对象与原文",
                self._evidence_lookup,
            ),
            "source_lookup": (
                "按序号读取参考区间来源名称、版本与生效日",
                self._source_lookup,
            ),
        }

    @property
    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "description": desc}
            for name, (desc, _) in sorted(self._tools.items())
        ]

    def call(self, name: Any, args: Any) -> dict[str, Any]:
        if not isinstance(name, str) or name not in self._tools:
            raise ToolNotFoundError(f"unknown tool: {name!r}")
        if not isinstance(args, dict):
            raise ToolArgumentError("arguments must be an object")
        _, handler = self._tools[name]
        observation = handler(args)
        return {
            "tool": name,
            "args": args,
            "observation": observation,
            "observation_sha256": _sha(observation),
        }

    def _case_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        _require_one(args, ())
        facts = self.facts
        return {
            "case_id": facts["case_id"],
            "title": facts["title"],
            "report_date": facts["report_date"],
            "synthetic": facts["synthetic"],
            "patient": {
                "age_years": facts["patient"]["age_years"],
                "sex": facts["patient"]["sex"],
                "bmi": facts["patient"]["bmi"],
                "pregnancy": facts["patient"]["pregnancy"],
            },
            "counts": facts["counts"],
            "critical_candidate_ids": self.draft["critical_candidate_ids"],
            "candidate_count": len(self.draft["candidates"]),
            "source_count": len(facts["source_refs"]),
        }

    def _patient_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        _require_one(args, ())
        return dict(self.facts["patient"])

    def _item_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        item_id = _require_str(args, "item_id")
        _require_one(args, ("item_id",))
        for item in self.facts["items"]:
            if item["item_id"] == item_id:
                return {
                    "item_id": item["item_id"],
                    "name": item["name"],
                    "category": item["category"],
                    "value": item["value"],
                    "unit": item["unit"],
                    "ref_low": item["ref_low"],
                    "ref_high": item["ref_high"],
                    "ref_text": item["ref_text"],
                    "status": item["status"],
                    "deviation": item["deviation"],
                    "deviation_pct": item["deviation_pct"],
                    "band": item["band"],
                    "near_boundary": item["near_boundary"],
                    "reason": item["reason"],
                }
        raise ToolArgumentError(f"unknown item: {item_id}")

    def _pattern_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        pattern_id = _require_str(args, "pattern_id")
        _require_one(args, ("pattern_id",))
        for pattern in self.facts["patterns"]:
            if pattern["pattern_id"] == pattern_id:
                return {
                    "pattern_id": pattern["pattern_id"],
                    "name": pattern["name"],
                    "category": pattern["category"],
                    "matched_items": pattern["matched_items"],
                    "match_count": pattern["match_count"],
                    "min_hits": pattern["min_hits"],
                    "band": pattern["band"],
                    "allowed_departments": pattern["allowed_departments"],
                    "rationale": pattern["rationale"],
                }
        raise ToolArgumentError(f"pattern not triggered or unknown: {pattern_id}")

    def _candidate_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        candidate_id = _require_str(args, "candidate_id")
        _require_one(args, ("candidate_id",))
        for item in self.draft["candidates"]:
            if item["candidate_id"] == candidate_id:
                return {
                    "candidate_id": item["candidate_id"],
                    "kind": item["kind"],
                    "item_id": item["item_id"],
                    "pattern_id": item["pattern_id"],
                    "label": item["label"],
                    "band": item["band"],
                    "band_base": item["band_base"],
                    "critical": item["critical"],
                    "facts": item["facts"],
                    "allowed_evidence_ids": item["allowed_evidence_ids"],
                    "allowed_departments": item["allowed_departments"],
                }
        raise ToolArgumentError(f"candidate not triggered or unknown: {candidate_id}")

    def _evidence_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        evidence_id = _require_str(args, "evidence_id")
        _require_one(args, ("evidence_id",))
        for item in self.draft["evidence"]:
            if item["evidence_id"] == evidence_id:
                return dict(item)
        raise ToolArgumentError(f"unknown evidence id: {evidence_id}")

    def _source_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        index = _require_str(args, "source_id")
        _require_one(args, ("source_id",))
        if not index.startswith("S") or not index[1:].isdigit():
            raise ToolArgumentError("source_id must look like S1")
        position = int(index[1:]) - 1
        sources = self.facts["source_refs"]
        if position < 0 or position >= len(sources):
            raise ToolArgumentError(f"unknown source: {index}")
        source = sources[position]
        return {"source_id": index, **source}
