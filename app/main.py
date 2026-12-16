"""HTTP layer. Run with:  uvicorn --factory app.main:create_app

Logs carry request id, path, HTTP code, answer status, reason and timing. Never the question.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings
from app.retrieval import load_squad
from app.service import QAInputError, QAService, build_service

log = logging.getLogger("qa")
STATIC = Path(__file__).resolve().parent / "static"


def _error(status: int, code: str, message: str, rid: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status,
                        headers={"x-request-id": rid})


def create_app(service: QAService | None = None) -> FastAPI:
    if service is None:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        settings = Settings.from_env()
        t0 = time.perf_counter()
        passages, _ = load_squad(settings.data_path)
        service = build_service(passages, settings)
        log.info("loaded passages=%d build_s=%.3f mock_mode=%s", len(passages), time.perf_counter() - t0, settings.mock_mode)

    app = FastAPI(title="Study question answering", version="0.1.0")
    app.state.service = service

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        rid = uuid.uuid4().hex
        request.state.request_id = rid
        t0 = time.perf_counter()
        response = await call_next(request)
        # metadata only: the body (the question) is never read here
        log.info("request_id=%s path=%s http=%d status=%s reason=%s ms=%.1f",
                 rid, request.url.path, response.status_code,
                 getattr(request.state, "answer_status", "-"), getattr(request.state, "answer_reason", "-"),
                 (time.perf_counter() - t0) * 1000)
        return response

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/readyz")
    async def readyz():
        svc: QAService = app.state.service
        return {"ready": len(svc.index) > 0, "passages": len(svc.index), "breaker": svc.breaker.state}

    @app.post("/ask")
    async def ask(request: Request):
        rid = request.state.request_id
        try:
            body = json.loads(await request.body())
        except (ValueError, UnicodeDecodeError):
            request.state.answer_status = "invalid_json"
            return _error(422, "invalid_json", "The request body must be JSON like {\"question\": \"...\"}.", rid)
        if not isinstance(body, dict):
            request.state.answer_status = "invalid_body"
            return _error(422, "invalid_body", "The request body must be a JSON object.", rid)
        question = body.get("question")
        if question is not None and not isinstance(question, str):
            request.state.answer_status = "invalid_question"
            return _error(422, "invalid_question", "The question must be a string.", rid)
        try:
            result = await app.state.service.ask(question or "", request_id=rid)
        except QAInputError as e:
            request.state.answer_status = e.code
            return _error(e.status, e.code, e.message, rid)
        request.state.answer_status = result["status"]
        request.state.answer_reason = result["meta"].get("reason") or result["meta"].get("degraded_reason") or "-"
        return JSONResponse(result, headers={"x-request-id": rid})

    if (STATIC / "index.html").exists():
        @app.get("/", include_in_schema=False)
        async def index():
            return FileResponse(STATIC / "index.html")

    return app
