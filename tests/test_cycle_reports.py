"""Keep repeated reports, reject actual gaps, never substitute counters."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import test_cycle as base


class Reports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base.Efficiency.setUpClass()

    def setUp(self):
        f = self.f = base.Efficiency()
        f.setUp()
        with patch.object(f.mod,'async_track_state_report_event') as observe:
            obj = self.obj = f.fast_discharge()
            observe.assert_called_once_with(f.hass, f.ids[0], obj._reported_ac)
        self.event = SimpleNamespace(data={'entity_id':f.ids[0]})

    def test_same_power_real_new_timestamp(self):
        f, o = self.f,self.obj
        start=f.now
        for tick in (1.9,3.046):
            f.now=start+tick
            f.fast_sample(1000,100)
            o._reported_ac(self.event)
            o._refresh(None)
        self.assertAlmostEqual(o._meter._out_ws,6646,places=2)
        self.assertEqual(o._meter.status,"measuring")
        self.assertIsNone(o.native_value)

    def test_actual_gap_or_wrong_entity_is_not_bridged(self):
        f,o = self.f,self.obj
        f.now+=1.9
        f.fast_sample(1000,100)
        o._reported_ac(SimpleNamespace(data={'entity_id':f.ids[1]}))
        f.now+=1.146
        f.fast_sample(1000,100)
        o._reported_ac(self.event)
        self.assertEqual(o._last_gap["reason"],"ac_gap")
        self.assertIsNone(o.native_value)
