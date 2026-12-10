# AGENTS.md

本仓属于 `next40-20261210`，任务 ID `next40-07-checkup-reader-20261210`。

## 必读

1. `docs/PRODUCT_STANDARD.md`：立项与商用交付标准。
2. `docs/AI_CAPABILITIES.md`：本仓模型任务、规则边界与当前阶段。
3. `docs/BUILD_STATUS.md`：当前构建事实，不得把骨架写成完成。

## 工程入口

- CLI：`python -m checkup_reader intake --input examples/checkup-reader-case.json --out facts.json`
- CLI 模型路径：`python -m checkup_reader review --input examples/checkup-reader-case.json --out bundle.json`
- Web：`uvicorn checkup_reader.iface.web:app`
- 测试：`pytest -q`
- 静态检查：`ruff check .`

## 硬约束

- 模型必须参与正式核心结果；规则只能完成可复算硬事实，不能假装模型成功。
- 参考区间、数值、偏离幅度、分档、聚类结果与组合命中不能被模型改写或下调。
- 无 Key、超时、非法输出、未知引用时保留失败状态和输入草稿。
- 问题文本允许用户改写，但改写后必须重新通过同一套门禁才能保存。
- 不使用真实 Key 提交或截图；合成端点与真实模型效果分开记录。
- 不 fork、不导入第三方仓库历史、不复制成品改标。
