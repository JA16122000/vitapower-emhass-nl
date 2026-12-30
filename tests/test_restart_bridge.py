"""Restart-only limits in the embedded driver with a simulated device."""
from importlib import import_module
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_embedded_driver as embedded


class RestartBridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Import with a parent package so the relative panel import works.
        self.enterContext(patch.object(embedded, "MODULE", "_restart_case.driver"))
        package = ModuleType("_restart_case")
        package.__path__ = []
        self.enterContext(patch.dict(sys.modules, {"_restart_case": package}))
        fixture = self.fixture = embedded.EmbeddedDriver()
        fixture.addCleanup = self.addCleanup
        fixture.setUp()
        package.driver = fixture.d

    async def prepare(self, grid=0, origin="Ontladen"):
        f, unit, bus, wall, clock = await self.fixture._owned_house(origin, grid=grid, age=1)
        ctrl = f.ctrl
        restart = self.restart = import_module(embedded.MODULE + ".restart")
        self.save = AsyncMock(return_value=True)
        self.enterContext(patch.dict(sys.modules, {
            "_restart_case.restart_intent": SimpleNamespace(save_intent=self.save)
        }))
        self.enterContext(patch.object(restart, "time", wall))
        self.enterContext(patch.object(restart, "monotonic", clock))
        self.enterContext(patch.object(restart, "_store",
                                       return_value=SimpleNamespace(async_save=AsyncMock())))
        unit.restart_guard = SimpleNamespace(authorize=Mock(return_value=True),
                                             owns=Mock(return_value=True))
        ctrl.entry.data["driver"].update(host="test.invalid", port=502, unit_id=85)
        ctrl.entry.runtime_data.update(restart_armed_until=wall()+20, restart_clock=clock()+20,
                                       restart_epoch=ctrl._epoch, restart_power=-650,
                                       restart_context=ctrl._request_context(), restart_seconds=120)
        self.f, self.unit, self.bus = f, unit, bus
        self.before = len(unit.writes)
        return f, unit

    async def check(self, expected):
        self.assertIs(await self.restart.try_bridge(self.f.ctrl), expected)
        self.assertFalse(await self.restart.try_bridge(self.f.ctrl))
        self.assertEqual(len(self.unit.writes), self.before + int(expected))
        if expected:
            self.assertEqual((self.unit.words[2], self.unit.words[8]), (32650, 120))
            self.unit.restart_guard.authorize.assert_called_once()
            self.unit.restart_guard.owns.assert_called_once()

    async def test_stable_demand_with_guard_once(self):
        await self.prepare()
        await self.check(True)

    async def test_house_load_dropped_before_shutdown(self):
        await self.prepare(grid=-500)
        await self.check(False)

    async def test_house_load_dropped_during_readback(self):
        f, unit = await self.prepare()
        unit.before_read = Mock(side_effect=lambda: f.nom_sample(-500, ac=650))
        await self.check(False)
        unit.before_read.assert_called_once()

    async def test_automatic_house_load_dropped(self):
        await self.prepare(grid=-500, origin="Automatisch")
        await self.check(False)

    async def test_export_not_covered_by_a_stale_inverter(self):
        f, _ = await self.prepare()
        f.readings.data.captured_s["inverter"] -= 2
        await self.check(False)

    async def test_p1_not_fresh_enough_to_extend(self):
        f, _ = await self.prepare()
        for eid in ("grid_power", "grid_current", "voltage"):
            f.states["sensor.vp_" + eid].attributes["source_reported_ts"] -= 2.5
        await self.check(False)

    async def test_demand_below_request_while_still_ramping(self):
        f, _ = await self.prepare()
        f.device.inverter.ac_power = 640
        await self.check(False)

    async def test_no_independent_guard(self):
        _, unit = await self.prepare()
        unit.restart_guard = None
        await self.check(False)

    async def test_transport_cannot_opt_in_by_advertising_guard(self):
        guard = import_module(embedded.MODULE + ".guard")
        link = guard.CheckedUnit(SimpleNamespace(vp_restart_guard=Mock()), Mock())
        self.assertIsNone(link.restart_guard)

    async def test_no_guard_skips_arming_and_checkpoint(self):
        f, unit = await self.prepare()
        unit.restart_guard = None
        f.ctrl.entry.runtime_data.update(driver=SimpleNamespace(controller=f.ctrl))
        hass = Mock()
        self.restart.register_prepare(hass, f.ctrl.entry)
        hass.services.async_register.assert_not_called()
        with patch.object(self.restart, "_check", return_value=120) as permit:
            await self.check(False)
            permit.assert_not_called()
        self.save.assert_not_awaited()

    async def test_guard_veto(self):
        _, unit = await self.prepare()
        unit.restart_guard.authorize.return_value = False
        await self.check(False)
        unit.restart_guard.authorize.assert_called_once()

    async def test_replaced_before_extension(self):
        _, unit = await self.prepare()
        unit.words[2] = 32589
        await self.check(False)

    async def test_checkpoint_failure_with_active_job(self):
        f, _ = await self.prepare()
        f.ctrl.entry.runtime_data["restart_panel"] = SimpleNamespace(job={"id": "test"})
        self.save.return_value = False
        await self.check(False)
        self.save.assert_awaited_once()

    async def test_ha_only_stops_not_delegated_to_timer(self):
        f, _ = await self.prepare()
        attrs = f.states["sensor.renamed"].attributes
        attrs.update(kind="charge", source="mixed", active=True, energy_kwh=None)
        self.assertTrue(self.restart._can_hold_power(f.ctrl, self.bus, 3200))
        for edit in (dict(energy_kwh=0.01), dict(stop_pct=80), dict(source="solar")):
            with self.subTest(edit=edit), patch.dict(attrs, edit):
                self.assertFalse(self.restart._can_hold_power(f.ctrl, self.bus, 3200))
