import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobradar.config import Settings  # noqa: E402
from jobradar.connectors import Ctx  # noqa: E402
from jobradar.db import Database  # noqa: E402
from jobradar.http import PoliteHttp  # noqa: E402
from jobradar.models import ExtractedJobs, JobAnalysis, ProfileScore  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------- faux LLM

class _Structured:
    def __init__(self, fn):
        self.fn = fn

    def invoke(self, messages):
        return self.fn(messages)


class FakeModel:
    """Imite ChatAnthropic : with_structured_output / bind_tools / invoke."""

    def __init__(self, analysis_fn=None, extract_fn=None, text="Rapport factice"):
        self.analysis_fn = analysis_fn or default_analysis
        self.extract_fn = extract_fn or (lambda m: ExtractedJobs())
        self.text = text
        self.calls = []

    def with_structured_output(self, schema):
        fn = self.analysis_fn if schema is JobAnalysis else self.extract_fn

        def wrapped(messages):
            self.calls.append((schema.__name__, messages))
            return fn(messages)
        return _Structured(wrapped)

    def bind_tools(self, tools, **_):
        return self

    def invoke(self, messages, **_):
        self.calls.append(("invoke", messages))
        return SimpleNamespace(content=[{"type": "text", "text": self.text}], text=self.text, tool_calls=[],
                               response_metadata={})


class FakeProvider:
    def __init__(self, model: FakeModel | None = None):
        self.model = model or FakeModel()

    def fast(self):
        return self.model

    def smart(self):
        return self.model


def default_analysis(messages) -> JobAnalysis:
    human = messages[-1][1]
    title_line = human.splitlines()[0].lower()
    geneva = "genève" in human.lower() or "geneva" in human.lower()
    remote = "full_remote" in human or "fully remote" in human.lower()
    return JobAnalysis(
        is_mobile_android_role="android" in title_line or "kotlin" in title_line,
        seniority="senior", stack=["Kotlin", "KMP", "Compose"], kmp="multiplatform" in human.lower(),
        compose=True, contract="CDI", remote_policy="full_remote" if remote else "hybrid",
        onsite_days_per_week=None if remote else 2, city="Genève" if geneva else "Paris",
        country="ch" if geneva else "fr", summary_fr="Poste de test.",
        profile_scores=[ProfileScore(profile_id=p, score=75, reason="test")
                        for p in ("geneve", "paris_hybride", "full_remote")],
    )


# ---------------------------------------------------------------------- fixtures pytest

@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings(config_dir=ROOT / "config", data_dir=tmp_path, dry_run=True,
                 anthropic_api_key="test", telegram_token=None, telegram_chat_id=None)
    s.load_yaml()
    return s


@pytest.fixture
def db(settings) -> Database:
    d = Database(settings.db_path)
    d.sync_seed_sources(settings.seed_sources())
    return d


def mock_http(routes: dict[str, tuple[int, str | dict | list]]) -> PoliteHttp:
    """routes : sous-chaîne d'URL -> (status, corps). Le premier motif trouvé gagne."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        for pattern, (status, body) in routes.items():
            if pattern in url:
                if isinstance(body, (dict, list)):
                    return httpx.Response(status, json=body)
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="not found")

    return PoliteHttp(min_delay_s=0, backoff_s=0, transport=httpx.MockTransport(handler))


@pytest.fixture
def make_ctx(settings, db):
    def _make(routes=None, llm=None) -> Ctx:
        return Ctx(settings=settings, http=mock_http(routes or {}), db=db, llm=llm)
    return _make


def load_json(name: str):
    return json.loads(fixture(name))
