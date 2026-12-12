"""FastAPI 界面：落地、工作台、问题单库、详情、模型对照、BYOK 与帮助。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.templating import Jinja2Templates

from checkup_reader import __version__
from checkup_reader.domain.ai_settings import (
    apply_env,
    clear_key,
    probe_saved,
    save_settings,
    settings_view,
)
from checkup_reader.domain.analysis import BAND_LABELS, sample_case_path
from checkup_reader.domain.engine import (
    CaseValidationError,
    ConfirmError,
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    PlanError,
    build_draft,
    confirm_bundle,
    export_json,
    export_markdown,
    review_case,
    run_agent_review,
)
from checkup_reader.domain.model import model_status
from checkup_reader.domain.store import ReviewStore

app = FastAPI(title="体检解读", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))

apply_env()


def page(request: Request, name: str, context: dict[str, Any]) -> HTMLResponse:
    payload = {"title": "体检解读", "active": "", "version": __version__}
    payload.update(context)
    return templates.TemplateResponse(request=request, name=name, context=payload)


def _stats() -> dict[str, Any]:
    store = ReviewStore()
    records = store.list()
    return {
        "records": len(records),
        "confirmed": sum(1 for item in records if item.get("status") == "confirmed"),
        "agent_records": sum(1 for item in records if item.get("stage") == "agent"),
    }


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return page(request, "landing.html", {"title": "体检解读"})


@app.get("/app", response_class=HTMLResponse)
def app_home(request: Request) -> HTMLResponse:
    return page(
        request,
        "app_home.html",
        {"title": "工作台", "active": "app", "record_count": ReviewStore().count()},
    )


@app.get("/records", response_class=HTMLResponse)
def records(request: Request) -> HTMLResponse:
    rows = []
    for record in ReviewStore().list():
        rows.append(
            {
                "review_id": record["review_id"],
                "case_id": record["case_id"],
                "title": record["title"],
                "report_date": record["report_date"],
                "points": len(record["review"]["questions"]),
            }
        )
    return page(
        request,
        "records.html",
        {"title": "问题单库", "active": "records", "records": rows},
    )


@app.get("/records/{review_id}", response_class=HTMLResponse)
def record_detail(request: Request, review_id: str) -> HTMLResponse:
    record = ReviewStore().get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到问题单")
    counts = record["hard_facts"]["counts"]
    metrics = [
        ("项目总数", str(counts["items_total"])),
        ("可判读", str(counts["items_readable"])),
        ("异常", str(counts["items_abnormal"])),
        ("无法判读", str(counts["items_unreadable"])),
        ("命中组合", str(counts["patterns_hit"])),
    ]
    candidate_labels = {c["candidate_id"]: c["label"] for c in record["candidates"]}
    item_labels = {i["item_id"]: i["name"] for i in record["hard_facts"]["items"]}
    pattern_labels = {p["pattern_id"]: p["name"] for p in record["hard_facts"]["patterns"]}
    topic_labels = {}
    for candidate in record["candidates"]:
        topic_labels[candidate["item_id"] or candidate["pattern_id"]] = candidate["label"]
    return page(
        request,
        "record_detail.html",
        {
            "title": record["title"],
            "active": "records",
            "record": record,
            "metrics": metrics,
            "band_labels": BAND_LABELS,
            "topic_labels": topic_labels,
            "candidate_labels": candidate_labels,
            "item_labels": item_labels,
            "pattern_labels": pattern_labels,
        },
    )


@app.get("/assistant", response_class=HTMLResponse)
def assistant(request: Request) -> HTMLResponse:
    return page(request, "assistant.html", {"title": "模型对照", "active": "assistant"})


@app.get("/settings/ai", response_class=HTMLResponse)
def settings_ai(request: Request) -> HTMLResponse:
    return page(
        request,
        "settings_ai.html",
        {"title": "AI 设置", "active": "settings", "view": settings_view()},
    )


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request) -> HTMLResponse:
    return page(request, "help.html", {"title": "帮助", "active": "help"})


@app.get("/api/sample")
def sample() -> dict[str, Any]:
    path = sample_case_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="样例缺失")
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/model-status")
def api_model_status() -> dict[str, Any]:
    return model_status()


@app.get("/api/stats")
def api_stats() -> dict[str, Any]:
    return _stats()


@app.post("/api/intake")
def api_intake(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        draft = build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        **draft,
        "counts": draft["hard_facts"]["counts"],
        "candidate_count": len(draft["candidates"]),
    }


@app.post("/api/agent")
def api_agent(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        return run_agent_review(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=f"模型未配置：{exc}") from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=f"模型调用失败：{exc}") from exc
    except (PlanError, ModelOutputError) as exc:
        raise HTTPException(status_code=422, detail=f"模型输出不合规：{exc}") from exc


@app.post("/api/review")
def api_review(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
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
def api_confirm(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    bundle = payload.get("bundle")
    edits = payload.get("question_edits") or {}
    if bundle is None and payload.get("status") == "review_ready":
        bundle = payload
    if not isinstance(bundle, dict):
        raise HTTPException(status_code=422, detail="bundle 必须是对象")
    if not isinstance(edits, dict):
        raise HTTPException(status_code=422, detail="question_edits 必须是对象")
    try:
        return confirm_bundle(bundle, question_edits=edits)
    except (ConfirmError, CaseValidationError, ModelOutputError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}")
def api_record(review_id: str) -> dict[str, Any]:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return record


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return settings_view()


@app.post("/api/settings")
def api_settings_save(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        return save_settings(
            str(payload.get("base_url", "")),
            str(payload.get("model", "")),
            payload.get("api_key"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/settings/probe")
def probe_settings() -> dict[str, Any]:
    try:
        return probe_saved()
    except ModelConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/settings/clear")
def clear_settings() -> dict[str, Any]:
    return clear_key()


def _disposition(ext: str, review_id: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="review-{review_id}.{ext}"'}


@app.get("/api/reviews/{review_id}/export.json")
def api_export_json(review_id: str) -> Response:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return Response(
        export_json(record),
        media_type="application/json; charset=utf-8",
        headers=_disposition("json", review_id),
    )


@app.get("/api/reviews/{review_id}/export.md")
def api_export_md(review_id: str) -> PlainTextResponse:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到问题单")
    return PlainTextResponse(
        export_markdown(record),
        media_type="text/markdown; charset=utf-8",
        headers=_disposition("md", review_id),
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
