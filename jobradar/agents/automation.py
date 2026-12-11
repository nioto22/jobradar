"""Agent d'automatisation : supervise le réseau.

- avant le run : décide s'il faut relancer le Scout (sources périmées, profil sans résultat)
- après le run : santé des sources (désactivation auto), statistiques, rapport d'anomalies
- à la demande (Telegram) : brouillon de candidature, rapport hebdomadaire
La planification (cron interne) et les commandes Telegram sont dans `telegram_bot.py`.
"""
from __future__ import annotations

import html
import json
import logging
from datetime import datetime, timedelta

from ..config import Settings
from ..db import Database, now

log = logging.getLogger(__name__)
MAX_FAILS = 5


def scout_needed(settings: Settings, db: Database) -> tuple[bool, str]:
    last = db.get_kv("last_scout")
    if not last:
        return True, "premier lancement"
    age = now() - datetime.fromisoformat(last)
    if age >= timedelta(days=settings.scout_every_days):
        return True, f"dernier repérage il y a {age.days} j"
    stats = db.stats(days=7)
    dry = [p.id for p in settings.profiles if stats["per_profile"].get(p.id, {}).get("matches", 0) == 0]
    if dry and age >= timedelta(days=2) and stats["jobs_seen"] > 0:
        return True, f"aucune correspondance depuis 7 j pour : {', '.join(dry)}"
    return False, ""


def housekeeping(db: Database, collect_log: list[dict]) -> dict:
    disabled, failing = [], []
    origin = {s.id: s.added_by for s in db.list_sources()}
    for h in db.source_health():
        if h["enabled"] and h["fail_count"] >= MAX_FAILS:
            if origin.get(h["id"]) == "scout":
                db.set_source_enabled(h["id"], False)
                disabled.append(f"{h['id']} ({h['last_error']})")
            else:   # source du YAML : on alerte sans la couper (souvent une clé à corriger)
                failing.append(f"{h['id']} ({h['last_error']})")
    errors = [f"{e['source_id']}: {e['error']}" for e in collect_log if e["status"] in ("error", "llm_error")]
    llm_down = next((e["error"] for e in collect_log if e["status"] == "llm_error"), None)
    skipped = sorted({e["source_id"] for e in collect_log if e["status"] == "skipped"})
    return {"disabled_sources": disabled, "failing_sources": failing, "errors": errors, "skipped": skipped,
            "llm_error": llm_down}


def run_report(stats: dict) -> str | None:
    """Message de fin de run uniquement s'il y a quelque chose d'utile à signaler."""
    lines = []
    if stats.get("scout_report"):
        import html
        lines.append("🛰️ <b>Scout</b>\n" + html.escape(stats["scout_report"][:3000]))
    if stats.get("disabled_sources"):
        lines.append("🧹 Sources désactivées : " + "; ".join(stats["disabled_sources"]))
    if len(stats.get("errors", [])) >= 3:
        lines.append(f"⚠️ {len(stats['errors'])} erreurs de collecte (voir /sources)")
    if stats.get("failing_sources"):
        lines.append("🟠 Sources en échec répété : " + "; ".join(stats["failing_sources"]))
    if stats.get("llm_error") and not stats.get("aborted"):
        lines.append(f"🛑 API Claude en erreur : {stats['llm_error'][:300]}")
    if stats.get("aborted"):
        lines.append(f"🛑 Agent d'étude interrompu (API Claude) : {stats.get('last_error', '')[:300]}")
    if stats.get("backlog"):
        lines.append(f"⏳ {stats['backlog']} annonces en attente d'analyse (plafond LLM atteint)")
    return "\n\n".join(lines) or None


def weekly_report(settings: Settings, db: Database) -> str:
    s = db.stats(days=7)
    lines = [f"📊 <b>{settings.domain.name} — bilan 7 jours</b>",
             f"Annonces vues : {s['jobs_seen']} · analysées : {s['analyzed']} · notifiées : {s['notified']}",
             f"👍 {s['liked']} · ✅ postulé {s['applied']} · sources actives : {s['sources_enabled']}"]
    for p in settings.profiles:
        pp = s["per_profile"].get(p.id, {"matches": 0, "avg": 0})
        lines.append(f"{p.emoji} {p.label} : {pp['matches']} correspondances (moy. {pp['avg']})")
        for m in db.top_matches(p.id, days=7, limit=3):
            lines.append(f"   • {m['score']} — {html.escape(m['title'])} @ {html.escape(m['company'] or '?')}")
    return "\n".join(lines)


DRAFT_SYSTEM = """Tu rédiges pour le candidat un message de candidature court et percutant (FR, ou EN si
l'annonce est en anglais) : 120-180 mots, ton direct et professionnel, pas de formules creuses.
Mets en avant 2-3 éléments du parcours qui répondent précisément aux exigences de l'annonce
(compétences clés, réalisations chiffrées, niveau de responsabilité). Termine par une proposition d'échange. Puis, séparé par une ligne « --- », donne
3 questions à poser au recruteur. N'invente aucune expérience.

## Candidat
{candidate}"""


def draft_application(settings: Settings, db: Database, llm_provider, job_id: str) -> str:
    job = db.get_job(job_id)
    if not job:
        return "Annonce introuvable."
    if llm_provider is None:
        return "LLM non configuré."
    analysis = db.get_analysis(job_id)
    human = (f"Annonce : {job['title']} chez {job['company'] or '?'} ({job['location'] or '?'})\n"
             f"Analyse : {analysis.model_dump_json() if analysis else '—'}\n\nDescription :\n{(job['description'] or '')[:6000]}")
    msg = llm_provider.smart().invoke([("system", DRAFT_SYSTEM.format(candidate=settings.candidate_profile())),
                                        ("human", human)])
    text = msg.text if hasattr(msg, "text") else str(msg.content)
    db.add_feedback(job_id, "draft")
    return str(text)


def summarize_stats(stats: dict) -> str:
    return json.dumps(stats, ensure_ascii=False, default=str)
