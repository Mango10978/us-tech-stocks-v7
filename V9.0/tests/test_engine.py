import unittest
from engine.indicators import ema, rsi, atr, vwap, relative_volume
from engine.signals import size_position, evaluate_state, SignalState

class IndicatorTests(unittest.TestCase):
    def test_ema_seed_and_length(self):
        result = ema([1,2,3,4,5], 3)
        self.assertEqual(result[:2], [None, None])
        self.assertAlmostEqual(result[2], 2.0)
        self.assertEqual(len(result), 5)

    def test_rsi_uptrend(self):
        result = rsi(list(range(1, 20)), 14)
        self.assertAlmostEqual(result[-1], 100.0)

    def test_atr_constant_range(self):
        close = [10.0] * 20
        result = atr([11.0]*20, [9.0]*20, close, 14)
        self.assertAlmostEqual(result[-1], 2.0)

    def test_vwap(self):
        self.assertAlmostEqual(vwap([11,12],[9,10],[10,11],[100,300]), 10.75)

    def test_rvol(self):
        self.assertAlmostEqual(relative_volume([10]*20+[20], 20), 2.0)

class RiskTests(unittest.TestCase):
    def test_position_size(self):
        plan = size_position(10000, .01, 100, 98, 106)
        self.assertEqual(plan.shares, 50)
        self.assertEqual(plan.risk_dollars, 100)
        self.assertEqual(plan.reward_risk, 3.0)

    def test_reject_bad_risk(self):
        with self.assertRaises(ValueError):
            size_position(10000, .1, 100, 98, 106)

    def test_after_hours_pending(self):
        state = evaluate_state(price=105, trigger=104, stop=99, data_age_seconds=5,
            max_age_seconds=60, session="after_hours")
        self.assertEqual(state, SignalState.TRIGGERED_PENDING_CONFIRMATION)

    def test_stale_data(self):
        state = evaluate_state(price=105, trigger=104, stop=99, data_age_seconds=500,
            max_age_seconds=60, session="regular")
        self.assertEqual(state, SignalState.STALE)

if __FILENAME__ == "__main__":
    unittest.main()
