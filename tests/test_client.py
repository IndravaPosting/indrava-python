import asyncio
import base64
import hashlib
import hmac
import io
import json
import urllib.error

import pytest

from indrava import OPERATIONS, AsyncClient, Client, IndravaError, WebhookVerificationError, build_request, match_channels, verify_webhook
from indrava.operations import AsyncOperations, Operations


class Response(io.BytesIO):
    headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def fake(*answers):
    """An opener that answers in order and records the requests."""
    seen = []

    def opener(request, timeout=None):
        seen.append(request)
        answer = answers[len(seen) - 1]
        if isinstance(answer, Exception):
            raise answer
        headers = {}
        if isinstance(answer, tuple):
            answer, headers = answer
        response = Response(answer if isinstance(answer, bytes) else json.dumps(answer).encode())
        response.headers = headers
        return response

    return opener, seen


def http_error(status, body, headers=None):
    return urllib.error.HTTPError("u", status, "x", headers or {}, io.BytesIO(json.dumps(body).encode()))


def test_every_operation_has_a_sync_and_an_async_method():
    for cls in (Operations, AsyncOperations):
        assert len([n for n in vars(cls) if not n.startswith("_") and n != "call"]) == len(OPERATIONS)
    assert len(OPERATIONS) == 701


def test_build_request():
    assert build_request("posts.get", {"id": "a/b"}) == ("GET", "/posts/a%2Fb", None)
    _, path, _ = build_request("posts.list", {"status": ["draft", "failed"], "limit": 5})
    assert "status%5B%5D=draft" in path
    _, _, data = build_request("posts.save", {"action": "draft", "parts": [{"text": "x"}], "targets": []})
    assert json.loads(data)["action"] == "draft"
    with pytest.raises(ValueError):
        build_request("posts.get", {})
    with pytest.raises(ValueError):
        build_request("nope.nope")


def test_key_and_base_url_come_from_the_environment(monkeypatch):
    monkeypatch.delenv("INDRAVA_API_KEY", raising=False)
    with pytest.raises(ValueError):
        Client()
    monkeypatch.setenv("INDRAVA_API_KEY", "envkey")
    opener, seen = fake({"ok": True})
    client = Client(opener=opener)
    assert client.base_url == "https://api.indrava.net"
    client.info_me()
    assert seen[0].full_url == "https://api.indrava.net/api/v1/me"
    assert seen[0].get_header("Authorization") == "Bearer envkey"


def test_call_sends_bearer_and_json():
    opener, seen = fake({"id": "p1"})
    client = Client("secret", base_url="http://x/", opener=opener)
    out = client.posts_save({"action": "draft", "parts": [{"text": "x"}], "targets": []}, headers={"Idempotency-Key": "k"})
    assert out == {"id": "p1"}
    assert seen[0].full_url == "http://x/api/v1/posts"
    assert seen[0].get_header("Authorization") == "Bearer secret"
    assert seen[0].get_header("Idempotency-key") == "k"


def test_error_carries_status_code_and_body():
    client = Client("k", base_url="http://x", opener=fake(http_error(403, {"code": "FORBIDDEN", "message": "no"}))[0])
    with pytest.raises(IndravaError) as caught:
        client.info_me()
    assert (caught.value.status, caught.value.code, caught.value.body["message"]) == (403, "FORBIDDEN", "no")


def test_429_is_retried_after_retry_after():
    slow = http_error(429, {"code": "RATE"}, {"Retry-After": "7"})
    opener, seen = fake(slow, {"id": "me"})
    waits = []
    client = Client("k", base_url="http://x", opener=opener, sleep=waits.append)
    assert client.info_me() == {"id": "me"}
    assert waits == [7.0] and len(seen) == 2


def test_429_gives_up_after_max_retries():
    err = lambda: http_error(429, {"code": "RATE"}, {"Retry-After": "1"})  # noqa: E731
    opener, seen = fake(err(), err(), err())
    client = Client("k", base_url="http://x", opener=opener, sleep=lambda _: None, max_retries=2)
    with pytest.raises(IndravaError) as caught:
        client.info_me()
    assert caught.value.status == 429 and caught.value.retry_after == 1.0 and len(seen) == 3


def test_text_answers_are_returned_as_text():
    assert Client("k", base_url="http://x", opener=fake(b"a,b\n1,2")[0]).call("posts.export") == "a,b\n1,2"


def test_pages_follow_the_cursor():
    opener, seen = fake([{"id": "a"}, {"id": "b"}], [{"id": "c"}])
    client = Client("k", base_url="http://x", opener=opener)
    assert [p["id"] for p in client.pages("posts.list", {"limit": 2})] == ["a", "b", "c"]
    assert "cursor=b" in seen[1].full_url


def test_pages_follow_the_next_cursor_header():
    opener, seen = fake(([{"id": "a"}], {"X-Next-Cursor": "z"}), [{"id": "c"}])
    client = Client("k", base_url="http://x", opener=opener)
    assert [p["id"] for p in client.pages("posts.list", {"limit": 2})] == ["a", "c"]
    assert "cursor=z" in seen[1].full_url and len(seen) == 2


def test_upload_file_resumes_after_a_409():
    opener, seen = fake(
        {"id": "u1", "chunkBytes": 4, "direct": False},
        http_error(409, {"offset": 2}),
        {"offset": 6},
        {"id": "m1"},
    )
    progress = []
    client = Client("k", base_url="http://x", opener=opener)
    assert client.upload_file(b"abcdef", "a.bin", on_progress=progress.append) == {"id": "m1"}
    assert json.loads(seen[0].data) == {"name": "a.bin", "size": 6}
    assert seen[2].get_header("Upload-offset") == "2" and seen[2].data == b"cdef"
    assert seen[3].full_url == "http://x/media/uploads/u1/complete"
    assert [p["sent"] for p in progress] == [2, 6]


def test_upload_file_direct_puts_without_the_bearer():
    opener, seen = fake({"id": "u1", "chunkBytes": 8, "direct": True}, {"url": "http://store/p"}, b"", {"id": "m1"})
    assert Client("k", base_url="http://x", opener=opener).upload_file(b"abc", "a") == {"id": "m1"}
    assert seen[2].full_url == "http://store/p" and seen[2].get_header("Authorization") is None


def test_import_url_and_wait_for_media():
    opener, seen = fake({"id": "m1"}, http_error(404, {"code": "NOT_FOUND"}), {"id": "m1"})
    client = Client("k", base_url="http://x", opener=opener, sleep=lambda _: None)
    assert client.import_url("https://e/x.png", name="x") == {"id": "m1"}
    assert json.loads(seen[0].data) == {"name": "x", "url": "https://e/x.png"}
    assert client.wait_for_media("m1") == {"id": "m1"} and len(seen) == 3


def test_wait_until_settled():
    opener, _ = fake({"status": "publishing"}, {"status": "draft"}, {"status": "partial"})
    waits = []
    client = Client("k", base_url="http://x", opener=opener, sleep=waits.append)
    assert client.wait_until_settled("p1")["status"] == "partial"
    assert waits == [2, 3.0]
    opener, _ = fake({"status": "publishing"})
    with pytest.raises(TimeoutError):
        Client("k", base_url="http://x", opener=opener, sleep=waits.append).wait_until_settled("p1", timeout=1)


def test_upload():
    opener, seen = fake({"id": "m1"})
    Client("k", base_url="http://x", opener=opener).upload(b"data", "a.png", content_type="image/png", client_id="c 1")
    assert seen[0].full_url == "http://x/media/upload?clientId=c%201"
    assert b'filename="a.png"' in seen[0].data


def test_async_client():
    async def run():
        opener, seen = fake({"id": "p1"}, [{"id": "a"}], {"id": "m1"})
        client = AsyncClient("k", base_url="http://x", opener=opener)
        assert await client.posts_get({"id": "p1"}) == {"id": "p1"}
        assert [p["id"] async for p in client.pages("posts.list", {"limit": 5})] == ["a"]
        assert await client.upload(b"d", "a.png") == {"id": "m1"}
        assert seen[0].full_url == "http://x/api/v1/posts/p1"

    asyncio.run(run())


class TestWebhook:
    key = b"topsecretkey"
    secret = "whsec_" + base64.b64encode(key).decode()

    def headers(self, body, ts=1_800_000_000):
        mac = hmac.new(self.key, f"msg_1.{ts}.".encode() + body, hashlib.sha256).digest()
        return {"Webhook-Id": "msg_1", "Webhook-Timestamp": str(ts), "Webhook-Signature": "v1,AAAA v1," + base64.b64encode(mac).decode()}

    def test_verify(self):
        body = b'{"type":"post.failed"}'
        assert verify_webhook(self.secret, body, self.headers(body), now=1_800_000_000)["type"] == "post.failed"
        with pytest.raises(WebhookVerificationError):
            verify_webhook(self.secret, body + b" ", self.headers(body), now=1_800_000_000)
        with pytest.raises(WebhookVerificationError):
            verify_webhook(self.secret, body, self.headers(body), now=1_800_001_000)
        with pytest.raises(WebhookVerificationError):
            verify_webhook(self.secret, body, {}, now=1_800_000_000)

    def test_standard_webhooks_vector(self):
        secret, body, ts = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", b'{"test": 2432232314}', 1614265330
        sig = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
        headers = {"webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek", "webhook-timestamp": str(ts), "webhook-signature": sig}
        assert verify_webhook(secret, body, headers, now=ts) == {"test": 2432232314}
        assert verify_webhook(secret, body, {**headers, "webhook-signature": "v1,AAAA " + sig}, now=ts)
        with pytest.raises(WebhookVerificationError):
            verify_webhook(secret, b'{"test": 2432232315}', headers, now=ts)
        with pytest.raises(WebhookVerificationError):
            verify_webhook(secret, body, headers, now=ts + 301)
        with pytest.raises(WebhookVerificationError):
            verify_webhook(secret, body, {k: v for k, v in headers.items() if k != "webhook-id"}, now=ts)


def test_match_channels():
    chs = [
        {"id": "c1", "name": "Crossly", "provider": "instagram", "handle": "crosslycommerce"},
        {"id": "c2", "name": "Crossly", "provider": "tiktok", "handle": None},
        {"id": "c3", "name": "Partners", "provider": "discord-broadcast", "broadcast": True},
    ]
    sets = [{"name": "Launch", "channelIds": ["c2"]}]
    assert match_channels("@crosslycommerce", chs, sets) == ["c1"]
    assert match_channels("tiktok", chs, sets) == ["c2"]
    assert match_channels("launch", chs, sets) == ["c2"]
    assert match_channels("all", chs, sets) == ["c1", "c2"]
    assert match_channels("all+broadcast", chs, sets) == ["c1", "c2", "c3"]
    assert match_channels("partners", chs, sets) == ["c3"]
    with pytest.raises(ValueError, match="matches 2"):
        match_channels("crossly", chs, sets)
    with pytest.raises(ValueError, match="No channel"):
        match_channels("x", chs, sets)


def test_resolve_channels():
    chs = [{"id": "c1", "name": "A", "provider": "x", "handle": "a"}]
    opener, seen = fake(chs, [{"id": "s", "name": "S", "channelIds": ["c1"]}])
    client = Client("k", opener=opener)
    assert client.resolve_channels(["x", "s", "@a"]) == ["c1"]
    assert "status=active" in seen[0].full_url
