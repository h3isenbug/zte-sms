"""SMS client for the ZTE MF79U goform interface."""

import base64
import hashlib
import time
from collections.abc import Iterable
from math import isfinite
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import requests

from ._sms import SmsMessage, SmsTag, decode_message, message_ids, parse_tag, sms_time

_PAGE_SIZE = 500
_STATUS_CODES = {"SEND_SMS": 4, "SET_MSG_READ": 5, "DELETE_SMS": 6}


class ModemError(Exception):
    """The modem rejected a command or returned an unexpected response."""


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def _validate_url(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or any(c.isspace() for c in url)
    ):
        raise ValueError(
            "Provide an HTTP(S) modem URL without credentials, query or fragment"
        )
    return url.rstrip("/")


class Modem:
    """Synchronous client for a single modem session.

    Pass password= to log in immediately and log out on close, or call
    login() and logout() explicitly. Use one client per worker and issue
    one command at a time because the modem shares command status.
    """

    def __init__(
        self,
        base_url: str = "http://192.168.2.1",
        *,
        password: str | None = None,
        rd0: str = "BD_MF79UV1.0.0B04",
        rd1: str = "",
        timeout: float = 10,
        status_timeout: float = 60,
    ) -> None:
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if not isfinite(status_timeout) or status_timeout < 0:
            raise ValueError("status_timeout must be finite and non-negative")
        self.base_url = _validate_url(base_url)
        self._closed = False
        self.timeout = timeout
        self.status_timeout = status_timeout
        self._version_hash = _md5(rd0 + rd1)
        self._session = requests.Session()
        self._session.trust_env = False
        self._session.headers.update(
            {
                "Referer": f"{self.base_url}/index.html",
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            }
        )
        self._auto_logout = False
        if password is not None:
            try:
                self.login(password)
            except BaseException:
                self._session.close()
                raise
            self._auto_logout = True

    def __enter__(self) -> "Modem":
        self._ensure_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self.close()
        except (ModemError, requests.RequestException):
            # Preserve the original operation error when logout also fails.
            if exc_type is None:
                raise

    def close(self) -> None:
        """Log out constructor-managed sessions and release HTTP resources."""
        if self._closed:
            return
        try:
            if self._auto_logout:
                self.logout()
        finally:
            self._closed = True
            self._session.cookies.clear()
            self._session.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise ModemError("Modem session is closed")

    @staticmethod
    def _response_data(response: requests.Response) -> dict[str, Any]:
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise ModemError(f"Unexpected HTTP status {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ModemError("Expected JSON from modem. Check your login.") from exc
        if not isinstance(data, dict):
            raise ModemError("Expected a JSON object from modem")
        return data

    def _get(
        self, cmd: str, *, request_timeout: float | None = None, **params: str | int
    ) -> dict[str, Any]:
        self._ensure_open()
        response = self._session.get(
            f"{self.base_url}/goform/goform_get_cmd_process",
            params={
                "isTest": "false",
                "cmd": cmd,
                **params,
                "_": time.time_ns() // 1_000_000,
            },
            timeout=self.timeout if request_timeout is None else request_timeout,
            allow_redirects=False,
        )
        return self._response_data(response)

    def _post(self, command: str, **fields: str | int) -> dict[str, Any]:
        self._ensure_open()
        if command != "LOGIN":
            fields["AD"] = self.calculate_ad(self.get_rd())
        response = self._session.post(
            f"{self.base_url}/goform/goform_set_cmd_process",
            headers={
                "Origin": self.base_url,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            data={"isTest": "false", "goformId": command, **fields},
            timeout=self.timeout,
            allow_redirects=False,
        )
        return self._response_data(response)

    def login(self, password: str) -> dict[str, Any]:
        """Log in with the plain password. The session keeps the stok cookie."""
        encoded = base64.b64encode(password.encode("utf-8")).decode("ascii")
        data = self._post("LOGIN", password=encoded)
        result = str(data.get("result"))
        if result not in ("0", "4"):
            reason = {"2": "duplicate user", "3": "bad password"}.get(result, result)
            raise ModemError(f"Login failed ({reason})")
        return data

    def logout(self) -> None:
        """End the modem session and discard its cookies."""
        try:
            if self._post("LOGOUT").get("result") != "success":
                raise ModemError("Logout failed")
        finally:
            self._auto_logout = False
            self._session.cookies.clear()

    def refresh_version(self) -> tuple[str, str]:
        """Fetch rd0 and rd1 and cache their hash for subsequent commands."""
        data = self._get("Language,cr_version,wa_inner_version", multi_data=1)
        rd0, rd1 = data.get("wa_inner_version"), data.get("cr_version")
        if not isinstance(rd0, str) or not isinstance(rd1, str) or not (rd0 or rd1):
            raise ModemError("Missing modem firmware version")
        self._version_hash = _md5(rd0 + rd1)
        return rd0, rd1

    def get_rd(self) -> str:
        """Fetch a fresh RD value from the modem."""
        rd = self._get("RD").get("RD")
        if not isinstance(rd, str) or not rd:
            raise ModemError("Missing RD value. Check your login.")
        return rd

    def calculate_ad(self, rd: str) -> str:
        """Compute AD for a supplied RD without making a network request."""
        return _md5(self._version_hash + rd)

    def get_chat_list(
        self, page: int = 0, data_per_page: int = _PAGE_SIZE, *, decode: bool = True
    ) -> list[SmsMessage]:
        """Return messages newest first with decoded text and ISO dates.

        Original timestamps are kept in date_raw. Use decode=False for raw records.
        """
        if type(page) is not int or page < 0:
            raise ValueError("page must be a non-negative integer")
        if type(data_per_page) is not int or data_per_page < 1:
            raise ValueError("data_per_page must be a positive integer")
        data = self._get(
            "sms_data_total",
            page=page,
            data_per_page=data_per_page,
            mem_store=1,
            tags=10,
            order_by="order by id desc",
        )
        messages: list[SmsMessage] | None = data.get("messages")
        if not isinstance(messages, list):
            raise ModemError("Missing messages list. Check your login.")
        if any(not isinstance(message, dict) for message in messages):
            raise ModemError("Invalid SMS record")
        return [decode_message(m) for m in messages] if decode else messages

    def get_all_sms(
        self, tag: int | str | None = None, *, decode: bool = True
    ) -> list[SmsMessage]:
        """Read all pages, optionally filtering by SmsTag or its numeric value."""
        wanted = None if tag is None else str(parse_tag(tag).value)
        records: dict[str, SmsMessage] = {}
        page = 0
        while True:
            batch = self.get_chat_list(page, _PAGE_SIZE, decode=False)
            previous = len(records)
            for message in batch:
                identifier = message.get("id")
                if (
                    not isinstance(identifier, (int, str))
                    or not str(identifier).isdecimal()
                ):
                    raise ModemError("Missing or invalid SMS ID")
                records.setdefault(str(identifier), message)
            if len(batch) < _PAGE_SIZE:
                break
            if len(records) == previous:
                raise ModemError("Modem repeated an SMS page")
            page += 1
        return [
            decode_message(m) if decode else m
            for m in records.values()
            if wanted is None or str(m.get("tag")) == wanted
        ]

    def get_sms_capacity_info(self) -> dict[str, int]:
        """Return the modem and SIM storage counters as integers."""
        data = self._get("sms_capacity_info")
        counters = {}
        for key, value in data.items():
            if key.startswith("sms_") and key.endswith("_total"):
                if not isinstance(value, (str, int)) or not str(value).isdecimal():
                    raise ModemError("Invalid SMS capacity counters")
                counters[key] = int(value)
        if not counters:
            raise ModemError("Missing SMS capacity counters")
        return counters

    def set_sms_as_read(
        self, ids: int | str | Iterable[int | str], *, wait: bool = False
    ) -> dict[str, Any]:
        """Mark received messages read. Optionally poll for completion."""
        return self._sms_command(
            "SET_MSG_READ", wait=wait, msg_id=message_ids(ids), tag=0
        )

    def set_all_sms_as_read(self, *, wait: bool = False) -> int:
        """Mark only unread messages and return the number submitted."""
        ids = [m["id"] for m in self.get_all_sms(SmsTag.UNREAD, decode=False)]
        if ids:
            self.set_sms_as_read(ids, wait=wait)
        return len(ids)

    def send_sms(
        self, number: str, message: str, *, wait: bool = True
    ) -> dict[str, Any]:
        """Send a Unicode text message to one phone number."""
        if (
            not isinstance(number, str)
            or not number.strip()
            or not isinstance(message, str)
            or not message
        ):
            raise ValueError("A phone number string and message are required")
        return self._sms_command(
            "SEND_SMS",
            wait=wait,
            notCallback="true",
            Number=number,
            sms_time=sms_time(),
            MessageBody=message.encode("utf-16-be").hex().upper(),
            ID=-1,
            encode_type="UNICODE",
        )

    def delete_sms(
        self, ids: int | str | Iterable[int | str], *, wait: bool = True
    ) -> dict[str, Any]:
        """Delete one message ID or an iterable of IDs in a single request."""
        return self._sms_command(
            "DELETE_SMS", wait=wait, msg_id=message_ids(ids), notCallback="true"
        )

    def delete_all_sms(self, tag: int | str | None = None) -> int:
        """Delete the listed IDs matching tag. Omitting tag deletes every listed SMS."""
        ids = [m["id"] for m in self.get_all_sms(tag, decode=False)]
        if ids:
            self.delete_sms(ids)
        return len(ids)

    def _sms_command(
        self, command: str, *, wait: bool, **fields: str | int
    ) -> dict[str, Any]:
        code = _STATUS_CODES[command]
        data = self._post(command, **fields)
        if data.get("result") != "success":
            raise ModemError(f"{command} rejected")
        if wait:
            self._wait_for_completion(command, code)
        return data

    def _wait_for_completion(self, command: str, code: int) -> None:
        """Poll only the status endpoint. The original POST must never be replayed."""
        deadline = time.monotonic() + self.status_timeout
        # The modem needs time to update its previous send status.
        delay = 1 if command == "SEND_SMS" else 0
        while True:
            if delay:
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{command} accepted but completion is unknown")
            status = self._get(
                "sms_cmd_status_info",
                sms_cmd=code,
                request_timeout=min(remaining, self.timeout),
            )
            result = str(status.get("sms_cmd_status_result"))
            if result == "3":
                return
            if result == "2":
                raise ModemError(f"{command} failed")
            if result not in {"0", "1"}:
                raise ModemError(f"Invalid {command} status. Completion is unknown")
            delay = 1
