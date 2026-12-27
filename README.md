# Feedkeeping for Python

The official Python client for the [Feedkeeping](https://feedkeeping.com) social media posting API: publish video, images and text to LinkedIn, X, Bluesky, Discord, Telegram, Slack, Mastodon and Dev.to with **one request**. YouTube works from the Feedkeeping web app only, not through the API. TikTok, Instagram, Facebook and Threads are waiting for the networks' approval, so most accounts can't connect them yet.

- Sync and async clients, built on [httpx](https://www.python-httpx.org) (the only dependency).
- Typed: every request and response, including each network's `options`, with `TypedDict`s and `py.typed`.
- Uploads send each file's MIME type, so a video is treated as a video.
- Python 3.8+.

```bash
pip install feedkeeping
```

## Quick start

Create a key in the dashboard under **Agents and API**, then:

```bash
export FEEDKEEPING_KEY=fk_live_...
```

```python
from feedkeeping import Feedkeeping

fk = Feedkeeping()  # reads FEEDKEEPING_KEY

post = fk.posts.create(
    platforms=["linkedin", "x", "bluesky"],
    caption="New episode is live",
    files=["episode-clip.mp4"],
)
print(post)
```

Every network answers in the same shape, so you handle one response instead of eight:

```json
{
  "id": "post_3f9c…",
  "status": "partial",
  "platforms": ["linkedin", "x", "bluesky"],
  "results": {
    "linkedin": { "ok": true,  "status": "published", "url": "https://www.linkedin.com/feed/update/…", "error": null },
    "x":        { "ok": true,  "status": "published", "url": "https://x.com/…", "error": null },
    "bluesky":  { "ok": false, "status": "failed",    "url": null, "error": "…the network's own reason…" }
  }
}
```

### Async

```python
import asyncio
from feedkeeping import AsyncFeedkeeping

async def main():
    async with AsyncFeedkeeping() as fk:
        post = await fk.posts.create(platforms=["linkedin", "x"], caption="Hello from asyncio")
        print(post["results"])

asyncio.run(main())
```

`AsyncFeedkeeping` has the same methods as `Feedkeeping`; await each one.

## The client

```python
Feedkeeping(
    api_key=None,      # default: FEEDKEEPING_KEY from the environment
    base_url=None,     # default: FEEDKEEPING_API_URL from the environment, else https://feedkeeping.com/api
    timeout=600.0,     # seconds per request (enough for big uploads); None turns it off
    http_client=None,  # your own httpx.Client (AsyncFeedkeeping: httpx.AsyncClient)
)
```

Use it as a context manager (`with Feedkeeping() as fk:`) or call `fk.close()` when done (`await fk.aclose()` for async).

## Posts

### `posts.create(*, platforms, caption=None, title=None, profile=None, scheduled_at=None, options=None, draft=None, require_approval=None, files=None, wait=True)`

Publish now, or later with `scheduled_at`. Text posts are sent as JSON; with `files` the client sends `multipart/form-data`.

```python
from datetime import datetime, timezone

# Text to several networks, with a first comment on LinkedIn
fk.posts.create(
    platforms=["linkedin", "x", "bluesky", "mastodon"],
    caption="We shipped dark mode.",
    options={"linkedin": {"first_comment": "Changelog: https://example.com/changelog"}},
)

# Schedule (a datetime or an ISO 8601 string; naive datetimes are taken as UTC)
fk.posts.create(platforms=["x"], caption="Tomorrow at 9", scheduled_at=datetime(2030, 1, 15, 9, 0, tzinfo=timezone.utc))

# A carousel, under another brand
fk.posts.create(platforms=["linkedin", "x"], caption="Before and after", profile="acme",
                files=["before.jpg", "after.jpg"])
```

| Argument | |
|---|---|
| `platforms` | Required. `linkedin`, `x`, `bluesky`, `discord`, `telegram`, `slack`, `mastodon`, `devto`. Also accepted, but waiting for the networks' approval, so most accounts can't connect them yet: `tiktok`, `instagram`, `facebook`, `threads`. The types also list `youtube` (web app only: the API refuses it) and networks that are coming soon. |
| `caption` | The text. Required unless media is attached. |
| `title` | For networks that use one (Dev.to). Defaults to the caption. |
| `profile` | Brand slug, default `default`. |
| `scheduled_at` | `datetime` or ISO 8601 string. Omit to publish now. |
| `options` | Per-network settings keyed by network, typed as `NetworkOptions`: `{"linkedin": {"first_comment": "Link in the comments"}}`. Unknown fields are rejected by the API, so typos never pass silently. |
| `draft` / `require_approval` | Hold the post for a person to approve in the dashboard. |
| `files` | Paths, open binary files, or `(name, bytes_or_file)` / `(name, bytes_or_file, content_type)` tuples. Up to 20 files, 512 MB each: one video, several images, or a document. |
| `wait` | `True` (default) waits until every network has answered. `False` returns as soon as the post is accepted (`?async=1`). |

```python
import io

fk.posts.create(
    platforms=["x"], caption="Our launch, in 30 seconds",
    options={"x": {"reply_settings": "following"}},
    files=[("launch.mp4", io.BytesIO(video_bytes))],
)
```

**Held posts.** With `draft`, `require_approval`, or a key that must ask first, the API answers `202` and `create` returns a `HeldPost` (`{"approval_id", "status": "draft" | "pending_approval", "message"}`) instead of a `Post`:

```python
from feedkeeping import is_held_post

res = fk.posts.create(platforms=["x"], caption="Check me first", require_approval=True)
if is_held_post(res):
    print("Waiting for approval:", res["approval_id"])
```

### Big uploads: `wait=False` and `posts.wait_for(post_id)`

```python
queued = fk.posts.create(platforms=["linkedin", "x"], caption="Ep. 12", files=["ep12.mp4"], wait=False)
post = fk.posts.wait_for(queued["id"])  # polls every 3 s, gives up after 10 minutes
```

`wait_for(post_id, *, interval=3.0, timeout=600.0)` returns once the status is no longer `queued` or `publishing`. A scheduled post returns at once with status `scheduled`.

### `posts.get(post_id)`

One post and each network's result.

### `posts.list(*, status=None, limit=None)`

Recent posts, newest first, as a list. `status` is one of `queued`, `scheduled`, `publishing`, `published`, `partial`, `failed`, `cancelled`; `limit` is 1 to 200 (default 50).

### `posts.cancel(post_id)`

Cancel a scheduled post. Returns `{"id": ..., "status": "cancelled"}`. Only scheduled posts can be cancelled; anything else raises a `409` (`not_cancellable`). Published posts are not removed from the networks.

## Brands

### `profiles.list()`

Your brands and their connected accounts: `[{"slug", "name", "accounts": [{"platform", "handle", "sandbox"}]}]`.

### `profiles.create(*, slug, name=None)`

Create a brand. `slug` is lowercase letters, digits, `-` and `_` (up to 48). Connect its social accounts afterwards in the dashboard.

## Errors

Every failed request raises a `FeedkeepingError` with the API's own code and message:

```python
from feedkeeping import FeedkeepingError

try:
    fk.posts.create(platforms=["x"], caption="Hello")
except FeedkeepingError as err:
    print(err.status, err.code, err.message)  # e.g. 402 plan_limit "Monthly post limit reached…"
```

| `status` | When |
|---|---|
| `400` | Bad input: unknown platform, bad option, empty post, bad schedule |
| `401` | Missing or invalid API key |
| `402` | Plan limit reached, or the brand is paused |
| `403` | The key isn't allowed to do that |
| `404` | Unknown brand or post |
| `409` | Cancelling a post that isn't scheduled; creating a brand whose slug exists |
| `413` | A file is over 512 MB |
| `0` | No answer: `connection_error`, `timeout`, or `wait_timeout` from `wait_for` |

`err.body` holds the parsed response body.

## Types

Responses are plain dicts typed as `Post`, `HeldPost`, `NetworkResult`, `Profile` and friends. `NetworkOptions` and one `TypedDict` per network (`YoutubeOptions`, `TiktokOptions`, `LinkedinOptions`, …), `Platform` and `PLATFORMS` are generated from the [OpenAPI spec](https://feedkeeping.com/openapi.json) with `python scripts/generate_options.py`.

## Use it from an AI agent

Feedkeeping is also a remote MCP server at `https://feedkeeping.com/mcp`. See [feedkeeping-examples](https://github.com/visiansystems/feedkeeping-examples) for Claude, ChatGPT, Cursor and VS Code setups.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
pytest                       # unit tests, HTTP is mocked with respx

# Live tests post for real. Use a test brand.
FEEDKEEPING_KEY=fk_live_... FEEDKEEPING_API_URL=https://feedkeeping.com/api \
FEEDKEEPING_TEST_PLATFORM=discord FEEDKEEPING_TEST_VIDEO=./clip.mp4 pytest -m live
```

## Links

[Docs](https://feedkeeping.com/docs) · [OpenAPI 3.1 spec](https://feedkeeping.com/openapi.json) · [Pricing](https://feedkeeping.com/pricing) · [Node.js SDK](https://github.com/visiansystems/feedkeeping-node) · [Examples](https://github.com/visiansystems/feedkeeping-examples) · support@feedkeeping.com

MIT licensed. Feedkeeping is a hosted service by Visian Systems Ltd.
