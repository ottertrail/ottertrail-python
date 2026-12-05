import hashlib
import hmac
import os
import re

_MAX_USER_ID = 200

# As in the JavaScript SDK: a larger number loses digits in a browser.
_MAX_SAFE_INTEGER = 2**53 - 1

# What JavaScript's String.prototype.trim() removes, because the tracker trims the ID with it.
# Python's str.strip() is different: it also removes U+001C to U+001F and U+0085, and keeps U+FEFF.
_JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)

# The Unicode categories Cc (control) and Cs (surrogate). Both are fixed, in every Unicode version.
_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")

_SECRET_KEY = re.compile(r"sk_[0-9a-f]{64}")


def sign_user_id(user_id: str | int, secret_key: str | None = None) -> str:
    """Sign the ID of a signed-in user, so that Ottertrail can trust it.

    Put the signature in the page beside the ID: in ``data-user-signature`` on the tracker's
    script tag, or as the second argument of ``ottertrail.identify(id, signature)``.

    Args:
        user_id: The user's ID: a string, or an integer from -(2**53 - 1) to 2**53 - 1. It is
            trimmed, as the tracker trims it.
        secret_key: The project's secret key. If it is None, the function reads the environment
            variable ``OTTERTRAIL_SECRET_KEY``.

    Returns:
        The HMAC-SHA256 of the trimmed ID, as 64 lower-case hex characters.

    Raises:
        TypeError: If the ID or the key has the wrong type.
        ValueError: If the ID or the key is not valid, or if there is no key.
    """
    try:
        text = _clean_user_id(user_id)
        key = _secret_key(secret_key, "sign_user_id")
    except (TypeError, ValueError) as error:
        # A traceback keeps the local variables of its frames, and some error reports show them.
        # So the error leaves from this frame alone, after the key has left it.
        del secret_key
        raise error.with_traceback(None) from None
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def _clean_user_id(user_id: object) -> str:
    if isinstance(user_id, str):
        text = user_id
    elif isinstance(user_id, int) and not isinstance(user_id, bool):
        if not -_MAX_SAFE_INTEGER <= user_id <= _MAX_SAFE_INTEGER:
            raise ValueError(
                "Ottertrail: a user ID that is an integer must be a safe integer,"
                " from -(2**53 - 1) to 2**53 - 1."
            )
        # int() first: a subclass, such as an IntEnum, can change what str() gives.
        text = str(int(user_id))
    else:
        raise TypeError("Ottertrail: the user ID must be a string or an integer.")
    # The tracker trims the ID before it sends it, so the trimmed text is what the instance checks.
    text = text.strip(_JS_WHITESPACE)
    if not 1 <= _utf16_length(text) <= _MAX_USER_ID:
        raise ValueError(
            f"Ottertrail: the user ID must be 1 to {_MAX_USER_ID} characters after trimming."
        )
    if _FORBIDDEN.search(text):
        raise ValueError(
            "Ottertrail: the user ID must not contain control characters or surrogates."
        )
    return text


def _utf16_length(text: str) -> int:
    """Count as JavaScript does: a character above U+FFFF is 2."""
    return len(text) + sum(1 for char in text if char > "\uffff")


# The messages never include the value: it is a secret.
def _secret_key(secret_key: object, caller: str) -> bytes:
    if secret_key is None:
        secret_key = os.environ.get("OTTERTRAIL_SECRET_KEY")
    if secret_key is None or secret_key == "":
        raise ValueError(
            f"Ottertrail: no secret key. Pass it to {caller}(), or set OTTERTRAIL_SECRET_KEY."
        )
    if not isinstance(secret_key, str):
        raise TypeError("Ottertrail: the secret key must be a string.")
    if not _SECRET_KEY.fullmatch(secret_key):
        raise ValueError(
            "Ottertrail: the secret key is not valid."
            " Use the project's secret key: sk_ followed by 64 lower-case hex characters."
        )
    return secret_key.encode("ascii")
