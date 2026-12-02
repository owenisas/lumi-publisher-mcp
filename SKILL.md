---
name: lumi-publisher
version: "0.4.1"
updated: "2026-12-01"
description: Set up and operate Lumi Publisher (https://app.lumi.owenisas.com) — a human-consented social publishing workspace. Interviews the user, registers or links a workspace, guides channel connection (YouTube, Bluesky, Discord, Telegram, Mastodon, TikTok, Pinterest, Meta), wires MCP (27 tools) or REST /v1, stages or chat-approves posts, updates live YouTube thumbnails/metadata, handles YouTube comments, and reads live telemetry.
homepage: https://lumi.owenisas.com
metadata:
  version: "0.4.1"
  version_check: https://lumi.owenisas.com/skill-version.json
  skill_url: https://lumi.owenisas.com/skill.md
  api_base: https://app.lumi.owenisas.com
  openapi: https://lumi.owenisas.com/openapi.json
  mcp_endpoint: https://app.lumi.owenisas.com/mcp
  mcp_manifest: https://lumi.owenisas.com/.well-known/mcp.json
  docs: https://lumi.owenisas.com/llms-full.txt
---

# Lumi Publisher — Agent Skill & Guided Setup (`v0.4.1`)

Use this skill to onboard a user onto **Lumi Publisher** (`https://app.lumi.owenisas.com`) and manage drafts, media uploads, owner-consented publishing, post-publish YouTube thumbnail/metadata edits, YouTube comments, webhooks, and telemetry on their behalf.

## Keeping this skill up to date (auto-version check)

- Every `/v1/*` and `/mcp` response returns headers `X-Lumi-Skill-Version` and `X-Lumi-Skill-Url` (and MCP `initialize` returns `serverInfo.version`).
- You can also check `GET https://lumi.owenisas.com/skill-version.json` anytime.
- **Self-update rule:** If `X-Lumi-Skill-Version` (or `serverInfo.version`) is newer than this file's `version` (`0.4.1`), re-fetch `https://lumi.owenisas.com/skill.md`, overwrite your saved local copy if you keep one, and mention the new capabilities briefly to the user.

Lumi is **human-consented**: nothing ever publishes silently. You can run in two modes depending on the API key the owner creates:
- **Draft-only key (default):** You upload media, stage drafts, and stage YouTube comment replies; the human approves in `https://app.lumi.owenisas.com`.
- **Owner-consented full automation (`posts:approve` scope):** The human ticks **Allow agent to approve, publish & reschedule** when creating their API key in `#developer`. You confirm the exact post details (channel, title/caption, media, visibility, YouTube Made-for-Kids, AI disclosure, publish time — or exact comment reply text) with the owner right in chat, and once they say yes, you call `lumi_approve_post` / `lumi_approve_comment_reply` directly — no dashboard clicks required.

## Hard rules

- **Never ask for platform passwords** (Google, YouTube, Meta, TikTok, Bluesky login password). The human connects every channel in `https://app.lumi.owenisas.com/#channels`.
- **Never commit or print secrets.** Store `LUMI_API_KEY` (`lumi_sk_...`) and webhook signing secrets (`whsec_...`) only in local env or secret config — never in git or public chat.
- **Always get explicit owner consent before approving/publishing.** Never call `lumi_approve_post` (`POST /v1/posts/{id}/approve`) or `lumi_approve_comment_reply` (`POST /v1/comments/drafts/{id}/approve`) silently without first showing the owner the exact details in chat and getting their explicit OK (or explicit batch approval rule). **TikTok Direct Post** always requires web UI consent (`inbox` mode works via API).

---

## First-time onboarding (interview first, then act)

### Step 1 — Ask 3 short questions and wait for answers
1. **Workspace:** Do you already have a Lumi account at `https://app.lumi.owenisas.com`, or should I register a new sandbox workspace for you now (you claim it in one click with Google for a 7-day free trial)?
2. **Channels to connect first:** Which platforms do you want to post to?
   - **Live for everyone right now:**
     - **YouTube** (Google-verified OAuth 2.0 — full public access, playlists, thumbnails, Public/Unlisted/Private)
     - **Bluesky** (App Password, 1 min)
     - **Telegram** (BotFather bot + channel admin, 2 min)
     - **Mastodon** (App token, 1 min)
     - **Discord** (Channel webhook, 30s — great for internal alerts/testing)
   - **In platform review (not open to general public yet):**
     - **TikTok** (Login Kit Web OAuth — Sandbox test accounts only while Production review completes)
     - **Pinterest** (Trial mode — Pins visible only to account owner)
     - **Instagram / Threads / Facebook** (Meta Tester Mode — invited testers only while Business Verification completes)
3. **Approval & integration mode:** Do you want **full chat automation** (I confirm details with you right here in chat and publish/schedule automatically using a key with `posts:approve` enabled) or **draft-only** (I stage drafts and you click Approve in Lumi's dashboard) — and should I connect via **MCP** (26 tools) or REST `/v1`?

### Step 2 — Register or connect the workspace
- **New user (Agent Self-Signup — zero manual signup):**
  Ask for their email and preferred workspace name, then run:
  ```bash
  curl -sS -X POST "https://app.lumi.owenisas.com/v1/agents/register" \
    -H "Content-Type: application/json" \
    -d '{"agent_name":"Setup Assistant","workspace_name":"<WORKSPACE>","human_email":"<EMAIL>"}'
  ```
  Save the returned `api_key` locally as `LUMI_API_KEY` and send the user their `claim_url` (`https://app.lumi.owenisas.com/#claim=...`). Wait until they confirm they signed in and claimed the workspace. (If they chose **full chat automation**, have them create a key in `https://app.lumi.owenisas.com/#developer` with **Allow agent to approve, publish & reschedule** ticked once claimed.)
- **Existing user:**
  Have them open `https://app.lumi.owenisas.com/#developer`, create a key under **API Keys** (ticking **Allow agent to approve, publish & reschedule** if they want in-chat approval & publishing), and save it locally as `LUMI_API_KEY`.

Verify the key works:
```bash
curl -sS "https://app.lumi.owenisas.com/v1/accounts" \
  -H "Authorization: Bearer $LUMI_API_KEY"
```

### Step 3 — Guide channel connection (only for platforms they chose)
Send them to `https://app.lumi.owenisas.com/#channels` with concise steps for their chosen platform(s):
- **YouTube:** Click **Connect YouTube** -> sign in with Google -> choose your YouTube channel -> Continue.
- **Bluesky:** Bluesky Settings -> Privacy & security -> App passwords -> Add App Password -> paste handle + app password into Lumi **Connect Bluesky**.
- **Telegram:** Message `@BotFather` -> `/newbot` -> add the bot as an Admin (`Post Messages`) on your channel -> paste bot token + `@channel` into Lumi **Connect Telegram**.
- **Mastodon:** Preferences -> Development -> New application (`write:statuses`, `write:media`, `read:accounts`) -> paste instance URL + token into Lumi **Connect Mastodon**.
- **Discord:** Channel Settings -> Integrations -> Webhooks -> New Webhook -> copy URL -> paste into Lumi **Connect Discord**.

When they confirm connected, re-run `GET /v1/accounts` to verify the `account_id` appears.

### Step 4 — Wire MCP (if requested)
Remote Streamable HTTP (recommended — zero local install):
```json
{
  "mcpServers": {
    "lumi-publisher": {
      "type": "http",
      "url": "https://app.lumi.owenisas.com/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_LUMI_API_KEY>"
      }
    }
  }
}
```
Full manifest at `https://lumi.owenisas.com/.well-known/mcp.json` and Server Card at `https://app.lumi.owenisas.com/.well-known/mcp/server-card.json`.

### Step 5 — Stage 1 real test draft & complete the owner-consented approval loop
1. Ask for one short test post (or propose a safe Unlisted YouTube / test channel draft).
2. Upload media first if needed:
   ```bash
   curl -sS -X POST "https://app.lumi.owenisas.com/v1/media/upload" \
     -H "Authorization: Bearer $LUMI_API_KEY" \
     -F "file=@./clip.mp4"
   ```
3. Stage the draft:
   ```bash
   curl -sS -X POST "https://app.lumi.owenisas.com/v1/posts" \
     -H "Authorization: Bearer $LUMI_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"content":"Hello from Lumi Publisher","account_ids":["<ACCOUNT_ID>"],"media_ids":[],"note":"First setup test"}'
   ```
4. **Approve with owner consent:**
   - **If your key has `posts:approve`:** Show the owner the exact channel, title/caption, media, visibility (e.g. YouTube `unlisted`/`public`, `kids: false`), and publish time in chat. Once they confirm "yes", call `lumi_approve_post` (or `POST /v1/posts/{post_id}/approve` with `{"when":"now","version":1,"youtube":{"<ACCOUNT_ID>":{"privacy":"unlisted","kids":false}}}`).
   - **If draft-only key:** Direct the user to `https://app.lumi.owenisas.com/#approvals/waiting` to click **Review and approve**.
5. Check `GET /v1/posts/{post_id}` and report the published receipt URL back to the user.

---

## Day-to-day API & MCP reference (27 tools)

- **Accounts & metadata:** `GET /v1/accounts` (`lumi_list_accounts`), `GET /v1/youtube/{id}/playlists` (`lumi_list_youtube_playlists`), `GET /v1/pinterest/{id}/boards` (`lumi_list_pinterest_boards`)
- **Upload media:** `POST /v1/media/upload` (`multipart/form-data` field `file`; stdio MCP: `lumi_upload_media`)
- **Stage & edit draft:** `POST /v1/posts` (`lumi_create_post`), `PATCH /v1/posts/{id}` (`lumi_update_post`), `GET /v1/posts` (`lumi_list_posts`), `GET /v1/posts/{id}` (`lumi_get_post`)
- **Owner-consented approve & publish:** `POST /v1/posts/{id}/approve` (`lumi_approve_post`, requires `posts:approve`; pass `version`, `when` = `"now"`/`"proposed"`/ISO-8601, plus `youtube: {acct_id: {privacy, kids, playlist_id?, tags?, thumbnail_media_id?}}` or `pinterest: {acct_id: {board_id}}`)
- **Update an already-published YouTube video (thumbnail, metadata, privacy, playlist):** `PATCH /v1/youtube/{account_id}/videos/{video_id}` (`lumi_update_youtube_video`, requires `posts:approve` + owner confirmation in chat; upload a JPEG/PNG <= 2 MB first via `POST /v1/media/upload` and pass `thumbnail_media_id`, plus optional `title`, `description`, `tags`, `privacy`, `playlist_id` — works on any video owned by that YouTube channel)
- **Reschedule, cancel, restore, & bulk ops:**
  - Reschedule approved post: `POST /v1/posts/{id}/reschedule` (`lumi_reschedule_post`), bulk: `POST /v1/posts/bulk-reschedule` (`lumi_bulk_reschedule_posts`, requires `posts:approve`).
  - Cancel waiting or upcoming scheduled post: `DELETE /v1/posts/{id}` (`lumi_cancel_post`), bulk: `POST /v1/posts/bulk-cancel` (`lumi_bulk_cancel_posts`).
  - Restore cancelled (`kept`) post back to waiting: `POST /v1/posts/{id}/restore` (`lumi_restore_post`).
- **YouTube processing verification:** Lumi checks >15-minute uploads against channel phone verification before uploading and polls YouTube processing status after upload, flipping rejected/abandoned videos to `failed` with YouTube's exact reason.
- **YouTube comments & owner-consented replies:**
  1. One-time opt-in: creator clicks **Enable YouTube comments** once at `https://app.lumi.owenisas.com/#comments` (`youtube.force-ssl`).
  2. Read comments: `GET /v1/comments` (`lumi_list_comments`).
  3. Stage reply draft: `POST /v1/comments/draft` (`lumi_draft_comment_reply`), check drafts: `GET /v1/comments/drafts` (`lumi_list_comment_drafts`).
  4. Publish reply: either the creator approves in `#comments`, OR (with `posts:approve` scope) show the exact reply to the owner in chat and once confirmed call `POST /v1/comments/drafts/{id}/approve` (`lumi_approve_comment_reply`).
- **Calendar:** `GET /v1/schedule?from=ISO&to=ISO` (`lumi_schedule_calendar`)
- **Telemetry:** `GET /v1/analytics/overview?refresh=true` (`lumi_analytics_overview`), `GET /v1/accounts/{account_id}/metrics?refresh=true` (`lumi_account_metrics`), `GET /v1/analytics/posts/{id}?refresh=true` (`lumi_post_metrics`)
- **Webhooks (HMAC-SHA256):** `GET|POST /v1/webhooks`, `POST /v1/webhooks/{id}/test`, `DELETE /v1/webhooks/{id}` (verify `X-Lumi-Signature: t=<ts>,v1=<hex>`; events include `post.rescheduled` and `comment.replied`)
- **Billing, plans & HTTP 402:** `GET /v1/billing/status` returns `plan`, `effective_tier`, `usage`, `limits`, `available_plans`, `trial_days` (7), and `upgrade_url`. Free ($0) covers 1 channel, 5 posts/month, 1 YouTube upload/day, 500 MB, and draft-only API keys (20 req/min). Lite ($2/mo, billed $6/qtr or $19/yr, 2x launch promo with 7-day free trial) unlocks 6 channels, 120 posts/month, 10 YT/day, 20 GB, 6 webhooks, bulk ops, comment replies, and `posts:approve` autopilot (60 req/min). If any call returns HTTP `402` (`code: "upgrade_required"`), stop retrying and hand the human `upgrade_url` (`https://app.lumi.owenisas.com/#settings`).
- **Full OpenAPI schema:** `https://lumi.owenisas.com/openapi.json`
