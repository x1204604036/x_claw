from datetime import datetime
from zoneinfo import ZoneInfo

BEIJING_ZONE = ZoneInfo("Asia/Shanghai")


def beijing_now() -> datetime:
    return datetime.now(BEIJING_ZONE)


def beijing_date() -> str:
    return beijing_now().date().isoformat()


def utc_now() -> str:
    """Compatibility name; persisted timestamps now explicitly use Beijing time."""
    return beijing_now().isoformat(timespec="milliseconds")
