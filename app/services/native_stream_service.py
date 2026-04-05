"""
Native Stream Service — spawns the sim-capture binary and parses its binary protocol.
Uses ScreenCaptureKit (macOS 13+) for hardware-accelerated simulator frame capture.

Binary protocol (from device-stream's CaptureService):
- Header (24 bytes, once): version(u8) + header_size(u8) + pid(u32LE) + realWidth(u32LE)
  + realHeight(u32LE) + virtualWidth(u32LE) + virtualHeight(u32LE) + orientation(u8) + padding(1)
- Frames (repeating): frameSize(u32LE) + jpegData(frameSize bytes)
"""

import base64
import queue
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from queue import Queue, Empty
from typing import Dict, List, Optional

from app.core.logging import logger
from app.services.sim_capture_build import sim_capture_build_manager


@dataclass
class CaptureHeader:
    """Parsed 24-byte header from sim-capture binary protocol"""
    version: int
    header_size: int
    pid: int
    real_width: int
    real_height: int
    virtual_width: int
    virtual_height: int
    orientation: int


class NativeStreamService:
    """Service for native ScreenCaptureKit-based simulator frame capture"""

    HEADER_SIZE = 24
    FRAME_SIZE_BYTES = 4  # u32LE

    def __init__(self, udid: str):
        self.udid = udid
        self.process: Optional[subprocess.Popen] = None
        self.streaming_active = False
        self.frame_queue: Queue = Queue(maxsize=2)  # Small buffer for low latency
        self.header: Optional[CaptureHeader] = None
        self.capture_thread: Optional[threading.Thread] = None
        self.clients: List = []
        self.frame_count = 0
        self._lock = threading.Lock()

    def start_capture(self, fps: int = 30, quality: int = 80, scale: int = 1) -> bool:
        """Spawn sim-capture and start parsing frames.

        Returns True if capture started successfully, False otherwise.
        """
        with self._lock:
            if self.streaming_active:
                return True

            logger.info(f"Starting native stream capture for UDID: {self.udid}")

            # 1. Ensure binary is available
            try:
                binary_path = sim_capture_build_manager.ensure_binary()
            except Exception as e:
                logger.error(f"sim-capture binary not available: {e}")
                raise

            # 2. Spawn the sim-capture process
            cmd = [
                str(binary_path),
                "--udid", self.udid,
                "--fps", str(fps),
                "--quality", str(quality),
                "--scale", str(scale),
            ]

            logger.info(f"Spawning sim-capture: {' '.join(cmd)}")

            try:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            except Exception as e:
                logger.error(f"Failed to spawn sim-capture: {e}")
                raise

            # Give the process a moment to start (or fail immediately)
            time.sleep(0.5)
            if self.process.poll() is not None:
                stderr = self.process.stderr.read().decode() if self.process.stderr else ""
                self.process = None
                raise RuntimeError(f"sim-capture exited immediately. stderr: {stderr}")

            # 3. Start capture loop thread
            self.streaming_active = True
            self.capture_thread = threading.Thread(
                target=self._capture_loop, daemon=True
            )
            self.capture_thread.start()

            logger.info(f"Native stream capture started for {self.udid}")
            return True

    def stop_capture(self):
        """Stop the sim-capture process"""
        logger.info(f"Stopping native stream capture for UDID: {self.udid}")

        with self._lock:
            self.streaming_active = False

            if self.process:
                try:
                    self.process.terminate()
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        self.process.kill()
                        self.process.wait(timeout=2)
                    except Exception:
                        pass
                except Exception:
                    try:
                        self.process.kill()
                    except Exception:
                        pass
                self.process = None

            if self.capture_thread:
                self.capture_thread.join(timeout=3)
                self.capture_thread = None

        # Clear queue
        while not self.frame_queue.empty():
            try:
                self.frame_queue.get_nowait()
            except Empty:
                break

        self.header = None
        self.frame_count = 0

    def get_frame(self, timeout: float = 0.05) -> Optional[Dict]:
        """Get next frame from queue (same interface as VideoService)"""
        try:
            return self.frame_queue.get(timeout=timeout)
        except Empty:
            return None

    def get_point_dimensions(self) -> tuple[int, int]:
        """Return logical point dimensions from the native capture header.

        sim-capture reports virtual dimensions as retina pixels (macOS window
        size * 2).  iOS device points equal macOS logical points at Physical
        Size, so we divide by 2 to get the coordinate space idb expects.
        """
        if self.header:
            return (self.header.virtual_width // 2, self.header.virtual_height // 2)
        return (390, 844)

    def add_client(self, client):
        """Add a streaming client"""
        self.clients.append(client)
        if not self.streaming_active:
            self.start_capture()

    def remove_client(self, client):
        """Remove a streaming client"""
        if client in self.clients:
            self.clients.remove(client)

        if not self.clients:
            self.stop_capture()

    def get_status(self) -> Dict:
        """Get service status"""
        return {
            "native_streaming": self.streaming_active,
            "native_clients": len(self.clients),
            "queue_size": self.frame_queue.qsize(),
            "capture_method": "screencapturekit",
            "udid": self.udid,
            "header": {
                "real_width": self.header.real_width,
                "real_height": self.header.real_height,
                "virtual_width": self.header.virtual_width,
                "virtual_height": self.header.virtual_height,
            } if self.header else None,
        }

    def _capture_loop(self):
        """Thread: read binary protocol from sim-capture stdout"""
        stdout = self.process.stdout

        try:
            # Parse 24-byte header
            header_data = self._read_exact(stdout, self.HEADER_SIZE)
            if header_data is None:
                logger.error("Failed to read sim-capture header")
                return

            self.header = self._parse_header(header_data)
            logger.info(
                f"sim-capture header: v{self.header.version}, "
                f"real={self.header.real_width}x{self.header.real_height}, "
                f"virtual={self.header.virtual_width}x{self.header.virtual_height}, "
                f"orientation={self.header.orientation}, pid={self.header.pid}"
            )

            # Frame loop: read length-prefixed JPEG frames
            while self.streaming_active and self.process and self.process.poll() is None:
                # Read 4-byte frame size (u32LE)
                size_data = self._read_exact(stdout, self.FRAME_SIZE_BYTES)
                if size_data is None:
                    break

                frame_size = struct.unpack("<I", size_data)[0]

                if frame_size == 0 or frame_size > 10 * 1024 * 1024:  # Sanity: max 10MB
                    logger.warning(f"Invalid frame size: {frame_size}, skipping")
                    continue

                # Read JPEG data
                jpeg_data = self._read_exact(stdout, frame_size)
                if jpeg_data is None:
                    break

                self.frame_count += 1

                # Base64 encode and enqueue
                frame_b64 = base64.b64encode(jpeg_data).decode("utf-8")
                frame = {
                    "data": frame_b64,
                    "timestamp": time.time(),
                    "format": "jpeg",
                    "pixel_width": self.header.real_width,
                    "pixel_height": self.header.real_height,
                }

                self._enqueue_frame(frame)

                if self.frame_count % 300 == 0:
                    logger.info(
                        f"Native stream for {self.udid}: {self.frame_count} frames captured"
                    )

        except Exception as e:
            if self.streaming_active:
                logger.error(f"Native stream capture error for {self.udid}: {e}")
        finally:
            if self.streaming_active:
                logger.info(f"Native stream capture loop ended for {self.udid}")
                self.streaming_active = False

    def _read_exact(self, stream, n: int) -> Optional[bytes]:
        """Read exactly n bytes from stream, returning None on EOF/error"""
        data = b""
        while len(data) < n:
            chunk = stream.read(n - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def _parse_header(self, data: bytes) -> CaptureHeader:
        """Parse the 24-byte binary header"""
        # version(u8) + header_size(u8) + pid(u32LE) + realW(u32LE) + realH(u32LE)
        # + virtualW(u32LE) + virtualH(u32LE) + orientation(u8) + padding(1)
        (
            version, header_size, pid,
            real_w, real_h,
            virtual_w, virtual_h,
            orientation, _padding,
        ) = struct.unpack("<BBIIIIIB1s", data)

        return CaptureHeader(
            version=version,
            header_size=header_size,
            pid=pid,
            real_width=real_w,
            real_height=real_h,
            virtual_width=virtual_w,
            virtual_height=virtual_h,
            orientation=orientation,
        )

    def _enqueue_frame(self, frame_data: Dict):
        """Add frame to queue with overflow handling"""
        try:
            self.frame_queue.put_nowait(frame_data)
        except queue.Full:
            try:
                self.frame_queue.get_nowait()
                self.frame_queue.put_nowait(frame_data)
            except queue.Empty:
                pass
