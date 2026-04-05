import json
import sys
import types
import unittest
from unittest.mock import AsyncMock

fake_session_manager_module = types.ModuleType("app.services.session_manager")
fake_session_manager_module.session_manager = types.SimpleNamespace()
sys.modules.setdefault("app.services.session_manager", fake_session_manager_module)

from app.api.websockets.control_ws import ControlWebSocket


class ControlWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_tap_to_device_service(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()

        await socket._handle_message(
            "session-1",
            device_service,
            json.dumps({"t": "tap", "x": 10, "y": 20}),
        )

        device_service.tap.assert_awaited_once_with(10, 20)

    async def test_routes_swipe_to_device_service(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()

        await socket._handle_message(
            "session-1",
            device_service,
            json.dumps({"t": "swipe", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "duration": 0.3}),
        )

        device_service.swipe.assert_awaited_once_with(10, 20, 30, 40, 0.3)

    async def test_routes_button_to_device_service(self):
        socket = ControlWebSocket()
        device_service = AsyncMock()

        await socket._handle_message(
            "session-1",
            device_service,
            json.dumps({"t": "button", "button": "home"}),
        )

        device_service.press_button.assert_awaited_once_with("home")
