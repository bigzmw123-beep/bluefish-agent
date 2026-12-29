"""The live test is opt-in via BLUEFISH_DOCKER_TEST_IMAGE_ID, never a pull."""

import ast
import io
import json
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bluefish_agent.solver import docker_tool as docker
from bluefish_agent.solver.registry import Registry

CONFIG = docker.DockerConfig("sha256:" + "d" * 64)
OK = (0, b'{"result":3,"tests_passed":1}', b"")
GONE = (1, b"", b"Error response from daemon: No such container")


class DockerToolTests(unittest.TestCase):
    def test_disabled_by_default_and_only_accepts_trusted_full_image_ids(self):
        self.assertEqual(docker.tools(None), [])
        for invalid in ("", "python:3-slim", "sha256:1", None, CONFIG.image_id + " --privileged"):
            with self.subTest(image=invalid), self.assertRaises(docker.DockerUnavailable):
                docker.DockerConfig(invalid)
        registry = Registry(docker.tools(CONFIG))
        for key in ("command", "image", "mount", "env", "config", "docker_host"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                registry.validate("docker_python", {"code": "result=1", key: "ignored"})

    def test_launcher_ignores_host_secrets_remote_context_and_path(self):
        host = {
            "SystemRoot": r"C:\Windows",
            "PATH": "untrusted",
            "DOCKER_CONTEXT": "remote",
            "DOCKER_HOST": "tcp://other",
            "API_KEY": "private",
        }
        for platform in ("win32", "linux"):
            with patch.dict(os.environ, host), patch.object(sys, "platform", platform):
                prefix, env, cwd = docker._launcher()
            self.assertNotIn("private", str(env))
            self.assertNotIn("DOCKER_HOST", env)
            self.assertNotIn("DOCKER_CONTEXT", env)
            self.assertIn("--host=unix:///var/run/docker.sock", prefix)
            self.assertIn("--config=/proc/self/bluefish-empty", prefix)
            if platform == "win32":
                self.assertEqual(
                    prefix[:7],
                    [
                        r"C:\Windows\System32\wsl.exe",
                        "-d",
                        "BlueFishDocker",
                        "-u",
                        "root",
                        "--exec",
                        "/usr/local/bin/bluefish-docker",
                    ],
                )
                self.assertEqual(cwd, r"C:\Windows")
            else:
                self.assertEqual(prefix[0], "/usr/bin/docker")
                self.assertEqual(cwd, "/")

    def test_json_only_stdin_and_fixed_container_policy(self):
        program = "result=sum(data['分数']) # --privileged"
        checks = "assert result==3"
        with patch.object(docker, "_cli", return_value=OK) as cli:
            run = docker.tools(CONFIG)[0]["run"]
            answer = run(None, program, checks, '{"分数":[1,2]}')
        self.assertEqual(answer, {"result": 3, "tests_passed": 1})
        cli.assert_called_once()
        args, body = cli.call_args.args
        self.assertEqual(
            json.loads(body), {"code": program, "tests": checks, "data": {"分数": [1, 2]}}
        )
        self.assertNotIn("--privileged", str(args))
        self.assertNotIn("分数", str(args))
        self.assertEqual(args[0], "run")
        self.assertRegex(args[2], r"^bluefish-solver-[a-f0-9]{32}$")
        self.assertEqual(
            args[-8:], [CONFIG.image_id, "-I", "-B", "-S", "-X", "utf8", "-c", docker._WORKER]
        )
        ast.parse(docker._WORKER)
        for flag in (
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--user=65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--memory=192m",
            "--memory-swap=192m",
            "--cpus=1",
            "--pids-limit=32",
            "--ipc=none",
            "--log-driver=none",
            "--entrypoint=/usr/local/bin/python3",
        ):
            self.assertIn(flag, args)
        self.assertFalse(
            any(
                a.startswith(("-v", "--volume", "--mount", "--env", "-e", "--device")) for a in args
            )
        )

    def test_bad_or_oversized_inputs_rejected_before_starting_engine(self):
        with patch.object(docker, "_cli") as cli:
            for kwargs in (
                {"data_json": "NaN"},
                {"data_json": "{"},
                {"data_json": "1e1000"},
                {"data_json": " " * 12001},
                {"code": "x" * 12001},
                {"tests": "x" * 4001},
            ):
                with self.subTest(kwargs=list(kwargs)), self.assertRaises(docker.DockerCodeError):
                    docker.docker_python(None, config=CONFIG, **{"code": "result=1", **kwargs})
            cli.assert_not_called()

    def test_bad_test_feedback_is_actionable_and_retry_uses_a_new_container(self):
        reply = b'{"failure":"AssertionError","stage":"tests","line":2}'
        with patch.object(docker, "_cli", side_effect=[(0, reply, b"private"), GONE, OK]) as cli:
            with self.assertRaisesRegex(docker.DockerCodeError, "tests 第 2 行，断言失败"):
                docker.docker_python(
                    None, "result=3", "assert result\nassert result==1", config=CONFIG
                )
            result = docker.docker_python(None, "result=3", "assert result==3", config=CONFIG)
        self.assertEqual(result["result"], 3)
        run, cleanup, retry = cli.call_args_list
        self.assertNotEqual(run.args[0][2], retry.args[0][2])
        self.assertEqual(cleanup.args[0], ["rm", "--force", "--volumes", run.args[0][2]])

    def test_failures_force_cleanup_and_do_not_fall_back_to_host(self):
        for failure, kind in (
            (docker.DockerLimit("超时"), docker.DockerLimit),
            ((137, b"", b""), docker.DockerLimit),
            ((125, b"", b"private"), docker.DockerUnavailable),
            ((0, b"{}", b"private"), docker.DockerCodeError),
            ((0, b'{"result":NaN,"tests_passed":1}', b""), docker.DockerCodeError),
            ((0, b'{"result":3,"tests_passed":true}', b""), docker.DockerCodeError),
            ((0, b'{"failure":"MemoryError","line":1,"stage":"code"}', b""), docker.DockerLimit),
        ):
            with (
                self.subTest(failure=failure),
                patch.object(docker, "_cli", side_effect=[failure, GONE]) as cli,
            ):
                with self.assertRaises(kind) as caught:
                    docker.docker_python(None, "result=1", config=CONFIG)
                self.assertNotIn("private", str(caught.exception))
                self.assertEqual(cli.call_count, 2)
                self.assertEqual(cli.call_args.args[0][0], "rm")
                self.assertEqual(cli.call_args.kwargs["timeout"], docker._CLEANUP_TIMEOUT)

    def test_uncertain_cleanup_is_reported_with_container_name(self):
        with (
            patch.object(
                docker, "_cli", side_effect=[docker.DockerLimit("超时"), (1, b"", b"private")]
            ),
            self.assertRaisesRegex(docker.DockerUnavailable, "请检查 bluefish-solver-"),
        ):
            docker.docker_python(None, "result=0", config=CONFIG)

    def test_cancel_before_launch_and_missing_client_do_not_require_cleanup(self):
        run = docker.tools(CONFIG)[0]["run"]
        with patch.object(subprocess, "Popen", side_effect=FileNotFoundError) as launch:
            with self.assertRaises(docker.DockerCancelled):
                run(SimpleNamespace(cancelled=lambda: True), "result=1")
            launch.assert_not_called()
            with self.assertRaisesRegex(docker.DockerUnavailable, "无法启动"):
                run(None, "result=1")
            launch.assert_called_once()

    def test_cancellation_stops_client_and_forces_cleanup_without_polling_again(self):
        def client(status):
            proc = Mock(
                stdin=io.BytesIO(), stdout=io.BytesIO(), stderr=io.BytesIO(), returncode=status
            )
            proc.poll.side_effect = lambda: proc.returncode
            proc.kill.side_effect = lambda: setattr(proc, "returncode", -9)
            return proc

        running, cleanup = client(None), client(0)
        running.wait.side_effect = [subprocess.TimeoutExpired("run", 0.3), -9]
        ctx = SimpleNamespace(cancelled=Mock(side_effect=[False, False, True]))
        with (
            patch.object(subprocess, "Popen", side_effect=[running, cleanup]) as launch,
            self.assertRaises(docker.DockerCancelled),
        ):
            docker.tools(CONFIG)[0]["run"](ctx, "result=1")
        running.kill.assert_called_once()
        self.assertEqual(running.wait.call_args_list[0].kwargs, {"timeout": 0.3})
        self.assertEqual(ctx.cancelled.call_count, 3)
        start, remove = [call.args[0] for call in launch.call_args_list]
        name = start[start.index("--name") + 1]
        self.assertEqual(remove[-4:], ["rm", "--force", "--volumes", name])

    def test_pipe_limits_and_stalled_stdin_with_fixed_local_fixtures(self):
        # Only fixed pipe fixtures run here. No model code or container worker.
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        launch = ([sys.executable, "-I", "-S", "-B", "-c"], env, os.getcwd())
        with patch.object(docker, "_launcher", return_value=launch):
            for fd in (1, 2):
                with self.subTest(fd=fd), self.assertRaisesRegex(docker.DockerLimit, "输出过大"):
                    docker._cli([f"import os; os.write({fd}, b'x'*1000000)"], timeout=5)
            with self.assertRaisesRegex(docker.DockerLimit, "超时"):
                docker._cli(["import time; time.sleep(5)"], b"x" * 1000000, timeout=0.1)
            status, out, _ = docker._cli(
                ["import sys; print(len(sys.stdin.buffer.read()))"], b"123"
            )
            self.assertEqual((status, out.strip()), (0, b"3"))


@unittest.skipUnless(os.environ.get("BLUEFISH_DOCKER_TEST_IMAGE_ID"), "需显式指定本地测试镜像 ID")
class DockerLiveTests(unittest.TestCase):
    def test_offline_stdlib_and_failed_assertion(self):
        config = docker.DockerConfig(os.environ["BLUEFISH_DOCKER_TEST_IMAGE_ID"])
        run = docker.tools(config)[0]["run"]
        code = """import os, socket, statistics
import json
assert json.loads(data_json) == data
assert os.getuid() == 65534 and os.getgid() == 65534
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert {name for _, name in socket.if_nameindex()} <= {'lo'}
assert not os.path.exists('/var/run/docker.sock')
assert 'BLUEFISH_SECRET_PROBE' not in os.environ
def compute(x):
    return statistics.mean(x)
result = {'均值': compute(data)}"""
        with patch.dict(os.environ, BLUEFISH_SECRET_PROBE="host-only"):
            answer = run(None, code, "assert result['均值'] == 4", "[2,6]")
        self.assertEqual(answer, {"result": {"均值": 4}, "tests_passed": 1})
        with self.assertRaisesRegex(docker.DockerCodeError, "tests 第 1 行"):
            run(None, "result=2", "assert result==3")
