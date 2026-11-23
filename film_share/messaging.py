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
                or (target.channel == GroupChannel.QQ_CHANNEL and not target.subchannel.strip())
                or (target.channel != GroupChannel.QQ_CHANNEL and target.subchannel)):
            raise ValueError("请填写有效目标，QQ 频道需要指定子频道")
        key = (target.channel, target.identifier, target.subchannel)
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
