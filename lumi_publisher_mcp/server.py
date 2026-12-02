"""Stdlib-only JSON-RPC 2.0 stdio MCP server wrapping Lumi Publisher's /v1 REST API.

Run:
    LUMI_API_KEY=lumi_sk_... LUMI_BASE_URL=https://app.lumi.owenisas.com \\
        uv run python -m lumi_publisher.mcp_server

Never prints or logs LUMI_API_KEY to stdout or stderr.
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, TextIO

from .core.common import IMAGE_TYPES, VIDEO_TYPES, multipart_stream

DEFAULT_BASE_URL = "https://app.lumi.owenisas.com"
SERVER_INFO = {"name": "lumi-publisher", "version": "0.4.1"}
SKILL_VERSION = SERVER_INFO["version"]
SKILL_URL = "https://lumi.owenisas.com/skill.md"
SKILL_VERSION_URL = "https://lumi.owenisas.com/skill-version.json"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "lumi_list_accounts",
        "description": "List connected social accounts in the API key's Lumi workspace (public metadata only).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_upload_media",
        "description": "Upload a local image or video file to Lumi's workspace media library (SHA-256 deduplicated within the workspace).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Absolute or relative path to a local image (jpg, png, webp, gif) or video (mp4, mov, m4v, webm).",
                },
            },
            "required": ["file_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_create_post",
        "description": "Propose a new post in waiting state (approval-first: nothing publishes until explicitly approved).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "object", "additionalProperties": {"type": "string"}},
                    ],
                    "description": "Caption string, or per-platform caption map with optional 'default' key.",
                },
                "account_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": "Workspace account IDs to publish to (from lumi_list_accounts).",
                },
                "media_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional workspace media IDs (from lumi_upload_media).",
                },
                "scheduled_at": {
                    "type": "string",
                    "description": "Optional ISO-8601 proposed publish time (e.g. 2026-12-01T15:00:00Z).",
                },
                "ai": {
                    "type": "boolean",
                    "default": False,
                    "description": "Whether the media/content is AI-generated.",
                },
                "note": {
                    "type": "string",
                    "description": "Optional internal note for approvers.",
                },
                "label": {
                    "type": "string",
                    "description": "Optional campaign or client label.",
                },
                "options": {
                    "type": "object",
                    "description": "Optional validated platform options (Threads/X/Pinterest hints).",
                },
            },
            "required": ["content", "account_ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_posts",
        "description": "List posts in the workspace, optionally filtered by state or label.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "enum": ["waiting", "approved", "done", "kept"],
                    "description": "Optional state filter.",
                },
                "label": {
                    "type": "string",
                    "description": "Optional label filter.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_schedule_calendar",
        "description": "Get scheduled and proposed posts from the workspace calendar, optionally bounded by from/to timestamps.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from": {
                    "type": "string",
                    "description": "Optional start time (ISO-8601 or Unix seconds).",
                },
                "to": {
                    "type": "string",
                    "description": "Optional end time (ISO-8601 or Unix seconds).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_approve_post",
        "description": "Approve and schedule/publish a waiting post at its exact version (requires posts:approve scope). Always confirm title, media, visibility, Made-for-Kids, and timing with the workspace owner before calling.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string"},
                "when": {
                    "type": "string",
                    "description": "'now', 'proposed', or an ISO-8601 timestamp at least 2 minutes in the future.",
                },
                "version": {
                    "type": "integer",
                    "description": "Exact post version being approved.",
                },
                "tiktok": {
                    "type": "object",
                    "description": "Per-account TikTok choices map: {account_id: {mode: 'inbox'}} (API keys use inbox mode; direct requires creator UI consent).",
                },
                "youtube": {
                    "type": "object",
                    "description": "Required for YouTube targets: {account_id: {privacy: 'public'|'unlisted'|'private', kids: true|false, tags?: string[], playlist_id?: string}}.",
                },
                "pinterest": {
                    "type": "object",
                    "description": "Required for Pinterest targets: {account_id: {board_id: string}} (list boards via GET /v1/pinterest/{account_id}/boards).",
                },
            },
            "required": ["post_id", "when", "version"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_get_post",
        "description": "Get full status and per-account delivery results for a single post.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string"},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_retry_post",
        "description": "Retry failed or uncertain deliveries on a post (all failed targets or one account_id).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string"},
                "account_id": {
                    "type": "string",
                    "description": "Optional single account ID to retry; omit to retry all failed/unknown targets.",
                },
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_cancel_post",
        "description": "Cancel a waiting draft or an approved scheduled post before delivery starts (unschedules it and moves it to kept state).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string"},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_analytics_overview",
        "description": "Workspace telemetry overview: connected account follower/view counts, deltas, 24h publish health, and YouTube daily quota remaining. Pass refresh=true to pull live stats for all connected channels.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "description": "Optional platform filter (e.g. youtube, pinterest, bluesky, mastodon, telegram, threads, instagram)."},
                "from": {"type": "string", "description": "Optional window start (ISO-8601 or Unix seconds)."},
                "to": {"type": "string", "description": "Optional window end (ISO-8601 or Unix seconds)."},
                "refresh": {"type": "boolean", "description": "If true, pull live metrics across connected accounts before returning."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_post_metrics",
        "description": "Get post milestone metric snapshots (+1h/+24h/+72h/+7d) across its deliveries; pass refresh=true to pull live review-safe stats now.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string"},
                "refresh": {"type": "boolean", "description": "If true, fetch fresh metrics from connected platforms before returning."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_account_metrics",
        "description": "Get account metric time series (followers, posts, total views, reconnect health); pass refresh=true to pull a fresh snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "from": {"type": "string", "description": "Optional start timestamp (ISO-8601 or Unix seconds)."},
                "to": {"type": "string", "description": "Optional end timestamp (ISO-8601 or Unix seconds)."},
                "refresh": {"type": "boolean", "description": "If true, fetch fresh metrics from the platform before returning."},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_webhooks",
        "description": "List HMAC-SHA256 signed webhook endpoints in the workspace (requires webhooks:manage scope).",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_create_webhook",
        "description": "Register a public HTTPS HMAC-SHA256 webhook endpoint (requires webhooks:manage scope). Returns the signing secret once.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public HTTPS endpoint URL."},
                "events": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Event names (post.approved, post.rescheduled, post.published, post.failed, post.kept, account.needs_reconnect, analytics.milestone, comment.replied).",
                },
                "description": {"type": "string"},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_delete_webhook",
        "description": "Delete an active webhook endpoint by id (requires webhooks:manage scope).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "webhook_id": {"type": "string"},
            },
            "required": ["webhook_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_reschedule_post",
        "description": "Change the publish time of an already-approved scheduled post before delivery starts (requires approve scope).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "description": "Post ID (p...)."},
                "when": {"type": "string", "description": "New ISO-8601 UTC timestamp (>=2 min ahead) or 'now'."},
            },
            "required": ["post_id", "when"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_comments",
        "description": "List recent YouTube comment threads across connected channels along with any staged reply drafts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Optional YouTube account ID (a...) to filter."},
                "video_id": {"type": "string", "description": "Optional YouTube video ID to filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_draft_comment_reply",
        "description": "Stage a suggested reply to a YouTube comment for human review and approval in Lumi (never auto-posts).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Connected YouTube account ID (a...)."},
                "parent_comment_id": {"type": "string", "description": "Top-level YouTube comment ID to reply to."},
                "reply_text": {"type": "string", "description": "Draft reply text for the human creator to review."},
                "video_id": {"type": "string", "description": "Optional YouTube video ID for context."},
                "video_title": {"type": "string", "description": "Optional video title for context."},
                "author_name": {"type": "string", "description": "Optional commenter display name."},
                "author_avatar": {"type": "string", "description": "Optional commenter avatar URL."},
                "comment_text": {"type": "string", "description": "Optional original comment text for reviewer context."},
                "comment_published_at": {"type": "string", "description": "Optional ISO-8601 timestamp of the original comment."},
            },
            "required": ["account_id", "parent_comment_id", "reply_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_comment_drafts",
        "description": "List staged, posted, dismissed, or failed YouTube comment reply drafts in this workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": ["draft", "posted", "dismissed", "failed"]},
                "account_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_approve_comment_reply",
        "description": "Publish an owner-confirmed YouTube comment reply draft (requires posts:approve scope). Always confirm the exact reply text with the owner in chat before calling.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {"type": "string", "description": "Comment reply draft ID (cr...)."},
                "reply_text": {"type": "string", "description": "Optional updated reply text to publish instead of the saved draft text."},
            },
            "required": ["draft_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_update_post",
        "description": "Edit fields on a waiting draft post (caption/content, media_ids, account_ids, scheduled_at, ai, note, label). Bumps version.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "description": "Waiting post ID (p...)."},
                "content": {
                    "oneOf": [
                        {"type": "string"},
                        {"type": "object", "additionalProperties": {"type": "string"}},
                    ],
                    "description": "Updated caption string or per-platform caption map.",
                },
                "account_ids": {"type": "array", "items": {"type": "string"}},
                "media_ids": {"type": "array", "items": {"type": "string"}},
                "scheduled_at": {"type": "string", "description": "ISO-8601 proposed publish time, or empty string to clear."},
                "ai": {"type": "boolean"},
                "note": {"type": "string"},
                "label": {"type": "string"},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_restore_post",
        "description": "Restore a kept (cancelled) post back into waiting state so it can be edited and approved again.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "description": "Kept post ID (p...)."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_bulk_cancel_posts",
        "description": "Cancel multiple waiting drafts or upcoming approved scheduled posts at once (moves them to kept state).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 100},
            },
            "required": ["post_ids"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_bulk_reschedule_posts",
        "description": "Reschedule multiple approved upcoming posts in one call (requires posts:approve scope).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 100,
                    "items": {
                        "type": "object",
                        "properties": {
                            "post_id": {"type": "string"},
                            "when": {"type": "string", "description": "ISO-8601 timestamp (>=2 min ahead) or 'now'."},
                        },
                        "required": ["post_id", "when"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_youtube_playlists",
        "description": "List playlists on a connected YouTube channel so an agent can attach playlist_id when approving YouTube uploads.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Connected YouTube account ID (a...)."},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_list_pinterest_boards",
        "description": "List boards on a connected Pinterest account so an agent can pass board_id when approving Pins.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Connected Pinterest account ID (a...)."},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lumi_update_youtube_video",
        "description": (
            "Update an already-published YouTube video on a connected channel: swap its custom thumbnail "
            "(JPEG/PNG <= 2 MB uploaded first via lumi_upload_media), edit title/description/tags/privacy, "
            "or add it to a playlist. Requires an API key with 'posts:approve' scope (Lite+ plan). "
            "ALWAYS show the owner the exact changes in chat and get their explicit confirmation first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "description": "Connected YouTube account ID (a...)."},
                "video_id": {"type": "string", "description": "YouTube video ID (e.g. gSI841-F5Xg)."},
                "thumbnail_media_id": {"type": "string", "description": "Optional Lumi media ID (m...) of a JPEG/PNG image <= 2 MB."},
                "title": {"type": "string", "description": "Optional new video title (1-100 chars)."},
                "description": {"type": "string", "description": "Optional new video description (<= 5000 chars)."},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional replacement list of tags (<= 500 chars total)."},
                "privacy": {"type": "string", "enum": ["public", "unlisted", "private"], "description": "Optional visibility change."},
                "playlist_id": {"type": "string", "description": "Optional YouTube playlist ID to add this video to."},
            },
            "required": ["account_id", "video_id"],
            "additionalProperties": False,
        },
    },
]



TOOL_ANNOTATIONS: dict[str, dict[str, Any]] = {
    "lumi_list_accounts": {"title": "List Connected Accounts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_upload_media": {"title": "Upload Media File", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "lumi_create_post": {"title": "Stage Draft Post", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "lumi_list_posts": {"title": "List Posts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_schedule_calendar": {"title": "Read Publishing Calendar", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_approve_post": {"title": "Approve & Publish Post (Owner-Consented)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "lumi_get_post": {"title": "Get Post Details", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_retry_post": {"title": "Retry Failed Delivery", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "lumi_cancel_post": {"title": "Cancel Waiting or Scheduled Post", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    "lumi_analytics_overview": {"title": "Workspace Analytics Overview", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_post_metrics": {"title": "Post Delivery Metrics", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_account_metrics": {"title": "Channel Account Metrics", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_list_webhooks": {"title": "List Webhooks", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_create_webhook": {"title": "Create Signed Webhook", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "lumi_delete_webhook": {"title": "Delete Webhook", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    "lumi_reschedule_post": {"title": "Reschedule Scheduled Post", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_list_comments": {"title": "List YouTube Comments", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_draft_comment_reply": {"title": "Draft YouTube Comment Reply", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "lumi_list_comment_drafts": {"title": "List Comment Reply Drafts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_approve_comment_reply": {"title": "Approve & Post YouTube Reply (Owner-Consented)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "lumi_update_post": {"title": "Edit Waiting Draft Post", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "lumi_restore_post": {"title": "Restore Kept Post to Waiting", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "lumi_bulk_cancel_posts": {"title": "Bulk Cancel Posts", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    "lumi_bulk_reschedule_posts": {"title": "Bulk Reschedule Scheduled Posts", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_list_youtube_playlists": {"title": "List YouTube Playlists", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_list_pinterest_boards": {"title": "List Pinterest Boards", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "lumi_update_youtube_video": {"title": "Update Published YouTube Video (Owner-Consented)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
}

for _t in TOOLS:
    _ann = TOOL_ANNOTATIONS.get(_t["name"])
    if _ann:
        _t["annotations"] = _ann


def server_card(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    """Return Smithery / Glama /.well-known/mcp/server-card.json discovery metadata."""
    return {
        "serverInfo": SERVER_INFO,
        "description": "Approval-first social & video publishing for creators and AI agents. Drafts never publish without human approval.",
        "transport": {
            "type": "streamable-http",
            "endpoint": base_url.rstrip("/") + "/mcp",
        },
        "authentication": {
            "type": "bearer",
            "header": "Authorization",
            "scheme": "Bearer",
            "tokenPrefix": "lumi_sk_",
            "registrationUrl": base_url.rstrip("/") + "/v1/agents/register",
            "docsUrl": "https://lumi.owenisas.com/skill.md",
        },
        "capabilities": {"tools": {}},
        "tools": TOOLS,
    }

class LumiAPIError(Exception):
    """Error raised when the Lumi /v1 API call fails."""


TransportFn = Callable[
    [str, str, dict[str, str], bytes | None],
    tuple[int, bytes],
]


def _default_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
        host = urllib.parse.urlsplit(url).hostname or "Lumi server"
        raise LumiAPIError(f"Could not reach {host}: {getattr(err, 'reason', err)}") from None


class LumiClient:
    """Minimal /v1 HTTP client backed by stdlib urllib (or an injected transport for tests)."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        transport: TransportFn | None = None,
    ) -> None:
        raw_base = base_url if base_url is not None else os.environ.get("LUMI_BASE_URL", DEFAULT_BASE_URL)
        self.base_url = (raw_base or DEFAULT_BASE_URL).strip().rstrip("/")
        parsed = urllib.parse.urlsplit(self.base_url)
        local_hosts = {"localhost", "127.0.0.1", "::1", "testserver"}
        if parsed.scheme != "https" and (parsed.hostname or "").lower() not in local_hosts and os.environ.get("LUMI_ALLOW_INSECURE_HTTP") != "1":
            raise LumiAPIError("LUMI_BASE_URL must use https:// (except localhost/127.0.0.1).")
        self._api_key = (api_key if api_key is not None else os.environ.get("LUMI_API_KEY", "")).strip()
        self._custom_transport = transport is not None
        self._transport: TransportFn = transport or _default_transport

    def sanitize(self, text: str) -> str:
        if self._api_key:
            return text.replace(self._api_key, "[redacted]")
        return text

    def _require_key(self) -> str:
        if not self._api_key:
            raise LumiAPIError("LUMI_API_KEY is not set.")
        return self._api_key

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = self._require_key()
        url = self.base_url + path
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": f"lumi-publisher-mcp/{SERVER_INFO['version']}",
        }
        body: bytes | None = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=UTF-8"
            headers["Content-Length"] = str(len(body))
        elif method in ("POST", "PUT", "PATCH", "DELETE"):
            headers["Content-Length"] = "0"
        status, raw = self._transport(method, url, headers, body)
        return self._parse_response(status, raw)

    def upload_media(self, file_path: str) -> dict[str, Any]:
        key = self._require_key()
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise LumiAPIError(f"File not found: {file_path}")
        if path.suffix.lower() not in (IMAGE_TYPES | VIDEO_TYPES):
            raise LumiAPIError("Only pictures (jpg, png, webp, gif) and videos (mp4, mov, m4v, webm) can be uploaded.")
        if path.stat().st_size > 1024 ** 3:
            raise LumiAPIError("File exceeds the 1 GB upload limit.")
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        stream, ctype, clen = multipart_stream({}, [("file", path.name, mime, path)])
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": f"lumi-publisher-mcp/{SERVER_INFO['version']}",
            "Content-Type": ctype,
            "Content-Length": str(clen),
        }
        body = b"".join(stream) if self._custom_transport else stream
        status, raw = self._transport("POST", self.base_url + "/v1/media/upload", headers, body)
        return self._parse_response(status, raw)

    def _parse_response(self, status: int, raw: bytes) -> dict[str, Any]:
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw and raw.strip() else {}
        except ValueError:
            parsed = {"raw": raw[:300].decode("utf-8", errors="replace")}
        if status >= 400:
            detail = parsed.get("detail") if isinstance(parsed, dict) else parsed
            raise LumiAPIError(self.sanitize(f"Lumi API returned HTTP {status}: {detail or parsed}"))
        return parsed if isinstance(parsed, dict) else {"data": parsed}


    def reschedule_post(self, post_id: str, when: str) -> dict[str, Any]:
        return self.request_json("POST", f"/v1/posts/{urllib.parse.quote(post_id, safe='')}/reschedule",
                                 json_body={"when": when})

    def list_comments(self, *, account_id: str = "", video_id: str = "", limit: int = 25) -> dict[str, Any]:
        params: dict[str, str] = {"limit": str(limit)}
        if account_id:
            params["account_id"] = account_id
        if video_id:
            params["video_id"] = video_id
        return self.request_json("GET", "/v1/comments", params=params)

    def draft_comment_reply(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.request_json("POST", "/v1/comments/draft", json_body=body)

    def list_comment_drafts(self, *, state: str = "", account_id: str = "") -> dict[str, Any]:
        params: dict[str, str] = {}
        if state:
            params["state"] = state
        if account_id:
            params["account_id"] = account_id
        return self.request_json("GET", "/v1/comments/drafts", params=params)


class MCPServer:
    """JSON-RPC 2.0 MCP server dispatching all 19 Lumi tools."""

    def __init__(self, client: LumiClient | None = None, *, allow_local_files: bool = True) -> None:
        self._client = client or LumiClient()
        self._allow_local_files = allow_local_files
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "lumi_list_accounts": self._list_accounts,
            "lumi_upload_media": self._upload_media,
            "lumi_create_post": self._create_post,
            "lumi_list_posts": self._list_posts,
            "lumi_schedule_calendar": self._schedule_calendar,
            "lumi_approve_post": self._approve_post,
            "lumi_get_post": self._get_post,
            "lumi_retry_post": self._retry_post,
            "lumi_cancel_post": self._cancel_post,
            "lumi_analytics_overview": self._analytics_overview,
            "lumi_post_metrics": self._post_metrics,
            "lumi_account_metrics": self._account_metrics,
            "lumi_list_webhooks": self._list_webhooks,
            "lumi_create_webhook": self._create_webhook,
            "lumi_delete_webhook": self._delete_webhook,
            "lumi_reschedule_post": self._reschedule_post,
            "lumi_list_comments": self._list_comments,
            "lumi_draft_comment_reply": self._draft_comment_reply,
            "lumi_list_comment_drafts": self._list_comment_drafts,
            "lumi_approve_comment_reply": self._approve_comment_reply,
            "lumi_update_post": self._update_post,
            "lumi_restore_post": self._restore_post,
            "lumi_bulk_cancel_posts": self._bulk_cancel_posts,
            "lumi_bulk_reschedule_posts": self._bulk_reschedule_posts,
            "lumi_list_youtube_playlists": self._list_youtube_playlists,
            "lumi_list_pinterest_boards": self._list_pinterest_boards,
            "lumi_update_youtube_video": self._update_youtube_video,
        }

    def _list_accounts(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._client.request_json("GET", "/v1/accounts")

    def _upload_media(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self._allow_local_files:
            raise ValueError(
                "lumi_upload_media reads local file paths and is only available over stdio MCP. "
                "When using hosted HTTP /mcp, upload media via POST /v1/media/upload (multipart form field 'file') "
                "and pass the returned media_id to lumi_create_post."
            )
        file_path = args.get("file_path")
        if not isinstance(file_path, str) or not file_path.strip():
            raise ValueError("file_path is required.")
        return self._client.upload_media(file_path)

    def _create_post(self, args: dict[str, Any]) -> dict[str, Any]:
        if "content" not in args or "account_ids" not in args:
            raise ValueError("content and account_ids are required.")
        payload: dict[str, Any] = {
            "content": args["content"],
            "account_ids": args["account_ids"],
        }
        for key in ("media_ids", "scheduled_at", "ai", "note", "label", "options"):
            if key in args and args[key] is not None:
                payload[key] = args[key]
        return self._client.request_json("POST", "/v1/posts", json_body=payload)

    def _list_posts(self, args: dict[str, Any]) -> dict[str, Any]:
        params = {}
        for key in ("state", "label", "limit"):
            if key in args and args[key] is not None:
                params[key] = args[key]
        return self._client.request_json("GET", "/v1/posts", params=params)

    def _schedule_calendar(self, args: dict[str, Any]) -> dict[str, Any]:
        params = {}
        for key in ("from", "to"):
            if key in args and args[key] is not None:
                params[key] = args[key]
        return self._client.request_json("GET", "/v1/schedule", params=params)

    def _approve_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        if "when" not in args or "version" not in args:
            raise ValueError("when and version are required.")
        payload: dict[str, Any] = {"when": args["when"], "version": args["version"]}
        for key in ("tiktok", "youtube", "pinterest"):
            if key in args and args[key] is not None:
                payload[key] = args[key]
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        return self._client.request_json("POST", f"/v1/posts/{safe_id}/approve", json_body=payload)

    def _get_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        return self._client.request_json("GET", f"/v1/posts/{safe_id}")

    def _retry_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        payload = {"account_id": args["account_id"]} if args.get("account_id") else None
        return self._client.request_json("POST", f"/v1/posts/{safe_id}/retry", json_body=payload)

    def _cancel_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        return self._client.request_json("DELETE", f"/v1/posts/{safe_id}")

    def _analytics_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        params = {}
        if args.get("platform"):
            params["platform"] = str(args["platform"])
        if args.get("from"):
            params["from"] = str(args["from"])
        if args.get("to"):
            params["to"] = str(args["to"])
        if args.get("refresh"):
            params["refresh"] = "true"
        return self._client.request_json("GET", "/v1/analytics/overview", params=params or None)

    def _post_metrics(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        params = {"refresh": "true"} if args.get("refresh") else None
        return self._client.request_json("GET", f"/v1/analytics/posts/{safe_id}", params=params)

    def _account_metrics(self, args: dict[str, Any]) -> dict[str, Any]:
        account_id = args.get("account_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("account_id is required.")
        safe_id = urllib.parse.quote(account_id.strip(), safe="")
        params = {}
        if args.get("from"):
            params["from"] = str(args["from"])
        if args.get("to"):
            params["to"] = str(args["to"])
        if args.get("refresh"):
            params["refresh"] = "true"
        return self._client.request_json("GET", f"/v1/accounts/{safe_id}/metrics", params=params or None)

    def _list_webhooks(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._client.request_json("GET", "/v1/webhooks")

    def _create_webhook(self, args: dict[str, Any]) -> dict[str, Any]:
        url = args.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ValueError("url is required.")
        payload: dict[str, Any] = {"url": url.strip()}
        if args.get("events") is not None:
            payload["events"] = list(args["events"])
        if args.get("description"):
            payload["description"] = str(args["description"])
        return self._client.request_json("POST", "/v1/webhooks", json_body=payload)

    def _delete_webhook(self, args: dict[str, Any]) -> dict[str, Any]:
        wh_id = args.get("webhook_id")
        if not isinstance(wh_id, str) or not wh_id.strip():
            raise ValueError("webhook_id is required.")
        safe_id = urllib.parse.quote(wh_id.strip(), safe="")
        return self._client.request_json("DELETE", f"/v1/webhooks/{safe_id}")

    def _reschedule_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        when = args.get("when")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        if not isinstance(when, str) or not when.strip():
            raise ValueError("when is required.")
        return self._client.reschedule_post(post_id.strip(), when.strip())

    def _list_comments(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_lim = args.get("limit")
        lim = 25 if raw_lim is None else max(1, min(50, int(raw_lim)))
        return self._client.list_comments(
            account_id=str(args.get("account_id") or "").strip(),
            video_id=str(args.get("video_id") or "").strip(),
            limit=lim,
        )

    def _draft_comment_reply(self, args: dict[str, Any]) -> dict[str, Any]:
        for req in ("account_id", "parent_comment_id", "reply_text"):
            if not isinstance(args.get(req), str) or not str(args[req]).strip():
                raise ValueError(f"{req} is required.")
        payload: dict[str, Any] = {
            "account_id": str(args["account_id"]).strip(),
            "parent_comment_id": str(args["parent_comment_id"]).strip(),
            "reply_text": str(args["reply_text"]).strip(),
        }
        for key in ("video_id", "video_title", "author_name", "author_avatar", "comment_text", "comment_published_at"):
            if args.get(key):
                payload[key] = str(args[key])
        return self._client.draft_comment_reply(payload)

    def _list_comment_drafts(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._client.list_comment_drafts(
            state=str(args.get("state") or "").strip(),
            account_id=str(args.get("account_id") or "").strip(),
        )

    def _approve_comment_reply(self, args: dict[str, Any]) -> dict[str, Any]:
        draft_id = args.get("draft_id")
        if not isinstance(draft_id, str) or not draft_id.strip():
            raise ValueError("draft_id is required.")
        safe_id = urllib.parse.quote(draft_id.strip(), safe="")
        payload = {"reply_text": str(args["reply_text"])} if args.get("reply_text") is not None else {}
        return self._client.request_json("POST", f"/v1/comments/drafts/{safe_id}/approve", json_body=payload)

    def _update_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        payload = {k: args[k] for k in ("content", "account_ids", "media_ids", "scheduled_at", "ai", "note", "label")
                   if k in args and args[k] is not None}
        return self._client.request_json("PATCH", f"/v1/posts/{safe_id}", json_body=payload)

    def _restore_post(self, args: dict[str, Any]) -> dict[str, Any]:
        post_id = args.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            raise ValueError("post_id is required.")
        safe_id = urllib.parse.quote(post_id.strip(), safe="")
        return self._client.request_json("POST", f"/v1/posts/{safe_id}/restore", json_body={})

    def _bulk_cancel_posts(self, args: dict[str, Any]) -> dict[str, Any]:
        ids = args.get("post_ids")
        if not isinstance(ids, list) or not ids:
            raise ValueError("post_ids must be a non-empty list.")
        return self._client.request_json("POST", "/v1/posts/bulk-cancel", json_body={"post_ids": ids})

    def _bulk_reschedule_posts(self, args: dict[str, Any]) -> dict[str, Any]:
        items = args.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("items must be a non-empty list.")
        return self._client.request_json("POST", "/v1/posts/bulk-reschedule", json_body={"items": items})

    def _list_youtube_playlists(self, args: dict[str, Any]) -> dict[str, Any]:
        account_id = args.get("account_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("account_id is required.")
        safe_id = urllib.parse.quote(account_id.strip(), safe="")
        return self._client.request_json("GET", f"/v1/youtube/{safe_id}/playlists")

    def _list_pinterest_boards(self, args: dict[str, Any]) -> dict[str, Any]:
        account_id = args.get("account_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("account_id is required.")
        safe_id = urllib.parse.quote(account_id.strip(), safe="")
        return self._client.request_json("GET", f"/v1/pinterest/{safe_id}/boards")

    def _update_youtube_video(self, args: dict[str, Any]) -> dict[str, Any]:
        account_id = args.get("account_id")
        video_id = args.get("video_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("account_id is required.")
        if not isinstance(video_id, str) or not video_id.strip():
            raise ValueError("video_id is required.")
        payload = {
            k: args[k]
            for k in ("thumbnail_media_id", "title", "description", "tags", "privacy", "playlist_id")
            if k in args and args[k] is not None
        }
        if not payload:
            raise ValueError("Provide at least one field to update (thumbnail_media_id, title, description, tags, privacy, or playlist_id).")
        safe_acct = urllib.parse.quote(account_id.strip(), safe="")
        safe_vid = urllib.parse.quote(video_id.strip(), safe="")
        return self._client.request_json("PATCH", f"/v1/youtube/{safe_acct}/videos/{safe_vid}", json_body=payload)

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return self._err(None, -32600, "Invalid Request")
        if "id" not in msg:
            return None  # JSON-RPC notification: never respond
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params")
        if not isinstance(method, str):
            return self._err(req_id, -32600, "Invalid Request: missing method")
        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            return self._ok(req_id, {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            })
        if method == "ping":
            return self._ok(req_id, {})
        if method == "tools/list":
            return self._ok(req_id, {"tools": TOOLS})
        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return self._err(req_id, -32602, "Invalid params: tool name required")
            name = params["name"]
            handler = self._handlers.get(name)
            if handler is None:
                return self._err(req_id, -32602, f"Unknown tool: {name}")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return self._err(req_id, -32602, "Invalid params: arguments must be an object")
            try:
                result = handler(arguments)
                return self._ok(req_id, {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": False,
                })
            except (LumiAPIError, ValueError, OSError) as exc:
                return self._ok(req_id, {
                    "content": [{"type": "text", "text": self._client.sanitize(str(exc))}],
                    "isError": True,
                })
        return self._err(req_id, -32601, f"Method not found: {method}")

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                out_stream.write(json.dumps(self._err(None, -32700, "Parse error")) + "\n")
                out_stream.flush()
                continue
            reply = self.handle_message(msg)
            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()


def main() -> None:  # pragma: no cover
    MCPServer().serve_stdio()


if __name__ == "__main__":  # pragma: no cover
    main()
