"""Exercise optional FC03 scheduling on the embedded bus, without a live inverter."""
import asyncio
from importlib import import_module
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_embedded_driver as embedded


class OptionalPolling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        lab = embedded.EmbeddedDriver()
        # The nested case has no asyncio runner. Close its module patches
        # on the active case, before the next test starts.
        lab.addCleanup = self.addCleanup
        lab.setUp()
        managed = import_module(embedded.MODULE + ".managed")
        self.reg = import_module(embedded.MODULE + ".extra_registers")
        self.bus = managed.ManagedBus(NS(read_holding_registers=self.read))
        self.extra = self.bus.extra_registers
        self.now = 100.
        self.calls = []
        self.result = "ok"
        self.interrupt = None
        for mod in (self.reg, managed):
            self.enterContext(patch.object(mod, "monotonic", lambda: self.now))
        self.enterContext(patch.object(managed, "asyncio", NS(sleep=self.pause)))
        state = NS(state="on", attributes={})
        hass = NS(states={self.reg.ENABLE_ENTITY: state}, is_stopping=False)
        dev = NS(modbus_unit=self.bus, battery=NS(module_count=2))
        self.co = NS(hass=hass, ac_only=True, device=dev, _period=.9,
                     data=NS(captured_s={}), firmware=NS(verified=True, revision=0, checking=False))
        self.ctrl = self.bus.controller = NS(hass=hass, readings=self.co, busy=False,
            _started=True, device=dev, _stopping=False, _release_pending=False, _expires=0.)

    async def pause(self, seconds):
        self.now += seconds
        if self.interrupt:
            self.interrupt()

    async def read(self, address, count):
        self.calls.append((self.now, address, count, self.bus._io.locked()))
        if self.result == "timeout":
            self.now += .301
            raise TimeoutError
        if self.result == "transport":
            raise OSError
        if self.result == "hang":
            await asyncio.Event().wait()
        if self.result == "cancel":
            raise asyncio.CancelledError
        self.now += .010
        return [0] * count

    async def tick(self, start, *, healthy=True, slack=.8):
        self.now = start - .12
        self.bus.ac_receipts.append(self.now)
        self.co.data.captured_s = {"inverter": self.now}
        await self.extra.after_poll(self.co, healthy, self.now + slack)
        self.assertEqual(self.extra.summary()["internal_errors"], 0)

    async def test_one_miss_evicts_then_recovers_on_ordinary_schedule(self):
        for address, seconds, key in ((0x012F, 15, "soc_calibration"),
                                      (0x0445, 30, "reactive_power"),
                                      (0x044B, 30, "inverter_extended_fault_1")):
            with self.subTest(address=address):
                self.extra.configure(False)
                self.extra.configure(True, 0)
                start = self.now + 10
                # Keep unrelated blocks out of this example.
                self.extra._due.update({a: start + 500 for a in self.reg._BLOCKS if a != address})
                await self.tick(start)
                self.assertEqual(self.extra.value(key), 0)
                self.result = "timeout"
                await self.tick(start + seconds + .9)
                failed = self.now
                self.assertIsNone(self.extra.value(key))
                self.assertIsNone(self.extra.age(key))
                self.assertEqual(self.extra.summary()["events"][-1]["backoff_s"], seconds)
                count = len(self.calls)
                self.result = "ok"
                await self.tick(failed + seconds - .01)
                self.assertEqual(len(self.calls), count)
                await self.tick(failed + seconds + .9)
                self.assertEqual(self.calls[-1][1], address)
                self.assertEqual(len(self.calls), count + 1)
                self.assertEqual(self.extra.value(key), 0)
                summary = self.extra.summary()
                self.assertEqual(summary["events"][-1]["kind"], "recovered")
                self.assertEqual(summary["timeouts"][-1]["register"], f"0x{address:04X}")
        self.assertEqual(self.extra.reads, 9)
        self.assertEqual(self.extra.errors, 3)
        self.assertTrue(all(call[-1] for call in self.calls))

    async def test_second_miss_and_loss_of_primary_keep_full_backoff(self):
        await self.tick(100)
        self.result = "timeout"
        await self.tick(116)
        await self.tick(132)
        self.assertEqual(self.calls[-1][1], 0x012F)
        self.assertEqual(self.extra.summary()["events"][-1]["backoff_s"], 300)
        self.result = "ok"
        await self.tick(200)
        self.assertNotEqual(self.calls[-1][1], 0x012F)
        await self.tick(433)
        self.result = "timeout"
        await self.tick(449)
        await self.tick(450, healthy=False)
        await self.tick(480)
        self.assertNotEqual(self.calls[-1][1], 0x012F)
        self.assertGreater(self.extra._retry_after[0x012F], 749)

    async def test_stale_or_transport_failure_is_not_one_missed_sample(self):
        await self.tick(100)
        self.result = "timeout"
        await self.tick(146)
        self.assertEqual(self.extra.summary()["events"][-1]["backoff_s"], 300)
        self.result = "ok"
        await self.tick(447)
        self.result = "transport"
        await self.tick(463)
        self.assertEqual(self.extra.summary()["events"][-1]["backoff_s"], 300)
        self.assertEqual(len(self.extra._misses), 1)

    async def train(self):
        self.result = "timeout"
        period = 12.7  # synthetic, unrelated to any particular inverter
        for cycle in (0, 17, 36, 56, 73, 94, 113, 131):
            await self.tick(100 + cycle * period)
        self.assertEqual(self.extra.reads, 8)
        self.assertEqual(self.extra.summary()["timeout_period_s"], period)
        self.result = "ok"
        return 100 + 149 * period

    async def test_defer_only_once_even_if_next_eligible_slot_also_coincides(self):
        due = await self.train()
        await self.tick(due)
        self.assertEqual(self.extra.summary()["phase_deferrals"], 1)
        self.assertEqual(self.extra.reads, 8)
        self.assertEqual(self.extra.errors, 8)
        self.ctrl.busy = True
        await self.tick(due + .9)
        self.ctrl.busy = False
        self.bus.pending = object()
        await self.tick(due + 1.8)
        self.bus.pending = None
        self.ctrl._expires = due + 2.9
        await self.tick(due + 2.7)
        self.ctrl._expires = 0
        await self.tick(due + 3.6, slack=.59)
        self.co.ac_only = False
        await self.tick(due + 4.5)
        self.co.ac_only = True
        self.interrupt = lambda: setattr(self.bus, "dispatch_reads", 1)
        await self.tick(due + 5.4)
        self.interrupt = None
        self.assertEqual(len(self.calls), 8)
        await self.tick(due + 12.7)
        self.assertEqual(len(self.calls), 9)
        self.assertEqual(self.calls[-1][1:], (0x012F, 1, True))
        self.assertEqual(self.extra.summary()["phase_deferrals"], 1)

    async def test_ordinary_slot_is_used_and_evidence_expires(self):
        due = await self.train()
        await self.tick(due + .5)
        self.assertEqual(len(self.calls), 9)
        await self.tick(due + 300 * 12.7)
        self.assertEqual(len(self.calls), 10)
        self.assertIsNone(self.extra.summary()["timeout_period_s"])
        self.assertEqual(self.extra.summary()["phase_deferrals"], 0)

    async def test_another_optional_block_cannot_take_the_next_free_slot(self):
        due = await self.train()
        self.extra._due[0x012F] = due + .5
        await self.tick(due)
        self.assertEqual(self.extra.summary()["phase_deferrals"], 1)
        await self.tick(due + .9)
        self.assertEqual(self.calls[-1][1], 0x0445)
        await self.tick(due + 1.8)
        self.assertEqual(len(self.calls), 9)
        await self.tick(due + 5.4)
        self.assertEqual(self.calls[-1][1], 0x012F)

    async def test_firmware_change_discards_prediction(self):
        due = await self.train()
        self.co.firmware.revision += 1
        await self.tick(due)
        self.assertEqual(len(self.calls), 9)
        self.assertFalse(self.extra._misses)
        self.assertIsNone(self.extra.summary()["timeout_period_s"])

    async def test_insufficient_or_inconsistent_evidence(self):
        fit = self.reg._timeout_period
        history = [(t, (0x012F, 0x0445)[i % 2])
                   for i, t in enumerate((0, 110, 430, 720, 860, 1190, 1740, 2390))]
        self.assertIsNone(fit(history[:-1]))
        self.assertIsNone(fit([(t, 0x012F) for t, _ in history]))
        self.assertIsNone(fit([(t * 10, a) for t, a in history]))
        self.assertIsNone(fit(history[:3] + [(723.5, 0x0445)] + history[4:]))
        self.assertEqual(fit(history), 10)

    async def test_real_timeout_and_cancellation_release_lock(self):
        self.result = "hang"
        await self.tick(100)
        self.assertFalse(self.bus._io.locked())
        self.assertEqual(self.extra.last_error, "timeout")
        self.assertEqual(self.extra.summary()["events"][-1]["backoff_s"], 300)
        self.result = "cancel"
        with self.assertRaises(asyncio.CancelledError):
            await self.tick(110)
        self.assertFalse(self.bus._io.locked())
        self.assertEqual(self.extra.errors, 1)
