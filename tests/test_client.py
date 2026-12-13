import io
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

import feedkeeping
from feedkeeping import AsyncFeedkeeping, Feedkeeping, FeedkeepingError, is_held_post

BASE = "https://api.test/api"
POST = {
    "id": "post_1", "status": "published", "profile": "default", "title": None, "caption": "Hello", "platforms": ["discord"],
    "media": [], "scheduled_at": None, "created_at": "2026-01-01T00:00:00.000Z", "published_at": "2026-01-01T00:00:01.000Z",
    "results": {"discord": {"ok": True, "status": "published", "url": "https://discord.com/x", "error": None}},
}
HELD = {"approval_id": "apr_1", "status": "pending_approval", "message": "Waiting for approval before it goes out."}


@pytest.fixture
def fk():
    with Feedkeeping("fk_live_test", base_url=BASE + "/") as client:
        yield client


@pytest.fixture
def api():
    with respx.mock(base_url=BASE, assert_all_called=False) as mock:
        yield mock


def multipart_parts(request: httpx.Request):
    """[(name, filename, content_type, body)] from a multipart request."""
    ctype = request.headers["content-type"]
    boundary = ctype.split("boundary=")[1].encode()
    parts = []
    for chunk in request.content.split(b"--" + boundary)[1:-1]:
        head, _, body = chunk.strip(b"\r\n").partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        disp = headers["Content-Disposition"]
        name = disp.split('name="')[1].split('"')[0]
        filename = disp.split('filename="')[1].split('"')[0] if "filename=" in disp else None
        parts.append((name, filename, headers.get("Content-Type"), body))
    return parts


# ------------------------------------------------------------------------------------------ settings


def test_reads_key_and_url_from_env(monkeypatch, api):
    monkeypatch.setenv("FEEDKEEPING_KEY", "fk_live_env")
    monkeypatch.setenv("FEEDKEEPING_API_URL", BASE)
    route = api.get("/v1/profiles").respond(json={"data": []})
    with Feedkeeping() as fk:
        assert fk.base_url == BASE
        assert fk.profiles.list() == []
    req = route.calls.last.request
    assert req.headers["authorization"] == "Bearer fk_live_env"
    assert req.headers["user-agent"] == f"feedkeeping-python/{feedkeeping.__version__}"


def test_defaults_to_production(monkeypatch):
    monkeypatch.delenv("FEEDKEEPING_API_URL", raising=False)
    assert Feedkeeping("k").base_url == "https://feedkeeping.com/api"


def test_missing_key(monkeypatch):
    monkeypatch.delenv("FEEDKEEPING_KEY", raising=False)
    with pytest.raises(FeedkeepingError) as e:
        Feedkeeping()
    assert e.value.code == "missing_api_key"


def test_version_and_platforms():
    import re

    pyproject = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    assert 'path = "src/feedkeeping/_version.py"' in pyproject
    assert re.fullmatch(r"\d+\.\d+\.\d+", feedkeeping.__version__)
    assert "google-business" in feedkeeping.PLATFORMS and len(feedkeeping.PLATFORMS) == 17
    assert (Path(feedkeeping.__file__).parent / "py.typed").exists()


# -------------------------------------------------------------------------------------- posts.create


def test_create_text_post_sends_json(fk, api):
    route = api.post("/v1/posts").respond(201, json=POST)
    post = fk.posts.create(platforms=["discord", "linkedin"], caption="Hello", options={"linkedin": {"first_comment": "Docs"}},
                           scheduled_at=datetime(2030, 1, 15, 9, 0, tzinfo=timezone.utc))
    assert post == POST
    req = route.calls.last.request
    assert req.url.query == b""
    assert req.headers["content-type"] == "application/json"
    assert json.loads(req.content) == {"platforms": ["discord", "linkedin"], "caption": "Hello",
                                       "options": {"linkedin": {"first_comment": "Docs"}}, "scheduled_at": "2030-01-15T09:00:00+00:00"}


def test_naive_datetime_is_utc(fk, api):
    route = api.post("/v1/posts").respond(201, json=POST)
    fk.posts.create(platforms=["x"], caption="hi", scheduled_at=datetime(2030, 1, 15, 9, 0))
    assert json.loads(route.calls.last.request.content)["scheduled_at"] == "2030-01-15T09:00:00+00:00"


def test_create_wait_false_adds_async(fk, api):
    route = api.post("/v1/posts", params={"async": "1"}).respond(201, json={**POST, "status": "queued"})
    assert fk.posts.create(platforms=["x"], caption="hi", wait=False)["status"] == "queued"
    assert route.called


def test_create_with_files_sends_multipart_with_mime_types(fk, api, tmp_path):
    video = tmp_path / "Clip.MP4"
    video.write_bytes(b"fake video")
    image = tmp_path / "cover.png"
    image.write_bytes(b"png")
    route = api.post("/v1/posts").respond(201, json=POST)
    with open(image, "rb") as handle:
        fk.posts.create(
            platforms=["tiktok", "youtube"], caption="New episode", title="Ep 1", draft=False, require_approval=True,
            options={"youtube": {"privacy_status": "unlisted", "tags": ["a", "b"]}},
            files=[str(video), handle, ("deck.pdf", b"%PDF"), ("raw.bin", io.BytesIO(b"\x01\x02"), "image/webp"), Path(video)],
        )
    parts = multipart_parts(route.calls.last.request)
    fields = [(n, b.decode()) for n, f, _, b in parts if f is None]
    assert fields == [
        ("platforms[]", "tiktok"), ("platforms[]", "youtube"), ("caption", "New episode"), ("title", "Ep 1"),
        ("options", json.dumps({"youtube": {"privacy_status": "unlisted", "tags": ["a", "b"]}})),
        ("draft", "false"), ("require_approval", "true"),
    ]
    media = [(n, f, t) for n, f, t, _ in parts if f is not None]
    assert media == [
        ("media[]", "Clip.MP4", "video/mp4"), ("media[]", "cover.png", "image/png"), ("media[]", "deck.pdf", "application/pdf"),
        ("media[]", "raw.bin", "image/webp"), ("media[]", "Clip.MP4", "video/mp4"),
    ]
    assert parts[7][3] == b"fake video"


def test_create_closes_opened_files(fk, api, tmp_path, monkeypatch):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    opened = []
    real_open = open

    def spy(*a, **kw):
        h = real_open(*a, **kw)
        opened.append(h)
        return h

    monkeypatch.setattr("builtins.open", spy)
    api.post("/v1/posts").respond(400, json={"error": {"code": "empty_post", "message": "nope"}})
    with pytest.raises(FeedkeepingError):
        fk.posts.create(platforms=["x"], files=[video])
    assert opened and all(h.closed for h in opened)


def test_bad_file_input(fk):
    with pytest.raises(TypeError):
        fk.posts.create(platforms=["x"], files=[123])  # type: ignore[list-item]


def test_held_post(fk, api):
    api.post("/v1/posts").respond(202, json=HELD)
    res = fk.posts.create(platforms=["x"], caption="hi", require_approval=True)
    assert is_held_post(res) and res["approval_id"] == "apr_1"
    assert not is_held_post(POST)  # type: ignore[arg-type]


@pytest.mark.parametrize("status,code", [(400, "unknown_platform"), (401, "unauthorized"), (402, "plan_limit"),
                                         (403, "blocked"), (404, "profile_not_found"), (413, "file_too_large")])
def test_errors(fk, api, status, code):
    body = {"error": {"code": code, "message": f"message {status}"}}
    api.post("/v1/posts").respond(status, json=body)
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.create(platforms=["x"], caption="hi")
    assert (e.value.status, e.value.code, e.value.message, e.value.body) == (status, code, f"message {status}", body)
    assert str(e.value) == f"{status} {code}: message {status}"


# ------------------------------------------------------------------------------------- other calls


def test_get_quotes_id(fk, api):
    route = api.get("/v1/posts/post%2F1").respond(json=POST)
    assert fk.posts.get("post/1") == POST
    assert route.called


def test_list(fk, api):
    route = api.get("/v1/posts").respond(json={"data": [POST]})
    assert fk.posts.list(status="scheduled", limit=5) == [POST]
    assert dict(route.calls.last.request.url.params) == {"status": "scheduled", "limit": "5"}
    fk.posts.list()
    assert route.calls.last.request.url.query == b""


def test_cancel_and_409(fk, api):
    api.delete("/v1/posts/post_1").mock(side_effect=[
        httpx.Response(200, json={"id": "post_1", "status": "cancelled"}),
        httpx.Response(409, json={"error": {"code": "not_cancellable", "message": "Only scheduled posts can be cancelled."}}),
    ])
    assert fk.posts.cancel("post_1") == {"id": "post_1", "status": "cancelled"}
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.cancel("post_1")
    assert (e.value.status, e.value.code) == (409, "not_cancellable")


def test_profiles(fk, api):
    profile = {"slug": "acme", "name": "Acme", "accounts": [{"platform": "discord", "handle": "#news", "sandbox": False}]}
    api.get("/v1/profiles").respond(json={"data": [profile]})
    create = api.post("/v1/profiles").respond(201, json={"slug": "new", "name": "New", "accounts": []})
    assert fk.profiles.list() == [profile]
    assert fk.profiles.create(slug="new", name="New")["slug"] == "new"
    assert json.loads(create.calls.last.request.content) == {"slug": "new", "name": "New"}
    fk.profiles.create(slug="bare")
    assert json.loads(create.calls.last.request.content) == {"slug": "bare"}


def test_wait_for_polls(fk, api):
    route = api.get("/v1/posts/post_1").mock(side_effect=[
        httpx.Response(200, json={**POST, "status": "queued"}),
        httpx.Response(200, json={**POST, "status": "publishing"}),
        httpx.Response(200, json=POST),
    ])
    assert fk.posts.wait_for("post_1", interval=0.001)["status"] == "published"
    assert route.call_count == 3


def test_wait_for_timeout(fk, api):
    api.get("/v1/posts/post_1").respond(json={**POST, "status": "publishing"})
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.wait_for("post_1", interval=0.005, timeout=0.02)
    assert (e.value.status, e.value.code) == (0, "wait_timeout")


# -------------------------------------------------------------------------------------- transport


def test_connection_error(fk, api):
    api.get("/v1/posts/p").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.get("p")
    assert (e.value.status, e.value.code) == (0, "connection_error")


def test_timeout(fk, api):
    api.get("/v1/posts/p").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.get("p")
    assert (e.value.status, e.value.code) == (0, "timeout")


def test_non_json_error(fk, api):
    api.get("/v1/posts/p").respond(502, text="<html>Bad gateway</html>")
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.get("p")
    assert (e.value.status, e.value.code, e.value.body) == (502, "http_error", "<html>Bad gateway</html>")


def test_custom_http_client_is_not_closed(api):
    api.get("/v1/profiles").respond(json={"data": []})
    http = httpx.Client()
    with Feedkeeping("k", base_url=BASE, http_client=http) as fk:
        fk.profiles.list()
    assert not http.is_closed
    http.close()


# ------------------------------------------------------------------------------------------- async


async def test_async_client(api, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"v")
    create = api.post("/v1/posts").mock(side_effect=[httpx.Response(201, json={**POST, "status": "queued"}), httpx.Response(202, json=HELD)])
    api.get("/v1/posts/post_1").mock(side_effect=[httpx.Response(200, json={**POST, "status": "publishing"}), httpx.Response(200, json=POST)])
    api.get("/v1/posts").respond(json={"data": [POST]})
    api.delete("/v1/posts/post_1").respond(409, json={"error": {"code": "not_cancellable", "message": "no"}})
    api.get("/v1/profiles").respond(json={"data": []})
    api.post("/v1/profiles").respond(201, json={"slug": "s", "name": "s", "accounts": []})

    async with AsyncFeedkeeping("k", base_url=BASE) as fk:
        queued = await fk.posts.create(platforms=["discord"], caption="hi", files=[video], wait=False)
        assert queued["status"] == "queued"
        req = create.calls.last.request
        assert req.url.params["async"] == "1"
        assert ("media[]", "clip.mp4", "video/mp4") in [(n, f, t) for n, f, t, _ in multipart_parts(req)]
        assert (await fk.posts.wait_for("post_1", interval=0.001))["status"] == "published"
        assert is_held_post(await fk.posts.create(platforms=["x"], caption="hi", draft=True))
        assert await fk.posts.list(limit=1) == [POST]
        with pytest.raises(FeedkeepingError) as e:
            await fk.posts.cancel("post_1")
        assert e.value.status == 409
        assert await fk.profiles.list() == []
        assert (await fk.profiles.create(slug="s"))["slug"] == "s"
