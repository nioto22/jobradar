"""Réseau agentique LangGraph.

    START → supervisor ─(scout nécessaire ?)─→ scout ─┐
                     └───────────────────────────────→ plan ─(Send ×N)→ collect ─→ analyze → notify → automation → END

- supervisor / automation : agent d'automatisation (décisions + santé + rapport)
- scout                   : agent de recherche de sources (ReAct + web_search)
- plan / collect          : agent de récupération (fan-out parallèle, un connecteur = un outil)
- analyze                 : agent d'étude (LLM à sortie structurée + règles)
- notify                  : agent de notification Telegram
"""
from __future__ import annotations

import logging
import operator
import threading
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from .agents import automation
from .agents.analyst import ingest, run_analyst
from .agents.collector import collect_one, plan_tasks
from .agents.notifier import Telegram, run_notifier
from .agents.scout import run_scout
from .config import Settings
from .connectors import Ctx
from .db import Database
from .http import PoliteHttp
from .redact import redact

log = logging.getLogger(__name__)


class RadarState(TypedDict, total=False):
    run_id: str
    force_scout: bool
    skip_scout: bool
    force_collect: bool
    only_profiles: list[str] | None
    scout_reason: str
    scout_report: str
    raw_jobs: Annotated[list[dict], operator.add]
    collect_log: Annotated[list[dict], operator.add]
    new_job_ids: list[str]
    analysis_stats: dict
    notify_stats: dict
    report: dict


@dataclass
class Deps:
    settings: Settings
    db: Database
    http: PoliteHttp
    llm: Any            # LLMProvider | None
    telegram: Telegram

    @property
    def ctx(self) -> Ctx:
        return Ctx(settings=self.settings, http=self.http, db=self.db, llm=self.llm)

    @classmethod
    def create(cls, settings: Settings, llm: Any = "auto") -> "Deps":
        from .llm import ClaudeProvider

        db = Database(settings.db_path)
        db.sync_seed_sources(settings.seed_sources())
        http = PoliteHttp(contact_email=settings.contact_email)
        if llm == "auto":
            llm = ClaudeProvider(settings.anthropic_api_key, settings.model_fast, settings.model_smart,
                                 settings.anthropic_workspace_id) \
                if settings.anthropic_api_key else None
        return cls(settings=settings, db=db, http=http, llm=llm, telegram=Telegram(settings, http))


def build_graph(deps: Deps):
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Send

    ctx = deps.ctx

    # ---------------------------------------------------------------- agent d'automatisation (amont)
    def supervisor(state: RadarState) -> dict:
        if state.get("skip_scout") or deps.llm is None:
            return {"scout_reason": ""}
        if state.get("force_scout"):
            return {"scout_reason": "demandé"}
        needed, why = automation.scout_needed(deps.settings, deps.db)
        return {"scout_reason": why if needed else ""}

    def route_supervisor(state: RadarState) -> str:
        return "scout" if state.get("scout_reason") else "plan"

    # ---------------------------------------------------------------- agent Scout
    def scout(state: RadarState) -> dict:
        log.info("Scout lancé (%s)", state.get("scout_reason"))
        try:
            return {"scout_report": run_scout(ctx)}
        except Exception as exc:  # noqa: BLE001
            log.exception("Scout en échec")
            return {"scout_report": redact(f"Scout en échec : {exc}")}

    # ---------------------------------------------------------------- agent de récupération
    def plan(state: RadarState) -> dict:
        return {}

    def fan_out(state: RadarState):
        tasks = plan_tasks(ctx, state.get("only_profiles"), force=state.get("force_collect", False))
        log.info("%d tâches de collecte", len(tasks))
        return [Send("collect", {"task": t}) for t in tasks] or ["analyze"]

    def collect(payload: dict) -> dict:
        return collect_one(payload["task"], ctx)

    # ---------------------------------------------------------------- agent d'étude
    def analyze(state: RadarState) -> dict:
        new_ids, dupes = ingest(state.get("raw_jobs", []), deps.db)
        model = deps.settings.model_fast if deps.llm else ""
        stats = run_analyst(deps.settings, deps.db, deps.llm, model_name=model)
        stats.update(collected=len(state.get("raw_jobs", [])), new=len(new_ids), duplicates=dupes)
        log.info("Analyse : %s", stats)
        return {"new_job_ids": new_ids, "analysis_stats": stats}

    # ---------------------------------------------------------------- agent de notification
    def notify(state: RadarState) -> dict:
        return {"notify_stats": run_notifier(deps.settings, deps.db, deps.telegram)}

    # ---------------------------------------------------------------- agent d'automatisation (aval)
    def finalize(state: RadarState) -> dict:
        hk = automation.housekeeping(deps.db, state.get("collect_log", []))
        report = {**state.get("analysis_stats", {}), **state.get("notify_stats", {}), **hk,
                  "scout_report": state.get("scout_report", "")}
        message = automation.run_report(report)
        if message:
            deps.telegram.send(message)
        deps.db.finish_run(state["run_id"], {k: v for k, v in report.items() if k != "scout_report"})
        return {"report": report}

    g = StateGraph(RadarState)
    g.add_node("supervisor", supervisor)
    g.add_node("scout", scout)
    g.add_node("plan", plan)
    g.add_node("collect", collect)
    g.add_node("analyze", analyze)
    g.add_node("notify", notify)
    g.add_node("automation", finalize)

    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", route_supervisor, ["scout", "plan"])
    g.add_edge("scout", "plan")
    g.add_conditional_edges("plan", fan_out, ["collect", "analyze"])
    g.add_edge("collect", "analyze")
    g.add_edge("analyze", "notify")
    g.add_edge("notify", "automation")
    g.add_edge("automation", END)
    return g.compile()


_run_lock = threading.Lock()


def run_pipeline(deps: Deps, **options) -> dict | None:
    """Exécute un run complet. Retourne None si un run est déjà en cours."""
    if not _run_lock.acquire(blocking=False):
        log.warning("Run déjà en cours, ignoré")
        return None
    try:
        run_id = uuid.uuid4().hex[:10]
        deps.db.start_run(run_id)
        graph = build_graph(deps)
        state = graph.invoke({"run_id": run_id, **options}, config={"recursion_limit": 100})
        return state.get("report")
    finally:
        _run_lock.release()
