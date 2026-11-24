from dataclasses import dataclass
from enum import StrEnum


class GroupChannel(StrEnum):
    QQ = "qq"
    QQ_CHANNEL = "qq_channel"
    XIAOHONGSHU = "xiaohongshu"


@dataclass(frozen=True)
class GroupTarget:
    channel: GroupChannel
    identifier: str = ""
    subchannel: str = ""
    # XHS does not expose a stable user-facing identifier.  Keep this
    # optional field at the end so existing positional callers that pass an
    # identifier and subchannel remain compatible while new callers can use
    # the visible group name for target de-duplication.
    name: str = ""


@dataclass(frozen=True)
class GroupMessage:
    title: str
    text: str
    share_urls: tuple[str, ...]
    poster_path: str | None = None


def validate_targets(targets: tuple[GroupTarget, ...]) -> tuple[GroupTarget, ...]:
    if not targets:
        raise ValueError("至少配置一个 QQ 群、QQ 频道或小红书群")
    seen = set()
    for target in targets:
        if (not isinstance(target, GroupTarget) or target.channel not in tuple(GroupChannel)
                or not isinstance(target.identifier, str)
                or (target.channel != GroupChannel.XIAOHONGSHU and not target.identifier.strip())
                or not isinstance(target.subchannel, str)
                or not isinstance(target.name, str)
                or (target.channel == GroupChannel.QQ_CHANNEL and not target.subchannel.strip())
                or (target.channel != GroupChannel.QQ_CHANNEL and target.subchannel)):
            raise ValueError("请填写有效目标，QQ 频道需要指定子频道")
        # Older callers used identifier for XHS.  Treat that value as the
        # fallback name, while allowing new name-only targets to coexist by
        # their actual visible group names.
        if target.channel == GroupChannel.XIAOHONGSHU:
            target_key = target.name.strip() or target.identifier.strip()
        else:
            target_key = target.identifier.strip()
        key = (target.channel, target_key, target.subchannel)
        if key in seen:
            raise ValueError("不能重复配置同一个群目标")
        seen.add(key)
    return targets


def build_group_message(title: str, body: str, share_urls: tuple[str, ...], poster_path: str | None = None) -> GroupMessage:
    title = title.strip()
    body = body.strip()
    if not title or not body or not share_urls or any(not url.strip() for url in share_urls):
        raise ValueError("群消息需要标题、正文和至少一个分享地址")
    links = "\n".join(share_urls)
    return GroupMessage(title, f"{title}\n\n{body}\n\n{links}", tuple(share_urls), poster_path)
