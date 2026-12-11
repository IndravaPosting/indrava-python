# indrava (Python)

[![CI](https://github.com/IndravaPosting/indrava-python/actions/workflows/ci.yml/badge.svg)](https://github.com/IndravaPosting/indrava-python/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/indrava.svg)](https://pypi.org/project/indrava/)

The Python client for the [Indrava](https://indrava.net) API: schedule and publish social media
posts, manage channels, media, approvals, the inbox and analytics. It has a sync and an async
client, one method per API operation (all 701), no dependencies (standard library only) and
type hints on every input. Python 3.11 or newer.

## Install

```sh
pip install indrava
```

## Quickstart

```python
from indrava import Client

client = Client()  # reads INDRAVA_API_KEY

channels = client.channels_list()
post = client.posts_save(
    {
        "action": "schedule",
        "scheduledAt": "2027-01-31T09:00:00Z",
        "parts": [{"text": "Hello from Indrava"}],
        "targets": [{"channelId": channels[0]["id"]}],
    },
    headers={"Idempotency-Key": "launch-1"},  # a retry returns the same post
)
```

Async:

```python
from indrava import AsyncClient

client = AsyncClient()
me = await client.info_me()
async for post in client.pages("posts.list", {"status": ["scheduled"]}):
    print(post["id"])
```

## Authentication

Make an API key in the app under Developers; its scopes decide what it may call (`GET /me` says
which). The key comes from `Client("<key>")` or the `INDRAVA_API_KEY` environment variable.
`api_key` may also be a function returning the current token, for OAuth tokens that rotate.
Without the `posts:publish` scope a key only saves drafts.

## Usage

- `posts.save` is `client.posts_save(...)`, `analytics.overview` is `client.analytics_overview(...)`;
  `client.call("posts.get", {"id": "..."})` does the same by operation id. Path, query and body
  fields share one dict (`PostsSaveInput` and so on are `TypedDict`s).
- Answers are the decoded JSON (dicts and lists); an export answers its text.
- Errors: a refusal raises `IndravaError` with `status`, `code`, `data`, `body` and, on a 429,
  `retry_after`. A 429 is retried `max_retries` times (default 2), waiting for `Retry-After`.
- `client.pages("posts.list", {...})` follows the cursor (the `X-Next-Cursor` header) through every page.
- `client.wait_until_settled(post_id)` polls until every channel is done (published, failed,
  `partial`, or a draft again after its `mediaAsync` files failed) and returns the post.
- `client.upload(bytes, "photo.jpg", content_type="image/jpeg")` adds a file to the media
  library; pass the answer's `id` in a part's `mediaIds`.
- `client.upload_file("video.mp4")` (a path or bytes) sends a file of any size through the
  resumable upload, piece by piece; `resume=upload_id` goes on after a dropped connection,
  `on_progress` reports `uploadId`, `sent` and `size`. `client.import_url(url)` adds a file
  from a public address and `client.wait_for_media(id)` waits until the library has it.
- A 403 `INSUFFICIENT_SCOPE` names the missing scope in `error.data["required"]`.
- Another host: `Client(key, base_url="https://api.example.com")` (origin, without `/api/v1`) or
  `INDRAVA_BASE_URL`.

## Channel words

`client.resolve_channels(words)` (and `match_channels` for one word) turns the words the CLI's `--channel` takes into channel ids: an id,
`all` (every channel but partner/broadcast ones), `all+broadcast` (those too), a channel set's name,
a platform, an `@handle` or a channel name. A word that matches several channels, or none, is an error
listing them.

It answers only ids. When the words were anything but `all` alone, add `"includeBroadcast": True` to the post you
create, dry-run or validate with them: the API answers 400 `broadcast_not_confirmed` to a key that
sends partner broadcast channels by id without it.

## Webhooks

```python
from indrava import WebhookVerificationError, verify_webhook

try:
    event = verify_webhook(secret, raw_body, request.headers)  # the raw bytes, not re-encoded JSON
except WebhookVerificationError:
    ...  # answer 400
if event["type"] == "post.published":
    print(event["data"]["postId"])
```

`event` is a `WebhookEvent`: a union of one `TypedDict` per event type (`indrava.events`), so a
type checker narrows `event["data"]` on `event["type"]`. `WebhookEventType` lists every type.
Signatures older than 5 minutes are refused (`tolerance=` changes that).

`examples/` has listing channels, scheduling a post with media and listing posts.

## Development

`src/indrava/operations.py` is generated from `openapi.json`: `python3 scripts/generate.py`
(`--check` fails when stale). Tests: `pip install pytest && python -m pytest`.

## Links

[API docs](https://indrava.forumulate.com) · [App](https://app.indrava.net) · MCP server: `https://api.indrava.net/mcp`
 · other SDKs: [indrava-go](https://github.com/IndravaPosting/indrava-go), [indrava-ruby](https://github.com/IndravaPosting/indrava-ruby)

MIT licensed.
