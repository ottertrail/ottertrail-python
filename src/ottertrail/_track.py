import http.client
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from datetime import UTC, datetime, timedelta
from email.message import Message
from functools import cache
from importlib import metadata
from typing import IO
from urllib.parse import urlsplit

from ottertrail._sign_user_id import (
    _FORBIDDEN,
    _JS_WHITESPACE,
    _clean_user_id,
    _secret_key,
    _utf16_length,
)

PropertyValue = str | int | float | bool | None

_MAX_EVENTS = 50
_MAX_NAME = 200
# The tracker's names, which mean a page and a visit. The instance refuses them.
_RESERVED = frozenset(
    {
        "pageview",
        "engagement",
        "experiment",
        "error",
        "outbound_link",
        "file_download",
        "not_found",
        "vitals",
    }
)
_MAX_PROPERTIES = 30
_MAX_PROPERTY_NAME = 100
_MAX_PROPERTY_TEXT = 500
_MAX_PROPERTIES_BYTES = 8 * 1024
_MAX_PATH = 2_048
# The largest time in milliseconds that JavaScript's Date can hold, as the instance's schema.
_MAX_MOMENT = 8_640_000_000_000_000
_MAX_RELEASE = 200
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# The instance refuses NUL and half a character in property names and values.
_NUL_OR_SURROGATE = re.compile(r"[\x00\ud800-\udfff]")
_NOT_IN_HOST = re.compile(r"[\s\x00-\x1f\x7f]")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_ATTEMPTS = 3
_WAITS = (1.0, 2.0)
_MAX_WAIT = 30
_MAX_ANSWER = 64 * 1024
_RETRY = frozenset({429, 503})
_SECONDS = re.compile(r"[0-9]+")

# Tests replace it, so that they do not wait.
_sleep = time.sleep


@dataclass(frozen=True)
class Event:
    """An event of a signed-in user, for ``track()``.

    Args:
        name: The event's name, such as ``"subscription_started"``: 1 to 200 characters.
        user_id: The user's ID: a string, or an integer from -(2**53 - 1) to 2**53 - 1. It is
            trimmed, as ``sign_user_id()`` trims it.
        properties: At most 30 properties. Each value is a string, a number, a boolean, or None.
        path: The page that the event belongs to, such as ``"/checkout"``.
        occurred_at: When it happened: a datetime with a time zone, or milliseconds since
            1970. Default: when ``track()`` is called.
        id: A UUID. Default: a new random one. The instance stores an event with the same ID
            once.
    """

    name: str
    user_id: str | int
    _: KW_ONLY
    properties: Mapping[str, PropertyValue] | None = None
    path: str | None = None
    occurred_at: datetime | int | None = None
    id: str | uuid.UUID | None = None


@dataclass(frozen=True)
class TrackResult:
    """What the instance did with the events."""

    stored: int
    """Events that the instance stored, or had stored already."""
    too_old: int
    """Events more than 24 hours old, which the instance did not store."""
    ignored: int
    """Events that the instance's plan did not let it store."""


class OttertrailError(Exception):
    """The instance did not take the events, or could not be reached.

    Attributes:
        status: The HTTP status, or None when there was no answer.
        code: The instance's error code, such as ``"unknown_key"``, or None.
        message: The instance's message, or None.
    """

    def __init__(
        self,
        text: str,
        *,
        status: int | None = None,
        code: str | None = None,
        message: str | None = None,
    ) -> None:
        super().__init__(text)
        self.status = status
        self.code = code
        self.message = message


class OttertrailConnectionError(OttertrailError):
    """The instance could not be reached, or did not answer in time. ``status`` is None."""


def track(
    events: Event | Sequence[Event],
    *,
    host: str | None = None,
    secret_key: str | None = None,
    environment: str | None = None,
    release: str | None = None,
    timeout: float = 10,
) -> TrackResult:
    """Send events of signed-in users from your server to Ottertrail, and wait for the answer.

    Args:
        events: One event, or a list of 1 to 50.
        host: The instance's address, such as ``https://name.ottertrail.app``. If it is None,
            the function reads ``OTTERTRAIL_HOST``.
        secret_key: The project's secret key. If it is None, the function reads
            ``OTTERTRAIL_SECRET_KEY``.
        environment: Such as ``"staging"``. Default: production.
        release: Such as ``"api@2.3.0"``.
        timeout: How long each try waits for the instance, in seconds.

    Returns:
        How many events the instance stored, found too old, and ignored.

    Raises:
        TypeError: If an argument has the wrong type. Nothing was sent.
        ValueError: If an argument is not valid, or if there is no host or key. Nothing was sent.
        OttertrailError: If the instance refused the events, or could not be reached in 3 tries.
    """
    try:
        return _track(events, host, secret_key, environment, release, timeout)
    except (TypeError, ValueError, OttertrailError) as error:
        # A traceback keeps the local variables of its frames, and some error reports show them.
        # So the error leaves from this frame alone, after the key has left it, and the host,
        # where a key can be pasted by mistake.
        del secret_key, host
        error.__context__ = None
        raise error.with_traceback(None) from None


def _track(
    events: object,
    host: object,
    secret_key: object,
    environment: object,
    release: object,
    timeout: object,
) -> TrackResult:
    now = time.time_ns() // 1_000_000
    sent = [_read_event(event, now) for event in _event_list(events)]
    batch: dict[str, object] = {"v": 1}
    if environment is not None:
        batch["environment"] = _environment(environment)
    if release is not None:
        batch["release"] = _release(release)
    batch["events"] = sent
    seconds = _timeout(timeout)
    url = _origin(host) + "/api/server-events"
    key = _secret_key(secret_key, "track").decode("ascii")
    body = json.dumps(batch, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return _send(url, body.encode("utf-8"), key, seconds)


def _event_list(events: object) -> list[object]:
    if isinstance(events, Event):
        return [events]
    if not isinstance(events, Sequence) or isinstance(events, str | bytes | bytearray):
        raise TypeError("Ottertrail: events must be an Event or a list of Events.")
    if not 1 <= len(events) <= _MAX_EVENTS:
        raise ValueError(f"Ottertrail: send 1 to {_MAX_EVENTS} events at once.")
    return list(events)


def _read_event(event: object, now: int) -> dict[str, object]:
    if not isinstance(event, Event):
        raise TypeError("Ottertrail: each event must be an Event.")
    sent: dict[str, object] = {
        "id": _event_id(event.id),
        "name": _name(event.name),
        "occurredAt": _moment(event.occurred_at, now),
        "userId": _clean_user_id(event.user_id),
    }
    if event.path is not None:
        sent["path"] = _path(event.path)
    if event.properties is not None:
        sent["properties"] = _properties(event.properties)
    return sent


def _event_id(value: object) -> str:
    if value is None:
        return str(uuid.uuid4())
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        raise TypeError("Ottertrail: an event's id must be a string or a UUID.")
    if not _UUID.fullmatch(value):
        raise ValueError("Ottertrail: an event's id must be a UUID.")
    return value


def _name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Ottertrail: the event name must be a string.")
    if not 1 <= len(value) <= _MAX_NAME:
        raise ValueError(f"Ottertrail: the event name must be 1 to {_MAX_NAME} characters.")
    if _FORBIDDEN.search(value):
        raise ValueError(
            "Ottertrail: the event name must not contain control characters or surrogates."
        )
    if value in _RESERVED:
        raise ValueError(
            "Ottertrail: these event names are the tracker's and cannot be sent: "
            + ", ".join(sorted(_RESERVED))
            + "."
        )
    return value


def _moment(value: object, now: int) -> int:
    if value is None:
        return now
    if isinstance(value, datetime):
        offset = value.utcoffset()
        if offset is None:
            raise ValueError(
                "Ottertrail: occurred_at must have a time zone, such as datetime.now(UTC)."
            )
        moment = (value - _EPOCH) // timedelta(milliseconds=1)
    elif isinstance(value, int) and not isinstance(value, bool):
        moment = int(value)
    else:
        raise TypeError(
            "Ottertrail: occurred_at must be a datetime or an integer of milliseconds since 1970."
        )
    if moment < 0:
        raise ValueError("Ottertrail: occurred_at must not be before 1970.")
    if moment > _MAX_MOMENT:
        raise ValueError("Ottertrail: occurred_at is too far in the future.")
    return moment


def _path(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Ottertrail: the path must be a string.")
    if not value.startswith("/") or value.startswith("//") or len(value) > _MAX_PATH:
        raise ValueError(
            "Ottertrail: the path must start with one /, such as /checkout,"
            f" and have at most {_MAX_PATH:,} characters."
        )
    if _FORBIDDEN.search(value):
        raise ValueError("Ottertrail: the path must not contain control characters or surrogates.")
    return value


def _properties(value: object) -> dict[str, PropertyValue]:
    if not isinstance(value, Mapping):
        raise TypeError("Ottertrail: properties must be a dict.")
    if len(value) > _MAX_PROPERTIES:
        raise ValueError(f"Ottertrail: an event has at most {_MAX_PROPERTIES} properties.")
    properties: dict[str, PropertyValue] = {}
    for name, item in value.items():
        if not isinstance(name, str):
            raise TypeError("Ottertrail: a property name must be a string.")
        if not 1 <= _utf16_length(name) <= _MAX_PROPERTY_NAME or _NUL_OR_SURROGATE.search(name):
            raise ValueError(
                f"Ottertrail: a property name must be 1 to {_MAX_PROPERTY_NAME} characters,"
                " without NUL or surrogates."
            )
        properties[name] = _property_value(item)
    size = len(json.dumps(properties, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > _MAX_PROPERTIES_BYTES:
        raise ValueError("Ottertrail: an event's properties must be at most 8 KB as JSON.")
    return properties


def _property_value(value: object) -> PropertyValue:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        if _utf16_length(value) > _MAX_PROPERTY_TEXT or _NUL_OR_SURROGATE.search(value):
            raise ValueError(
                f"Ottertrail: a property value that is a string must have at most"
                f" {_MAX_PROPERTY_TEXT} characters, without NUL or surrogates."
            )
        return value
    if isinstance(value, int | float):
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError("Ottertrail: a property value that is a number must be finite.")
        return value
    raise TypeError("Ottertrail: a property value must be a string, a number, a boolean, or None.")


def _environment(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Ottertrail: the environment must be a string.")
    if not _ENVIRONMENT.fullmatch(value):
        raise ValueError(
            "Ottertrail: the environment must be 1 to 64 letters, digits, dots, underscores,"
            " or hyphens, and start with a letter or a digit."
        )
    return value


def _release(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Ottertrail: the release must be a string.")
    if (
        not 1 <= len(value) <= _MAX_RELEASE
        or _FORBIDDEN.search(value)
        or any(char in _JS_WHITESPACE or char.isspace() for char in value)
    ):
        raise ValueError(
            f"Ottertrail: the release must be 1 to {_MAX_RELEASE} characters,"
            " without spaces or control characters."
        )
    return value


def _timeout(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise TypeError("Ottertrail: the timeout must be a number of seconds.")
    if not (math.isfinite(value) and value > 0):
        raise ValueError("Ottertrail: the timeout must be more than 0 seconds.")
    return float(value)


def _origin(host: object, caller: str = "track()") -> str:
    if host is None:
        host = os.environ.get("OTTERTRAIL_HOST")
    if host is None or host == "":
        raise ValueError(
            f"Ottertrail: no host. Pass it to {caller}, or set OTTERTRAIL_HOST"
            " to the instance's address, such as https://name.ottertrail.app."
        )
    if not isinstance(host, str):
        raise TypeError("Ottertrail: the host must be a string.")
    # The messages never include the value: a key pasted there by mistake must not show.
    not_a_url = ValueError(
        "Ottertrail: the host is not a URL. Use the instance's address,"
        " such as https://name.ottertrail.app."
    )
    if _NOT_IN_HOST.search(host):
        raise not_a_url
    try:
        parts = urlsplit(host)
        hostname = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a port that is not a number.
    except ValueError:
        raise not_a_url from None
    if not parts.netloc or not hostname:
        raise not_a_url
    if parts.scheme != "https" and not (parts.scheme == "http" and hostname in _LOCAL_HOSTS):
        raise ValueError(
            "Ottertrail: the host must start with https:// (http:// only for localhost)."
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("Ottertrail: the host must not have a user name or a password.")
    if parts.path not in {"", "/"} or "?" in host or "#" in host:
        raise ValueError("Ottertrail: the host must have no path, query, or fragment.")
    return f"{parts.scheme}://{parts.netloc}"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would send the secret key to another address. It is an error instead."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


@cache
def _user_agent() -> str:
    try:
        return f"ottertrail-python/{metadata.version('ottertrail')}"
    except metadata.PackageNotFoundError:
        return "ottertrail-python"


def _send(url: str, body: bytes, key: str, timeout: float) -> TrackResult:
    opener = urllib.request.build_opener(_NoRedirects)
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _user_agent(),
    }
    failure = OttertrailError("Ottertrail: the events were not sent.")
    for attempt in range(_ATTEMPTS):
        retry_after: str | None = None
        # The same body each time, with the same event IDs, so that the instance stores each once.
        # _origin() allowed only http and https.
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
        try:
            with opener.open(request, timeout=timeout) as response:
                status: int = response.status
                answer: bytes = response.read(_MAX_ANSWER)
            return _result(status, answer)
        except urllib.error.HTTPError as error:
            with error:
                retry_after = error.headers.get("Retry-After")
                try:
                    answer = error.read(_MAX_ANSWER)
                except (OSError, http.client.HTTPException):
                    answer = b""
            failure = _refused(error.code, answer)
            if error.code not in _RETRY:
                raise failure from None
        except (OSError, http.client.HTTPException) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            failure = OttertrailConnectionError(
                f"Ottertrail: could not reach the instance: {reason}"
            )
        if attempt + 1 < _ATTEMPTS:
            _sleep(_wait(retry_after, attempt))
    raise failure


def _result(status: int, answer: bytes) -> TrackResult:
    if status != 202:
        raise _refused(status, answer)
    try:
        counts = json.loads(answer)
        values = [counts["stored"], counts["tooOld"], counts["ignored"]]
    except (ValueError, TypeError, KeyError):
        values = []
    if len(values) != 3 or not all(type(value) is int for value in values):
        raise OttertrailError("Ottertrail: the instance's answer could not be read.", status=status)
    return TrackResult(stored=values[0], too_old=values[1], ignored=values[2])


def _refused(status: int, answer: bytes) -> OttertrailError:
    try:
        parsed = json.loads(answer)
    except ValueError:
        parsed = None
    code = parsed.get("error") if isinstance(parsed, dict) else None
    message = parsed.get("message") if isinstance(parsed, dict) else None
    code = code if isinstance(code, str) else None
    message = message if isinstance(message, str) else None
    text = f"Ottertrail: the instance answered {status}"
    if code:
        text += f" {code}"
    text += f": {message}" if message else "."
    return OttertrailError(text, status=status, code=code, message=message)


def _wait(retry_after: str | None, attempt: int) -> float:
    if retry_after is not None and _SECONDS.fullmatch(retry_after.strip()):
        return float(min(int(retry_after), _MAX_WAIT))
    return _WAITS[attempt]
