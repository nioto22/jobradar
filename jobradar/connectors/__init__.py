"""Registre des connecteurs = boîte à outils de l'agent de récupération."""
from . import apis, email_alerts, pages  # noqa: F401  (enregistrement via décorateur)
from .base import PROFILE_AGNOSTIC, REGISTRY, Ctx, SkipSource

__all__ = ["REGISTRY", "PROFILE_AGNOSTIC", "Ctx", "SkipSource"]
