"""Connectors: the assistant's access to outside services, one user at a time.

See docs/connectors.md for how to write one, and docs/api.md, "Connectors
and actions", for what the API promises. Off unless `AIPM_CONNECTORS` is set.
"""

from aipm_rag.connectors.base import (
    Connector,
    ConnectorError,
    ConnectorNotFound,
    ConnectorUnavailable,
    Credentials,
    Field,
    InvalidArguments,
    NotConnected,
    Operation,
    OperationFailed,
    OperationNotFound,
    RejectedCredentials,
    Result,
    UnexpectedFailure,
    UnknownTarget,
)
from aipm_rag.connectors.registry import ConnectorConfigurationError, Registry, from_env

__all__ = [
    "Connector",
    "ConnectorConfigurationError",
    "ConnectorError",
    "ConnectorNotFound",
    "ConnectorUnavailable",
    "Credentials",
    "Field",
    "InvalidArguments",
    "NotConnected",
    "Operation",
    "OperationFailed",
    "OperationNotFound",
    "RejectedCredentials",
    "Registry",
    "Result",
    "UnexpectedFailure",
    "UnknownTarget",
    "from_env",
]
