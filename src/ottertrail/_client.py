import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from ottertrail._track import (
    OttertrailConnectionError,
    OttertrailError,
    _NoRedirects,
    _origin,
    _refused,
    _timeout,
    _user_agent,
    _wait,
)

QueryValue = str | int | float | bool
"""One value of a query parameter."""
Query = Mapping[str, QueryValue | Sequence[QueryValue] | None]
"""Query parameters. A list sends the parameter once for each value. None leaves it out."""
Body = Mapping[str, object]
"""A request body, sent as JSON."""

_API_KEY = re.compile(r"otk_[0-9a-f]{64}")
_ATTEMPTS = 3
# An answer that only says that the instance refused the request, before any work.
_RETRY_ANY = frozenset({429})
# A request that has the same effect when it is sent again can also go again after these.
_RETRY_SAME = frozenset({429, 502, 503, 504})
_SAME_AGAIN = frozenset({"GET", "PATCH", "PUT"})
# A list has at most 10,000 rows. This is far above the largest answer.
_MAX_ANSWER = 64 * 1024 * 1024

# Tests replace it, so that they do not wait.
_sleep = time.sleep


class _Secret:
    """Holds the API key, so that repr() and debuggers show a placeholder."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def __repr__(self) -> str:
        return "<hidden>"

    def __reduce__(self) -> str:
        raise TypeError("Ottertrail: the API key cannot be pickled.")


class _Client:
    __slots__ = ("_authorization", "_host", "_timeout")

    def __init__(
        self,
        *,
        host: str | None = None,
        api_key: str | None = None,
        timeout: float = 10,
    ) -> None:
        """Make a client of one instance's API.

        Args:
            host: The instance's address, such as ``https://name.ottertrail.app``. If it is
                None, the client reads ``OTTERTRAIL_HOST``.
            api_key: An API key, ``otk_`` followed by 64 lower-case hex characters. If it is
                None, the client reads ``OTTERTRAIL_API_KEY``.
            timeout: How long each try waits for the instance, in seconds.

        Raises:
            TypeError: If an argument has the wrong type.
            ValueError: If an argument is not valid, or if there is no host or key.
        """
        try:
            self._host = _origin(host, "Ottertrail()")
            self._timeout = _timeout(timeout)
            self._authorization = _Secret("Bearer " + _api_key(api_key))
        except (TypeError, ValueError) as error:
            # A traceback keeps the local variables of its frames, and some error reports show
            # them. So the error leaves from this frame alone, after the key and the host left it.
            del api_key, host
            error.__context__ = None
            raise error.with_traceback(None) from None

    def __repr__(self) -> str:
        # getattr: a traceback can show a client that __init__ did not finish.
        return f"Ottertrail(host={getattr(self, '_host', None)!r})"

    def _request(
        self,
        method: str,
        path: str,
        arguments: tuple[str, ...],
        params: Query | None,
        body: Body | None,
    ) -> dict[str, Any]:
        try:
            url = self._host + path.format(*(_segment(value) for value in arguments))
            if params is not None:
                url += _query(params)
            data = None if body is None else _json_body(body)
            return _send(method, url, data, self._authorization, self._timeout)
        except (TypeError, ValueError, OttertrailError) as error:
            error.__context__ = None
            raise error.with_traceback(None) from None


def _api_key(value: object) -> str:
    # The messages never include the value: it is a secret.
    if value is None:
        value = os.environ.get("OTTERTRAIL_API_KEY")
    if value is None or value == "":
        raise ValueError(
            "Ottertrail: no API key. Pass api_key to Ottertrail(), or set OTTERTRAIL_API_KEY."
        )
    if not isinstance(value, str):
        raise TypeError("Ottertrail: the API key must be a string.")
    if not _API_KEY.fullmatch(value):
        raise ValueError(
            "Ottertrail: the API key is not valid."
            " Use an API key: otk_ followed by 64 lower-case hex characters."
        )
    return value


def _segment(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Ottertrail: an ID in the path must be a string.")
    # "." and ".." would change the route that the request goes to.
    if value in {"", ".", ".."}:
        raise ValueError("Ottertrail: an ID in the path must not be empty, '.', or '..'.")
    return quote(value, safe="")


def _query(params: object) -> str:
    if not isinstance(params, Mapping):
        raise TypeError("Ottertrail: params must be a dict.")
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if not isinstance(name, str):
            raise TypeError("Ottertrail: a parameter name must be a string.")
        if value is None:
            continue
        if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
            pairs += [(name, _query_value(item)) for item in value]
        else:
            pairs.append((name, _query_value(value)))
    return "?" + urlencode(pairs, quote_via=quote) if pairs else ""


def _query_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int | float):
        return str(value)
    raise TypeError(
        "Ottertrail: a parameter value must be a string, a number, a boolean, or a list of them."
    )


def _json_body(body: object) -> bytes:
    if not isinstance(body, Mapping):
        raise TypeError("Ottertrail: the body must be a dict.")
    try:
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as error:
        raise type(error)(f"Ottertrail: the body cannot be sent as JSON: {error}") from None
    return text.encode("utf-8")


def _send(
    method: str, url: str, data: bytes | None, authorization: _Secret, timeout: float
) -> dict[str, Any]:
    opener = urllib.request.build_opener(_NoRedirects)
    headers = {"Accept": "application/json", "User-Agent": _user_agent()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    retry = _RETRY_SAME if method in _SAME_AGAIN else _RETRY_ANY
    failure = OttertrailError("Ottertrail: the request was not sent.")
    for attempt in range(_ATTEMPTS):
        retry_after: str | None = None
        # _origin() allowed only http and https.
        request = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310
        # Not in the headers' dict, so that it is never in the local variables of this frame's
        # callers. urllib keeps it apart from the headers that a redirect would copy.
        request.add_unredirected_header("Authorization", authorization._value)
        try:
            with opener.open(request, timeout=timeout) as response:
                status: int = response.status
                answer: bytes = response.read(_MAX_ANSWER + 1)
            return _answer(status, answer)
        except urllib.error.HTTPError as error:
            with error:
                retry_after = error.headers.get("Retry-After")
                location = error.headers.get("Location")
                try:
                    answer = error.read(_MAX_ANSWER)
                except (OSError, http.client.HTTPException):
                    answer = b""
            failure = _refused(error.code, answer)
            if 300 <= error.code < 400:
                failure = _moved(failure, location)
            if error.code not in retry:
                raise failure from None
        except (OSError, http.client.HTTPException) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            failure = OttertrailConnectionError(
                f"Ottertrail: could not reach the instance: {reason}"
            )
            # A POST that did not get an answer may have been done. Sending it again could do
            # it twice.
            if method not in _SAME_AGAIN:
                raise failure from None
        if attempt + 1 < _ATTEMPTS:
            _sleep(_wait(retry_after, attempt))
    raise failure


def _answer(status: int, answer: bytes) -> dict[str, Any]:
    unreadable = OttertrailError(
        "Ottertrail: the instance's answer could not be read.", status=status
    )
    if len(answer) > _MAX_ANSWER:
        raise unreadable
    try:
        parsed = json.loads(answer)
    except ValueError:
        raise unreadable from None
    if not isinstance(parsed, dict):
        raise unreadable
    return parsed


def _moved(failure: OttertrailError, location: str | None) -> OttertrailError:
    """A redirect would send the key to another address, so it is an error that names it."""
    try:
        parts = urlsplit(location or "")
        origin = f"{parts.scheme}://{parts.netloc}" if parts.scheme in {"http", "https"} else ""
    except ValueError:
        origin = ""
    if not origin or not parts.hostname:
        return failure
    return OttertrailError(
        f"{failure} The instance moved to {origin}. Use that address as the host.",
        status=failure.status,
        code=failure.code,
        message=failure.message,
    )
