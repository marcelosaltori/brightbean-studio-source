"""Account tags (``user_tags``) shared by the two Instagram providers.

Meta accepts them on images, videos and, since July 2025, Stories. The three
differ only in the position: a feed image needs ``x``/``y``, a video refuses
them, and a Story takes either. On a Story this is also the only tappable
mention the API can make: an "@name" in its caption is plain text.

https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# Instagram's own limit for one photo or video.
MAX_MENTIONS = 20

# Up to 30 letters, digits, periods and underscores, with no leading, trailing
# or doubled period. Meta refuses the whole container for a name it cannot
# resolve, so a typo is better caught when the post is created.
_USERNAME_RE = re.compile(r"(?!\.)(?!.*\.\.)[A-Za-z0-9._]{1,30}(?<!\.)")


def clean_mentions(mentions: list[dict]) -> list[dict]:
    """Validated ``user_tags`` entries; raises ``ValueError`` on a bad one."""
    tags: list[dict] = []
    seen: set[str] = set()
    for mention in mentions:
        username = str(mention.get("username") or "").strip().lstrip("@")
        if not _USERNAME_RE.fullmatch(username):
            raise ValueError(f"Not a valid Instagram username: {username!r}.")
        if username.lower() in seen:
            raise ValueError(f"@{username} is mentioned more than once.")
        seen.add(username.lower())
        tag: dict = {"username": username}
        x, y = mention.get("x"), mention.get("y")
        if (x is None) != (y is None):
            raise ValueError(f"@{username} needs both x and y, or neither.")
        if x is not None and y is not None:
            if not (0 <= x <= 1 and 0 <= y <= 1):
                raise ValueError(f"@{username} needs x and y between 0 and 1.")
            tag.update(x=x, y=y)
        tags.append(tag)
    if len(tags) > MAX_MENTIONS:
        raise ValueError(f"Instagram allows up to {MAX_MENTIONS} tagged accounts.")
    return tags


def _placed(tags: list[dict]) -> list[dict]:
    """``tags``, with the ones that have no position spread along the lower part."""
    return [{"x": round((i + 1) / (len(tags) + 1), 3), "y": 0.8, **tag} for i, tag in enumerate(tags)]


def group_mentions(username: str, group: Sequence[str]) -> list[dict]:
    """Every other account of ``group``, or nobody when ``username`` is not in it."""
    own = username.strip().lstrip("@").lower()
    if own not in {member.lower() for member in group}:
        return []
    return _placed([{"username": member} for member in group if member.lower() != own])


def story_mention_fields(extra: dict) -> dict:
    """The Story container's ``user_tags``, or nothing when it mentions nobody."""
    tags = extra.get("user_tags")
    return {"user_tags": tags} if tags else {}


def feed_mention_fields(extra: dict, *, is_video: bool) -> dict:
    """``user_tags`` for a feed image, a Reel or one carousel slide."""
    tags = extra.get("user_tags")
    if not tags:
        return {}
    return {"user_tags": [{"username": tag["username"]} for tag in tags] if is_video else _placed(tags)}
