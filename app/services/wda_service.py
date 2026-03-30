import asyncio
import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib import error, request

from app.core.logging import logger


W3C_ELEMENT_KEY = "element-6066-11e4-a52e-4f735466cecf"


class WDAError(RuntimeError):
    """Raised when WebDriverAgent setup or input commands fail."""


class WDAHTTPError(WDAError):
    """Raised for HTTP errors from WDA so callers can inspect status/body."""

    def __init__(self, status_code: int, body: str):
        super().__init__(f"WDA HTTP {status_code}: {body}")
        self.status_code = status_code
        self.body = body


class SimulatorWDAService:
    """Manage a simulator-scoped WebDriverAgent instance and session."""

    STATUS_TIMEOUT_SECONDS = 45
    REQUEST_TIMEOUT_SECONDS = 10

    def __init__(self, udid: str):
        self.udid = udid
        self.port: Optional[int] = None
        self.session_id: Optional[str] = None
        self.process: Optional[subprocess.Popen] = None
        self._lock = asyncio.Lock()
        self._log_handle = None

    async def ensure_ready(self, force_restart: bool = False) -> None:
        async with self._lock:
            await asyncio.to_thread(self._ensure_ready_blocking, force_restart)

    async def tap(self, x: int, y: int) -> bool:
        await self.ensure_ready()
        await self._request_json(
            "POST",
            f"/session/{self.session_id}/actions",
            {
                "actions": [
                    {
                        "type": "pointer",
                        "id": "finger1",
                        "parameters": {"pointerType": "touch"},
                        "actions": [
                            {"type": "pointerMove", "duration": 0, "x": x, "y": y},
                            {"type": "pointerDown", "button": 0},
                            {"type": "pause", "duration": 100},
                            {"type": "pointerUp", "button": 0},
                        ],
                    }
                ]
            },
            retry_on_invalid_session=True,
        )
        logger.info(f"✅ WDA Tap: ({x}, {y}) on {self.udid}")
        return True

    async def swipe(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration: float = 0.2,
    ) -> bool:
        await self.ensure_ready()
        duration_ms = int(duration * 1000)
        await self._request_json(
            "POST",
            f"/session/{self.session_id}/actions",
            {
                "actions": [
                    {
                        "type": "pointer",
                        "id": "finger1",
                        "parameters": {"pointerType": "touch"},
                        "actions": [
                            {"type": "pointerMove", "duration": 0, "x": start_x, "y": start_y},
                            {"type": "pointerDown", "button": 0},
                            {
                                "type": "pointerMove",
                                "duration": duration_ms,
                                "origin": "viewport",
                                "x": end_x,
                                "y": end_y,
                            },
                            {"type": "pointerUp", "button": 0},
                        ],
                    }
                ]
            },
            retry_on_invalid_session=True,
        )
        logger.info(
            f"✅ WDA Swipe: ({start_x}, {start_y}) -> ({end_x}, {end_y}) on {self.udid}"
        )
        return True

    async def input_text(self, text: str) -> bool:
        await self.ensure_ready()
        try:
            element_id = await self._get_active_element_id()
            await self._request_json(
                "POST",
                f"/session/{self.session_id}/element/{element_id}/value",
                {"text": text, "value": list(text)},
                retry_on_invalid_session=True,
            )
        except WDAError as exc:
            logger.warning(
                f"Falling back to deprecated WDA session keys for text input on {self.udid}: {exc}"
            )
            await self._request_json(
                "POST",
                f"/session/{self.session_id}/keys",
                {"text": text, "value": list(text)},
                retry_on_invalid_session=True,
            )
        logger.info(f"✅ WDA Text entered on {self.udid}")
        return True

    async def press_home(self) -> bool:
        await self.ensure_ready()
        await self._request_json(
            "POST",
            f"/session/{self.session_id}/wda/pressButton",
            {"name": "home"},
            retry_on_invalid_session=True,
        )
        logger.info(f"✅ WDA Home button on {self.udid}")
        return True

    async def stop(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._stop_blocking)

    def get_status(self) -> Dict[str, Any]:
        return {
            "udid": self.udid,
            "port": self.port,
            "session_id": self.session_id,
            "running": self.process is not None and self.process.poll() is None,
        }

    def _ensure_ready_blocking(self, force_restart: bool) -> None:
        if force_restart:
            self._stop_blocking()

        if self.port is None:
            self.port = self._reserve_port()

        if self.process and self.process.poll() is not None:
            logger.warning(f"WDA process exited for {self.udid}, restarting")
            self._stop_blocking()

        if self.process is not None:
            self._wait_for_status()
            if not self.session_id:
                self.session_id = self._create_session()
            return

        self._ensure_wda_project_exists()
        if not self._wda_app_path().exists():
            self._build_wda()
        self._wait_for_simulator_boot()
        self._install_wda()

        self._start_wda_process()

        self._wait_for_status()

        if not self.session_id:
            self.session_id = self._create_session()

    def _build_wda(self) -> None:
        derived_data = self._derived_data_path()
        derived_data.mkdir(parents=True, exist_ok=True)

        cmd = [
            "xcodebuild",
            "build-for-testing",
            "-project",
            str(self._project_path()),
            "-scheme",
            "WebDriverAgentRunner",
            "-destination",
            f"platform=iOS Simulator,id={self.udid}",
            "-derivedDataPath",
            str(derived_data),
            "COMPILER_INDEX_STORE_ENABLE=NO",
            "CODE_SIGNING_ALLOWED=NO",
        ]
        self._run_command(cmd, "build WDA")

    def _install_wda(self) -> None:
        app_path = self._wda_app_path()
        if not app_path.exists():
            raise WDAError(f"WDA app not found at {app_path}")

        cmd = ["xcrun", "simctl", "install", self.udid, str(app_path)]
        self._run_command(cmd, "install WDA")

    def _start_wda_process(self) -> None:
        log_path = self._log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_handle = open(log_path, "a", encoding="utf-8")

        cmd = [
            "xcodebuild",
            "test-without-building",
            "-project",
            str(self._project_path()),
            "-scheme",
            "WebDriverAgentRunner",
            "-destination",
            f"platform=iOS Simulator,id={self.udid}",
            "-derivedDataPath",
            str(self._derived_data_path()),
            f"USE_PORT={self.port}",
            "COMPILER_INDEX_STORE_ENABLE=NO",
            "CODE_SIGNING_ALLOWED=NO",
        ]
        logger.info(f"Starting WDA for {self.udid} on port {self.port}")
        self.process = subprocess.Popen(
            cmd,
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

    def _wait_for_status(self) -> None:
        deadline = time.time() + self.STATUS_TIMEOUT_SECONDS
        last_error: Optional[str] = None

        while time.time() < deadline:
            if self.process and self.process.poll() is not None:
                raise WDAError(
                    f"WDA exited for {self.udid}: {self._read_log_tail() or 'no log output'}"
                )

            try:
                response = self._request_json_blocking("GET", "/status", None)
                value = response.get("value") or {}
                if value.get("ready", True):
                    return
            except WDAError as exc:
                last_error = str(exc)

            time.sleep(1)

        raise WDAError(
            f"WDA did not become ready for {self.udid}: {last_error or self._read_log_tail()}"
        )

    def _create_session(self) -> str:
        response = self._request_json_blocking(
            "POST",
            "/session",
            {"capabilities": {"alwaysMatch": {}, "firstMatch": [{}]}},
        )
        value = response.get("value") or {}
        session_id = (
            response.get("sessionId")
            or value.get("sessionId")
            or response.get("value", {}).get("sessionId")
        )
        if not session_id:
            raise WDAError(f"WDA did not return a session id: {response}")
        return session_id

    async def _get_active_element_id(self) -> str:
        response = await self._request_json(
            "GET",
            f"/session/{self.session_id}/element/active",
            None,
            retry_on_invalid_session=True,
        )
        value = response.get("value") or {}
        element_id = value.get(W3C_ELEMENT_KEY) or value.get("ELEMENT")
        if not element_id:
            raise WDAError(f"No active element returned by WDA: {response}")
        return element_id

    async def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]],
        retry_on_invalid_session: bool = True,
    ) -> Dict[str, Any]:
        try:
            return await asyncio.to_thread(
                self._request_json_blocking, method, path, payload
            )
        except WDAHTTPError as exc:
            if retry_on_invalid_session and self._is_invalid_session_error(exc):
                logger.warning(f"Invalid WDA session for {self.udid}, recreating session")
                stale_session_id = self.session_id
                async with self._lock:
                    self.session_id = None
                    await asyncio.to_thread(self._ensure_ready_blocking, False)
                retry_path = path
                if stale_session_id and self.session_id:
                    retry_path = path.replace(stale_session_id, self.session_id, 1)
                return await asyncio.to_thread(
                    self._request_json_blocking, method, retry_path, payload
                )
            raise

    def _request_json_blocking(
        self, method: str, path: str, payload: Optional[Dict[str, Any]]
    ) -> Dict[str, Any]:
        if self.port is None:
            raise WDAError("WDA port is not assigned")

        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = request.Request(url, data=data, headers=headers, method=method)
        try:
            with request.urlopen(req, timeout=self.REQUEST_TIMEOUT_SECONDS) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise WDAHTTPError(exc.code, body) from exc
        except error.URLError as exc:
            raise WDAError(f"Failed WDA request {method} {url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise WDAError(f"Invalid JSON from WDA {method} {url}: {exc}") from exc


    def _is_invalid_session_error(self, exc: WDAHTTPError) -> bool:
        body = exc.body.lower()
        return exc.status_code in {404, 500} and "invalid session" in body

    def _stop_blocking(self) -> None:
        self.session_id = None

        if self.process:
            try:
                self.process.terminate()
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            finally:
                self.process = None

        if self._log_handle:
            self._log_handle.close()
            self._log_handle = None

    def _reserve_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            return sock.getsockname()[1]

    def _ensure_wda_project_exists(self) -> None:
        project_path = self._project_path()
        if not project_path.exists():
            raise WDAError(
                "WebDriverAgent project not found. Install Appium XCUITest so "
                f"{project_path} exists, or set IOS_BRIDGE_WDA_DIR."
            )

    def _wait_for_simulator_boot(self) -> None:
        self._run_command(
            ["xcrun", "simctl", "bootstatus", self.udid, "-b"],
            "wait for simulator boot",
        )

    def _project_path(self) -> Path:
        override = os.environ.get("IOS_BRIDGE_WDA_DIR")
        if override:
            return Path(override).expanduser() / "WebDriverAgent.xcodeproj"

        home = Path.home()
        default_dir = (
            home
            / ".appium"
            / "node_modules"
            / "appium-xcuitest-driver"
            / "node_modules"
            / "appium-webdriveragent"
        )
        return default_dir / "WebDriverAgent.xcodeproj"

    def _derived_data_path(self) -> Path:
        return Path(tempfile.gettempdir()) / "ios-bridge-wda" / self.udid / "derived-data"

    def _wda_app_path(self) -> Path:
        return (
            self._derived_data_path()
            / "Build"
            / "Products"
            / "Debug-iphonesimulator"
            / "WebDriverAgentRunner-Runner.app"
        )

    def _log_path(self) -> Path:
        return Path(tempfile.gettempdir()) / "ios-bridge-wda" / self.udid / "wda.log"

    def _run_command(self, cmd: list[str], description: str) -> None:
        logger.info(f"Running command to {description} for {self.udid}: {' '.join(cmd)}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            stderr = result.stderr.strip() or result.stdout.strip()
            raise WDAError(f"Failed to {description} for {self.udid}: {stderr}")

    def _read_log_tail(self, max_chars: int = 4000) -> str:
        log_path = self._log_path()
        if not log_path.exists():
            return ""
        data = log_path.read_text(encoding="utf-8", errors="replace")
        return data[-max_chars:]
