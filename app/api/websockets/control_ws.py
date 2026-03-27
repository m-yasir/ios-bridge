import json
from fastapi import WebSocket, WebSocketDisconnect
from app.core.logging import logger
from app.services.device_service import DeviceService
from app.services.session_manager import session_manager
from app.models.events import TapEvent, SwipeEvent, TextEvent, ButtonEvent, KeyEvent
from app.services.resource_manager import resource_manager

class ControlWebSocket:
    def __init__(self):
        self.device_services = {}  # session_id -> DeviceService
        self.wda_services = {}  # session_id -> SimulatorWDAService
    
    async def handle_connection(self, websocket: WebSocket, session_id: str):
        """Handle control WebSocket connection for a specific session"""
        await websocket.accept()
        # logger.info(f"Control WebSocket connected for session: {session_id}")
        
        # Get UDID for this session
        udid = session_manager.get_session_udid(session_id)
        if not udid:
            await websocket.close(code=4004, reason="Session not found")
            return
        
        # Create device service for this session
        device_service = DeviceService(udid)
        self.device_services[session_id] = device_service
        
        try:
            while True:
                message = await websocket.receive_text()
                await self._handle_message(session_id, udid, device_service, message)
                
        except WebSocketDisconnect:
            logger.info(f"Control WebSocket disconnected for session: {session_id}")
        except Exception as e:
            logger.error(f"Control WebSocket error for session {session_id}: {e}")
        finally:
            if session_id in self.device_services:
                del self.device_services[session_id]
            if session_id in self.wda_services:
                del self.wda_services[session_id]
                await resource_manager.release_wda_service(udid, f"control_ws_{session_id}")
    
    async def _get_wda_service(self, session_id: str, udid: str):
        if session_id not in self.wda_services:
            wda_service = await resource_manager.get_wda_service(udid, f"control_ws_{session_id}")
            await wda_service.ensure_ready()
            self.wda_services[session_id] = wda_service
        return self.wda_services[session_id]

    async def _handle_message(self, session_id: str, udid: str, device_service: DeviceService, message: str):
        """Handle incoming control messages"""
        try:
            data = json.loads(message)
            event_type = data.get("t")
            input_backend = data.get("input_backend") or "idb"
            wda_service = None
            if input_backend == "wda":
                wda_service = await self._get_wda_service(session_id, udid)
            
            if event_type == "tap":
                event = TapEvent(**data)
                if input_backend == "wda":
                    await wda_service.tap(event.x, event.y)
                else:
                    await device_service.tap(event.x, event.y)
                
            elif event_type == "swipe":
                event = SwipeEvent(**data)
                if input_backend == "wda":
                    await wda_service.swipe(
                        event.start_x, event.start_y,
                        event.end_x, event.end_y,
                        event.duration
                    )
                else:
                    await device_service.swipe(
                        event.start_x, event.start_y,
                        event.end_x, event.end_y,
                        event.duration
                    )
                
            elif event_type == "text":
                event = TextEvent(**data)
                if input_backend == "wda":
                    await wda_service.input_text(event.text)
                else:
                    await device_service.input_text(event.text)
                
            elif event_type == "button":
                event = ButtonEvent(**data)
                if input_backend == "wda":
                    if event.button == "home":
                        await wda_service.press_home()
                    else:
                        logger.warning(
                            f"Unsupported WDA button '{event.button}' for session {session_id}"
                        )
                else:
                    await device_service.press_button(event.button)
                
            elif event_type == "key":
                event = KeyEvent(**data)
                if input_backend == "wda":
                    logger.warning(f"Unsupported WDA key input '{event.key}' for session {session_id}")
                else:
                    await device_service.input_key(event.key, event.duration)
                
        except Exception as e:
            logger.error(f"Message handling error: {e}")
