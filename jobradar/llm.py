"""Accès aux modèles Claude (via langchain-anthropic) + extracteur générique d'annonces.

Les imports LangChain sont faits à la demande pour que les modules purs (connecteurs,
règles, base) restent testables sans dépendances lourdes.
"""
from __future__ import annotations

import logging
from typing import Any, Protocol

from .models import ExtractedJobs
from .redact import redact

log = logging.getLogger(__name__)


class LLMProvider(Protocol):
    """Interface injectée dans les agents (permet un faux LLM dans les tests)."""

    def fast(self) -> Any: ...
    def smart(self) -> Any: ...


class ClaudeProvider:
    def __init__(self, api_key: str | None, model_fast: str, model_smart: str, workspace_id: str | None = None):
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY manquant")
        self.api_key = api_key
        self.model_fast = model_fast
        self.model_smart = model_smart
        # Pas de brotli : les vieux paquets `brotli` (< 1.2, fréquents sous Anaconda) font planter
        # la décompression httpx (« process() takes no keyword arguments »).
        self.headers = {"Accept-Encoding": "gzip, deflate"}
        if workspace_id:
            self.headers["anthropic-workspace-id"] = workspace_id
        self._cache: dict[str, Any] = {}

    def _model(self, name: str, max_tokens: int) -> Any:
        key = f"{name}:{max_tokens}"
        if key not in self._cache:
            from langchain_anthropic import ChatAnthropic

            self._cache[key] = ChatAnthropic(model=name, api_key=self.api_key, max_tokens=max_tokens,
                                             max_retries=3, timeout=120, default_headers=self.headers)
        return self._cache[key]

    def fast(self) -> Any:
        return self._model(self.model_fast, 4096)

    def smart(self) -> Any:
        return self._model(self.model_smart, 8192)


EXTRACT_SYSTEM = """Tu extrais des offres d'emploi à partir d'un contenu brut (page web d'un cabinet de
recrutement, e-mail d'alerte LinkedIn/jobs.ch/Welcome to the Jungle/Free-Work, ou résultats de recherche).
Règles :
- Ne retourne QUE des offres réellement présentes dans le contenu, jamais inventées.
- `url` : lien direct vers l'offre tel qu'il apparaît dans le contenu (absolu si possible).
- `via` : la plateforme d'origine si identifiable (LinkedIn, jobs.ch, jobup.ch, Indeed, WTTJ, Free-Work, Malt…).
- Ignore les offres manifestement hors sujet, mais garde tout ce qui touche à : {hint}.
- `snippet` : 1 à 3 phrases utiles (stack, remote, contrat, salaire) si disponibles.
"""


def extract_jobs(llm: Any, content: str, context: str, max_chars: int = 30000, hint: str | None = None) -> ExtractedJobs:
    """Appel LLM à sortie structurée : contenu brut -> liste d'annonces."""
    structured = llm.with_structured_output(ExtractedJobs)
    messages = [
        ("system", EXTRACT_SYSTEM.format(hint=hint or "mobile, Android, Kotlin, KMP, Compose, Flutter, iOS")),
        ("human", f"Contexte : {context}\n\n---- CONTENU ----\n{content[:max_chars]}"),
    ]
    try:
        result = structured.invoke(messages)
    except Exception as exc:  # noqa: BLE001 — une page ratée ne doit pas casser le run
        log.warning("Extraction LLM échouée (%s): %s", context, exc)
        return ExtractedJobs()
    if isinstance(result, ExtractedJobs):
        return result
    return ExtractedJobs.model_validate(result) if isinstance(result, dict) else ExtractedJobs()  # None = pas d'appel d'outil


def root_cause(exc: BaseException) -> str:
    """Remonte la chaîne __cause__/__context__ : « Connection error. » -> « ConnectError: [SSL] … »."""
    parts, seen = [], set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(redact(f"{type(exc).__name__}: {exc}".strip())[:200])
        exc = exc.__cause__ or exc.__context__
    return " ← ".join(parts)


def is_llm_error(exc: BaseException) -> bool:
    """Erreur de l'API Claude (clé, réseau, quota) : ce n'est pas la faute de la source."""
    return type(exc).__module__.split(".")[0] in ("anthropic", "langchain_anthropic")
