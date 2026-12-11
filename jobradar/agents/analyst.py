"""Agent d'étude : déduplication, pré-filtre, analyse LLM structurée, règles métier, scoring par profil.

Design « hybride » : le LLM lit et comprend l'annonce (remote réel, jours sur site, compétences
clés, taux d'activité, salaire…), des règles déterministes appliquent les contraintes dures
(zone, 2 j max sur site, full remote, contrat, employeur exclu) et les ajustements (bonus, taux, salaire).
Tout ce qui est propre au métier vient de `settings.domain` (profiles.yaml › domain).
"""
from __future__ import annotations

import json
import logging
import re

from ..config import Settings
from ..db import Database
from ..llm import is_llm_error
from ..models import Domain, JobAnalysis, Profile, RawJob, normalize

log = logging.getLogger(__name__)

STRONG = r"android|kotlin|\bkmp\b|\bkmm\b|multiplatform|multi-?plateforme|jetpack compose|compose multiplatform"
WEAK = r"\bmobile\b|\bapp(?:lication)?s? mobiles?\b"
EXCLUDE = r"\bstage\b|stagiaire|internship|\bintern\b|alternan|apprenti|werkstudent|praktik"
TITLE_ANY = r"develop|développ|engineer|ingénieur"
US_ONLY = r"\b(us|usa|u\.s\.) only\b|united states only|\bamericas?\b|north america|canada only|\blatam\b|\bapac\b|us time ?zones?"


# ---------------------------------------------------------------------- ingestion & pré-filtre

def ingest(raw_jobs: list[dict], db: Database) -> tuple[list[str], int]:
    """Déduplique (empreinte titre+entreprise) et enregistre. Retourne (ids nouveaux, nb doublons)."""
    new_ids, dupes = [], 0
    for data in raw_jobs:
        job = RawJob.model_validate(data)
        if not job.url or not job.title:
            continue
        job_id, is_new = db.upsert_job(job)
        if is_new:
            new_ids.append(job_id)
        else:
            dupes += 1
    return new_ids, dupes


def prefilter(title: str, description: str, cfg: dict | None = None) -> tuple[bool, str]:
    """Filtre gratuit avant LLM. Retourne (garder, raison)."""
    cfg = cfg or {}

    def rx(key: str, default: str) -> re.Pattern:
        value = cfg.get(key) or default
        return re.compile("|".join(value) if isinstance(value, list) else value, re.I)

    strong, weak = rx("strong", STRONG), rx("weak", WEAK)
    exclude, title_any = rx("exclude", EXCLUDE), rx("title_any", TITLE_ANY)
    if exclude.search(title):
        return False, "exclu (stage/alternance…)"
    if strong.search(title):
        return True, "titre dans la cible"
    if weak.search(title) and (strong.search(description or "") or len(description or "") < 300):
        return True, "titre proche + description compatible"
    if strong.search((description or "")[:1500]) and title_any.search(title):
        return True, "mots-clés cibles dans l'annonce"
    return False, "hors cible"


# ---------------------------------------------------------------------- LLM

ANALYST_SYSTEM = """Tu es l'agent d'étude d'un radar d'emploi personnel. Tu analyses UNE annonce pour le candidat
ci-dessous et tu la notes pour CHACUN des profils de recherche.
Métier visé (is_target_role) : {role_label}.
Compétences différenciantes (bonus_skills_found, à reprendre telles quelles) : {bonus_skills}.

## Candidat
{candidate}

## Profils de recherche (note chacun, 0-100)
{profiles}

## Préférences apprises (feedback Telegram)
{feedback}

## Consignes
- Base-toi uniquement sur l'annonce ; si une info manque, utilise "unknown"/null plutôt que deviner.
- onsite_days_per_week : nombre de jours de présence exigés (ex. « 3 jours de télétravail » sur 5 => 2).
- remote_policy = full_remote seulement si le télétravail total est explicitement possible.
- work_rate_min / work_rate_max : taux d'activité en % s'il est indiqué (« 80-100 % », « temps partiel 80 % »).
- salary_max_fte : borne haute du salaire annuel brut ramenée à 100 % (si l'annonce donne un salaire chiffré).
- Score : {scoring_guide}
- Une ESN/un cabinet/une agence d'intérim n'est pas un défaut en soi ; signale en red_flags : {red_flags_hint}.
- summary_fr : 2 phrases factuelles ({summary_hint}).
"""


def _feedback_block(db: Database) -> str:
    liked = db.feedback_examples("like", 10) + db.feedback_examples("applied", 5)
    nope = db.feedback_examples("nope", 10)
    fmt = lambda rows: "; ".join(f"{r['title']} @ {r['company'] or '?'}" for r in rows) or "—"  # noqa: E731
    return f"Aimé : {fmt(liked)}\nRejeté : {fmt(nope)}"


def _profiles_block(profiles: list[Profile]) -> str:
    return "\n".join(f"- id `{p.id}` — {p.label} : {p.description}" for p in profiles)


def analyze_job(job: dict, llm, settings: Settings, db: Database) -> JobAnalysis:
    raw = json.loads(job["raw"])
    d = settings.domain
    system = ANALYST_SYSTEM.format(candidate=settings.candidate_profile() or "(non renseigné)",
                                   profiles=_profiles_block(settings.profiles), feedback=_feedback_block(db),
                                   role_label=d.role_label, bonus_skills=", ".join(d.bonus_skills) or "—",
                                   scoring_guide=d.scoring_guide, red_flags_hint=d.red_flags_hint,
                                   summary_hint=d.summary_hint)
    sources = ", ".join(sorted({s["via"] or s["source_id"] for s in db.job_sources(job["id"])}))
    human = (
        f"Titre : {job['title']}\nEntreprise : {job['company'] or '?'}\nLieu : {job['location'] or '?'}\n"
        f"Contrat : {raw.get('contract') or '?'}\nSalaire : {raw.get('salary') or '?'}\n"
        f"Indice remote (source) : {raw.get('remote_hint') or '?'}\nSources : {sources}\n\n"
        f"Description :\n{(job['description'] or '(aucune — annonce issue d’une alerte)')[:7000]}"
    )
    structured = llm.with_structured_output(JobAnalysis)
    # Native structured outputs reject this schema ("Schema is too complex"), so tool calling stays;
    # its output is occasionally malformed (stringified list) and a fresh sample usually is not.
    for attempt in (1, 2):
        try:
            result = structured.invoke([("system", system), ("human", human)])
            if result is None:
                raise ValueError("le modèle n'a pas renvoyé d'analyse structurée")
            return result if isinstance(result, JobAnalysis) else JobAnalysis.model_validate(result)
        except Exception as exc:  # noqa: BLE001
            if attempt == 2 or is_llm_error(exc):   # API errors are already retried by the client
                raise
            log.warning("Malformed analysis for %s, retrying once: %s", job["id"], " ".join(str(exc).split())[:600])


# ---------------------------------------------------------------------- règles métier

def _in_area(profile: Profile, text: str) -> bool:
    padded = f" {text} "
    return any(f" {normalize(a)} " in padded for a in profile.location.aliases)


def evaluate(profile: Profile, a: JobAnalysis, job: dict, domain: Domain | None = None) -> tuple[int, list[str], str]:
    """Contraintes dures + ajustements. Retourne (score final, blocages, raison)."""
    domain = domain or Domain()
    ps = next((s for s in a.profile_scores if s.profile_id == profile.id), None)
    score = ps.score if ps else 50
    reason = ps.reason if ps else ""
    blockers: list[str] = []
    raw = json.loads(job.get("raw") or "{}")

    if not a.is_target_role:
        blockers.append("hors métier visé")
    company = normalize(job.get("company"))
    if company and any(normalize(x) in company for x in domain.exclude_companies):
        blockers.append("entreprise exclue")
    if a.contract in ("stage", "alternance"):
        blockers.append(a.contract)
    elif a.contract != "unknown" and a.contract not in profile.contract_types:
        blockers.append(f"contrat {a.contract}")

    loc_text = normalize(" ".join(filter(None, [job.get("location"), a.city, a.country])))
    full_remote = a.remote_policy == "full_remote" or raw.get("remote_hint") == "full_remote"

    if profile.remote == "full_remote":
        if a.remote_policy in ("hybrid", "onsite"):
            blockers.append("pas full remote")
        elif not full_remote:
            score -= 25
            reason += " · remote non confirmé"
        region = normalize(a.remote_region or "")
        if region and re.search(US_ONLY, region, re.I) and not re.search(r"europe|\beu\b|france|worldwide|cet|emea", region):
            blockers.append(f"remote limité à {a.remote_region}")
    else:
        if profile.location:
            # full remote jobs outside the area belong to the full_remote profile, not here
            if loc_text and not _in_area(profile, loc_text):
                blockers.append(f"hors zone ({job.get('location') or a.city})")
            elif not loc_text:
                score -= 15
                reason += " · lieu inconnu"
        if profile.remote == "hybrid_max" and not full_remote:
            days = a.onsite_days_per_week
            if a.remote_policy == "onsite" and days is None:
                blockers.append("100 % sur site")
            elif days is not None and days > (profile.max_onsite_days or 5):
                blockers.append(f"{days:g} j/sem sur site")
            elif days is None:
                score -= 10
                reason += " · jours sur site non précisés"

    # compétences différenciantes (ex. KMP, S&OP) : +N points chacune, 2 au maximum
    wanted = {normalize(b) for b in domain.bonus_skills}
    found = [b for b in a.bonus_skills_found if normalize(b) in wanted or any(w in normalize(b) for w in wanted)]
    score += domain.bonus_points * min(len(found), 2)

    # taux d'activité (ex. 80 % visé)
    target = domain.work_rate_target
    if target and (a.work_rate_min or a.work_rate_max):
        lo, hi = a.work_rate_min or a.work_rate_max, a.work_rate_max or a.work_rate_min
        if lo <= target <= hi:
            score += 5
            reason += f" · {lo}-{hi} % compatible"
        elif lo > target:
            score -= domain.work_rate_penalty
            reason += f" · {lo} % ({target} % à négocier)"

    # attente salariale (salaire ramené à 100 %)
    floor = profile.salary_floor
    if floor and a.salary_max_fte and (a.salary_currency or "").upper() == floor.currency.upper():
        if a.salary_max_fte < 0.9 * floor.amount_fte:
            score -= 15
            reason += f" · salaire max {a.salary_max_fte:,} {floor.currency} < attente".replace(",", " ")

    return max(0, min(100, score)), blockers, reason.strip(" ·")


# ---------------------------------------------------------------------- nœud d'agent

def run_analyst(settings: Settings, db: Database, llm_provider, model_name: str = "") -> dict:
    """Traite les annonces 'new' : pré-filtre, analyse LLM (plafonnée), règles, sauvegarde."""
    stats = {"filtered": 0, "analyzed": 0, "errors": 0, "matched": 0}
    if llm_provider is not None:
        stats["requeued"] = db.requeue_errors()
    pending = db.jobs_with_status("new", limit=2000)
    to_llm = []
    for job in pending:
        keep, why = prefilter(job["title"], job["description"] or "", settings.prefilter)
        if keep:
            to_llm.append(job)
        else:
            db.set_job_status(job["id"], "filtered")
            stats["filtered"] += 1
    if llm_provider is None:
        log.warning("Pas de LLM : %d annonces restent en attente d'analyse", len(to_llm))
        return stats
    llm = llm_provider.fast()
    consecutive_errors = 0
    # priorité : titres pleinement dans la cible, puis les plus anciennes (le retard se vide dans l'ordre)
    to_llm.sort(key=lambda j: (not prefilter(j["title"], "", settings.prefilter)[0], j["first_seen"]))
    for job in to_llm[: settings.max_llm_jobs_per_run]:
        try:
            analysis = analyze_job(job, llm, settings, db)
        except Exception as exc:  # noqa: BLE001
            log.warning("Analyse échouée pour %s : %s", job["id"], exc)
            db.set_job_status(job["id"], "error")
            stats["errors"] += 1
            from ..llm import root_cause
            stats["last_error"] = root_cause(exc)[:400]
            consecutive_errors += 1
            if consecutive_errors >= 3:
                log.error("3 échecs d'analyse consécutifs : arrêt de l'agent d'étude pour ce run (%s)", exc)
                stats["aborted"] = True
                break
            continue
        consecutive_errors = 0
        db.save_analysis(job["id"], analysis, model_name)
        for profile in settings.profiles:
            score, blockers, reason = evaluate(profile, analysis, job, settings.domain)
            db.save_match(job["id"], profile.id, score, reason, blockers)
            if not blockers and score >= settings.notify_threshold:
                stats["matched"] += 1
        db.set_job_status(job["id"], "analyzed")
        stats["analyzed"] += 1
    stats["backlog"] = max(0, len(to_llm) - settings.max_llm_jobs_per_run)
    return stats
