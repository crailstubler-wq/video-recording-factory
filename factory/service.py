from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional
from urllib.request import urlopen

SERVICE_LABEL = "com.videofactory.workbench"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"
LOG_DIR = Path.home() / "Library" / "Logs" / "video-recording-factory"
STDOUT_LOG = LOG_DIR / "workbench.log"
STDERR_LOG = LOG_DIR / "workbench.err.log"


def _gui_domain() -> str:
    return f"gui/{os.getuid()}"


def _service_target() -> str:
    return f"{_gui_domain()}/{SERVICE_LABEL}"


def build_launchd_plist(root_dir: Path, host: str = "127.0.0.1", port: int = 8765) -> Dict:
    root_dir = Path(root_dir).resolve()
    home = str(Path.home())
    env_path = f"/opt/homebrew/bin:/opt/homebrew/sbin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    return {
        "Label": SERVICE_LABEL,
        "ProgramArguments": [
            sys.executable,
            "-u",
            "-m",
            "factory.cli",
            "ui",
            "--host",
            host,
            "--port",
            str(int(port)),
            "--no-open",
        ],
        "WorkingDirectory": str(root_dir),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 5,
        "StandardOutPath": str(STDOUT_LOG),
        "StandardErrorPath": str(STDERR_LOG),
        "EnvironmentVariables": {
            "PATH": env_path,
            "PYTHONUNBUFFERED": "1",
            "LANG": "zh_CN.UTF-8",
            "LC_ALL": "zh_CN.UTF-8",
        },
    }


def _http_alive(host: str = "127.0.0.1", port: int = 8765, timeout: float = 1.5) -> bool:
    try:
        with urlopen(f"http://{host}:{port}/api/status", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _launchctl_loaded() -> bool:
    res = subprocess.run(
        ["launchctl", "print", _service_target()],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def install_service(root_dir: Path, host: str = "127.0.0.1", port: int = 8765) -> Dict[str, object]:
    if sys.platform != "darwin":
        raise RuntimeError("常驻服务安装目前仅支持 macOS launchd。")

    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # Stop any existing service before updating plist
    if _launchctl_loaded():
        subprocess.run(["launchctl", "bootout", _service_target()], capture_output=True)
        time.sleep(0.5)

    plist_data = build_launchd_plist(root_dir, host=host, port=port)
    with PLIST_PATH.open("wb") as fh:
        plistlib.dump(plist_data, fh, sort_keys=False)

    res = subprocess.run(
        ["launchctl", "bootstrap", _gui_domain(), str(PLIST_PATH)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap 失败: {(res.stderr or res.stdout).strip()}")

    subprocess.run(["launchctl", "kickstart", "-k", _service_target()], capture_output=True)

    ready = False
    for _ in range(20):
        if _http_alive(host, port):
            ready = True
            break
        time.sleep(0.3)

    return {
        "label": SERVICE_LABEL,
        "plist": str(PLIST_PATH),
        "url": f"http://{host}:{port}",
        "stdout_log": str(STDOUT_LOG),
        "stderr_log": str(STDERR_LOG),
        "ready": ready,
    }


def restart_service(host: str = "127.0.0.1", port: int = 8765) -> bool:
    if not _launchctl_loaded():
        raise RuntimeError("常驻服务尚未安装，请先运行 `python3 -m factory.cli service install`。")
    res = subprocess.run(["launchctl", "kickstart", "-k", _service_target()], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"重启服务失败: {(res.stderr or res.stdout).strip()}")
    for _ in range(20):
        if _http_alive(host, port):
            return True
        time.sleep(0.3)
    return False


def stop_service(remove_plist: bool = False) -> None:
    if _launchctl_loaded():
        subprocess.run(["launchctl", "bootout", _service_target()], capture_output=True)
    if remove_plist and PLIST_PATH.exists():
        PLIST_PATH.unlink()


def service_status(host: str = "127.0.0.1", port: int = 8765) -> Dict[str, object]:
    loaded = _launchctl_loaded()
    pid: Optional[int] = None
    if loaded:
        res = subprocess.run(["launchctl", "print", _service_target()], capture_output=True, text=True)
        for line in res.stdout.splitlines():
            s = line.strip()
            if s.startswith("pid = "):
                try:
                    pid = int(s.split("=", 1)[1].strip())
                except ValueError:
                    pid = None
                break
    return {
        "label": SERVICE_LABEL,
        "installed": PLIST_PATH.is_file(),
        "loaded": loaded,
        "pid": pid,
        "http_ok": _http_alive(host, port),
        "url": f"http://{host}:{port}",
        "plist": str(PLIST_PATH),
        "stdout_log": str(STDOUT_LOG),
        "stderr_log": str(STDERR_LOG),
    }
