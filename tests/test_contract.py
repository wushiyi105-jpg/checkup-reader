"""契约测试：输入校验、参考区间判读、分档、聚类、组合线索与候选。"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from checkup_reader.domain.analysis import (
    CaseValidationError,
    build_candidates,
    build_draft,
    build_hard_facts,
    canonical_digest,
    validate_case,
)
from tests.conftest import build_review


def make_item(
    item_id: str, name: str, category: str, value: Any, **extra: Any
) -> dict[str, Any]:
    base = {
        "item_id": item_id,
        "name": name,
        "category": category,
        "value": value,
        "unit": "mmol/L",
        "ref_low": 1.0,
        "ref_high": 2.0,
    }
    base.update(extra)
    return base


def small_case(items: list[dict[str, Any]], **patient_extra: Any) -> dict[str, Any]:
    patient = {
        "age_years": 40,
        "sex": "female",
        "height_cm": 165,
        "weight_kg": 55,
        "known_conditions": [],
        "family_history": [],
        "current_symptoms": [],
        "medications": [],
    }
    patient.update(patient_extra)
    return {
        "case_id": "case-small",
        "title": "小样例",
        "report_date": "2026-11-01",
        "synthetic": True,
        "patient": patient,
        "items": items,
        "sources": [{"name": "合成库", "version": "v1"}],
    }


def test_sample_counts(sample_case: dict[str, Any]) -> None:
    facts = build_hard_facts(sample_case)
    assert facts["counts"]["items_total"] == 23
    assert facts["counts"]["items_readable"] == 22
    assert facts["counts"]["items_abnormal"] == 12
    assert facts["counts"]["items_unreadable"] == 1
    assert facts["counts"]["patterns_hit"] == 6
    assert facts["unreadable"][0]["item_id"] == "L23"


def test_sample_bands_and_flags(sample_case: dict[str, Any]) -> None:
    facts = build_hard_facts(sample_case)
    band = {entry["item_id"]: entry["band"] for entry in facts["items"]}
    assert band["L05"] == "marked"
    assert band["L01"] == "moderate"
    assert band["L08"] == "mild"
    near = {entry["item_id"]: entry["near_boundary"] for entry in facts["items"]}
    assert near["L08"] is True
    assert near["L05"] is False
    assert set(facts["red_flags"]) == {"L05", "L10", "L17"}
    flag_ids = {flag["flag_id"] for flag in facts["context_flags"]}
    assert {"CF1", "CF2", "CF3", "CF5", "CF8", "CF9"} <= flag_ids


def test_deviation_math() -> None:
    facts = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 3.0)]))
    entry = facts["items"][0]
    assert entry["status"] == "high"
    assert entry["deviation"] == 1.0
    assert entry["deviation_pct"] == 50.0
    assert entry["band"] == "marked"


def test_band_thresholds() -> None:
    mild = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 2.19)]))
    moderate = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 2.5)]))
    marked = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 2.8)]))
    assert mild["items"][0]["band"] == "mild"
    assert moderate["items"][0]["band"] == "moderate"
    assert marked["items"][0]["band"] == "marked"


def test_low_side_deviation() -> None:
    facts = build_hard_facts(small_case([make_item("A1", "血红蛋白", "血常规", 0.5)]))
    entry = facts["items"][0]
    assert entry["status"] == "low"
    assert entry["deviation"] == -0.5
    assert entry["deviation_pct"] == 50.0


def test_near_boundary_inside_range() -> None:
    facts = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 1.02)]))
    entry = facts["items"][0]
    assert entry["status"] == "normal"
    assert entry["near_boundary"] is True
    assert entry["band"] == "normal"


def test_unreadable_reasons() -> None:
    case = small_case(
        [
            make_item("A1", "总胆固醇", "血脂", "阴性"),
            make_item("A2", "血尿酸", "肾功能", 300, unit=""),
            make_item("A3", "铁蛋白", "血常规", 20, ref_low=None, ref_high=None),
        ]
    )
    facts = build_hard_facts(case)
    assert facts["counts"]["items_unreadable"] == 3
    reasons = {entry["item_id"]: entry["reason"] for entry in facts["unreadable"]}
    assert "不是数值" in reasons["A1"]
    assert "单位" in reasons["A2"]
    assert "参考区间" in reasons["A3"]


def test_cluster_co_occurring() -> None:
    case = small_case(
        [
            make_item("A1", "总胆固醇", "血脂", 2.5),
            make_item("A2", "低密度脂蛋白胆固醇", "血脂", 2.6),
            make_item("A3", "甘油三酯", "血脂", 2.6),
        ]
    )
    facts = build_hard_facts(case)
    cluster = [entry for entry in facts["clusters"] if entry["category"] == "血脂"][0]
    assert cluster["abnormal_count"] == 3
    assert cluster["level"] == "cluster"


def test_pattern_requires_min_hits() -> None:
    one = build_hard_facts(small_case([make_item("A1", "总胆固醇", "血脂", 3.0)]))
    assert one["patterns"] == []
    two = small_case(
        [
            make_item("A1", "总胆固醇", "血脂", 3.0),
            make_item("A2", "低密度脂蛋白胆固醇", "血脂", 3.0),
        ]
    )
    assert [p["pattern_id"] for p in build_hard_facts(two)["patterns"]] == ["P1"]


def test_pattern_hits_real_sample(sample_case: dict[str, Any]) -> None:
    facts = build_hard_facts(sample_case)
    hits = {pattern["pattern_id"]: pattern for pattern in facts["patterns"]}
    assert hits["P4"]["match_count"] == 2
    assert hits["P4"]["band"] == "marked"
    assert [m["item_id"] for m in hits["P6"]["matched_items"]] == ["L17", "L18"]


def test_candidates_cover_abnormal_and_critical(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    item_candidates = [c for c in draft["candidates"] if c["kind"] == "item"]
    pattern_candidates = [c for c in draft["candidates"] if c["kind"] == "pattern"]
    assert len(item_candidates) == 12
    assert len(pattern_candidates) == 6
    assert len(draft["critical_candidate_ids"]) == 8
    by_id = {candidate["candidate_id"]: candidate for candidate in draft["candidates"]}
    for candidate_id in draft["critical_candidate_ids"]:
        assert by_id[candidate_id]["critical"] is True


def test_evidence_is_consistent(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    evidence_ids = [entry["evidence_id"] for entry in draft["evidence"]]
    assert len(evidence_ids) == len(set(evidence_ids))
    known = set(evidence_ids)
    for candidate in draft["candidates"]:
        assert candidate["allowed_evidence_ids"], candidate["candidate_id"]
        assert set(candidate["allowed_evidence_ids"]) <= known


def test_digest_changes_with_facts(sample_case: dict[str, Any]) -> None:
    first = build_draft(sample_case)
    second = build_draft(copy.deepcopy(sample_case))
    assert first["input_sha256"] == second["input_sha256"]
    assert first["hard_facts_sha256"] == second["hard_facts_sha256"]
    changed = copy.deepcopy(sample_case)
    changed["items"][0]["value"] = 6.9
    assert build_draft(changed)["hard_facts_sha256"] != first["hard_facts_sha256"]
    assert canonical_digest({"a": 1}) == canonical_digest({"a": 1})


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda case: case.pop("sources"), "sources"),
        (lambda case: case["items"][0].update(item_id="L02"), "重复"),
        (lambda case: case["items"][0].update(ref_low=6.0), "颠倒"),
        (lambda case: case["items"][0].update(category="消化"), "category"),
        (lambda case: case["patient"].update(sex="未知"), "sex"),
        (lambda case: case.update(report_date="2026/11/20"), "report_date"),
        (lambda case: case["patient"].update(age_years=200), "age_years"),
    ],
)
def test_invalid_inputs(sample_case: dict[str, Any], mutate, needle: str) -> None:
    case = copy.deepcopy(sample_case)
    mutate(case)
    with pytest.raises(CaseValidationError) as excinfo:
        validate_case(case)
    assert needle in str(excinfo.value)


def test_empty_items_rejected(sample_case: dict[str, Any]) -> None:
    case = copy.deepcopy(sample_case)
    case["items"] = []
    with pytest.raises(CaseValidationError):
        validate_case(case)


def test_candidates_are_deterministic(sample_case: dict[str, Any]) -> None:
    left = build_candidates(build_hard_facts(sample_case))
    right = build_candidates(build_hard_facts(sample_case))
    assert left == right


def test_review_generator_matches_draft(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    assert len(review["plain_language"]) == 12
    assert len(review["combination_notes"]) == 6
    assert 6 <= len(review["questions"]) <= 10
