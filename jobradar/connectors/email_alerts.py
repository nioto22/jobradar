"""Alertes e-mail : la voie « propre » pour LinkedIn, jobs.ch, jobup.ch, WTTJ, Free-Work, Malt, APEC, Indeed…

Principe : tu crées des alertes d'emploi sur ces plateformes (avec ton compte), elles arrivent
dans une boîte mail (idéalement un libellé Gmail dédié « JobAlerts »), et cet agent les lit en IMAP
(lecture seule, BODY.PEEK => les mails restent non lus). Aucun scraping de LinkedIn.
"""
from __future__ import annotations

import email
import imaplib
import logging
import re
from datetime import datetime, timedelta
from email.policy import default as default_policy
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ..llm import extract_jobs
from ..models import Profile, RawJob, Source
from .base import Ctx, SkipSource, connector, html_to_text_with_links

log = logging.getLogger(__name__)

DEFAULT_SENDERS = (
    r"linkedin\.com|jobs\.ch|jobup\.ch|jobscout24|welcometothejungle|free-work|malt\.|apec\.fr|indeed|"
    r"hellowork|michaelpage|hays|robertwalters|glassdoor|francetravail|himalayas|otta|talent\.io"
)
TRACKING_PARAMS = re.compile(r"^(utm_|trk|tracking|refId|midToken|midSig|trkEmail|eid|otpToken|lipi|ref)", re.I)


def clean_url(url: str) -> str:
    """URL canonique : LinkedIn -> /jobs/view/<id>, suppression des paramètres de tracking."""
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)", url)
    if m:
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}/"
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not TRACKING_PARAMS.match(k)]
    return urlunparse(parts._replace(query=urlencode(query)))


def _message_body(msg: email.message.EmailMessage) -> str:
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return ""
    content = part.get_content()
    return html_to_text_with_links(content) if part.get_content_type() == "text/html" else content


def _sender_platform(sender: str) -> str | None:
    for name, pattern in [("LinkedIn", "linkedin"), ("jobs.ch", r"jobs\.ch"), ("jobup.ch", "jobup"),
                          ("Welcome to the Jungle", "welcometothejungle"), ("Free-Work", "free-work"),
                          ("Malt", "malt"), ("APEC", "apec"), ("Indeed", "indeed"), ("HelloWork", "hellowork")]:
        if re.search(pattern, sender, re.I):
            return name
    return None


@connector("email_alerts", profile_agnostic=True)
def email_alerts(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    s = ctx.settings
    if not (s.imap_host and s.imap_user and s.imap_password):
        raise SkipSource("IMAP non configuré")
    if ctx.llm is None:
        raise SkipSource("LLM requis pour lire les alertes")
    senders = re.compile(source.query or DEFAULT_SENDERS, re.I)
    since = (datetime.now() - timedelta(days=s.imap_lookback_days)).strftime("%d-%b-%Y")
    jobs: list[RawJob] = []
    with imaplib.IMAP4_SSL(s.imap_host) as imap:
        imap.login(s.imap_user, s.imap_password)
        status, _ = imap.select(f'"{s.imap_folder}"', readonly=True)
        if status != "OK":
            raise RuntimeError(f"dossier/libellé IMAP introuvable : « {s.imap_folder} » (vérifie le nom exact "
                               "et, sur Gmail, la case « Afficher dans IMAP » du libellé)")
        _, data = imap.search(None, "SINCE", since)
        for num in (data[0] or b"").split():
            # 1) en-têtes seulement : on ne télécharge pas le corps des mails qui ne sont pas des alertes
            _, head_data = imap.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID DATE)])")
            head = email.message_from_bytes(head_data[0][1], policy=default_policy)
            key = head.get("Message-ID") or f"{head.get('Date')}|{head.get('Subject')}"
            sender = str(head.get("From", ""))
            if ctx.db.email_seen(key) or not senders.search(sender):
                continue
            # 2) corps complet (PEEK : le mail reste non lu)
            _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(msg_data[0][1], policy=default_policy)
            platform = _sender_platform(sender)
            body = _message_body(msg)
            extracted = extract_jobs(ctx.llm.fast(), body,
                                     context=f"E-mail d'alerte de {platform or sender} — sujet : {msg.get('Subject')}",
                                     max_chars=20000, hint=ctx.settings.domain.extract_hint)
            for e in extracted.jobs:
                jobs.append(RawJob(
                    source_id=source.id, title=e.title, company=e.company, location=e.location,
                    url=clean_url(e.url), description=e.snippet, via=e.via or platform,
                ))
            ctx.db.mark_email_seen(key)
    log.info("Alertes e-mail : %d annonces extraites", len(jobs))
    return jobs
