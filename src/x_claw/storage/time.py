from datetime import datetime


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")
