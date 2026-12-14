"""Keeps the client in step with the API's OpenAPI file, tests/openapi.json."""

import importlib.util
import inspect
import json
import re
from pathlib import Path
from typing import Any

import pytest

import ottertrail._client
from ottertrail import Ottertrail

ROOT = Path(__file__).resolve().parent.parent
SPEC: dict[str, Any] = json.loads((ROOT / "tests" / "openapi.json").read_text(encoding="utf-8"))
KEY = "otk_" + "0123456789abcdef" * 4
PARAMETER = re.compile(r"\{([A-Za-z][A-Za-z0-9]*)\}")
# Methods of the client that are not operations.
NOT_OPERATIONS: set[str] = set()


def operations() -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method.upper(), path, operation)
        for path, item in SPEC["paths"].items()
        for method, operation in item.items()
        if method in {"get", "post", "put", "patch", "delete"}
    ]


def load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("generate_api", ROOT / "scripts/generate_api.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_has_76_operations() -> None:
    assert len(operations()) == 76


def test_no_method_names_an_operation_that_the_api_does_not_have() -> None:
    public = {
        name
        for name, _ in inspect.getmembers(Ottertrail, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public - NOT_OPERATIONS == {operation["operationId"] for _, _, operation in operations()}


def test_no_operation_deletes() -> None:
    assert all(method != "DELETE" for method, _, _ in operations())


@pytest.mark.parametrize(
    ("method", "path", "operation"), operations(), ids=lambda value: str(value)[:40]
)
def test_each_operation_has_a_method_with_its_http_method_and_path(
    method: str, path: str, operation: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str, bytes | None]] = []

    def capture(
        method: str, url: str, data: bytes | None, authorization: object, timeout: float
    ) -> dict[str, Any]:
        sent.append((method, url, data))
        return {}

    monkeypatch.setattr(ottertrail._client, "_send", capture)
    client = Ottertrail(host="https://name.ottertrail.app", api_key=KEY)
    names = PARAMETER.findall(path)
    function = getattr(client, operation["operationId"])
    parameters = list(inspect.signature(function).parameters)
    expected_names = [re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() for name in names]
    has_body = "requestBody" in operation
    assert parameters == [*expected_names, "body" if has_body else "params"]
    values = [f"value-{index}" for index in range(len(names))]
    if has_body:
        function(*values, {"name": "a"})
    else:
        function(*values, {"q": "a"})
    url = "https://name.ottertrail.app" + PARAMETER.sub(
        lambda found: values[names.index(found.group(1))], path
    )
    if has_body:
        assert sent == [(method, url, b'{"name":"a"}')]
    else:
        assert sent == [(method, url + "?q=a", None)]
    doc = inspect.getdoc(function) or ""
    assert doc.startswith(operation["summary"].rstrip("."))
    assert operation["externalDocs"]["url"] in doc


def test_the_generated_methods_are_up_to_date() -> None:
    generated = (ROOT / "src" / "ottertrail" / "_api.py").read_text(encoding="utf-8")
    assert generated == load_generator().render(SPEC), "Run: uv run python scripts/generate_api.py"
