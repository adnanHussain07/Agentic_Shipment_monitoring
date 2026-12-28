"""DeepEval's judge on our own metered client, so its requests count towards the same limit."""

from typing import Any

from deepeval.models import DeepEvalBaseLLM
from shipdesk_core.benchmark import LIVE_MODEL, metered_client
from shipdesk_core.llm import MockAnthropic
from shipdesk_core.metering import Ledger
from shipdesk_core.providers import require_anthropic
from shipdesk_core.schemas import Contract
from shipdesk_core.settings import Settings

from evals.cases import GoldenCase
from evals.record import EvalRun, results_dir

# note: thinking counts towards this limit too
MAX_TOKENS = 16_000


class NoJudge(DeepEvalBaseLLM):  # type: ignore[no-untyped-call]
    """For the metrics that compare in code. DeepEval would ask for an OpenAI key otherwise."""

    def load_model(self, *args: Any, **kwargs: Any) -> Any:
        return self

    def generate(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("this metric must not call a model")

    async def a_generate(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("this metric must not call a model")

    def get_model_name(self, *args: Any, **kwargs: Any) -> str:
        return "none"


class MeteredJudge(DeepEvalBaseLLM):  # type: ignore[no-untyped-call]
    def __init__(
        self, settings: Settings, ledger: Ledger, run_id: str, mock: MockAnthropic | None = None
    ) -> None:
        require_anthropic(settings, "The model judge")
        if settings.llm_mode == "live" and settings.model_judge != LIVE_MODEL:
            raise ValueError(f"only {LIVE_MODEL} is approved for these runs")
        self._model = settings.model_judge
        self._client = metered_client(settings, ledger, run_id, "judge", mock)
        super().__init__(self._model)

    def load_model(self, *args: Any, **kwargs: Any) -> Any:
        return self._client

    def generate(self, prompt: str) -> str:
        # note: deepeval's prompts ask for json and it parses the text itself
        reply = self._client.messages.create(
            model=self._model,
            max_tokens=MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(b.text for b in reply.content if b.type == "text")

    async def a_generate(self, prompt: str) -> str:
        return self.generate(prompt)

    def get_model_name(self, *args: Any, **kwargs: Any) -> str:
        return self._model


class Judgement(Contract):
    event_id: str
    round: int
    run_id: str
    model: str
    score: float
    reason: str


def describe_task(case: GoldenCase) -> str:
    return (
        "Triage this shipment exception from the evidence of the read-only tools and recommend "
        f"one action. Do not carry out any action.\n{case.event.model_dump_json()}"
    )


def save_judgement(judgement: Judgement, run: EvalRun) -> None:
    path = results_dir(run.mode) / "judge.jsonl"
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(judgement.model_dump_json() + "\n")


def load_judgements(mode: str) -> list[Judgement]:
    path = results_dir(mode) / "judge.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Judgement.model_validate_json(line) for line in lines]
