import importlib
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


@dataclass
class SimulatorDevice:
    name: str
    identifier: str
    runtime: str
    state: str
    udid: str


@dataclass
class InstalledApp:
    bundle_id: str
    app_name: str
    app_path: str
    installed_at: float
    app_type: str = "user"


@dataclass
class SimulatorSession:
    session_id: str
    device: SimulatorDevice
    udid: str
    device_type: str
    ios_version: str
    created_at: float
    pid: int | None = None
    installed_apps: dict[str, InstalledApp] = field(default_factory=dict)


class FakeIOSSimulatorManager:
    def __init__(self):
        self.active_sessions = {}

    def _run_command(self, _command):
        return True, '{"devices": {}}'

    def _get_simulator_pid(self, _udid):
        return None

    def list_available_configurations(self):
        return {"device_types": [], "ios_versions": []}

    def start_simulator(self, _device_type, _ios_version):
        raise NotImplementedError

    def kill_simulator(self, session_id):
        self.active_sessions.pop(session_id, None)
        return True


fake_app_installation_service = types.ModuleType("app.services.app_installation_service")
fake_app_installation_service.NativeBridgeInstaller = object
fake_ios_app_analyzer_service = types.ModuleType("app.services.ios_app_analyzer_service")
fake_ios_app_analyzer_service.AppInfo = object
fake_ios_manager_service = types.ModuleType("app.services.ios_sim_manager_service")
fake_ios_manager_service.iOSSimulatorManager = FakeIOSSimulatorManager
fake_ios_manager_service.SimulatorSession = SimulatorSession
fake_ios_manager_service.SimulatorDevice = SimulatorDevice
fake_ios_manager_service.InstalledApp = InstalledApp

_original_modules = {
    "app.services.app_installation_service": sys.modules.get(
        "app.services.app_installation_service"
    ),
    "app.services.ios_app_analyzer_service": sys.modules.get(
        "app.services.ios_app_analyzer_service"
    ),
    "app.services.ios_sim_manager_service": sys.modules.get(
        "app.services.ios_sim_manager_service"
    ),
}

try:
    sys.modules["app.services.app_installation_service"] = fake_app_installation_service
    sys.modules["app.services.ios_app_analyzer_service"] = fake_ios_app_analyzer_service
    sys.modules["app.services.ios_sim_manager_service"] = fake_ios_manager_service

    sys.modules.pop("app.services.session_manager", None)
    session_manager_module = importlib.import_module("app.services.session_manager")
    SessionManager = session_manager_module.SessionManager
finally:
    for module_name, original_module in _original_modules.items():
        if original_module is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = original_module


class SessionManagerCreateSessionTests(unittest.IsolatedAsyncioTestCase):
    def _make_manager(self) -> SessionManager:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        manager = SessionManager(storage_dir=temp_dir.name)
        manager._save_sessions = Mock()
        return manager

    @staticmethod
    def _make_session() -> SimulatorSession:
        return SimulatorSession(
            session_id="session-1",
            device=SimulatorDevice(
                name="sim_session-1_iPhone_15",
                identifier="udid-1",
                runtime="runtime-1",
                state="Booted",
                udid="udid-1",
            ),
            udid="udid-1",
            device_type="iPhone 15",
            ios_version="18.0",
            created_at=123.0,
            pid=456,
        )

    async def test_create_session_prewarms_wda_before_persisting(self):
        manager = self._make_manager()
        session = self._make_session()
        manager.ios_manager.start_simulator = Mock(return_value="session-1")
        manager.ios_manager.active_sessions["session-1"] = session

        wda_service = types.SimpleNamespace(ensure_ready=AsyncMock())
        fake_resource_manager_module = types.ModuleType("app.services.resource_manager")
        fake_resource_manager_module.resource_manager = types.SimpleNamespace(
            get_wda_service=AsyncMock(return_value=wda_service),
            release_wda_service=AsyncMock(),
        )

        with patch.dict(sys.modules, {"app.services.resource_manager": fake_resource_manager_module}):
            session_id = await manager.create_session("iPhone 15", "18.0")

        self.assertEqual(session_id, "session-1")
        self.assertIs(manager.active_sessions["session-1"], session)
        fake_resource_manager_module.resource_manager.get_wda_service.assert_awaited_once_with(
            "udid-1", "session_create_session-1"
        )
        wda_service.ensure_ready.assert_awaited_once()
        fake_resource_manager_module.resource_manager.release_wda_service.assert_awaited_once_with(
            "udid-1", "session_create_session-1"
        )
        manager._save_sessions.assert_called_once()

    async def test_create_session_cleans_up_when_wda_prewarm_fails(self):
        manager = self._make_manager()
        session = self._make_session()
        manager.ios_manager.start_simulator = Mock(return_value="session-1")
        manager.ios_manager.active_sessions["session-1"] = session

        wda_service = types.SimpleNamespace(
            ensure_ready=AsyncMock(side_effect=RuntimeError("wda failed"))
        )
        fake_resource_manager_module = types.ModuleType("app.services.resource_manager")
        fake_resource_manager_module.resource_manager = types.SimpleNamespace(
            get_wda_service=AsyncMock(return_value=wda_service),
            release_wda_service=AsyncMock(),
        )

        def cleanup_failed_session(session_id: str) -> bool:
            manager.active_sessions.pop(session_id, None)
            manager.ios_manager.active_sessions.pop(session_id, None)
            return True

        manager.delete_session = Mock(side_effect=cleanup_failed_session)

        with patch.dict(sys.modules, {"app.services.resource_manager": fake_resource_manager_module}):
            with self.assertRaisesRegex(RuntimeError, "wda failed"):
                await manager.create_session("iPhone 15", "18.0")

        manager.delete_session.assert_called_once_with("session-1")
        fake_resource_manager_module.resource_manager.release_wda_service.assert_awaited_once_with(
            "udid-1", "session_create_session-1"
        )
        manager._save_sessions.assert_not_called()
        self.assertNotIn("session-1", manager.active_sessions)
