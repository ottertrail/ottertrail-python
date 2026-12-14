import json
import pickle
import socket
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import ottertrail._client
from ottertrail import Ottertrail, OttertrailConnectionError, OttertrailError

KEY = "otk_" + "0123456789abcdef" * 4
PROJECT = "6f1f8a43-3d0c-4b8e-9a39-1b1f3e3c8a51"

# Called as untyped code calls it, without the types' checks.
client_untyped: Callable[..., Ottertrail] = Ottertrail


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

    def answer(
        self, status: int, body: object, headers: dict[str, str] | None = None, delay: float = 0
    ) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.answers.append(Answer(status, headers or {}, data, delay))

    def client(self, **options: Any) -> Ottertrail:
        options.setdefault("host", self.origin)
        options.setdefault("api_key", KEY)
        return client_untyped(**options)


@pytest.fixture
def instance() -> Iterator[Instance]:
    state = Instance(origin="")

    class Handler(BaseHTTPRequestHandler):
        def handle_any(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            state.received.append(
                Received(
                    self.command, self.path, dict(self.headers.items()), self.rfile.read(length)
                )
            )
            answer = state.answers.pop(0) if state.answers else Answer(200, {}, b'{"ok": true}')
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

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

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
    monkeypatch.delenv("OTTERTRAIL_API_KEY", raising=False)
    monkeypatch.delenv("OTTERTRAIL_HOST", raising=False)
    recorded: list[float] = []
    monkeypatch.setattr(ottertrail._client, "_sleep", recorded.append)
    return recorded


def raised(
    error_type: type[Exception] | tuple[type[Exception], ...], call: Callable[[], object]
) -> Exception:
    with pytest.raises(error_type) as caught:
        call()
    return caught.value


def assert_key_not_shown(error: BaseException) -> None:
    """The key is not in the error, its traceback, or the local variables of the SDK's frames."""
    package = Path(ottertrail._client.__file__).parent
    texts = [str(error), repr(error), repr(error.args), "".join(traceback.format_exception(error))]
    frames = [
        dict(frame.f_locals)
        for frame, _ in traceback.walk_tb(error.__traceback__)
        if Path(frame.f_code.co_filename).is_relative_to(package)
    ]
    assert frames, "the error was not raised by the SDK"
    texts += [repr(local) for local in frames]
    for text in texts:
        assert KEY[4:20] not in text
    assert error.__cause__ is None
    assert error.__context__ is None


class TestRequests:
    def test_sends_the_key_in_the_header(self, instance: Instance) -> None:
        instance.answer(200, {"projects": []})
        assert instance.client().list_projects() == {"projects": []}
        [request] = instance.received
        assert request.method == "GET"
        assert request.path == "/api/v1/projects"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        assert request.headers["Accept"] == "application/json"
        assert request.headers["User-Agent"].startswith("ottertrail-python")
        assert "Content-Type" not in request.headers
        assert request.body == b""

    def test_the_key_is_only_in_the_authorization_header(self, instance: Instance) -> None:
        instance.client().web_analytics(PROJECT, {"period": "30d"})
        [request] = instance.received
        assert KEY not in request.path
        others = {name: value for name, value in request.headers.items() if name != "Authorization"}
        assert KEY not in json.dumps(others)

    def test_sends_the_query(self, instance: Instance) -> None:
        instance.client().web_analytics(
            PROJECT,
            {
                "period": "custom",
                "from": "2026-11-01",
                "to": "2026-11-30",
                "country": ["MY", "SG"],
                "page.contains": "/products & more",
                "goal": None,
                "page": 2,
                "live": False,
            },
        )
        [request] = instance.received
        assert request.path == (
            f"/api/v1/projects/{PROJECT}/report?period=custom&from=2026-11-01&to=2026-11-30"
            "&country=MY&country=SG&page.contains=%2Fproducts%20%26%20more&page=2&live=false"
        )

    def test_sends_no_query_without_parameters(self, instance: Instance) -> None:
        client = instance.client()
        client.list_goals(PROJECT, {})
        client.list_goals(PROJECT, {"goal": None})
        assert [request.path for request in instance.received] == [
            f"/api/v1/projects/{PROJECT}/goals"
        ] * 2

    def test_quotes_the_path(self, instance: Instance) -> None:
        instance.client().service(PROJECT, "api/v2 ü?")
        [request] = instance.received
        assert request.path == f"/api/v1/projects/{PROJECT}/services/api%2Fv2%20%C3%BC%3F"

    @pytest.mark.parametrize("segment", ["", ".", ".."])
    def test_refuses_a_path_segment_that_changes_the_route(
        self, instance: Instance, segment: str
    ) -> None:
        error = raised(ValueError, lambda: instance.client().service(PROJECT, segment))
        assert str(error).startswith("Ottertrail: an ID in the path")
        assert instance.received == []

    def test_refuses_a_path_segment_that_is_not_a_string(self, instance: Instance) -> None:
        client: Any = instance.client()
        error = raised(TypeError, lambda: client.service(PROJECT, 7))
        assert str(error) == "Ottertrail: an ID in the path must be a string."

    @pytest.mark.parametrize("params", [[("a", "b")], {"a": object()}, {"a": [b"x"]}, {1: "a"}])
    def test_refuses_parameters_of_another_type(self, instance: Instance, params: Any) -> None:
        client: Any = instance.client()
        raised(TypeError, lambda: client.list_projects(params))
        assert instance.received == []

    def test_sends_the_body_as_json(self, instance: Instance) -> None:
        instance.answer(201, {"id": "g1"})
        body = {"name": "Signed up ü", "step": {"kind": "event", "name": "signed_up"}}
        assert instance.client().create_goal(PROJECT, body) == {"id": "g1"}
        [request] = instance.received
        assert request.method == "POST"
        assert request.path == f"/api/v1/projects/{PROJECT}/goals"
        assert request.headers["Content-Type"] == "application/json"
        assert request.json == body

    @pytest.mark.parametrize(
        ("body", "error_type"),
        [([1], TypeError), ({"a": float("nan")}, ValueError), ({"a": object()}, TypeError)],
    )
    def test_refuses_a_body_that_is_not_json(
        self, instance: Instance, body: Any, error_type: type[Exception]
    ) -> None:
        client: Any = instance.client()
        error = raised(error_type, lambda: client.rename_project(PROJECT, body))
        assert str(error).startswith("Ottertrail: the body")
        assert instance.received == []


class TestAnswers:
    def test_keeps_fields_that_it_does_not_know(self, instance: Instance) -> None:
        answer = {"projects": [{"id": PROJECT, "newField": {"a": [1, None]}}], "added": True}
        instance.answer(200, answer)
        assert instance.client().list_projects() == answer

    @pytest.mark.parametrize("body", [b"not json", b"[]", b'"text"', b""])
    def test_an_answer_that_cannot_be_read(self, instance: Instance, body: bytes) -> None:
        instance.answer(200, body)
        error = raised(OttertrailError, lambda: instance.client().list_projects())
        assert isinstance(error, OttertrailError)
        assert not isinstance(error, OttertrailConnectionError)
        assert error.status == 200
        assert str(error) == "Ottertrail: the instance's answer could not be read."

    @pytest.mark.parametrize(
        ("status", "code"),
        [(400, "bad_request"), (401, "invalid_key"), (403, "read_only"), (404, "not_found")],
    )
    def test_a_refusal(
        self, instance: Instance, status: int, code: str, waits: list[float]
    ) -> None:
        instance.answer(status, {"error": code, "message": "No.", "extra": 1})
        error = raised(OttertrailError, lambda: instance.client().list_projects())
        assert isinstance(error, OttertrailError)
        assert not isinstance(error, OttertrailConnectionError)
        assert (error.status, error.code, error.message) == (status, code, "No.")
        assert str(error) == f"Ottertrail: the instance answered {status} {code}: No."
        assert len(instance.received) == 1
        assert waits == []
        assert_key_not_shown(error)

    def test_a_refusal_without_json(self, instance: Instance) -> None:
        instance.answer(413, b"<html>Too large</html>")
        error = raised(OttertrailError, lambda: instance.client().list_projects())
        assert isinstance(error, OttertrailError)
        assert (error.status, error.code, error.message) == (413, None, None)
        assert str(error) == "Ottertrail: the instance answered 413."

    def test_does_not_follow_a_redirect(self, instance: Instance) -> None:
        # The key must not go to another address.
        instance.answer(307, b"", {"Location": "https://analytics.example.com/api/v1/projects"})
        error = raised(OttertrailError, lambda: instance.client().list_projects())
        assert isinstance(error, OttertrailError)
        assert error.status == 307
        assert str(error) == (
            "Ottertrail: the instance answered 307. The instance moved to"
            " https://analytics.example.com. Use that address as the host."
        )
        assert len(instance.received) == 1


class TestRetries:
    @pytest.mark.parametrize("status", [429, 502, 503, 504])
    def test_retries_a_get(self, instance: Instance, status: int, waits: list[float]) -> None:
        instance.answer(status, {"error": "unavailable", "message": "Later."})
        instance.answer(200, {"projects": []})
        assert instance.client().list_projects() == {"projects": []}
        assert len(instance.received) == 2
        assert waits == [1]

    @pytest.mark.parametrize("method", ["PATCH", "PUT"])
    def test_retries_a_change_that_can_be_sent_again(
        self, instance: Instance, method: str, waits: list[float]
    ) -> None:
        instance.answer(503, {"error": "unavailable", "message": "Later."})
        instance.answer(200, {"ok": True})
        client = instance.client()
        if method == "PATCH":
            client.rename_project(PROJECT, {"name": "Shop"})
        else:
            client.assign_error(PROJECT, "1-" + "0" * 20, {"memberId": None})
        assert [request.method for request in instance.received] == [method, method]
        assert instance.received[0].body == instance.received[1].body
        assert waits == [1]

    def test_retries_a_post_after_429(self, instance: Instance, waits: list[float]) -> None:
        instance.answer(
            429, {"error": "too_many_requests", "message": "Wait."}, {"Retry-After": "7"}
        )
        instance.answer(201, {"id": "g1"})
        assert instance.client().create_goal(PROJECT, {"name": "a"}) == {"id": "g1"}
        assert len(instance.received) == 2
        assert instance.received[0].body == instance.received[1].body
        assert waits == [7]

    @pytest.mark.parametrize("status", [502, 503, 504])
    def test_does_not_retry_a_post_after_other_answers(
        self, instance: Instance, status: int, waits: list[float]
    ) -> None:
        instance.answer(status, {"error": "unavailable", "message": "Later."})
        error = raised(OttertrailError, lambda: instance.client().create_goal(PROJECT, {}))
        assert isinstance(error, OttertrailError)
        assert error.status == status
        assert len(instance.received) == 1
        assert waits == []

    def test_waits_for_retry_after(self, instance: Instance, waits: list[float]) -> None:
        instance.answer(429, {}, {"Retry-After": "5"})
        instance.answer(429, {}, {"Retry-After": "120"})
        instance.answer(200, {})
        instance.client().list_projects()
        assert waits == [5, 30]

    def test_raises_the_last_failure_after_3_tries(
        self, instance: Instance, waits: list[float]
    ) -> None:
        for _ in range(3):
            instance.answer(503, {"error": "unavailable", "message": "Later."})
        error = raised(OttertrailError, lambda: instance.client().list_projects())
        assert isinstance(error, OttertrailError)
        assert (error.status, error.code) == (503, "unavailable")
        assert len(instance.received) == 3
        assert waits == [1, 2]
        assert_key_not_shown(error)

    def test_retries_a_timeout(self, instance: Instance, waits: list[float]) -> None:
        instance.answer(200, {}, delay=1)
        instance.answer(200, {"projects": []})
        started = time.monotonic()
        assert instance.client(timeout=0.2).list_projects() == {"projects": []}
        assert time.monotonic() - started < 1
        assert waits == [1]

    def test_raises_a_connection_error_after_3_timeouts(
        self, instance: Instance, waits: list[float]
    ) -> None:
        for _ in range(3):
            instance.answer(200, {}, delay=1)
        error = raised(OttertrailConnectionError, lambda: instance.client(timeout=0.2).usage())
        assert isinstance(error, OttertrailConnectionError)
        assert (error.status, error.code, error.message) == (None, None, None)
        assert "timed out" in str(error)
        assert waits == [1, 2]
        assert_key_not_shown(error)

    def test_does_not_retry_a_post_after_a_timeout(
        self, instance: Instance, waits: list[float]
    ) -> None:
        # The instance may have made the goal. Sending it again could make two.
        instance.answer(201, {}, delay=1)
        error = raised(
            OttertrailConnectionError,
            lambda: instance.client(timeout=0.2).create_goal(PROJECT, {"name": "a"}),
        )
        assert_key_not_shown(error)
        assert len(instance.received) == 1
        assert waits == []

    def test_retries_when_the_instance_cannot_be_reached(self, waits: list[float]) -> None:
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]
        client = Ottertrail(host=f"http://127.0.0.1:{port}", api_key=KEY)
        error = raised(OttertrailConnectionError, client.list_projects)
        assert str(error).startswith("Ottertrail: could not reach the instance: ")
        assert waits == [1, 2]
        assert_key_not_shown(error)


class TestSettings:
    def test_reads_the_environment(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_HOST", instance.origin)
        monkeypatch.setenv("OTTERTRAIL_API_KEY", KEY)
        Ottertrail().list_projects()
        [request] = instance.received
        assert request.headers["Authorization"] == f"Bearer {KEY}"

    def test_arguments_win_over_the_environment(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_HOST", "https://elsewhere.invalid")
        monkeypatch.setenv("OTTERTRAIL_API_KEY", "otk_" + "f" * 64)
        instance.client().list_projects()
        [request] = instance.received
        assert request.headers["Authorization"] == f"Bearer {KEY}"

    def test_says_when_there_is_no_key(self, instance: Instance) -> None:
        error = raised(ValueError, lambda: Ottertrail(host=instance.origin))
        assert str(error) == (
            "Ottertrail: no API key. Pass api_key to Ottertrail(), or set OTTERTRAIL_API_KEY."
        )

    def test_says_when_there_is_no_host(self) -> None:
        error = raised(ValueError, lambda: Ottertrail(api_key=KEY))
        assert str(error) == (
            "Ottertrail: no host. Pass it to Ottertrail(), or set OTTERTRAIL_HOST"
            " to the instance's address, such as https://name.ottertrail.app."
        )

    @pytest.mark.parametrize(
        "key",
        [
            KEY.upper(),
            "OTK_" + KEY[4:],
            KEY[:-1],
            KEY + "0",
            "sk_" + KEY[4:],
            " " + KEY,
            KEY + "\n",
            "otk_" + "g" * 64,
        ],
    )
    def test_refuses_an_invalid_key_and_never_shows_it(self, instance: Instance, key: str) -> None:
        error = raised(ValueError, lambda: instance.client(api_key=key))
        assert str(error) == (
            "Ottertrail: the API key is not valid."
            " Use an API key: otk_ followed by 64 lower-case hex characters."
        )
        assert_key_not_shown(error)
        assert instance.received == []

    def test_refuses_an_invalid_key_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_API_KEY", KEY.upper())
        error = raised(ValueError, lambda: Ottertrail(host="https://name.ottertrail.app"))
        assert_key_not_shown(error)

    def test_refuses_a_key_that_is_not_a_string(self) -> None:
        error = raised(TypeError, lambda: client_untyped(host="https://a.b", api_key=b"otk_"))
        assert str(error) == "Ottertrail: the API key must be a string."

    def test_never_shows_a_key_given_as_the_host(self) -> None:
        error = raised(ValueError, lambda: Ottertrail(host=KEY, api_key=KEY))
        assert str(error).startswith("Ottertrail: the host")
        assert_key_not_shown(error)

    @pytest.mark.parametrize("host", ["http://name.ottertrail.app", "https://a.b/api"])
    def test_checks_the_host_as_track_does(self, host: str) -> None:
        raised(ValueError, lambda: Ottertrail(host=host, api_key=KEY))

    @pytest.mark.parametrize(("timeout", "error_type"), [(0, ValueError), ("10", TypeError)])
    def test_checks_the_timeout(self, timeout: object, error_type: type[Exception]) -> None:
        raised(error_type, lambda: client_untyped(host="https://a.b", api_key=KEY, timeout=timeout))

    def test_hides_the_key(self) -> None:
        client = Ottertrail(host="https://name.ottertrail.app/", api_key=KEY)
        assert repr(client) == "Ottertrail(host='https://name.ottertrail.app')"
        members = [repr(getattr(client, name, None)) for name in dir(client)]
        assert all(KEY[4:20] not in text for text in members)
        with pytest.raises(TypeError):
            pickle.dumps(client)
