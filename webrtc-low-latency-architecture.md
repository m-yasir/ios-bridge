# WebRTC Low-Latency Streaming Architecture

## Overview

ios-bridge streams iOS Simulator screens to browsers via three transport modes. This document covers the WebRTC pipeline — how frames are captured, encoded, and delivered — and how it compares to the other streaming paths.

## Streaming Modes at a Glance

| Mode | Transport | Encoding in Python | Latency | File |
|------|-----------|-------------------|---------|------|
| **WebRTC** | RTCPeerConnection (UDP) | VP8/H.264 via aiortc | Lowest | `app/services/fast_webrtc_service.py` |
| **Native Stream** | WebSocket (TCP) | None (JPEG passthrough to browser) | Low | `app/services/native_stream_service.py` |
| **WebSocket Stream** | WebSocket (TCP) | None (JPEG passthrough to browser) | Medium | `app/services/video_service.py` |
| **Screenshot** | WebSocket (TCP) | None (on-demand JPEG) | High | `app/services/screenshot_service.py` |

All modes share the same capture backend: **sim-capture**, a Swift binary using Apple's ScreenCaptureKit for hardware-accelerated frame capture.

---

## Frame Capture: sim-capture

**Source code:** `tools/device-stream/tools/sim-capture/Sources/`

sim-capture is a standalone Swift binary that captures an iOS Simulator window using ScreenCaptureKit (macOS 13+). It outputs frames over stdout using a binary protocol.

### How It Works

1. **Window discovery** (`WindowFinder.swift`) — Finds the simulator window by UDID, device name, or PID.
2. **Screen capture** (`ScreenCapture.swift`) — Creates an `SCStream` targeting the simulator window at retina resolution (2x logical size) using `kCVPixelFormatType_32BGRA` pixel format.
3. **Frame encoding** — Each `CVPixelBuffer` from ScreenCaptureKit is encoded:
   - **JPEG mode** (`FrameEncoder.swift`): Metal GPU-accelerated JPEG via `CIContext.jpegRepresentation()`. Used by WebRTC (MJPEG decode path) and Native Stream.
   - **H.264 mode** (`H264FrameEncoder.swift`): VideoToolbox hardware H.264 via `VTCompressionSession`. Outputs Annex B NALUs. Used by WebRTC (passthrough path, not yet active by default).
4. **Binary protocol** (`BinaryProtocol.swift`) — Frames are written to stdout:
   - Header (24 bytes, once): version, header size, PID, real dimensions, virtual dimensions, orientation, flags
   - Frames (repeating): 4-byte LE frame size + frame data (JPEG or H.264)
   - Flags byte bit 0: `0` = JPEG, `1` = H.264

### CLI Usage

```
sim-capture --udid <UDID> [--fps 30] [--quality 80] [--scale 1] [--format jpeg|h264] [--bitrate 4000000]
```

In H.264 mode, writing `K` to stdin forces an IDR keyframe.

---

## WebRTC Pipeline (Active: MJPEG Decode)

**Key files:**

- `app/services/fast_webrtc_service.py` — Frame generation and WebRTC service
- `app/api/websockets/webrtc_ws.py` — WebSocket signaling handler
- `app/services/resource_manager.py` — Service lifecycle and pooling

### Data Flow

```text
sim-capture (ScreenCaptureKit + Metal JPEG on GPU)
  │ stdout binary protocol: [4-byte size][JPEG bytes]
  ▼
FastWebRTCService._generate_fast_frames()         ← background thread
  │ av.CodecContext('mjpeg').decode(av.Packet)     ← JPEG → YUV420P (no PIL, no RGB)
  │ av_frame.reformat(width, height)               ← resize in YUV space
  ▼
frame_queue (Queue maxsize=1)                      ← single-frame buffer, always latest
  ▼
FastVideoTrack.recv()                              ← async, called by aiortc sender
  │ Sets pts, time_base
  ▼
aiortc RTCRtpSender                                ← VP8 or H.264 software encode
  │ RTP packetization → DTLS → UDP
  ▼
Browser RTCPeerConnection                          ← hardware decode → <video> element
```

### Why MJPEG Decode Instead of PIL

Earlier versions used PIL to decode JPEG frames:

```
JPEG bytes → PIL.Image.open() → img.convert('RGB') → img.resize(LANCZOS)
→ np.array(img) → av.VideoFrame.from_ndarray(format='rgb24')
→ aiortc internally converts RGB→YUV420P → encodes
```

This had **5 copies and an RGB→YUV color space round-trip**. The current pipeline uses PyAV's MJPEG codec context:

```
JPEG bytes → av.CodecContext('mjpeg').decode() → YUV420P frame
→ av_frame.reformat(width, height) → aiortc encodes (already YUV420P)
```

This has **2 copies** and stays in YUV420P throughout — the native format for VP8/H.264 encoders.

### Quality Presets

Quality presets control the scale factor applied to the source frame (retina resolution, typically 912x1944):

| Preset | Scale | Resolution (from 912x1944) |
|--------|-------|---------------------------|
| low | 0.25 | 228x486 |
| medium | 0.33 | 301x641 |
| high | 0.40 | 365x778 |
| ultra | 0.75 | 684x1458 |

Scale factors are defined in `_generate_fast_frames()` in `fast_webrtc_service.py`.

---

## WebRTC Pipeline (Future: H.264 Passthrough)

The H.264 passthrough path is implemented but not active by default (requires codec negotiation work to force H.264 over VP8). When enabled, it eliminates **all encoding in Python**.

### Data Flow

```text
sim-capture --format h264 (VideoToolbox GPU H.264)
  │ stdout: [4-byte size][H.264 Annex B access unit]
  ▼
FastWebRTCService._generate_h264_passthrough()     ← background thread
  │ av.Packet(h264_bytes)                           ← wrap raw bytes, no decode
  ▼
frame_queue (Queue maxsize=1)
  ▼
H264PassthroughTrack.recv()                         ← returns av.Packet, NOT av.VideoFrame
  ▼
aiortc RTCRtpSender._next_encoded_frame()
  │ isinstance(data, Frame) → False
  │ Calls encoder.pack(data) instead of encoder.encode(data)
  │ H264Encoder.pack() splits NALUs on 0x00000001 start codes
  │ RTP packetizes → DTLS → UDP
  ▼
Browser (hardware H.264 decode)
```

The critical insight: aiortc's `RTCRtpSender` (`.venv/.../aiortc/rtcrtpsender.py:294-330`) checks if `recv()` returns a `Frame` or a `Packet`. For `Packet`, it calls `encoder.pack()` which only RTP-packetizes — **no re-encoding**. This is what makes zero-encode passthrough possible.

### Copy Count Comparison

| Path | Copies/Frame | Encoding in Python |
|------|-------------|-------------------|
| Old (PIL + from_ndarray) | 5-6 | Full software encode |
| Current (MJPEG decode) | 2-3 | Software encode, but native YUV |
| H.264 passthrough | ~1 | None (GPU encodes in sim-capture) |

### Enabling H.264 Passthrough

To enable (experimental):
```python
# In FastWebRTCService.__init__()
self.use_h264_passthrough = True
```

**Requirement:** The browser must negotiate H.264 (not VP8) as the video codec. All modern browsers support H.264 Baseline, but aiortc may default to VP8 depending on the offer. SDP munging or codec preference configuration is needed to guarantee H.264 selection.

---

## WebRTC Signaling

**File:** `app/api/websockets/webrtc_ws.py`

Signaling happens over a WebSocket at `/ws/{session_id}/webrtc`. The protocol:

```text
Client → Server:
  {"type": "start-stream", "quality": "medium", "fps": 30}
  {"type": "offer", "sdp": "...", "type": "offer"}
  {"type": "ice-candidate", "candidate": {...}}
  {"type": "quality-change", "quality": "high"}
  {"type": "fps-change", "fps": 60}
  {"type": "get-status"}
  {"type": "stop-stream"}

Server → Client:
  {"type": "stream-ready", ...}
  {"type": "answer", "sdp": "...", "connection_id": "..."}
  {"type": "quality-changed", ...}
  {"type": "status", "data": {...}}
```

### Connection Lifecycle

1. Client sends `start-stream` → server spawns sim-capture, starts frame generation thread
2. Client creates `RTCPeerConnection`, sends SDP offer
3. Server creates `RTCPeerConnection`, adds video track, creates SDP answer
4. ICE candidates exchanged
5. Media flows directly via UDP (no WebSocket involvement for video data)
6. On disconnect, peer connection is closed, and if no connections remain, sim-capture is terminated

**File:** `app/services/resource_manager.py` — Pools one `FastWebRTCService` per device UDID. Multiple clients share the same capture process.

---

## How WebRTC Differs from Native Stream (WebSocket)

### Native Stream Path

**Files:** `app/services/native_stream_service.py`, `app/api/websockets/native_stream_ws.py`

```
sim-capture (JPEG on GPU) → stdout
  → Python reads JPEG bytes
  → base64.b64encode()                  ← +33% size overhead
  → JSON: {"data": "base64...", ...}
  → WebSocket text frame (TCP)
  → Browser: base64 decode → drawImage() on <canvas>
```

### Key Differences

| Aspect | WebRTC | Native Stream (WebSocket) |
|--------|--------|--------------------------|
| **Transport** | UDP (RTP/DTLS) | TCP (WebSocket) |
| **Head-of-line blocking** | No (UDP) | Yes (TCP retransmits block all frames) |
| **Encoding** | VP8/H.264 (inter-frame compression) | JPEG (each frame independent) |
| **Bandwidth** | Lower (temporal redundancy exploited) | Higher (full JPEG per frame) |
| **Base64 overhead** | None | +33% frame size |
| **Browser rendering** | `<video>` element (hardware decoded) | `<canvas>` with `drawImage()` |
| **Frame drops** | Yes (UDP allows it) | No (TCP guarantees delivery) |
| **Latency** | ~1-2 frames | ~2-4 frames (TCP + base64 + JSON) |

WebRTC wins on latency and bandwidth because:
1. UDP avoids TCP head-of-line blocking — a lost frame is skipped, not retransmitted
2. Inter-frame encoding (VP8/H.264) sends only differences between frames, not full images
3. No base64 encoding overhead
4. Browser uses hardware-accelerated `<video>` decoder instead of canvas painting

Native Stream wins on:
1. Simplicity — no SDP negotiation, no ICE, no STUN/TURN
2. Firewall compatibility — TCP WebSocket works everywhere
3. Frame independence — each JPEG can be displayed without prior frames (no keyframe dependency)

---

## File Reference

### Core Pipeline
| File | Purpose |
|------|---------|
| `app/services/fast_webrtc_service.py` | `FastWebRTCService`, `FastVideoTrack`, `H264PassthroughTrack` — frame generation, WebRTC peer management |
| `app/api/websockets/webrtc_ws.py` | `WebRTCWebSocket` — signaling protocol handler |
| `app/services/resource_manager.py` | Per-device service pooling, lifecycle, idle cleanup |
| `app/services/connection_manager.py` | Rate limiting, connection tracking |
| `app/main.py` | WebSocket route: `/ws/{session_id}/webrtc` |

### Native Capture Binary
| File | Purpose |
|------|---------|
| `tools/device-stream/tools/sim-capture/Sources/main.swift` | Entry point, arg parsing, format selection |
| `tools/device-stream/tools/sim-capture/Sources/ScreenCapture.swift` | SCStream setup and frame callback |
| `tools/device-stream/tools/sim-capture/Sources/FrameEncoder.swift` | `FrameEncoderProtocol`, Metal GPU JPEG encoder |
| `tools/device-stream/tools/sim-capture/Sources/H264FrameEncoder.swift` | VideoToolbox GPU H.264 encoder (Annex B output) |
| `tools/device-stream/tools/sim-capture/Sources/BinaryProtocol.swift` | Stdout binary framing (header + length-prefixed frames) |
| `tools/device-stream/tools/sim-capture/Sources/WindowFinder.swift` | Simulator window discovery by UDID |
| `tools/device-stream/tools/sim-capture/Package.swift` | SPM config (ScreenCaptureKit, Metal, VideoToolbox) |
| `app/services/sim_capture_build.py` | Auto-clone and build sim-capture binary |

### Alternative Streaming Paths
| File | Purpose |
|------|---------|
| `app/services/native_stream_service.py` | JPEG WebSocket stream via sim-capture |
| `app/api/websockets/native_stream_ws.py` | Native stream WebSocket handler |
| `app/services/video_service.py` | Legacy video streaming service |
| `app/api/websockets/video_ws.py` | Legacy video WebSocket handler |
| `app/services/screenshot_service.py` | On-demand screenshot capture via xcrun simctl |

### Frontend
| File | Purpose |
|------|---------|
| `templates/control.html` | WebRTC peer connection setup, SDP exchange, `<video>` display, quality controls |
