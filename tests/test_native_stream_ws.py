import json
import unittest

from fastapi import WebSocketDisconnect

from app.api.websockets.native_stream_ws import NativeStreamWebSocket


class FakeNativeService:
    def __init__(self):
        self.added = []
        self.removed = []
        self._sent = False

    def add_client(self, client):
        self.added.append(client)

    def remove_client(self, client):
        self.removed.append(client)

    def get_point_dimensions(self):
        return (393, 852)

    def get_frame(self, timeout=0.05):
        if self._sent:
            return None
        self._sent = True
        return {
            "data": "abc123",
            "timestamp": 123.0,
            "format": "jpeg",
            "pixel_width": 1179,
            "pixel_height": 2556,
        }


class FakeWebSocket:
    def __init__(self):
        self.messages = []

    async def send_text(self, payload: str):
        self.messages.append(payload)
        raise WebSocketDisconnect()


class NativeStreamWebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_native_header_dimensions_for_point_size(self):
        native_service = FakeNativeService()
        websocket = FakeWebSocket()

        handler = NativeStreamWebSocket(native_service)
        await handler.handle_connection_managed(websocket)

        self.assertEqual(len(websocket.messages), 1)
        message = json.loads(websocket.messages[0])
        self.assertEqual(message["point_width"], 393)
        self.assertEqual(message["point_height"], 852)
        self.assertEqual(message["pixel_width"], 1179)
        self.assertEqual(message["pixel_height"], 2556)
