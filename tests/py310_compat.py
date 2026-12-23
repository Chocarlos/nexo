"""Equivalentes para Python 3.10 de APIs de unittest/stdlib que solo existen desde 3.11."""

from __future__ import annotations

import unittest
from contextlib import AbstractContextManager
from typing import TypeVar

T = TypeVar("T")


def enter_context(case: unittest.TestCase, cm: AbstractContextManager[T]) -> T:
    """Equivale a ``TestCase.enterContext`` (3.11+): entra ahora y sale en la limpieza del test."""
    result = cm.__enter__()
    case.addCleanup(cm.__exit__, None, None, None)
    return result
