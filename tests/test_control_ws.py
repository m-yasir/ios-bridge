import json
import sys
import types
import unittest
from unittest.mock import AsyncMock

fake_session_manager_module = types.ModuleType("app.services.session_manager")
fake_session_manager_module.session_manager = types.SimpleNamespace()
sys.modules.setdefault("app.services.session_manager", fake_session_manager_module)

fake_resource_manager_module = types.ModuleType("app.services.resource_manager")
fake_resource_manager_module.resource_manager = types.SimpleNamespace(
    get_wda_service=AsyncMock(),
    release_wda_service=AsyncMock(),
)
sys.modules.setdefault("app.services.resource_manager", fake_resource_manager_module)

from app.api.websockets.control_ws import ControlWebSocket


class ControlWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_default_tap_to_idb_device_service(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()

        await socket._handle_message(
            "session-1",
            "udid-1",
            device_service,
            json.dumps({"t": "tap", "x": 10, "y": 20}),
        )

        device_service.tap.assert_awaited_once_with(10, 20)

    async def test_routes_native_tap_to_wda_service(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()
        wda_service = AsyncMock()
        socket._get_wda_service = AsyncMock(return_value=wda_service)

        await socket._handle_message(
            "session-1",
            "udid-1",
            device_service,
            json.dumps({"t": "tap", "x": 15, "y": 25, "input_backend": "wda"}),
        )

        socket._get_wda_service.assert_awaited_once_with("session-1", "udid-1")
        wda_service.tap.assert_awaited_once_with(15, 25)
        device_service.tap.assert_not_called()

    async def test_routes_native_home_button_to_wda(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()
        wda_service = AsyncMock()
        socket._get_wda_service = AsyncMock(return_value=wda_service)

        await socket._handle_message(
            "session-1",
            "udid-1",
            device_service,
            json.dumps({"t": "button", "button": "home", "input_backend": "wda"}),
        )

        wda_service.press_home.assert_awaited_once()
        device_service.press_button.assert_not_called()
