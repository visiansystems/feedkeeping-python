"""Live tests against a real Feedkeeping API. They publish real posts, so point them at a test account:

    FEEDKEEPING_KEY=fk_live_... FEEDKEEPING_API_URL=http://localhost:3456/api pytest -m live

Optional: FEEDKEEPING_TEST_PLATFORM (default discord; the brand needs that account connected),
          FEEDKEEPING_TEST_VIDEO (path to a small .mp4; the upload test is skipped without it).
"""

import os
import time
from datetime import datetime, timedelta, timezone

import pytest

from feedkeeping import AsyncFeedkeeping, Feedkeeping, FeedkeepingError, is_held_post

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not (os.environ.get("FEEDKEEPING_KEY") and os.environ.get("FEEDKEEPING_API_URL")),
                       reason="set FEEDKEEPING_KEY and FEEDKEEPING_API_URL"),
]
PLATFORM = os.environ.get("FEEDKEEPING_TEST_PLATFORM", "discord")
VIDEO = os.environ.get("FEEDKEEPING_TEST_VIDEO")
STAMP = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def fk():
    with Feedkeeping() as client:
        yield client


def test_text_post(fk):
    post = fk.posts.create(platforms=[PLATFORM], caption=f"SDK live test (python) {STAMP}")
    assert not is_held_post(post)
    assert post["status"] == "published"
    assert post["results"][PLATFORM]["ok"] is True
    assert fk.posts.get(post["id"])["id"] == post["id"]


@pytest.mark.skipif(not VIDEO, reason="set FEEDKEEPING_TEST_VIDEO")
def test_video_upload_keeps_mime_type(fk):
    queued = fk.posts.create(platforms=[PLATFORM], caption=f"SDK live video (python) {STAMP}", files=[VIDEO], wait=False)
    assert [m["type"] for m in queued["media"]] == ["video/mp4"]
    done = fk.posts.wait_for(queued["id"], interval=0.5, timeout=60)
    assert done["status"] == "published"
    assert done["media"][0]["type"] == "video/mp4"


def test_schedule_list_cancel_twice(fk):
    at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=7)
    post = fk.posts.create(platforms=[PLATFORM], caption=f"SDK live scheduled (python) {STAMP}", scheduled_at=at)
    assert post["status"] == "scheduled"
    assert post["scheduled_at"] == at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert post["id"] in [p["id"] for p in fk.posts.list(status="scheduled", limit=200)]
    assert fk.posts.cancel(post["id"]) == {"id": post["id"], "status": "cancelled"}
    assert fk.posts.get(post["id"])["status"] == "cancelled"
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.cancel(post["id"])
    assert (e.value.status, e.value.code) == (409, "not_cancellable")


def test_require_approval_is_held(fk):
    res = fk.posts.create(platforms=[PLATFORM], caption=f"SDK live approval (python) {STAMP}", require_approval=True)
    assert is_held_post(res)
    assert res["status"] == "pending_approval"


def test_unknown_platform(fk):
    with pytest.raises(FeedkeepingError) as e:
        fk.posts.create(platforms=["myspace"], caption="nope")  # type: ignore[list-item]
    assert (e.value.status, e.value.code) == (400, "unknown_platform")


def test_bad_key():
    with Feedkeeping("fk_live_not_a_real_key") as bad, pytest.raises(FeedkeepingError) as e:
        bad.profiles.list()
    assert (e.value.status, e.value.code) == (401, "unauthorized")


def test_profiles(fk):
    slug = f"sdk-py-{int(time.time() * 1000):x}"
    assert fk.profiles.create(slug=slug, name="SDK python test") == {"slug": slug, "name": "SDK python test", "accounts": []}
    assert {"default", slug} <= {p["slug"] for p in fk.profiles.list()}
    with pytest.raises(FeedkeepingError) as e:
        fk.profiles.create(slug=slug)
    assert (e.value.status, e.value.code) == (409, "exists")


async def test_async_client_end_to_end():
    async with AsyncFeedkeeping() as fk:
        post = await fk.posts.create(platforms=[PLATFORM], caption=f"SDK live async (python) {STAMP}", wait=False)
        done = await fk.posts.wait_for(post["id"], interval=0.5, timeout=60)
        assert done["status"] == "published"
        if VIDEO:
            vid = await fk.posts.create(platforms=[PLATFORM], caption=f"SDK live async video (python) {STAMP}", files=[VIDEO])
            assert vid["status"] == "published" and vid["media"][0]["type"] == "video/mp4"
        sched = await fk.posts.create(platforms=[PLATFORM], caption="async scheduled",
                                      scheduled_at=datetime.now(timezone.utc) + timedelta(days=3))
        await fk.posts.cancel(sched["id"])
        with pytest.raises(FeedkeepingError) as e:
            await fk.posts.cancel(sched["id"])
        assert e.value.status == 409
        held = await fk.posts.create(platforms=[PLATFORM], caption="async draft", draft=True)
        assert is_held_post(held) and held["status"] == "draft"
        assert any(p["slug"] == "default" for p in await fk.profiles.list())
