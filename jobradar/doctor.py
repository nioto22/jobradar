"""`python -m jobradar doctor` : diagnostic de chaque dépendance externe, avec la cause racine."""
from __future__ import annotations

import imaplib
import os

from .llm import root_cause


def _check(name: str, fn) -> bool:
    try:
        detail = fn()
        print(f"✅ {name:<16} {detail or ''}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"❌ {name:<16} {root_cause(exc)}")
        return False


def run_doctor(settings, deps) -> int:
    net = [k for k in os.environ if k.lower() in ("https_proxy", "http_proxy", "all_proxy", "anthropic_base_url",
                                                  "ssl_cert_file", "requests_ca_bundle")]
    if net:
        print("ℹ️  variables réseau détectées :", ", ".join(net))
    ok = True

    def claude(model_getter, name):
        def _run():
            if deps.llm is None:
                raise RuntimeError("ANTHROPIC_API_KEY absent")
            msg = model_getter().invoke([("human", "Réponds juste OK")])
            return f"{name} → {str(msg.content)[:20]!r}"
        return _run

    ok &= _check("Claude (fast)", claude(lambda: deps.llm.fast(), settings.model_fast))
    if deps.llm is not None:
        ok &= _check("Claude (smart)", claude(lambda: deps.llm.smart(), settings.model_smart))

    if settings.france_travail_client_id:
        from .connectors.apis import _ft_access_token
        ok &= _check("France Travail", lambda: "jeton OAuth obtenu" if _ft_access_token(deps.ctx) else "")

    if settings.adzuna_app_id:
        def adzuna():
            r = deps.http.get("https://api.adzuna.com/v1/api/jobs/fr/search/1", retries=1,
                              params={"app_id": settings.adzuna_app_id, "app_key": settings.adzuna_app_key,
                                      "what": "kotlin", "results_per_page": 1})
            r.raise_for_status()
            return f"{r.json().get('count', '?')} offres « kotlin » en France"
        ok &= _check("Adzuna", adzuna)

    if settings.telegram_token:
        def telegram():
            r = deps.http.get(f"https://api.telegram.org/bot{settings.telegram_token}/getMe", retries=1)
            r.raise_for_status()
            return f"@{r.json()['result']['username']} · chat_id={settings.telegram_chat_id or 'ABSENT'}"
        ok &= _check("Telegram", telegram)

    if settings.imap_user:
        def imap():
            with imaplib.IMAP4_SSL(settings.imap_host) as box:
                box.login(settings.imap_user, settings.imap_password)
                status, _ = box.select(f'"{settings.imap_folder}"', readonly=True)
                if status != "OK":
                    raise RuntimeError(f"dossier IMAP introuvable : {settings.imap_folder}")
            return f"{settings.imap_user} / {settings.imap_folder}"
        ok &= _check("IMAP", imap)

    return 0 if ok else 1
