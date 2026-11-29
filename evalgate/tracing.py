"""Optional Langfuse tracing: one trace per /ask with retrieval and generation observations.

Enabled when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set (LANGFUSE_HOST selects the region);
otherwise every call is a no-op, so tests and local runs need no Langfuse account.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from evalgate.config import get_settings

log = logging.getLogger("evalgate.tracing")

_client: Any = None
_initialised = False


class _NoopObservation:
    trace_id: str | None = None

    def update(self, **_: Any) -> None:
        pass

    def update_trace(self, **_: Any) -> None:
        pass


def client() -> Any:
    global _client, _initialised
    if not _initialised:
        _initialised = True
        s = get_settings()
        if s.langfuse_public_key and s.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                _client = Langfuse(
                    public_key=s.langfuse_public_key, secret_key=s.langfuse_secret_key, host=s.langfuse_host
                )
                log.info("Langfuse tracing enabled (%s)", s.langfuse_host)
            except Exception:
                log.exception("Langfuse unavailable; tracing disabled")
    return _client


@contextmanager
def observe(name: str, as_type: str = "span", **fields: Any) -> Iterator[Any]:
    c = client()
    if c is None:
        yield _NoopObservation()
        return
    with c.start_as_current_observation(name=name, as_type=as_type, **fields) as obs:
        yield obs


def shutdown() -> None:
    if _client is not None:
        _client.shutdown()
