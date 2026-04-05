# Native Stream Input Handoff

## Summary

Native Stream input had more than one failure mode.

1. The browser was not sending native-mode canvas gestures to the simulator at all.
2. Even after fixing that, the page still booted into the legacy `video` mode first, and that path heavily uses `idb`, which interferes with input commands.
3. Native frame capture itself is currently blocked by macOS ScreenCaptureKit permission denial on this machine.

## What Was Changed

### Frontend input dispatch fix

In both:

- `templates/control.html`
- `static/index.html`

`handleTap()` and `handleSwipe()` originally only sent events for:

- `screenshot` via `screenshotWs`
- `video` via `controlWs`

`native` mode was excluded, so the UI showed "Tapped/Swiped" but sent nothing.

This was patched so:

- `native` and `video` both use `controlWs`
- websocket `readyState` is checked before claiming success
- the UI now shows `Control connection not available` instead of falsely reporting success

### Default mode change

The control page previously initialized with:

```js
let currentMode = 'video';
switchMode('video');
```

This was changed to start in native mode instead:

```js
let currentMode = 'native';
switchMode(currentMode);
```

For the Jinja template version, the initial coordinate state is also seeded from `session_info`:

```js
let pixelWidth = {{ session_info.stream_width or 0 }}, pixelHeight = {{ session_info.stream_height or 0 }};
let pointWidth = {{ session_info.device_width or 390 }}, pointHeight = {{ session_info.device_height or 844 }};
```

This avoids starting from the wrong hardcoded `390x844` fallback when the session already knows the device dimensions.

## Important Findings From Logs

### 1. Native Stream websocket path worked, but ScreenCaptureKit was denied

Observed in live server logs after restart:

```text
sim-capture exited immediately. stderr:
[sim-capture] Error: Error Domain=com.apple.ScreenCaptureKit.SCStreamErrorDomain Code=-3801
"The user declined TCCs for application, window, display capture"
```

Meaning:

- `sim-capture` is being launched correctly
- macOS Screen Recording / ScreenCaptureKit permission is not granted for the server process

Until that permission is granted, native streaming itself may fail even if input is fixed.

### 2. `idb ui tap` works directly, but often fails from the live app

Direct shell test outside the sandbox succeeded:

- `idb ui tap 100 100 --udid 80007944-61D2-4079-BB94-25440D6F3E98` -> success in about 1s
- `idb ui swipe ...` -> success
- `idb describe --udid ...` -> success and returned `width_points=375`, `height_points=667`

But from the running app logs, input often failed with:

```text
Tap error: Command '['idb', 'ui', 'tap', ...]' timed out after 2.0 seconds
```

and later:

```text
❌ Tap failed: Failed to connect to companion at address
DomainSocketAddress(path='/tmp/idb/80007944-61D2-4079-BB94-25440D6F3E98_companion.sock'):
[Errno 61] Connection refused
```

Meaning:

- the backend control websocket is receiving the tap
- the failure is in the input backend layer, not the canvas gesture code

### 3. The legacy `video` mode is probably starving `idb`

This is the biggest remaining issue.

`VideoService` looks like it is using `idb video-stream`, but it does not actually decode that stream. Instead, while that process is active, it repeatedly captures screenshots:

From `app/services/video_service.py`:

```python
def _process_idb_video_stream(self):
    screenshot_data = self.screenshot_service.capture_ultra_fast_screenshot()
```

and `ScreenshotService.capture_screenshot()` calls:

```python
idb screenshot --udid <udid> <tempfile>
```

So the old video path effectively does this:

- start `idb video-stream`
- repeatedly call `idb screenshot`
- also call `idb describe`
- also try `idb ui tap/swipe`

That is likely why:

- `idb describe` times out in app logs
- `idb ui tap` times out or gets connection refused

This also explains why native input could still appear broken if the page first entered `video` mode or an older tab was still connected.

## Reproduced Evidence

### Session under test

- Session ID: `0c709a3f-cd22-4110-b523-bba76b2e8150`
- UDID: `80007944-61D2-4079-BB94-25440D6F3E98`
- Device: `iPhone SE (3rd generation)`

### Correct logical dimensions from `idb describe`

Returned:

- `width_points=375`
- `height_points=667`

This confirmed the previous `390x844` fallback was wrong for this simulator.

## Recommended Next Steps

### 1. Stop relying on the legacy `video` path when testing native input

Already mitigated by defaulting the control page to native mode, but it would be better to:

- avoid auto-starting `video` anywhere in control flows
- make sure old tabs are closed before retesting

### 2. Grant Screen Recording permission to the process launching `python run.py`

Needed for `sim-capture` / ScreenCaptureKit.

Without this, Native Stream frame delivery will fail even if input works.

### 3. Remove `idb describe` from hot paths

Current code repeatedly calls `idb describe` and times out in live usage.

Good follow-up:

- cache logical dimensions per session/device
- prefer `session_info` dimensions when already known
- for native stream specifically, use the protocol header from `sim-capture`

Note:

`sim-capture` already provides:

- `realWidth`
- `realHeight`
- `virtualWidth`
- `virtualHeight`

Those values should be used by the native stream path rather than calling `idb describe` again.

### 4. Fix `NativeStreamWebSocket` to use `sim-capture` header dimensions

Right now it still does:

```python
point_width, point_height = await self.device_service.get_point_dimensions()
```

This should likely become:

- use `native_service.header.virtual_width`
- use `native_service.header.virtual_height`

or a service method that exposes those values once the header is parsed.

That would remove the extra `idb describe` dependency from the native path.

### 5. Consider isolating or retiring the current `VideoService`

The current implementation is misleading and probably harmful under load because it mixes:

- `idb video-stream`
- `idb screenshot`
- `idb ui`
- `idb describe`

If kept, it should be reworked so it does not contend with input.

## Files Most Relevant To Continue Work

- `templates/control.html`
- `static/index.html`
- `app/api/websockets/native_stream_ws.py`
- `app/services/native_stream_service.py`
- `app/services/device_service.py`
- `app/services/video_service.py`
- `app/services/screenshot_service.py`
- `optimized-streaming.md`

## Validation Status

Done:

- restarted server
- checked live logs
- verified control websocket receives tap commands
- verified direct `idb ui tap/swipe` works outside the app
- confirmed native stream currently hits ScreenCaptureKit TCC denial
- patched frontend native input dispatch
- changed control page default mode to native

Not fully completed:

- end-to-end confirmation of tap/swipe in native mode after granting Screen Recording permission
- removal of `idb describe` dependency from native websocket flow
- elimination of `VideoService` / `idb screenshot` contention
