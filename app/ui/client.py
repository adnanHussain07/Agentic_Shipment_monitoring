"""The API as the page sees it. Every refusal is a type of its own, so no screen guesses."""

import json
import re
from collections.abc import Iterator
from typing import Any, Final
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ValidationError

from app.api.desk import Cases
from app.api.main import Me
from app.api.reports import Costs, Evals, Samples
from app.graph.runner import Progress, RunView
from app.graph.state import DecisionValue

# note: a decision runs the action too, so it takes longer than reading
SECONDS: Final = 60.0
# note: anything else can't be a token, and could break the header it is sent in
_TOKEN: Final = re.compile(r"[\w.~+/=-]{1,512}", re.ASCII)


class ApiProblem(Exception):
    """The text is for the person at the screen."""


class SignedOut(ApiProblem):
    pass


class NotAllowed(ApiProblem):
    pass


class NotFound(ApiProblem):
    pass


class Conflict(ApiProblem):
    """The run is no longer in the state that the screen showed."""


class Unavailable(ApiProblem):
    pass


def _refuse(status: int) -> None:
    match status:
        case 200:
            return
        case 401:
            raise SignedOut("This token is wrong, expired or was replaced.")
        case 403:
            raise NotAllowed("Your token can't approve or reject.")
        case 404:
            raise NotFound("This doesn't exist.")
        case 409:
            raise Conflict("This isn't possible any more. Load the page again.")
        case _:
            raise Unavailable("The API has a problem. Please try again.")


class DeskClient:
    def __init__(self, url: str, token: str) -> None:
        if not _TOKEN.fullmatch(token):
            raise SignedOut("This is not a valid token.")
        self._http = httpx2.Client(
            base_url=url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=SECONDS,
            # note: a proxy from the environment would get to see the token
            trust_env=False,
        )

    def me(self) -> Me:
        return self._ask("GET", "/me", Me)

    def cases(self) -> Cases:
        return self._ask("GET", "/cases", Cases)

    def run(self, thread_id: str) -> RunView:
        return self._ask("GET", f"/triage/{quote(thread_id, safe='')}", RunView)

    def decide(self, thread_id: str, decision: DecisionValue) -> RunView:
        path = f"/triage/{quote(thread_id, safe='')}/resume"
        return self._ask("POST", path, RunView, {"decision": decision})

    def samples(self) -> Samples:
        return self._ask("GET", "/samples", Samples)

    def evals(self) -> Evals:
        return self._ask("GET", "/evals", Evals)

    def costs(self) -> Costs:
        return self._ask("GET", "/costs", Costs)

    def start_sample(self, event_id: str) -> Iterator[Progress | RunView]:
        """Every step as it happens, then the run."""
        path = f"/samples/{quote(event_id, safe='')}/stream"
        try:
            with self._http.stream("POST", path) as answer:
                _refuse(answer.status_code)
                name = ""
                for line in answer.iter_lines():
                    if line.startswith("event: "):
                        name = line.removeprefix("event: ")
                    elif line.startswith("data: "):
                        data: dict[str, Any] = json.loads(line.removeprefix("data: "))
                        if name == "progress":
                            yield Progress.model_validate(data)
                        elif name == "result":
                            yield RunView.model_validate(data)
                            return
                        elif name == "error":
                            raise Unavailable(f"The run stopped: {data['message']}.")
        except httpx2.HTTPError as exc:
            raise Unavailable("The connection broke. The run may still be going on.") from exc
        except (ValidationError, ValueError, KeyError) as exc:
            raise Unavailable("The API answered in a way this page doesn't understand.") from exc
        raise Unavailable("The answer ended too early. The run may still be going on.")

    def close(self) -> None:
        self._http.close()

    def _ask[M: BaseModel](
        self, method: str, path: str, model: type[M], body: dict[str, str] | None = None
    ) -> M:
        try:
            answer = self._http.request(method, path, json=body)
        except httpx2.HTTPError as exc:
            raise Unavailable("The API can't be reached.") from exc
        _refuse(answer.status_code)
        try:
            return model.model_validate_json(answer.content)
        except ValidationError as exc:
            raise Unavailable("The API answered in a way this page doesn't understand.") from exc
