"""Errors raised when composing claim-level generators."""

from __future__ import annotations

from pydantic import BaseModel


class GeneratorCompositionError(TypeError):
    """A combinator's components produce different case models.

    Static typing already refuses this composition; the runtime check covers
    untyped callers such as plugin code. `position` is the zero-based index
    of the first component whose case model is not component 0's.
    """

    def __init__(self, expected: type[BaseModel], found: type[BaseModel], position: int) -> None:
        super().__init__(
            f"component {position} produces case model {found.__qualname__}, "
            f"but component 0 produces {expected.__qualname__}; "
            "every component of a combinator must produce the same case model"
        )
        self.expected = expected
        self.found = found
        self.position = position
