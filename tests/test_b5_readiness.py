"""Refuse stale idle reactivation early. Never treat a deadline as a permit."""
from importlib import import_module
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

import jinja2
import test_embedded_driver as embedded
from test_p1_recovery import package


class CacheWindow(IsolatedAsyncioTestCase):
    def setUp(self):
        self.fx = embedded.EmbeddedDriver()
        self.fx.addCleanup = self.addCleanup
        self.fx.setUp()
        self.limits = import_module(embedded.MODULE + ".limits")
        self.clock = self.enterContext(patch.object(self.limits, "monotonic", return_value=500))
        self.wall = self.enterContext(patch.object(self.limits, "time", return_value=1000))
        stamps = dict(battery=492, inverter=499, system=497, dispatch=496)
        self.rd = NS(data=NS(failed={}, captured_s=stamps), _link_errors=0,
                     firmware=NS(verified=True), available=set(stamps))
        self.cfg = NS(data=NS(failed={}, captured_s=dict(settings=300)), available={"settings"})
        self.c = NS(readings=self.rd, entry=NS(runtime_data={}),
                    device=NS(modbus_unit=NS(failures=0)))
        self.c.entry.runtime_data["driver"] = NS(controller=self.c, settings=self.cfg, readings=self.rd)

    def test_slowest_real_group_and_settings_bound_reactivation(self):
        check = self.limits.start_readings_until
        self.assertEqual(check(self.c), 1002)
        self.clock.return_value += 3
        self.wall.return_value += 3
        self.rd.data.captured_s.update(inverter=503)
        self.assertEqual(check(self.c), 0)
        self.rd.data.captured_s.update(battery=503)
        self.assertEqual(check(self.c), 1006)
        self.cfg.data.captured_s["settings"] = 144
        self.assertEqual(check(self.c), 1004)
        self.clock.return_value += 2
        self.assertEqual(check(self.c), 0)
        self.assertFalse(self.fx.unit.writes)

    async def test_gap_requires_successful_identity_retry_before_reactivation(self):
        firmware = import_module(embedded.MODULE + ".firmware")
        dev = self.c.device
        dev.serial_number = "VP42"
        dev.identity = NS(serial_number="VP42", ems_version="1.2.3",
                          firmware_inverter="v1.2", firmware_arm="v1.3")
        dev.identity_read_at = self.clock()
        dev.battery = NS(bms_version=102)
        self.rd.firmware = firmware.FirmwareMonitor(dev, clock=self.clock)
        fetch = AsyncMock(side_effect=[None, dev.identity])

        async def report(elapsed):
            self.clock.return_value = 500 + elapsed
            self.wall.return_value = 1000 + elapsed
            stamps = self.rd.data.captured_s
            stamps.update(dict.fromkeys(stamps, self.clock()))
            await self.rd.firmware.observe(stamps["battery"], fetch)
            return self.limits.start_readings_until(self.c)

        self.assertEqual(await report(0), 1010)
        fetch.assert_not_awaited()
        # At +11 s the identity read fails. Fresh reports alone cannot reopen the window.
        for elapsed in (11, 16, 21, 26, 31, 36, 40):
            self.assertEqual(await report(elapsed), 0)
            self.assertFalse(self.rd.firmware.verified)
            fetch.assert_awaited_once()
        self.assertEqual(await report(41), 1051)
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(self.rd.firmware.checked_at, 541)
        self.assertFalse(self.fx.unit.writes)

    def test_missing_group_identity_link_or_removed_runtime(self):
        check = self.limits.start_readings_until
        for group in list(self.rd.available):
            self.rd.available.remove(group)
            self.assertEqual(check(self.c), 0)
            self.rd.available.add(group)
        self.rd.firmware.verified = False
        self.assertEqual(check(self.c), 0)
        self.rd.firmware.verified = True
        self.c.device.modbus_unit.failures = 1
        self.assertEqual(check(self.c), 0)
        self.c.device.modbus_unit.failures = 0
        self.rd.data.failed = {"battery"}
        self.assertEqual(check(self.c), 0)
        self.rd.data.failed = {}
        self.cfg.data.failed = {"settings"}
        self.assertEqual(check(self.c), 0)
        self.cfg.data.failed = {}
        self.assertGreater(check(self.c), 0)
        self.c.entry.runtime_data = None
        self.assertEqual(check(self.c), 0)


class Writer(TestCase):
    def test_wait_only_for_inactive_zero_and_unavailable_targets(self):
        steps = package("control")["script"]["vp_apply_control"]["sequence"]
        i = next(i for i, step in enumerate(steps)
                 if "start_readings_until" in step.get("value_template", ""))
        self.assertIn("hw.release_option", str(steps[i-1]))
        self.assertIn("available_to_claim", str(steps[i+1]))
        self.assertGreaterEqual(str(steps[i+1:]).count("permitted|as_function"), 3)
        check = jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(steps[i]["value_template"])
        def ok(deadline, state="0", **kw):
            ctx = dict(hw=dict(writer_number="number.vp", remote_option="on", release_option="auto"),
                       native="auto", physical="off", desired=0, mode="Automatisch",
                       now=lambda: 1000, as_timestamp=lambda t: t,
                       states=lambda _: state, state_attr=lambda *_: deadline,
                       is_number=lambda v: v.lstrip("-").isdigit())
            return check.render(**(ctx | kw)).strip().lower() == "true"
        for value in (0, 999, 1000, 1011, "invalid"):
            self.assertFalse(ok(value))
        for value in (None, 1000.001, 1010):
            self.assertTrue(ok(value))
        for kw in [dict(native="on"), dict(physical="on"), dict(desired=-500), dict(mode="Laden")]:
            self.assertTrue(ok(0, **kw))
        self.assertFalse(ok(1005, state="unavailable"))
        self.assertFalse(ok(1005, native="unavailable"))
