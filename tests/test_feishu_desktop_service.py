import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bluefish_agent.runtime import desktop_service as service


class DesktopServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "日志目录" / "desktop-service.log"

    def test_native_start_detaches_output_and_uses_python(self):
        with (
            patch.object(service, "service_processes", return_value=[]),
            patch.object(service, "log_path", return_value=self.path),
            patch.object(service, "inspect_service", return_value=([123], {"ready": True})),
            patch.object(
                service.subprocess, "Popen", return_value=SimpleNamespace(poll=lambda: None)
            ) as launch,
            patch.object(service.time, "sleep"),
        ):
            self.path.parent.mkdir(parents=True)
            (self.path.parent.parent / "status.json").write_text(json.dumps({"heartbeat": 10**12}))
            result = service.start_service()
        args, kwargs = launch.call_args
        self.assertEqual(args[0][1:], ["-m", "bluefish_agent.feishu_agent"])
        self.assertNotIn("powershell.exe", args[0])
        self.assertIs(kwargs["stderr"], subprocess.STDOUT)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(kwargs["env"]["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(result[0], [123])

    def test_stale_status_file_is_not_treated_as_a_ready_service(self):
        status = self.path.parent.parent / "status.json"
        status.write_text(json.dumps({"running": True, "heartbeat": 1}), encoding="utf-8")
        with (
            patch.object(service, "service_processes", return_value=[123]),
            patch.object(
                service.FeishuPaths,
                "from_environment",
                return_value=SimpleNamespace(data=status.parent),
            ),
        ):
            self.assertFalse(service.inspect_service()[1]["ready"])

    def test_startup_crash_surfaces_persisted_log(self):
        with (
            patch.object(service, "service_processes", return_value=[]),
            patch.object(service, "log_path", return_value=self.path),
            patch.object(service.subprocess, "Popen", return_value=SimpleNamespace(poll=lambda: 1)),
        ):
            with self.assertRaisesRegex(RuntimeError, "启动失败，日志"):
                service.start_service()
        self.assertTrue(self.path.is_file())

    def test_start_timeout_does_not_reuse_previous_run_ready_flag(self):
        with (
            patch.object(service, "service_processes", return_value=[]),
            patch.object(service, "log_path", return_value=self.path),
            patch.object(service, "inspect_service", return_value=([123], {"ready": True})),
            patch.object(
                service.subprocess, "Popen", return_value=SimpleNamespace(poll=lambda: None)
            ),
        ):
            self.assertFalse(service.start_service(timeout=0)[1]["ready"])

    def test_existing_service_does_not_spawn_again(self):
        with (
            patch.object(service, "service_processes", return_value=[123]),
            patch.object(service, "inspect_service", return_value=([123], {})),
            patch.object(service.subprocess, "Popen") as launch,
        ):
            self.assertEqual(service.start_service()[0], [123])
            launch.assert_not_called()

    def test_stop_verifies_exit_instead_of_reporting_success_blindly(self):
        with (
            patch.object(service, "service_processes", return_value=[123]),
            patch.object(service, "inspect_service", return_value=([123], {})),
            patch.object(service.subprocess, "run") as kill,
        ):
            with self.assertRaisesRegex(RuntimeError, "尚未退出"):
                service.stop_service()
        self.assertEqual(kill.call_args.args[0], ["taskkill.exe", "/PID", "123", "/T", "/F"])
