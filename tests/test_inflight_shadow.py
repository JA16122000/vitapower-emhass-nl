"""The early-discharge alternative is a read-only counterfactual, never a writer."""

import io
import itertools
import json
import unittest

from run_inflight_shadow import replay, shadow_advice
from test_control import as_function, control_template


def example():
    # Synthetic seconds relative to the beginning of a stable session.
    return dict(
        band="economic_house", normal_w=-600, ceiling_w=1800, grid_w=1300, ac_w=370,
        fb=dict(shadow_ok=True, remote=True, session_at=5, from_w=-300, previous=-600,
                accepted=-600, command_at=10, accepted_at=10.1, ack_at=10.1,
                meter_at=12, ac_at=12.1, now_s=12.3),
        prior=dict(meter_at=11, ac_at=11.2, grid_w=1350, ac_w=330, command_at=10, previous=-600),
    )


class InflightShadowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        module = control_template()
        cls.observe = staticmethod(shadow_advice())
        cls.normal = staticmethod(as_function(module.discharge_request))

    def test_isolated_advice_leaves_production_result_and_inputs_unchanged(self):
        frame = example()
        fb = frame["fb"]
        for band in ("economic_house", "high", "nom"):
            frame["band"] = band
            original = json.dumps(frame)
            for _ in range(2):
                # The actual advice still holds the ongoing request.
                self.assertEqual(self.normal(1670, 1800, 1300, 370, fb,
                                             observe_rise=True, physical_grid=1300), 600)
                self.assertEqual(self.observe(**frame), dict(
                    candidate_w=-1050, reason="sustained_unserved_import"))
                self.assertEqual(json.dumps(frame), original)

    def test_two_samples_no_chaining_or_double_credit(self):
        frame = example()
        # A further rise in AC alone must not increase the candidate.
        for ac in (300, 400, 550):
            frame["ac_w"] = ac
            self.assertEqual(self.observe(**frame)["candidate_w"], -1050)
        # Import is fully explained by the old request still ramping.
        frame["prior"]["grid_w"] = 300
        self.assertIsNone(self.observe(**frame))
        # A single large report does not suffice in either order.
        frame["prior"]["grid_w"], frame["grid_w"] = 1300, 300
        self.assertIsNone(self.observe(**frame))
        # A new command with the same power still invalidates the pair.
        frame["grid_w"] = 1300
        frame["prior"]["command_at"] = 9
        self.assertIsNone(self.observe(**frame))

    def test_limits_hold_including_noninteger_ceiling_and_quantisation(self):
        frame = example()
        for grid in (0, 300, 599, 600, 650, 1149, 1300, 1950, 4500):
            frame["prior"]["grid_w"] = frame["grid_w"] = grid
            for cap in (590, 600, 699, 700, 733.19, 1100, 2300, 3680):
                with self.subTest(grid=grid, cap=cap):
                    frame["ceiling_w"] = cap
                    result = self.observe(**frame)
                    if cap < 700 or grid < 600:
                        self.assertIsNone(result)
                        continue
                    proposed = -result["candidate_w"]
                    self.assertLessEqual(proposed, min(1100, cap, 600+(grid-400)/2))
                    self.assertGreaterEqual(proposed, 700)
                    self.assertEqual(proposed % 10, 0)

    def test_sustained_demand_across_delayed_p1_and_lagging_physical_response(self):
        # A sustained step only. A later load drop is not predictable from
        # these two pairs, so this cannot establish safety for a live writer.
        cases = itertools.product(
            (0, 0.7, 1.3, 2.7, 3.2), (1, 1.7, 2.3, 3), (250, 500),
            (100, 200, 600, 1000), (0, 100, 400), (0, 150, 300, 600, 1100, 1500),
        )
        recommendations = 0
        for lag, delay, slew, rise, base, residual in cases:
            frame = example()
            request = base + rise
            demand = request + residual

            def output(t):
                return base + min(rise, max(0, t-delay)*slew)

            frame["prior"].update(ac_w=output(1.2), grid_w=demand-output(1-lag),
                                  previous=-request)
            frame["fb"].update(previous=-request, accepted=-request, from_w=-base)
            frame.update(grid_w=demand-output(2-lag), ac_w=output(2.1),
                         normal_w=-request, ceiling_w=3680)
            alt = self.observe(**frame)
            if alt:
                recommendations += 1
                target = -alt["candidate_w"]
                self.assertGreaterEqual(target, request+100)
                self.assertLessEqual(target, min(request+500, demand-100, 3680))
        self.assertGreater(recommendations, 0)

    def test_reject_stale_mixed_unacknowledged_missing_or_non_house_input(self):
        for section, cases in (
            (None, dict(
                band=("sale", "low", "peak", "economic_charge", "manual_charge", "middle", None),
                normal_w=(-590, -610, 0, 500), ceiling_w=(0, 3681),
                ac_w=(-1, 200, 555, 1000), grid_w=(-20, 0, 950, 20001))),
            ("fb", dict(
                remote=(False, 1), shadow_ok=(False, 1), session_at=(0, 10, 11),
                from_w=(10, -510, -700, -323), accepted=(-590, 0, 600),
                previous=(-590, 0, 600), command_at=(5, 11, 12.5),
                accepted_at=(9.9, 11, 12.4), ack_at=(9.9, 12.4),
                meter_at=(11, 11.1, 12.4), ac_at=(11.2, 11.3, 12.4), now_s=(9, 12, 14))),
            ("prior", dict(
                meter_at=(9, 10.1, 11.6, 12), ac_at=(9, 10.1, 11.7, 12.1),
                previous=(-640, 100), command_at=(9.99,), ac_w=(-2, 180, 500, 555),
                grid_w=(0, 1401, 22000))),
        ):
            for key, values in cases.items():
                for bad in values:
                    frame = example()
                    (frame if section is None else frame[section])[key] = bad
                    with self.subTest(section=section, key=key, bad=bad):
                        self.assertIsNone(self.observe(**frame))
        for section in (None, "fb", "prior"):
            for key in example() if section is None else example()[section]:
                for bad in (None, [], {}, "unknown", float("nan"), float("inf"), False):
                    frame = example()
                    mapping = frame if section is None else frame[section]
                    mapping[key] = bad
                    with self.subTest(section=section, key=key, bad=bad):
                        self.assertIsNone(self.observe(**frame))
                    if section is not None:
                        del mapping[key]
                        self.assertIsNone(self.observe(**frame))

    def test_jsonl_no_history_between_rows(self):
        valid = json.dumps(example())
        output = io.StringIO()
        replay([valid, "bad", "null", "{}", valid.replace("1300", "NaN"),
                json.dumps(dict(example(), returns=True)), valid], output)
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[1:-1], [None] * 5)
        self.assertEqual(rows[0], rows[-1])
        self.assertEqual(rows[-1]["candidate_w"], -1050)
