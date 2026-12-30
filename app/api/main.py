"""The API. Everything except /healthz needs a token, and only an approver can decide."""

import argparse
import json
import logging
import queue
import threading
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Final

import psycopg
import uvicorn
from anthropic import APIError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.transport_security import RequestBodyLimitMiddleware
from pydantic import BaseModel, JsonValue
from shipdesk_core.fixtures import load_events
from shipdesk_core.metering import BudgetExceeded
from shipdesk_core.redaction import redact
from shipdesk_core.schemas import Contract, ExceptionEvent, ToolError
from shipdesk_core.settings import Settings

from app.api.auth import find_user
from app.api.desk import Desk, PendingWorker
from app.api.reports import Samples, costs, eval_results
from app.graph.checkpointer import DatabaseUnavailable, open_persistence
from app.graph.executor import ActionUnavailable
from app.graph.runner import Progress, RunRefused
from app.graph.state import DecisionValue
from app.storage import ApiUser, ThreadBusy
from app.tools.actions import refuse_event
from app.tools.mcp_client import open_tools
from observability.otel_config import tracing

logger = logging.getLogger(__name__)

SERVICE: Final = "shipdesk-api"
MAX_BODY_BYTES: Final = 64 * 1024
_bearer = HTTPBearer(auto_error=False)


class Decision(Contract):
    """No field for a name: whoever sends this is who decided."""

    decision: DecisionValue


class Me(Contract):
    """Who is signed in. Never the token or anything made from it."""

    name: str
    can_approve: bool


def _desk(request: Request) -> Desk:
    desk: Desk = request.app.state.desk
    return desk


def _user(
    desk: Annotated[Desk, Depends(_desk)],
    sent: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> ApiUser:
    user = find_user(desk.store, sent.credentials) if sent else None
    if user is None:
        raise HTTPException(401, "a valid token is needed", {"WWW-Authenticate": "Bearer"})
    return user


def _approver(user: Annotated[ApiUser, Depends(_user)]) -> ApiUser:
    if not user.can_approve:
        raise HTTPException(403, "this token can't approve or reject")
    return user


TheDesk = Annotated[Desk, Depends(_desk)]


def _json(answer: BaseModel, status: int = 200) -> JSONResponse:
    # note: the model never sees customer data, this is the second layer
    return JSONResponse(redact(answer.model_dump(mode="json")), status)


def _event_line(name: str, data: JsonValue) -> str:
    return f"event: {name}\ndata: {json.dumps(redact(data), ensure_ascii=False)}\n\n"


def _problem(exc: Exception) -> str:
    """What a client may know. Never the text of an unexpected error."""
    if isinstance(exc, RunRefused | ThreadBusy | ActionUnavailable | BudgetExceeded):
        return str(exc)
    if isinstance(exc, APIError):
        return "the model could not be reached"
    if isinstance(exc, psycopg.Error | DatabaseUnavailable):
        return "the database could not be reached"
    logger.error("a run failed: %s", type(exc).__name__)
    return "the run failed"


def _stream(desk: Desk, event: ExceptionEvent) -> Iterator[str]:
    thread_id = uuid.uuid4().hex
    lines: queue.SimpleQueue[str | None] = queue.SimpleQueue()

    def report(progress: Progress) -> None:
        lines.put(_event_line("progress", progress.model_dump(mode="json", exclude_none=True)))

    def work() -> None:
        try:
            view = desk.start(event, thread_id, report)
            lines.put(_event_line("result", view.model_dump(mode="json")))
        except Exception as exc:
            lines.put(_event_line("error", {"message": _problem(exc), "thread_id": thread_id}))
        finally:
            lines.put(None)

    # note: a thread of its own, so a client that hangs up doesn't stop the run
    threading.Thread(target=work, name=f"run-{thread_id}").start()
    yield _event_line("started", {"thread_id": thread_id})
    while (line := lines.get()) is not None:
        yield line


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with (
            tracing(settings, service=SERVICE),
            open_persistence(settings) as persistence,
            open_tools(settings, persistence) as tools,
        ):
            app.state.desk = desk = Desk(settings, persistence, tools)
            if settings.llm_mode == "live":
                desk.prewarm()
            with PendingWorker(desk, settings.pending_poll_seconds).running():
                yield

    # note: no public docs page, it would list every endpoint without a login
    app = FastAPI(title="Shipment Desk", lifespan=lifespan, openapi_url=None)
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=MAX_BODY_BYTES)
    signed_in = [Depends(_user)]

    @app.exception_handler(psycopg.Error)
    @app.exception_handler(ActionUnavailable)
    @app.exception_handler(APIError)
    @app.exception_handler(BudgetExceeded)
    def unavailable(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": _problem(exc)}, 503)

    @app.exception_handler(RunRefused)
    @app.exception_handler(ThreadBusy)
    def conflict(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": _problem(exc)}, 409)

    @app.get("/healthz")
    def healthz(desk: TheDesk) -> dict[str, str]:
        desk.store.not_triaged(1)
        return {"status": "ok"}

    @app.get("/me")
    def me(user: Annotated[ApiUser, Depends(_user)]) -> JSONResponse:
        # note: built field by field, so a new field of the user never gets out by itself
        return _json(Me(name=user.name, can_approve=user.can_approve))

    @app.post("/ingest", dependencies=signed_in)
    def ingest(event: ExceptionEvent, desk: TheDesk) -> JSONResponse:
        receipt = desk.ingest(event)
        return _json(receipt, 422 if isinstance(receipt, ToolError) else 202)

    @app.post("/triage/stream", dependencies=signed_in, response_model=None)
    def triage_stream(event: ExceptionEvent, desk: TheDesk) -> Response:
        if refused := refuse_event(event):
            return _json(refused, 422)
        headers = {"Cache-Control": "no-store"}
        return StreamingResponse(_stream(desk, event), 200, headers, "text/event-stream")

    @app.get("/samples", dependencies=signed_in)
    def samples() -> JSONResponse:
        return _json(Samples(mode=settings.llm_mode, events=list(load_events().values())))

    @app.post("/samples/{event_id}/stream", dependencies=signed_in, response_model=None)
    def sample_stream(event_id: str, desk: TheDesk) -> Response:
        # note: checked here and not on the page, a click there must never cost money
        if settings.llm_mode != "mock":
            raise HTTPException(409, "samples only run with the scripted model")
        event = load_events().get(event_id)
        if event is None:
            raise HTTPException(404, "no such sample")
        return triage_stream(event, desk)

    @app.get("/evals", dependencies=signed_in)
    def evals() -> JSONResponse:
        return _json(eval_results())

    @app.get("/costs", dependencies=signed_in)
    def measured_costs() -> JSONResponse:
        found = costs()
        if found is None:
            raise HTTPException(404, "no costs were measured")
        return _json(found)

    @app.get("/triage/{thread_id}", dependencies=signed_in)
    def triage_view(thread_id: str, desk: TheDesk) -> JSONResponse:
        view = desk.view(thread_id)
        if view is None:
            raise HTTPException(404, "no such run")
        return _json(view)

    @app.post("/triage/{thread_id}/resume")
    def resume(
        thread_id: str,
        body: Decision,
        desk: TheDesk,
        user: Annotated[ApiUser, Depends(_approver)],
    ) -> JSONResponse:
        if desk.view(thread_id) is None:
            raise HTTPException(404, "no such run")
        return _json(desk.resume(thread_id, body.decision, user.name))

    @app.post("/triage/{thread_id}/continue", dependencies=signed_in)
    def carry_on(thread_id: str, desk: TheDesk) -> JSONResponse:
        if desk.view(thread_id) is None:
            raise HTTPException(404, "no such run")
        return _json(desk.carry_on(thread_id))

    @app.get("/cases", dependencies=signed_in)
    def cases(desk: TheDesk) -> JSONResponse:
        return _json(desk.cases())

    return app


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    uvicorn.run(create_app(Settings()), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
