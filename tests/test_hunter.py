import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import oci
from hunter import A1, MICRO, Hunter, Profile, profiles, remaining_profiles, eligible, classify, delay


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

    def test_remaining_after_micro(self):
        result = remaining_profiles((0, 0, 2, 100))
        self.assertEqual(result[0], Profile(A1, 2, 12))
        self.assertFalse(any(p.shape == MICRO for p in result))

    def test_remaining_after_full_arm(self):
        self.assertEqual(remaining_profiles((2, 12, 1, 100)), [Profile(MICRO, 1, 1)])

    def test_remaining_after_partial_arm(self):
        self.assertEqual(remaining_profiles((1, 4, 2, 150))[0], Profile(A1, 1, 8))
        self.assertEqual(remaining_profiles((1, 6, 2, 150))[0], Profile(A1, 1, 6))

    def test_storage_and_full_quota(self):
        self.assertEqual(remaining_profiles((0, 0, 1, 151)), [])
        self.assertEqual(remaining_profiles((2, 12, 2, 150)), [])
        self.assertTrue(all(eligible(p, 1, 4, 1, 100)
                            for p in remaining_profiles((1, 4, 1, 100))))

    @patch("hunter.time.sleep")
    def test_run_continues_after_success(self, sleep):
        h = Hunter.__new__(Hunter)
        h.runtime = 120
        h.minimum = 90
        h.allow_micro = True
        h.setup = Mock()
        h.target_ads = ["AD-1"]
        h.images = {A1: "arm-image", MICRO: "micro-image"}
        h.available_shapes = {"AD-1": {A1, MICRO}}
        h.inventory = Mock(side_effect=[
            ({"existing"}, (0, 0, 1, 50)),
            ({"existing", "arm"}, (2, 12, 1, 100)),
            ({"existing", "arm", "amd"}, (2, 12, 2, 150)),
        ])
        h.launch = Mock(side_effect=[SimpleNamespace(id="arm"), SimpleNamespace(id="amd")])
        h.compute = Mock()
        h.compute.get_instance.return_value.data.lifecycle_state = "RUNNING"
        self.assertEqual(h.run(), 0)
        self.assertEqual([c.args[0].shape for c in h.launch.call_args_list], [A1, MICRO])
        self.assertEqual(h.inventory.call_count, 3)

    @patch("hunter.time.sleep")
    def test_run_waits_for_inventory_reconciliation(self, sleep):
        h = Hunter.__new__(Hunter)
        h.runtime = 120
        h.minimum = 90
        h.allow_micro = True
        h.setup = Mock()
        h.target_ads = ["AD-1"]
        h.images = {A1: "arm-image", MICRO: "micro-image"}
        h.available_shapes = {"AD-1": {A1, MICRO}}
        h.inventory = Mock(side_effect=[
            ({"existing"}, (0, 0, 1, 50)),
            ({"existing", "arm"}, (2, 12, 1, 50)),
        ])
        h.launch = Mock(return_value=SimpleNamespace(id="arm"))
        h.compute = Mock()
        h.compute.get_instance.return_value.data.lifecycle_state = "RUNNING"
        self.assertEqual(h.run(), 2)
        self.assertEqual(h.launch.call_count, 1)

    @patch("hunter.time.sleep")
    @patch("hunter.time.monotonic", side_effect=[0, 0, 0, 0, 120, 120])
    def test_capacity_exhaustion_finishes_successfully(self, monotonic, sleep):
        h = Hunter.__new__(Hunter)
        h.runtime = 120
        h.minimum = 90
        h.allow_micro = True
        h.setup = Mock()
        h.target_ads = ["AD-1"]
        h.images = {A1: "arm-image"}
        h.available_shapes = {"AD-1": {A1}}
        h.inventory = Mock(return_value=(set(), (0, 0, 0, 0)))
        h.launch = Mock(side_effect=oci.exceptions.ServiceError(
            500, "InternalError", {}, "Out of host capacity."))
        h.compute = Mock()
        self.assertEqual(h.run(), 0)
        h.launch.assert_called_once()
        h.compute.get_instance.assert_not_called()

    @patch("hunter.time.monotonic", return_value=0)
    def test_fatal_launch_error_still_fails(self, monotonic):
        h = Hunter.__new__(Hunter)
        h.runtime = 120
        h.minimum = 90
        h.allow_micro = True
        h.setup = Mock()
        h.target_ads = ["AD-1"]
        h.images = {A1: "arm-image"}
        h.available_shapes = {"AD-1": {A1}}
        h.inventory = Mock(return_value=(set(), (0, 0, 0, 0)))
        h.launch = Mock(side_effect=oci.exceptions.ServiceError(
            401, "NotAuthenticated", {}, "Authentication failed."))
        h.compute = Mock()
        self.assertEqual(h.run(), 1)
        h.launch.assert_called_once()
        h.compute.get_instance.assert_not_called()

    @patch("hunter.all_rows", side_effect=lambda method, *args, **kwargs: method(*args, **kwargs))
    def test_inventory_volume_keyword_only(self, all_rows):
        h = Hunter.__new__(Hunter)
        h.root = h.compartment = "root"
        h.ads = ["AD-1"]
        h.allow_micro = True
        h.identity = Mock()
        h.identity.list_compartments.return_value = []
        h.compute = Mock()
        h.compute.list_instances.return_value = [
            SimpleNamespace(id="existing", lifecycle_state="RUNNING", shape=MICRO)
        ]
        h.storage = Mock()
        def volumes(*, compartment_id):
            return [SimpleNamespace(id="vol", lifecycle_state="AVAILABLE", size_in_gbs=50)]
        h.storage.list_volumes.side_effect = volumes
        h.storage.list_boot_volumes.return_value = []
        h.limits = Mock()
        h.limits.get_resource_availability.return_value.data = SimpleNamespace(
            fractional_usage=0, used=0)
        self.assertEqual(h.inventory(), ({"existing"}, (0, 0, 1, 50)))
        h.storage.list_volumes.assert_called_once_with(compartment_id="root")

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
