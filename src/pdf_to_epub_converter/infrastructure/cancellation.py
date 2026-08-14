"""Thread-safe cancellation primitives for application workers.

The domain exposes a read-only :class:`CancellationToken` protocol.  This
module provides the mutable source used by the UI and a separate read-only
view that can safely be passed to analysis and export adapters.
"""

from __future__ import annotations

from threading import Event, Lock

from pdf_to_epub_converter.domain.contracts import (
    CancellationRequested,
)
from pdf_to_epub_converter.domain.contracts import (
    CancellationToken as DomainCancellationToken,
)


class CancellationTokenView:
    """Read-only view over a cancellation event.

    ``threading.Event`` supplies the required memory visibility guarantees for
    workers and the UI thread.  A view does not expose the source's mutating
    ``cancel`` method.
    """

    def __init__(self, event: Event | None = None) -> None:
        self._event = event if event is not None else Event()

    @property
    def is_cancelled(self) -> bool:
        """Return ``True`` after the associated source has been cancelled."""

        return self._event.is_set()

    @property
    def cancelled(self) -> bool:
        """Readable alias for UI code that prefers a noun-style property."""

        return self.is_cancelled

    def raise_if_cancelled(self) -> None:
        """Raise the domain cancellation exception when cancellation is set."""

        if self.is_cancelled:
            raise CancellationRequested()


class CancellationTokenSource:
    """Own and publish one cooperative cancellation request.

    Cancellation is one-way.  ``cancel`` is idempotent and returns ``True``
    only for the call that changed the state, which is useful when several UI
    actions race to cancel the same operation.
    """

    def __init__(self) -> None:
        self._event = Event()
        self._state_lock = Lock()
        self._token = CancellationTokenView(self._event)

    @property
    def token(self) -> CancellationTokenView:
        """Return the read-only token to pass into a domain operation."""

        return self._token

    @property
    def is_cancelled(self) -> bool:
        """Implement the domain token protocol for convenient source use."""

        return self._event.is_set()

    @property
    def cancelled(self) -> bool:
        """Alias for :attr:`is_cancelled`."""

        return self.is_cancelled

    def raise_if_cancelled(self) -> None:
        """Implement the domain token protocol for convenient source use."""

        self._token.raise_if_cancelled()

    def get_token(self) -> CancellationTokenView:
        """Return the read-only token; method form for dependency injection APIs."""

        return self._token

    def cancel(self) -> bool:
        """Request cancellation and report whether this call won the race."""

        with self._state_lock:
            if self._event.is_set():
                return False
            self._event.set()
            return True

    request_cancel = cancel

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for cancellation, returning the event state after the wait."""

        return self._event.wait(timeout)


CancellationToken = CancellationTokenView
CancellationSource = CancellationTokenSource
ThreadSafeCancellationToken = CancellationTokenView


def is_cancellation_token(value: object) -> bool:
    """Return whether ``value`` satisfies the domain cancellation protocol."""

    return isinstance(value, DomainCancellationToken)
