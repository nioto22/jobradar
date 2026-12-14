"""Agent de récupération : planifie les couples (source × profil) dus, puis exécute chaque
connecteur en parallèle (fan-out LangGraph via `Send`)."""
from __future__ import annotations

import logging
import time

from ..connectors import PROFILE_AGNOSTIC, REGISTRY, Ctx, SkipSource
from ..llm import is_llm_error, root_cause
from ..models import Profile
from ..redact import redact

log = logging.getLogger(__name__)


def plan_tasks(ctx: Ctx, only_profiles: list[str] | None = None, force: bool = False) -> list[dict]:
    """Liste des tâches de collecte à exécuter pour ce run (respecte min_interval_hours)."""
    profiles: list[Profile] = [p for p in ctx.settings.profiles if not only_profiles or p.id in only_profiles]
    tasks: list[dict] = []
    for src in ctx.db.list_sources(enabled_only=True):
        if src.connector not in REGISTRY:
            log.warning("Connecteur inconnu pour %s : %s", src.id, src.connector)
            continue
        if src.connector in PROFILE_AGNOSTIC:
            if any(src.applies_to(p.id) for p in profiles) and (
                    force or ctx.db.source_due(src.id, "", src.min_interval_hours)):
                tasks.append({"source_id": src.id, "profile_id": None})
            continue
        for p in profiles:
            if src.applies_to(p.id) and (force or ctx.db.source_due(src.id, p.id, src.min_interval_hours)):
                tasks.append({"source_id": src.id, "profile_id": p.id})
    return tasks


def collect_one(task: dict, ctx: Ctx) -> dict:
    """Exécute un connecteur. Ne lève jamais : les erreurs sont journalisées pour l'agent d'automatisation."""
    source = next((s for s in ctx.db.list_sources() if s.id == task["source_id"]), None)
    profile = ctx.settings.profile(task["profile_id"]) if task.get("profile_id") else None
    entry = {"source_id": task["source_id"], "profile_id": task.get("profile_id"), "n": 0, "status": "ok", "error": None}
    if source is None:
        return {"raw_jobs": [], "collect_log": [{**entry, "status": "error", "error": "source introuvable"}]}
    t0 = time.monotonic()
    try:
        jobs = REGISTRY[source.connector](source, profile, ctx)
        entry["n"] = len(jobs)
        ctx.db.record_source_result(source.id, ok=True, n_jobs=len(jobs))
        ctx.db.mark_source_run(source.id, task.get("profile_id") or "")
        raw = [j.model_dump(mode="json") for j in jobs]
    except SkipSource as exc:
        entry.update(status="skipped", error=str(exc))
        raw = []
    except Exception as exc:  # noqa: BLE001
        log.exception("Collecte %s/%s échouée", source.id, task.get("profile_id"))
        if is_llm_error(exc):
            # API Claude injoignable/refusée : on ne compte pas l'échec contre la source
            entry.update(status="llm_error", error=root_cause(exc)[:300])
        else:
            entry.update(status="error", error=redact(f"{type(exc).__name__}: {exc}")[:300])
            ctx.db.record_source_result(source.id, ok=False, error=entry["error"])
        raw = []
    entry["seconds"] = round(time.monotonic() - t0, 1)
    log.info("Collecte %-28s %-14s -> %s (%s)", source.id, task.get("profile_id") or "*", entry["n"], entry["status"])
    return {"raw_jobs": raw, "collect_log": [entry]}
