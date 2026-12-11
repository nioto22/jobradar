"""Configuration : variables d'environnement (.env) + fichiers YAML (profils, sources)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .models import Domain, Profile, Source

ROOT = Path(__file__).resolve().parent.parent


# Variables propres à chaque instance : jamais héritées du .env racine
# (sinon le bot d'une instance posterait dans le Telegram de l'autre).
INSTANCE_ONLY_KEYS = {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IMAP_FOLDER",
                      "JOBRADAR_CONFIG_DIR", "JOBRADAR_DATA_DIR"}


def load_dotenv(path: Path, skip: set[str] | None = None) -> None:
    """Mini-parseur .env (évite une dépendance). N'écrase pas les variables déjà définies."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if skip and key.strip() in skip:
            continue
        os.environ.setdefault(key.strip(), clean_env_value(value))


def instance_dir(name: str) -> Path:
    return ROOT / "instances" / name


def clean_env_value(value: str | None) -> str:
    """Retire un commentaire mal placé : `KEY=   # note` => vide, `KEY=60  # note` => `60`."""
    value = (value or "").strip()
    if value[:1] in ('"', "'"):
        return value[1:].split(value[0], 1)[0]
    if value.startswith("#"):
        return ""
    return re.sub(r"\s+#.*$", "", value).strip()


def _env(name: str, default: str | None = None) -> str | None:
    value = clean_env_value(os.environ.get(name))
    return value if value else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    config_dir: Path = ROOT / "config"
    data_dir: Path = ROOT / "data"
    timezone: str = "Europe/Paris"

    # LLM (Claude API)
    anthropic_api_key: str | None = None
    anthropic_workspace_id: str | None = None   # requis si la clé n'est pas liée à un workspace
    model_fast: str = "claude-haiku-4-5"      # extraction + scoring (volume)
    model_smart: str = "claude-sonnet-5-5"    # scout + brouillons de candidature

    # Telegram
    telegram_token: str | None = None
    telegram_chat_id: str | None = None

    # APIs d'emploi (toutes optionnelles : un connecteur sans clé est simplement ignoré)
    france_travail_client_id: str | None = None
    france_travail_client_secret: str | None = None
    adzuna_app_id: str | None = None
    adzuna_app_key: str | None = None
    serpapi_key: str | None = None
    france_travail_scope: str = "api_offresdemploiv2 o2dsoffre"

    # Boîte mail des alertes (LinkedIn, jobs.ch, jobup, WTTJ, Free-Work…)
    imap_host: str | None = None
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_lookback_days: int = 3

    # Seuils & garde-fous
    notify_threshold: int = 60
    hot_threshold: int = 80
    max_llm_jobs_per_run: int = 60
    max_notifications_per_run: int = 15
    collect_interval_min: int = 180
    quiet_hours: tuple[int, int] = (22, 7)    # pas de collecte/notif entre 22h et 7h
    scout_every_days: int = 7
    contact_email: str = "jobradar@example.com"
    dry_run: bool = False

    instance: str | None = None
    profiles: list[Profile] = field(default_factory=list)
    prefilter: dict = field(default_factory=dict)
    domain: Domain = field(default_factory=Domain)

    @classmethod
    def from_env(cls, dry_run: bool = False, instance: str | None = None) -> "Settings":
        """Instance par défaut : config/, data/, .env à la racine.
        Instance nommée : instances/<nom>/{config,data,.env} ; les clés API absentes de son .env
        (Anthropic, Adzuna, France Travail, SerpAPI, IMAP_USER/PASSWORD) sont héritées du .env racine."""
        instance = instance or _env("JOBRADAR_INSTANCE")
        if instance:
            inst = instance_dir(instance)
            if not inst.exists():
                raise SystemExit(f"Instance inconnue : {inst} n'existe pas")
            load_dotenv(inst / ".env")
            os.environ.setdefault("JOBRADAR_CONFIG_DIR", str(inst / "config"))
            os.environ.setdefault("JOBRADAR_DATA_DIR", str(inst / "data"))
            load_dotenv(ROOT / ".env", skip=INSTANCE_ONLY_KEYS)
        else:
            load_dotenv(ROOT / ".env")
        s = cls(
            instance=instance,
            config_dir=Path(_env("JOBRADAR_CONFIG_DIR", str(ROOT / "config"))),
            data_dir=Path(_env("JOBRADAR_DATA_DIR", str(ROOT / "data"))),
            timezone=_env("TZ", "Europe/Paris"),
            anthropic_api_key=_env("ANTHROPIC_API_KEY"),
            anthropic_workspace_id=_env("ANTHROPIC_WORKSPACE_ID"),
            model_fast=_env("JOBRADAR_MODEL_FAST", "claude-haiku-4-5"),
            model_smart=_env("JOBRADAR_MODEL_SMART", "claude-sonnet-5-5"),
            telegram_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
            france_travail_client_id=_env("FRANCE_TRAVAIL_CLIENT_ID"),
            france_travail_client_secret=_env("FRANCE_TRAVAIL_CLIENT_SECRET"),
            adzuna_app_id=_env("ADZUNA_APP_ID"),
            adzuna_app_key=_env("ADZUNA_APP_KEY"),
            serpapi_key=_env("SERPAPI_KEY"),
            france_travail_scope=_env("FRANCE_TRAVAIL_SCOPE", "api_offresdemploiv2 o2dsoffre"),
            imap_host=_env("IMAP_HOST"),
            imap_user=_env("IMAP_USER"),
            imap_password=_env("IMAP_PASSWORD"),
            imap_folder=_env("IMAP_FOLDER", "INBOX"),
            imap_lookback_days=_env_int("IMAP_LOOKBACK_DAYS", 3),
            notify_threshold=_env_int("NOTIFY_THRESHOLD", 60),
            hot_threshold=_env_int("HOT_THRESHOLD", 80),
            max_llm_jobs_per_run=_env_int("MAX_LLM_JOBS_PER_RUN", 60),
            max_notifications_per_run=_env_int("MAX_NOTIFICATIONS_PER_RUN", 15),
            collect_interval_min=_env_int("COLLECT_INTERVAL_MIN", 180),
            scout_every_days=_env_int("SCOUT_EVERY_DAYS", 7),
            contact_email=_env("CONTACT_EMAIL", "jobradar@example.com"),
            dry_run=dry_run or _env("JOBRADAR_DRY_RUN", "0") == "1",
        )
        s.load_yaml()
        s.data_dir.mkdir(parents=True, exist_ok=True)
        return s

    def load_yaml(self) -> None:
        data = yaml.safe_load((self.config_dir / "profiles.yaml").read_text(encoding="utf-8"))
        self.profiles = [Profile(**p) for p in data["profiles"]]
        self.prefilter = data.get("prefilter") or {}
        self.domain = Domain(**(data.get("domain") or {}))

    def seed_sources(self) -> list[Source]:
        data = yaml.safe_load((self.config_dir / "sources.yaml").read_text(encoding="utf-8"))
        return [Source(**s, added_by="seed") for s in data["sources"]]

    def candidate_profile(self) -> str:
        path = self.config_dir / "candidate.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def scout_mission(self) -> str:
        """Mission du Scout propre à l'instance (config/scout.md), sinon mission générique."""
        path = self.config_dir / "scout.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def profile(self, profile_id: str) -> Profile | None:
        return next((p for p in self.profiles if p.id == profile_id), None)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jobradar.sqlite"
