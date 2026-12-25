"""MCP tools for posting, registered on the /mcp server only when some platform's flag is not off (read at start-up,
like the rest of the server's config). Scopes `publish:read` / `publish:write`, opt-in on the key.

The tools never connect an account (that is the platform's consent screen, in a browser) and never post to TikTok
directly: a program's TikTok post goes to the creator's TikTok inbox to be finished in TikTok's app.
"""
from __future__ import annotations

from typing import Annotated, Literal, Optional

from mcp.server.mcpserver import Context
from mcp_types import ToolAnnotations
from pydantic import Field

from ..models.publish import PublishConnection
from . import service

INSTRUCTIONS = (
    " Posting (when the account has connected YouTube, Instagram or TikTok in the app): list_social_accounts -> "
    "post_clip(clip_id, account_id, at?) -> get_post until published or failed. A post is public and can't be "
    "called back once it goes out, so always show the user the clip, the account and the time and get an explicit "
    "yes before calling post_clip. TikTok posts land in the creator's TikTok inbox to finish in the app."
)


def _view(db, post) -> dict:
    conn = db.get(PublishConnection, post.connection_id) if post.connection_id else None
    v = service.post_view(post, conn)
    keep = ("id", "clip_id", "platform", "status", "mode", "scheduled_for", "title", "remote_url", "notice", "error",
            "created_at", "published_at", "can_cancel")
    out = {k: v[k] for k in keep}
    if v.get("connection"):
        out["account"] = {"id": v["connection"]["id"], "name": v["connection"]["account"]["name"]}
    return out


def register(server, call) -> bool:
    if not service.any_flag_on():
        return False
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.tool(description="List the social accounts this user connected in the app (YouTube channels, Instagram "
                             "professional accounts, TikTok accounts) that clips can be posted to.",
                 annotations=read_only)
    async def list_social_accounts(ctx: Context) -> str:
        def fn(db, user, _key):
            service.require_any(user)
            return {"accounts": [{k: c[k] for k in ("id", "platform", "label", "status", "account")}
                                 for c in map(service.connection_view, service.list_connections(db, user))]}
        return await call(ctx, ("publish:read",), fn)

    @server.tool(description=(
        "Post one finished clip to one connected account, now or at a time (ISO 8601 with an offset, up to 28 days "
        "ahead). Public and irreversible once it goes out: confirm the clip, account and time with the user first. "
        "YouTube needs youtube_privacy, made_for_kids and confirm_community_guidelines. Title/caption default to the clip's own publish package. "
        "TikTok posts go to the creator's TikTok inbox. Returns the post; poll get_post."),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                    openWorldHint=True))
    async def post_clip(
        ctx: Context,
        clip_id: Annotated[str, Field(description="Clip id (clp_...).", max_length=40)],
        account_id: Annotated[str, Field(description="Connected account id from list_social_accounts (pcn_...).",
                                         max_length=40)],
        at: Annotated[Optional[str], Field(description="When, ISO 8601 with offset; omit for now.", max_length=40)] = None,
        title: Annotated[Optional[str], Field(description="YouTube title (max 100).", max_length=100)] = None,
        caption: Annotated[Optional[str], Field(description="YouTube description or Instagram/TikTok caption.",
                                                max_length=5000)] = None,
        youtube_privacy: Annotated[Optional[Literal["public", "unlisted", "private"]],
                                   Field(description="Who can see it on YouTube.")] = None,
        made_for_kids: Annotated[Optional[bool], Field(description="YouTube's 'made for kids' declaration.")] = None,
        confirm_community_guidelines: Annotated[bool, Field(
            description="YouTube: the user confirms the video follows YouTube's Community Guidelines. Ask them; "
                        "never assume it.")] = False,
        paid_promotion: Annotated[bool, Field(description="YouTube: the video includes paid promotion.")] = False,
        share_to_feed: Annotated[bool, Field(description="Instagram: also show the Reel in the main feed.")] = True,
    ) -> str:
        options: dict = {"share_to_feed": share_to_feed, "paid_promotion": paid_promotion}
        if confirm_community_guidelines:
            options["guidelines"] = True
        if youtube_privacy is not None:
            options["privacy"] = youtube_privacy
        if made_for_kids is not None:
            options["made_for_kids"] = made_for_kids

        def fn(db, user, _key):
            from ..auth.errors import ApiError

            service.require_any(user)
            try:
                post = service.create_post(db, user, clip_id=clip_id, connection_id=account_id, at=at, title=title,
                                           caption=caption, options=options, mode="inbox", via="mcp")
            except ApiError as exc:
                # B-S14 (2026-12-25 audit): a retry after a lost response hits the dedupe key —
                # return the existing post instead of telling the user it failed when it posted.
                if exc.code == "already_posted":
                    from ..models.publish import PublishPost

                    existing = (db.query(PublishPost)
                                .filter(PublishPost.user_id == user.id, PublishPost.clip_id == clip_id,
                                        PublishPost.connection_id == account_id)
                                .order_by(PublishPost.created_at.desc()).first())
                    if existing is not None:
                        return _view(db, existing)
                raise
            return _view(db, post)
        return await call(ctx, ("publish:write",), fn)

    @server.tool(description="Get one post's status (scheduled, uploading, processing, checking, published, failed, "
                             "canceled), its link once published, and any error.", annotations=read_only)
    async def get_post(ctx: Context, post_id: Annotated[str, Field(description="Post id (pst_...).", max_length=40)]) -> str:
        def fn(db, user, _key):
            service.require_any(user)
            return _view(db, service.get_post(db, user, post_id))
        return await call(ctx, ("publish:read",), fn)

    @server.tool(description="List recent posts, newest first, optionally for one clip.", annotations=read_only)
    async def list_posts(
        ctx: Context,
        clip_id: Annotated[Optional[str], Field(description="Only posts of this clip.", max_length=40)] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> str:
        def fn(db, user, _key):
            service.require_any(user)
            return {"posts": [_view(db, p) for p in service.list_posts(db, user, clip_id=clip_id, limit=limit)]}
        return await call(ctx, ("publish:read",), fn)

    @server.tool(description="Cancel a post that hasn't started going out yet.",
                 annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                             openWorldHint=False))
    async def cancel_post(ctx: Context, post_id: Annotated[str, Field(description="Post id (pst_...).", max_length=40)]) -> str:
        def fn(db, user, _key):
            service.require_any(user)
            return _view(db, service.cancel_post(db, user, post_id))
        return await call(ctx, ("publish:write",), fn)

    return True
