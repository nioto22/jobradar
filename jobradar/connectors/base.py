"""Socle commun des connecteurs (outils de l'agent de récupération)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..config import Settings
from ..db import Database
from ..http import PoliteHttp
from ..models import Profile, RawJob, Source


class SkipSource(Exception):
    """Source non configurée (clé API absente…) : ignorée sans compter comme un échec."""


@dataclass
class Ctx:
    settings: Settings
    http: PoliteHttp
    db: Database
    llm: Any = None           # LLMProvider (None en mode sans LLM)


Fetcher = Callable[[Source, "Profile | None", Ctx], list[RawJob]]
REGISTRY: dict[str, Fetcher] = {}

# Connecteurs dont la sortie ne dépend pas du profil (une seule exécution par run)
PROFILE_AGNOSTIC: set[str] = set()


def connector(name: str, profile_agnostic: bool = False):
    def deco(fn: Fetcher) -> Fetcher:
        REGISTRY[name] = fn
        if profile_agnostic:
            PROFILE_AGNOSTIC.add(name)
        return fn
    return deco


# ---------------------------------------------------------------------- utilitaires

def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n")
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def html_to_text_with_links(html: str, base_url: str | None = None, max_links: int = 400) -> str:
    """Texte lisible où chaque lien est conservé sous la forme `texte <url>` (utile pour le LLM)."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "header", "footer", "nav"]):
        tag.decompose()
    for i, a in enumerate(soup.find_all("a", href=True)):
        if i >= max_links:
            break
        href = a["href"]
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        if base_url:
            href = urljoin(base_url, href)
        label = a.get_text(" ", strip=True)
        a.replace_with(f"{label} <{href}>" if label else f"<{href}>")
    text = soup.get_text("\n")
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def parse_date(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    for fmt in (None, "%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def keywords_for(profile: Profile | None, source: Source, key: str = "keywords") -> list[str]:
    """Mots-clés : surcharge par connecteur (connector_params) sinon ceux du profil."""
    if profile is None:
        return []
    params = profile.connector_params.get(source.connector, {})
    return params.get(key) or profile.keywords
