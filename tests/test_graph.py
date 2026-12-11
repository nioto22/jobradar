"""Test d'intégration du graphe LangGraph complet (nécessite les dépendances de requirements.txt)."""
import pytest

pytest.importorskip("langgraph")

from conftest import FakeProvider, load_json, mock_http  # noqa: E402

from jobradar.agents.notifier import Telegram  # noqa: E402
from jobradar.db import iso  # noqa: E402
from jobradar.graph import Deps, build_graph, run_pipeline  # noqa: E402


def _deps(settings, db):
    http = mock_http({
        "remoteok.com/api": (200, load_json("remoteok.json")),
        "himalayas.app": (200, load_json("himalayas.json")),
        "remotive.com": (200, {"jobs": []}),
        "weworkremotely.com": (200, "<rss><channel></channel></rss>"),
    })
    return Deps(settings=settings, db=db, http=http, llm=FakeProvider(), telegram=Telegram(settings, http))


def test_graph_compiles_and_draws(settings, db):
    mermaid = build_graph(_deps(settings, db)).get_graph().draw_mermaid()
    for node in ("supervisor", "scout", "collect", "analyze", "notify", "automation"):
        assert node in mermaid


def test_full_run_without_scout(settings, db, capsys):
    db.set_kv("last_scout", iso())          # scout récent => le superviseur ne le relance pas
    for sid in ("email_alerts", "ws_geneve_recruteurs", "ws_geneve_kmp", "ws_paris_kmp", "ws_remote_kmp",
                "ws_freelance_kmp", "ws_linkedin_public"):
        db.set_source_enabled(sid, False)
    report = run_pipeline(_deps(settings, db), only_profiles=["full_remote"])
    assert report["collected"] >= 3
    assert report["new"] >= 2
    assert report["sent"] >= 1
    assert "[TELEGRAM dry-run]" in capsys.readouterr().out


def test_scout_subgraph_compiles(settings, db):
    """Régression : NameError 'MessagesState' via get_type_hints sur les fonctions du sous-graphe."""
    from conftest import FakeModel
    from jobradar.agents.scout import build_scout_tools, build_tool_agent
    report = {"added": [], "email_alerts": [], "disabled": []}
    ctx = _deps(settings, db).ctx
    agent = build_tool_agent(FakeModel(), build_scout_tools(ctx, report),
                             [{"type": "web_search_20250305", "name": "web_search"}], "system")
    assert "tools" in agent.get_graph().draw_mermaid()
