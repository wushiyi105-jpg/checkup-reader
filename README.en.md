# 体检解读

C 端体检报告，面向非专业读者. This repository is an independent task tool for the "医疗/健康" domain, not a generic chat wrapper.

## Stage

Stage A: original repository skeleton. The runtime model path is not implemented yet. The CLI and Web entry points currently validate input, summarize deterministic facts, and emit a `model_pending` draft only. Stage B will add the real model call, confirmation, persistence, and export.

## Core model task

> 结合报告上下文解释异常组合并生成用户可编辑的问诊问题

Formal artifact: 异常解读与就诊问题单

The model performs semantic judgement, evidence selection, attribution, routing, or generation. Amounts, ratios, thresholds, and eligibility are computed by code first and cannot be rewritten by the model. Missing model configuration, timeouts, invalid output, and unknown references keep an explicit failure state; they never fabricate success.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
python -m checkup_reader intake --input examples/checkup-reader-case.json --out draft.json
uvicorn checkup_reader.iface.web:app --reload
```

## Author

Luo Zhizhi · GitHub @wushiyi105-jpg · 15071889700
