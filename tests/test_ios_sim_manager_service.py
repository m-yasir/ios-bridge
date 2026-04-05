import unittest
from unittest.mock import Mock, call, patch

from app.services.ios_sim_manager_service import iOSSimulatorManager


class IOSSimulatorManagerTests(unittest.TestCase):
    def test_boot_simulator_waits_for_bootstatus_before_opening_simulator(self):
        manager = object.__new__(iOSSimulatorManager)
        manager._run_command = Mock(side_effect=[(True, ""), (True, "")])

        with patch("app.services.ios_sim_manager_service.subprocess.Popen") as popen:
            result = manager._boot_simulator("udid-1")

        self.assertTrue(result)
        self.assertEqual(
            manager._run_command.call_args_list,
            [
                call(["xcrun", "simctl", "boot", "udid-1"]),
                call(["xcrun", "simctl", "bootstatus", "udid-1", "-b"]),
            ],
        )
        popen.assert_called_once_with(
            ["open", "-a", "Simulator", "--args", "-CurrentDeviceUDID", "udid-1"]
        )
