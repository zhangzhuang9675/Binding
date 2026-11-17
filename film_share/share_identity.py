"""Conservative identity for cloud share links.

The path identifies a share only together with its access parameters. Query
parameters used for tracking are ignored, while every other parameter is kept
so that two links with different extraction codes cannot be silently merged.
Callers that probe or replace a source can also retain the selected folder
fragment; registration matching intentionally uses the fragment-free form.
"""

from urllib.parse import parse_qsl, urlsplit


_HOSTS = {
    "pan.baidu.com", "pan.quark.cn", "115.com", "www.115.com",
    "123pan.com", "www.123pan.com", "cloud.189.cn",
}
_TRACKING_KEYS = {"from", "ref", "source"}


def share_identity(value, *, include_fragment=False):
    """Return a stable, access-aware identity for a supported share URL."""
    if not isinstance(value, str):
        return ""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or host not in _HOSTS
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            return ""
        parts = parsed.path.rstrip("/").split("/")
        if len(parts) != 3 or parts[1] != "s" or not parts[2]:
            return ""
        query = tuple(sorted(
            (key.casefold(), value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_")
            and key.casefold() not in _TRACKING_KEYS
        ))
        identity = (host, f"/s/{parts[2]}", query)
        if include_fragment:
            return (*identity, parsed.fragment.strip('/'))
        return identity
    except (TypeError, ValueError):
        return ""
