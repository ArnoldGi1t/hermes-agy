"""Sandbox path mapping: the model sees a sandboxed server's folder as /workspace.

Run: python3 -m unittest tests.test_paths -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agy_at_home import bridge, config, runner  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
