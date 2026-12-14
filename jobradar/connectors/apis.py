"""Connecteurs vers des API/flux publics et documentés (pas de scraping)."""
from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET

from ..models import Profile, RawJob, Source
from ..redact import redact
from .base import Ctx, SkipSource, connector, html_to_text, keywords_for, parse_date

# ======================================================================= France Travail
FT_TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=%2Fpartenaire"
FT_SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"
_ft_token: dict = {"value": None, "exp": 0.0}


def _ft_access_token(ctx: Ctx) -> str:
    s = ctx.settings
    if not (s.france_travail_client_id and s.france_travail_client_secret):
        raise SkipSource("FRANCE_TRAVAIL_CLIENT_ID/SECRET non configurés")
    if _ft_token["value"] and time.time() < _ft_token["exp"] - 60:
        return _ft_token["value"]
    resp = ctx.http.post(FT_TOKEN_URL, data={
        "grant_type": "client_credentials",
        "client_id": s.france_travail_client_id,
        "client_secret": s.france_travail_client_secret,
        "scope": s.france_travail_scope,
    })
    if resp.status_code != 200:
        raise RuntimeError(f"OAuth France Travail {resp.status_code} : {redact(resp.text)[:300]} — vérifie client_id/secret "
                           "et que l'API « Offres d'emploi v2 » est bien ajoutée à ton application sur francetravail.io")
    payload = resp.json()
    _ft_token.update(value=payload["access_token"], exp=time.time() + payload.get("expires_in", 1400))
    return _ft_token["value"]


@connector("france_travail")
def france_travail(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """API officielle « Offres d'emploi v2 » (gratuite, compte sur francetravail.io)."""
    token = _ft_access_token(ctx)
    params = (profile.connector_params.get("france_travail", {}) if profile else {})
    departements = params.get("departements") or [None]
    jobs: list[RawJob] = []
    for kw in keywords_for(profile, source):
        for dep in departements:
            query = {"motsCles": kw, "publieeDepuis": params.get("publieeDepuis", 7), "range": "0-149"}
            if dep:
                query["departement"] = dep
            resp = ctx.http.get(FT_SEARCH_URL, params=query, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code == 204:
                continue
            resp.raise_for_status()
            for o in resp.json().get("resultats", []):
                lieu = o.get("lieuTravail") or {}
                jobs.append(RawJob(
                    source_id=source.id,
                    external_id=o.get("id"),
                    title=o.get("intitule", "?"),
                    company=(o.get("entreprise") or {}).get("nom"),
                    location=lieu.get("libelle"),
                    url=(o.get("origineOffre") or {}).get("urlOrigine")
                        or f"https://candidat.francetravail.fr/offres/recherche/detail/{o.get('id')}",
                    description=o.get("description", ""),
                    posted_at=parse_date(o.get("dateCreation")),
                    salary=(o.get("salaire") or {}).get("libelle"),
                    contract=o.get("typeContratLibelle") or o.get("typeContrat"),
                    profile_hint=profile.id if profile else None,
                    via="France Travail",
                ))
    return jobs


# ======================================================================= Adzuna (FR + CH)
@connector("adzuna")
def adzuna(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """API Adzuna (clé gratuite sur developer.adzuna.com). `url` du YAML = code pays (fr, ch)."""
    s = ctx.settings
    if not (s.adzuna_app_id and s.adzuna_app_key):
        raise SkipSource("ADZUNA_APP_ID/KEY non configurés")
    country = source.url or "fr"
    params = profile.connector_params.get("adzuna", {}) if profile else {}
    jobs: list[RawJob] = []
    for kw in keywords_for(profile, source):
        query = {
            "app_id": s.adzuna_app_id, "app_key": s.adzuna_app_key,
            "what": kw, "results_per_page": 50, "max_days_old": params.get("max_days_old", 7),
            "sort_by": "date", "content-type": "application/json",
        }
        if params.get("where"):
            query["where"] = params["where"]
            query["distance"] = params.get("distance", 30)
        resp = ctx.http.get(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", params=query)
        resp.raise_for_status()
        for r in resp.json().get("results", []):
            salary = None
            if r.get("salary_min"):
                salary = f"{int(r['salary_min'])}–{int(r.get('salary_max') or r['salary_min'])}"
            jobs.append(RawJob(
                source_id=source.id, external_id=str(r.get("id")),
                title=re.sub(r"</?strong>", "", r.get("title", "?")),
                company=(r.get("company") or {}).get("display_name"),
                location=(r.get("location") or {}).get("display_name"),
                url=r.get("redirect_url", ""), description=html_to_text(r.get("description", "")),
                posted_at=parse_date(r.get("created")), salary=salary,
                contract=r.get("contract_type") or r.get("contract_time"),
                profile_hint=profile.id if profile else None, via="Adzuna",
            ))
    return jobs


# ======================================================================= Remotive
@connector("remotive")
def remotive(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """API publique Remotive (demande : peu d'appels/jour → min_interval_hours élevé)."""
    jobs: list[RawJob] = []
    for kw in keywords_for(profile, source, "search_terms") or ["kotlin", "android"]:
        resp = ctx.http.get("https://remotive.com/api/remote-jobs", params={"search": kw, "limit": 100})
        resp.raise_for_status()
        for j in resp.json().get("jobs", []):
            jobs.append(RawJob(
                source_id=source.id, external_id=str(j.get("id")), title=j.get("title", "?"),
                company=j.get("company_name"), location=j.get("candidate_required_location"),
                url=j.get("url", ""), description=html_to_text(j.get("description", "")),
                posted_at=parse_date(j.get("publication_date")), salary=j.get("salary") or None,
                contract=j.get("job_type"), remote_hint="full_remote", via="Remotive",
                profile_hint=profile.id if profile else None,
            ))
    return jobs


# ======================================================================= Remote OK
@connector("remoteok")
def remoteok(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """API Remote OK — attribution obligatoire (lien vers Remote OK dans la notification)."""
    jobs: list[RawJob] = []
    for tag in keywords_for(profile, source, "tags") or ["kotlin", "android"]:
        resp = ctx.http.get("https://remoteok.com/api", params={"tag": tag}, browser_ua=True)
        resp.raise_for_status()
        for j in resp.json():
            if not isinstance(j, dict) or "position" not in j:   # 1er élément = mentions légales
                continue
            salary = f"{j['salary_min']}–{j['salary_max']} USD" if j.get("salary_min") else None
            jobs.append(RawJob(
                source_id=source.id, external_id=str(j.get("id")), title=j.get("position", "?"),
                company=j.get("company"), location=j.get("location") or "Remote",
                url=j.get("url") or j.get("apply_url", ""), description=html_to_text(j.get("description", "")),
                posted_at=parse_date(j.get("date") or j.get("epoch")), salary=salary,
                remote_hint="full_remote", via="Remote OK",
                profile_hint=profile.id if profile else None,
            ))
    return jobs


# ======================================================================= Himalayas
@connector("himalayas")
def himalayas(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """API Himalayas (search) — attribution obligatoire."""
    jobs: list[RawJob] = []
    for kw in keywords_for(profile, source, "search_terms") or ["kotlin"]:
        resp = ctx.http.get("https://himalayas.app/jobs/api/search", params={"q": kw, "page": 1})
        resp.raise_for_status()
        for j in resp.json().get("jobs", []):
            salary = None
            if j.get("minSalary"):
                salary = f"{j['minSalary']}–{j.get('maxSalary') or j['minSalary']} {j.get('currency') or ''}".strip()
            jobs.append(RawJob(
                source_id=source.id, external_id=j.get("guid"), title=j.get("title", "?"),
                company=j.get("companyName"), location=", ".join(j.get("locationRestrictions") or []) or "Worldwide",
                url=j.get("applicationLink") or j.get("guid", ""),
                description=html_to_text(j.get("description") or j.get("excerpt") or ""),
                posted_at=parse_date(j.get("pubDate")), salary=salary, contract=j.get("employmentType"),
                remote_hint="full_remote", via="Himalayas", profile_hint=profile.id if profile else None,
            ))
    return jobs


# ======================================================================= RSS générique (We Work Remotely…)
@connector("rss", profile_agnostic=True)
def rss(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    if not source.url:
        raise SkipSource("url RSS manquante")
    resp = ctx.http.get(source.url, browser_ua=True)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    jobs: list[RawJob] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        company = None
        if ":" in title:                           # format WWR « Entreprise: Titre »
            company, title = [p.strip() for p in title.split(":", 1)]
        jobs.append(RawJob(
            source_id=source.id, title=title or "?", company=company,
            location=item.findtext("region") or None, url=(item.findtext("link") or "").strip(),
            external_id=item.findtext("guid"), description=html_to_text(item.findtext("description") or ""),
            posted_at=parse_date(item.findtext("pubDate")), remote_hint="full_remote" if source.category == "remote_board" else None,
            via=source.name,
        ))
    return jobs


# ======================================================================= Google Jobs (SerpAPI)
@connector("serpapi_google_jobs")
def serpapi_google_jobs(source: Source, profile: Profile | None, ctx: Ctx) -> list[RawJob]:
    """Google Jobs via SerpAPI : agrège LinkedIn, jobs.ch, Indeed, WTTJ… par une API légale (quota limité)."""
    if not ctx.settings.serpapi_key:
        raise SkipSource("SERPAPI_KEY non configurée")
    params = profile.connector_params.get("serpapi_google_jobs", {}) if profile else {}
    jobs: list[RawJob] = []
    for q in params.get("queries") or keywords_for(profile, source)[:1]:
        query = {"engine": "google_jobs", "q": q, "hl": params.get("hl", "fr"), "api_key": ctx.settings.serpapi_key}
        if params.get("location"):
            query["location"] = params["location"]
        if params.get("gl"):
            query["gl"] = params["gl"]
        if params.get("ltype"):
            query["ltype"] = params["ltype"]          # 1 = télétravail
        resp = ctx.http.get("https://serpapi.com/search.json", params=query, timeout=90, retries=2)
        resp.raise_for_status()
        for j in resp.json().get("jobs_results", []):
            ext = j.get("detected_extensions") or {}
            apply = (j.get("apply_options") or [{}])[0]
            jobs.append(RawJob(
                source_id=source.id, external_id=j.get("job_id"), title=j.get("title", "?"),
                company=j.get("company_name"), location=j.get("location"),
                url=apply.get("link") or j.get("share_link", ""), description=j.get("description", ""),
                contract=ext.get("schedule_type"), remote_hint="full_remote" if ext.get("work_from_home") else None,
                via=(j.get("via") or "Google Jobs").replace("via ", "").replace("par ", ""),
                profile_hint=profile.id if profile else None,
            ))
    return jobs
