"""Translate between the modem's SMS fields and Python values."""

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from string import hexdigits
from typing import Literal, TypedDict


class SmsTag(IntEnum):
    """Values of the modem's SMS tag field."""

    READ = 0
    UNREAD = 1
    SENT = 2
    FAILED = 3
    DRAFT = 4


class SmsMessage(TypedDict, total=False):
    """Common SMS fields. Firmware can omit fields or supply extra ones."""

    id: str | int
    number: str
    content: str
    date: str | None
    date_raw: str
    tag: str | int
    direction: Literal["incoming", "outgoing", "unknown"]
    status: str


_TAGS = {str(tag.value): tag for tag in SmsTag}


def parse_tag(value: str | int) -> SmsTag:
    """Accept an enum member, integer or exact numeric string."""
    if isinstance(value, SmsTag):
        return value
    if isinstance(value, (str, int)) and (tag := _TAGS.get(str(value))) is not None:
        return tag
    raise ValueError(f"Unknown SMS tag: {value!r}")


def message_ids(ids: int | str | Iterable[int | str]) -> str:
    """Validate all IDs before issuing a write and preserve their order."""
    if isinstance(ids, (str, int)):
        ids = [ids]
    if isinstance(ids, (bytes, bytearray, memoryview)):
        raise ValueError("Provide numeric message IDs")
    values: dict[str, None] = {}
    for value in ids:
        text = str(value)
        if (
            not isinstance(value, (int, str))
            or not text.isascii()
            or not text.isdecimal()
        ):
            raise ValueError("Provide numeric message IDs")
        values[text] = None
    if not values:
        raise ValueError("Provide at least one message ID")
    return ";".join(values) + ";"


def sms_time() -> str:
    """Format the local timestamp and decimal hour offset for SEND_SMS."""
    now = datetime.now().astimezone()
    offset = now.utcoffset()
    if offset is None:
        raise ValueError("Local UTC offset unavailable")
    return f"{now:%y;%m;%d;%H;%M;%S};{offset.total_seconds() / 3600:+g}"


def _format_date(raw: str) -> str:
    separator = "," if "," in raw else ";"
    parts = raw.split(separator)
    if len(parts) not in (6, 7) or len(parts[0]) != 2:
        return raw
    try:
        year, month, day, hour, minute, second = map(int, parts[:6])
        stamp = datetime(2000 + year, month, day, hour, minute, second)
        if len(parts) == 7 and parts[6]:
            # Received SMS timestamps use quarter-hours, sent forms use decimal hours.
            if separator == ",":
                offset = timedelta(minutes=15 * int(parts[6]))
            else:
                offset = timedelta(hours=float(parts[6]))
            stamp = stamp.replace(tzinfo=timezone(offset))
        return stamp.isoformat(sep=" ")
    except (ValueError, OverflowError):
        return raw


def decode_message(message: SmsMessage) -> SmsMessage:
    """Decode a record, retaining unrecognized content and date formats."""
    if "tag" in message:
        try:
            tag = parse_tag(message["tag"])
        except ValueError:
            message["status"] = "unknown"
            message["direction"] = "unknown"
        else:
            message["status"] = tag.name.lower()
            message["direction"] = (
                "incoming" if tag in (SmsTag.READ, SmsTag.UNREAD) else "outgoing"
            )
    date = message.get("date")
    if isinstance(date, str):
        formatted = _format_date(date)
        if formatted != date:
            message["date_raw"] = date
            message["date"] = formatted
    content = message.get("content")
    if (
        isinstance(content, str)
        and len(content) % 4 == 0
        and all(c in hexdigits for c in content)
    ):
        try:
            text = bytes.fromhex(content).decode("utf-16-be")
            message["content"] = text.rstrip("\x00")
        except ValueError:
            pass  # Some firmware versions return plain text.
    return message
