"""FastAPI 界面：录入 → 模型解读 → 编辑问题 → 确认导出。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

from checkup_reader import __version__
from checkup_reader.domain.analysis import sample_case_path
from checkup_reader.domain.engine import (
    CaseValidationError,
    ConfirmError,
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    build_draft,
    confirm_bundle,
    export_json,
    export_markdown,
    review_case,
)
from checkup_reader.domain.model import model_status
from checkup_reader.domain.store import ReviewStore

app = FastAPI(title="体检解读", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "体检解读",
            "difference": "C 端体检报告，面向非专业读者",
            "model_task": "结合报告上下文解释异常组合并生成用户可编辑的问诊问题",
            "artifact": "异常解读与就诊问题单",
            "version": __version__,
        },
    )


@app.get("/api/sample")
def sample() -> dict[str, Any]:
    path = sample_case_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="样例缺失")
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/model-status")
def api_model_status() -> dict[str, Any]:
    return model_status()


@app.post("/api/intake")
def api_intake(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/review")
def api_review(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return review_case(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ModelOutputError as exc:
        raise HTTPException(status_code=422, detail=f"模型输出未通过校验：{exc}") from exc


@app.post("/api/confirm")
def api_confirm(payload: dict[str, Any]) -> dict[str, Any]:
    bundle = payload.get("bundle")
    edits = payload.get("question_edits") or {}
    if not isinstance(bundle, dict):
        raise HTTPException(status_code=422, detail="bundle 必须是对象")
    if not isinstance(edits, dict):
        raise HTTPException(status_code=422, detail="question_edits 必须是对象")
    try:
        return confirm_bundle(bundle, question_edits=edits)
    except (ConfirmError, CaseValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}")
def api_record(review_id: str) -> dict[str, Any]:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return record


@app.get("/api/reviews/{review_id}/export.json", response_class=PlainTextResponse)
def api_export_json(review_id: str) -> PlainTextResponse:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return PlainTextResponse(
        export_json(record),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{review_id}.json"'},
    )


@app.get("/api/reviews/{review_id}/export.md", response_class=PlainTextResponse)
def api_export_md(review_id: str) -> PlainTextResponse:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return PlainTextResponse(
        export_markdown(record),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{review_id}.md"'},
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
