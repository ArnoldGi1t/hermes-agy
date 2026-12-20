"""Sandbox path mapping and WSL cwd normalization tests.

Run: python3 -m unittest tests.test_paths -v
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agy_at_home import acp, bridge, config, runner  # noqa: E402


class SandboxPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        os.makedirs(os.path.join(self.root, "proj"))
        self.addCleanup(self.tmp.cleanup)
        config._SANDBOX_ROOT.clear()
        self.addCleanup(config._SANDBOX_ROOT.clear)

    def sandboxed(self, env):
        return mock.patch.object(config, "server_install", return_value={"env": env})

    def test_full_access_paths_are_unchanged(self):
        with self.sandboxed({"ACCESS": "full"}):
            self.assertEqual(config.to_model_path("/home/x/proj"), "/home/x/proj")
            self.assertEqual(config.to_host_path("/home/x/proj/a.py"), "/home/x/proj/a.py")

    def test_sandbox_maps_both_ways(self):
        with self.sandboxed({"WORKSPACE": self.root}):
            self.assertEqual(config.to_model_path(os.path.join(self.root, "proj")), "/workspace/proj")
            self.assertEqual(config.to_model_path(self.root), "/workspace")
            self.assertIsNone(config.to_model_path("/etc"))
            self.assertEqual(config.to_host_path("/workspace/proj/a.py"), os.path.join(self.root, "proj/a.py"))
            self.assertEqual(config.to_host_path("proj/a.py"), os.path.join(self.root, "proj/a.py"))

    def test_prompt_uses_the_model_path_and_outside_folders_fail(self):
        with self.sandboxed({"WORKSPACE": self.root}):
            text = bridge.prompt_text(Path(self.root) / "proj", "q1", "hi", 0)
            self.assertIn("agy-at-home-inbox answer /workspace/proj q1", text)
            self.assertNotIn(self.root, text)
            with self.assertRaises(bridge.OutsideSandboxError) as ctx:
                bridge.model_project_path(Path("/etc"))
            self.assertEqual(ctx.exception.exit_code, 2)

    def test_tool_calls_with_sandbox_paths_are_attributed(self):
        cwd = os.path.join(self.root, "proj")
        rec = {"tool": "read_file", "args": {"path": "/workspace/proj/app.py"}}
        with self.sandboxed({"WORKSPACE": self.root}), mock.patch.object(runner, "active_runs", return_value={}):
            self.assertEqual(runner.evidence_paths(rec), [os.path.join(cwd, "app.py")])
            self.assertTrue(runner.belongs_to(rec, "me", cwd))


class WslNormalizeCwdTest(unittest.TestCase):
    def test_noop_on_non_wsl_posix_and_empty_or_none(self):
        with mock.patch.object(runner, "_is_wsl", return_value=False):
            self.assertEqual(runner.normalize_cwd(r"C:\Users\me\proj"), r"C:\Users\me\proj")
            self.assertEqual(runner.normalize_cwd(r"\\wsl.localhost\Ubuntu\home\me"), r"\\wsl.localhost\Ubuntu\home\me")
            self.assertEqual(runner.normalize_cwd("/home/me/proj"), "/home/me/proj")
        with mock.patch.object(runner, "_is_wsl", return_value=True):
            self.assertIsNone(runner.normalize_cwd(None))
            self.assertEqual(runner.normalize_cwd(""), "")
            self.assertEqual(runner.normalize_cwd("/home/me/proj"), "/home/me/proj")

    def test_unc_wsl_paths_in_wsl(self):
        with mock.patch.object(runner, "_is_wsl", return_value=True):
            self.assertEqual(
                runner.normalize_cwd(r"\\wsl.localhost\Ubuntu\home\me\repo"),
                "/home/me/repo",
            )
            self.assertEqual(
                runner.normalize_cwd(r"\\wsl$\Debian\srv\app"),
                "/srv/app",
            )
            self.assertEqual(runner.normalize_cwd(r"\\wsl.localhost\Ubuntu"), "/")
            self.assertEqual(runner.normalize_cwd(r"\\wsl.localhost\Ubuntu\\"), "/")
            self.assertEqual(runner.normalize_cwd(r"\\wsl$\Ubuntu"), "/")
            self.assertEqual(runner.normalize_cwd(r"\\wsl$\Ubuntu\\"), "/")

    def test_drive_paths_with_wslpath_and_fallback(self):
        with mock.patch.object(runner, "_is_wsl", return_value=True):
            # 1. wslpath -u succeeds
            fake_proc = subprocess.CompletedProcess(["wslpath", "-u", r"C:\Users\me\repo"], 0, "/mnt/c/Users/me/repo\n", "")
            with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/wslpath"), \
                    mock.patch.object(runner.subprocess, "run", return_value=fake_proc) as run_mock:
                self.assertEqual(runner.normalize_cwd(r"C:\Users\me\repo"), "/mnt/c/Users/me/repo")
                run_mock.assert_called_once()

            # 2. wslpath missing -> fallback to /mnt/<drive>/<rest>
            with mock.patch.object(runner.shutil, "which", return_value=None):
                self.assertEqual(runner.normalize_cwd(r"D:\work\proj"), "/mnt/d/work/proj")
                self.assertEqual(runner.normalize_cwd("E:/code/app"), "/mnt/e/code/app")

            # 3. wslpath fails (non-zero exit) -> fallback to /mnt/<drive>/<rest>
            fail_proc = subprocess.CompletedProcess(["wslpath", "-u", r"C:\tmp\x"], 1, "", "err")
            with mock.patch.object(runner.shutil, "which", return_value="/usr/bin/wslpath"), \
                    mock.patch.object(runner.subprocess, "run", return_value=fail_proc):
                self.assertEqual(runner.normalize_cwd(r"C:\tmp\x"), "/mnt/c/tmp/x")

    def test_session_init_load_and_acp_new_prompt_normalize_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = Path(tmp) / "sessions"
            sess_dir.mkdir()
            with mock.patch.object(config, "SESS_DIR", sess_dir), \
                    mock.patch.object(runner, "_is_wsl", return_value=True), \
                    mock.patch.object(runner.shutil, "which", return_value=None):
                # Session.__init__ normalizes Windows cwd
                s1 = runner.Session(id="agyh-test1", cwd=r"C:\Users\me\proj")
                self.assertEqual(s1.cwd, "/mnt/c/Users/me/proj")

                # Session.load normalizes a previously saved Windows cwd on disk
                (sess_dir / "agyh-saved.json").write_text(json.dumps({
                    "cwd": r"\\wsl.localhost\Ubuntu\home\me\saved",
                    "model": "best",
                    "started": True,
                    "chat": None,
                    "qids": [],
                }))
                s2 = runner.Session.load("agyh-saved", None)
                self.assertEqual(s2.cwd, "/home/me/saved")

                # Session.load normalizes an explicit Windows cwd argument too
                s3 = runner.Session.load("agyh-saved", r"D:\override\dir")
                self.assertEqual(s3.cwd, "/mnt/d/override/dir")

                # ACP session/new and session/prompt normalize cwd (including saved Windows cwd)
                sent: list[dict] = []

                async def fake_send(msg: dict) -> None:
                    sent.append(msg)

                seen_cwds: list[str] = []

                async def fake_run_turn(session: runner.Session, text: str, sink: runner.Sink) -> str:
                    seen_cwds.append(session.cwd)
                    return "end_turn"

                acp.sessions.clear()
                self.addCleanup(acp.sessions.clear)
                with mock.patch.object(acp, "send", side_effect=fake_send), \
                        mock.patch.object(runner, "run_turn", side_effect=fake_run_turn):
                    asyncio.run(acp.handle({
                        "id": 1,
                        "method": "session/new",
                        "params": {"cwd": r"C:\Users\me\newproj"},
                    }))
                    new_sid = sent[-1]["result"]["sessionId"]
                    self.assertEqual(acp.sessions[new_sid].cwd, "/mnt/c/Users/me/newproj")

                    # Clear in-memory sessions and prompt the saved session with Windows UNC cwd
                    acp.sessions.clear()
                    asyncio.run(acp.handle({
                        "id": 2,
                        "method": "session/prompt",
                        "params": {
                            "sessionId": "agyh-saved",
                            "prompt": [{"type": "text", "text": "hello"}],
                        },
                    }))
                    self.assertEqual(seen_cwds, ["/home/me/saved"])
                    self.assertEqual(acp._normalize_cwd, runner.normalize_cwd)


if __name__ == "__main__":
    unittest.main()
