import asyncio
import re
from typing import Tuple, Optional
from app.config.settings import settings
from app.core.logging import logger
from app.core.exceptions import DeviceNotAccessibleException

class DeviceService:
    """Service for device interactions via idb (non-blocking async subprocess)"""

    def __init__(self, udid: Optional[str] = None):
        self.udid = udid
        self._point_dimensions_cache: Optional[Tuple[int, int]] = None

    def set_udid(self, udid: str):
        self.udid = udid
        self._point_dimensions_cache = None

    async def _run(self, cmd: list[str], timeout: float, retries: int = 2) -> tuple[int, str, str]:
        """Run a command asynchronously with timeout and retry on lockfile errors."""
        for attempt in range(1 + retries):
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                out, err = stdout.decode(), stderr.decode()
                # Retry on idb lockfile contention
                if proc.returncode != 0 and "lockfile" in err.lower() and attempt < retries:
                    await asyncio.sleep(0.3)
                    continue
                return proc.returncode, out, err
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                if attempt < retries:
                    await asyncio.sleep(0.3)
                    continue
                raise TimeoutError(
                    f"Command {cmd!r} timed out after {timeout}s"
                )

    async def get_point_dimensions(self) -> Tuple[int, int]:
        """Get device point dimensions with caching"""
        if not self.udid:
            raise DeviceNotAccessibleException("No UDID set for device service")

        if self._point_dimensions_cache:
            return self._point_dimensions_cache

        try:
            rc, stdout, _ = await self._run(
                ["idb", "describe", "--udid", self.udid], timeout=5
            )
            if rc == 0:
                width_match = re.search(r'width_points=(\d+)', stdout)
                height_match = re.search(r'height_points=(\d+)', stdout)
                if width_match and height_match:
                    self._point_dimensions_cache = (
                        int(width_match.group(1)),
                        int(height_match.group(1)),
                    )
                    return self._point_dimensions_cache
        except Exception as e:
            logger.error(f"Error getting point dimensions: {e}")

        self._point_dimensions_cache = (390, 844)
        return self._point_dimensions_cache

    async def tap(self, x: int, y: int) -> bool:
        if not self.udid:
            return False
        try:
            rc, _, stderr = await self._run(
                ["idb", "ui", "tap", str(x), str(y), "--udid", self.udid],
                timeout=settings.TAP_TIMEOUT,
            )
            if rc == 0:
                return True
            logger.error(f"Tap failed: {stderr}")
            return False
        except Exception as e:
            logger.error(f"Tap error: {e}")
            return False

    async def swipe(self, start_x: int, start_y: int, end_x: int, end_y: int,
                    duration: float = 0.2) -> bool:
        if not self.udid:
            return False
        try:
            rc, _, stderr = await self._run(
                ["idb", "ui", "swipe",
                 str(start_x), str(start_y), str(end_x), str(end_y),
                 "--duration", str(duration), "--udid", self.udid],
                timeout=settings.SWIPE_TIMEOUT,
            )
            if rc == 0:
                return True
            logger.error(f"Swipe failed: {stderr}")
            return False
        except Exception as e:
            logger.error(f"Swipe error: {e}")
            return False

    async def input_text(self, text: str) -> bool:
        if not self.udid:
            return False
        try:
            rc, _, stderr = await self._run(
                ["idb", "ui", "text", text, "--udid", self.udid],
                timeout=settings.TEXT_TIMEOUT,
            )
            if rc == 0:
                return True
            logger.error(f"Text input failed: {stderr}")
            return False
        except Exception as e:
            logger.error(f"Text input error: {e}")
            return False

    async def input_key(self, key: str, duration: float = None) -> bool:
        if not self.udid:
            return False
        try:
            cmd = ["idb", "ui", "key", key, "--udid", self.udid]
            if duration is not None:
                cmd.extend(["--duration", str(duration)])
            rc, _, stderr = await self._run(cmd, timeout=settings.TEXT_TIMEOUT)
            if rc == 0:
                return True
            logger.error(f"Key input failed: {key} - {stderr}")
            return False
        except Exception as e:
            logger.error(f"Key input error: {e}")
            return False

    async def press_button(self, button: str) -> bool:
        if not self.udid:
            return False
        try:
            button_mapping = {
                'home': 'HOME', 'lock': 'LOCK', 'siri': 'SIRI',
                'side-button': 'SIDE_BUTTON', 'apple-pay': 'APPLE_PAY',
            }
            idb_button = button_mapping.get(button, button.upper())
            rc, _, stderr = await self._run(
                ["idb", "ui", "button", idb_button, "--udid", self.udid],
                timeout=settings.TAP_TIMEOUT,
            )
            if rc == 0:
                return True
            logger.error(f"Button failed: {button} - {stderr}")
            return False
        except Exception as e:
            logger.error(f"Button error: {e}")
            return False

    async def is_accessible(self) -> bool:
        if not self.udid:
            return False
        try:
            rc, stdout, _ = await self._run(["idb", "list-targets"], timeout=5)
            return self.udid in stdout
        except Exception:
            return False
