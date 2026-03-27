import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.services.wda_service import SimulatorWDAService, WDAHTTPError


class WDAServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_tap_builds_w3c_actions_payload(self):
        service = SimulatorWDAService("udid-1")
        service.ensure_ready = AsyncMock()
        service._perform_actions = AsyncMock()

        await service.tap(10, 20)

        service._perform_actions.assert_awaited_once_with(
            {
                "actions": [
                    {
                        "type": "pointer",
                        "id": "finger1",
                        "parameters": {"pointerType": "touch"},
                        "actions": [
                            {"type": "pointerMove", "duration": 0, "x": 10, "y": 20},
                            {"type": "pointerDown", "button": 0},
                            {"type": "pointerUp", "button": 0},
                        ],
                    }
                ]
            }
        )

    async def test_swipe_builds_w3c_actions_payload(self):
        service = SimulatorWDAService("udid-1")
        service.ensure_ready = AsyncMock()
        service._perform_actions = AsyncMock()

        await service.swipe(1, 2, 30, 40, 0.3)

        service._perform_actions.assert_awaited_once_with(
            {
                "actions": [
                    {
                        "type": "pointer",
                        "id": "finger1",
                        "parameters": {"pointerType": "touch"},
                        "actions": [
                            {"type": "pointerMove", "duration": 0, "x": 1, "y": 2},
                            {"type": "pointerDown", "button": 0},
                            {"type": "pause", "duration": 50},
                            {"type": "pointerMove", "duration": 300, "x": 30, "y": 40},
                            {"type": "pointerUp", "button": 0},
                        ],
                    }
                ]
            }
        )

    async def test_input_text_targets_active_element_value_endpoint(self):
        service = SimulatorWDAService("udid-1")
        service.session_id = "session-1"
        service.ensure_ready = AsyncMock()
        service._get_active_element_id = AsyncMock(return_value="element-1")
        service._request_json = AsyncMock(return_value={})

        await service.input_text("hi")

        service._request_json.assert_awaited_once_with(
            "POST",
            "/session/session-1/element/element-1/value",
            {"text": "hi", "value": ["h", "i"]},
            retry_on_invalid_session=True,
        )

    async def test_press_home_uses_wda_homescreen_endpoint(self):
        service = SimulatorWDAService("udid-1")
        service.ensure_ready = AsyncMock()
        service._request_json = AsyncMock(return_value={})

        await service.press_home()

        service._request_json.assert_awaited_once_with(
            "POST",
            "/wda/homescreen",
            {},
            retry_on_invalid_session=False,
        )

    async def test_request_json_retries_with_new_session_path(self):
        service = SimulatorWDAService("udid-1")
        service.session_id = "old-session"

        def ensure_ready(_force_restart: bool):
            service.session_id = "new-session"

        with patch.object(
            service,
            "_request_json_blocking",
            side_effect=[WDAHTTPError(404, "invalid session id"), {"value": "ok"}],
        ) as request_blocking:
            with patch.object(service, "_ensure_ready_blocking", side_effect=ensure_ready):
                result = await service._request_json(
                    "POST",
                    "/session/old-session/actions",
                    {"actions": []},
                )

        self.assertEqual(result, {"value": "ok"})
        self.assertEqual(request_blocking.call_args_list[1].args[1], "/session/new-session/actions")

    def test_ensure_ready_reuses_existing_running_wda_process(self):
        service = SimulatorWDAService("udid-1")
        service.port = 8101
        service.session_id = "session-1"
        service.process = Mock()
        service.process.poll.return_value = None

        with patch.object(service, "_wait_for_status") as wait_for_status:
            with patch.object(service, "_build_wda") as build_wda:
                with patch.object(service, "_install_wda") as install_wda:
                    with patch.object(service, "_start_wda_process") as start_wda_process:
                        service._ensure_ready_blocking(False)

        wait_for_status.assert_called_once()
        build_wda.assert_not_called()
        install_wda.assert_not_called()
        start_wda_process.assert_not_called()
