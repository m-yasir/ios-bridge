"""
Build manager for the sim-capture binary from device-stream project.
Handles cloning, building, and caching the ScreenCaptureKit-based capture tool.
"""

import platform
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from app.core.logging import logger


class SimCaptureBuildManager:
    """Manages building and caching the sim-capture binary"""

    REPO_URL = "https://github.com/HeiCg/device-stream.git"
    TOOLS_DIR = Path("tools/device-stream")
    BINARY_PATH = TOOLS_DIR / "tools" / "sim-capture" / ".build" / "release" / "sim-capture"

    def is_binary_available(self) -> bool:
        """Check if compiled binary exists and is executable"""
        return self.BINARY_PATH.exists() and self.BINARY_PATH.is_file()

    def get_binary_path(self) -> Optional[Path]:
        """Return path to binary if available, None otherwise"""
        if self.is_binary_available():
            return self.BINARY_PATH
        return None

    def ensure_binary(self) -> Path:
        """Clone repo and build if needed. Returns binary path or raises."""
        # 1. Check if binary already exists
        if self.is_binary_available():
            logger.info(f"sim-capture binary already available at {self.BINARY_PATH}")
            return self.BINARY_PATH

        # 2. Check macOS version >= 13 (ScreenCaptureKit requirement)
        self._check_macos_version()

        # 3. Check swift compiler is available
        self._check_swift_available()

        # 4. Clone repo with sparse checkout
        self._clone_repo()

        # 5. Build the binary
        self._build_binary()

        # 6. Verify binary was created
        if not self.is_binary_available():
            raise RuntimeError(
                "sim-capture build completed but binary not found at expected path. "
                f"Expected: {self.BINARY_PATH}"
            )

        logger.info(f"sim-capture binary built successfully at {self.BINARY_PATH}")
        return self.BINARY_PATH

    def _check_macos_version(self):
        """Verify macOS 13+ for ScreenCaptureKit support"""
        mac_ver = platform.mac_ver()[0]
        if not mac_ver:
            raise RuntimeError(
                "sim-capture requires macOS. Current platform does not appear to be macOS."
            )

        major_version = int(mac_ver.split(".")[0])
        if major_version < 13:
            raise RuntimeError(
                f"sim-capture requires macOS 13 (Ventura) or later for ScreenCaptureKit. "
                f"Current version: {mac_ver}"
            )

    def _check_swift_available(self):
        """Verify swift compiler is installed"""
        if not shutil.which("swift"):
            raise RuntimeError(
                "Swift compiler not found. Install Xcode or Xcode Command Line Tools "
                "to build sim-capture."
            )

    def _clone_repo(self):
        """Clone the device-stream repo with sparse checkout for sim-capture only"""
        if self.TOOLS_DIR.exists():
            # Check if it's already cloned
            if (self.TOOLS_DIR / ".git").exists():
                logger.info("device-stream repo already cloned, skipping clone")
                return
            # Directory exists but isn't a git repo — remove it
            shutil.rmtree(self.TOOLS_DIR)

        logger.info(f"Cloning device-stream repo (sparse checkout) to {self.TOOLS_DIR}...")

        self.TOOLS_DIR.parent.mkdir(parents=True, exist_ok=True)

        # Clone with sparse checkout
        subprocess.run(
            [
                "git", "clone",
                "--depth", "1",
                "--filter=blob:none",
                "--sparse",
                self.REPO_URL,
                str(self.TOOLS_DIR),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

        # Set sparse checkout to only include tools/sim-capture
        subprocess.run(
            ["git", "sparse-checkout", "set", "tools/sim-capture"],
            cwd=str(self.TOOLS_DIR),
            check=True,
            capture_output=True,
            text=True,
        )

        logger.info("device-stream repo cloned with sparse checkout (tools/sim-capture only)")

    def _build_binary(self):
        """Build the sim-capture binary using swift build"""
        sim_capture_dir = self.TOOLS_DIR / "tools" / "sim-capture"

        if not sim_capture_dir.exists():
            raise RuntimeError(
                f"sim-capture source directory not found at {sim_capture_dir}. "
                "Sparse checkout may have failed."
            )

        logger.info(f"Building sim-capture in {sim_capture_dir}...")

        result = subprocess.run(
            ["swift", "build", "-c", "release"],
            cwd=str(sim_capture_dir),
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            raise RuntimeError(
                f"sim-capture build failed (exit code {result.returncode}).\n"
                f"stdout: {result.stdout}\n"
                f"stderr: {result.stderr}"
            )

        logger.info("sim-capture built successfully")


# Global instance
sim_capture_build_manager = SimCaptureBuildManager()
