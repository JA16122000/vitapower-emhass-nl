"""Replay sale checks and diagnostics against the real panel, without HA I/O."""
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_bediening as fixture


COOK = "input_text.vp_kookstatus"
POLICY = "input_select.vp_netverkoop"
SENSOR = "binary_sensor.koken"
SELL = dict(kind="sell", source="surplus", minutes=5, power_w=500)


class Sales(unittest.IsolatedAsyncioTestCase):
    call = fixture.PanelTest.call
    change = fixture.PanelTest.change

    def setUp(self):
        fixture.PanelTest.setUp(self)
        self.v.update(soc=100, sale_floor=72.34, available=2.04, grid=0, ac=410)
        self.entities = {}
        self.hass.states.get.side_effect = self.entities.get
        self.p.entity = self.b.Panel.entity.__get__(self.p)

    def publish(self):
        self.p.publish(self.t, self.v)
        return self.hass.states.async_set.call_args.args[2]

    def cooker(self, state, age=300, restored=False):
        self.states[COOK] = SENSOR
        self.entities[SENSOR] = SimpleNamespace(
            state=state, last_changed=datetime.fromtimestamp(self.t-age, UTC),
            attributes={"restored": restored})

    async def test_unknown_does_not_interrupt_house_support_or_authorize_any_source(self):
        self.states[COOK] = "unknown"
        before = self.publish()
        self.assertTrue(before["sale_ok"])
        self.assertIn("Geen kooksensor gebruiken", before["sale_block"])
        for index, source in enumerate(("surplus", "solar", "fixed", "max"), start=1):
            self.t += 1
            data = dict(SELL, source=source, override=source in ("fixed","max"))
            publications = self.hass.states.async_set.call_count
            with self.assertRaises(RuntimeError) as caught:
                await self.call(**data)
            self.assertEqual(str(caught.exception), before["sale_block"])
            self.assertEqual(self.hass.states.async_set.call_count, publications)
            self.assertEqual(self.mode, "Automatisch")
            self.assertIsNone(self.p.job)
            attrs = self.publish()
            log = attrs["sale_attempts"]
            self.assertEqual((log["count"], log["accepted"], log["rejected"]), (index, 0, index))
            self.assertEqual(log["last_rejected"], log["last"])
            self.assertEqual(log["last"], dict(at_ts=self.t, accepted=False, reason=before["sale_block"],
                                               source=source))
            self.assertFalse(attrs["active"])
            self.assertEqual(attrs["recovery_w"], before["recovery_w"])
        self.assertEqual(before["sale_attempts"]["count"], 0)
        self.hass.services.async_call.assert_not_awaited()

    async def test_confirmed_absence_allows_sale_and_keeps_refusal_detail(self):
        self.states[COOK] = "unknown"
        with self.assertRaises(RuntimeError):
            await self.call(**SELL)
        self.states[COOK] = ""
        self.assertEqual(self.publish()["sale_block"], "")
        self.t += 1
        await self.call(**SELL)
        self.assertEqual(self.mode, "Verkopen")
        self.assertEqual(self.p.job["target_pct"], 72.4)
        self.assertEqual(self.p.job["progress_kwh"], 0)
        stats = self.publish()["sale_attempts"]
        self.assertEqual((stats["count"], stats["accepted"], stats["rejected"]), (2, 1, 1))
        self.assertEqual(stats["last"]["at_ts"], self.t)
        self.assertTrue(stats["last"]["accepted"])
        self.assertFalse(stats["last_rejected"]["accepted"])
        self.assertEqual(stats["last_rejected"]["at_ts"], self.t-1)
        await self.call(action="stop")
        self.assertEqual(self.mode, "Automatisch")
        self.assertEqual(self.publish()["sale_attempts"], stats)
        fresh = self.b.Panel(self.hass, self.p.entry)
        self.assertEqual(fresh.sale_attempts["count"], 0)
        self.assertIsNone(fresh.job)

    async def test_bad_helper_or_missing_sensor_is_not_an_opt_out(self):
        for value in (None, "unavailable", "  ", "sensor.koken", "binary_sensor.invalid name", SENSOR):
            with self.subTest(value=value):
                self.states[COOK] = value
                attrs = self.publish()
                self.assertTrue(attrs["sale_block"])
                self.assertNotIn("Geen kooksensor gebruiken", attrs["sale_block"])
                with self.assertRaises(RuntimeError):
                    await self.call(**SELL)
        self.hass.services.async_call.assert_not_awaited()

    async def test_connected_sensor_must_be_live_and_off_for_five_minutes(self):
        for state, age, restored in (("off", 500, True), ("unavailable", 501, False),
                                      ("unknown", 600, False), ("on", 901, False),
                                      ("off", -1, False), ("off", 299.99, False)):
            with self.subTest(state=state, age=age):
                self.cooker(state, age=age, restored=restored)
                with self.assertRaises(RuntimeError) as caught:
                    await self.call(**SELL)
                self.assertEqual(str(caught.exception), self.publish()["sale_block"])
        self.cooker("off", age=300)
        self.assertEqual(self.publish()["sale_block"], "")
        await self.call(**SELL)
        self.assertEqual(self.mode, "Verkopen")
        self.cooker("unavailable")
        await self.p.tick(None)
        self.assertIsNone(self.p.job)
        self.assertEqual(self.mode, "Automatisch")
        self.assertIn("niet beschikbaar", self.p.final["reason"])

    async def test_plan_policy_health_ev_and_solar_are_distinct(self):
        for policy in ("Uit", "unknown", "unavailable", None):
            with patch.dict(self.states, {POLICY:policy}):
                self.assertIn("Netverkoop", self.publish()["sale_block"])
                with self.assertRaises(RuntimeError):
                    await self.call(**SELL)
        with patch.dict(self.states, {POLICY:"Automatisch na koken", COOK:"unknown"}):
            self.assertIn("Alleen met knop", self.publish()["sale_block"])
        with patch.dict(self.v, rows=[]):
            for src in ("surplus", "solar"):
                with self.assertRaisesRegex(RuntimeError, "actueel"):
                    await self.call(**dict(SELL, source=src))
            self.assertIn("actueel", self.publish()["sale_solar_block"])
        with patch.dict(self.v, healthy=False):
            self.assertEqual(self.publish()["sale_block"], self.b.CONTROL_BLOCK)
            with self.assertRaises(RuntimeError):
                await self.call(**SELL)
        with patch.object(self.p, "ev", Mock()), patch.object(self.p, "ev_status", return_value=(0, "EV")):
            self.assertEqual(self.publish()["sale_block"], self.b.EV_BLOCK)
            with self.assertRaises(RuntimeError):
                await self.call(**SELL)
        self.hass.services.async_call.assert_not_awaited()
        self.v.update(rows=[dict(lookahead=False)], sale_floor=None, available=0)
        attrs = self.publish()
        self.assertFalse(attrs["sale_ok"])
        self.assertEqual(attrs["sale_solar_block"], "")
        self.assertIn("Vooruit plannen", attrs["sale_block"])
        await self.call(kind="sell", source="solar", minutes=3)
        self.assertEqual(self.mode, "Verkopen")

    async def test_invalid_attempt_cannot_replace_active_job_or_renew_its_heartbeat(self):
        self.v.update(soc=50)
        await self.call(kind="charge", source="mixed", minutes=5)
        original = dict(self.p.job)
        self.hass.states.async_set.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "gewijzigd"):
            await self.call(**SELL, command_id="other")
        with self.assertRaisesRegex(RuntimeError, "rendabele"):
            await self.call(**SELL, command_id=original["id"])
        self.assertEqual(self.mode, "Laden")
        self.assertEqual(self.p.job, original)
        self.hass.states.async_set.assert_not_called()
        self.hass.services.async_call.assert_awaited_once()
        self.assertEqual(self.publish()["sale_attempts"]["rejected"], 2)

    async def test_unconfirmed_mode_is_not_counted_as_accepted(self):
        self.hass.services.async_call.side_effect = RuntimeError("not confirmed")
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            await self.call(**SELL)
        stats = self.publish()["sale_attempts"]
        self.assertEqual((stats["count"], stats["accepted"], stats["rejected"]), (1, 0, 1))
        self.assertEqual(self.mode, "Automatisch")
        self.assertTrue(self.p.job is None or self.p.job["until_ts"] == 0)

