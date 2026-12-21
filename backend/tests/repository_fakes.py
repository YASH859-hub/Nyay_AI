from __future__ import annotations

from contextlib import nullcontext
from typing import Any


class FakeResult:
    def __init__(
        self,
        *,
        scalar_value: Any = None,
        values: tuple | list = (),
        one_value: Any = None,
    ) -> None:
        self.scalar_value = scalar_value
        self.values = list(values)
        self.one_value = one_value

    def scalar_one_or_none(self):
        return self.scalar_value

    def all(self):
        return list(self.values)

    def one(self):
        return self.one_value


class FakeSession:
    def __init__(
        self,
        *,
        scalars_results: tuple | list = (),
        scalar_results: tuple | list = (),
        execute_results: tuple | list = (),
        scalar_error: Exception | None = None,
    ) -> None:
        self.no_autoflush = nullcontext()
        self._scalars_results = iter(scalars_results)
        self._scalar_results = iter(scalar_results)
        self._execute_results = iter(execute_results)
        self._scalar_error = scalar_error
        self.statements = []
        self.commit_count = 0

    def scalar(self, statement):
        self.statements.append(statement)
        if self._scalar_error is not None:
            raise self._scalar_error
        return next(self._scalar_results)

    def scalars(self, statement):
        self.statements.append(statement)
        return FakeResult(values=next(self._scalars_results))

    def execute(self, statement):
        self.statements.append(statement)
        return next(self._execute_results)

    def commit(self):
        self.commit_count += 1
