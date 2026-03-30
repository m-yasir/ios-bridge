# WDA Integration Handoff

This document is a handoff for the simulator native-stream WDA integration in `ios-bridge`.

It covers:

- the problem we were solving
- the design decisions we made
- the files added or changed
- dependency setup required on the host
- what was verified
- what remains runtime-dependent

## 1. Goal

Move `ios-bridge` native stream mode to the `device-stream` model for iOS simulators:

- frames from `sim-capture`
- input from WebDriverAgent

Explicit scope:

- iOS Simulator `native` mode only
- not iOS physical-device WDA MJPEG support

## 2. Original Problem State

Before this work:

- native stream existed as a frame-capture backend only
- input still flowed through `idb`
- native websocket still asked `idb describe` for point dimensions
- legacy video mode could heavily contend with `idb` operations

Relevant references:

- `/Users/yasir/opensource/ios-bridge/optimized-streaming.md`
- `/Users/yasir/opensource/ios-bridge/try-fixing-native-stream-input.md`

Key findings from the prior investigation:

1. Frontend native-mode gestures were previously not sent correctly.
2. `idb` often timed out under live app load.
3. native stream itself depends on ScreenCaptureKit permission.
4. native websocket should use `sim-capture` header dimensions, not `idb describe`.

## 3. Design Decisions

### 3.1 Native mode only uses WDA input

We changed only native-mode input routing.

Reason:

- this matches the requested scope
- it avoids risky churn across `video`, `webrtc`, and `screenshot` modes
- non-native modes continue using current `idb` behavior

### 3.2 Browser gesture model stays the same

We did not redesign the browser-side control protocol.

Instead:

- existing `tap`, `swipe`, `text`, and `button` messages are preserved
- control messages now support an optional `input_backend`
- native mode stamps messages with `input_backend: "wda"`

Reason:

- minimal frontend change
- isolates backend selection to control routing

### 3.3 WDA is auto-managed inside ios-bridge

The server now provisions WDA itself per simulator UDID.

Reason:

- avoids a manual “start WDA yourself first” requirement
- matches the desired end-to-end native mode behavior
- lets `ios-bridge` own lifecycle and recovery

### 3.4 Per-UDID WDA port allocation

We did not hard-code a single `8100` host port.

Instead:

- each simulator WDA service reserves an ephemeral localhost port
- the port is owned by the per-UDID service instance

Reason:

- this repo supports multiple concurrent simulator sessions
- one fixed port would not scale to multiple active simulators

### 3.5 Native stream dimensions come from `sim-capture`

Native stream websocket now uses:

- `header.virtual_width`
- `header.virtual_height`

from the native capture header.

Reason:

- removes the native path’s extra `idb describe` dependency
- uses the correct logical coordinate space already emitted by `sim-capture`

### 3.6 v1 control surface in native mode is intentionally narrow

Supported in native mode via WDA:

- tap
- swipe
- text input
- Home

Unsupported in native mode:

- lock
- siri
- side-button
- apple-pay
- volume up/down
- shake

Reason:

- these did not have a clean WDA-backed implementation in this change
- the UI now disables them in native mode instead of silently falling back to `idb`

## 4. Files Added

### 4.1 WDA service

File:

- `/Users/yasir/opensource/ios-bridge/app/services/wda_service.py`

Purpose:

- own WDA lifecycle and request execution per simulator UDID

Responsibilities:

- resolve Appium WebDriverAgent project location
- optionally honor `IOS_BRIDGE_WDA_DIR`
- reserve a localhost port
- build WDA if app bundle is missing
- install WDA into the target simulator
- start `xcodebuild test-without-building`
- wait for `/status`
- create or recreate WDA session ids
- send W3C actions for tap and swipe
- send text to active element
- call `/wda/homescreen`
- stop and clean up process/log handles

Important implementation notes:

- WDA logs are written under `/tmp/ios-bridge-wda/<UDID>/wda.log`
- invalid-session responses trigger session recreation and request retry
- the service avoids rebuilding WDA on every `ensure_ready()` if it is already running

### 4.2 Tests

Files:

- `/Users/yasir/opensource/ios-bridge/tests/test_control_ws.py`
- `/Users/yasir/opensource/ios-bridge/tests/test_native_stream_ws.py`
- `/Users/yasir/opensource/ios-bridge/tests/test_wda_service.py`

Coverage:

- control backend routing
- WDA request payload construction
- session retry path replacement
- native websocket dimension source

## 5. Files Changed

### 5.1 Control routing

File:

- `/Users/yasir/opensource/ios-bridge/app/api/websockets/control_ws.py`

Changes:

- `ControlWebSocket` now supports backend-aware dispatch
- added optional WDA service lookup per session
- `tap`, `swipe`, `text`, and `button(home)` can route to WDA
- non-native or default behavior still routes to `DeviceService` / `idb`

Important behavior:

- `input_backend` defaults to `"idb"` if omitted
- unsupported WDA button/key operations are logged and not routed to `idb`

### 5.2 Event schema

File:

- `/Users/yasir/opensource/ios-bridge/app/models/events.py`

Changes:

- added optional `input_backend: "idb" | "wda"` to:
  - `TapEvent`
  - `SwipeEvent`
  - `TextEvent`
  - `ButtonEvent`
  - `KeyEvent`

### 5.3 Native stream websocket

File:

- `/Users/yasir/opensource/ios-bridge/app/api/websockets/native_stream_ws.py`

Changes:

- removed `DeviceService` dependency from native websocket construction
- native websocket now calls `native_service.get_point_dimensions()`

Result:

- native mode no longer depends on `idb describe` to compute point dimensions

### 5.4 Native stream service

File:

- `/Users/yasir/opensource/ios-bridge/app/services/native_stream_service.py`

Changes:

- added `get_point_dimensions()`

Behavior:

- returns `header.virtual_width` and `header.virtual_height` if available
- falls back to `(390, 844)` if header is not yet available

### 5.5 Resource manager

File:

- `/Users/yasir/opensource/ios-bridge/app/services/resource_manager.py`

Changes:

- added `self.wda_services`
- added `get_wda_service()`
- added `release_wda_service()`
- added WDA cleanup in:
  - idle cleanup
  - global cleanup
  - emergency memory cleanup candidate list
  - stats reporting

Reason:

- WDA is a long-lived per-UDID resource and belongs in the same lifecycle layer as native/video/webrtc services

### 5.6 App main websocket wiring

File:

- `/Users/yasir/opensource/ios-bridge/app/main.py`

Changes:

- native websocket path now prewarms WDA via `resource_manager.get_wda_service(...)`
- WDA is released on native websocket teardown
- `NativeStreamWebSocket` is now constructed without `DeviceService`

Reason:

- first native-mode interaction should not pay the full WDA bootstrapping delay

### 5.7 Browser UI templates

Files:

- `/Users/yasir/opensource/ios-bridge/templates/control.html`
- `/Users/yasir/opensource/ios-bridge/static/index.html`

Changes:

- added `isNativeWdaMode()`
- added `withInputBackend(payload)`
- added `sendControlMessage(payload, successMessage)`
- added `updateNativeModeControlAvailability()`
- native-mode control messages now include `input_backend: "wda"`
- unsupported native-mode hardware controls are disabled in the UI
- `testTap()` now sends through the control websocket instead of the old debug route
- status prefix for native mode now uses `⚡`

Result:

- native-mode tap/swipe/text/home go to WDA
- non-native modes continue existing behavior
- unsupported native-mode controls are explicitly blocked

## 6. Dependency and Host Setup Required

The implemented WDA service assumes the host has:

- Xcode
- Xcode Command Line Tools
- Swift
- Node.js + npm
- Appium installed globally
- Appium XCUITest driver installed
- Appium WebDriverAgent project present locally

Verified host commands used during this work:

```bash
xcodebuild -version
node --version
npm --version
appium --version
appium driver list --installed
appium driver doctor xcuitest
```

Verified resulting state on this machine:

- Appium `3.2.2`
- XCUITest driver `10.35.0`
- WDA project exists at:
  - `/Users/yasir/.appium/node_modules/appium-xcuitest-driver/node_modules/appium-webdriveragent/WebDriverAgent.xcodeproj`

If a different machine has Appium installed in a non-default path, the integration supports:

```bash
export IOS_BRIDGE_WDA_DIR="/absolute/path/to/appium-webdriveragent"
```

See:

- `/Users/yasir/opensource/ios-bridge/install-instructions.md`

## 7. WDA Flow Implemented

For native mode on a simulator:

1. Browser enters native mode.
2. Browser continues using the existing control websocket protocol.
3. Native-mode control payloads include `input_backend: "wda"`.
4. Native stream websocket startup prewarms a per-UDID WDA service.
5. The WDA service:
   - resolves the WDA project
   - picks a localhost port
   - builds WDA if the built app is missing
   - installs WDA into the simulator
   - launches `xcodebuild test-without-building`
   - waits for `/status`
   - creates a WDA session
6. Control websocket routes native-mode messages to WDA:
   - tap -> `POST /session/:id/actions` (W3C pointer actions)
   - swipe -> `POST /session/:id/actions` (W3C pointer actions)
   - text -> active element + `POST /element/:id/value`
   - home -> `POST /session/:id/wda/pressButton` with `{"name": "home"}`
7. Native frame websocket uses `sim-capture` header virtual dimensions for point size.

## 8. Verification Performed

Code-level verification performed:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 -m compileall app tests
git diff --check -- app/api/websockets/control_ws.py app/api/websockets/native_stream_ws.py app/main.py app/models/events.py app/services/native_stream_service.py app/services/resource_manager.py app/services/wda_service.py static/index.html templates/control.html tests
```

Outcome:

- tests passed
- compileall passed
- no whitespace/checkpatch issues in touched files

Environment verification performed:

```bash
appium driver list --installed
appium driver doctor xcuitest
```

Outcome:

- `xcuitest` driver installed
- Appium doctor reported no required fixes

## 9. Runtime Caveats

### 9.1 Screen Recording permission is still required

Native stream frames depend on ScreenCaptureKit through `sim-capture`.

Without macOS Screen Recording permission for the process launching ios-bridge, native stream may fail before input can be exercised.

### 9.2 This change does not migrate the whole repo off `idb`

Still `idb`-backed elsewhere:

- legacy video behavior
- screenshots and some debug helpers
- non-native input paths
- some session/device dimension queries outside native mode

This was intentional.

### 9.3 Unsupported hardware controls are deliberately disabled in native mode

This is preferable to silently mixing WDA and `idb` within native mode.

## 10. Post-Integration Input Fix (Bug Fix)

After the initial integration, WDA input did not work at runtime. WDA installed and started correctly, sessions were created, and HTTP requests returned 200, but no touches registered on the simulator. Two bugs were identified and fixed:

### 10.1 Wrong WDA HTTP endpoints for input actions

The initial implementation used WDA-proprietary endpoints that silently accepted requests but did not synthesize touch events on the Appium WDA variant:

| Action | Before (broken) | After (fixed) |
|--------|-----------------|---------------|
| Tap | `POST /session/{id}/wda/tap` with `{"x": x, "y": y}` | `POST /session/{id}/actions` with W3C pointer actions |
| Swipe | `POST /session/{id}/wda/dragfromtoforduration` with `{"fromX": ..}` | `POST /session/{id}/actions` with W3C pointer actions |
| Home | `POST /wda/homescreen` with `{}` (no session in path) | `POST /session/{id}/wda/pressButton` with `{"name": "home"}` |

The fix aligns with the reference implementation in device-stream's `wda-client.ts`, which uses the W3C Actions API for all touch input.

W3C Actions payload format for tap:

```json
{
  "actions": [{
    "type": "pointer",
    "id": "finger1",
    "parameters": {"pointerType": "touch"},
    "actions": [
      {"type": "pointerMove", "duration": 0, "x": 100, "y": 200},
      {"type": "pointerDown", "button": 0},
      {"type": "pause", "duration": 100},
      {"type": "pointerUp", "button": 0}
    ]
  }]
}
```

W3C Actions payload format for swipe:

```json
{
  "actions": [{
    "type": "pointer",
    "id": "finger1",
    "parameters": {"pointerType": "touch"},
    "actions": [
      {"type": "pointerMove", "duration": 0, "x": 100, "y": 200},
      {"type": "pointerDown", "button": 0},
      {"type": "pointerMove", "duration": 200, "origin": "viewport", "x": 300, "y": 400},
      {"type": "pointerUp", "button": 0}
    ]
  }]
}
```

Note: W3C Actions durations are in milliseconds. The Python API keeps `duration` in seconds and converts internally (`int(duration * 1000)`).

Files changed:

- `app/services/wda_service.py` — `tap()`, `swipe()`, `press_home()` methods rewritten
- `tests/test_wda_service.py` — corresponding test assertions updated

### 10.2 Coordinate space mismatch (retina pixels vs iOS device points)

`sim-capture` reports `virtualWidth`/`virtualHeight` as retina pixel dimensions (macOS window size * 2). `native_stream_service.get_point_dimensions()` returned these directly as the point coordinate space sent to the browser. The browser then calculated tap coordinates in this retina space, but WDA expects coordinates in iOS device points, which are half the retina values.

Example for iPhone 15 (393x852 iOS points):

- `sim-capture` virtual dimensions: 786x1704 (retina pixels)
- Browser tap at screen center sends: (393, 852)
- WDA interprets (393, 852) as bottom-right corner, not center
- Correct center coordinates for WDA: (196, 426)

Fix: `get_point_dimensions()` now divides virtual dimensions by 2 to convert from retina pixels to iOS device points:

```python
def get_point_dimensions(self) -> tuple[int, int]:
    if self.header:
        return (self.header.virtual_width // 2, self.header.virtual_height // 2)
    return (390, 844)
```

This works because `sim-capture` hardcodes a 2x retina multiplier in `ScreenCapture.swift`, and iOS device points equal macOS logical points at Physical Size.

File changed:

- `app/services/native_stream_service.py` — `get_point_dimensions()` method

### 10.3 What was not changed

- `input_text()` — already correct (active element + `/element/{id}/value`, matches device-stream)
- `_create_session()` — empty capabilities work for simulator WDA
- `_request_json()` retry logic — works unchanged with the new `/session/{id}/actions` paths
- `control_ws.py` — routing logic was correct
- `events.py` — event models were correct
- Frontend JavaScript — coordinate calculation was correct; only the server-reported point dimensions were wrong

## 11. Known Gaps / Follow-Up Candidates

These were not implemented in this change:

- physical-device WDA MJPEG support
- WDA-backed support for non-native modes
- WDA implementations for lock/siri/side-button/apple-pay/volume/shake
- full retirement of `idb` from the rest of the repo
- broader rework of legacy `VideoService`
- fix `sim-capture` to report macOS logical points as `virtualWidth`/`virtualHeight` natively (removing the need for the Python-side `// 2` workaround)

## 12. Most Relevant Files to Read First

If someone new is picking this up, start here in order:

1. `/Users/yasir/opensource/ios-bridge/app/services/wda_service.py`
2. `/Users/yasir/opensource/ios-bridge/app/api/websockets/control_ws.py`
3. `/Users/yasir/opensource/ios-bridge/app/api/websockets/native_stream_ws.py`
4. `/Users/yasir/opensource/ios-bridge/app/services/native_stream_service.py`
5. `/Users/yasir/opensource/ios-bridge/app/services/resource_manager.py`
6. `/Users/yasir/opensource/ios-bridge/templates/control.html`
7. `/Users/yasir/opensource/ios-bridge/static/index.html`
8. `/Users/yasir/opensource/ios-bridge/tests/test_wda_service.py`
9. `/Users/yasir/opensource/ios-bridge/tests/test_control_ws.py`
10. `/Users/yasir/opensource/ios-bridge/tests/test_native_stream_ws.py`

## 13. Short Executive Summary

What is now true:

- native stream still uses `sim-capture`
- native-mode input now routes to WDA, not `idb`
- WDA is auto-managed per simulator session
- native stream point dimensions now come from `sim-capture` header metadata
- unsupported native-mode hardware controls are explicitly disabled
- dependencies for Appium + XCUITest were installed and verified on this machine
