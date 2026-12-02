"""What every platform provider implements, and the one error type the runner classifies.

A provider never sees a database row. It gets plain tokens and a `PublishContext`, and gives back plain values,
so one customer's token can only ever reach the post the runner handed it (the runner checks that the post, the
clip and the connection belong to the same user before it unseals anything).

Failure kinds (`PublishError.kind`), the runner's three-way split plus the "did it go out?" case:
    content    the platform named a fault in this post (bad title, unsupported file, privacy not allowed). Final.
    account    the token was refused or revoked, or a permission is missing. The connection is marked
               needs_reconnect and its posts wait for the customer to reconnect (until their window ends).
    transient  network trouble, a 5xx before any bytes went, rate limits. Retried with backoff, no attempt counted.
    quota      a daily allowance ran out (YouTube project quota, a platform's posts-per-day cap). Retried after
               `retry_after` seconds if that is still inside the post's window.
    unknown    the bytes (or the publish call) went out and no clear answer came back. The post is never sent
               again blindly: the runner asks the platform with the handle the provider saved (`ctx.save`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Protocol

KINDS = ("content", "account", "transient", "quota", "unknown")


class PublishError(Exception):
    def __init__(self, code: str, message: str, *, kind: str = "transient", retry_after: Optional[float] = None,
                 detail: Optional[str] = None):
        super().__init__(message)
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        self.code = code[:48]
        self.message = message[:500]
        self.kind = kind
        self.retry_after = retry_after
        self.detail = (detail or "")[:300]  # for logs; never a token or a URL with one


@dataclass
class TokenSet:
    access_token: str
    refresh_token: Optional[str] = None
    expires_at: Optional[datetime] = None
    refresh_expires_at: Optional[datetime] = None
    scopes: list[str] = field(default_factory=list)
    account_hint: Optional[str] = None  # an account id the token response named (Instagram user_id, TikTok open_id)


@dataclass
class Account:
    account_id: str
    name: str = ""
    handle: str = ""
    avatar_url: Optional[str] = None
    meta: dict = field(default_factory=dict)


@dataclass
class UploadFile:
    path: Path
    size: int
    duration_s: float = 0.0


@dataclass
class PublishContext:
    access_token: str
    account_id: str
    file: Optional[UploadFile]
    title: str = ""
    caption: str = ""
    tags: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)
    mode: str = "direct"  # direct | inbox
    publish_at: Optional[datetime] = None
    language: str = ""  # the title's and description's (a translated version's own)
    audio_language: str = ""  # the speech's, when it differs from ``language`` (a translated version)
    account_handle: str = ""
    source_url: Optional[str] = None  # a signed public link to the file, when the platform pulls it (TikTok, url mode)
    # Persist the platform's handle for this post BEFORE the irreversible step. The runner commits it at once,
    # so a crash right after still leaves something to ask the platform about.
    save: Callable[..., None] = lambda **_kw: None


@dataclass
class StepResult:
    state: str  # published | processing
    remote_id: Optional[str] = None
    remote_url: Optional[str] = None
    notice: Optional[str] = None
    poll_after_s: float = 15.0


@dataclass
class Reconciled:
    state: str  # published | processing | not_posted | unknown | failed
    result: Optional[StepResult] = None
    message: str = ""


class Provider(Protocol):
    platform: str
    label: str
    quota_platform: Optional[str]  # set when the platform's quota is project-wide (YouTube)

    def configured(self) -> bool: ...

    def scopes(self) -> list[str]: ...

    def authorize_url(self, *, state: str, code_challenge: str, redirect_uri: str) -> str: ...

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> TokenSet: ...

    def refresh(self, tokens: TokenSet) -> TokenSet: ...

    def needs_refresh(self, tokens: TokenSet, now: datetime) -> bool: ...

    def account(self, access_token: str, hint: Optional[str] = None) -> Account: ...

    def revoke(self, tokens: TokenSet) -> bool: ...

    def creator_info(self, access_token: str) -> dict: ...

    def publish_units(self) -> int: ...

    def publish(self, ctx: PublishContext) -> StepResult: ...

    def poll(self, ctx: PublishContext, remote_ref: str) -> StepResult: ...

    def reconcile(self, ctx: PublishContext, remote_ref: Optional[str], upload_session: Optional[str]) -> Reconciled: ...
