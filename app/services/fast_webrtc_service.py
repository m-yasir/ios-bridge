import struct
import subprocess
import threading
import time
import asyncio
import uuid
from typing import Dict, Optional
from queue import Queue, Empty
import av
from fractions import Fraction
from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack, RTCIceCandidate, RTCConfiguration

from app.core.logging import logger
from app.services.sim_capture_build import sim_capture_build_manager

class FastVideoTrack(VideoStreamTrack):
    """Video track that decodes JPEG frames from sim-capture via av MJPEG decoder."""

    def __init__(self, service, target_fps=60):
        super().__init__()
        self.service = service
        self.frame_count = 0
        self.target_fps = target_fps
        self.frame_interval = 1.0 / target_fps
        self.start_time = time.time()
        self.last_frame_data = None

    async def recv(self):
        target_time = self.start_time + (self.frame_count * self.frame_interval)
        wait_time = target_time - time.time()
        if wait_time > 0:
            await asyncio.sleep(wait_time)

        frame_data = await self.service.get_fast_frame()

        if frame_data is not None:
            self.last_frame_data = frame_data
            frame = frame_data
        elif self.last_frame_data is not None:
            frame = self.last_frame_data
        else:
            frame = av.VideoFrame(200, 200, 'yuv420p')

        frame.pts = self.frame_count
        frame.time_base = Fraction(1, self.target_fps)
        self.frame_count += 1
        return frame


class H264PassthroughTrack(VideoStreamTrack):
    """H.264 passthrough track — returns av.Packet directly so aiortc
    RTP-packetizes without re-encoding (H264Encoder.pack())."""

    def __init__(self, service, target_fps=60):
        super().__init__()
        self.service = service
        self.frame_count = 0
        self.target_fps = target_fps
        self.frame_interval = 1.0 / target_fps
        self.start_time = time.time()
        self.last_packet = None

    async def recv(self):
        target_time = self.start_time + (self.frame_count * self.frame_interval)
        wait_time = target_time - time.time()
        if wait_time > 0:
            await asyncio.sleep(wait_time)

        packet = await self.service.get_fast_frame()

        if packet is not None:
            self.last_packet = packet
        elif self.last_packet is not None:
            packet = self.last_packet
        else:
            # Before first H.264 frame arrives, return a tiny placeholder frame.
            # aiortc will encode this one frame via software — harmless.
            frame = av.VideoFrame(16, 16, 'yuv420p')
            frame.pts = self.frame_count
            frame.time_base = Fraction(1, self.target_fps)
            self.frame_count += 1
            return frame

        # RTP uses 90 kHz clock
        packet.pts = int(self.frame_count * (90000 / self.target_fps))
        packet.time_base = Fraction(1, 90000)
        self.frame_count += 1
        return packet

class FastWebRTCService:
    """Fast WebRTC service with H.264 passthrough (zero re-encode) or JPEG decode fallback."""

    # Map quality presets to H.264 bitrates (bits/s)
    H264_BITRATE_MAP = {
        'low': 1_000_000,
        'medium': 2_000_000,
        'high': 4_000_000,
        'ultra': 6_000_000,
    }

    def __init__(self, udid: Optional[str] = None):
        self.udid = udid

        # WebRTC state
        self.peer_connections: Dict[str, RTCPeerConnection] = {}
        self.stream_active = False
        self.frame_queue = Queue(maxsize=1)

        # Stream processing
        self.frame_thread = None
        self.stream_lock = threading.Lock()
        self._capture_process: Optional[subprocess.Popen] = None

        # Streaming settings
        self.target_fps = 60
        self.quality_preset = "medium"
        self.use_h264_passthrough = False  # MJPEG decode mode (h264 passthrough needs codec negotiation work)
        self._last_src_size = None
        self._last_enc_size = None

        logger.info(f"FastWebRTCService initialized for {udid}")
    
    def set_udid(self, udid: str):
        """Set the UDID for this service instance"""
        self.udid = udid
        logger.info(f"🎯 Fast WebRTC UDID set to: {udid}")
    
    def start_video_stream(self, quality: str = "medium", fps: int = 60) -> bool:
        """Start streaming. Uses H.264 passthrough by default, JPEG decode as fallback."""
        if not self.udid:
            logger.error("No UDID set for fast WebRTC streaming")
            return False

        with self.stream_lock:
            if self.stream_active:
                return True

            self.target_fps = fps
            self.quality_preset = quality

            try:
                self.stream_active = True
                target = (self._generate_h264_passthrough
                          if self.use_h264_passthrough
                          else self._generate_fast_frames)
                mode = "h264-passthrough" if self.use_h264_passthrough else "jpeg-decode"
                logger.info(f"Starting WebRTC stream for {self.udid} at {fps}fps ({mode})")

                self.frame_thread = threading.Thread(target=target, daemon=True)
                self.frame_thread.start()
                return True

            except Exception as e:
                logger.error(f"Failed to start WebRTC stream for {self.udid}: {e}")
                return False
    
    def _generate_fast_frames(self):
        """Generate frames from sim-capture's ScreenCaptureKit stream.

        Uses av MJPEG decoder instead of PIL for zero-copy decode to YUV420P —
        the native format VP8/H.264 encoders consume, avoiding RGB conversion
        and numpy/PIL intermediate copies.
        """
        logger.info(f"Starting sim-capture frame generation for {self.udid} @ {self.target_fps}fps")

        capture_process = None
        try:
            binary_path = sim_capture_build_manager.ensure_binary()
            cmd = [
                str(binary_path),
                "--udid", self.udid,
                "--fps", str(self.target_fps),
                "--quality", "80",
                "--scale", "1",
            ]
            logger.info(f"Spawning sim-capture for WebRTC: {' '.join(cmd)}")
            capture_process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            )

            time.sleep(0.5)
            if capture_process.poll() is not None:
                stderr = capture_process.stderr.read().decode() if capture_process.stderr else ""
                raise RuntimeError(f"sim-capture exited immediately: {stderr}")

            stdout = capture_process.stdout

            # Parse 24-byte header
            header_data = self._read_exact(stdout, 24)
            if header_data is None:
                raise RuntimeError("Failed to read sim-capture header")

            (
                _version, _hdr_size, _pid,
                real_w, real_h, virtual_w, virtual_h,
                _orientation, _pad,
            ) = struct.unpack("<BBIIIIIB1s", header_data)
            logger.info(
                f"sim-capture header: real={real_w}x{real_h}, "
                f"virtual={virtual_w}x{virtual_h}"
            )

            # Create MJPEG decoder once — decodes JPEG directly to yuvj420p,
            # avoiding PIL→RGB→numpy→from_ndarray copy chain.
            jpeg_decoder = av.CodecContext.create('mjpeg', 'r')

            frame_count = 0
            last_log_time = time.time()

            while self.stream_active and capture_process.poll() is None:
                # Read 4-byte frame size (u32LE)
                size_data = self._read_exact(stdout, 4)
                if size_data is None:
                    break
                frame_size = struct.unpack("<I", size_data)[0]
                if frame_size == 0 or frame_size > 10 * 1024 * 1024:
                    continue

                # Read JPEG data
                jpeg_data = self._read_exact(stdout, frame_size)
                if jpeg_data is None:
                    break

                try:
                    # Decode JPEG → yuvj420p frame (no PIL, no RGB, no numpy)
                    packet = av.Packet(jpeg_data)
                    decoded_frames = jpeg_decoder.decode(packet)
                    if not decoded_frames:
                        continue

                    av_frame = decoded_frames[0]
                    src_w, src_h = av_frame.width, av_frame.height

                    if self._last_src_size != (src_w, src_h):
                        logger.info(f"Source frame size: {src_w}x{src_h}")
                        self._last_src_size = (src_w, src_h)

                    # Compute scale-down target per quality preset
                    scale_map = {
                        'low': 0.25, 'medium': 0.33,
                        'high': 0.40, 'ultra': 0.75,
                    }
                    scale = max(0.1, min(1.0, scale_map.get(self.quality_preset, 0.33)))
                    target_w = max(2, int(src_w * scale))
                    target_h = max(2, int(src_h * scale))

                    # Resize in YUV space if needed (single reformat, no RGB detour)
                    if target_w != src_w or target_h != src_h:
                        av_frame = av_frame.reformat(width=target_w, height=target_h)

                    if self._last_enc_size != (av_frame.width, av_frame.height):
                        logger.info(f"Encoded frame size: {av_frame.width}x{av_frame.height} (preset={self.quality_preset}, scale={scale:.2f})")
                        self._last_enc_size = (av_frame.width, av_frame.height)

                    # Replace frame in queue (always latest)
                    while not self.frame_queue.empty():
                        try:
                            self.frame_queue.get_nowait()
                        except Empty:
                            break
                    try:
                        self.frame_queue.put_nowait(av_frame)
                        frame_count += 1
                    except Exception:
                        pass

                except Exception as e:
                    logger.debug(f"Frame decode error: {e}")

                current_time = time.time()
                if current_time - last_log_time >= 15.0:
                    elapsed = current_time - last_log_time
                    actual_fps = frame_count / elapsed if elapsed > 0 else 0
                    logger.info(f"WebRTC {self.udid}: {frame_count} frames, {actual_fps:.1f}fps, enc: {self._last_enc_size}")
                    last_log_time = current_time
                    frame_count = 0

        except Exception as e:
            logger.error(f"Frame generation error for {self.udid}: {e}")
        finally:
            if capture_process and capture_process.poll() is None:
                try:
                    capture_process.terminate()
                    capture_process.wait(timeout=3)
                except Exception:
                    try:
                        capture_process.kill()
                    except Exception:
                        pass
            logger.info(f"Frame generation stopped for {self.udid}")

    def _generate_h264_passthrough(self):
        """Read H.264 access units from sim-capture and queue as av.Packet.

        aiortc's H264Encoder.pack() will RTP-packetize these directly —
        no decode, no re-encode. ~1 copy (pipe read), zero encoding in Python.
        """
        logger.info(f"Starting H.264 passthrough for {self.udid} @ {self.target_fps}fps")

        capture_process = None
        try:
            binary_path = sim_capture_build_manager.ensure_binary()
            bitrate = self.H264_BITRATE_MAP.get(self.quality_preset, 2_000_000)
            cmd = [
                str(binary_path),
                "--udid", self.udid,
                "--fps", str(self.target_fps),
                "--format", "h264",
                "--bitrate", str(bitrate),
            ]
            logger.info(f"Spawning sim-capture (h264): {' '.join(cmd)}")
            capture_process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.PIPE, bufsize=0,
            )
            self._capture_process = capture_process

            time.sleep(0.5)
            if capture_process.poll() is not None:
                stderr = capture_process.stderr.read().decode() if capture_process.stderr else ""
                raise RuntimeError(f"sim-capture exited immediately: {stderr}")

            stdout = capture_process.stdout

            # Parse 24-byte header
            header_data = self._read_exact(stdout, 24)
            if header_data is None:
                raise RuntimeError("Failed to read sim-capture header")

            (
                _version, _hdr_size, _pid,
                real_w, real_h, _virtual_w, _virtual_h,
                _orientation, flags,
            ) = struct.unpack("<BBIIIIIB1s", header_data)
            logger.info(
                f"sim-capture header: real={real_w}x{real_h}, "
                f"flags={flags!r} (h264={'yes' if flags == b'\\x01' else 'no'})"
            )

            frame_count = 0
            last_log_time = time.time()

            while self.stream_active and capture_process.poll() is None:
                size_data = self._read_exact(stdout, 4)
                if size_data is None:
                    break
                frame_size = struct.unpack("<I", size_data)[0]
                if frame_size == 0 or frame_size > 10 * 1024 * 1024:
                    continue

                h264_data = self._read_exact(stdout, frame_size)
                if h264_data is None:
                    break

                try:
                    # Wrap raw H.264 Annex B bytes as av.Packet — no decode needed.
                    packet = av.Packet(h264_data)

                    # Replace queue contents with latest packet
                    while not self.frame_queue.empty():
                        try:
                            self.frame_queue.get_nowait()
                        except Empty:
                            break
                    try:
                        self.frame_queue.put_nowait(packet)
                        frame_count += 1
                    except Exception:
                        pass

                except Exception as e:
                    logger.debug(f"H.264 packet error: {e}")

                current_time = time.time()
                if current_time - last_log_time >= 15.0:
                    elapsed = current_time - last_log_time
                    actual_fps = frame_count / elapsed if elapsed > 0 else 0
                    logger.info(f"H.264 passthrough {self.udid}: {frame_count} frames, {actual_fps:.1f}fps")
                    last_log_time = current_time
                    frame_count = 0

        except Exception as e:
            logger.error(f"H.264 passthrough error for {self.udid}: {e}")
        finally:
            self._capture_process = None
            if capture_process and capture_process.poll() is None:
                try:
                    capture_process.terminate()
                    capture_process.wait(timeout=3)
                except Exception:
                    try:
                        capture_process.kill()
                    except Exception:
                        pass
            logger.info(f"H.264 passthrough stopped for {self.udid}")

    def request_keyframe(self):
        """Signal sim-capture to produce an IDR keyframe (for new peer connections)."""
        proc = self._capture_process
        if proc and proc.stdin and proc.poll() is None:
            try:
                proc.stdin.write(b"K")
                proc.stdin.flush()
            except Exception:
                pass

    @staticmethod
    def _read_exact(stream, n: int) -> Optional[bytes]:
        """Read exactly n bytes from stream, returning None on EOF"""
        data = b""
        while len(data) < n:
            chunk = stream.read(n - len(data))
            if not chunk:
                return None
            data += chunk
        return data
    
    async def get_fast_frame(self):
        """Get next frame with minimal delay"""
        try:
            frame = self.frame_queue.get(timeout=0.02)  # Very short timeout
            return frame
        except Empty:
            return None
    
    def stop_video_stream(self):
        """Stop video streaming and cleanup"""
        logger.info(f"Stopping WebRTC stream for {self.udid}")

        with self.stream_lock:
            self.stream_active = False

            # Terminate sim-capture if running (for h264 passthrough mode)
            proc = self._capture_process
            if proc and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                self._capture_process = None

            while not self.frame_queue.empty():
                try:
                    self.frame_queue.get_nowait()
                except Empty:
                    break

        connections_to_close = list(self.peer_connections.items())
        self.peer_connections.clear()

        for connection_id, pc in connections_to_close:
            try:
                asyncio.create_task(pc.close())
            except Exception as e:
                logger.debug(f"Error closing connection {connection_id}: {e}")
    
    async def create_peer_connection(self) -> tuple[str, RTCPeerConnection]:
        """Create new WebRTC peer connection."""
        if not self.stream_active:
            if not self.start_video_stream(self.quality_preset, self.target_fps):
                raise Exception("Failed to start WebRTC stream")

        connection_id = str(uuid.uuid4())

        config = RTCConfiguration(iceServers=[])
        pc = RTCPeerConnection(configuration=config)

        # Use passthrough track (av.Packet) or decode track (av.VideoFrame)
        if self.use_h264_passthrough:
            video_track = H264PassthroughTrack(self, target_fps=self.target_fps)
            # Request keyframe so the new peer can start decoding immediately
            self.request_keyframe()
        else:
            video_track = FastVideoTrack(self, target_fps=self.target_fps)
        pc.addTrack(video_track)
        
        @pc.on("connectionstatechange")
        async def on_connectionstatechange():  # noqa: F841
            logger.info(f"🔗 Fast WebRTC connection state for {self.udid}: {pc.connectionState}")
            if pc.connectionState in ["failed", "closed"]:
                self.remove_connection(connection_id)
        
        self.peer_connections[connection_id] = pc
        logger.info(f"🤝 Created fast WebRTC peer connection: {connection_id} for {self.udid}")
        return connection_id, pc
    
    async def handle_offer(self, pc: RTCPeerConnection, offer_data: Dict) -> Dict:
        """Handle WebRTC offer"""
        logger.info(f"📤 Handling fast WebRTC offer for {self.udid}")
        
        await pc.setRemoteDescription(RTCSessionDescription(
            sdp=offer_data["sdp"],
            type=offer_data["type"]
        ))
        
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        
        logger.info(f"📥 Fast WebRTC answer created for {self.udid}")
        
        return {
            "type": "answer",
            "sdp": pc.localDescription.sdp
        }
    
    async def handle_ice_candidate(self, pc: RTCPeerConnection, candidate_data: Dict):
        """Handle ICE candidate"""
        logger.debug(f"🧊 Handling ICE candidate for fast WebRTC {self.udid}")
        candidate_info = candidate_data.get("candidate")
        if candidate_info:
            candidate = RTCIceCandidate(
                candidate=candidate_info.get("candidate"),
                sdpMid=candidate_info.get("sdpMid"),
                sdpMLineIndex=candidate_info.get("sdpMLineIndex")
            )
            await pc.addIceCandidate(candidate)
    
    def remove_connection(self, connection_id: str):
        """Remove connection and cleanup if no more connections"""
        if connection_id in self.peer_connections:
            try:
                del self.peer_connections[connection_id]
                logger.info(f"🗑️  Removed fast WebRTC connection: {connection_id}")
            except KeyError:
                pass
        
        # Stop stream if no more connections
        if not self.peer_connections:
            self.stop_video_stream()
    
    def set_quality(self, quality: str) -> Dict:
        """Set streaming quality preset"""
        valid_qualities = ["low", "medium", "high", "ultra"]
        if quality not in valid_qualities:
            return {"success": False, "error": f"Invalid quality. Must be one of: {valid_qualities}"}
        
        old_quality = self.quality_preset
        self.quality_preset = quality
        
        logger.info(f"🎚️  Quality changed from {old_quality} to {quality} for {self.udid}")
        return {"success": True, "quality": quality}
    
    def set_fps(self, fps: int) -> Dict:
        """Set target FPS"""
        if fps < 20 or fps > 120:
            return {"success": False, "error": "FPS must be between 20 and 120"}
        
        old_fps = self.target_fps
        self.target_fps = fps
        
        # Restart if active
        was_active = self.stream_active
        if was_active:
            self.stop_video_stream()
            self.start_video_stream(self.quality_preset, fps)
        
        logger.info(f"📊 FPS changed from {old_fps} to {fps} for {self.udid}")
        return {"success": True, "fps": fps}
    
    def get_status(self) -> Dict:
        """Get service status"""
        mode = "h264_passthrough" if self.use_h264_passthrough else "jpeg_decode"
        return {
            "stream_active": self.stream_active,
            "connections": len(self.peer_connections),
            "quality": self.quality_preset,
            "fps": self.target_fps,
            "queue_size": self.frame_queue.qsize(),
            "udid": self.udid,
            "mode": mode,
        }