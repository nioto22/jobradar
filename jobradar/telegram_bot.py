"""Runtime de l'agent d'automatisation : bot Telegram (commandes + feedback) et planification.

Lancement : `python -m jobradar serve` (c'est le processus du conteneur Docker).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import html
import re
import logging
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, filters

from .agents import automation
from .graph import Deps, run_pipeline

log = logging.getLogger(__name__)

HELP = """<b>{name} — commandes</b>
/run [profil] — lancer une collecte maintenant
/scout — relancer l'agent de recherche de sources
/top [profil] — meilleures annonces des 7 derniers jours
/stats — bilan de la semaine
/sources — santé des sources
/profils — profils de recherche
/pause · /resume — suspendre / reprendre les collectes planifiées"""

FEEDBACK_LABEL = {"like": "👍 Intéressé", "nope": "👎 Écarté", "applied": "✅ Postulé"}


def build_app(deps: Deps) -> Application:
    s = deps.settings
    if not s.telegram_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN est requis pour `serve`")
    tz = ZoneInfo(s.timezone)
    help_text = HELP.format(name=html.escape(s.domain.name))
    # concurrent_updates : /run ou /scout (plusieurs minutes) ne bloquent pas les boutons de feedback
    app = Application.builder().token(s.telegram_token).concurrent_updates(True).build()

    async def reply(update: Update, text: str) -> None:
        await update.effective_message.reply_text(text[:4096], parse_mode=ParseMode.HTML,
                                                  disable_web_page_preview=True)

    async def cmd_start(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, f"Ton chat_id : <code>{update.effective_chat.id}</code>\n\n{help_text}")

    app.add_handler(CommandHandler("start", cmd_start))
    if not re.fullmatch(r"-?\d+", s.telegram_chat_id or ""):
        # 1er démarrage : seul /start répond, pour récupérer le chat_id à mettre dans .env
        log.warning("TELEGRAM_CHAT_ID absent ou invalide (%r) : envoie /start au bot puis renseigne-le "
                    "dans .env", s.telegram_chat_id)
        return app
    me = filters.Chat(chat_id=int(s.telegram_chat_id))

    async def pipeline(**options) -> dict | None:
        return await asyncio.to_thread(run_pipeline, deps, **options)

    # ---------------------------------------------------------------- commandes
    async def cmd_help(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, help_text)

    async def cmd_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        only = [a for a in context.args if s.profile(a)] or None
        await reply(update, "🚀 Collecte lancée…")
        report = await pipeline(skip_scout=True, force_collect=True, only_profiles=only)
        if report is None:
            await reply(update, "Un run est déjà en cours.")
        else:
            await reply(update, f"✔️ Terminé : {report.get('collected', 0)} annonces collectées, "
                                f"{report.get('new', 0)} nouvelles, {report.get('analyzed', 0)} analysées, "
                                f"{report.get('sent', 0)} notifiées.")

    async def cmd_scout(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, "🛰️ Scout lancé (quelques minutes)…")
        report = await pipeline(force_scout=True)
        if report is None:
            await reply(update, "Un run est déjà en cours.")

    async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        pid = context.args[0] if context.args and s.profile(context.args[0]) else None
        rows = deps.db.top_matches(pid, days=7, limit=10)
        if not rows:
            await reply(update, "Rien cette semaine pour l'instant.")
            return
        lines = ["🏆 <b>Top 7 jours</b>" + (f" — {pid}" if pid else "")]
        for r in rows:
            p = s.profile(r["profile_id"])
            lines.append(f"{p.emoji if p else '•'} <b>{r['score']}</b> "
                         f"<a href=\"{html.escape(r['url'], quote=True)}\">{html.escape(r['title'])}</a>"
                         f" — {html.escape(r['company'] or '?')}")
        await reply(update, "\n".join(lines))

    async def cmd_stats(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, automation.weekly_report(s, deps.db))

    async def cmd_sources(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        lines = ["🗂️ <b>Sources</b> (actives en premier)"]
        for h in sorted(deps.db.source_health(), key=lambda h: (not h["enabled"], -h["total_jobs"]))[:40]:
            flag = "🟢" if h["enabled"] and not h["fail_count"] else ("🟠" if h["enabled"] else "⚪")
            lines.append(f"{flag} {html.escape(h['id'])} — {h['total_jobs']} annonces"
                         + (f" · {h['fail_count']} échecs" if h["fail_count"] else ""))
        await reply(update, "\n".join(lines))

    async def cmd_profiles(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, "\n\n".join(f"{p.emoji} <b>{p.id}</b> — {html.escape(p.label)}\n{html.escape(p.description)}"
                                        for p in s.profiles))

    async def cmd_pause(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        deps.db.set_kv("paused", "1")
        await reply(update, "⏸️ Collectes planifiées suspendues.")

    async def cmd_resume(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        deps.db.set_kv("paused", "0")
        await reply(update, "▶️ Collectes planifiées reprises.")

    # ---------------------------------------------------------------- feedback (boutons)
    async def on_feedback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        msg = query.message                       # peut être None / inaccessible (vieux message)
        if msg is None or str(msg.chat.id) != str(s.telegram_chat_id):
            await query.answer()
            return
        _, action, job_id = query.data.split(":", 2)
        if action == "draft":
            await query.answer("✍️ Rédaction en cours…")
            text = await asyncio.to_thread(automation.draft_application, s, deps.db, deps.llm, job_id)
            await context.bot.send_message(msg.chat.id, text[:4096], disable_web_page_preview=True)
            return
        if action == "noop":
            await query.answer()
            return
        deps.db.add_feedback(job_id, action)
        await query.answer(FEEDBACK_LABEL.get(action, "OK"))
        buttons = [[InlineKeyboardButton(FEEDBACK_LABEL.get(action, action), callback_data=f"fb:noop:{job_id}"),
                    InlineKeyboardButton("✍️ Brouillon", callback_data=f"fb:draft:{job_id}")]]
        if msg.is_accessible:
            await query.edit_message_reply_markup(InlineKeyboardMarkup(buttons))

    # ---------------------------------------------------------------- planification
    def quiet_now() -> bool:
        start, end = s.quiet_hours
        hour = dt.datetime.now(tz).hour
        return hour >= start or hour < end if start > end else start <= hour < end

    async def scheduled_collect(_: ContextTypes.DEFAULT_TYPE) -> None:
        if deps.db.get_kv("paused") == "1" or quiet_now():
            return
        await pipeline()          # le superviseur décide seul s'il faut relancer le Scout

    async def scheduled_weekly(context: ContextTypes.DEFAULT_TYPE) -> None:
        await context.bot.send_message(s.telegram_chat_id, automation.weekly_report(s, deps.db),
                                       parse_mode=ParseMode.HTML)

    for name, fn in [("aide", cmd_help), ("help", cmd_help), ("run", cmd_run), ("scout", cmd_scout),
                     ("top", cmd_top), ("stats", cmd_stats), ("sources", cmd_sources), ("profils", cmd_profiles),
                     ("pause", cmd_pause), ("resume", cmd_resume)]:
        app.add_handler(CommandHandler(name, fn, filters=me))
    app.add_handler(CallbackQueryHandler(on_feedback, pattern=r"^fb:"))

    app.job_queue.run_repeating(scheduled_collect, interval=s.collect_interval_min * 60, first=30,
                                name="collect")
    # dimanche = 0 dans python-telegram-bot ≥ 20 ; bilan le dimanche à 18h
    app.job_queue.run_daily(scheduled_weekly, time=dt.time(18, 0, tzinfo=tz), days=(0,), name="weekly")
    return app


def serve(deps: Deps) -> None:
    app = build_app(deps)
    log.info("Bot Telegram démarré — collecte toutes les %d min", deps.settings.collect_interval_min)
    app.run_polling(allowed_updates=Update.ALL_TYPES)
