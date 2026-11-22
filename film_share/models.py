from dataclasses import dataclass
from enum import StrEnum


class Drive(StrEnum):
    BAIDU = "baidu"
    QUARK = "quark"


TRANSFER_STATES = frozenset({"reserved", "submitted", "running", "saved", "available", "failed", "unknown"})


@dataclass(frozen=True)
class Work:
    key: str
    title: str
    year: int | None
    season: int | None


@dataclass(frozen=True)
class Folder:
    drive: Drive
    account: str
    folder_id: str
    name: str
    path: str


@dataclass(frozen=True)
class Match:
    status: str
    folders: tuple[Folder, ...]


@dataclass(frozen=True)
class TransferRequest:
    work_key: str
    drive: Drive
    account: str
    source_url: str
    save_path: str
    pattern: str = ".*"


@dataclass(frozen=True)
class DriveResult:
    drive: Drive
    status: str
    folder_id: str | None = None
    share_url: str | None = None
