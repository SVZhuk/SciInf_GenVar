"""Actions that must wait until the request transaction has committed or rolled back."""

from collections.abc import Awaitable, Callable

type Action = Callable[[], Awaitable[None]]


class AfterCommit:
    """Collected during a request, run by get_session once the transaction has ended."""

    def __init__(self) -> None:
        self._on_commit: list[Action] = []
        self._on_rollback: list[Action] = []

    def add(self, action: Action) -> None:
        """Queue an action to run after the commit."""
        self._on_commit.append(action)

    def add_on_rollback(self, action: Action) -> None:
        """Queue an action to run if the transaction rolls back, including a failed commit."""
        self._on_rollback.append(action)

    async def run(self) -> None:
        """Run the commit actions in order, then clear both queues."""
        await self._run_and_clear(self._on_commit)

    async def rollback(self) -> None:
        """Run the rollback actions in order, then clear both queues."""
        await self._run_and_clear(self._on_rollback)

    async def _run_and_clear(self, actions: list[Action]) -> None:
        try:
            for action in actions:
                await action()
        finally:
            self._on_commit.clear()
            self._on_rollback.clear()


def get_after_commit() -> AfterCommit:
    """FastAPI caches a dependency per request, so the session and the storage share one."""
    return AfterCommit()
