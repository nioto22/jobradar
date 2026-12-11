"""Modèles de données partagés par les agents."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

# --------------------------------------------------------------------------- config


class Location(BaseModel):
    label: str
    country: str | None = None             # code ISO2 : "ch", "fr"
    aliases: list[str] = Field(default_factory=list)  # villes acceptées (texte normalisé)


class Profile(BaseModel):
    """Un profil de recherche = un « bot » : Genève, Paris hybride, full remote."""

    id: str
    label: str
    emoji: str = "📌"
    description: str                         # lu par l'agent d'étude (LLM)
    keywords: list[str]                      # requêtes envoyées aux sources
    location: Location | None = None         # None => pas de contrainte géographique
    remote: Literal["onsite_ok", "hybrid_max", "full_remote"] = "onsite_ok"
    max_onsite_days: float | None = None
    contract_types: list[str] = Field(default_factory=lambda: ["CDI", "CDD", "freelance", "portage", "interim"])
    salary_floor: "SalaryFloor | None" = None   # attente salariale à 100 % (pénalité si l'offre est en dessous)
    connector_params: dict[str, dict] = Field(default_factory=dict)


class SalaryFloor(BaseModel):
    amount_fte: int                          # brut annuel à 100 %
    currency: str                            # CHF, EUR…


class Domain(BaseModel):
    """Tout ce qui est propre au métier recherché : c'est ce qui rend le moteur réutilisable
    (Android/KMP pour une instance, qualité/industrialisation pour une autre)."""

    name: str = "JobRadar"
    role_label: str = "développeur Android / Kotlin / Kotlin Multiplatform"
    bonus_skills: list[str] = Field(default_factory=lambda: ["Kotlin Multiplatform", "Compose"])
    bonus_points: int = 4                    # par compétence bonus trouvée (plafond : 2 compétences)
    scoring_guide: str = (
        "90+ = match idéal (KMP/Compose, séniorité ok, contraintes respectées) ; 60-80 = bon poste Android "
        "Kotlin ; <40 = hors cible ou contraintes non respectées pour ce profil.")
    red_flags_hint: str = (
        "salaire très bas, stack legacy (Java seul), poste en réalité iOS/Flutter/React Native, "
        "localisation incompatible, annonce floue")
    summary_hint: str = "produit, stack, conditions"
    extract_hint: str = "mobile, Android, Kotlin, KMP, Compose, Flutter, iOS"
    probe_regex: str = r"android|kotlin|kmp|multiplatform|mobile"
    work_rate_target: int | None = None      # taux d'activité visé (%) ; None = ignoré
    work_rate_penalty: int = 10
    exclude_companies: list[str] = Field(default_factory=list)   # ex. employeur actuel


SourceKind = Literal["api", "rss", "email", "page", "web_search"]


class Source(BaseModel):
    """Une source d'annonces : API, flux RSS, alertes e-mail, page de cabinet, recherche web."""

    id: str
    name: str
    kind: SourceKind
    connector: str
    url: str | None = None
    query: str | None = None                 # web_search : requête ; email : regex des expéditeurs
    params: dict = Field(default_factory=dict)  # paramètres libres du connecteur
    profiles: list[str] = Field(default_factory=lambda: ["*"])
    category: str = "job_board"              # job_board | recruiter | freelance | aggregator | esn
    min_interval_hours: float = 3
    enabled: bool = True
    notes: str = ""
    added_by: str = "seed"                   # seed | scout | user
    attribution: str | None = None           # mention obligatoire (RemoteOK, Himalayas…)

    def applies_to(self, profile_id: str) -> bool:
        return "*" in self.profiles or profile_id in self.profiles


# --------------------------------------------------------------------------- annonces

_NOISE = re.compile(
    r"\((?:h\s*/\s*f|f\s*/\s*h|m\s*/\s*w\s*/\s*d|m\s*/\s*f\s*/\s*d|w\s*/\s*m|h/f/x|f/h/x)\)"
    r"|\b(?:h\s*/\s*f|f\s*/\s*h|m\s*/\s*w\s*/\s*d|m/f/d)\b",
    re.I,
)
_COMPANY_SUFFIX = re.compile(r"\b(sa|sas|sasu|sarl|sàrl|ag|gmbh|ltd|inc|llc|group|groupe)\b\.?", re.I)


def normalize(text: str | None) -> str:
    if not text:
        return ""
    text = _NOISE.sub(" ", text)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9+#]+", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def normalize_company(text: str | None) -> str:
    return normalize(_COMPANY_SUFFIX.sub(" ", text or ""))


class RawJob(BaseModel):
    """Annonce brute telle que remontée par un connecteur."""

    source_id: str
    title: str
    company: str | None = None
    location: str | None = None
    url: str
    description: str = ""
    external_id: str | None = None
    posted_at: datetime | None = None
    salary: str | None = None
    contract: str | None = None
    remote_hint: str | None = None
    profile_hint: str | None = None
    via: str | None = None                   # « LinkedIn », « jobs.ch »… pour les alertes / agrégateurs

    def fingerprint(self) -> str:
        """Clé de déduplication inter-sources : titre + entreprise normalisés."""
        company = normalize_company(self.company) or normalize(self.via or self.source_id)
        base = f"{normalize(self.title)}|{company}"
        return hashlib.sha1(base.encode()).hexdigest()[:12]


# --------------------------------------------------------------------------- sortie LLM


class ProfileScore(BaseModel):
    profile_id: str = Field(description="Identifiant du profil évalué")
    score: int = Field(ge=0, le=100, description="Adéquation 0-100 de l'annonce avec CE profil")
    reason: str = Field(description="Justification courte (≤ 20 mots)")


class JobAnalysis(BaseModel):
    """Schéma de sortie structurée de l'agent d'étude (générique : le métier vient de `Domain`)."""

    is_target_role: bool = Field(
        validation_alias=AliasChoices("is_target_role", "is_mobile_android_role"),
        description="Vrai si le poste correspond au métier visé décrit dans les consignes")
    seniority: Literal["junior", "mid", "senior", "lead", "manager", "director", "unknown"] = "unknown"
    stack: list[str] = Field(default_factory=list, description="Compétences / technologies / normes clés citées")
    bonus_skills_found: list[str] = Field(
        default_factory=list,
        description="Parmi les compétences différenciantes listées dans les consignes, celles que l'annonce demande")
    contract: Literal["CDI", "CDD", "freelance", "portage", "interim", "stage", "alternance", "unknown"] = "unknown"
    remote_policy: Literal["full_remote", "hybrid", "onsite", "unknown"] = "unknown"
    onsite_days_per_week: float | None = Field(None, description="Jours sur site par semaine si indiqué")
    remote_region: str | None = Field(None, description="Zone autorisée pour le remote (France, UE, CET…)")
    work_rate_min: int | None = Field(None, description="Taux d'activité minimum en % (ex. « 80-100 % » => 80)")
    work_rate_max: int | None = Field(None, description="Taux d'activité maximum en % (ex. « 80-100 % » => 100)")
    city: str | None = None
    country: str | None = Field(None, description="Code ISO2 en minuscules")
    salary_or_rate: str | None = Field(None, description="Salaire annuel ou TJM tel qu'indiqué")
    salary_max_fte: int | None = Field(None, description="Borne haute du salaire annuel brut ramené à 100 %, si chiffré")
    salary_currency: str | None = Field(None, description="Devise du salaire (CHF, EUR…)")
    language: str | None = Field(None, description="Langue de travail principale")
    company_type: Literal["end_client", "esn_consulting", "recruitment_agency", "startup", "unknown"] = "unknown"
    summary_fr: str = Field(description="Résumé en 2 phrases max, en français")
    red_flags: list[str] = Field(default_factory=list)
    profile_scores: list[ProfileScore] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _legacy_fields(cls, data):
        """Compatibilité avec les analyses déjà stockées (champs kmp / compose de la v1)."""
        if isinstance(data, dict) and ("kmp" in data or "compose" in data):
            data = dict(data)
            found = list(data.get("bonus_skills_found") or [])
            if data.pop("kmp", False):
                found.append("Kotlin Multiplatform")
            if data.pop("compose", False):
                found.append("Compose")
            data["bonus_skills_found"] = found
        return data

    @field_validator("profile_scores", "stack", "red_flags", "bonus_skills_found", mode="before")
    @classmethod
    def _decode_json_string(cls, value):
        """Le modèle sérialise parfois une liste en chaîne JSON (« '[{"profile_id": …}]' »)."""
        return decode_json_list(value)


def decode_json_list(value):
    """Tool-call output sometimes holds a list as a string: decode it, never split JSON into fragments."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return []
    if text[0] not in "[{":
        return [v.strip() for v in text.split(",") if v.strip()]   # "Kotlin, Compose"
    try:
        decoded, _ = json.JSONDecoder().raw_decode(text)   # ignores trailing text after the JSON value
    except json.JSONDecodeError as exc:
        raise ValueError(f"unparseable JSON list from the model: {exc}") from exc
    return decoded if isinstance(decoded, list) else [decoded]


class ExtractedJob(BaseModel):
    title: str
    company: str | None = None
    location: str | None = None
    url: str
    snippet: str = ""
    posted: str | None = None
    via: str | None = None


class ExtractedJobs(BaseModel):
    """Sortie de l'extracteur LLM (pages de cabinets, e-mails d'alerte, recherche web)."""

    jobs: list[ExtractedJob] = Field(default_factory=list)

    @field_validator("jobs", mode="before")
    @classmethod
    def _decode_json_string(cls, value):
        return decode_json_list(value)


Profile.model_rebuild()
