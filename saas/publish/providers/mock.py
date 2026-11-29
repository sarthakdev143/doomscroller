"""A provider with no network, for tests and for clicking through the flow locally (SAAS_PUBLISH_PROVIDER=mock).

The authorize "page" is our own callback: `authorize_url` points straight back at it with a fake code, so the
whole connect flow runs in a browser without any platform app. Refused when SAAS_ENV=prod (providers.get).

Tests steer it through class-level knobs:
    MockProvider.script[platform] = [PublishError(...), StepResult(...), ...]   # next outcomes of publish/poll
    MockProvider.accounts[platform] = "acct-2"                                  # who the next token belongs to
    MockProvider.reconcile_with[platform] = Reconciled(...)
    MockProvider.calls                                                          # (platform, method, detail) log
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

from .base import Account, PublishContext, PublishError, Reconciled, StepResult, TokenSet

LABELS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels", "tiktok": "TikTok"}


class MockProvider:
    script: dict[str, list] = {}
    accounts: dict[str, str] = {}
    reconcile_with: dict[str, Reconciled] = {}
    creator: dict[str, dict] = {}
    calls: list[tuple] = []
    units = {"youtube": 1}  # one call from the videos.insert bucket
    SCOPES = {"youtube": ["https://www.googleapis.com/auth/youtube.upload",
                          "https://www.googleapis.com/auth/youtube.readonly"],
              "instagram": ["instagram_business_basic", "instagram_business_content_publish"],
              "tiktok": ["user.info.basic", "video.publish", "video.upload"]}

    def __init__(self, platform: str):
        self.platform = platform
        self.label = LABELS[platform]
        self.quota_platform = "youtube" if platform == "youtube" else None

    @classmethod
    def reset(cls) -> None:
        cls.script, cls.accounts, cls.reconcile_with, cls.creator, cls.calls = {}, {}, {}, {}, []

    def _log(self, method: str, detail=None) -> None:
        MockProvider.calls.append((self.platform, method, detail))

    def configured(self) -> bool:
        return True

    def scopes(self) -> list[str]:
        return list(MockProvider.SCOPES[self.platform])

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str:
        return f"{redirect_uri}?{urlencode({'code': 'mock-' + secrets.token_hex(6), 'state': state})}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet:
        self._log("exchange_code", code)
        if not code.startswith("mock-"):
            raise PublishError("oauth_exchange", "Mock refused the code.", kind="account")
        acct = MockProvider.accounts.get(self.platform, f"{self.platform}-acct-1")
        now = datetime.now(timezone.utc)
        return TokenSet(access_token=f"at-{acct}-{secrets.token_hex(4)}", refresh_token=f"rt-{acct}-{secrets.token_hex(4)}",
                        expires_at=now + timedelta(hours=1), refresh_expires_at=now + timedelta(days=365),
                        scopes=self.scopes(), account_hint=acct)

    def needs_refresh(self, tokens: TokenSet, now: datetime) -> bool:
        return tokens.expires_at is not None and tokens.expires_at <= now + timedelta(minutes=5)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        self._log("refresh")
        nxt = self._next("refresh")
        if isinstance(nxt, PublishError):
            raise nxt
        now = datetime.now(timezone.utc)
        acct = (tokens.access_token or "at-x-").split("-")[1:-1]
        return TokenSet(access_token=f"at-{'-'.join(acct) or 'x'}-{secrets.token_hex(4)}",
                        refresh_token=tokens.refresh_token, expires_at=now + timedelta(hours=1),
                        refresh_expires_at=tokens.refresh_expires_at, scopes=tokens.scopes,
                        account_hint=tokens.account_hint)

    def account(self, access_token: str, hint: Optional[str] = None) -> Account:
        self._log("account")
        acct = MockProvider.accounts.get(self.platform) or hint or f"{self.platform}-acct-1"
        if access_token.startswith("at-"):
            acct = MockProvider.accounts.get(self.platform) or "-".join(access_token.split("-")[1:-1]) or acct
        return Account(account_id=acct, name=f"Test {self.label} account", handle=f"@{acct}",
                       avatar_url=None, meta={"account_type": "MEDIA_CREATOR"})

    def revoke(self, tokens: TokenSet) -> bool:
        self._log("revoke")
        return True

    def creator_info(self, access_token: str) -> dict:
        self._log("creator_info")
        if self.platform != "tiktok":
            return {}
        return MockProvider.creator.get(self.platform) or {
            "nickname": "Test creator", "username": "testcreator", "avatar_url": None,
            "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
            "comment_disabled": False, "duet_disabled": False, "stitch_disabled": True,
            "max_video_post_duration_sec": 600}

    def publish_units(self) -> int:
        return MockProvider.units.get(self.platform, 0)

    def _next(self, method: str):
        queue = MockProvider.script.get(self.platform) or []
        if queue and (not isinstance(queue[0], tuple) or queue[0][0] == method):
            item = queue.pop(0)
            return item[1] if isinstance(item, tuple) else item
        return None

    def publish(self, ctx: PublishContext) -> StepResult:
        self._log("publish", {"title": ctx.title, "mode": ctx.mode, "options": dict(ctx.options),
                              "publish_at": ctx.publish_at, "size": ctx.file.size if ctx.file else None,
                              "account_id": ctx.account_id})
        ref = f"ref-{secrets.token_hex(4)}"
        ctx.save(remote_ref=ref, upload_session=f"https://upload.example.invalid/{ref}")
        nxt = self._next("publish")
        if isinstance(nxt, PublishError):
            raise nxt
        if isinstance(nxt, StepResult):
            return nxt
        if self.platform == "youtube":
            return StepResult(state="published", remote_id=f"yt-{ref}", remote_url=f"https://www.youtube.com/shorts/{ref}")
        return StepResult(state="processing", poll_after_s=0)

    def poll(self, ctx: PublishContext, remote_ref: str) -> StepResult:
        self._log("poll", remote_ref)
        nxt = self._next("poll")
        if isinstance(nxt, PublishError):
            raise nxt
        if isinstance(nxt, StepResult):
            return nxt
        return StepResult(state="published", remote_id=f"post-{remote_ref}",
                          remote_url=f"https://example.invalid/{self.platform}/{remote_ref}")

    def reconcile(self, ctx: PublishContext, remote_ref: Optional[str], upload_session: Optional[str]) -> Reconciled:
        self._log("reconcile", remote_ref)
        found = MockProvider.reconcile_with.pop(self.platform, None)
        if found is not None:
            return found
        if not remote_ref:
            return Reconciled("not_posted")
        return Reconciled("published", result=StepResult(state="published", remote_id=f"post-{remote_ref}"))
