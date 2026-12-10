"""程序侧硬事实：参考区间判读、偏离分档、异常聚类、组合线索与数据缺口。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ARTIFACT_KIND = "异常解读与就诊问题单"
MODEL_TASK = "结合报告上下文解释异常组合并生成用户可编辑的问诊问题"
REQUIRED_FIELDS = ("case_id", "title", "report_date", "patient", "items", "sources")

# 偏离分档阈值：按“超出参考区间边界的相对百分比”划分，不涉及疾病判断。
MILD_PCT = 10.0
MODERATE_PCT = 30.0
NEAR_BOUNDARY_PCT = 5.0

BAND_ORDER = {"info": 1, "low": 2, "medium": 3, "high": 4}
BAND_LABELS = {
    "normal": "参考区间内",
    "mild": "轻度偏离",
    "moderate": "中度偏离",
    "marked": "明显偏离",
    "unreadable": "无法判读",
}
# 分档到关注级别：只描述偏离程度，不表达疾病严重性。
BAND_TO_LEVEL = {"mild": "low", "moderate": "medium", "marked": "high"}

DEPARTMENTS = (
    "健康管理中心",
    "全科医学科",
    "心血管内科",
    "内分泌科",
    "消化内科",
    "肾内科",
    "血液科",
    "甲状腺外科",
    "妇科",
    "呼吸内科",
)

CATEGORIES = ("血脂", "肝功能", "血糖", "肾功能", "血常规", "甲状腺功能", "尿常规", "影像", "其他")

# 组合线索：多项同类指标同向/反向偏离时聚合，只作为“一起复查”的线索，不是诊断。
PATTERNS: tuple[dict[str, Any], ...] = (
    {
        "pattern_id": "P1",
        "name": "血脂多项偏离组合",
        "category": "血脂",
        "requirements": (
            {"item_name": "总胆固醇", "direction": "high"},
            {"item_name": "低密度脂蛋白胆固醇", "direction": "high"},
            {"item_name": "甘油三酯", "direction": "high"},
            {"item_name": "高密度脂蛋白胆固醇", "direction": "low"},
        ),
        "min_hits": 2,
        "allowed_departments": ("心血管内科", "内分泌科", "健康管理中心"),
        "rationale": "多项血脂同时偏离时通常要一起看，具体原因需结合饮食、体重与家族史由医生判断",
    },
    {
        "pattern_id": "P2",
        "name": "肝酶同步升高组合",
        "category": "肝功能",
        "requirements": (
            {"item_name": "丙氨酸氨基转移酶", "direction": "high"},
            {"item_name": "天冬氨酸氨基转移酶", "direction": "high"},
        ),
        "min_hits": 2,
        "allowed_departments": ("消化内科", "全科医学科"),
        "rationale": "两种肝酶同时升高常被一并复查，需结合饮酒、用药与近期感染情况判断",
    },
    {
        "pattern_id": "P3",
        "name": "血糖双指标偏离组合",
        "category": "血糖",
        "requirements": (
            {"item_name": "空腹血糖", "direction": "high"},
            {"item_name": "糖化血红蛋白", "direction": "high"},
        ),
        "min_hits": 2,
        "allowed_departments": ("内分泌科", "健康管理中心"),
        "rationale": "即时血糖与近三个月平均血糖同时偏离时，通常需要一起复核",
    },
    {
        "pattern_id": "P4",
        "name": "尿酸与滤过率组合",
        "category": "肾功能",
        "requirements": (
            {"item_name": "血尿酸", "direction": "high"},
            {"item_name": "估算肾小球滤过率", "direction": "low"},
            {"item_name": "肌酐", "direction": "high"},
        ),
        "min_hits": 2,
        "allowed_departments": ("肾内科", "内分泌科", "全科医学科"),
        "rationale": "尿酸与滤过率同时偏离时常一起评估，需结合饮水、饮食与既往肾病史判断",
    },
    {
        "pattern_id": "P5",
        "name": "贫血相关指标组合",
        "category": "血常规",
        "requirements": (
            {"item_name": "血红蛋白", "direction": "low"},
            {"item_name": "平均红细胞体积", "direction": "low"},
            {"item_name": "铁蛋白", "direction": "low"},
        ),
        "min_hits": 2,
        "allowed_departments": ("血液科", "妇科", "全科医学科"),
        "rationale": "血红蛋白与红细胞大小、铁储备同时偏低时常一并追查，具体原因需医生判断",
    },
    {
        "pattern_id": "P6",
        "name": "甲状腺轴指标组合",
        "category": "甲状腺功能",
        "requirements": (
            {"item_name": "促甲状腺激素", "direction": "high"},
            {"item_name": "游离甲状腺素", "direction": "low"},
        ),
        "min_hits": 2,
        "allowed_departments": ("内分泌科", "甲状腺外科"),
        "rationale": "促甲状腺激素与游离甲状腺素反向偏离时常一起复核，需结合用药与复查间隔判断",
    },
)


class CaseValidationError(ValueError):
    """输入不符合契约。"""


def load_case(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CaseValidationError(f"输入 JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise CaseValidationError("输入根节点必须是 JSON 对象")
    return data


def canonical_digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sha256_value(value: Any) -> str:
    return canonical_digest(value)


def sample_case_path() -> Path:
    """样例路径：包内 examples 优先，其次项目根 examples。"""
    package_root = Path(__file__).resolve().parents[2]
    candidates = (
        package_root / "examples" / "checkup-reader-case.json",
        Path.cwd() / "examples" / "checkup-reader-case.json",
    )
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseValidationError(f"{field} 必须是非空字符串")
    return value.strip()


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CaseValidationError(f"{field} 必须是数值")
    return float(value)


def _optional_number(value: Any, field: str) -> float | None:
    if value is None:
        return None
    return _number(value, field)


def _string_items(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise CaseValidationError(f"{field} 必须是数组")
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(_text(item, f"{field}[{index}]"))
    return result


def validate_case(case: dict[str, Any]) -> None:
    for field in REQUIRED_FIELDS:
        if field not in case:
            raise CaseValidationError(f"缺少字段：{field}")
    _text(case["case_id"], "case_id")
    _text(case["title"], "title")
    report_date = _text(case["report_date"], "report_date")
    if len(report_date) != 10 or report_date[4] != "-" or report_date[7] != "-":
        raise CaseValidationError("report_date 必须是 YYYY-MM-DD")

    patient = case["patient"]
    if not isinstance(patient, dict):
        raise CaseValidationError("patient 必须是对象")
    age = _number(patient.get("age_years"), "patient.age_years")
    if not (0 <= age <= 130):
        raise CaseValidationError("patient.age_years 超出合理范围")
    sex = _text(patient.get("sex"), "patient.sex")
    if sex not in ("female", "male", "other"):
        raise CaseValidationError("patient.sex 必须是 female/male/other")
    for field in ("height_cm", "weight_kg"):
        if patient.get(field) is not None:
            value = _number(patient[field], f"patient.{field}")
            if value <= 0:
                raise CaseValidationError(f"patient.{field} 必须大于 0")
    _string_items(patient.get("known_conditions"), "patient.known_conditions")
    _string_items(patient.get("family_history"), "patient.family_history")
    _string_items(patient.get("current_symptoms"), "patient.current_symptoms")
    _string_items(patient.get("medications"), "patient.medications")
    if patient.get("pregnancy") is not None and not isinstance(patient["pregnancy"], bool):
        raise CaseValidationError("patient.pregnancy 必须是布尔值")

    items = case["items"]
    if not isinstance(items, list) or not items:
        raise CaseValidationError("items 必须是非空数组")
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise CaseValidationError(f"items[{index}] 必须是对象")
        item_id = _text(item.get("item_id"), f"items[{index}].item_id")
        if item_id in seen:
            raise CaseValidationError(f"items 中 item_id 重复：{item_id}")
        seen.add(item_id)
        _text(item.get("name"), f"items[{index}].name")
        category = _text(item.get("category"), f"items[{index}].category")
        if category not in CATEGORIES:
            raise CaseValidationError(f"items[{index}].category 不在允许集合内：{category}")
        if "value" not in item:
            raise CaseValidationError(f"items[{index}] 缺少 value")
        value = item["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise CaseValidationError(f"items[{index}].value 必须是数值或文本")
        low = _optional_number(item.get("ref_low"), f"items[{index}].ref_low")
        high = _optional_number(item.get("ref_high"), f"items[{index}].ref_high")
        if low is not None and high is not None and low >= high:
            raise CaseValidationError(f"items[{index}] 参考区间上下限颠倒或相等")

    sources = case["sources"]
    if not isinstance(sources, list) or not sources:
        raise CaseValidationError("sources 必须是非空数组")
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise CaseValidationError(f"sources[{index}] 必须是对象")
        _text(source.get("name"), f"sources[{index}].name")
        _text(source.get("version"), f"sources[{index}].version")


def _judge_item(item: dict[str, Any]) -> dict[str, Any]:
    """逐项判读：返回 status / deviation / deviation_pct / band。"""
    base = {
        "item_id": item["item_id"].strip(),
        "name": item["name"].strip(),
        "category": item["category"].strip(),
        "unit": (item.get("unit") or "").strip(),
        "ref_text": (item.get("ref_text") or "").strip(),
        "value": item["value"],
        "ref_low": item.get("ref_low"),
        "ref_high": item.get("ref_high"),
    }
    if not isinstance(item["value"], (int, float)) or isinstance(item["value"], bool):
        base.update(
            status="unreadable", reason="结果不是数值，程序无法按参考区间判读",
            deviation=None, deviation_pct=None, band="unreadable", near_boundary=False,
        )
        return base
    if not base["unit"]:
        base.update(
            status="unreadable", reason="缺少单位，无法与参考区间比较",
            deviation=None, deviation_pct=None, band="unreadable", near_boundary=False,
        )
        return base
    low = item.get("ref_low")
    high = item.get("ref_high")
    if low is None or high is None:
        base.update(
            status="unreadable", reason="缺少参考区间上限或下限",
            deviation=None, deviation_pct=None, band="unreadable", near_boundary=False,
        )
        return base

    value = float(item["value"])
    if value > float(high):
        status = "high"
        deviation = round(value - float(high), 4)
        pct = deviation / abs(float(high)) * 100 if float(high) else 0.0
    elif value < float(low):
        status = "low"
        deviation = round(value - float(low), 4)
        pct = abs(deviation) / abs(float(low)) * 100 if float(low) else 0.0
    else:
        status = "normal"
        deviation = 0.0
        span = float(high) - float(low)
        edge = min(value - float(low), float(high) - value)
        near = span > 0 and edge / span <= NEAR_BOUNDARY_PCT / 100
        base.update(
            status="normal", deviation=0.0, deviation_pct=0.0, band="normal",
            near_boundary=bool(near),
            reason=None if not near else "在参考区间内但接近边界，可下次复查时对比",
        )
        return base

    pct = round(pct, 2)
    if pct <= MILD_PCT:
        band = "mild"
    elif pct <= MODERATE_PCT:
        band = "moderate"
    else:
        band = "marked"
    base.update(
        status=status,
        deviation=deviation,
        deviation_pct=pct,
        band=band,
        near_boundary=pct <= NEAR_BOUNDARY_PCT,
        reason=None,
    )
    return base


def _pattern_hits(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_name.setdefault(item["name"], []).append(item)
    hits: list[dict[str, Any]] = []
    for pattern in PATTERNS:
        matched: list[dict[str, Any]] = []
        for requirement in pattern["requirements"]:
            for item in by_name.get(requirement["item_name"], []):
                if item["status"] == requirement["direction"]:
                    matched.append(
                        {
                            "item_id": item["item_id"],
                            "name": item["name"],
                            "direction": item["status"],
                            "band": item["band"],
                            "deviation_pct": item["deviation_pct"],
                        }
                    )
        if len(matched) < pattern["min_hits"]:
            continue
        top = max(matched, key=lambda entry: BAND_ORDER[BAND_TO_LEVEL[entry["band"]]])
        hits.append(
            {
                "pattern_id": pattern["pattern_id"],
                "name": pattern["name"],
                "category": pattern["category"],
                "hit": True,
                "matched_items": matched,
                "match_count": len(matched),
                "min_hits": pattern["min_hits"],
                "band": top["band"],
                "level": BAND_TO_LEVEL[top["band"]],
                "allowed_departments": list(pattern["allowed_departments"]),
                "rationale": pattern["rationale"],
            }
        )
    return hits


def _context_flags(
    patient: dict[str, Any], items: list[dict[str, Any]], patterns: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """上下文核对提示：只提示“要一并说明/核对”，不做判断。"""
    flags: list[dict[str, Any]] = []

    def add(flag_id: str, text: str, related: list[str]) -> None:
        flags.append({"flag_id": flag_id, "text": text, "related_item_ids": related})

    family = " ".join(patient.get("family_history") or [])
    meds = " ".join(patient.get("medications") or [])
    conditions = " ".join(patient.get("known_conditions") or [])
    symptoms = " ".join(patient.get("current_symptoms") or [])

    glucose = [i["item_id"] for i in items if i["name"] == "空腹血糖" and i["status"] == "high"]
    if glucose and "糖尿病" in family:
        add("CF1", "家族史中有糖尿病，血糖指标偏离时建议一并说明家族史与近期饮食", glucose)

    thyroid = [
        i["item_id"]
        for i in items
        if i["name"] == "促甲状腺激素" and i["status"] != "normal"
    ]
    if thyroid and "左甲状腺素" in meds:
        add("CF2", "在用左甲状腺素，甲状腺指标偏离时需与用药时间、剂量记录一并核对", thyroid)

    hemoglobin = [i["item_id"] for i in items if i["name"] == "血红蛋白" and i["status"] == "low"]
    if hemoglobin and patient.get("sex") == "female":
        add("CF3", "女性血红蛋白参考区间与男性不同，请确认报告使用的是女性参考区间", hemoglobin)

    liver = [
        i["item_id"]
        for i in items
        if i["name"] == "丙氨酸氨基转移酶" and i["status"] in ("high", "low")
    ]
    if liver and patient.get("alcohol") in ("current", "occasional"):
        add("CF5", "报告记录了饮酒情况，肝功能偏离时建议说明饮酒频率与近期用药", liver)

    kidney = [
        i["item_id"]
        for i in items
        if i["name"] in ("估算肾小球滤过率", "肌酐") and i["status"] != "normal"
    ]
    if kidney and float(patient.get("age_years", 0)) >= 60:
        add("CF4", "年龄已达 60 岁及以上，肾功能指标需按年龄相关参考区间复核", kidney)

    if patient.get("pregnancy") is True:
        blood = [
            i["item_id"]
            for i in items
            if i["category"] in ("血常规", "甲状腺功能", "血糖") and i["status"] != "normal"
        ]
        if blood:
            add("CF7", "妊娠期多项参考区间与非孕期不同，需使用孕期参考区间复核", blood)

    bmi = None
    height = patient.get("height_cm")
    weight = patient.get("weight_kg")
    if isinstance(height, (int, float)) and isinstance(weight, (int, float)) and height > 0:
        bmi = round(float(weight) / ((float(height) / 100) ** 2), 1)
    metabolic = bool(patterns) and any(
        p["pattern_id"] in ("P1", "P3", "P4") for p in patterns
    )
    if bmi is not None and bmi >= 24 and metabolic:
        add("CF6", f"体重指数 {bmi} 偏高，代谢类指标偏离时建议一并说明体重变化", [])

    if "疲劳" in symptoms or "乏力" in symptoms:
        related = hemoglobin + [
            i["item_id"] for i in items if i["name"] == "促甲状腺激素" and i["status"] != "normal"
        ]
        if related:
            add("CF8", "报告记录了疲劳症状，与血红蛋白、甲状腺指标一并说明有助于医生判断", related)

    if conditions and any(i["status"] != "normal" for i in items):
        add("CF9", f"已知病史：{conditions}，解读时需与既往记录对比", [])

    return flags


def build_hard_facts(case: dict[str, Any]) -> dict[str, Any]:
    validate_case(case)
    patient = case["patient"]
    judged = [_judge_item(item) for item in case["items"]]
    readable = [item for item in judged if item["status"] != "unreadable"]
    unreadable = [
        {
            "item_id": item["item_id"],
            "name": item["name"],
            "reason": item["reason"],
        }
        for item in judged
        if item["status"] == "unreadable"
    ]
    abnormal = [item for item in readable if item["status"] in ("high", "low")]
    normal = [item for item in readable if item["status"] == "normal"]

    cluster_map: dict[str, list[dict[str, Any]]] = {}
    for item in abnormal:
        cluster_map.setdefault(item["category"], []).append(item)
    clusters = []
    for category, members in sorted(cluster_map.items()):
        top = max(members, key=lambda entry: BAND_ORDER[BAND_TO_LEVEL[entry["band"]]])
        if len(members) >= 3 and BAND_TO_LEVEL[top["band"]] in ("medium", "high"):
            level = "cluster"
        elif len(members) >= 2:
            level = "co_occurring"
        else:
            level = "single"
        clusters.append(
            {
                "category": category,
                "abnormal_count": len(members),
                "item_ids": [item["item_id"] for item in members],
                "max_band": top["band"],
                "level": level,
            }
        )

    patterns = _pattern_hits(readable)
    flags = _context_flags(patient, readable, patterns)

    gaps: list[dict[str, str]] = []
    for entry in unreadable:
        gaps.append(
            {
                "gap_id": f"G-{entry['item_id']}",
                "text": f"{entry['name']}（{entry['item_id']}）：{entry['reason']}",
            }
        )
    if not case.get("sources"):
        gaps.append({"gap_id": "G-SRC", "text": "缺少参考区间来源版本"})

    red_flags = [item["item_id"] for item in abnormal if item["band"] == "marked"]

    source_refs = []
    for source in case["sources"]:
        source_refs.append(
            {
                "name": source["name"].strip(),
                "version": source["version"].strip(),
                "effective_from": (source.get("effective_from") or "").strip() or None,
            }
        )

    bmi = None
    height = patient.get("height_cm")
    weight = patient.get("weight_kg")
    if isinstance(height, (int, float)) and isinstance(weight, (int, float)) and height > 0:
        bmi = round(float(weight) / ((float(height) / 100) ** 2), 1)

    facts = {
        "case_id": case["case_id"].strip(),
        "title": case["title"].strip(),
        "report_date": case["report_date"],
        "as_of": case["report_date"],
        "synthetic": bool(case.get("synthetic", True)),
        "patient": {
            "age_years": patient.get("age_years"),
            "sex": patient.get("sex"),
            "bmi": bmi,
            "pregnancy": patient.get("pregnancy"),
            "smoking": patient.get("smoking"),
            "alcohol": patient.get("alcohol"),
            "known_conditions": list(patient.get("known_conditions") or []),
            "family_history": list(patient.get("family_history") or []),
            "current_symptoms": list(patient.get("current_symptoms") or []),
            "medications": list(patient.get("medications") or []),
        },
        "bands": {
            "mild_pct": MILD_PCT,
            "moderate_pct": MODERATE_PCT,
            "near_boundary_pct": NEAR_BOUNDARY_PCT,
        },
        "items": judged,
        "abnormal_items": [item["item_id"] for item in abnormal],
        "unreadable": unreadable,
        "red_flags": red_flags,
        "clusters": clusters,
        "patterns": patterns,
        "context_flags": flags,
        "data_gaps": gaps,
        "counts": {
            "items_total": len(judged),
            "items_readable": len(readable),
            "items_abnormal": len(abnormal),
            "items_normal": len(normal),
            "items_unreadable": len(unreadable),
            "categories_abnormal": len(cluster_map),
            "clusters": sum(1 for c in clusters if c["level"] in ("cluster", "co_occurring")),
            "patterns_hit": len(patterns),
            "context_flags": len(flags),
        },
        "source_refs": source_refs,
        "notice": (
            "本单只按报告数值与给定参考区间做偏离描述、异常聚合与就诊问题整理，"
            "不做诊断、不判断疾病、不给出治疗或用药建议；所有结论须由医生结合面诊判断。"
        ),
    }
    facts["hard_facts_sha256"] = sha256_value(
        {key: value for key, value in facts.items() if key != "notice"}
    )
    return facts


def _evidence(facts: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    evidence: list[dict[str, Any]] = []
    item_evidence: dict[str, str] = {}

    patient = facts["patient"]
    parts = [f"{patient['age_years']} 岁", "女性" if patient["sex"] == "female" else "男性"]
    if patient["bmi"] is not None:
        parts.append(f"体重指数 {patient['bmi']}")
    if patient["known_conditions"]:
        parts.append("已知病史 " + "、".join(patient["known_conditions"]))
    if patient["family_history"]:
        parts.append("家族史 " + "、".join(patient["family_history"]))
    if patient["current_symptoms"]:
        parts.append("近期症状 " + "、".join(patient["current_symptoms"]))
    if patient["medications"]:
        parts.append("在用 " + "、".join(patient["medications"]))
    evidence.append(
        {
            "evidence_id": "E00",
            "kind": "patient",
            "ref_id": "patient",
            "text": "；".join(parts),
        }
    )

    counter = 0
    for item in facts["items"]:
        if item["status"] == "unreadable":
            continue
        counter += 1
        evidence_id = f"E{counter:02d}"
        item_evidence[item["item_id"]] = evidence_id
        ref = f"{item['ref_low']}–{item['ref_high']} {item['unit']}"
        if item["status"] == "normal":
            text = f"{item['name']} {item['value']} {item['unit']}（参考区间 {ref}，区间内）"
        else:
            arrow = "高于上限" if item["status"] == "high" else "低于下限"
            text = (
                f"{item['name']} {item['value']} {item['unit']}（参考区间 {ref}，{arrow} "
                f"{abs(item['deviation'])} {item['unit']}，偏离 {item['deviation_pct']}%）"
            )
        evidence.append(
            {
                "evidence_id": evidence_id,
                "kind": "item",
                "ref_id": item["item_id"],
                "text": text,
            }
        )

    pattern_evidence: dict[str, str] = {}
    for pattern in facts["patterns"]:
        counter += 1
        evidence_id = f"E{counter:02d}"
        pattern_evidence[pattern["pattern_id"]] = evidence_id
        matched = "、".join(f"{m['name']}{'偏高' if m['direction'] == 'high' else '偏低'}"
                             for m in pattern["matched_items"])
        evidence.append(
            {
                "evidence_id": evidence_id,
                "kind": "pattern",
                "ref_id": pattern["pattern_id"],
                "text": (
                    f"{pattern['name']}：命中 {matched}，共 {pattern['match_count']} 项"
                    f"（规则要求至少 {pattern['min_hits']} 项）"
                ),
            }
        )

    for source in facts["source_refs"]:
        counter += 1
        evidence_id = f"E{counter:02d}"
        effective = f"，生效 {source['effective_from']}" if source["effective_from"] else ""
        evidence.append(
            {
                "evidence_id": evidence_id,
                "kind": "source",
                "ref_id": source["name"],
                "text": f"参考区间来源：{source['name']} {source['version']}{effective}",
            }
        )
    return evidence, {
        "item": item_evidence,
        "pattern": pattern_evidence,
    }


def build_candidates(facts: dict[str, Any]) -> list[dict[str, Any]]:
    evidence, mapping = _evidence(facts)
    flag_items: set[str] = set()
    for flag in facts["context_flags"]:
        flag_items.update(flag["related_item_ids"])

    candidates: list[dict[str, Any]] = []
    counter = 0
    for item in facts["items"]:
        if item["status"] not in ("high", "low"):
            continue
        counter += 1
        candidate_id = f"C{counter:02d}"
        allowed = [mapping["item"][item["item_id"]], "E00"]
        for entry in evidence:
            if entry["kind"] == "source":
                allowed.append(entry["evidence_id"])
        critical = item["band"] == "marked" or item["item_id"] in flag_items
        candidates.append(
            {
                "candidate_id": candidate_id,
                "kind": "item",
                "item_id": item["item_id"],
                "pattern_id": None,
                "label": f"{item['name']}{'偏高' if item['status'] == 'high' else '偏低'}",
                "band": item["band"],
                "band_base": item["band"],
                "level": BAND_TO_LEVEL[item["band"]],
                "facts": {
                    "value": item["value"],
                    "unit": item["unit"],
                    "ref_low": item["ref_low"],
                    "ref_high": item["ref_high"],
                    "deviation": item["deviation"],
                    "deviation_pct": item["deviation_pct"],
                    "near_boundary": item["near_boundary"],
                },
                "critical": critical,
                "allowed_evidence_ids": allowed,
                "allowed_departments": list(DEPARTMENTS),
                "note": item["reason"],
            }
        )

    for pattern in facts["patterns"]:
        counter += 1
        candidate_id = f"C{counter:02d}"
        allowed = [mapping["pattern"][pattern["pattern_id"]], "E00"]
        for matched in pattern["matched_items"]:
            allowed.append(mapping["item"][matched["item_id"]])
        for entry in evidence:
            if entry["kind"] == "source":
                allowed.append(entry["evidence_id"])
        candidates.append(
            {
                "candidate_id": candidate_id,
                "kind": "pattern",
                "item_id": None,
                "pattern_id": pattern["pattern_id"],
                "label": pattern["name"],
                "band": pattern["band"],
                "band_base": pattern["band"],
                "level": pattern["level"],
                "facts": {
                    "match_count": pattern["match_count"],
                    "min_hits": pattern["min_hits"],
                    "matched_item_ids": [m["item_id"] for m in pattern["matched_items"]],
                },
                "critical": pattern["band"] == "marked",
                "allowed_evidence_ids": allowed,
                "allowed_departments": pattern["allowed_departments"],
                "note": pattern["rationale"],
            }
        )
    return candidates


def build_draft(case: dict[str, Any]) -> dict[str, Any]:
    facts = build_hard_facts(case)
    candidates = build_candidates(facts)
    evidence, _ = _evidence(facts)
    critical = [item["candidate_id"] for item in candidates if item["critical"]]
    return {
        "schema_version": "0.2",
        "status": "facts_ready",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": canonical_digest(case),
        "hard_facts": facts,
        "hard_facts_sha256": facts["hard_facts_sha256"],
        "candidates": candidates,
        "evidence": evidence,
        "critical_candidate_ids": critical,
        "stats": {"candidates": len(candidates), "critical": len(critical)},
        "source_refs": facts["source_refs"],
        "notice": facts["notice"],
    }
