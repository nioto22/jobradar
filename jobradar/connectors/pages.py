"""Pages de cabinets / chasseurs de têtes / job boards découvertes par l'agent Scout,
et requêtes de recherche web (outil serveur `web_search` de Claude)."""
from __future__ import annotations

import hashlib
import json
import logging

from ..http import RobotsDisallowed
from ..llm import extract_jobs
from ..models import Profile, RawJob, Source
from .base import Ctx, SkipSource, connector, html_to_text_with_links
from .email_alerts import clean_url

log = logging.getLogger(__name__)


@connector("page", profile_agnostic=True)
def page(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """Page de résultats d'un cabinet (ex. recherche « kotlin » filtrée Genève).

    - respecte robots.txt (sinon la source est désactivée par l'agent d'automatisation)
    - ne rappelle pas le LLM si le contenu n'a pas changé (hash)
    """
    if not source.url:
        raise SkipSource("url manquante")
    if ctx.llm is None:
        raise SkipSource("LLM requis")
    try:
        resp = ctx.http.get(source.url, respect_robots=True, browser_ua=False)
    except RobotsDisallowed:
        raise RuntimeError("robots.txt interdit cette page") from None
    resp.raise_for_status()
    text = html_to_text_with_links(resp.text, base_url=str(resp.url))
    digest = hashlib.sha1(text.encode()).hexdigest()
    if ctx.db.page_hash(source.id) == digest:
        log.info("%s : contenu inchangé, pas d'appel LLM", source.id)
        return []
    extracted = extract_jobs(ctx.llm.fast(), text, context=f"Page d'offres de {source.name} ({source.url})",
                             hint=ctx.settings.domain.extract_hint)
    ctx.db.set_page_hash(source.id, digest)
    return [RawJob(source_id=source.id, title=e.title, company=e.company, location=e.location,
                   url=clean_url(e.url), description=e.snippet, via=e.via or source.name)
            for e in extracted.jobs]


WEB_SEARCH_PROMPT = """Recherche sur le web des offres d'emploi RÉCENTES (idéalement < 14 jours) correspondant à :
« {query} »
Privilégie les pages d'offres individuelles (sites de cabinets de recrutement, job boards, pages carrières,
pages publiques d'offres LinkedIn/jobs.ch). Liste ensuite chaque offre trouvée : titre, entreprise, lieu, URL, 1 phrase."""


def _search_payload(message) -> str:
    """Aplatit la réponse (texte + résultats de recherche) pour l'extracteur."""
    content = message.content if isinstance(message.content, list) else [{"type": "text", "text": message.content}]
    chunks: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            chunks.append(block.get("text", ""))
        elif block.get("type") == "web_search_tool_result":
            for r in block.get("content") or []:
                if isinstance(r, dict) and r.get("url"):
                    chunks.append(f"- {r.get('title', '')} <{r['url']}> {r.get('page_age') or ''}")
    return "\n".join(chunks)


@connector("web_search", profile_agnostic=True)
def web_search(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """Requête web récurrente exécutée par Claude (outil serveur web_search, ~0,01 $/recherche)."""
    if ctx.llm is None:
        raise SkipSource("LLM requis")
    if not source.query:
        raise SkipSource("query manquante")
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": source.params.get("max_uses", 3)}
    if source.params.get("user_location"):
        tool["user_location"] = {"type": "approximate", **source.params["user_location"]}
    hint = source.profiles[0] if source.profiles and source.profiles[0] != "*" else None
    llm = ctx.llm.fast().bind_tools([tool])
    message = llm.invoke([("human", WEB_SEARCH_PROMPT.format(query=source.query))])
    payload = _search_payload(message)
    extracted = extract_jobs(ctx.llm.fast(), payload, context=f"Résultats de recherche web : {source.query}",
                             hint=ctx.settings.domain.extract_hint)
    log.debug("web_search %s -> %s", source.id, json.dumps([e.url for e in extracted.jobs]))
    return [RawJob(source_id=source.id, title=e.title, company=e.company, location=e.location,
                   url=clean_url(e.url), description=e.snippet, via=e.via or "Recherche web",
                   profile_hint=hint)
            for e in extracted.jobs]
