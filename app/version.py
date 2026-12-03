"""Runtime binary version inspection helpers."""

from __future__ import annotations

import platform
import shutil
import subprocess


_SUCCESSFUL_VERSIONS: dict[str, str] = {}


def _run_version(cmd: list[str]) -> str:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode != 0:
            return "unavailable"
        out = (res.stdout or res.stderr or "").strip().splitlines()
        return out[0].strip() if out else "unknown"
    except Exception:
        return "unavailable"


def get_versions() -> dict[str, str]:
    """Return installed tool versions, caching successful probes for this process."""
    commands = {
        "gallery_dl": ("gallery-dl", ["gallery-dl", "--version"]),
        "exiftool": ("exiftool", ["exiftool", "-ver"]),
        "ffmpeg": ("ffmpeg", ["ffmpeg", "-version"]),
    }
    versions = {"python": platform.python_version()}
    for name, (binary, command) in commands.items():
        cached = _SUCCESSFUL_VERSIONS.get(name)
        if cached:
            versions[name] = cached
            continue
        if shutil.which(binary) is None:
            versions[name] = "unavailable"
            continue
        version = _run_version(command)
        versions[name] = version
        if version not in ("unavailable", "unknown"):
            _SUCCESSFUL_VERSIONS[name] = version
    return versions
