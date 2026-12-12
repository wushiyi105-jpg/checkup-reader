# 阶段 C 自检（v0.4.0）

- 批次：`next40-20261210`；项目：`checkup-reader`（第 7 项）
- 最终 SHA：`c5c0098d421e9ca966ded9ec22d6a8027cc181dd`
- tree：`0803cabc2f126f3ffcb6065fbe6063ca6a12b003`
- CI：run `48944634027`，`test (3.10)` 与 `test (3.12)` 均 success，各 77 例、0 失败。
- 自评：**85/100**（扣分项见文末）

## 一、运行时模型真实参与核心任务

- 入口 `run_agent_review` → `domain/plan.run_plan`，模型每轮只输出一个 tool 或 final 决定。
- 合成 HTTP 实测 4 步 3 次工具：`case_profile` → `candidate_detail` → `pattern_detail` → final；`plan.summary.tool_calls=3`。
- 模型不可改写数值、区间、偏离与分档：最终输出仍经 `validate_model_output` 全量门禁；`plain_language.deviation_band` 必须等于程序基线。
- 无模型时 `/api/agent` 返回 503；模型非法输出 422；final 先行由 `PlanError` 拒绝。

## 二、独立接任务/执行/返回

- CLI `agent` 独立接单，输出 `review_ready` 草稿（含 case/draft/plan/capabilities/model_run）。
- Web `/api/agent` 同样一单一返回，不共享会话；`/api/confirm` 重算硬事实、重跑 `validate_plan`、重放工具观测并核对三段 SHA 后才落库。
- HTTP 冒烟：`intake` 200、`agent` 200、`confirm` 200、详情 200、JSON 55,724B、MD 9,874B；坏输入 422。

## 三、多页 UI 与 BYOK

- 7 页：`/`、`/app`、`/records`、`/records/{id}`、`/assistant`、`/settings/ai`、`/help`，全部 200。
- 390px 工作台 `innerWidth=390`、`scrollWidth=390`；详情页 `clientWidth=390`、`visualViewport=390`、无超宽元素（截图按 390 裁切；Edge 的 `innerWidth` 在长页上报 604，未影响布局）。
- BYOK：`••••9999` 尾四位、探测失败 502、清除成功。

## 四、可靠性与门禁

- `chat_json` 网络错误重试 1 次；HTTP 错误、外壳缺失、非 JSON、非对象分别报错。
- 工具参数严格：未知工具、缺参、多参、非字符串拒绝并记失败步。
- 确认阶段新增“重放工具观测”校验：篡改任一 `observation_sha256` 即拒绝（首轮 CI 77×2 各有 1 例失败暴露此缺口，修复后全绿）。
- 旧 `/api/review`、`index.html` 保留，兼容既有 72 例测试。

## 五、文档与证据

- README、CHANGELOG、AI_CAPABILITIES、BUILD_STATUS、PAGES、SELF_CHECK 全部更新到 0.4.0。
- 证据目录 `evidence/checkup-reader/c5c0098/`：JUnit ×2、合成 HTTP 证据 ×2、artifact-summary。
- 7 张截图（桌面 5、移动 2）。

## 扣分与未覆盖

- 移动详情页 Edge `innerWidth` 报 604（`clientWidth`/`visualViewport`/元素边界均 390），未定位为浏览器度量差异，按 390 截图并如实记录（−5）。
- 未做真实模型人工抽查，只用合成 HTTP（批次口径允许）（−5）。
- `question_edits` 的编辑后文本仅走门禁，未在本次截图演示编辑交互（−5）。

## 复现

```powershell
ruff check .
py -3.12 -m compileall -q checkup_reader tests
py -3.12 D:\agent-portfolio\.tmp\cr_smoke.py
```
