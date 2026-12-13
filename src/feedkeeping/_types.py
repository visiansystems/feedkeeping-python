"""Response and request types. Responses are plain dicts typed with TypedDict."""

import os
from typing import IO, Dict, List, Literal, Optional, Tuple, TypedDict, Union

from ._options import Platform

#: Status of a post. New values may be added, so handle unknown ones.
PostStatus = Literal["queued", "scheduled", "publishing", "published", "partial", "failed", "cancelled"]


class NetworkResult(TypedDict):
    """One network's answer."""

    ok: bool
    #: e.g. ``published``, ``failed``, ``pending``.
    status: str
    #: Live link on the network.
    url: Optional[str]
    #: The network's own reason when it failed.
    error: Optional[str]


class PostMedia(TypedDict):
    """A file attached to a post."""

    name: str
    #: MIME type, e.g. ``video/mp4``.
    type: str
    #: Size in bytes.
    size: int


class Post(TypedDict):
    """A post and each network's result."""

    id: str
    #: One of :data:`PostStatus` (new values may be added).
    status: str
    #: Brand slug.
    profile: str
    title: Optional[str]
    caption: str
    platforms: List[Platform]
    media: List[PostMedia]
    #: ISO 8601.
    scheduled_at: Optional[str]
    #: ISO 8601.
    created_at: str
    #: ISO 8601.
    published_at: Optional[str]
    #: One entry per network.
    results: Dict[str, NetworkResult]


class HeldPost(TypedDict):
    """Answer (HTTP 202) when a post is saved as a draft or waits for approval."""

    approval_id: str
    status: Literal["draft", "pending_approval"]
    message: str


#: What ``posts.create`` returns: a :class:`Post`, or a :class:`HeldPost` when it was held.
CreatePostResult = Union[Post, HeldPost]


class CancelledPost(TypedDict):
    """Answer of ``posts.cancel``."""

    id: str
    status: Literal["cancelled"]


class ProfileAccount(TypedDict):
    """A social account connected to a brand."""

    platform: str
    handle: str
    sandbox: bool


class Profile(TypedDict):
    """A brand (profile) and its connected accounts."""

    slug: str
    name: str
    accounts: List[ProfileAccount]


#: A file to upload: a path, an open binary file, or a tuple ``(name, content)`` /
#: ``(name, content, content_type)`` where content is bytes or a binary file object.
FileInput = Union[
    str,
    "os.PathLike[str]",
    IO[bytes],
    Tuple[str, Union[bytes, IO[bytes]]],
    Tuple[str, Union[bytes, IO[bytes]], str],
]


def is_held_post(result: CreatePostResult) -> bool:
    """True when ``posts.create`` held the post as a draft or for approval (HTTP 202) instead of creating it."""
    return isinstance(result, dict) and isinstance(result.get("approval_id"), str)
