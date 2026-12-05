import os
import re
import traceback
from collections.abc import Callable, Iterator
from decimal import Decimal
from enum import IntEnum
from pathlib import Path
from typing import Any

import pytest

from ottertrail import sign_user_id

KEY = "sk_" + "0123456789abcdef" * 4
SIGNATURE_42 = "f9ce1dc62773e0138b4971fbc75acaf0986230df854d6e38a0f2758850c4cb87"

TOO_LONG = "Ottertrail: the user ID must be 1 to 200 characters after trimming."
FORBIDDEN = "Ottertrail: the user ID must not contain control characters or surrogates."
NOT_SAFE = (
    "Ottertrail: a user ID that is an integer must be a safe integer,"
    " from -(2**53 - 1) to 2**53 - 1."
)
WRONG_TYPE = "Ottertrail: the user ID must be a string or an integer."
NO_KEY = "Ottertrail: no secret key. Pass it to sign_user_id(), or set OTTERTRAIL_SECRET_KEY."
INVALID_KEY = (
    "Ottertrail: the secret key is not valid."
    " Use the project's secret key: sk_ followed by 64 lower-case hex characters."
)
KEY_TYPE = "Ottertrail: the secret key must be a string."

# Every character that JavaScript's String.prototype.trim() removes.
JS_WHITESPACE = [
    "\t",
    "\n",
    "\v",
    "\f",
    "\r",
    " ",
    "\u00a0",
    "\u1680",
    *(chr(code) for code in range(0x2000, 0x200B)),
    "\u2028",
    "\u2029",
    "\u202f",
    "\u205f",
    "\u3000",
    "\ufeff",
]

# Called as untyped code calls it, without the types' checks.
sign_untyped: Callable[..., str] = sign_user_id


@pytest.fixture(autouse=True)
def no_key_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTTERTRAIL_SECRET_KEY", raising=False)


def raised(
    error_type: type[Exception] | tuple[type[Exception], ...], call: Callable[[], object]
) -> Exception:
    with pytest.raises(error_type) as caught:
        call()
    return caught.value


class TestVectors:
    @pytest.mark.parametrize(
        ("user_id", "signature"),
        [
            ("42", SIGNATURE_42),
            (
                "user@example.com",
                "4a1777f1ad4fb8ee4b44e04b5081e89d8c75aabca731fa56ac80f0c2151f73f4",
            ),
            ("Zoë 🦦", "2f8475f9513fbc564fd2780ed4a1b2d78af6c8ea0a549112310cdc2a87914982"),
        ],
    )
    def test_signature(self, user_id: str, signature: str) -> None:
        assert sign_user_id(user_id, KEY) == signature

    def test_an_integer_is_signed_as_its_text(self) -> None:
        assert sign_user_id(42, KEY) == SIGNATURE_42

    @pytest.mark.parametrize("user_id", ["  42 ", " \u3000\ufeff42 \t", "\t42\n"])
    def test_the_id_is_trimmed_first(self, user_id: str) -> None:
        assert sign_user_id(user_id, KEY) == SIGNATURE_42


class TestTrimming:
    @pytest.mark.parametrize("char", JS_WHITESPACE, ids=lambda char: f"U+{ord(char):04X}")
    def test_removes_what_javascript_removes(self, char: str) -> None:
        assert sign_user_id(f"{char}42{char}", KEY) == SIGNATURE_42

    @pytest.mark.parametrize("char", ["\x1c", "\x1d", "\x1e", "\x1f", "\x85"])
    def test_keeps_a_control_that_only_python_strips(self, char: str) -> None:
        error = raised(ValueError, lambda: sign_user_id(f"{char}42{char}", KEY))
        assert str(error) == FORBIDDEN

    def test_keeps_a_zero_width_space(self) -> None:
        # U+200B is not whitespace in JavaScript, and not a control.
        assert (
            sign_user_id("\u200b42", KEY)
            == "9ad3a21c3a42624136486c706c4795fe93751310167443c5b869cda06a648d81"
        )

    def test_counts_the_length_after_trimming(self) -> None:
        assert sign_user_id(f" {'a' * 200} ", KEY) == sign_user_id("a" * 200, KEY)


class TestUserId:
    def test_accepts_200_utf16_code_units(self) -> None:
        assert (
            sign_user_id("🦦" * 100, KEY)
            == "9459932d8d9f8e31a6e47c399f21e1d31103b02f8c91c45ff54be8a04fb6d533"
        )
        assert (
            sign_user_id("a" * 200, KEY)
            == "fd7cd0832678f286bcd687b1bd47b019229ae4af09d0fef68cddeba01c73df58"
        )

    @pytest.mark.parametrize("user_id", ["🦦" * 100 + "a", "a" * 201], ids=["otters", "letters"])
    def test_refuses_201_utf16_code_units(self, user_id: str) -> None:
        error = raised(ValueError, lambda: sign_user_id(user_id, KEY))
        assert str(error) == TOO_LONG

    @pytest.mark.parametrize("user_id", ["", "   ", "\n\t", "\u3000\ufeff"])
    def test_refuses_an_empty_id(self, user_id: str) -> None:
        error = raised(ValueError, lambda: sign_user_id(user_id, KEY))
        assert str(error) == TOO_LONG

    @pytest.mark.parametrize(
        "user_id",
        [
            "a\x00b",
            "a\nb",
            "a\x7fb",
            "a\x80b",
            "a\x9fb",
            "a\ud83db",
            "a\udca6",
            "\ud83e\udda6",  # A surrogate pair, as two code points, is not text either.
        ],
    )
    def test_refuses_controls_and_surrogates(self, user_id: str) -> None:
        error = raised(ValueError, lambda: sign_user_id(user_id, KEY))
        assert str(error) == FORBIDDEN

    @pytest.mark.parametrize(
        ("user_id", "signature"),
        [
            (0, "b695329c28db1f978c8d0b68526e56cdb73b97ecfcea20896b11d6f36f859573"),
            (-7, "dd6c41c9477a683a4bed26b1f4b7cce48cad9c036982cfc68d56147a9041ce36"),
            (2**53 - 1, "11cdf1320502b08051010327f1a3d1b0515421b9177d86a76f3a976dd329f634"),
            (-(2**53 - 1), "171491c6d7a5b67c82a38bd83ea5778ead004f24665afec3f23dcac8c3665dfc"),
        ],
    )
    def test_accepts_safe_integers(self, user_id: int, signature: str) -> None:
        assert sign_user_id(user_id, KEY) == signature
        assert sign_user_id(str(user_id), KEY) == signature

    def test_signs_an_int_enum_as_its_number(self) -> None:
        class Id(IntEnum):
            ANSWER = 42

        assert sign_user_id(Id.ANSWER, KEY) == SIGNATURE_42

    @pytest.mark.parametrize("user_id", [2**53, -(2**53), 10**100])
    def test_refuses_an_integer_that_is_not_safe(self, user_id: int) -> None:
        error = raised(ValueError, lambda: sign_user_id(user_id, KEY))
        assert str(error) == NOT_SAFE

    @pytest.mark.parametrize(
        "user_id",
        [None, True, False, 42.0, 1.5, Decimal(42), b"42", bytearray(b"42"), ["42"], {}, object()],
        ids=lambda value: type(value).__name__,
    )
    def test_refuses_a_value_that_is_not_a_string_or_an_integer(self, user_id: Any) -> None:
        error = raised(TypeError, lambda: sign_untyped(user_id, KEY))
        assert str(error) == WRONG_TYPE


INVALID_KEYS = [
    KEY[3:],  # without its prefix
    "SK_" + KEY[3:],
    "sk_" + KEY[3:].upper(),
    KEY + "0",
    KEY[:-1],
    "pk_" + KEY[3:],
    " " + KEY,
    KEY + "\n",
    "sk_" + "\u0661" * 64,  # Arabic-Indic digits
    "sk_not-a-secret-key",
]


def frames_of_the_package(error: BaseException) -> Iterator[dict[str, object]]:
    package = Path(sign_user_id.__code__.co_filename).parent
    for frame, _ in traceback.walk_tb(error.__traceback__):
        if Path(frame.f_code.co_filename).is_relative_to(package):
            yield dict(frame.f_locals)


def assert_key_not_shown(error: BaseException, key: str) -> None:
    """The key is not in the error, its traceback, or the local variables of the SDK's frames."""
    texts = [
        str(error),
        repr(error),
        repr(error.args),
        "".join(traceback.format_exception(error)),
    ]
    frames = list(frames_of_the_package(error))
    assert frames, "the error was not raised by the SDK"
    texts += [repr(local) for local in frames]
    for part in {key.strip(), key[3:20]}:
        for text in texts:
            assert part not in text
    assert error.__cause__ is None
    assert error.__context__ is None


class TestSecretKey:
    def test_defaults_to_the_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", KEY)
        assert sign_user_id("42") == SIGNATURE_42

    def test_reads_the_environment_at_each_call(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", "sk_" + "f" * 64)
        other = sign_user_id("42")
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", KEY)
        assert sign_user_id("42") == SIGNATURE_42 != other

    def test_an_argument_wins_over_the_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", "sk_" + "f" * 64)
        assert sign_user_id("42", KEY) == SIGNATURE_42

    def test_says_when_there_is_no_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert "OTTERTRAIL_SECRET_KEY" not in os.environ
        assert str(raised(ValueError, lambda: sign_user_id("42"))) == NO_KEY
        assert str(raised(ValueError, lambda: sign_user_id("42", ""))) == NO_KEY
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", "")
        assert str(raised(ValueError, lambda: sign_user_id("42"))) == NO_KEY

    @pytest.mark.parametrize("key", INVALID_KEYS, ids=range(len(INVALID_KEYS)))
    def test_refuses_an_invalid_key_and_never_shows_it(self, key: str) -> None:
        error = raised(ValueError, lambda: sign_user_id("42", key))
        assert str(error) == INVALID_KEY
        assert_key_not_shown(error, key)

    @pytest.mark.parametrize("key", INVALID_KEYS, ids=range(len(INVALID_KEYS)))
    def test_never_shows_an_invalid_key_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, key: str
    ) -> None:
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", key)
        error = raised(ValueError, lambda: sign_user_id("42"))
        assert str(error) == INVALID_KEY
        assert_key_not_shown(error, key)

    @pytest.mark.parametrize("user_id", ["", True])
    def test_never_shows_a_valid_key_when_the_id_is_wrong(
        self, monkeypatch: pytest.MonkeyPatch, user_id: Any
    ) -> None:
        error = raised((TypeError, ValueError), lambda: sign_untyped(user_id, KEY))
        assert_key_not_shown(error, KEY)
        monkeypatch.setenv("OTTERTRAIL_SECRET_KEY", KEY)
        error = raised((TypeError, ValueError), lambda: sign_untyped(user_id))
        assert_key_not_shown(error, KEY)

    @pytest.mark.parametrize("key", [KEY.encode(), 42, ["sk_"]], ids=["bytes", "int", "list"])
    def test_refuses_a_key_that_is_not_a_string(self, key: object) -> None:
        error = raised(TypeError, lambda: sign_untyped("42", key))
        assert str(error) == KEY_TYPE
        assert_key_not_shown(error, KEY)

    def test_an_invalid_user_id_is_reported_before_the_key(self) -> None:
        assert str(raised(ValueError, lambda: sign_user_id("", "x"))) == TOO_LONG
        assert str(raised(ValueError, lambda: sign_user_id(""))) == TOO_LONG
        assert str(raised(TypeError, lambda: sign_untyped(True, 42))) == WRONG_TYPE


def test_the_signature_is_lower_case_hex() -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", sign_user_id("42", KEY))
