"""CLI : python -m jobradar <commande>"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import Settings
from .redact import RedactingFormatter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobradar", description="Réseau d'agents de veille emploi (multi-instance)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("-i", "--instance", help="instance à utiliser (dossier instances/<nom>), ex. exemple")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="exécuter un run complet (scout si nécessaire → collecte → étude → notif)")
    p_run.add_argument("--profile", action="append", help="limiter à un profil (répétable)")
    p_run.add_argument("--scout", action="store_true", help="forcer l'agent Scout")
    p_run.add_argument("--no-scout", action="store_true", help="ne jamais lancer le Scout")
    p_run.add_argument("--force", action="store_true", help="ignorer min_interval_hours des sources")
    p_run.add_argument("--dry-run", action="store_true", help="n'envoie rien sur Telegram (affiche en console)")

    sub.add_parser("scout", help="lancer uniquement l'agent Scout et afficher son rapport")
    sub.add_parser("serve", help="bot Telegram + planification (mode conteneur)")
    sub.add_parser("sources", help="lister les sources et leur santé")
    sub.add_parser("stats", help="bilan 7 jours")
    sub.add_parser("graph", help="afficher le graphe LangGraph (Mermaid)")
    sub.add_parser("test-telegram", help="envoyer un message de test")
    sub.add_parser("renotify", help="renvoyer sur Telegram les annonces affichées seulement en dry-run")
    sub.add_parser("doctor", help="tester la configuration : Claude, France Travail, Adzuna, Telegram, IMAP")
    p_en = sub.add_parser("enable", help="réactiver une ou plusieurs sources")
    p_en.add_argument("source_ids", nargs="+")

    args = parser.parse_args(argv)
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s — %(message)s"))
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, handlers=[handler])
    # a crash goes through the redacted logs too (python-telegram-bot puts the token in InvalidToken)
    sys.excepthook = lambda *exc: logging.critical("Erreur fatale", exc_info=exc)
    for noisy in ("httpx", "httpcore", "telegram", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    from .graph import Deps, build_graph, run_pipeline

    settings = Settings.from_env(dry_run=getattr(args, "dry_run", False), instance=args.instance)
    deps = Deps.create(settings)

    if args.cmd == "run":
        report = run_pipeline(deps, force_scout=args.scout, skip_scout=args.no_scout,
                              force_collect=args.force, only_profiles=args.profile)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    elif args.cmd == "scout":
        from .agents.scout import run_scout
        print(run_scout(deps.ctx))
    elif args.cmd == "serve":
        from .telegram_bot import serve
        serve(deps)
    elif args.cmd == "sources":
        for h in deps.db.source_health():
            print(f"{'ON ' if h['enabled'] else 'off'} {h['id']:<36} jobs={h['total_jobs']:<5} "
                  f"fails={h['fail_count']} {h['last_error'] or ''}")
    elif args.cmd == "stats":
        from .agents.automation import weekly_report
        print(weekly_report(settings, deps.db))
    elif args.cmd == "graph":
        print(build_graph(deps).get_graph().draw_mermaid())
    elif args.cmd == "renotify":
        print("notifications réinitialisées :", deps.db.reset_unsent_notifications())
        from .agents.notifier import run_notifier
        print(run_notifier(settings, deps.db, deps.telegram))
    elif args.cmd == "doctor":
        from .doctor import run_doctor
        return run_doctor(settings, deps)
    elif args.cmd == "enable":
        for sid in args.source_ids:
            deps.db.set_source_enabled(sid, True)
            deps.db._exec("UPDATE sources SET fail_count=0 WHERE id=?", (sid,))
            print("réactivée :", sid)
    elif args.cmd == "test-telegram":
        print("message_id:", deps.telegram.send(f"👋 {settings.domain.name} est bien connecté."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
