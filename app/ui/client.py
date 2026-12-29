"""The API as the page sees it. Every refusal is a type of its own, so no screen guesses."""

import re
from typing import Final
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, ValidationError

from app.api.desk import Cases
from app.api.main import Me
from app.graph.runner import RunView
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

    def close(self) -> None:
        self._http.close()

    def _ask[M: BaseModel](
        self, method: str, path: str, model: type[M], body: dict[str, str] | None = None
    ) -> M:
        try:
            answer = self._http.request(method, path, json=body)
        except httpx2.HTTPError as exc:
            raise Unavailable("The API can't be reached.") from exc
        match answer.status_code:
            case 200:
                pass
            case 401:
                raise SignedOut("This token is wrong, expired or was replaced.")
            case 403:
                raise NotAllowed("Your token can't approve or reject.")
            case 404:
                raise NotFound("This run doesn't exist.")
            case 409:
                raise Conflict("This run changed in the meantime.")
            case _:
                raise Unavailable("The API has a problem. Please try again.")
        try:
            return model.model_validate_json(answer.content)
        except ValidationError as exc:
            raise Unavailable("The API answered in a way this page doesn't understand.") from exc
