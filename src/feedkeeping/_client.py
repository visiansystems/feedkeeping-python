import asyncio
import json
import mimetypes
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, Dict, List, Optional, Sequence, Tuple, Union, cast

import httpx

from ._errors import FeedkeepingError
from ._options import NetworkOptions, Platform
from ._types import CancelledPost, CreatePostResult, FileInput, Post, Profile
from ._version import __version__

DEFAULT_BASE_URL = "https://feedkeeping.com/api"
DEFAULT_TIMEOUT = 600.0
_IN_FLIGHT = ("queued", "publishing")

# Send each file's type, so the API treats a video as a video and not as a generic file.
_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/x-m4v", ".mov": "video/quicktime", ".webm": "video/webm",
    ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
    ".heic": "image/heic", ".avif": "image/avif", ".pdf": "application/pdf",
}

_Multipart = List[Tuple[str, Tuple[str, Union[bytes, IO[bytes]], str]]]


def mime_type(name: str) -> str:
    """MIME type from a file name's extension."""
    ext = os.path.splitext(name)[1].lower()
    return _TYPES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"


def _iso(value: Union[str, datetime]) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:  # naive datetimes are taken as UTC
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return value


class _Request:
    """Everything needed to send one request, built the same way for the sync and async clients."""

    def __init__(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None, json: Any = None,
                 data: Optional[List[Tuple[str, str]]] = None, files: Optional[_Multipart] = None,
                 opened: Optional[List[IO[bytes]]] = None) -> None:
        self.method = method
        self.path = path
        self.params = {k: v for k, v in (params or {}).items() if v is not None}
        self.json = json
        self.data = data
        self.files = files
        self.opened = opened or []

    def close(self) -> None:
        for h in self.opened:
            h.close()


def _create_request(post: Dict[str, Any], files: Optional[Sequence[FileInput]], wait: bool) -> _Request:
    body = {k: (_iso(v) if k == "scheduled_at" else v) for k, v in post.items() if v is not None}
    params = None if wait else {"async": "1"}
    if not files:
        return _Request("POST", "/v1/posts", params=params, json=body)
    data: List[Tuple[str, str]] = []
    for k, v in body.items():
        if k == "platforms":
            data += [("platforms[]", str(p)) for p in v]
        elif k == "options":
            data.append(("options", json.dumps(v)))
        elif isinstance(v, bool):
            data.append((k, "true" if v else "false"))
        else:
            data.append((k, str(v)))
    opened: List[IO[bytes]] = []
    parts: _Multipart = []
    try:
        for f in files:
            parts.append(("media[]", _file_part(f, opened)))
    except Exception:
        for h in opened:
            h.close()
        raise
    return _Request("POST", "/v1/posts", params=params, data=data, files=parts, opened=opened)


def _file_part(f: FileInput, opened: List[IO[bytes]]) -> Tuple[str, Union[bytes, IO[bytes]], str]:
    if isinstance(f, (str, os.PathLike)):
        path = Path(f)
        handle = open(path, "rb")  # noqa: SIM115 - closed after the request
        opened.append(handle)
        return (path.name, handle, mime_type(path.name))
    if isinstance(f, tuple):
        if len(f) == 2:
            name, content = f
            return (name, content, mime_type(name))
        if len(f) == 3:
            name, content, ctype = f
            return (name, content, ctype or mime_type(name))
    elif hasattr(f, "read"):
        name = os.path.basename(str(getattr(f, "name", "") or "file"))
        return (name, f, mime_type(name))
    raise TypeError("Each file must be a path, a binary file object, or a (name, content[, content_type]) tuple.")


def _raise_for(res: httpx.Response) -> Any:
    try:
        body: Any = res.json() if res.content else None
    except ValueError:
        body = None
    if res.is_success:
        if body is None:
            raise FeedkeepingError(res.status_code, "invalid_response", "The API answered with something that is not JSON.", res.text)
        return body
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        raise FeedkeepingError(res.status_code, str(err.get("code", "http_error")), str(err.get("message", "")), body)
    raise FeedkeepingError(res.status_code, "http_error", res.reason_phrase or f"HTTP {res.status_code}", body if body is not None else res.text)


def _transport_error(e: httpx.HTTPError, base_url: str) -> FeedkeepingError:
    if isinstance(e, httpx.TimeoutException):
        return FeedkeepingError(0, "timeout", f"No answer from {base_url} in time: {e}")
    return FeedkeepingError(0, "connection_error", f"Could not reach {base_url}: {e}")


def _settings(api_key: Optional[str], base_url: Optional[str]) -> Tuple[str, str]:
    key = api_key or os.environ.get("FEEDKEEPING_KEY")
    if not key:
        raise FeedkeepingError(0, "missing_api_key",
                               "No API key. Pass api_key= or set FEEDKEEPING_KEY (create one in the dashboard under Agents and API).")
    url = (base_url or os.environ.get("FEEDKEEPING_API_URL") or DEFAULT_BASE_URL).rstrip("/")
    return key, url


def _headers(key: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": f"feedkeeping-python/{__version__}"}


def _post_body(platforms: Sequence[Platform], caption: Optional[str], title: Optional[str], profile: Optional[str],
               scheduled_at: Optional[Union[str, datetime]], options: Optional[NetworkOptions], draft: Optional[bool],
               require_approval: Optional[bool]) -> Dict[str, Any]:
    return {"platforms": list(platforms), "caption": caption, "title": title, "profile": profile, "scheduled_at": scheduled_at,
            "options": options, "draft": draft, "require_approval": require_approval}


# ---------------------------------------------------------------------------------------------- sync


class Feedkeeping:
    """Feedkeeping API client.

    >>> fk = Feedkeeping()  # reads FEEDKEEPING_KEY
    >>> post = fk.posts.create(platforms=["linkedin", "x"], caption="Hello")
    """

    def __init__(self, api_key: Optional[str] = None, *, base_url: Optional[str] = None,
                 timeout: Optional[float] = DEFAULT_TIMEOUT, http_client: Optional[httpx.Client] = None) -> None:
        """
        :param api_key: ``fk_live_...``. Default: the ``FEEDKEEPING_KEY`` environment variable.
        :param base_url: Default: ``FEEDKEEPING_API_URL`` from the environment, else ``https://feedkeeping.com/api``.
        :param timeout: Seconds per request. Default 600 (enough for large uploads). ``None`` turns it off.
        :param http_client: Your own ``httpx.Client`` (proxies, transports). It is not closed by :meth:`close`.
        """
        self._key, self.base_url = _settings(api_key, base_url)
        self._own_client = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)
        self.posts = Posts(self)
        self.profiles = Profiles(self)

    def request(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None, json: Any = None) -> Any:
        """Low-level request. Returns the parsed JSON body; raises :class:`FeedkeepingError` for any non-2xx answer."""
        return self._send(_Request(method, path, params=params, json=json))

    def _send(self, req: _Request) -> Any:
        try:
            res = self._http.request(req.method, self.base_url + req.path, params=req.params or None, json=req.json,
                                     data=_form_fields(req.data), files=req.files, headers=_headers(self._key))
        except httpx.HTTPError as e:
            raise _transport_error(e, self.base_url) from e
        finally:
            req.close()
        return _raise_for(res)

    def close(self) -> None:
        if self._own_client:
            self._http.close()

    def __enter__(self) -> "Feedkeeping":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _form_fields(data: Optional[List[Tuple[str, str]]]) -> Any:
    # httpx accepts a dict of lists for repeated form fields.
    if data is None:
        return None
    out: Dict[str, List[str]] = {}
    for k, v in data:
        out.setdefault(k, []).append(v)
    return out


class Posts:
    def __init__(self, client: Feedkeeping) -> None:
        self._client = client

    def create(self, *, platforms: Sequence[Platform], caption: Optional[str] = None, title: Optional[str] = None,
               profile: Optional[str] = None, scheduled_at: Optional[Union[str, datetime]] = None,
               options: Optional[NetworkOptions] = None, draft: Optional[bool] = None, require_approval: Optional[bool] = None,
               files: Optional[Sequence[FileInput]] = None, wait: bool = True) -> CreatePostResult:
        """Publish now, or schedule with ``scheduled_at``.

        Sends JSON for text posts and multipart/form-data when ``files`` are given. Returns a :class:`Post`, or a
        :class:`HeldPost` (HTTP 202) when it was saved as a draft or waits for approval; check with :func:`is_held_post`.
        ``wait=False`` returns as soon as the post is accepted (``?async=1``); then call :meth:`wait_for`.
        """
        req = _create_request(_post_body(platforms, caption, title, profile, scheduled_at, options, draft, require_approval), files, wait)
        return cast(CreatePostResult, self._client._send(req))

    def get(self, post_id: str) -> Post:
        """One post and each network's result."""
        return cast(Post, self._client.request("GET", f"/v1/posts/{_quote(post_id)}"))

    def list(self, *, status: Optional[str] = None, limit: Optional[int] = None) -> List[Post]:
        """Recent posts, newest first."""
        return cast(List[Post], self._client.request("GET", "/v1/posts", params={"status": status, "limit": limit})["data"])

    def cancel(self, post_id: str) -> CancelledPost:
        """Cancel a scheduled post. Raises a 409 :class:`FeedkeepingError` (``not_cancellable``) if it isn't scheduled."""
        return cast(CancelledPost, self._client.request("DELETE", f"/v1/posts/{_quote(post_id)}"))

    def wait_for(self, post_id: str, *, interval: float = 3.0, timeout: float = 600.0) -> Post:
        """Poll until the post is no longer ``queued`` or ``publishing``. A scheduled post returns at once."""
        end = time.monotonic() + timeout
        while True:
            post = self.get(post_id)
            if post["status"] not in _IN_FLIGHT:
                return post
            if time.monotonic() + interval > end:
                raise FeedkeepingError(0, "wait_timeout", f"Post {post_id} is still {post['status']} after {timeout:g}s.", post)
            time.sleep(interval)


class Profiles:
    def __init__(self, client: Feedkeeping) -> None:
        self._client = client

    def list(self) -> List[Profile]:
        """Your brands and their connected accounts."""
        return cast(List[Profile], self._client.request("GET", "/v1/profiles")["data"])

    def create(self, *, slug: str, name: Optional[str] = None) -> Profile:
        """Create a brand. Connect its accounts afterwards in the dashboard."""
        body = {"slug": slug} if name is None else {"slug": slug, "name": name}
        return cast(Profile, self._client.request("POST", "/v1/profiles", json=body))


# --------------------------------------------------------------------------------------------- async


class AsyncFeedkeeping:
    """Async Feedkeeping API client, the same API as :class:`Feedkeeping` with ``await``.

    >>> async with AsyncFeedkeeping() as fk:
    ...     post = await fk.posts.create(platforms=["x"], caption="Hello")
    """

    def __init__(self, api_key: Optional[str] = None, *, base_url: Optional[str] = None,
                 timeout: Optional[float] = DEFAULT_TIMEOUT, http_client: Optional[httpx.AsyncClient] = None) -> None:
        self._key, self.base_url = _settings(api_key, base_url)
        self._own_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout)
        self.posts = AsyncPosts(self)
        self.profiles = AsyncProfiles(self)

    async def request(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None, json: Any = None) -> Any:
        """Low-level request. Returns the parsed JSON body; raises :class:`FeedkeepingError` for any non-2xx answer."""
        return await self._send(_Request(method, path, params=params, json=json))

    async def _send(self, req: _Request) -> Any:
        try:
            res = await self._http.request(req.method, self.base_url + req.path, params=req.params or None, json=req.json,
                                           data=_form_fields(req.data), files=req.files, headers=_headers(self._key))
        except httpx.HTTPError as e:
            raise _transport_error(e, self.base_url) from e
        finally:
            req.close()
        return _raise_for(res)

    async def aclose(self) -> None:
        if self._own_client:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncFeedkeeping":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()


class AsyncPosts:
    def __init__(self, client: AsyncFeedkeeping) -> None:
        self._client = client

    async def create(self, *, platforms: Sequence[Platform], caption: Optional[str] = None, title: Optional[str] = None,
                     profile: Optional[str] = None, scheduled_at: Optional[Union[str, datetime]] = None,
                     options: Optional[NetworkOptions] = None, draft: Optional[bool] = None,
                     require_approval: Optional[bool] = None, files: Optional[Sequence[FileInput]] = None,
                     wait: bool = True) -> CreatePostResult:
        """See :meth:`Posts.create`."""
        req = _create_request(_post_body(platforms, caption, title, profile, scheduled_at, options, draft, require_approval), files, wait)
        return cast(CreatePostResult, await self._client._send(req))

    async def get(self, post_id: str) -> Post:
        return cast(Post, await self._client.request("GET", f"/v1/posts/{_quote(post_id)}"))

    async def list(self, *, status: Optional[str] = None, limit: Optional[int] = None) -> List[Post]:
        return cast(List[Post], (await self._client.request("GET", "/v1/posts", params={"status": status, "limit": limit}))["data"])

    async def cancel(self, post_id: str) -> CancelledPost:
        return cast(CancelledPost, await self._client.request("DELETE", f"/v1/posts/{_quote(post_id)}"))

    async def wait_for(self, post_id: str, *, interval: float = 3.0, timeout: float = 600.0) -> Post:
        end = time.monotonic() + timeout
        while True:
            post = await self.get(post_id)
            if post["status"] not in _IN_FLIGHT:
                return post
            if time.monotonic() + interval > end:
                raise FeedkeepingError(0, "wait_timeout", f"Post {post_id} is still {post['status']} after {timeout:g}s.", post)
            await asyncio.sleep(interval)


class AsyncProfiles:
    def __init__(self, client: AsyncFeedkeeping) -> None:
        self._client = client

    async def list(self) -> List[Profile]:
        return cast(List[Profile], (await self._client.request("GET", "/v1/profiles"))["data"])

    async def create(self, *, slug: str, name: Optional[str] = None) -> Profile:
        body = {"slug": slug} if name is None else {"slug": slug, "name": name}
        return cast(Profile, await self._client.request("POST", "/v1/profiles", json=body))


def _quote(post_id: str) -> str:
    from urllib.parse import quote

    return quote(post_id, safe="")
