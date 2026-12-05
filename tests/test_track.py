import json
import socket
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import ottertrail._track
from ottertrail import Event, OttertrailError, TrackResult, track

KEY = "sk_" + "0123456789abcdef" * 4
ACCEPTED: tuple[int, dict[str, str], dict[str, int]] = (
    202,
    {},
    {"stored": 1, "tooOld": 0, "ignored": 0},
)
ID = "6f1f8a43-3d0c-4b8e-9a39-1b1f3e3c8a51"

# Called as untyped code calls it, without the types' checks.
track_untyped: Callable[..., TrackResult] = track


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes
    delay: float = 0


@dataclass
class Received:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Instance:
    """A local HTTP server that answers each request with the next answer in the list."""

    origin: str
    answers: list[Answer] = field(default_factory=list)
    received: list[Received] = field(default_factory=list)

    def answer(self, status: int, headers: dict[str, str], body: object, delay: float = 0) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.answers.append(Answer(status, headers, data, delay))


@pytest.fixture
def instance() -> Iterator[Instance]:
    state = Instance(origin="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            state.received.append(
                Received("POST", self.path, dict(self.headers.items()), self.rfile.read(length))
            )
            answer = (
                state.answers.pop(0)
                if state.answers
                else Answer(202, {}, json.dumps(ACCEPTED[2]).encode())
            )
            if answer.delay:
                time.sleep(answer.delay)
            try:
                self.send_response(answer.status)
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(answer.body)))
                self.end_headers()
                self.wfile.write(answer.body)
            except OSError:
                pass  # The client stopped waiting.

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.origin = f"http://127.0.0.1:{server.server_address[1]}"
    # A short poll, so that shutdown() does not wait half a second.
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits between tries, which the tests record instead of sleeping."""
    monkeypatch.delenv("OTTERTRAIL_SECRET_KEY", raising=False)
    monkeypatch.delenv("OTTERTRAIL_HOST", raising=False)
    recorded: list[float] = []
    monkeypatch.setattr(ottertrail._track, "_sleep", recorded.append)
    return recorded


def send(instance: Instance, events: Any = None, **options: Any) -> TrackResult:
    options.setdefault("host", instance.origin)
    options.setdefault("secret_key", KEY)
    return track_untyped(Event("signed_up", "42") if events is None else events, **options)


def raised(
    error_type: type[Exception] | tuple[type[Exception], ...], call: Callable[[], object]
) -> Exception:
    with pytest.raises(error_type) as caught:
        call()
    return caught.value


def assert_key_not_shown(error: BaseException) -> None:
    """The key is not in the error, its traceback, or the local variables of the SDK's frames."""
    package = Path(ottertrail._track.__file__).parent
    texts = [str(error), repr(error), repr(error.args), "".join(traceback.format_exception(error))]
    frames = [
        dict(frame.f_locals)
        for frame, _ in traceback.walk_tb(error.__traceback__)
        if Path(frame.f_code.co_filename).is_relative_to(package)
    ]
    assert frames, "the error was not raised by the SDK"
    texts += [repr(local) for local in frames]
    for text in texts:
        assert KEY[3:20] not in text
    assert error.__cause__ is None
    assert error.__context__ is None


class TestBody:
    def test_sends_the_batch_as_json(self, instance: Instance) -> None:
        instance.answer(202, {}, {"stored": 2, "tooOld": 1, "ignored": 0})
        result = send(
            instance,
            [
                Event(
                    "subscription_started",
                    " 42 ",
                    properties={"plan": "team", "seats": 3, "price": 9.5, "trial": False},
                    path="/checkout?coupon=x",
                    occurred_at=1_796_457_690_086,
                    id=ID,
                ),
                Event("invoice_paid", 7, id=uuid.UUID(ID.replace("6f", "7f"))),
            ],
            environment="staging",
            release="api@2.3.0",
        )
        assert result == TrackResult(stored=2, too_old=1, ignored=0)
        [request] = instance.received
        assert request.method == "POST"
        assert request.path == "/api/server-events"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        assert request.headers["User-Agent"].startswith("ottertrail-python")
        events = request.json["events"]
        assert request.json == {
            "v": 1,
            "environment": "staging",
            "release": "api@2.3.0",
            "events": [
                {
                    "id": ID,
                    "name": "subscription_started",
                    "occurredAt": 1_796_457_690_086,
                    "userId": "42",
                    "path": "/checkout?coupon=x",
                    "properties": {"plan": "team", "seats": 3, "price": 9.5, "trial": False},
                },
                {
                    "id": ID.replace("6f", "7f"),
                    "name": "invoice_paid",
                    "occurredAt": events[1]["occurredAt"],
                    "userId": "7",
                },
            ],
        }

    def test_the_key_is_only_in_the_authorization_header(self, instance: Instance) -> None:
        send(instance)
        [request] = instance.received
        assert KEY not in request.path
        assert KEY not in request.body.decode()
        others = {name: value for name, value in request.headers.items() if name != "Authorization"}
        assert KEY not in repr(others)

    def test_leaves_out_what_is_not_given(self, instance: Instance) -> None:
        send(instance)
        assert set(instance.received[0].json) == {"v", "events"}
        assert set(instance.received[0].json["events"][0]) == {"id", "name", "occurredAt", "userId"}

    def test_a_single_event_or_a_tuple(self, instance: Instance) -> None:
        send(instance, Event("a", "1"))
        send(instance, (Event("a", "1"), Event("b", "2")))
        assert [len(request.json["events"]) for request in instance.received] == [1, 2]

    def test_sends_text_as_utf8(self, instance: Instance) -> None:
        send(instance, Event("Zoë 🦦", "Zoë", properties={"name": "Zoë 🦦"}))
        assert "Zoë 🦦".encode() in instance.received[0].body
        assert instance.received[0].json["events"][0]["properties"] == {"name": "Zoë 🦦"}

    def test_defaults_to_a_new_uuid4_and_now(self, instance: Instance) -> None:
        before = time.time_ns() // 1_000_000
        send(instance, [Event("a", "1"), Event("b", "2")])
        after = time.time_ns() // 1_000_000
        events = instance.received[0].json["events"]
        ids = [uuid.UUID(event["id"]) for event in events]
        assert [id.version for id in ids] == [4, 4]
        assert ids[0] != ids[1]
        assert all(event["id"] == str(id) for event, id in zip(events, ids, strict=True))
        for event in events:
            assert before <= event["occurredAt"] <= after

    def test_a_new_call_makes_new_ids(self, instance: Instance) -> None:
        event = Event("a", "1")
        send(instance, event)
        send(instance, event)
        assert len({request.json["events"][0]["id"] for request in instance.received}) == 2

    @pytest.mark.parametrize(
        ("when", "moment"),
        [
            (datetime(2026, 12, 5, 10, 0, 0, 123_456, tzinfo=UTC), 1_796_464_800_123),
            (
                datetime(2026, 12, 5, 18, 0, 0, tzinfo=timezone(timedelta(hours=8))),
                1_796_464_800_000,
            ),
            (0, 0),
            (8_640_000_000_000_000, 8_640_000_000_000_000),
        ],
    )
    def test_occurred_at(self, instance: Instance, when: datetime | int, moment: int) -> None:
        send(instance, Event("a", "1", occurred_at=when))
        assert instance.received[0].json["events"][0]["occurredAt"] == moment

    def test_an_upper_case_id_is_sent_as_given(self, instance: Instance) -> None:
        send(instance, Event("a", "1", id=ID.upper()))
        assert instance.received[0].json["events"][0]["id"] == ID.upper()

    @pytest.mark.parametrize(
        "host",
        [
            "{origin}",
            "{origin}/",
            "http://localhost:{port}",
            "http://LOCALHOST:{port}/",
        ],
    )
    def test_accepts_a_local_host(self, instance: Instance, host: str) -> None:
        port = instance.origin.rsplit(":", 1)[1]
        send(instance, host=host.format(origin=instance.origin, port=port))
        assert instance.received[0].path == "/api/server-events"

    def test_reads_the_environment(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_HOST", instance.origin)
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", KEY)
        assert track(Event("a", "1")) == TrackResult(stored=1, too_old=0, ignored=0)
        assert instance.received[0].headers["Authorization"] == f"Bearer {KEY}"

    def test_arguments_win_over_the_environment(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_HOST", "https://elsewhere.invalid")
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", "sk_" + "f" * 64)
        send(instance)
        assert instance.received[0].headers["Authorization"] == f"Bearer {KEY}"


class TestRetries:
    def test_waits_for_retry_after_and_sends_the_same_body(
        self, instance: Instance, waits: list[float]
    ) -> None:
        instance.answer(503, {"Retry-After": "5"}, {"error": "unavailable", "message": "Again."})
        instance.answer(429, {"Retry-After": "3"}, {"error": "too_many", "message": "Slow."})
        instance.answer(*ACCEPTED)
        assert send(instance, [Event("a", "1"), Event("b", "2")]).stored == 1
        assert waits == [5, 3]
        assert len(instance.received) == 3
        assert len({request.body for request in instance.received}) == 1
        assert len({event["id"] for event in instance.received[0].json["events"]}) == 2

    def test_waits_1_then_2_seconds_without_retry_after(
        self, instance: Instance, waits: list[float]
    ) -> None:
        instance.answer(503, {}, {"error": "unavailable", "message": "Again."})
        instance.answer(429, {"Retry-After": "soon"}, {"error": "too_many", "message": "Slow."})
        instance.answer(*ACCEPTED)
        send(instance)
        assert waits == [1, 2]

    def test_waits_at_most_30_seconds(self, instance: Instance, waits: list[float]) -> None:
        instance.answer(503, {"Retry-After": "3600"}, {"error": "unavailable", "message": "."})
        instance.answer(*ACCEPTED)
        send(instance)
        assert waits == [30]

    def test_raises_the_last_failure_after_3_tries(
        self, instance: Instance, waits: list[float]
    ) -> None:
        for _ in range(3):
            instance.answer(
                503,
                {"Retry-After": "5"},
                {"error": "unavailable", "message": "The events could not be saved."},
            )
        error = raised(OttertrailError, lambda: send(instance))
        assert isinstance(error, OttertrailError)
        assert (error.status, error.code, error.message) == (
            503,
            "unavailable",
            "The events could not be saved.",
        )
        assert str(error) == (
            "Ottertrail: the instance answered 503 unavailable: The events could not be saved."
        )
        assert len(instance.received) == 3
        assert waits == [5, 5]
        assert_key_not_shown(error)

    @pytest.mark.parametrize(
        ("status", "code"),
        [
            (400, "bad_event"),
            (400, "bad_request"),
            (401, "bad_key"),
            (401, "unknown_key"),
            (403, "refused"),
            (404, None),
            (413, None),
            (415, None),
            (500, None),
            (502, None),
        ],
    )
    def test_does_not_retry_other_answers(
        self, instance: Instance, waits: list[float], status: int, code: str | None
    ) -> None:
        body: object = {"error": code, "message": "No."} if code else b"<html>Bad</html>"
        instance.answer(status, {"Retry-After": "1"}, body)
        error = raised(OttertrailError, lambda: send(instance))
        assert isinstance(error, OttertrailError)
        assert error.status == status
        assert error.code == code
        assert error.message == ("No." if code else None)
        expected = f"{status} {code}: No." if code else f"{status}."
        assert str(error) == f"Ottertrail: the instance answered {expected}"
        assert len(instance.received) == 1
        assert waits == []
        assert_key_not_shown(error)

    def test_does_not_follow_a_redirect(self, instance: Instance) -> None:
        # The secret key must not go to another address.
        instance.answer(307, {"Location": "https://elsewhere.invalid/api/server-events"}, b"")
        error = raised(OttertrailError, lambda: send(instance))
        assert isinstance(error, OttertrailError)
        assert error.status == 307
        assert len(instance.received) == 1

    @pytest.mark.parametrize(
        "body",
        [b"not json", b"[]", b'{"stored": 1}', b'{"stored": true, "tooOld": 0, "ignored": 0}'],
    )
    def test_an_answer_that_cannot_be_read(self, instance: Instance, body: bytes) -> None:
        instance.answer(202, {}, body)
        error = raised(OttertrailError, lambda: send(instance))
        assert isinstance(error, OttertrailError)
        assert error.status == 202
        assert str(error) == "Ottertrail: the instance's answer could not be read."
        assert len(instance.received) == 1

    def test_an_answer_other_than_202_is_an_error(self, instance: Instance) -> None:
        instance.answer(200, {}, {"stored": 1, "tooOld": 0, "ignored": 0})
        error = raised(OttertrailError, lambda: send(instance))
        assert isinstance(error, OttertrailError)
        assert error.status == 200

    def test_retries_a_timeout(self, instance: Instance, waits: list[float]) -> None:
        instance.answer(*ACCEPTED, delay=1)
        instance.answer(*ACCEPTED)
        started = time.monotonic()
        assert send(instance, timeout=0.2).stored == 1
        assert time.monotonic() - started < 1
        assert waits == [1]
        assert len(instance.received) == 2
        assert instance.received[0].body == instance.received[1].body

    def test_raises_after_3_timeouts(self, instance: Instance, waits: list[float]) -> None:
        for _ in range(3):
            instance.answer(*ACCEPTED, delay=1)
        error = raised(OttertrailError, lambda: send(instance, timeout=0.2))
        assert isinstance(error, OttertrailError)
        assert (error.status, error.code, error.message) == (None, None, None)
        assert str(error).startswith("Ottertrail: could not reach the instance: ")
        assert "timed out" in str(error)
        assert waits == [1, 2]
        assert_key_not_shown(error)

    def test_retries_when_the_instance_cannot_be_reached(self, waits: list[float]) -> None:
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]
        error = raised(
            OttertrailError,
            lambda: track(Event("a", "1"), host=f"http://127.0.0.1:{port}", secret_key=KEY),
        )
        assert isinstance(error, OttertrailError)
        assert error.status is None
        assert str(error).startswith("Ottertrail: could not reach the instance: ")
        assert waits == [1, 2]
        assert_key_not_shown(error)


RESERVED = [
    "pageview",
    "engagement",
    "experiment",
    "error",
    "outbound_link",
    "file_download",
    "not_found",
    "vitals",
]


def event(**fields: Any) -> Event:
    """An event with fields that its types do not allow."""
    values: dict[str, Any] = {"name": "a", "user_id": "1"} | fields
    return Event(**values)


class TestChecks:
    """Each refused input raises before any request, with a message that starts "Ottertrail: "."""

    @pytest.mark.parametrize(
        ("events", "error_type", "message"),
        [
            (None, TypeError, "events must be an Event or a list of Events."),
            ("signed_up", TypeError, "events must be an Event or a list of Events."),
            ({"name": "a"}, TypeError, "events must be an Event or a list of Events."),
            ([], ValueError, "send 1 to 50 events at once."),
            ([Event("a", "1")] * 51, ValueError, "send 1 to 50 events at once."),
            ([{"name": "a", "user_id": "1"}], TypeError, "each event must be an Event."),
        ],
        ids=["none", "str", "dict", "empty", "51", "list-of-dicts"],
    )
    def test_events(
        self, instance: Instance, events: Any, error_type: type[Exception], message: str
    ) -> None:
        error = raised(
            error_type, lambda: track_untyped(events, host=instance.origin, secret_key=KEY)
        )
        assert str(error) == f"Ottertrail: {message}"
        assert instance.received == []

    def test_accepts_50_events(self, instance: Instance) -> None:
        send(instance, [Event("a", "1")] * 50)
        assert len(instance.received[0].json["events"]) == 50

    @pytest.mark.parametrize(
        ("fields", "error_type", "message"),
        [
            ({"name": None}, TypeError, "the event name must be a string."),
            ({"name": ""}, ValueError, "the event name must be 1 to 200 characters."),
            ({"name": "a" * 201}, ValueError, "the event name must be 1 to 200 characters."),
            (
                {"name": "a\nb"},
                ValueError,
                "the event name must not contain control characters or surrogates.",
            ),
            (
                {"name": "a\ud83d"},
                ValueError,
                "the event name must not contain control characters or surrogates.",
            ),
            (
                {"user_id": ""},
                ValueError,
                "the user ID must be 1 to 200 characters after trimming.",
            ),
            (
                {"user_id": "  "},
                ValueError,
                "the user ID must be 1 to 200 characters after trimming.",
            ),
            (
                {"user_id": "a" * 201},
                ValueError,
                "the user ID must be 1 to 200 characters after trimming.",
            ),
            (
                {"user_id": "a\nb"},
                ValueError,
                "the user ID must not contain control characters or surrogates.",
            ),
            ({"user_id": None}, TypeError, "the user ID must be a string or an integer."),
            ({"user_id": True}, TypeError, "the user ID must be a string or an integer."),
            ({"user_id": 4.2}, TypeError, "the user ID must be a string or an integer."),
            (
                {"user_id": 2**53},
                ValueError,
                "a user ID that is an integer must be a safe integer,"
                " from -(2**53 - 1) to 2**53 - 1.",
            ),
            ({"id": "not-a-uuid"}, ValueError, "an event's id must be a UUID."),
            ({"id": ID + "\n"}, ValueError, "an event's id must be a UUID."),
            ({"id": ID[:-1]}, ValueError, "an event's id must be a UUID."),
            ({"id": 42}, TypeError, "an event's id must be a string or a UUID."),
            (
                {"occurred_at": datetime(2026, 12, 5)},  # Without a time zone.
                ValueError,
                "occurred_at must have a time zone, such as datetime.now(UTC).",
            ),
            ({"occurred_at": -1}, ValueError, "occurred_at must not be before 1970."),
            (
                {"occurred_at": datetime(1969, 12, 31, tzinfo=UTC)},
                ValueError,
                "occurred_at must not be before 1970.",
            ),
            (
                {"occurred_at": 8_640_000_000_000_001},
                ValueError,
                "occurred_at is too far in the future.",
            ),
            (
                {"occurred_at": time.time()},
                TypeError,
                "occurred_at must be a datetime or an integer of milliseconds since 1970.",
            ),
            (
                {"occurred_at": True},
                TypeError,
                "occurred_at must be a datetime or an integer of milliseconds since 1970.",
            ),
            (
                {"occurred_at": "2026-12-05"},
                TypeError,
                "occurred_at must be a datetime or an integer of milliseconds since 1970.",
            ),
            ({"path": 42}, TypeError, "the path must be a string."),
            *(
                (
                    {"path": path},
                    ValueError,
                    "the path must start with one /, such as /checkout,"
                    " and have at most 2,048 characters.",
                )
                for path in ["", "checkout", "//evil.example/x", "/" + "a" * 2048]
            ),
            (
                {"path": "/a\tb"},
                ValueError,
                "the path must not contain control characters or surrogates.",
            ),
            ({"properties": [("a", 1)]}, TypeError, "properties must be a dict."),
            (
                {"properties": {str(n): n for n in range(31)}},
                ValueError,
                "an event has at most 30 properties.",
            ),
            ({"properties": {1: "a"}}, TypeError, "a property name must be a string."),
            *(
                (
                    {"properties": {name: 1}},
                    ValueError,
                    "a property name must be 1 to 100 characters, without NUL or surrogates.",
                )
                for name in ["", "a" * 101, "🦦" * 50 + "a", "a\x00", "a\udca6"]
            ),
            *(
                (
                    {"properties": {"a": value}},
                    ValueError,
                    "a property value that is a string must have at most 500 characters,"
                    " without NUL or surrogates.",
                )
                for value in ["a" * 501, "🦦" * 250 + "a", "a\x00b", "\ud83d"]
            ),
            *(
                (
                    {"properties": {"a": value}},
                    ValueError,
                    "a property value that is a number must be finite.",
                )
                for value in [float("nan"), float("inf"), float("-inf"), 10**400]
            ),
            *(
                (
                    {"properties": {"a": value}},
                    TypeError,
                    "a property value must be a string, a number, a boolean, or None.",
                )
                for value in [[1], {"b": 1}, Decimal(1), b"a", datetime.now(UTC)]
            ),
            (
                {"properties": {f"k{n}": "é" * 140 for n in range(30)}},
                ValueError,
                "an event's properties must be at most 8 KB as JSON.",
            ),
        ],
    )
    def test_event_fields(
        self,
        instance: Instance,
        fields: dict[str, Any],
        error_type: type[Exception],
        message: str,
    ) -> None:
        error = raised(error_type, lambda: send(instance, event(**fields)))
        assert str(error) == f"Ottertrail: {message}"
        assert instance.received == []
        assert_key_not_shown(error)

    @pytest.mark.parametrize("name", RESERVED)
    def test_refuses_the_trackers_names(self, instance: Instance, name: str) -> None:
        error = raised(ValueError, lambda: send(instance, Event(name, "1")))
        assert str(error) == (
            "Ottertrail: these event names are the tracker's and cannot be sent: "
            + ", ".join(sorted(RESERVED))
            + "."
        )
        assert instance.received == []

    def test_checks_every_event_of_a_list(self, instance: Instance) -> None:
        error = raised(ValueError, lambda: send(instance, [Event("a", "1"), Event("", "1")]))
        assert str(error) == "Ottertrail: the event name must be 1 to 200 characters."
        assert instance.received == []

    def test_accepts_the_limits(self, instance: Instance) -> None:
        properties: dict[str, Any] = {f"k{n}": n for n in range(27)}
        properties |= {"a" * 100: "🦦" * 250, "none": None, "yes": True}
        send(
            instance,
            Event(
                "🦦" * 200,
                "🦦" * 100,
                path="/" + "a" * 2047,
                properties=properties,
            ),
            environment="a" * 64,
            release="🦦" * 200,
        )
        sent = instance.received[0].json
        assert sent["events"][0]["properties"] == properties
        assert sent["release"] == "🦦" * 200

    def test_accepts_controls_in_property_text(self, instance: Instance) -> None:
        # The instance refuses only NUL there.
        send(instance, Event("a", "1", properties={"note\t1": "line 1\nline 2"}))
        assert instance.received[0].json["events"][0]["properties"] == {"note\t1": "line 1\nline 2"}

    @pytest.mark.parametrize(
        ("options", "error_type", "message"),
        [
            ({"environment": 1}, TypeError, "the environment must be a string."),
            *(
                (
                    {"environment": value},
                    ValueError,
                    "the environment must be 1 to 64 letters, digits, dots, underscores,"
                    " or hyphens, and start with a letter or a digit.",
                )
                for value in ["", "-staging", ".a", "a" * 65, "a b", "prod\n", "é"]
            ),
            ({"release": 1}, TypeError, "the release must be a string."),
            *(
                (
                    {"release": value},
                    ValueError,
                    "the release must be 1 to 200 characters,"
                    " without spaces or control characters.",
                )
                for value in [
                    "",
                    "a" * 201,
                    "a b",
                    "a\tb",
                    "a\u00a0b",
                    "a\ufeffb",
                    "a\x85",
                    "\ud83d",
                ]
            ),
            ({"timeout": "10"}, TypeError, "the timeout must be a number of seconds."),
            ({"timeout": True}, TypeError, "the timeout must be a number of seconds."),
            ({"timeout": None}, TypeError, "the timeout must be a number of seconds."),
            *(
                ({"timeout": value}, ValueError, "the timeout must be more than 0 seconds.")
                for value in [0, -1, float("nan"), float("inf")]
            ),
        ],
    )
    def test_options(
        self,
        instance: Instance,
        options: dict[str, Any],
        error_type: type[Exception],
        message: str,
    ) -> None:
        error = raised(error_type, lambda: send(instance, **options))
        assert str(error) == f"Ottertrail: {message}"
        assert instance.received == []
        assert_key_not_shown(error)

    def test_accepts_an_environment(self, instance: Instance) -> None:
        send(instance, environment="Pre-prod_2.eu")
        assert instance.received[0].json["environment"] == "Pre-prod_2.eu"


NOT_A_URL = (
    "Ottertrail: the host is not a URL. Use the instance's address,"
    " such as https://name.ottertrail.app."
)
NOT_HTTPS = "Ottertrail: the host must start with https:// (http:// only for localhost)."
HAS_PATH = "Ottertrail: the host must have no path, query, or fragment."
HAS_USER = "Ottertrail: the host must not have a user name or a password."
NO_HOST = (
    "Ottertrail: no host. Pass it to track(), or set OTTERTRAIL_HOST"
    " to the instance's address, such as https://name.ottertrail.app."
)


class TestHost:
    @pytest.mark.parametrize(
        ("host", "message"),
        [
            ("name.ottertrail.app", NOT_A_URL),
            ("localhost:3011", NOT_A_URL),
            ("https://", NOT_A_URL),
            ("https:///path", NOT_A_URL),
            ("https://name.ottertrail.app:port", NOT_A_URL),
            ("https://name .ottertrail.app", NOT_A_URL),
            (" https://name.ottertrail.app", NOT_A_URL),
            ("https://name.ottertrail.app\n", NOT_A_URL),
            ("http://name.ottertrail.app", NOT_HTTPS),
            ("http://10.0.0.1", NOT_HTTPS),
            ("http://localhost.example.com", NOT_HTTPS),
            ("ftp://name.ottertrail.app", NOT_HTTPS),
            ("file:///etc/passwd", NOT_A_URL),
            ("https://user:password@name.ottertrail.app", HAS_USER),
            ("https://user@name.ottertrail.app", HAS_USER),
            ("https://name.ottertrail.app/api", HAS_PATH),
            ("https://name.ottertrail.app//", HAS_PATH),
            ("https://name.ottertrail.app?a=1", HAS_PATH),
            ("https://name.ottertrail.app/?", HAS_PATH),
            ("https://name.ottertrail.app#top", HAS_PATH),
        ],
    )
    def test_refuses(self, host: str, message: str) -> None:
        error = raised(ValueError, lambda: track(Event("a", "1"), host=host, secret_key=KEY))
        assert str(error) == message

    def test_never_shows_the_host(self) -> None:
        # A key pasted as the host by mistake.
        error = raised(ValueError, lambda: track(Event("a", "1"), host=KEY, secret_key=KEY))
        assert str(error) == NOT_A_URL
        assert_key_not_shown(error)

    @pytest.mark.parametrize("host", ["https://name.ottertrail.app", "http://[::1]:3011/"])
    def test_accepts(self, host: str, monkeypatch: pytest.MonkeyPatch) -> None:
        sent: list[str] = []

        def capture(url: str, body: bytes, key: str, timeout: float) -> TrackResult:
            sent.append(url)
            return TrackResult(stored=1, too_old=0, ignored=0)

        monkeypatch.setattr(ottertrail._track, "_send", capture)
        track(Event("a", "1"), host=host, secret_key=KEY)
        assert sent == [host.rstrip("/") + "/api/server-events"]

    def test_says_when_there_is_no_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert str(raised(ValueError, lambda: track(Event("a", "1"), secret_key=KEY))) == NO_HOST
        error = raised(ValueError, lambda: track(Event("a", "1"), host="", secret_key=KEY))
        assert str(error) == NO_HOST
        monkeypatch.setenv("OTTERTRAIL_HOST", "")
        assert str(raised(ValueError, lambda: track(Event("a", "1"), secret_key=KEY))) == NO_HOST

    def test_refuses_a_host_that_is_not_a_string(self) -> None:
        error = raised(TypeError, lambda: track_untyped(Event("a", "1"), host=b"https://x"))
        assert str(error) == "Ottertrail: the host must be a string."

    def test_reads_an_invalid_host_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_HOST", "http://name.ottertrail.app")
        assert str(raised(ValueError, lambda: track(Event("a", "1"), secret_key=KEY))) == NOT_HTTPS


class TestSecretKey:
    def test_says_when_there_is_no_key(self, instance: Instance) -> None:
        error = raised(ValueError, lambda: track(Event("a", "1"), host=instance.origin))
        assert str(error) == (
            "Ottertrail: no secret key. Pass it to track(), or set OTTERTRAIL_SECRET_KEY."
        )
        assert instance.received == []

    @pytest.mark.parametrize("key", [KEY.upper(), KEY[:-1], "pk_" + KEY[3:], KEY + "\n"])
    def test_refuses_an_invalid_key_and_never_shows_it(self, instance: Instance, key: str) -> None:
        error = raised(ValueError, lambda: send(instance, secret_key=key))
        assert str(error) == (
            "Ottertrail: the secret key is not valid."
            " Use the project's secret key: sk_ followed by 64 lower-case hex characters."
        )
        assert_key_not_shown(error)
        assert instance.received == []

    def test_refuses_a_key_that_is_not_a_string(self, instance: Instance) -> None:
        error = raised(TypeError, lambda: send(instance, secret_key=KEY.encode()))
        assert str(error) == "Ottertrail: the secret key must be a string."
        assert_key_not_shown(error)

    def test_checks_the_events_before_the_key(self, instance: Instance) -> None:
        error = raised(ValueError, lambda: send(instance, Event("", "1"), secret_key="x"))
        assert str(error) == "Ottertrail: the event name must be 1 to 200 characters."
