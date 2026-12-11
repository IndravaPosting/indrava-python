"""The HTTP clients: bearer auth, JSON in and out, errors, 429 retries, paging and uploads.
Standard library only; `AsyncClient` runs the same code on a worker thread."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from .operations import OPERATIONS, AsyncOperations, Operations

DEFAULT_BASE_URL = "https://api.indrava.net"
SETTLED = ("published", "failed", "partial")  # the statuses a post leaves only when a person acts


class IndravaError(Exception):
    """The API refused or failed. `code` is the API's own (`FORBIDDEN`, `PLAN_LIMIT_REACHED`, ...)."""

    def __init__(self, status: int, body: Any = None, retry_after: float | None = None):
        parsed = body if isinstance(body, dict) else {}
        super().__init__(parsed.get("message") or f"The API answered {status}")
        self.status = status
        self.body = body
        self.code = parsed.get("code")
        self.data = parsed.get("data")
        self.retry_after = retry_after  # seconds to wait, on a 429


def _query(params: list[tuple[str, str]], name: str, value: Any) -> None:
    """`a[]=1&b[c]=2`: the bracket form the API reads arrays and objects from."""
    if value is None:
        return
    if isinstance(value, bool):
        params.append((name, "true" if value else "false"))
    elif isinstance(value, list):
        for item in value:
            _query(params, f"{name}[]", item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _query(params, f"{name}[{key}]", item)
    else:
        params.append((name, str(value)))


def build_request(operation: str, input: dict[str, Any] | None = None) -> tuple[str, str, bytes | None]:
    """The HTTP request of an operation: method, path under `/api/v1` with its query, JSON body."""
    op = OPERATIONS.get(operation)
    if op is None:
        raise ValueError(f"Unknown operation: {operation}")
    rest = dict(input or {})

    def fill(match: re.Match[str]) -> str:
        value = rest.pop(match.group(1), None)
        if value in (None, ""):
            raise ValueError(f"{operation} needs {match.group(1)}")
        return urllib.parse.quote(str(value), safe="")

    path = re.sub(r"\{(\w+)\}", fill, op["path"])
    params: list[tuple[str, str]] = []
    body: dict[str, Any] = {}
    for name, value in rest.items():
        if name in op["query"]:
            _query(params, name, value)
        elif value is not None:
            body[name] = value
    if params:
        path += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if op["method"] != "GET" and body else None
    return op["method"], path, data


def _same(a: str | None, b: str) -> bool:
    return bool(a) and a.lstrip("@").lower() == b.lstrip("@").lower()


def match_channels(word: str, channels: list[dict[str, Any]], sets: list[dict[str, Any]]) -> list[str]:
    """Channel ids for one word as the CLI's `--channel` takes it: an id, `all` (every channel but
    partner/broadcast ones), `all+broadcast` (those too), a channel set's
    name (all its channels), or one channel by platform (`instagram`), `@handle` or name.
    Raises `ValueError` when the word matches several channels or none, listing them."""
    # a broadcast channel fans out to partners: only `all+broadcast` or its own name sends there
    if word == "all":
        return [c["id"] for c in channels if not c.get("broadcast")]
    if word == "all+broadcast":
        return [c["id"] for c in channels]
    if any(c["id"] == word for c in channels):
        return [word]
    group = next((x for x in sets if _same(x["name"], word)), None)
    if group:
        return list(group["channelIds"])
    if word.startswith("@"):
        found = [c for c in channels if _same(c.get("handle"), word)]
    else:
        found = [c for c in channels if c["provider"] == word] or [
            c for c in channels if _same(c["name"], word) or _same(c.get("handle"), word)
        ]
    if len(found) == 1:
        return [found[0]["id"]]
    if found:
        listed = ", ".join(f'{c["id"]} ({c["provider"]} {c["name"]})' for c in found)
        raise ValueError(f'"{word}" matches {len(found)} channels: {listed}')
    raise ValueError(f'No channel matches "{word}"')


class Client(Operations):
    """`Client(api_key).posts_list({"limit": 10})`.

    `api_key` defaults to `$INDRAVA_API_KEY` (a string, or a function returning one, for rotating
    OAuth tokens) and `base_url` to `$INDRAVA_BASE_URL` or https://api.indrava.net (origin, no `/api/v1`).
    A 429 is retried `max_retries` times, waiting for `Retry-After`.
    """

    def __init__(
        self,
        api_key: str | Callable[[], str] | None = None,
        *,
        base_url: str | None = None,
        timeout: float = 30,
        max_retries: int = 2,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], Any] = time.sleep,
    ):
        key = api_key or os.environ.get("INDRAVA_API_KEY")
        if not key:
            raise ValueError("Pass api_key or set INDRAVA_API_KEY")
        self.base_url = (base_url or os.environ.get("INDRAVA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._token = key
        self.timeout = timeout
        self.max_retries = max_retries
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep

    def _send_once(self, url: str, method: str, headers: dict[str, str], data: bytes | None) -> tuple[Any, Any]:
        token = self._token() if callable(self._token) else self._token
        request = urllib.request.Request(
            url, data=data, method=method, headers={"Authorization": f"Bearer {token}", "Accept": "application/json", **headers}
        )
        try:
            with self._open(request, timeout=self.timeout) as response:
                text = response.read().decode()
                answered = getattr(response, "headers", None) or {}
        except urllib.error.HTTPError as error:
            text = error.read().decode()
            try:
                body = json.loads(text) if text else None
            except ValueError:
                body = {"message": text[:500]}
            wait = error.headers.get("Retry-After") if error.headers else None
            try:
                after = float(wait) if wait and error.code == 429 else None
            except ValueError:
                after = None
            raise IndravaError(error.code, body, after) from None
        try:
            return (json.loads(text) if text else None), answered
        except ValueError:
            return text, answered  # exports answer CSV or Markdown

    def _send(self, url: str, method: str, headers: dict[str, str], data: bytes | None, *, full: bool = False) -> Any:
        """The answer's body; with `full`, `(body, headers)`."""
        for attempt in range(self.max_retries + 1):
            try:
                answer = self._send_once(url, method, headers, data)
                return answer if full else answer[0]
            except IndravaError as error:
                if error.status != 429 or attempt == self.max_retries:
                    raise
                # a 429 was not processed, so repeating even a POST is safe
                self._sleep(min(error.retry_after if error.retry_after is not None else 2.0**attempt, 60))
        raise AssertionError("unreachable")

    def call(
        self, operation: str, input: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None, full: bool = False
    ) -> Any:
        """Calls an operation by its id: `client.call("posts.get", {"id": "..."})`. `full`: `(body, headers)`."""
        method, path, data = build_request(operation, input)
        extra = {"Content-Type": "application/json"} if data else {}
        return self._send(f"{self.base_url}/api/v1{path}", method, {**extra, **(headers or {})}, data, full=full)

    def _page(self, operation: str, query: dict[str, Any]) -> tuple[list[Any], str | None]:
        """One page and the cursor of the next one, `None` after the last."""
        page, headers = self.call(operation, query, full=True)
        # the server says where the next page starts; an older one only fills the page
        following = headers.get("X-Next-Cursor")
        if following:
            return page, following
        return page, (page[-1]["id"] if page and len(page) >= query["limit"] else None)

    def pages(self, operation: str, input: dict[str, Any] | None = None) -> Iterator[Any]:
        """Every item of a list that pages with `cursor` (`posts.list`, `media.list`), page after page."""
        query = dict(input or {})
        query.setdefault("limit", 100)
        while True:
            page, query["cursor"] = self._page(operation, query)
            yield from page
            if query["cursor"] is None:
                return

    def upload_file(
        self,
        source: bytes | str | os.PathLike[str],
        name: str | None = None,
        *,
        client_id: str | None = None,
        resume: str | None = None,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
    ) -> Any:
        """Adds a file of any size (bytes, or a path read piece by piece) through the resumable upload,
        going on from where it stopped after a dropped connection. `resume`: the `uploadId` of an upload
        started earlier (`on_progress` reports it with `sent` and `size`)."""
        if isinstance(source, (bytes, bytearray)):
            data, size = bytes(source), len(source)

            def read(offset: int, count: int) -> bytes:
                return data[offset : offset + count]
        else:
            path = os.fspath(source)
            size, name = os.path.getsize(path), name or os.path.basename(path)

            def read(offset: int, count: int) -> bytes:
                with open(path, "rb") as file:
                    file.seek(offset)
                    return file.read(count)

        # the resumable upload lives outside /api/v1, beside /media/upload
        base = f"{self.base_url}/media/uploads"
        if resume:
            upload_id, offset, chunk = resume, self._send(f"{base}/{resume}", "GET", {}, None)["offset"], 16 * 1024**2
            # a piece is 16 MB on every server so far; `direct` is found out by asking for a piece's address
            try:
                self._send(f"{base}/{resume}/part?offset={offset}", "GET", {}, None)
                direct = True
            except IndravaError:
                direct = False
        else:
            made = self._send(
                base,
                "POST",
                {"Content-Type": "application/json"},
                json.dumps({"name": name or "upload", "size": size, **({"clientId": client_id} if client_id else {})}).encode(),
            )
            upload_id, offset, chunk, direct = made["id"], 0, made["chunkBytes"], made["direct"]
        failures = 0
        while offset < size:
            piece = read(offset, chunk)
            try:
                if direct:
                    url = self._send(f"{base}/{upload_id}/part?offset={offset}", "GET", {}, None)["url"]
                    # a presigned address: our bearer must not go to the store
                    try:
                        with self._open(urllib.request.Request(url, data=piece, method="PUT"), timeout=self.timeout):
                            pass
                    except urllib.error.HTTPError as error:
                        raise IndravaError(error.code, {"message": "The storage refused a piece"}) from None
                    offset += len(piece)
                else:
                    try:
                        answer = self._send(
                            f"{base}/{upload_id}",
                            "PATCH",
                            {"Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"},
                            piece,
                        )
                    except IndravaError as error:
                        # 409: the server has more or less than we thought; it says how much
                        if error.status != 409:
                            raise
                        answer = error.body
                    offset = (answer or {}).get("offset", offset)
                failures = 0
            except Exception as error:
                if isinstance(error, IndravaError) and error.status < 500 and error.status != 429:
                    raise
                failures += 1
                if failures > 5:
                    raise
                self._sleep(2**failures)
                # where the server is now: a piece that arrived before the line dropped is not sent again
                offset = self._send(f"{base}/{upload_id}", "GET", {}, None)["offset"]
            if on_progress:
                on_progress({"uploadId": upload_id, "sent": offset, "size": size})
        return self._send(f"{base}/{upload_id}/complete", "POST", {}, None)

    def import_url(self, url: str, **options: Any) -> Any:
        """Adds a file from a public address (`POST /media/import`)."""
        return self.call("media.importUrl", {**options, "url": url})

    def _wait(self, what: str, poll: Callable[[], Any], timeout: float, interval: float) -> Any:
        until = time.monotonic() + timeout
        while True:
            found = poll()
            if found is not None:
                return found
            if time.monotonic() + interval > until:
                raise TimeoutError(f"Timed out waiting for {what}")
            self._sleep(interval)
            interval = min(interval * 1.5, 30)

    def wait_for_media(self, id: str, *, timeout: float = 600, interval: float = 2) -> Any:
        """The file once the library has it: waits while `GET /media/{id}` answers 404."""

        def poll() -> Any:
            try:
                return self.call("media.get", {"id": id})
            except IndravaError as error:
                if error.status == 404:
                    return None
                raise

        return self._wait(f"media {id}", poll, timeout, interval)

    def wait_until_settled(self, post_id: str, *, timeout: float = 600, interval: float = 2) -> Any:
        """The post once every channel is done: published, failed, partly published, or a draft again
        after its `mediaAsync` files failed. Polls `GET /posts/{id}` with a growing pause (from
        `interval` seconds to 30); the targets carry `remoteUrl`, `error` and `errorCode`.
        Raises `TimeoutError` when `timeout` seconds pass first."""

        def poll() -> Any:
            post = self.call("posts.get", {"id": post_id})
            # a draft with a problem: its `mediaAsync` files could not be fetched
            settled = post["status"] in SETTLED or (post["status"] == "draft" and post.get("draftProblem"))
            return post if settled else None

        return self._wait(f"post {post_id}", poll, timeout, interval)

    def resolve_channels(self, words: list[str]) -> list[str]:
        """Channel ids for words as `match_channels` takes them, without duplicates.

        Only ids come back: when the words were anything but `all` alone, add
        `"includeBroadcast": True` to the post, or the API answers 400 `broadcast_not_confirmed`
        for a partner channel."""
        channels = self.call("channels.list", {"status": "active"})
        try:
            sets = self.call("channelSets.list")
        except IndravaError:
            sets = []
        return list(dict.fromkeys(i for w in words for i in match_channels(w, channels, sets)))

    def upload(self, content: bytes, name: str, *, content_type: str = "application/octet-stream", client_id: str | None = None) -> Any:
        """Adds a file to the media library; the answer's `id` goes into a post part's `mediaIds`."""
        boundary = uuid.uuid4().hex
        safe = name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\nContent-Type: {content_type}\r\n\r\n'
        data = head.encode() + content + f"\r\n--{boundary}--\r\n".encode()
        # outside /api/v1: the one route that takes a file instead of JSON
        query = f"?clientId={urllib.parse.quote(client_id, safe='')}" if client_id else ""
        return self._send(f"{self.base_url}/media/upload{query}", "POST", {"Content-Type": f"multipart/form-data; boundary={boundary}"}, data)


class AsyncClient(AsyncOperations):
    """The same API as `Client`, awaitable. Requests run on worker threads (no dependency)."""

    def __init__(self, api_key: str | Callable[[], str] | None = None, **options: Any):
        self._client = Client(api_key, **options)
        self.base_url = self._client.base_url

    async def call(
        self, operation: str, input: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None, full: bool = False
    ) -> Any:
        return await asyncio.to_thread(self._client.call, operation, input, headers=headers, full=full)

    async def pages(self, operation: str, input: dict[str, Any] | None = None) -> AsyncIterator[Any]:
        query = dict(input or {})
        query.setdefault("limit", 100)
        while True:
            page, query["cursor"] = await asyncio.to_thread(self._client._page, operation, query)
            for item in page:
                yield item
            if query["cursor"] is None:
                return

    async def upload_file(self, source: bytes | str | os.PathLike[str], name: str | None = None, **options: Any) -> Any:
        return await asyncio.to_thread(self._client.upload_file, source, name, **options)

    async def import_url(self, url: str, **options: Any) -> Any:
        return await asyncio.to_thread(self._client.import_url, url, **options)

    async def wait_for_media(self, id: str, **options: Any) -> Any:
        return await asyncio.to_thread(self._client.wait_for_media, id, **options)

    async def wait_until_settled(self, post_id: str, **options: Any) -> Any:
        return await asyncio.to_thread(self._client.wait_until_settled, post_id, **options)

    async def resolve_channels(self, words: list[str]) -> list[str]:
        return await asyncio.to_thread(self._client.resolve_channels, words)

    async def upload(self, content: bytes, name: str, *, content_type: str = "application/octet-stream", client_id: str | None = None) -> Any:
        return await asyncio.to_thread(self._client.upload, content, name, content_type=content_type, client_id=client_id)
