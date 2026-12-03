"""TestRun — the result of replaying an artifact's embedded tests."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TestRun:
    """Result of replaying an artifact's embedded tests."""

    total: int
    failures: list[str]
    skipped: list[str]

    @property
    def ok(self) -> bool:
        return not self.failures
