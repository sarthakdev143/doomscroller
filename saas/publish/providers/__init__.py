"""Provider registry: the real httpx providers, or the mock (SAAS_PUBLISH_PROVIDER=mock, never in prod)."""
from __future__ import annotations

from typing import Optional

from ...config import settings
from ..config import publish_settings
from .base import Account, Provider, PublishContext, PublishError, Reconciled, StepResult, TokenSet, UploadFile

__all__ = ["get", "Account", "Provider", "PublishContext", "PublishError", "Reconciled", "StepResult", "TokenSet",
           "UploadFile", "override"]

_overrides: dict[str, Provider] = {}


def override(platform: str, provider: Optional[Provider]) -> None:
    """Tests: put a provider (e.g. a real one over httpx.MockTransport) in place of the configured one."""
    if provider is None:
        _overrides.pop(platform, None)
    else:
        _overrides[platform] = provider


def use_mock() -> bool:
    return publish_settings.provider.strip().lower() == "mock" and not settings.is_prod


def get(platform: str) -> Provider:
    if platform in _overrides:
        return _overrides[platform]
    if use_mock():
        from .mock import MockProvider

        return MockProvider(platform)
    if platform == "youtube":
        from .youtube import YouTubeProvider

        return YouTubeProvider()
    if platform == "instagram":
        from .instagram import InstagramProvider

        return InstagramProvider()
    if platform == "tiktok":
        from .tiktok import TikTokProvider

        return TikTokProvider()
    raise KeyError(platform)
