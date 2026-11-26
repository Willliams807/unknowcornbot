"""Real, local LoRA training process management.

This module deliberately separates a prepared dataset snapshot from a completed
fine-tune.  A job is only marked ``completed`` by ``train_lora_worker.py`` after
PEFT adapter files have been written successfully.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app_paths import APP_ROOT, RESOURCE_ROOT


TRAINING_DEPENDENCIES = ("torch", "transformers", "peft", "accelerate")
TERMINAL_STATUSES = frozenset({"completed", "failed", "blocked", "cancelled"})


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


class TrainingExecutor:
    """Preflight and launch one genuine PEFT LoRA worker per job.

    The packaged bot does not pretend its embedded PyInstaller runtime is a
    training environment.  A separate Python interpreter is selected through
    ``TRAINING_PYTHON`` or ``data/training-venv/Scripts/python.exe``.
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        python_executable: str | Path | None = None,
        worker_path: Path | None = None,
        allow_cpu: bool | None = None,
        quantization: str | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.jobs_dir = self.data_dir / "training-jobs"
        self.worker_path = (worker_path or (RESOURCE_ROOT / "train_lora_worker.py")).resolve()
        self._explicit_python = str(python_executable).strip() if python_executable else None
        self.allow_cpu = (
            allow_cpu
            if allow_cpu is not None
            else os.getenv("TRAINING_ALLOW_CPU", "0").strip().lower() in {"1", "true", "yes"}
        )
        requested_quantization = (quantization or os.getenv("TRAINING_QUANTIZATION", "none"))
        self.quantization = requested_quantization.strip().lower()
        if self.quantization not in {"none", "4bit"}:
            self.quantization = "none"
        self._processes: dict[int, subprocess.Popen[bytes]] = {}
        self._preflight_cache: tuple[float, dict[str, Any]] | None = None

    def python_executable(self) -> Path | None:
        candidates: list[Path] = []
        configured = self._explicit_python or os.getenv("TRAINING_PYTHON", "").strip()
        if configured:
            candidates.append(Path(configured).expanduser())
        if os.name == "nt":
            candidates.extend(
                [
                    self.data_dir / "training-venv" / "Scripts" / "python.exe",
                    APP_ROOT / ".training-venv" / "Scripts" / "python.exe",
                ]
            )
        else:
            candidates.extend(
                [
                    self.data_dir / "training-venv" / "bin" / "python",
                    APP_ROOT / ".training-venv" / "bin" / "python",
                ]
            )
        if not getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable))
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved.is_file():
                return resolved
        return None

    def preflight(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if not force and self._preflight_cache and now - self._preflight_cache[0] < 30:
            return dict(self._preflight_cache[1])
        python = self.python_executable()
        if python is None:
            result = {
                "available": False,
                "reason": "training_python_not_found",
                "python_configured": False,
                "dependencies": {name: False for name in TRAINING_DEPENDENCIES},
                "cuda_available": False,
                "allow_cpu": self.allow_cpu,
                "quantization": self.quantization,
            }
            self._preflight_cache = (now, result)
            return dict(result)
        dependency_names = TRAINING_DEPENDENCIES + (
            ("bitsandbytes",) if self.quantization == "4bit" else ()
        )
        probe = (
            "import importlib.util,json;"
            f"names={dependency_names!r};"
            "deps={n:importlib.util.find_spec(n) is not None for n in names};"
            "cuda=False;device=None;"
            "exec('if deps[\\\"torch\\\"]:\\n import torch\\n cuda=torch.cuda.is_available()"
            "\\n device=torch.cuda.get_device_name(0) if cuda else None');"
            "print(json.dumps({'dependencies':deps,'cuda_available':cuda,'device':device}))"
        )
        try:
            completed = subprocess.run(
                [str(python), "-c", probe],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            line = next(
                (line for line in reversed(completed.stdout.splitlines()) if line.strip().startswith("{")),
                "",
            )
            details = json.loads(line) if completed.returncode == 0 and line else {}
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            details = {}
        dependencies = details.get("dependencies")
        if not isinstance(dependencies, dict):
            dependencies = {name: False for name in TRAINING_DEPENDENCIES}
        dependencies = {name: bool(dependencies.get(name)) for name in dependency_names}
        cuda_available = bool(details.get("cuda_available"))
        missing = [name for name, installed in dependencies.items() if not installed]
        if missing:
            reason = "training_dependencies_missing"
        elif not cuda_available and not self.allow_cpu:
            reason = "cuda_unavailable"
        elif not self.worker_path.is_file():
            reason = "training_worker_missing"
        else:
            reason = None
        result = {
            "available": reason is None,
            "reason": reason,
            "python_configured": True,
            "dependencies": dependencies,
            "cuda_available": cuda_available,
            "device": details.get("device"),
            "allow_cpu": self.allow_cpu,
            "quantization": self.quantization,
        }
        self._preflight_cache = (now, result)
        return dict(result)

    def _job_dir(self, job_id: int) -> Path:
        if isinstance(job_id, bool) or job_id < 1:
            raise ValueError("invalid training job id")
        return self.jobs_dir / str(job_id)

    def status(self, job_id: int) -> dict[str, Any]:
        job_dir = self._job_dir(job_id)
        status_path = job_dir / "status.json"
        state = _read_json(status_path)
        if state is None:
            return {"job_id": job_id, "status": "prepared"}
        process = self._processes.get(job_id)
        if process is not None:
            exit_code = process.poll()
            if exit_code is not None:
                # The worker normally writes a terminal state itself. If it was
                # terminated before that handler ran, do not leave the UI stuck
                # on queued/running forever.
                latest = _read_json(status_path) or state
                if latest.get("status") in {"queued", "running"}:
                    latest.update(
                        {
                            "status": "failed",
                            "phase": "failed",
                            "reason": "training_worker_exited_without_status",
                            "exit_code": exit_code,
                            "updated_at": time.time(),
                        }
                    )
                    _atomic_json(status_path, latest)
                state = latest
                self._processes.pop(job_id, None)
        state["job_id"] = job_id
        return state

    def log_tail(self, job_id: int, max_bytes: int = 32_000) -> str:
        state = self.status(job_id)
        relative = state.get("log_file")
        if not isinstance(relative, str) or not relative:
            return ""
        job_dir = self._job_dir(job_id).resolve()
        log_path = (job_dir / relative).resolve()
        if job_dir not in log_path.parents or not log_path.is_file():
            return ""
        try:
            with log_path.open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                size = stream.tell()
                stream.seek(max(0, size - max(1024, min(max_bytes, 128_000))))
                return stream.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def start(self, job: dict[str, Any]) -> dict[str, Any]:
        job_id = int(job["id"])
        current = self.status(job_id)
        process = self._processes.get(job_id)
        if current.get("status") in {"queued", "running"}:
            raise RuntimeError("training_job_already_running")
        check = self.preflight(force=True)
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        if not check["available"]:
            state = {
                "job_id": job_id,
                "status": "blocked",
                "reason": check["reason"],
                "updated_at": time.time(),
                "preflight": check,
            }
            _atomic_json(job_dir / "status.json", state)
            return state
        python = self.python_executable()
        if python is None:  # Kept defensive in case the interpreter disappeared after preflight.
            raise RuntimeError("training_python_not_found")
        attempt = time.strftime("%Y%m%d-%H%M%S")
        attempt_dir = job_dir / "runs" / attempt
        suffix = 1
        while attempt_dir.exists():
            suffix += 1
            attempt_dir = job_dir / "runs" / f"{attempt}-{suffix}"
        attempt_dir.mkdir(parents=True)
        payload_path = attempt_dir / "job.json"
        output_dir = attempt_dir / "adapter"
        log_path = attempt_dir / "training.log"
        payload = {
            "job_id": job_id,
            "base_model": str(job["base_model"]),
            "output_model": str(job["output_model"]),
            "system_prompt": str(job["system_prompt"]),
            "prompt_sha256": str(job["prompt_sha256"]),
            "config": dict(job["config"]),
            "samples": list(job["samples"]),
            "allow_cpu": self.allow_cpu,
            "quantization": self.quantization,
        }
        _atomic_json(payload_path, payload)
        status_path = job_dir / "status.json"
        relative_log = log_path.relative_to(job_dir).as_posix()
        command = [
            str(python),
            "-u",
            str(self.worker_path),
            "--payload",
            str(payload_path),
            "--output",
            str(output_dir),
            "--status",
            str(status_path),
            "--log-file",
            relative_log,
        ]
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        environment.setdefault("TOKENIZERS_PARALLELISM", "false")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        state = {
            "job_id": job_id,
            "status": "queued",
            "pid": None,
            "started_at": time.time(),
            "updated_at": time.time(),
            "log_file": relative_log,
            "output_dir": output_dir.relative_to(job_dir).as_posix(),
            "preflight": check,
        }
        _atomic_json(status_path, state)
        try:
            with log_path.open("ab") as log_stream:
                process = subprocess.Popen(
                    command,
                    cwd=str(attempt_dir),
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=log_stream,
                    stderr=subprocess.STDOUT,
                    shell=False,
                    creationflags=creationflags,
                )
        except OSError as exc:
            state.update(
                {
                    "status": "failed",
                    "reason": "training_process_start_failed",
                    "error_type": type(exc).__name__,
                    "updated_at": time.time(),
                }
            )
            _atomic_json(status_path, state)
            return state
        self._processes[job_id] = process
        # The worker may already have advanced the status to ``running``. Do
        # not overwrite that state with ``queued`` after spawning it.
        latest = _read_json(status_path) or state
        if latest.get("status") == "queued":
            latest["pid"] = process.pid
            latest["updated_at"] = time.time()
            _atomic_json(status_path, latest)
        return latest

