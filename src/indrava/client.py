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

    def _send_once(self, url: str, method: str, headers: dict[str, str], data: bytes | None) -> Any:
        token = self._token() if callable(self._token) else self._token
        request = urllib.request.Request(
            url, data=data, method=method, headers={"Authorization": f"Bearer {token}", "Accept": "application/json", **headers}
        )
        try:
            with self._open(request, timeout=self.timeout) as response:
                text = response.read().decode()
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
            return json.loads(text) if text else None
        except ValueError:
            return text  # exports answer CSV or Markdown

    def _send(self, url: str, method: str, headers: dict[str, str], data: bytes | None) -> Any:
        for attempt in range(self.max_retries + 1):
            try:
                return self._send_once(url, method, headers, data)
            except IndravaError as error:
                if error.status != 429 or attempt == self.max_retries:
                    raise
                # a 429 was not processed, so repeating even a POST is safe
                self._sleep(min(error.retry_after if error.retry_after is not None else 2.0**attempt, 60))
        raise AssertionError("unreachable")

    def call(self, operation: str, input: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None) -> Any:
        """Calls an operation by its id: `client.call("posts.get", {"id": "..."})`."""
        method, path, data = build_request(operation, input)
        extra = {"Content-Type": "application/json"} if data else {}
        return self._send(f"{self.base_url}/api/v1{path}", method, {**extra, **(headers or {})}, data)

    def pages(self, operation: str, input: dict[str, Any] | None = None) -> Iterator[Any]:
        """Every item of a list that pages with `cursor` (`posts.list`, `media.list`), page after page."""
        query = dict(input or {})
        limit = query.setdefault("limit", 100)
        while True:
            page = self.call(operation, query)
            yield from page
            if len(page) < limit:
                return
            query["cursor"] = page[-1]["id"]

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

    async def call(self, operation: str, input: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None) -> Any:
        return await asyncio.to_thread(self._client.call, operation, input, headers=headers)

    async def pages(self, operation: str, input: dict[str, Any] | None = None) -> AsyncIterator[Any]:
        query = dict(input or {})
        limit = query.setdefault("limit", 100)
        while True:
            page = await self.call(operation, query)
            for item in page:
                yield item
            if len(page) < limit:
                return
            query["cursor"] = page[-1]["id"]

    async def upload(self, content: bytes, name: str, *, content_type: str = "application/octet-stream", client_id: str | None = None) -> Any:
        return await asyncio.to_thread(self._client.upload, content, name, content_type=content_type, client_id=client_id)
