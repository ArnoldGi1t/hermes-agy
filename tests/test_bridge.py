import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE = REPO_ROOT / "agy_at_home" / "bridge.py"
INBOX = REPO_ROOT / "bin" / "agy-at-home-inbox"


def _clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGY_AT_HOME_")}
    env.update(extra)
    return env


class BridgeTest(unittest.TestCase):
    def test_print_prompt_and_question_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git" / "info").mkdir(parents=True)
            r = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--print-prompt", "-C", tmp,
                 "--new", "--window", "0", "What files are here?"],
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("agy-at-home-inbox answer", r.stdout)
            self.assertIn("AGY at Home", r.stdout)
            self.assertIn(".agy-at-home", r.stdout)
            self.assertIn("What files are here?", r.stdout)
            self.assertRegex(r.stderr, r"\[agy-at-home \d\d:\d\d:\d\d\] q1:")

            q1 = root / ".agy-at-home" / "questions" / "q1.md"
            self.assertTrue(q1.is_file())
            self.assertEqual(q1.read_text(), "What files are here?\n")

            exclude = (root / ".git" / "info" / "exclude").read_text()
            self.assertIn("/.agy-at-home/questions/", exclude)
            self.assertIn("/.agy-at-home/answers/", exclude)

    def test_custom_connector_in_prompt_and_no_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--print-prompt", "-C", tmp,
                 "--new", "--window", "0", "check connector"],
                capture_output=True, text=True,
                env=_clean_env(AGY_AT_HOME_CONNECTOR="My Local Tools"),
                timeout=15,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("My Local Tools", r.stdout)
            self.assertNotIn("AGY at Home", r.stdout)

        check = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); from agy_at_home import bridge; "
             "assert bridge.CONNECTOR_TYPED == '@My'; "
             "assert bridge.NO_TOOLS.search(\"I can't reach My Local Tools right now\"); "
             "assert not bridge.NO_TOOLS.search('Here is the answer.')" % str(REPO_ROOT)],
            capture_output=True, text=True,
            env=_clean_env(AGY_AT_HOME_CONNECTOR="My Local Tools"),
            timeout=15,
        )
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_help_models_and_hidden_aliases(self) -> None:
        r = subprocess.run(
            [sys.executable, "-I", str(BRIDGE), "--help"],
            capture_output=True, text=True, env=_clean_env(), timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        for token in ("deep", "fast", "auto", "AGY_AT_HOME_CONNECTOR", "AGY_AT_HOME_ACCOUNT"):
            self.assertIn(token, r.stdout)
        for hidden in ("neon", "hydrogen"):
            self.assertNotIn(hidden, r.stdout.lower())

        with tempfile.TemporaryDirectory() as tmp:
            for alias in ("neon", "hydrogen"):
                res = subprocess.run(
                    [sys.executable, "-I", str(BRIDGE), "--print-prompt", "-C", tmp,
                     "--new", "--window", "0", "--model", alias, "alias check"],
                    capture_output=True, text=True, env=_clean_env(), timeout=15,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

    def test_module_exports_and_browser_session(self) -> None:
        sys.path.insert(0, str(REPO_ROOT))
        try:
            from agy_at_home import bridge
        finally:
            if sys.path and sys.path[0] == str(REPO_ROOT):
                sys.path.pop(0)

        self.assertEqual(bridge.STATE_FOLDER, ".agy-at-home")
        self.assertEqual(bridge.MODELS, {
            "deep": "Deeper analysis",
            "fast": "Everyday help",
            "auto": "Auto",
        })
        self.assertIsInstance(bridge.CDP_PORT, int)
        self.assertIsInstance(bridge.AGENT_BROWSER, list)
        self.assertIsInstance(bridge.PROFILE, Path)
        self.assertTrue(callable(bridge.main))
        self.assertTrue(callable(bridge.browser_binary))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            sess = bridge.browser_session(p)
            expected = "agyh-" + hashlib.sha1(str(p.resolve()).encode()).hexdigest()[:8]
            self.assertRegex(sess, r"^agyh-[0-9a-f]{8}$")
            self.assertEqual(sess, expected)

    def test_inbox_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            r1 = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--print-prompt", "-C", tmp,
                 "--new", "--window", "0", "Say hello"],
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)

            r2 = subprocess.run(
                [str(INBOX), "answer", tmp, "q1"],
                input="Hello from the model!\n",
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("Saved answer q1", r2.stdout)
            self.assertIn("SESSION_OVER", r2.stdout)

            ans = root / ".agy-at-home" / "answers" / "q1.md"
            self.assertTrue(ans.is_file())
            self.assertEqual(ans.read_text(), "Hello from the model!\n")

    def test_inbox_only_open_session_and_missing_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # No open session -> exit 4
            r_none = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--inbox-only", "-C", tmp, "queued?"],
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            self.assertEqual(r_none.returncode, 4, r_none.stderr)
            self.assertFalse((root / ".agy-at-home" / "questions" / "q1.md").exists())

            # Start a session with a 10-minute window
            r_start = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--print-prompt", "-C", tmp,
                 "--new", "--window", "10", "first question"],
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            self.assertEqual(r_start.returncode, 0, r_start.stderr)

            # Queue q2 via --inbox-only while a background thread answers it through the inbox
            def deliver_q2() -> None:
                q2 = root / ".agy-at-home" / "questions" / "q2.md"
                for _ in range(50):
                    if q2.is_file():
                        break
                    time.sleep(0.05)
                w = subprocess.run(
                    [str(INBOX), "wait", tmp],
                    capture_output=True, text=True, env=_clean_env(), timeout=15,
                )
                assert w.returncode == 0 and "QUESTION q2" in w.stdout, w.stdout + w.stderr
                (root / ".agy-at-home" / "answers" / "q2.md").write_text("second answer\n")

            t = threading.Thread(target=deliver_q2, daemon=True)
            t.start()
            r_q2 = subprocess.run(
                [sys.executable, "-I", str(BRIDGE), "--inbox-only", "-C", tmp,
                 "--timeout", "10", "second question"],
                capture_output=True, text=True, env=_clean_env(), timeout=15,
            )
            t.join(timeout=5)
            self.assertEqual(r_q2.returncode, 0, r_q2.stderr)
            self.assertEqual(r_q2.stdout.strip(), "second answer")
            self.assertIn("open session (", r_q2.stderr)


if __name__ == "__main__":
    unittest.main()
