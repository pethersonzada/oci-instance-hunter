import unittest
from types import SimpleNamespace
from hunter import A1, MICRO, Profile, profiles, eligible, classify, delay


class HunterRules(unittest.TestCase):
    def test_arm_priority(self):
        self.assertEqual([(p.cores, p.memory) for p in profiles()], [(2, 12), (1, 6), (1, 4)])
        self.assertEqual(profiles(True)[-1].shape, MICRO)

    def test_free_limits(self):
        self.assertTrue(eligible(Profile(A1, 2, 12), 0, 0, 1, 50))
        self.assertFalse(eligible(Profile(A1, 2, 12), 1, 0, 0, 50))
        self.assertFalse(eligible(Profile(A1, 1, 6), 0, 8, 0, 50))
        self.assertFalse(eligible(Profile(A1, 1, 4), 0, 0, 0, 151))
        self.assertFalse(eligible(Profile(MICRO, 1, 1), 0, 0, 2, 50))

    def test_errors(self):
        self.assertEqual(classify(SimpleNamespace(status=500, code="InternalError", message="Out of host capacity.")), "capacity")
        self.assertEqual(classify(SimpleNamespace(status=429, code="TooManyRequests", message="")), "throttle")
        self.assertEqual(classify(SimpleNamespace(status=400, code="LimitExceeded", message="")), "quota")
        self.assertEqual(classify(SimpleNamespace(status=503, code="InternalError", message="Unknown")), "fatal")

    def test_backoff(self):
        self.assertEqual(delay("capacity", 0, 90), 90)
        self.assertGreater(delay("throttle", 3, 90), delay("throttle", 1, 90))
        self.assertGreaterEqual(delay("throttle", 1, 90, 1200), 1200)


if __name__ == "__main__":
    unittest.main()
