"""Unit tests for `agy-at-home setup` (all external tools and browser calls mocked).

Run: python3 -m unittest tests.test_setup -v
"""

import io
import json
import os
import subprocess
import tempfile
import threading
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# Never pick up this machine's own MCP server (a sandboxed one changes the paths the model sees).
os.environ["AGY_AT_HOME_SERVER_UNIT"] = "agyh-test-no-such-unit"
os.environ["AGY_AT_HOME_SERVER_ENV"] = "/nonexistent/agy-at-home-test/server.env"
from unittest import mock

import agy_at_home
from agy_at_home import config, setup

CLI = Path(__file__).resolve().parent.parent / "bin" / "agy-at-home"


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agy-setup-test-"))
        self.home = self.tmp / "home"
        self.xdg_config = self.home / ".config"
        self.xdg_state = self.home / ".local" / "state"
        self.state_dir = self.xdg_state / "agy-at-home"
        self.config_dir = self.xdg_config / "agy-at-home"
        self.state_dir.mkdir(parents=True)
        self.config_dir.mkdir(parents=True)
        self.state_path = self.config_dir / "setup.json"
        self.config_path = self.config_dir / "config"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.xdg_config),
                "XDG_STATE_HOME": str(self.xdg_state),
                "AGY_AT_HOME_CONFIG": str(self.config_path),
                "NO_COLOR": "1",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_tailscale_status_url_derivation(self):
        sample = json.dumps({
            "BackendState": "Running",
            "Self": {"DNSName": "devbox.tail12345.ts.net."},
        })
        ok, dns, url = setup.parse_tailscale_status(sample)
        self.assertTrue(ok)
        self.assertEqual(dns, "devbox.tail12345.ts.net")
        self.assertEqual(url, "https://devbox.tail12345.ts.net")

        stopped = json.dumps({"BackendState": "Stopped", "Self": {"DNSName": "devbox.ts.net."}})
        ok2, dns2, _ = setup.parse_tailscale_status(stopped)
        self.assertFalse(ok2)
        self.assertEqual(dns2, "")

    def test_non_tty_exits_2_and_prints_steps(self):
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = setup.run_setup(
                state_path=self.state_path,
                config_path=self.config_path,
                is_tty=False,
            )
        self.assertEqual(rc, 2)
        self.assertIn("Requirements", buf_out.getvalue())
        self.assertIn("Connector", buf_out.getvalue())
        self.assertIn("interactive terminal", buf_err.getvalue())

    def test_cli_setup_non_tty_exits_2(self):
        env = dict(
            os.environ,
            HOME=str(self.home),
            XDG_CONFIG_HOME=str(self.xdg_config),
            XDG_STATE_HOME=str(self.xdg_state),
            AGY_AT_HOME_CONFIG=str(self.config_path),
            NO_COLOR="1",
        )
        r = subprocess.run(
            [str(CLI), "setup"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("interactive terminal", r.stderr)

    def test_resume_after_keyboard_interrupt_continues_at_same_step(self):
        calls: list[str] = []
        interrupted_once = False

        def make_step(name: str, title: str):
            def check(ctx):
                return (name in ctx.state["done"], "ok")

            def run(ctx):
                nonlocal interrupted_once
                calls.append(name)
                if name == "public_url" and not interrupted_once:
                    interrupted_once = True
                    raise KeyboardInterrupt
                ctx.answers[name] = "done"

            return setup.Step(name, title, check, run)

        fake_steps = [
            make_step("requirements", "Requirements"),
            make_step("access", "Access mode"),
            make_step("public_url", "Public URL"),
            make_step("server", "MCP server"),
        ]

        with mock.patch.object(setup, "STEPS", fake_steps):
            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc1 = setup.run_setup(
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc1, 130)
            self.assertIn("Setup paused at step 3 (Public URL)", out1.getvalue())
            self.assertEqual(calls, ["requirements", "access", "public_url"])
            self.assertEqual(oct(self.state_path.stat().st_mode & 0o777), "0o600")

            saved = setup.load_state(self.state_path)
            self.assertEqual(saved["done"], ["requirements", "access"])
            self.assertFalse(saved["completed"])

            # Second run should skip steps 1-2 and resume at step 3.
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = setup.run_setup(
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc2, 0)
            self.assertIn("Resuming setup (steps 1-2 done)", out2.getvalue())
            self.assertEqual(calls, ["requirements", "access", "public_url", "public_url", "server"])
            final_state = setup.load_state(self.state_path)
            self.assertTrue(final_state["completed"])
            self.assertEqual(final_state["done"], ["requirements", "access", "public_url", "server"])

    def test_a_redone_step_redoes_the_steps_after_it(self):
        calls: list[str] = []
        broken = {"access"}   # e.g. the sandbox folder was deleted since the last run

        def make_step(name: str):
            return setup.Step(name, name.title(), lambda ctx: (name not in broken, "x"),
                              lambda ctx: calls.append(name))

        steps = [make_step(n) for n in ("requirements", "access", "public_url", "server")]
        setup.save_state({"version": 1, "done": ["requirements", "access", "public_url", "server"],
                          "answers": {}, "completed": True}, self.state_path)
        with mock.patch.object(setup, "STEPS", steps), redirect_stdout(io.StringIO()):
            rc = setup.run_setup(state_path=self.state_path, config_path=self.config_path, is_tty=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["access", "public_url", "server"])

    def test_restart_and_from_flags(self):
        calls: list[str] = []

        def make_step(name: str, title: str):
            def check(ctx):
                return (name in ctx.state["done"], "ok")

            def run(ctx):
                calls.append(name)
                ctx.answers[name] = f"val-{name}"

            return setup.Step(name, title, check, run)

        fake_steps = [
            make_step("requirements", "Requirements"),
            make_step("access", "Access mode"),
            make_step("public_url", "Public URL"),
        ]

        with mock.patch.object(setup, "STEPS", fake_steps):
            # Initial complete run
            with redirect_stdout(io.StringIO()):
                self.assertEqual(setup.run_setup(state_path=self.state_path, config_path=self.config_path, is_tty=True), 0)
            self.assertEqual(calls, ["requirements", "access", "public_url"])

            # --from access should skip requirements and redo access + public_url
            calls.clear()
            with redirect_stdout(io.StringIO()):
                rc = setup.run_setup(
                    from_step="access",
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["access", "public_url"])

            # --restart should clear answers and redo all steps
            calls.clear()
            with redirect_stdout(io.StringIO()):
                rc = setup.run_setup(
                    restart=True,
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=True,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ["requirements", "access", "public_url"])

            # --status prints done/pending without needing a tty
            out_status = io.StringIO()
            with redirect_stdout(out_status):
                rc = setup.run_setup(
                    status_only=True,
                    state_path=self.state_path,
                    config_path=self.config_path,
                    is_tty=False,
                )
            self.assertEqual(rc, 0)
            self.assertIn("Requirements", out_status.getvalue())
            self.assertIn("done", out_status.getvalue())

    def test_plan_check_saves_auto_when_deep_unavailable(self):
        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "probe": {
                    "account": "user@example.com",
                    "modes": {"auto": True, "fast": False, "deep": False, "code": False},
                    "task_mode": False,
                    "connector": False,
                    "url_prefix": "https://gemini.google.com/u/0",
                },
            },
            "completed": False,
        }
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path,
                                 ran_steps={"sign_in"})   # the probe above was just taken
        buf = io.StringIO()
        with redirect_stdout(buf):
            setup.run_plan(ctx)
        self.assertEqual(ctx.answers["model"], "auto")
        saved = config.read_env_file(self.config_path)
        self.assertEqual(saved.get("AGY_AT_HOME_MODEL"), "auto")
        self.assertIn("-m auto", buf.getvalue())

    def test_plan_check_saves_deep_when_deep_available(self):
        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "pro@example.com",
                "probe": {
                    "account": "pro@example.com",
                    "modes": {"auto": True, "fast": True, "deep": True, "code": True},
                    "task_mode": True,
                    "connector": True,
                    "url_prefix": "https://gemini.google.com/u/0",
                },
            },
            "completed": False,
        }
        ctx = setup.SetupContext(state=state, state_path=self.state_path, config_path=self.config_path,
                                 ran_steps={"sign_in"})   # the probe above was just taken
        with redirect_stdout(io.StringIO()):
            setup.run_plan(ctx)
        self.assertEqual(ctx.answers["model"], "deep")
        saved = config.read_env_file(self.config_path)
        self.assertEqual(saved.get("AGY_AT_HOME_MODEL"), "deep")

    def test_renewed_token_for_an_existing_client_is_not_a_new_connection(self):
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"refresh": {"r0": {"client_id": "claude"}}}))
        _, before = setup._read_oauth_ids(oauth_file)
        oauth_file.write_text(json.dumps({"refresh": {"r9": {"client_id": "claude"}}}))   # token renewed
        tokens, after = setup._read_oauth_ids(oauth_file)
        self.assertEqual(tokens, {"r9"})
        self.assertFalse(after - before)
        oauth_file.write_text(json.dumps({"refresh": {"r9": {"client_id": "claude"}, "r1": {"client_id": "gemini"}}}))
        _, after = setup._read_oauth_ids(oauth_file)
        self.assertEqual(after - before, {"gemini"})

    def test_connector_confirmation_fires_on_new_refresh_token(self):
        (self.state_dir / "passphrase").write_text("secret-pass-42\n")
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"clients": {}, "access": {}, "refresh": {}}))

        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "public_url": "https://devbox.tail12345.ts.net",
                "connector": "AGY at Home",
                "probe": {"url_prefix": "https://gemini.google.com/u/1"},
            },
            "completed": False,
        }

        fake_bridge = types.ModuleType("agy_at_home.bridge")
        fake_bridge.probe_account = mock.Mock(return_value={
            "account": "user@example.com",
            "modes": {"auto": True, "fast": True, "deep": True, "code": True},
            "task_mode": True,
            "connector": True,
            "url_prefix": "https://gemini.google.com/u/1",
        })

        def write_token_soon():
            time.sleep(0.08)
            oauth_file.write_text(json.dumps({
                "clients": {"c1": {"client_id": "c1"}},
                "access": {"a1": {}},
                "refresh": {"r1": {"client_id": "c1"}},
            }))

        t = threading.Thread(target=write_token_soon, daemon=True)
        t.start()

        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            poll_interval=0.02,
            input_fn=lambda _prompt: "n",  # don't open URL in bridge browser
        )
        buf = io.StringIO()
        with mock.patch.dict("sys.modules", {"agy_at_home.bridge": fake_bridge}), \
             mock.patch.object(agy_at_home, "bridge", fake_bridge, create=True), \
             mock.patch.object(config, "server_state_dir", return_value=self.state_dir), \
             redirect_stdout(buf):
            setup.run_connector(ctx)
        t.join(timeout=2)

        output = buf.getvalue()
        self.assertIn("https://gemini.google.com/u/1/customize/connectors", output)
        self.assertIn("https://devbox.tail12345.ts.net/mcp", output)
        self.assertIn("secret-pass-42", output)
        self.assertIn("Gemini connected to your server", output)
        fake_bridge.probe_account.assert_called_once_with("user@example.com", "AGY at Home")

    def test_connector_mismatch_saves_custom_name(self):
        (self.state_dir / "passphrase").write_text("secret-pass\n")
        oauth_file = self.state_dir / "oauth.json"
        oauth_file.write_text(json.dumps({"clients": {"c1": {}}, "access": {}, "refresh": {"r1": {}}}))

        state = {
            "version": 1,
            "done": [],
            "answers": {
                "account": "user@example.com",
                "public_url": "https://devbox.tail12345.ts.net",
                "connector": "AGY at Home",
                "probe": {"url_prefix": "https://gemini.google.com/u/0"},
            },
            "completed": False,
        }

        fake_bridge = types.ModuleType("agy_at_home.bridge")
        fake_bridge.probe_account = mock.Mock(side_effect=[
            {"account": "user@example.com", "connector": False, "url_prefix": "https://gemini.google.com/u/0"},
            {"account": "user@example.com", "connector": True, "url_prefix": "https://gemini.google.com/u/0"},
        ])

        answers = iter(["y", "My Custom Box"])
        ctx = setup.SetupContext(
            state=state,
            state_path=self.state_path,
            config_path=self.config_path,
            input_fn=lambda _prompt: next(answers),
        )
        with mock.patch.dict("sys.modules", {"agy_at_home.bridge": fake_bridge}), \
             mock.patch.object(agy_at_home, "bridge", fake_bridge, create=True), \
             mock.patch.object(config, "server_state_dir", return_value=self.state_dir), \
             redirect_stdout(io.StringIO()):
            setup.run_connector(ctx)

        self.assertEqual(ctx.answers["connector"], "My Custom Box")
        self.assertEqual(config.read_env_file(self.config_path).get("AGY_AT_HOME_CONNECTOR"), "My Custom Box")


if __name__ == "__main__":
    unittest.main()
