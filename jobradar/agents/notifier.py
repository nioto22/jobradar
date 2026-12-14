"""Agent de notification Telegram : met en forme les meilleures annonces avec boutons de feedback."""
from __future__ import annotations

import html
import json
import logging
import time

from ..config import Settings
from ..db import Database
from ..http import PoliteHttp
from ..redact import redact

log = logging.getLogger(__name__)

REMOTE_LABEL = {"full_remote": "full remote", "hybrid": "hybride", "onsite": "sur site", "unknown": "remote ?"}
ATTRIBUTION = {"remoteok": "Remote OK", "himalayas": "Himalayas"}


def keyboard(job_id: str) -> dict:
    return {"inline_keyboard": [
        [{"text": "👍 Intéressé", "callback_data": f"fb:like:{job_id}"},
         {"text": "👎 Bof", "callback_data": f"fb:nope:{job_id}"}],
        [{"text": "✅ Postulé", "callback_data": f"fb:applied:{job_id}"},
         {"text": "✍️ Brouillon", "callback_data": f"fb:draft:{job_id}"}],
    ]}


def format_job(db: Database, settings: Settings, job_id: str) -> str:
    job = db.get_job(job_id) or {}
    a = db.get_analysis(job_id)
    matches = [m for m in db.matches_for(job_id) if not m["blockers"]]
    e = html.escape
    best = matches[0]["score"] if matches else 0
    head = "🔥 " if best >= settings.hot_threshold else ""
    lines = [f"{head}<b>{e(job.get('title', '?'))}</b>"]

    where = e(job.get("location") or (a.city if a else None) or "?")
    if a:
        remote = REMOTE_LABEL.get(a.remote_policy, "")
        if a.onsite_days_per_week is not None and a.remote_policy != "full_remote":
            remote += f" · {a.onsite_days_per_week:g} j/sem sur site"
        where += f" ({remote})"
    lines.append(f"🏢 {e(job.get('company') or '?')} · 📍 {where}")

    if a:
        details = [a.contract if a.contract != "unknown" else None, a.seniority if a.seniority != "unknown" else None]
        money = a.salary_or_rate or json.loads(job.get("raw") or "{}").get("salary")
        if a.work_rate_min or a.work_rate_max:
            lo, hi = a.work_rate_min or a.work_rate_max, a.work_rate_max or a.work_rate_min
            details.append(f"⏱️ {lo} %" if lo == hi else f"⏱️ {lo}-{hi} %")
        line = " · ".join(filter(None, details))
        if money:
            line += f" · 💰 {e(money)}"
        if line:
            lines.append(f"📄 {line}")
        tech = [f"{b} ✅" for b in a.bonus_skills_found[:3]]
        seen = {b.lower() for b in a.bonus_skills_found}
        tech += [t for t in a.stack if t.lower() not in seen][:4]
        if tech:
            lines.append("🧠 " + e(" · ".join(tech)))

    profiles = {p.id: p for p in settings.profiles}
    score_line = " · ".join(
        f"{profiles[m['profile_id']].emoji} {e(profiles[m['profile_id']].label)} <b>{m['score']}</b>"
        for m in matches[:3] if m["profile_id"] in profiles)
    if score_line:
        lines.append(f"🎯 {score_line}")
    if a and a.summary_fr:
        lines.append(f"📝 {e(a.summary_fr)}")
    if a and a.red_flags:
        lines.append("⚠️ " + e(" · ".join(a.red_flags[:3])))

    links = []
    for src in db.job_sources(job_id)[:3]:
        label = src["via"] or ATTRIBUTION.get(src["source_id"], src["source_id"])
        links.append(f'<a href="{e(src["url"], quote=True)}">{e(label)}</a>')
    lines.append("🔗 " + " · ".join(links))
    return "\n".join(lines)


class Telegram:
    pause_s = 1.1   # limite Telegram : ~1 message/seconde par chat

    def __init__(self, settings: Settings, http: PoliteHttp):
        self.settings = settings
        self.http = http

    @property
    def enabled(self) -> bool:
        return bool(self.settings.telegram_token and self.settings.telegram_chat_id) and not self.settings.dry_run

    def send(self, text: str, reply_markup: dict | None = None) -> str | None:
        if not self.enabled:
            print("\n" + "─" * 60 + f"\n[TELEGRAM dry-run]\n{text}\n")
            return None
        payload = {"chat_id": self.settings.telegram_chat_id, "text": text[:4096], "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        resp = self.http.post(f"https://api.telegram.org/bot{self.settings.telegram_token}/sendMessage", json=payload)
        if resp.status_code != 200:
            log.error("Telegram %s : %s", resp.status_code, redact(resp.text)[:300])
            return None
        time.sleep(self.pause_s)
        return str(resp.json()["result"]["message_id"])


def run_notifier(settings: Settings, db: Database, telegram: Telegram) -> dict:
    limit = settings.max_notifications_per_run
    pending = db.pending_notifications(settings.notify_threshold, limit=500)
    sent = 0
    for item in pending[:limit]:
        text = format_job(db, settings, item["job_id"])
        msg_id = telegram.send(text, keyboard(item["job_id"]))
        if telegram.enabled:            # en dry-run, l'annonce reste à envoyer au prochain vrai run
            db.mark_notified(item["job_id"], msg_id, item["profile_id"], item["score"])
        sent += 1
    overflow = pending[limit:]
    if overflow and telegram.enabled:
        for item in overflow:
            db.mark_notified(item["job_id"], None, item["profile_id"], item["score"])
        telegram.send(f"➕ {len(overflow)} autres annonces au-dessus du seuil ({settings.notify_threshold}). "
                      f"Tape /top pour les voir.")
    return {"sent": sent, "overflow": len(overflow)}
