"""命令行：录入、模型解读、确认、查询、导出。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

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
    load_case,
    load_review_bundle,
    review_case,
    run_agent_review,
)
from checkup_reader.domain.model import model_status
from checkup_reader.domain.plan import PlanError, PlanStepLimitError
from checkup_reader.domain.store import ReviewStore

app = typer.Typer(help="体检解读：把报告里的异常项讲成白话，并生成能拿去问医生的问题单")
console = Console()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@app.command()
def intake(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """按参考区间判读并输出硬事实草稿（不调用模型）。"""
    try:
        draft = build_draft(load_case(input_path))
    except (CaseValidationError, OSError) as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(2) from exc
    _write(out, json.dumps(draft, ensure_ascii=False, indent=2) + "\n")
    facts = draft["hard_facts"]
    console.print(f"[green]已写出硬事实：{out}[/green]")
    console.print(
        f"可判读 {facts['counts']['items_readable']} 项，异常 "
        f"{facts['counts']['items_abnormal']} 项，组合 "
        f"{facts['counts']['patterns_hit']} 组，候选 {draft['stats']['candidates']} 个"
    )
    console.print("状态：facts_ready（尚未调用模型，不构成解读结论）")


@app.command()
def review(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """调用运行时模型生成白话解读与问诊问题单草稿。"""
    try:
        bundle = review_case(load_case(input_path))
    except CaseValidationError as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(2) from exc
    except ModelConfigError as exc:
        console.print(f"[red]未配置模型，未产出解读：{exc}[/red]")
        console.print("提示：设置 LLM_BASE_URL、LLM_MODEL、LLM_API_KEY 后重试。")
        raise typer.Exit(3) from exc
    except ModelCallError as exc:
        console.print(f"[red]模型调用失败：{exc}[/red]")
        raise typer.Exit(4) from exc
    except ModelOutputError as exc:
        console.print(f"[red]模型输出未通过校验：{exc}[/red]")
        raise typer.Exit(5) from exc
    _write(out, json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
    run = bundle["model_run"]
    console.print(f"[green]已写出问题单草稿：{out}[/green]")
    console.print(f"模型 {run['model']}，耗时 {run['elapsed_ms']} ms，状态 {run['status']}")


@app.command()
def agent(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """运行时模型先查只读工具，再写解读与问题单草稿。"""
    try:
        case = load_case(input_path)
    except (CaseValidationError, OSError) as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(2) from exc
    try:
        bundle = run_agent_review(case)
    except ModelConfigError as exc:
        console.print(f"[red]未配置模型，未产出解读：{exc}[/red]")
        raise typer.Exit(3) from exc
    except ModelCallError as exc:
        console.print(f"[red]模型调用失败：{exc}[/red]")
        raise typer.Exit(4) from exc
    except PlanStepLimitError as exc:
        console.print(f"[red]规划超过步数上限：{exc}[/red]")
        raise typer.Exit(5) from exc
    except (PlanError, ModelOutputError) as exc:
        console.print(f"[red]规划或输出门禁失败：{exc}[/red]")
        raise typer.Exit(5) from exc
    _write(out, export_json(bundle))
    summary = bundle["plan"]["summary"]
    console.print(
        f"[green]已写出问题单草稿：{out}[/green] 步数 {summary['step_count']}，"
        f"工具调用 {summary['tool_calls']}，状态 {bundle['status']}"
    )


@app.command()
def confirm(
    bundle_path: Annotated[Path, typer.Option("--bundle", "-b", exists=True, dir_okay=False)],
    edit: Annotated[
        list[str] | None,
        typer.Option("--edit", help="改写问题文本，格式 Q1=新的问题？，可重复"),
    ] = None,
) -> None:
    """确认保存；可先用 --edit 改写问题文本，改写后仍需通过校验。"""
    edits: dict[str, str] = {}
    for raw in edit or []:
        if "=" not in raw:
            console.print(f"[red]--edit 格式必须是 Q1=新问题：{raw}[/red]")
            raise typer.Exit(2)
        key, value = raw.split("=", 1)
        edits[key.strip()] = value.strip()
    try:
        record = confirm_bundle(load_review_bundle(bundle_path), question_edits=edits)
    except (ConfirmError, CaseValidationError) as exc:
        console.print(f"[red]无法确认：{exc}[/red]")
        raise typer.Exit(2) from exc
    console.print(f"[green]已确认保存：{record['review_id']}[/green]")
    console.print(f"用户编辑：{'是' if record['edited'] else '否'}")


@app.command()
def show(review_id: Annotated[str, typer.Argument(help="确认后的问题单编号")]) -> None:
    """查看已确认的问题单摘要。"""
    record = ReviewStore().get(review_id)
    if not record:
        console.print(f"[red]未找到问题单：{review_id}[/red]")
        raise typer.Exit(1)
    facts = record["hard_facts"]
    console.print(f"{record['title']}｜{facts['report_date']}｜{record['case_id']}")
    console.print(
        f"异常 {facts['counts']['items_abnormal']} 项，组合 {facts['counts']['patterns_hit']} 组"
    )
    console.print(f"问题 {len(record['review']['questions'])} 条，编辑 {record['edited']}")
    console.print(record["review"]["summary"])


@app.command()
def export(
    review_id: Annotated[str, typer.Argument(help="确认后的问题单编号")],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
    fmt: Annotated[str, typer.Option("--format", "-f", help="json 或 md")] = "md",
) -> None:
    """导出已确认的问题单。"""
    record = ReviewStore().get(review_id)
    if not record:
        console.print(f"[red]未找到问题单：{review_id}[/red]")
        raise typer.Exit(1)
    if fmt not in ("json", "md"):
        console.print("[red]--format 只能是 json 或 md[/red]")
        raise typer.Exit(2)
    text = export_json(record) if fmt == "json" else export_markdown(record)
    _write(out, text)
    console.print(f"[green]已导出：{out}[/green]")


@app.command()
def doctor() -> None:
    """自检：包版本、样例、数据库、模型配置。"""
    sample = sample_case_path()
    store = ReviewStore()
    console.print(f"package=checkup_reader version={__version__}")
    console.print(f"sample={'ok' if sample.exists() else 'missing'} path={sample}")
    console.print(f"db={store.path} records={store.count()}")
    status = model_status()
    if status["configured"]:
        console.print(f"model=configured name={status['model']} host={status['host']}")
    else:
        console.print(f"model=unconfigured reason={status['reason']}")
    if not sample.exists():
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
