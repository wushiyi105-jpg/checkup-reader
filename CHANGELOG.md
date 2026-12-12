# Changelog

## 0.4.0 - 2026-12-12

- 新增只读工具层 `domain/tools.py`：`case_profile`/`patient_profile`/`item_detail`/`pattern_detail`/`candidate_detail`/`evidence_lookup`/`source_lookup`，每次观测返回 `observation` 与 `observation_sha256`，未知工具、缺参、多参、非字符串参数拒绝。
- 新增规划层 `domain/plan.py`：tool-or-final 协议，最多 5 步，final 前必须至少一次成功工具；确认时 `validate_plan` 重校验 trace 末步、观测 SHA、步数与输出门禁。
- 新增 `run_agent_review`：四能力落位（判断/解释/生成/规划），返回 `stage=agent`、`plan` 轨迹、`capabilities` 与中文 `explanation`。
- 新增 BYOK `domain/ai_settings.py`：`CHECKUP_READER_DB` 隔离库、Key 本机加密保存、尾四位展示、探测与清除；环境变量仍可覆盖。
- 界面扩为 7 页：落地、工作台、问题单库、详情、模型对照、AI 设置、帮助；新增 `static/app.css|app.js|settings.js`；旧 `index.html` 与 `/api/review` 兼容保留。
- 新增 `/api/agent`、`/api/intake`、`/api/stats`、`/api/settings` GET/POST/probe/clear 与导出端点。
- CLI 新增 `agent` 命令；`store.list()` 支持问题单库。
- 版本 0.4.0；README、CHANGELOG、AI_CAPABILITIES、BUILD_STATUS、PAGES、SELF_CHECK 更新。

## 0.2.0 - 2026-12-10

- 规则层：逐项参考区间判读、偏离幅度与三档分级、区间内近边界标记、按类别聚类、6 条组合线索、上下文核对提示、无法判读原因。
- 候选与证据：每个异常项与命中组合生成候选，重点候选集合由分档与上下文提示共同决定，证据按候选授权子集发放。
- 运行时模型：OpenAI 兼容 `/chat/completions`，temperature 0、JSON 输出；7 类输出门禁（键集、项覆盖、分档不下调、组合全覆盖、问题挂靠与重点覆盖、数字逐字回溯、诊断/治疗/恐吓/误导措辞拦截）。
- 用户可编辑：问题文本可在 Web 界面或 CLI `--edit` 改写，改写后重新走同一套门禁，编辑留痕写入确认记录。
- 确认与持久化：重算硬事实、校验输入/硬事实/模型输出三段摘要、SQLite 按 `(case_id, input_sha256)` 幂等。
- 导出：JSON 与 Markdown 问题单；Web 提供下载端点。
- 界面：三步工作台（硬事实 → 解读与问题单 → 确认导出），问题逐条可编辑。
- 接口：CLI 六个命令；Web 九个端点，未配置模型返回 503 且不产出解读。
- 修复：SQLite 连接未显式关闭导致 Windows 下句柄残留，改为 `closing()` 包裹。
- 测试：契约、门禁、CLI/Web 端到端、用户编辑与篡改拒绝，共 72 例；CI 增加合成证据上传、wheel 外部安装、未配置模型必失败、Web 启动 smoke。

## 0.1.0 - 2026-12-10

- 阶段 A 原创骨架、输入样例、契约测试与基础 CI。
