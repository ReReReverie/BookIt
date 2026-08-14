"""Progress reporters that protect the UI from regressing progress values."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from math import ceil
from threading import RLock

from pdf_to_epub_converter.domain.models import ProgressStage, ProgressUpdate

ProgressCallback = Callable[["AggregatedProgress"], None]


@dataclass(frozen=True, slots=True)
class AggregatedProgress:
    """A normalized update and its monotonic overall fraction.

    ``update`` retains the domain stage and unit counts for operation-specific
    labels.  ``overall_fraction`` is the value suitable for one application
    progress bar and is always between zero and one.
    """

    update: ProgressUpdate
    overall_fraction: float

    @property
    def stage(self) -> ProgressStage:
        """Return the stage represented by :attr:`update`."""

        return self.update.stage

    @property
    def completed(self) -> int:
        """Return normalized stage units completed."""

        return self.update.completed

    @property
    def total(self) -> int:
        """Return normalized stage units in the current stage."""

        return self.update.total

    @property
    def fraction(self) -> float:
        """Return the normalized overall fraction."""

        return self.overall_fraction

    @property
    def message(self) -> str:
        """Return the operation's display message."""

        return self.update.message


@dataclass(slots=True)
class _StageState:
    total: int = 0
    completed: int = 0


class MonotonicProgressAggregator:
    """Normalize stage updates and aggregate them into one monotonic value.

    Each stage remembers its largest total and completed count.  A later
    update can therefore arrive out of order without moving a progress bar
    backwards.  Stage weights determine how much each stage contributes to the
    overall fraction; unspecified stages use a weight of zero.
    """

    def __init__(
        self,
        *,
        weights: Mapping[ProgressStage, float] | None = None,
        callback: ProgressCallback | None = None,
    ) -> None:
        normalized_weights = dict(weights or {})
        for stage, weight in normalized_weights.items():
            if not isinstance(stage, ProgressStage):
                raise TypeError("progress weights must use ProgressStage keys")
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise TypeError("progress weights must be numbers")
            if weight < 0:
                raise ValueError("progress weights cannot be negative")

        weight_total = sum(normalized_weights.values())
        if weight_total <= 0:
            raise ValueError("progress weights must contain at least one positive value")

        self._weights = {
            stage: float(weight) / float(weight_total)
            for stage, weight in normalized_weights.items()
            if weight > 0
        }
        self._states = {stage: _StageState() for stage in self._weights}
        self._callback = callback
        self._lock = RLock()
        self._last_overall_fraction = 0.0

    @property
    def last_overall_fraction(self) -> float:
        """Return the largest overall fraction observed so far."""

        with self._lock:
            return self._last_overall_fraction

    def report(self, update: ProgressUpdate) -> AggregatedProgress:
        """Normalize and optionally publish one progress update.

        The method accepts the domain reporter shape and returns the richer
        aggregate value for callers that need to update a non-Qt progress bar.
        """

        if not isinstance(update, ProgressUpdate):
            raise TypeError("progress update must be a ProgressUpdate")

        with self._lock:
            state = self._states.setdefault(update.stage, _StageState())
            normalized_total = max(state.total, update.total)
            normalized_completed = max(state.completed, update.completed)

            previous_stage_fraction = state.completed / state.total if state.total > 0 else 0.0
            if normalized_total > 0 and previous_stage_fraction > 0:
                minimum_completed_for_previous_fraction = ceil(
                    previous_stage_fraction * normalized_total
                )
                normalized_completed = max(
                    normalized_completed,
                    minimum_completed_for_previous_fraction,
                )
            normalized_completed = min(normalized_completed, normalized_total)

            state.total = normalized_total
            state.completed = normalized_completed
            normalized_update = ProgressUpdate(
                stage=update.stage,
                completed=normalized_completed,
                total=normalized_total,
                message=update.message,
                current_page_index=update.current_page_index,
            )

            overall_fraction = 0.0
            for stage, weight in self._weights.items():
                stage_state = self._states[stage]
                stage_fraction = (
                    stage_state.completed / stage_state.total if stage_state.total > 0 else 0.0
                )
                overall_fraction += weight * stage_fraction
            overall_fraction = max(self._last_overall_fraction, min(overall_fraction, 1.0))
            self._last_overall_fraction = overall_fraction

            aggregate = AggregatedProgress(normalized_update, overall_fraction)
            if self._callback is not None:
                self._callback(aggregate)
            return aggregate


class AnalysisProgressAggregator(MonotonicProgressAggregator):
    """Aggregate page-level analysis updates into a one-stage progress bar."""

    def __init__(self, callback: ProgressCallback | None = None) -> None:
        super().__init__(weights={ProgressStage.ANALYSIS: 1.0}, callback=callback)


class ExportProgressAggregator(MonotonicProgressAggregator):
    """Aggregate archive generation and validation progress.

    Archive generation receives 80 percent of the bar and validation receives
    the remaining 20 percent.  The weights are policy, not domain state, so a
    UI can replace this helper if it wants a different visual balance.
    """

    def __init__(self, callback: ProgressCallback | None = None) -> None:
        MonotonicProgressAggregator.__init__(
            self,
            weights={
                ProgressStage.EXPORT: 0.8,
                ProgressStage.VALIDATION: 0.2,
            },
            callback=callback,
        )


def monotonic_update(
    update: ProgressUpdate,
    *,
    previous: ProgressUpdate | None = None,
) -> ProgressUpdate:
    """Return one stage update whose completed units do not regress.

    This small helper is useful for adapters that do not need weighted overall
    progress but still receive repeated page callbacks from a parser.
    """

    if not isinstance(update, ProgressUpdate):
        raise TypeError("progress update must be a ProgressUpdate")
    if previous is None:
        return update
    if not isinstance(previous, ProgressUpdate):
        raise TypeError("previous progress must be a ProgressUpdate")
    if previous.stage is not update.stage:
        return update

    total = max(previous.total, update.total)
    completed = max(previous.completed, update.completed)
    previous_fraction = previous.fraction
    if total > 0 and previous_fraction is not None:
        completed = max(completed, ceil(previous_fraction * total))
    return ProgressUpdate(
        stage=update.stage,
        completed=min(completed, total),
        total=total,
        message=update.message,
        current_page_index=update.current_page_index,
    )


ProgressAggregator = MonotonicProgressAggregator
