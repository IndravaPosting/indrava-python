# Changelog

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
