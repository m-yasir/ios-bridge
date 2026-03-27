# iOS Bridge macOS Install Instructions

This document covers the setup needed on a new Mac for the current `ios-bridge` repository, with special attention to the native-stream + WDA integration.

It separates:

- Required setup for the current native-stream WDA path
- Required setup for the repo in general
- Optional or legacy dependencies that are still used by non-native paths

## 1. Platform Assumptions

Recommended baseline:

- macOS 13 or newer
- Xcode installed
- Xcode Command Line Tools installed
- Python 3.11+ available as `python3`
- Node.js 18+ and npm available

The native-stream implementation uses:

- `sim-capture` from `device-stream` for native simulator frame capture
- Appium WebDriverAgent for simulator input in native mode

## 2. Install Xcode and Apple Tooling

Install Xcode from the App Store, then run:

```bash
xcode-select --install
sudo xcode-select -switch /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept
```

Verify:

```bash
xcodebuild -version
xcrun simctl list devices
swift --version
```

Notes:

- `sim-capture` requires Swift/Xcode toolchains.
- WDA build/install/start also depends on `xcodebuild` and `simctl`.

## 3. Install Homebrew

If Homebrew is not already installed:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Then make sure your shell loads it. On Apple Silicon that is usually:

```bash
eval "$(/opt/homebrew/bin/brew shellenv)"
```

## 4. Install Python

If needed:

```bash
brew install python
```

Verify:

```bash
python3 --version
pip3 --version
```

## 5. Install Node.js and npm

If needed, install via `nvm` or Homebrew. Example with Homebrew:

```bash
brew install node
```

Verify:

```bash
node --version
npm --version
```

## 6. Clone the Repository

```bash
git clone <your-ios-bridge-repo-url>
cd ios-bridge
```

## 7. Create a Python Virtual Environment

Recommended:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip
pip install -r requirements.txt
```

Verify imports:

```bash
python3 -m compileall app tests
```

## 8. Install Appium and the XCUITest Driver

This is required for the native-stream WDA input backend.

Install Appium globally:

```bash
npm install -g appium
```

Install the XCUITest driver:

```bash
appium driver install xcuitest
```

Verify:

```bash
appium --version
appium driver list --installed
appium driver doctor xcuitest
```

Expected result:

- `xcuitest` shows up as installed
- doctor completes with no required fixes

## 9. Verify the Local WebDriverAgent Project Exists

The current implementation expects Appium's WDA project at:

```bash
~/.appium/node_modules/appium-xcuitest-driver/node_modules/appium-webdriveragent/WebDriverAgent.xcodeproj
```

Check it:

```bash
ls ~/.appium/node_modules/appium-xcuitest-driver
ls ~/.appium/node_modules/appium-xcuitest-driver/node_modules/appium-webdriveragent
ls ~/.appium/node_modules/appium-xcuitest-driver/node_modules/appium-webdriveragent/WebDriverAgent.xcodeproj
```

If your Appium installation puts WDA somewhere else, set:

```bash
export IOS_BRIDGE_WDA_DIR="/absolute/path/to/appium-webdriveragent"
```

Important:

- `IOS_BRIDGE_WDA_DIR` should point to the WDA directory
- not directly to the `.xcodeproj`

## 10. Install `applesimutils`

The XCUITest doctor expects this and simulator workflows often depend on it.

```bash
brew tap wix/brew
brew install applesimutils
```

Verify:

```bash
which applesimutils
applesimutils --version
```

## 11. Install `ffmpeg`

`ffmpeg` is not required for the native-stream WDA path itself, but this repo still has legacy video paths that use it.

Install:

```bash
brew install ffmpeg
```

Verify:

```bash
ffmpeg -version
```

## 12. Install `idb` for Legacy and Non-Native Paths

The repo still uses `idb` for:

- non-native input paths
- screenshots in some flows
- some session/device dimension queries
- debug and legacy video code paths

Install:

```bash
python3 -m pip install fb-idb
```

Verify:

```bash
idb list-targets
```

Notes:

- native mode now uses WDA for input, but `idb` is still part of the broader repo.
- do not remove it unless the rest of the repo has also been migrated.

## 13. Grant macOS Permissions

### Screen Recording

Native Stream uses ScreenCaptureKit through `sim-capture`. The process that launches ios-bridge must have Screen Recording permission.

Grant:

- System Settings
- Privacy & Security
- Screen Recording
- enable the terminal or app that runs `python3 run.py`

If not granted, native stream may fail with ScreenCaptureKit permission errors.

### Developer / Automation Prompts

The first WDA build or simulator automation run may trigger Xcode/macOS prompts. Approve them.

## 14. First-Time Native Stream Build Behavior

On first native-stream use, ios-bridge will:

1. ensure the local `tools/device-stream` checkout exists
2. build `tools/sim-capture`
3. build WebDriverAgent for the target simulator
4. install WDA into the simulator
5. start WDA on a per-simulator localhost port

This first run is slower than later runs because build artifacts are being created.

## 15. Recommended Verification Sequence

### Verify simulators work

```bash
xcrun simctl list devices
```

### Verify Appium/XCUITest setup

```bash
appium driver list --installed
appium driver doctor xcuitest
```

### Verify Python env and repo imports

```bash
source .venv/bin/activate
python3 -m unittest discover -s tests -p 'test_*.py'
```

### Start ios-bridge

Use the repo's normal startup command. For example:

```bash
source .venv/bin/activate
python3 run.py
```

Then open a simulator session and test:

- native stream connects
- tap works in native mode
- swipe works in native mode
- text input works in native mode
- Home works in native mode

## 16. Troubleshooting

### `appium driver list --installed` says `~/.appium` is not writable

This can happen if Appium was installed from a restricted environment or with the wrong ownership.

Check:

```bash
ls -ld ~/.appium ~/.appium/node_modules
```

Fix ownership if needed:

```bash
sudo chown -R "$USER":staff ~/.appium
```

### Native stream fails with ScreenCaptureKit permission errors

Grant Screen Recording permission to the process launching ios-bridge.

### WDA project not found

Either:

- install Appium + `xcuitest` correctly, or
- set `IOS_BRIDGE_WDA_DIR` to the local Appium WebDriverAgent directory

### Native mode works for frames but not input

Check:

```bash
appium driver doctor xcuitest
```

Then inspect:

- WDA logs under `/tmp/ios-bridge-wda/<UDID>/wda.log`
- ios-bridge server logs

### Non-native modes still fail

Remember that native mode migration only changed native-mode input. The rest of the repo may still require:

- `idb`
- `ffmpeg`
- existing simulator/image tooling

## 17. Fresh-Machine Command Summary

For a machine that has nothing installed yet, this is the shortest practical setup sequence:

```bash
xcode-select --install
sudo xcode-select -switch /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept

/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
eval "$(/opt/homebrew/bin/brew shellenv)"

brew install python node ffmpeg
brew tap wix/brew
brew install applesimutils

npm install -g appium
appium driver install xcuitest

git clone <your-ios-bridge-repo-url>
cd ios-bridge
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip
pip install -r requirements.txt
python3 -m pip install fb-idb

appium driver doctor xcuitest
python3 -m unittest discover -s tests -p 'test_*.py'
```

After that, grant Screen Recording permission and start ios-bridge.
