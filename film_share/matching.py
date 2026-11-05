import re
import unicodedata
from difflib import SequenceMatcher

from .models import Folder, Match, Work


_DELIVERY_NOTE = re.compile(r"[（(]\s*先转存[再在]看[，,、\s]*避免数据丢失\s*[）)]")


def normalize_title(value: str) -> str:
    value = _DELIVERY_NOTE.sub("", unicodedata.normalize("NFKC", value))
    return "".join(char.casefold() for char in value if not char.isspace() and unicodedata.category(char)[0] not in {"P", "S"})


def resolve(work: Work, folders: tuple[Folder, ...], confirmed: tuple[Folder, ...]) -> Match:
    title = normalize_title(work.title)
    if not title:
        raise ValueError("作品名称不能为空")
    if confirmed:
        return Match("confirmed", confirmed)
    candidates = []
    for folder in folders:
        name = normalize_title(folder.name)
        if not name:
            continue
        exact = name == title
        plausible = min(len(name), len(title)) >= 2 and (
            title in name or SequenceMatcher(None, title, name).ratio() >= 0.55
        )
        if exact or plausible:
            candidates.append(folder)
    return Match("review" if candidates else "absent", tuple(candidates))
