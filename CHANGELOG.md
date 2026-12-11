# Changelog

## 0.2.2 (2026-12-11)

- Typed webhook events, generated from the spec's `webhooks`: `WebhookEventType` (every event
  type), one `TypedDict` per payload (`PostPublishedData`) and envelope (`PostPublishedEvent`) in
  `indrava.events`, and their union `WebhookEvent`.
- `verify_webhook` returns a `WebhookEvent`.

## 0.2.1

- `GET /links/domains/{host}/setup`: the setup snippets for a short-link domain (proxy or redirect).
- Link domains take and answer `pathPrefix` and `mode` (short links on a path of your own domain).
- `firstCommentDelayMinutes`: post the first comment a set number of minutes after the post.
- Preview parts carry `kind` (post, comment or reply).
- Channels answer `expiresAt` and `statusReason`; the API sends a `channel.expiring` webhook
  before a channel's access runs out.
- `GET /channels/{channelId}/options/{field}`: live options for a provider field.
- 689 operations (was 686).

## 0.2.0

- Every operation of the live API: 686 (was 270).
- `upload_file` (resumable upload of any size, `resume`, `on_progress`), `import_url`,
  `wait_for_media`, `wait_until_settled`; `call(..., full=True)` answers `(body, headers)`.
- `pages` follows the `X-Next-Cursor` header the server sends.
- `INSUFFICIENT_SCOPE` (403) names the missing scope in `IndravaError.data["required"]`.
- Breaking: `limits_channel` answers `{"limits", "credits"}` instead of a bare list.
- Post statuses now include `partial` and `media_pending`; short links are opt-in
  (`standard.links.shorten`, a target's `settings.links.shorten`, or `links_update_settings`).

## 0.1.0

- Initial release: one method per operation of the Indrava public API (270 operations), generated from the OpenAPI file.
