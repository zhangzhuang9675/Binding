from dataclasses import dataclass
from enum import StrEnum


class GroupChannel(StrEnum):
    QQ = "qq"
    XIAOHONGSHU = "xiaohongshu"


@dataclass(frozen=True)
class GroupTarget:
    channel: GroupChannel
    identifier: str


@dataclass(frozen=True)
class GroupMessage:
    title: str
    text: str
    share_urls: tuple[str, ...]
    poster_path: str | None = None


def validate_targets(targets: tuple[GroupTarget, ...]) -> tuple[GroupTarget, ...]:
    if not targets:
        raise ValueError("至少配置一个 QQ 群或小红书群")
    seen = set()
    for target in targets:
        if not isinstance(target, GroupTarget) or target.channel not in (GroupChannel.QQ, GroupChannel.XIAOHONGSHU) or not target.identifier.strip():
            raise ValueError("群目标必须是有效的 QQ 群或小红书群")
        key = (target.channel, target.identifier)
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
