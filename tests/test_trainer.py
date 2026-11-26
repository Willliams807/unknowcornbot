import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from trainer import TrainingExecutor


class TrainingExecutorTests(unittest.TestCase):
    def make_executor(self, root: Path, **kwargs):
        python = root / "python.exe"
        python.write_bytes(b"")
        worker = root / "worker.py"
        worker.write_text("# worker", encoding="utf-8")
        return TrainingExecutor(
            root / "data", python_executable=python, worker_path=worker, **kwargs
        )

    def complete_probe(self, cuda=True):
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "dependencies": {
                        "torch": True,
                        "transformers": True,
                        "peft": True,
                        "accelerate": True,
                    },
                    "cuda_available": cuda,
                    "device": "Test GPU" if cuda else None,
                }
            ),
            stderr="",
        )

    def test_preflight_requires_dependencies_and_cuda(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root)
            missing = self.complete_probe()
            missing.stdout = json.dumps(
                {
                    "dependencies": {"torch": True, "transformers": False},
                    "cuda_available": True,
                }
            )
            with patch("trainer.subprocess.run", return_value=missing):
                result = executor.preflight(force=True)
            self.assertFalse(result["available"])
            self.assertEqual(result["reason"], "training_dependencies_missing")
            with patch("trainer.subprocess.run", return_value=self.complete_probe(cuda=False)):
                result = executor.preflight(force=True)
            self.assertFalse(result["available"])
            self.assertEqual(result["reason"], "cuda_unavailable")

    def test_blocked_start_writes_honest_status_without_spawning(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root)
            job = {"id": 7}
            with patch.object(
                executor,
                "preflight",
                return_value={"available": False, "reason": "cuda_unavailable"},
            ), patch("trainer.subprocess.Popen") as popen:
                state = executor.start(job)
            popen.assert_not_called()
            self.assertEqual(state["status"], "blocked")
            persisted = executor.status(7)
            self.assertEqual(persisted["reason"], "cuda_unavailable")

    def test_start_freezes_payload_and_launches_without_shell(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root, allow_cpu=True)
            job = {
                "id": 3,
                "base_model": "local/model",
                "output_model": "adapter-v1",
                "system_prompt": "prompt",
                "prompt_sha256": "abc",
                "config": {
                    "epochs": 1,
                    "learning_rate": 0.0002,
                    "batch_size": 1,
                    "max_length": 128,
                    "lora_r": 8,
                    "lora_alpha": 16,
                },
                "samples": [{"user_text": "hi", "assistant_text": "hello"}],
            }
            process = MagicMock()
            process.pid = 123
            with patch.object(
                executor,
                "preflight",
                return_value={"available": True, "reason": None},
            ), patch("trainer.subprocess.Popen", return_value=process) as popen:
                state = executor.start(job)
            self.assertEqual(state["status"], "queued")
            self.assertEqual(state["pid"], 123)
            self.assertFalse(popen.call_args.kwargs["shell"])
            payloads = list((root / "data" / "training-jobs" / "3" / "runs").glob("*/job.json"))
            self.assertEqual(len(payloads), 1)
            payload = json.loads(payloads[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["samples"][0]["assistant_text"], "hello")

    def test_start_does_not_regress_worker_running_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root, allow_cpu=True)
            job = {
                "id": 4,
                "base_model": "local/model",
                "output_model": "adapter-v1",
                "system_prompt": "prompt",
                "prompt_sha256": "abc",
                "config": {},
                "samples": [{"user_text": "hi", "assistant_text": "hello"}],
            }
            process = MagicMock(pid=456)

            def worker_started(*args, **kwargs):
                status_path = root / "data" / "training-jobs" / "4" / "status.json"
                state = json.loads(status_path.read_text(encoding="utf-8"))
                state["status"] = "running"
                status_path.write_text(json.dumps(state), encoding="utf-8")
                return process

            with patch.object(
                executor,
                "preflight",
                return_value={"available": True, "reason": None},
            ), patch("trainer.subprocess.Popen", side_effect=worker_started):
                state = executor.start(job)
            self.assertEqual(state["status"], "running")

    def test_status_marks_silent_worker_exit_as_failed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root)
            job_dir = root / "data" / "training-jobs" / "5"
            job_dir.mkdir(parents=True)
            (job_dir / "status.json").write_text(
                json.dumps({"status": "running", "phase": "training"}),
                encoding="utf-8",
            )
            process = MagicMock()
            process.poll.return_value = 9
            executor._processes[5] = process
            state = executor.status(5)
            self.assertEqual(state["status"], "failed")
            self.assertEqual(state["reason"], "training_worker_exited_without_status")
            self.assertEqual(state["exit_code"], 9)

    def test_log_tail_cannot_escape_job_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executor = self.make_executor(root)
            job_dir = root / "data" / "training-jobs" / "2"
            job_dir.mkdir(parents=True)
            (root / "secret.txt").write_text("secret", encoding="utf-8")
            (job_dir / "status.json").write_text(
                json.dumps({"status": "failed", "log_file": "../../../secret.txt"}),
                encoding="utf-8",
            )
            self.assertEqual(executor.log_tail(2), "")


if __name__ == "__main__":
    unittest.main()
