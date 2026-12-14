"""The Python SDK for Ottertrail."""

from ottertrail._api import Ottertrail
from ottertrail._client import Body, Query, QueryValue
from ottertrail._sign_user_id import sign_user_id
from ottertrail._track import (
    Event,
    OttertrailConnectionError,
    OttertrailError,
    PropertyValue,
    TrackResult,
    track,
)

__all__ = [
    "Body",
    "Event",
    "Ottertrail",
    "OttertrailConnectionError",
    "OttertrailError",
    "PropertyValue",
    "Query",
    "QueryValue",
    "TrackResult",
    "sign_user_id",
    "track",
]
