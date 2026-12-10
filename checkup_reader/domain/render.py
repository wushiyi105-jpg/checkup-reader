"""Markdown 渲染：异常解读与就诊问题单。"""

from __future__ import annotations

from typing import Any

from checkup_reader.domain.analysis import BAND_LABELS

SHORT = {
    "high": "偏高",
    "low": "偏低",
    "normal": "区间内",
}


def _item_map(facts: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["item_id"]: item for item in facts["items"]}


def _ref_text(item: dict[str, Any]) -> str:
    if item["ref_low"] is None or item["ref_high"] is None:
        return "未标注"
    return f"{item['ref_low']}–{item['ref_high']} {item['unit']}"


def _deviation_text(item: dict[str, Any]) -> str:
    if item["status"] not in ("high", "low"):
        return "—"
    arrow = "↑" if item["status"] == "high" else "↓"
    return f"{arrow} {item['deviation_pct']}%"


def render_markdown(record: dict[str, Any]) -> str:
    facts = record["hard_facts"]
    review = record["review"]
    patient = facts["patient"]
    items = _item_map(facts)
    lines: list[str] = []

    lines.append(f"# {record['title']}")
    lines.append("")
    lines.append(f"- 单据类型：{record['artifact_kind']}")
    lines.append(f"- 报告日期：{facts['report_date']}")
    sex = {"female": "女性", "male": "男性"}.get(patient["sex"], "未标注")
    bmi = f"，体重指数 {patient['bmi']}" if patient["bmi"] is not None else ""
    lines.append(f"- 受检者：{patient['age_years']} 岁{sex}{bmi}")
    lines.append(f"- 单据编号：{record['review_id']}")
    lines.append(f"- 确认时间：{record['created_at']}")
    nature = "合成样例（非真实体检报告）" if record["synthetic"] else "真实报告（已去标识）"
    lines.append(f"- 数据性质：{nature}")
    lines.append(f"- 输入摘要：`{record['input_sha256'][:16]}`")
    lines.append(f"- 硬事实摘要：`{record['hard_facts_sha256'][:16]}`")
    lines.append(f"- 模型输出摘要：`{record['model_output_sha256'][:16]}`")
    lines.append(f"- 确认版本摘要：`{record['final_output_sha256'][:16]}`")
    if record["edited"]:
        joined = "、".join(record["edited_question_ids"])
        lines.append(f"- 用户编辑：{len(record['edited_question_ids'])} 条（{joined}）")
    else:
        lines.append("- 用户编辑：无（按模型原文确认）")
    lines.append("")

    counts = facts["counts"]
    lines.append("## 一、总述")
    lines.append("")
    lines.append(review["summary"])
    lines.append("")
    lines.append(
        f"报告共 {counts['items_total']} 项，可判读 {counts['items_readable']} 项，"
        f"异常 {counts['items_abnormal']} 项，无法判读 {counts['items_unreadable']} 项；"
        f"命中异常组合 {counts['patterns_hit']} 组，上下文档核对提示 "
        f"{counts['context_flags']} 条。"
    )
    lines.append("")

    lines.append("## 二、异常项一览")
    lines.append("")
    lines.append("| 项目 | 类别 | 结果 | 参考区间 | 偏离 | 分档 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for item in facts["items"]:
        if item["status"] not in ("high", "low"):
            continue
        lines.append(
            f"| {item['name']} | {item['category']} | {item['value']} {item['unit']} "
            f"{SHORT[item['status']]} | {_ref_text(item)} | {_deviation_text(item)} "
            f"| {BAND_LABELS[item['band']]} |"
        )
    lines.append("")

    if facts["unreadable"]:
        lines.append("## 三、无法判读项")
        lines.append("")
        for entry in facts["unreadable"]:
            lines.append(f"- {entry['name']}（{entry['item_id']}）：{entry['reason']}")
        lines.append("")

    lines.append("## 四、异常组合线索")
    lines.append("")
    if facts["patterns"]:
        lines.append("| 组合 | 命中项 | 命中数 | 分档 |")
        lines.append("| --- | --- | --- | --- |")
        for pattern in facts["patterns"]:
            names = "、".join(m["name"] for m in pattern["matched_items"])
            lines.append(
                f"| {pattern['name']} | {names} | {pattern['match_count']} "
                f"| {BAND_LABELS[pattern['band']]} |"
            )
    else:
        lines.append("未命中预设组合线索。")
    lines.append("")

    lines.append("## 五、逐项白话解读")
    lines.append("")
    for entry in review["plain_language"]:
        item = items[entry["item_id"]]
        lines.append(
            f"- **{item['name']}（{SHORT[item['status']]}，"
            f"{BAND_LABELS[entry['deviation_band']]}）**：{entry['meaning']}"
        )
    lines.append("")

    lines.append("## 六、组合说明与建议科室")
    lines.append("")
    for entry in review["combination_notes"]:
        lines.append(
            f"- **{entry['pattern_id']}（{BAND_LABELS[entry['deviation_band']]}）"
            f"→ {entry['suggested_department']}**：{entry['explanation']}"
        )
    lines.append("")

    lines.append("## 七、就诊问题单（可编辑）")
    lines.append("")
    edited = set(record.get("edited_question_ids") or [])
    for entry in review["questions"]:
        mark = "（已按自己的说法修改）" if entry["question_id"] in edited else ""
        lines.append(
            f"{entry['priority']}. **{entry['question_id']}｜{entry['ask_department']}"
            f"｜对应 {entry['topic_id']}** {entry['question_text']}{mark}"
        )
        lines.append(f"   - 为什么问：{entry['why_ask']}")
    lines.append("")

    if facts["context_flags"]:
        lines.append("## 八、就诊时值得一并说明的情况")
        lines.append("")
        for flag in facts["context_flags"]:
            lines.append(f"- {flag['text']}")
        lines.append("")

    lines.append("## 九、参考区间来源")
    lines.append("")
    for source in facts["source_refs"]:
        effective = f"，生效日期 {source['effective_from']}" if source["effective_from"] else ""
        lines.append(f"- {source['name']} {source['version']}{effective}")
    lines.append("")

    lines.append("## 十、程序与模型分工")
    lines.append("")
    lines.append("- 程序计算：按报告标注的参考区间逐项判读、计算偏离幅度与分档、"
                 "按类别聚类、命中组合线索、识别无法判读项与上下文档提示。")
    lines.append("- 模型生成：逐项白话解读、组合说明与建议科室、就诊问题单。")
    lines.append("- 校验门禁：项覆盖、分档不得下调、组合全覆盖、问题挂靠已命中项、"
                 "重点项覆盖、数字逐字回溯、诊断断言/治疗建议/恐吓表述拦截。")
    lines.append("- 用户确认：问题文本可自行改写，改写后仍需通过同一套校验才可保存。")
    lines.append("")

    lines.append("## 十一、边界与免责")
    lines.append("")
    lines.append(record["boundary"])
    lines.append("")
    lines.append(record["notice"])
    lines.append("")
    return "\n".join(lines)
