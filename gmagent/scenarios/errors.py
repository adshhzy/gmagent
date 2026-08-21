from __future__ import annotations


class ScenarioError(RuntimeError):
    """Base error for the standalone scenario orchestration module."""


class ScenarioNotFoundError(ScenarioError):
    pass


class ScenarioAuthorizationError(ScenarioError):
    pass


class ScenarioBindingError(ScenarioError):
    def __init__(self, issues: list[str]) -> None:
        self.issues = list(issues)
        super().__init__("; ".join(self.issues))


class ScenarioConflictError(ScenarioError):
    pass


class ScenarioStateError(ScenarioError):
    pass

