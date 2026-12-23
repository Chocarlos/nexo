"""La base Pilot apaga el modo debug de asyncio salvo que se pida por entorno."""

from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import patch

from tests.textual_pilot_utils import ASYNCIO_DEBUG_ENV, PilotTestCase, asyncio_debug_requested


class AsyncioDebugRequestedTests(unittest.TestCase):
    def test_sin_variable_no_pide_debug(self) -> None:
        self.assertFalse(asyncio_debug_requested({}))

    def test_valores_afirmativos_piden_debug(self) -> None:
        for value in ("1", "true", "YES", " si "):
            with self.subTest(value=value):
                self.assertTrue(asyncio_debug_requested({ASYNCIO_DEBUG_ENV: value}))

    def test_otros_valores_no_piden_debug(self) -> None:
        for value in ("", "0", "false", "no"):
            with self.subTest(value=value):
                self.assertFalse(asyncio_debug_requested({ASYNCIO_DEBUG_ENV: value}))


class PilotLoopDebugOffTests(PilotTestCase):
    async def test_el_bucle_corre_sin_debug_por_defecto(self) -> None:
        if asyncio_debug_requested():
            self.skipTest("NEXO_TEST_ASYNCIO_DEBUG pide debug en esta ejecucion")
        self.assertFalse(asyncio.get_running_loop().get_debug())


class PilotLoopDebugOnTests(PilotTestCase):
    async def asyncSetUp(self) -> None:
        with patch.dict(os.environ, {ASYNCIO_DEBUG_ENV: "1"}):
            await super().asyncSetUp()

    async def test_la_variable_reactiva_el_debug(self) -> None:
        self.assertTrue(asyncio.get_running_loop().get_debug())
