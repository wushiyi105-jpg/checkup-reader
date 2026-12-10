"""FastAPI entry point for checkup_reader."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from checkup_reader import __version__
from checkup_reader.domain.engine import CaseValidationError, build_draft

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
            "stage": "A · 原创骨架，模型路径待实现",
        },
    )


@app.post("/intake")
def intake(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
