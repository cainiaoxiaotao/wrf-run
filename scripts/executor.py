#!/usr/bin/env python3
"""Unified executor for WRF pipeline — local (subprocess) or remote (ssh-skill).

Usage:
    from executor import create_executor

    exe = create_executor(config)
    exe.connect()
    ec, out, err = exe.execute("hostname")
    exe.upload_file(Path("namelist.input"), "/remote/path/namelist.input")
    exe.disconnect()
"""

from __future__ import annotations

import json, os, shlex, subprocess
from pathlib import Path
from typing import Any


class Executor:
    """Abstract interface for command execution."""

    def connect(self) -> bool:
        raise NotImplementedError

    def disconnect(self) -> None:
        raise NotImplementedError

    def execute(self, command: str, cwd: str = "") -> tuple[int, str, str]:
        """Returns (exit_code, stdout, stderr)."""
        raise NotImplementedError

    def upload_file(self, local: Path, remote: str) -> bool:
        raise NotImplementedError

    def download_file(self, remote: str, local: Path) -> bool:
        raise NotImplementedError

    @property
    def connected(self) -> bool:
        raise NotImplementedError


# ── Local Executor ──────────────────────────────────────────────────────

class LocalExecutor(Executor):
    """Execute commands directly on the local Linux machine via bash."""

    def __init__(self, config: dict):
        self._cwd = config.get("cwd") or os.path.expanduser("~")
        self._env_prefix = ""
        nc = config.get("netcdf_lib", "")
        mp = config.get("mpich_bin", "")
        h5 = config.get("hdf5_lib", "")
        libs = ":".join(p for p in [nc, h5] if p)
        if libs:
            self._env_prefix += f"export LD_LIBRARY_PATH={libs}:$LD_LIBRARY_PATH && "
        if mp:
            self._env_prefix += f"export PATH={mp}:$PATH && "
        self._connected = False

    def connect(self) -> bool:
        self._connected = True
        return True

    def disconnect(self) -> None:
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def execute(self, command: str, cwd: str = "") -> tuple[int, str, str]:
        work_dir = cwd or self._cwd
        if work_dir in ("~", "$HOME"):
            work_dir = os.path.expanduser("~")
        full_cmd = f"cd {shlex.quote(work_dir)} && {self._env_prefix}{command}"
        try:
            r = subprocess.run(["bash", "-c", full_cmd], capture_output=True,
                             text=True, timeout=3600, encoding="utf-8", errors="replace")
            return r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired:
            return -1, "", "timeout"
        except Exception as e:
            return -1, "", str(e)

    def upload_file(self, local: Path, remote: str) -> bool:
        try:
            subprocess.run(["cp", str(local), remote], check=True)
            return True
        except Exception:
            return False

    def download_file(self, remote: str, local: Path) -> bool:
        try:
            local.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cp", remote, str(local)], check=True)
            return True
        except Exception:
            return False


# ── Remote Executor (ssh-skill) ─────────────────────────────────────────

def _find_ssh_skill_scripts() -> Path | None:
    """Find ssh-skill scripts directory. Checks multiple locations."""
    candidates = [
        Path.home() / ".claude" / "skills" / "ssh-skill" / "scripts",
        Path(__file__).resolve().parent.parent / "vendor" / "ssh-skill" / "scripts",
        Path(__file__).resolve().parent.parent.parent / ".claude" / "skills" / "ssh-skill" / "scripts",
        Path(__file__).resolve().parent.parent.parent / "code" / "V2" / ".claude" / "skills" / "ssh-skill" / "scripts",
    ]
    for c in candidates:
        if (c / "ssh_execute.py").exists():
            return c
    return None


class RemoteExecutor(Executor):
    """Execute commands on remote server via ssh-skill."""

    def __init__(self, config: dict):
        self._alias = config.get("ssh_alias", "")
        self._host = config.get("host", "")
        self._user = config.get("user", "")
        self._port = config.get("port", 22)
        self._password = config.get("password", "")
        self._cwd = config.get("cwd") or "$HOME"
        self._connected = False
        self._env_prefix = ""
        nc = config.get("netcdf_lib", "")
        mp = config.get("mpich_bin", "")
        h5 = config.get("hdf5_lib", "")
        libs = ":".join(p for p in [nc, h5] if p)
        if libs:
            self._env_prefix += f"export LD_LIBRARY_PATH={libs}:$LD_LIBRARY_PATH && "
        if mp:
            self._env_prefix += f"export PATH={mp}:$PATH && "

        self._scripts_dir = _find_ssh_skill_scripts()
        if self._scripts_dir is None:
            raise RuntimeError(
                "ssh-skill not found. Install it:\n"
                "  git clone <ssh-skill-repo> ~/.claude/skills/ssh-skill"
            )

    def connect(self) -> bool:
        # Register alias if needed
        self._run_skill("ssh_config_manager_v3.py", "find", self._alias, check=False)
        # Start daemon
        self._run_skill("ssh_daemon.py", "start", check=False)
        # Test
        ec, out, _ = self.execute("echo OK")
        self._connected = (ec == 0 and "OK" in out)
        return self._connected

    def disconnect(self) -> None:
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def execute(self, command: str, cwd: str = "") -> tuple[int, str, str]:
        work_dir = cwd or self._cwd
        if work_dir in ("~", "$HOME"):
            work_dir = "$HOME"
        quoted = shlex.quote(work_dir)
        wrapped = f"cd {quoted} && {self._env_prefix}{command}"
        ec, raw, err = self._run_skill("ssh_execute.py", self._alias, wrapped)
        try:
            data = json.loads(raw) if raw else {}
            return data.get("exit_code", ec), data.get("stdout", ""), data.get("stderr", err)
        except json.JSONDecodeError:
            return ec, raw, err

    def upload_file(self, local: Path, remote: str) -> bool:
        ec, raw, _ = self._run_skill("ssh_upload.py", self._alias, str(local), remote, check=False)
        try:
            return json.loads(raw).get("success", ec == 0)
        except Exception:
            return ec == 0

    def download_file(self, remote: str, local: Path) -> bool:
        local.parent.mkdir(parents=True, exist_ok=True)
        ec, raw, _ = self._run_skill("ssh_download.py", self._alias, remote, str(local), check=False)
        try:
            return json.loads(raw).get("success", ec == 0)
        except Exception:
            return ec == 0

    def _run_skill(self, script: str, *args: str, check: bool = True, timeout: int = 3600) -> tuple[int, str, str]:
        cmd = ["python", str(self._scripts_dir / script)] + list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout, encoding="utf-8", errors="replace")
            return r.returncode, r.stdout, r.stderr
        except subprocess.TimeoutExpired:
            return -1, "", "timeout"
        except Exception as e:
            return -1, "", str(e)


# ── Factory ─────────────────────────────────────────────────────────────

def create_executor(config: dict) -> Executor:
    """Create the appropriate executor based on config."""
    mode = config.get("mode", "local")
    if mode == "remote":
        return RemoteExecutor(config)
    return LocalExecutor(config)
