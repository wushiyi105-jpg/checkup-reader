"""测试公共夹具：样例、合法模型输出、合成 HTTP 模型、隔离数据库。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from checkup_reader.domain.analysis import canonical_digest
from checkup_reader.domain.model import validate_model_output

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "checkup-reader-case.json"


@pytest.fixture
def sample_case() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db = tmp_path / "reviews.db"
    monkeypatch.setenv("CHECKUP_READER_DB", str(db))
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    return db


def build_review(draft: dict[str, Any]) -> dict[str, Any]:
    """按给定草稿程序化构造一份合法模型输出。"""
    facts = draft["hard_facts"]
    item_map = {item["item_id"]: item for item in facts["items"]}
    candidates = {item["candidate_id"]: item for item in draft["candidates"]}
    critical = [candidates[cid] for cid in draft["critical_candidate_ids"]]

    plain = []
    for item_id in facts["abnormal_items"]:
        item = item_map[item_id]
        direction = "偏高" if item["status"] == "high" else "偏低"
        plain.append(
            {
                "item_id": item_id,
                "deviation_band": item["band"],
                "meaning": (
                    f"{item['name']}这次{direction}，通常要结合同类的其他项目和近期生活习惯"
                    "一起看，具体原因需要医生判断。"
                ),
            }
        )

    combos = []
    for pattern in facts["patterns"]:
        names = "、".join(entry["name"] for entry in pattern["matched_items"])
        combos.append(
            {
                "pattern_id": pattern["pattern_id"],
                "deviation_band": pattern["band"],
                "explanation": (
                    f"{pattern['name']}涉及{names}，通常要放在一起看，"
                    "就诊时把这些项目和生活习惯一起说明会更完整。"
                ),
                "suggested_department": pattern["allowed_departments"][0],
            }
        )

    topics: list[dict[str, Any]] = []
    critic_ids = [candidate["item_id"] or candidate["pattern_id"] for candidate in critical]
    for candidate in critical:
        topics.append(candidate)
    for candidate in draft["candidates"]:
        topic = candidate["item_id"] or candidate["pattern_id"]
        if topic in critic_ids or len(topics) >= 10:
            continue
        topics.append(candidate)
        if len(topics) >= max(6, len(critic_ids) + 1):
            break

    questions = []
    for index, candidate in enumerate(topics[:10], start=1):
        questions.append(
            {
                "question_id": f"Q{index}",
                "topic_id": candidate["item_id"] or candidate["pattern_id"],
                "question_text": f"{candidate['label']}这一项需要多久复查一次？",
                "why_ask": "复查间隔需要医生结合整体情况确定。",
                "ask_department": candidate["allowed_departments"][0],
                "priority": index,
            }
        )

    review = {
        "summary": (
            f"这份报告共 {facts['counts']['items_total']} 项，可判读 "
            f"{facts['counts']['items_readable']} 项，其中 "
            f"{facts['counts']['items_abnormal']} 项偏离参考区间，另有 "
            f"{facts['counts']['items_unreadable']} 项缺少参考区间无法判读。"
            "本单只解释这些偏离在白话里大概指什么、就诊时该问什么，"
            "不构成诊断，也不能替代医生面诊。"
        ),
        "plain_language": plain,
        "combination_notes": combos,
        "questions": questions,
    }
    return validate_model_output(review, draft)


def build_model_run(review: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": "synthetic-run-0001",
        "provider": "openai-compatible",
        "model": "synthetic-checkup",
        "host": "127.0.0.1",
        "endpoint_path": "/v1/chat/completions",
        "temperature": 0,
        "response_format": "json_object",
        "created_at": "2026-12-10T10:00:00+00:00",
        "elapsed_ms": 12,
        "request_sha256": canonical_digest({"synthetic": True}),
        "output_sha256": canonical_digest(review),
        "status": "validated",
    }


class SyntheticModel:
    """本地合成 OpenAI 兼容端点，只回放预置内容，不访问外网。"""

    def __init__(
        self,
        content: str,
        *,
        status: int = 200,
        envelope: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> None:
        self.content = content
        self.status = status
        self.envelope = envelope
        self.queue: list[dict[str, Any]] = list(queue or [])
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    outer.requests.append(json.loads(raw.decode("utf-8")))
                except json.JSONDecodeError:
                    outer.requests.append({"raw": raw.decode("utf-8", "replace")})
                if outer.status != 200:
                    self.send_response(outer.status)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if outer.queue:
                    body = {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(outer.queue.pop(0), ensure_ascii=False),
                                }
                            }
                        ]
                    }
                elif outer.envelope:
                    body = {
                        "choices": [{"message": {"role": "assistant", "content": outer.content}}]
                    }
                else:
                    body = {"choices": []}
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> SyntheticModel:
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def synthetic_model(monkeypatch):
    servers: list[SyntheticModel] = []

    def _start(
        content: str,
        *,
        status: int = 200,
        envelope: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> SyntheticModel:
        server = SyntheticModel(
            content, status=status, envelope=envelope, queue=queue
        ).__enter__()
        servers.append(server)
        monkeypatch.setenv("LLM_BASE_URL", server.base_url)
        monkeypatch.setenv("LLM_MODEL", "synthetic-checkup")
        monkeypatch.setenv("LLM_API_KEY", "synthetic-not-a-real-key")
        monkeypatch.setenv("LLM_TIMEOUT", "5")
        return server

    yield _start

    for server in servers:
        server.__exit__()
