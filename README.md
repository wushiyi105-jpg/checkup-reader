# 体检解读

C 端体检报告，面向非专业读者。把报告里的异常项讲成白话，并生成一张能直接拿去问医生的问题单。

本仓是 `next40-20261210` 批次第 7 项，独立仓、独立任务、独立产物，不做通用聊天壳。

## 当前阶段

阶段 B：基础自检完成（v0.2.0）。

- 规则层先算：逐项判读、偏离幅度与分档、按类别聚类、组合线索命中、上下文档核对提示、无法判读项。
- 运行时模型：用白话解释每个异常项、解释每组异常为什么要一起看、生成就诊问题单。
- 用户可编辑：问题文本可以改成自己的说法，改写后仍要通过同一套校验才可保存。
- 确认保存：重算硬事实 + 三段摘要校验 + SQLite 幂等；JSON / Markdown 导出。

## 核心模型任务

> 结合报告上下文解释异常组合并生成用户可编辑的问诊问题

正式产物：异常解读与就诊问题单。

模型只负责“含义解释、组合说明、问题生成”三件事。数值、参考区间、偏离幅度、分档、聚类与组合命中全部由程序算出，模型不得改写、不得下调分档、不得新增或删除项目。无模型、超时、非法输出时保留失败状态与输入草稿，不伪造成功。

## 程序先算的硬事实

| 类别 | 内容 |
| --- | --- |
| 逐项判读 | 高于上限 / 低于下限 / 区间内 / 无法判读；偏离绝对值与相对百分比 |
| 分档 | 轻度 ≤10%、中度 ≤30%、明显 >30%；区间内但接近边界单独标记 |
| 聚类 | 按指标类别聚合异常项，2 项以上为共现，3 项以上且含中/明显偏离为成组 |
| 组合线索 | 6 条预设组合（血脂、肝酶、血糖、尿酸与滤过率、贫血相关、甲状腺轴），按命中项数与最小命中数判定 |
| 上下文提示 | 家族史、在用药物、性别参考区间、饮酒、年龄、妊娠、体重指数、报告症状等核对提示 |
| 数据缺口 | 非数值结果、缺单位、缺参考区间，逐项列出原因 |

## 输出门禁

模型输出必须同时满足：

1. 顶层键只能是 `summary` / `plain_language` / `combination_notes` / `questions`；
2. `plain_language` 与异常项一一对应，不多不少，分档必须等于程序基线；
3. `combination_notes` 覆盖全部命中组合，建议科室必须在该组合授权科室内；
4. `questions` 6–10 条，必须挂靠已命中的项或组合，必须是问句，科室在白名单内，优先级从 1 连续升序；
5. 全部重点候选至少被一条问题覆盖；
6. 所有数字必须在硬事实、候选或证据中逐字出现，禁止自行计算或编造；
7. 禁止诊断断言（确诊、患有、就是某病）、治疗处置（服用、停药、加减量、手术）、恐吓表述（癌、肿瘤、恶性、衰竭）与“没问题”式反向误导。

任一条不满足即整单失败，不降级出结果。

## 快速开始

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 1) 只算硬事实，不调用模型
python -m checkup_reader intake --input examples/checkup-reader-case.json --out facts.json

# 2) 配置运行时模型后出解读草稿
export LLM_BASE_URL=https://your-endpoint/v1
export LLM_MODEL=your-model
export LLM_API_KEY=...
python -m checkup_reader review --input examples/checkup-reader-case.json --out bundle.json

# 3) 确认（可顺带改写问题）
python -m checkup_reader confirm --bundle bundle.json --edit "Q1=这项偏高需要隔多久再查一次？"

# 4) 查看与导出
python -m checkup_reader show <review_id>
python -m checkup_reader export <review_id> --out report.md --format md
python -m checkup_reader export <review_id> --out report.json --format json

# 5) Web
uvicorn checkup_reader.iface.web:app --reload
```

退出码：`2` 输入或确认失败、`3` 未配置模型、`4` 模型接口失败、`5` 模型输出未通过校验。未配置模型时不写任何解读文件。

## Web 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 三步工作台：报告与硬事实 → 白话解读与问题单 → 确认与导出 |
| GET | `/api/sample` | 合成样例 |
| GET | `/api/model-status` | 是否已配置模型（不返回密钥） |
| POST | `/api/intake` | 只算硬事实，返回 `facts_ready` 草稿 |
| POST | `/api/review` | 调模型，返回 `review_ready` 草稿；503 未配置 / 502 接口失败 / 422 输出不合格 |
| POST | `/api/confirm` | 提交 `{bundle, question_edits}`，保存并返回确认记录 |
| GET | `/api/reviews/{id}` | 回读确认记录 |
| GET | `/api/reviews/{id}/export.json` / `.md` | 导出 |
| GET | `/healthz` | 健康检查 |

## 输入结构

`examples/checkup-reader-case.json`：23 个合成项目、1 项缺参考区间、1 份虚构参考区间来源。

```text
case_id / title / report_date / synthetic
patient: age_years, sex, height_cm, weight_kg, pregnancy, smoking, alcohol,
         known_conditions[], family_history[], current_symptoms[], medications[]
items[]: item_id, name, category, value, unit, ref_low, ref_high, ref_text
sources[]: name, version, effective_from
```

合成样例不是任何真实体检机构的标准，也不能当作真实个人数据。

## 目录

```text
checkup_reader/
  domain/analysis.py   参考区间判读、分档、聚类、组合线索、候选与证据
  domain/model.py      运行时模型调用与输出门禁
  domain/engine.py     草稿、模型解读、用户编辑、确认、导出
  domain/render.py     Markdown 问题单
  domain/store.py      SQLite 幂等存储
  iface/cli.py         Typer CLI（intake/review/confirm/show/export/doctor）
  iface/web.py         FastAPI
  templates/index.html 三步工作台
examples/              合成输入
tests/                 契约、门禁、端到端
docs/                  商用标准、AI 能力边界、构建状态
```

## 边界

本工具只做体检数值的偏离描述、异常聚合与就诊问题整理，不构成诊断，不替代医生面诊，也不提供治疗或用药建议。参考区间以报告标注的来源版本为准；来源版本不同，判读结果可能不同。

## 作者

罗之之 · GitHub @wushiyi105-jpg · 15071889700
