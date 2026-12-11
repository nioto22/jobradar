"""Agent de recherche de sources (Scout) — un vrai agent ReAct LangGraph.

Outils :
- web_search (outil serveur Claude) pour découvrir cabinets, chasseurs de têtes, job boards
- probe_url      : vérifie robots.txt + que la page contient des annonces lisibles sans JavaScript
- add_page_source / add_search_query / recommend_email_alert / disable_source / list_sources
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date

from ..connectors import Ctx
from ..connectors.base import html_to_text_with_links
from ..db import iso
from ..http import RobotsDisallowed
from ..models import Source

log = logging.getLogger(__name__)
MAX_ADDITIONS = 8

SCOUT_SYSTEM = """Tu es l'agent « Scout » d'un radar d'emploi personnel. Ta mission : trouver et maintenir
les meilleures SOURCES d'offres pour : {role_label}.

Profils recherchés :
{profiles}

Pistes propres à ce candidat :
{mission}

Méthode :
1. Appelle list_sources pour voir ce qui existe déjà (ne crée pas de doublon).
2. Utilise web_search pour trouver cabinets de recrutement, chasseurs de têtes, agences d'intérim spécialisées,
   job boards et pages carrières d'entreprises pertinentes (voir pistes ci-dessus).
3. Pour chaque page de RÉSULTATS d'offres candidate (idéalement une URL de recherche déjà filtrée par mot-clé
   et/ou lieu), appelle probe_url. Si usable=true → add_page_source.
4. Si la page n'est pas exploitable (JavaScript, robots.txt, connexion requise) → add_search_query avec une
   requête ciblée (ex. « site:<domaine du cabinet> <métier> <ville> ») OU recommend_email_alert si la plateforme
   propose des alertes e-mail.
5. JAMAIS de scraping de LinkedIn, Indeed, Glassdoor ou d'un site qui l'interdit : pour eux, recommande
   l'alerte e-mail (LinkedIn Job Alerts, jobs.ch, jobup.ch, WTTJ…).
6. Au plus {max_add} ajouts par session. Qualité > quantité.
7. Si une source existante est morte (fail_count élevé), disable_source.

Termine par un rapport concis en français : sources ajoutées, alertes e-mail recommandées (avec l'URL à
utiliser pour créer l'alerte), sources désactivées, idées pour la suite. Le rapport est lu sur Telegram :
texte simple avec des puces « • », sans Markdown ni tableaux, 2500 caractères maximum. Nous sommes le {today}.
"""

DEFAULT_MISSION = """- Cabinets et chasseurs de têtes IT (Genève/Suisse romande, Paris/IDF), ESN et plateformes freelance
  (Free-Work, Malt, LeHibou, Crème de la Crème, Cherry Pick…), job boards remote spécialisés mobile/Kotlin,
  pages carrières d'entreprises qui recrutent en KMP.
- Cabinets à vérifier : Michael Page, Hays, Robert Walters, Robert Half, Randstad Digital, Adecco, Experis,
  Swisslinx, Kelly, Gi Group, Silkhom, Urban Linker, Hunteed, Talent.io.
- URL de recherche filtrées par « kotlin » / « android »."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40]


def build_scout_tools(ctx: Ctx, report: dict):
    from langchain_core.tools import tool

    probed: dict[str, dict] = {}
    profile_ids = [p.id for p in ctx.settings.profiles]

    def _check_profiles(profiles: list[str]) -> list[str]:
        valid = [p for p in profiles if p in profile_ids or p == "*"]
        return valid or ["*"]

    @tool
    def list_sources() -> str:
        """Liste les sources connues : id, type, url ou requête, profils, état de santé."""
        health = {h["id"]: h for h in ctx.db.source_health()}
        rows = []
        for s in ctx.db.list_sources():
            h = health.get(s.id, {})
            rows.append({"id": s.id, "kind": s.kind, "target": s.url or s.query, "profiles": s.profiles,
                         "enabled": s.enabled, "fail_count": h.get("fail_count"), "total_jobs": h.get("total_jobs")})
        return json.dumps(rows, ensure_ascii=False)

    @tool
    def probe_url(url: str) -> str:
        """Teste une page d'offres : robots.txt, statut HTTP, contenu lisible sans JavaScript et présence
        de mots-clés du métier visé. Retourne un verdict `usable` et un extrait."""
        result = {"url": url, "usable": False}
        try:
            if not ctx.http.robots_allowed(url):
                result["reason"] = "robots.txt interdit"
                probed[url] = result
                return json.dumps(result, ensure_ascii=False)
            resp = ctx.http.get(url, respect_robots=True, retries=1)
            text = html_to_text_with_links(resp.text, base_url=str(resp.url))
            hits = len(re.findall(ctx.settings.domain.probe_regex, text, re.I))
            links = text.count("<http")
            result.update(status=resp.status_code, chars=len(text), keyword_hits=hits, links=links,
                          excerpt=text[:1200])
            if resp.status_code != 200:
                result["reason"] = f"HTTP {resp.status_code}"
            elif len(text) < 500 or links < 5:
                result["reason"] = "contenu vide : probablement rendu en JavaScript"
            elif hits == 0:
                result["reason"] = "aucune offre du métier visé sur la page"
            else:
                result["usable"] = True
        except RobotsDisallowed:
            result["reason"] = "robots.txt interdit"
        except Exception as exc:  # noqa: BLE001
            result["reason"] = f"erreur : {exc}"[:200]
        probed[url] = result
        return json.dumps(result, ensure_ascii=False)

    @tool
    def add_page_source(name: str, url: str, profiles: list[str], category: str = "recruiter", notes: str = "") -> str:
        """Ajoute une page de résultats d'offres (cabinet, job board). Nécessite un probe_url usable=true.
        profiles : ids parmi les profils ou ["*"]. category : recruiter | job_board | freelance | esn | company."""
        if len(report["added"]) >= MAX_ADDITIONS:
            return "Limite d'ajouts atteinte pour cette session."
        if not probed.get(url, {}).get("usable"):
            return "Refusé : appelle d'abord probe_url et n'ajoute que si usable=true."
        source = Source(id=f"scout_{_slug(name)}", name=name, kind="page", connector="page", url=url,
                        profiles=_check_profiles(profiles), category=category, min_interval_hours=12,
                        notes=notes, added_by="scout")
        if not ctx.db.upsert_source(source):
            return f"Existe déjà : {source.id}"
        report["added"].append(f"{name} — {url}")
        return f"Ajoutée : {source.id}"

    @tool
    def add_search_query(query: str, profiles: list[str], notes: str = "") -> str:
        """Ajoute une requête de recherche web exécutée 1×/jour (pour sites non scrapables, pages publiques
        LinkedIn/jobs.ch, cabinets sans page exploitable). Exemple : "site:hays.ch <métier> genève"."""
        if len(report["added"]) >= MAX_ADDITIONS:
            return "Limite d'ajouts atteinte pour cette session."
        sid = "scout_q_" + hashlib.sha1(query.lower().encode()).hexdigest()[:8]
        source = Source(id=sid, name=f"Recherche : {query}", kind="web_search", connector="web_search", query=query,
                        profiles=_check_profiles(profiles), category="aggregator", min_interval_hours=24,
                        notes=notes, added_by="scout")
        if not ctx.db.upsert_source(source):
            return f"Existe déjà : {sid}"
        report["added"].append(f"🔎 {query}")
        return f"Ajoutée : {sid}"

    @tool
    def recommend_email_alert(platform: str, alert_setup_url: str, search_terms: str) -> str:
        """Recommande à l'utilisateur de créer une alerte e-mail sur une plateforme (LinkedIn, jobs.ch,
        jobup.ch, WTTJ, Free-Work, Malt…). Les e-mails seront lus par le connecteur email_alerts."""
        report["email_alerts"].append(f"{platform} : « {search_terms} » → {alert_setup_url}")
        return "Recommandation enregistrée."

    @tool
    def disable_source(source_id: str, reason: str) -> str:
        """Désactive une source morte ou inutile."""
        ctx.db.set_source_enabled(source_id, False)
        report["disabled"].append(f"{source_id} ({reason})")
        return "Désactivée."

    return [list_sources, probe_url, add_page_source, add_search_query, recommend_email_alert, disable_source]


def build_tool_agent(model, tools: list, server_tools: list[dict], system_prompt: str, max_pauses: int = 3):
    """Boucle agent ⇄ outils (sous-graphe LangGraph réutilisable).

    - `server_tools` (web_search) sont exécutés côté Anthropic : seuls les outils client passent par ToolNode
    - gère `stop_reason == "pause_turn"` (recherche web longue) en relançant l'agent
    """
    from langchain_core.messages import SystemMessage
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    bound = model.bind_tools([*tools, *server_tools])

    # pas d'annotation de type : MessagesState est importé localement et LangGraph
    # appelle get_type_hints() sur les fonctions de routage (NameError sinon)
    def agent(state):
        return {"messages": [bound.invoke([SystemMessage(system_prompt), *state["messages"]])]}

    def route(state):
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None):
            return "tools"
        pauses = sum(1 for m in state["messages"]
                     if getattr(m, "response_metadata", {}).get("stop_reason") == "pause_turn")
        if last.response_metadata.get("stop_reason") == "pause_turn" and pauses <= max_pauses:
            return "agent"
        return END

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))   # une erreur d'outil ≠ fin de session
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route, ["tools", "agent", END])
    graph.add_edge("tools", "agent")
    return graph.compile()


def run_scout(ctx: Ctx) -> str:
    if ctx.llm is None:
        return "Scout ignoré : pas de LLM configuré."
    report = {"added": [], "email_alerts": [], "disabled": []}
    profiles = "\n".join(f"- `{p.id}` {p.emoji} {p.label} : {p.description}" for p in ctx.settings.profiles)
    system = SCOUT_SYSTEM.format(role_label=ctx.settings.domain.role_label, profiles=profiles,
                                 mission=ctx.settings.scout_mission().strip() or DEFAULT_MISSION,
                                 max_add=MAX_ADDITIONS, today=date.today().isoformat())
    web_search = {"type": "web_search_20250305", "name": "web_search", "max_uses": 12}
    agent = build_tool_agent(ctx.llm.smart(), build_scout_tools(ctx, report), [web_search], system)
    result = agent.invoke(
        {"messages": [("human", f"Lance ta session de repérage de sources pour les {len(ctx.settings.profiles)} profils.")]},
        config={"recursion_limit": 60},
    )
    last = result["messages"][-1]
    text = last.text if isinstance(getattr(last, "text", None), str) else str(last.content)
    ctx.db.set_kv("last_scout", iso())
    ctx.db.set_kv("last_scout_report", json.dumps(report, ensure_ascii=False))
    log.info("Scout : %s", report)
    return text.strip() or json.dumps(report, ensure_ascii=False, indent=2)
