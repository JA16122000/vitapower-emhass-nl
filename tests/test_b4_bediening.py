"""Reproduce the interrupted sale and check passive metering after a stop."""
from types import SimpleNamespace as Ns
import unittest

import test_bediening as f


class ManualCommands(unittest.IsolatedAsyncioTestCase):
    call = f.PanelTest.call
    change = f.PanelTest.change
    sample = f.PanelTest.sample
    boot_panel = f.PanelTest.boot_panel

    def setUp(self):
        f.PanelTest.setUp(self)
        self.p.hw.update(writer_number="number.own")
        self.states.update({"sensor.vp_p1_status": "ok", "number.own": "-3680",
                            "input_select.vp_price_source": "A",
                            "binary_sensor.vp_netverkoop_vrijgegeven": "off"})
        self.v.update(soc=96.4, grid=-3032, ac=3681, sell=.3147063, sale_floor=54.9,
                      available=3.09, ack=-3680, tc=self.t)
        self.sell = dict(kind="sell", source="surplus", power_w=3680, target_pct=75.2,
                         quarter_end=True)

    def driver_event(self, **overrides):
        event = dict(event="failure", at=f.iso(self.t-.2), requested_w=-3680,
                     kind="power request superseded", substage="second_permit")
        event.update(overrides)
        entry = self.p.entry
        entry.domain = self.b.DRIVER
        entry.runtime_data["driver"] = Ns(controller=Ns(recent_dispatch_events=[event]))
        self.b.er.async_get.return_value.async_get.side_effect = lambda name: (
            Ns(config_entry_id=entry.entry_id, platform=entry.domain, disabled_by=None)
            if name == "number.own" else None)
        self.hass.config_entries.async_get_entry.side_effect = lambda eid: entry if eid == entry.entry_id else None

    async def test_changed_plan_keeps_original_limits_and_meter_for_each_command(self):
        for kind, sources in (("sell", ("fixed", "surplus", "max", "solar")),
                              ("charge", ("solar", "grid", "mixed"))):
            for source in sources:
                with self.subTest(kind=kind, source=source):
                    self.v.update(rows=f.rows(), soc=96.4)
                    await self.call(kind=kind, source=source, power_w=1000, minutes=2)
                    await self.sample(self.t+1)
                    j = self.p.job
                    initial = (j["id"], j["started_ts"], j["until_ts"], j["target_pct"])
                    self.v["rows"][0]["power_w"] = -1085
                    await self.sample(self.t+1)
                    self.assertEqual(initial, tuple(self.p.job[k] for k in
                                     ("id", "started_ts", "until_ts", "target_pct")))
                    self.assertEqual(self.mode, "Verkopen" if kind == "sell" else "Laden")
                    await self.call("stop")

    async def test_replay_1950_driver_failure_then_ramp(self):
        await self.call(**self.sell)
        await self.sample(self.t)
        await self.sample(self.t+1)
        self.t += 1
        self.driver_event()
        self.states["number.own"] = "0"
        await self.sample(self.t, ack=None, healthy=False, problem="Externe sturing niet actief")
        self.assertEqual(self.mode, "Automatisch")
        self.assertIn("tweede controle", self.p.final["reason"])
        self.assertIsNone(self.p.return_to_auto_ts)
        before = self.p.final
        self.assertEqual(before["sale_tail_status"], "pending")
        calls = self.hass.services.async_call.await_count
        for grid, ac in ((-3038, 3681), (-3037, 3682), (-3034, 3402), (-3024, 2841),
                         (-2817, 2841), (-2425, 2232), (-1994, 1616), (-1543, 1190),
                         (-1093, 765), (-629, 404), (-177, 29), (249, 25)):
            await self.sample(self.t+1, grid=grid, ac=ac, healthy=True, ack=0)
        end = self.p.final
        self.assertGreater(end["sale_tail_kwh"], .004)
        self.assertLess(end["sale_tail_kwh"], .008)
        self.assertAlmostEqual(end["sale_tail_eur"], end["sale_tail_kwh"]*.3147063, delta=.00001)
        self.assertAlmostEqual(end["session_kwh"], before["session_kwh"]+end["sale_tail_kwh"], delta=.00001)
        self.assertEqual(end["session_kwh"], end["progress_kwh"])
        self.assertEqual(end["sale_tail_status"], "complete")
        self.assertIsNone(self.p.job)
        self.assertEqual(calls, self.hass.services.async_call.await_count)

    async def test_old_wrong_and_untrusted_events_do_not_replace_live_reason(self):
        await self.call(**self.sell)
        self.t += 3
        message = "Externe sturing niet actief"
        for override in (dict(at=f.iso(self.t-4)), dict(requested_w=800),
                         dict(event="sale_handover"), dict(at=f.iso(self.t+1))):
            self.driver_event(**override)
            self.assertEqual(self.p.interruption(self.t, dict(problem=message)), message)
        self.driver_event(kind="private content")
        self.assertNotIn("private content", self.p.interruption(self.t, dict(problem=message)))
        self.driver_event()
        problem = "P1-vermogen ontbreekt of is te oud"
        self.assertEqual(self.p.interruption(self.t, dict(problem=problem)), problem)

    def test_control_problems_still_block_authorisation(self):
        p = self.boot_panel()
        for key, value, label in (("remote_active", "off", "Externe sturing"),
                                  ("input_boolean.vp_control_enabled", "off", "Hoofdschakelaar"),
                                  ("inverter_fault", "on", "storing")):
            old = self.states.get(key, "off")
            self.states[key] = value
            v = p.snapshot(self.t)
            self.assertFalse(v["healthy"])
            self.assertIn(label, v["problem"])
            self.states[key] = old
        for key, label in (("soc", "Acculading"), ("grid_power", "P1"), ("battery_power", "AC")):
            old, self.readings[key] = self.readings[key], None
            v = p.snapshot(self.t)
            self.assertFalse(v["healthy"])
            self.assertIn(label, v["problem"])
            self.readings[key] = old

    async def stop_export(self):
        await self.call(**self.sell)
        await self.sample(self.t)
        await self.sample(self.t+1)
        await self.call("stop")
        self.states["number.own"] = "0"
        self.v["ack"] = 0

    async def test_new_command_prevents_double_counting(self):
        await self.stop_export()
        await self.call(**self.sell)
        await self.sample(self.t+1, grid=-1600, ac=2300)
        self.assertEqual(self.p.final["sale_tail_kwh"], 0)
        self.assertEqual(self.p.final["sale_tail_status"], "incomplete")
        self.assertEqual(self.p.job["session_kwh"], 0)

    async def test_no_tail_for_pv_only_sale(self):
        await self.call(kind="sell", source="solar", minutes=2)
        await self.sample(self.t)
        await self.call("stop")
        self.assertNotIn("sale_tail_kwh", self.p.final)

    async def test_no_credit_for_plateau_or_later_export(self):
        await self.stop_export()
        for _ in range(18):
            await self.sample(self.t+1)
        await self.sample(self.t+1, grid=-1600, ac=2300)
        self.assertEqual(self.p.final["sale_tail_kwh"], 0)
        self.assertEqual(self.p.final["sale_tail_status"], "incomplete")

    async def test_no_ramp_without_previous_confirmation(self):
        self.v.update(ack=None)
        await self.stop_export()
        await self.sample(self.t+1, grid=-1700, ac=2010)
        self.assertEqual(self.p.final["sale_tail_status"], "incomplete")
        self.assertEqual(self.p.final["sale_tail_kwh"], 0)

    async def test_extra_house_demand_alone_does_not_prove_a_ramp(self):
        await self.stop_export()
        await self.sample(self.t+1, grid=-1700)
        await self.sample(self.t+1, grid=150)
        self.assertEqual(self.p.final["sale_tail_status"], "incomplete")
        self.assertEqual(self.p.final["sale_tail_kwh"], 0)

    async def test_quote_split_at_quarter_end_and_late_settlement(self):
        self.t = f.Q-2
        self.v.update(ta=self.t, tg=self.t, tc=self.t, sell=.10, grid=-3000, ac=3500)
        await self.stop_export()
        await self.sample(f.Q+1, grid=-1000, ac=1450, sell=None)
        await self.sample(f.Q+2, grid=0, ac=450, sell=None)
        self.assertEqual(self.p.final["sale_tail_status"], "pending")
        self.assertIsNone(self.p.final["amount_eur"])
        await self.sample(f.Q+3, sell=.30)
        self.assertEqual(self.p.final["sale_tail_status"], "complete")
        self.assertEqual(self.p.final["sale_tail_eur"], round((2500*.1+2000*.3)/3600000,5))
        self.assertEqual(self.p.final["session_eur"], round((5500*.1+2000*.3)/3600000,5))

    async def test_unrelated_export_and_stale_data_are_never_carried_forward(self):
        for changes in (dict(ack=-600), dict(ac=None), dict(grid=-3600), dict(tg=self.t+6),
                        dict(ta=self.t-10), dict(grid=None)):
            with self.subTest(changes=changes):
                self.v.update(ack=-3680, tc=self.t, ta=self.t, tg=self.t, ac=3681, grid=-3032)
                await self.stop_export()
                self.t += 1
                self.v.update(ta=self.t, tg=self.t)
                self.v.update(changes)
                self.v["tc"] = self.t
                await self.p.tick(None)
                self.assertEqual(self.p.final["sale_tail_status"], "incomplete")
                self.assertEqual(self.p.final["sale_tail_kwh"], 0)
