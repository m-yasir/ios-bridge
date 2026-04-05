# Optimized Streaming: Native ScreenCaptureKit Integration

## Overview

This document describes the "Native Stream" mode added to ios-bridge. It spawns the `sim-capture` binary from the [device-stream](https://github.com/HeiCg/device-stream) project to capture iOS simulator frames using **ScreenCaptureKit** (macOS 13+ native framework with Metal/CoreImage hardware acceleration), delivering JPEG frames over WebSocket.

This is the 4th streaming mode alongside WebRTC, WebSocket Video, and Screenshot.

---

## Design Decisions

### Why ScreenCaptureKit?
ios-bridge previously captured simulator frames using `idb`, `FFmpeg`, or `xcrun simctl` — all indirect methods with overhead. ScreenCaptureKit is Apple's native screen capture framework (macOS 13+) with hardware-accelerated Metal/CoreImage rendering, giving significantly better performance and lower latency.

### Spawn sim-capture from Python (no Node.js)
The `sim-capture` binary is spawned as a child process directly from Python. This avoids introducing a Node.js dependency into the stack. The binary writes a binary protocol to stdout which Python parses.

### Auto-build on first use
The sim-capture binary is automatically cloned (sparse checkout) and built with `swift build -c release` on first use. The binary is cached at `tools/device-stream/tools/sim-capture/.build/release/sim-capture` for subsequent runs.

### UI label: "Native Stream"
Shown in the mode toggle with a lightning bolt icon. Keyboard shortcut: `N`.

### No silent fallback
If sim-capture is unavailable (macOS < 13, no Xcode, build failure), a clear error is shown to the user rather than silently falling back to another mode.

### Input is decoupled from streaming
Input (tap, swipe, text, keyboard) continues through the existing Control WebSocket + `idb ui` commands regardless of which stream mode is active. Native Stream only replaces **frame capture**, not input.

### Non-blocking binary build
The `ensure_binary()` call (which may clone + compile on first use) runs in a thread executor (`loop.run_in_executor`) to avoid blocking the async event loop and freezing the server.

---

## Architecture

```
┌─────────────────────────────────────────────────┐
│                   Browser                        │
│                                                  │
│  ┌──────────────┐  ┌────────────────────────┐   │
│  │ Control WS   │  │ Native Stream WS       │   │
│  │ (tap/swipe)  │  │ (JPEG frames → canvas) │   │
│  └──────┬───────┘  └──────────┬─────────────┘   │
└─────────┼──────────────────────┼─────────────────┘
          │                      │
          ▼                      ▼
┌─────────────────┐  ┌──────────────────────────┐
│ ControlWebSocket│  │ NativeStreamWebSocket    │
│ (idb ui tap/    │  │ (reads frame queue,      │
│  swipe/text)    │  │  sends VideoFrame JSON)  │
└─────────────────┘  └──────────┬───────────────┘
                                │
                     ┌──────────▼───────────────┐
                     │ NativeStreamService      │
                     │ - spawns sim-capture     │
                     │ - parses binary protocol │
                     │ - frame queue (size=2)   │
                     └──────────┬───────────────┘
                                │ stdout (binary)
                     ┌──────────▼───────────────┐
                     │ sim-capture binary       │
                     │ (ScreenCaptureKit)       │
                     │ - 24-byte header         │
                     │ - length-prefixed JPEGs  │
                     └──────────────────────────┘
```

### Binary Protocol (from sim-capture stdout)

**Header** (24 bytes, sent once):
```
Offset  Size   Type     Field
0       1      u8       version
1       1      u8       header_size
2       4      u32LE    pid
6       4      u32LE    realWidth
10      4      u32LE    realHeight
14      4      u32LE    virtualWidth
18      4      u32LE    virtualHeight
22      1      u8       orientation
23      1      padding
```

**Frames** (repeating):
```
Offset  Size        Type     Field
0       4           u32LE    frameSize
4       frameSize   bytes    JPEG data
```

---

## Files Created

### 1. `app/services/sim_capture_build.py` — Build Manager

**Purpose**: Handles cloning, building, and caching the sim-capture binary.

**Class**: `SimCaptureBuildManager`

| Method | Description |
|--------|-------------|
| `is_binary_available()` | Check if compiled binary exists at expected path |
| `get_binary_path()` | Return path to binary if available, None otherwise |
| `ensure_binary()` | Clone + build if needed, return path or raise with clear error |

**Build process**:
1. Check if binary already exists → return cached path
2. Verify macOS >= 13 (ScreenCaptureKit requirement)
3. Verify `swift` compiler is available
4. `git clone --depth 1 --filter=blob:none --sparse` the device-stream repo
5. `git sparse-checkout set tools/sim-capture` (only checkout what's needed)
6. `swift build -c release` in `tools/sim-capture/`
7. Return binary path at `tools/device-stream/tools/sim-capture/.build/release/sim-capture`

**Key constants**:
- `REPO_URL`: `https://github.com/HeiCg/device-stream.git`
- `TOOLS_DIR`: `tools/device-stream`
- `BINARY_PATH`: `tools/device-stream/tools/sim-capture/.build/release/sim-capture`

**Global instance**: `sim_capture_build_manager`

---

### 2. `app/services/native_stream_service.py` — Core Capture Service

**Purpose**: Manages the sim-capture child process and parses its binary protocol.

**Class**: `NativeStreamService`

**Constructor parameters**:
- `udid: str` — Simulator UDID

**Instance variables**:
- `process` — subprocess.Popen handle for sim-capture
- `streaming_active` — bool flag for capture loop
- `frame_queue` — Queue(maxsize=2) for low-latency frame buffering
- `header` — Parsed CaptureHeader dataclass
- `capture_thread` — Thread running `_capture_loop`
- `clients` — List of connected WebSocket clients
- `frame_count` — Total frames captured

| Method | Description |
|--------|-------------|
| `start_capture(fps=30, quality=80, scale=1)` | Ensure binary, spawn process, start capture thread |
| `stop_capture()` | SIGTERM → wait → SIGKILL if needed, clear queue |
| `get_frame(timeout=0.05)` | Get next frame dict from queue (matches VideoService interface) |
| `add_client(client)` | Add WS client, auto-start capture if needed |
| `remove_client(client)` | Remove WS client, auto-stop if no clients |
| `get_status()` | Return dict with streaming state, client count, header info |

**Frame data format** (same as VideoService):
```python
{
    "data": "<base64 JPEG>",
    "timestamp": float,
    "format": "jpeg",
    "pixel_width": int,
    "pixel_height": int
}
```

**Internal methods**:
- `_capture_loop()` — Thread: reads 24-byte header, then loops reading 4-byte frame size + JPEG data
- `_read_exact(stream, n)` — Read exactly n bytes, return None on EOF
- `_parse_header(data)` — Unpack 24-byte header into CaptureHeader dataclass
- `_enqueue_frame(frame_data)` — Put on queue, drop oldest if full

---

### 3. `app/api/websockets/native_stream_ws.py` — WebSocket Handler

**Purpose**: Delivers frames from NativeStreamService to WebSocket clients. Follows exact same pattern as `video_ws.py`.

**Class**: `NativeStreamWebSocket`

**Constructor**:
- `native_service: NativeStreamService`
- `device_service: DeviceService`

| Method | Description |
|--------|-------------|
| `handle_connection_managed(websocket)` | Entry point (no accept — managed by connection_manager) |
| `_handle_native_streaming(websocket)` | Core loop: get frame → build VideoFrame model → send JSON |

**Frame delivery** (same as VideoWebSocket):
1. Register client with `native_service.add_client(ws)`
2. Get point dimensions from `device_service.get_point_dimensions()`
3. Loop: `get_frame()` → calculate FPS → create `VideoFrame` pydantic model → `send_text(model_dump_json())`
4. On disconnect: `native_service.remove_client(ws)`

**VideoFrame model** (from `app/models/responses.py`):
```python
class VideoFrame(BaseModel):
    type: str = "video_frame"
    data: str          # base64 JPEG
    pixel_width: int   # actual image pixels
    pixel_height: int
    point_width: int   # logical iOS points
    point_height: int
    frame: int         # frame counter
    timestamp: float
    fps: int           # server-side FPS
    format: str = "jpeg"
```

---

## Files Modified

### 4. `app/services/resource_manager.py` — Service Pool

**Changes**: Added native stream service pool alongside existing video/webrtc pools.

**New instance variable**:
```python
self.native_services: Dict[str, NativeStreamService] = {}
```

**New methods**:

| Method | Description |
|--------|-------------|
| `get_native_service(udid, client_id)` | Create or get NativeStreamService, start capture in thread executor |
| `release_native_service(udid, client_id)` | Remove client, mark for cleanup if empty |

**Modified methods**:
- `cleanup_idle_services()` — Added native service idle checking with `native_{udid}` key
- `_cleanup_service()` — Added `'native'` service type: calls `stop_capture()`, cleans tracking dicts
- `cleanup_all_services()` — Added loop to stop all native services + `self.native_services.clear()`
- `get_service_stats()` — Added `'native_services': len(self.native_services)` to stats
- `_memory_monitor()` — Added native services to emergency cleanup candidate list

**Key design**: `get_native_service` uses `await loop.run_in_executor(None, native_service.start_capture)` to run the potentially long-running `ensure_binary()` (git clone + swift build on first use) without blocking the async event loop.

---

### 5. `app/main.py` — WebSocket Endpoint

**New import**:
```python
from app.api.websockets.native_stream_ws import NativeStreamWebSocket
```

**New endpoint** — `/ws/{session_id}/native` (inserted between webrtc and screenshot endpoints):
```python
@app.websocket("/ws/{session_id}/native")
async def native_websocket(websocket: WebSocket, session_id: str):
```

**Pattern** (identical to `video_websocket`):
1. Validate session via `session_manager.get_session_udid(session_id)`
2. Accept WebSocket
3. `managed_connection()` context for rate limiting and tracking
4. `resource_manager.get_native_service(udid, client_id)` — get/create pooled service
5. Create `NativeStreamWebSocket(native_service, device_service)`
6. `await native_ws.handle_connection_managed(websocket)`
7. Finally: `resource_manager.release_native_service(udid, client_id)`

---

### 6. `templates/control.html` — Session-Based UI

**Changes at 6 locations**:

#### a. Mode toggle button (line ~1313)
```html
<button id="native-btn" onclick="switchMode('native')">⚡ Native Stream</button>
```
Added as first button in `.mode-toggle` div, before WebRTC.

#### b. Variable declaration (line ~1700)
```javascript
let nativeWs = null;
```
Added alongside `videoWs`, `screenshotWs`, `controlWs`.

#### c. Keyboard shortcut (line ~2269)
```javascript
case 'n': switchMode('native'); break;
```
Added before existing `w`/`v`/`c` shortcuts.

#### d. switchMode() function
- Added `if (nativeWs) nativeWs.close();` in cleanup section
- Added `if (mode === 'native') { setupNativeStream(); }` as first branch

#### e. updateModeButtonHighlight() function
- Added `document.getElementById('native-btn').classList.remove('active');` to reset
- Added `if (currentMode === 'native') { ... classList.add('active'); }` branch

#### f. New setupNativeStream() function
```javascript
function setupNativeStream() {
    nativeWs = new WebSocket(`${wsProtocol}//${location.host}/ws/${SESSION_ID}/native`);
    // onopen, onclose, onmessage (reuses processVideoFrame), onerror
}
```
- WebSocket URL: `/ws/${SESSION_ID}/native` (session-aware)
- `onmessage` reuses existing `processVideoFrame()` and `requestAnimationFrame()` for canvas rendering
- Frame dropping via `isProcessingFrame` flag (same as video mode)
- Error message specifically mentions sim-capture binary

---

### 7. `static/index.html` — Standalone UI

**Same 6 changes as control.html** with one difference:
- WebSocket URL: `/ws/native` (no session ID, single device mode)

All JavaScript logic is identical.

---

## Data Flow

```
sim-capture (ScreenCaptureKit)
  │ stdout: 24-byte header + repeating [4-byte size + JPEG bytes]
  ▼
NativeStreamService._capture_loop() [background thread]
  │ parse header → parse frames → base64 encode
  ▼
frame_queue (Queue, maxsize=2, drop-oldest overflow)
  │
  ▼
NativeStreamWebSocket._handle_native_streaming() [async]
  │ get_frame(timeout=0.05) → VideoFrame model → JSON
  ▼
WebSocket send_text()
  │
  ▼
Browser onmessage → JSON.parse → requestAnimationFrame → processVideoFrame → canvas.drawImage
```

---

## Resource Lifecycle

```
Client connects to /ws/{session_id}/native
  → resource_manager.get_native_service(udid, client_id)
    → NativeStreamService created (if first client)
    → start_capture() runs in thread executor
      → ensure_binary() (clone+build on first use, cached after)
      → spawn sim-capture process
      → start _capture_loop thread
    → Track client in service_clients["native_{udid}"]

Client disconnects
  → resource_manager.release_native_service(udid, client_id)
    → Remove client from tracking set
    → If no clients remain: mark service_last_used for idle cleanup

Background cleanup (every 60s)
  → If idle > 5 min and no clients: stop_capture(), delete service

Server shutdown
  → cleanup_all_services() stops all native services
```

---

## Keyboard Shortcuts (all modes)

| Key | Mode |
|-----|------|
| `N` | Native Stream (ScreenCaptureKit) |
| `W` | WebRTC Stream |
| `V` | WebSocket Video Stream |
| `C` | Screenshot Mode |

---

## Prerequisites

- **macOS 13+** (Ventura) — required for ScreenCaptureKit
- **Xcode / Command Line Tools** — required for `swift build`
- **Screen Recording permission** — macOS will prompt on first use of ScreenCaptureKit

The sim-capture binary auto-builds on first use. Subsequent runs use the cached binary at:
```
tools/device-stream/tools/sim-capture/.build/release/sim-capture
```

To manually pre-build:
```bash
cd tools/device-stream/tools/sim-capture
swift build -c release
```

---

## Dependencies Installed During Setup

| Package | Purpose |
|---------|---------|
| `websockets` | WebSocket protocol support for uvicorn |
| `fb-idb` | Facebook's iOS Development Bridge (simulator control, screenshots) |
| `Pillow` | Image processing |
| `numpy` | Array operations for image handling |
| `opencv-python` | Computer vision utilities |
| `aiortc` | WebRTC support |
| `av` | Audio/video codec bindings |
| `aiohttp` | Async HTTP client |
| `jinja2` | HTML template rendering |
| `python-multipart` | Form data parsing |

---

## Phase 2 (Future)

**WebDriverAgent (WDA) as alternative input method**: Currently input uses `idb ui tap/swipe` commands. A future enhancement will add WDA (port 8100) as a toggleable alternative input backend, independent of the streaming mode.

---

## File Reference Summary

| File | Type | Purpose |
|------|------|---------|
| `app/services/sim_capture_build.py` | **New** | Auto-build manager for sim-capture binary |
| `app/services/native_stream_service.py` | **New** | Core capture service (spawn, parse protocol, queue frames) |
| `app/api/websockets/native_stream_ws.py` | **New** | WebSocket handler (frame delivery to clients) |
| `app/services/resource_manager.py` | **Modified** | Added native service pool, lifecycle, cleanup |
| `app/main.py` | **Modified** | Added `/ws/{session_id}/native` endpoint |
| `templates/control.html` | **Modified** | UI button, keyboard shortcut, JS stream setup (session mode) |
| `static/index.html` | **Modified** | Same UI changes (standalone mode) |
| `app/models/responses.py` | Unchanged | `VideoFrame` model reused by native stream |
| `app/services/device_service.py` | Unchanged | Point dimensions reused by native stream |
| `app/services/connection_manager.py` | Unchanged | `managed_connection` reused by native endpoint |
