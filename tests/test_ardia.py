"""Ardia as the page driver: `ardia browse` in place of agent-browser."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["AGY_AT_HOME_SERVER_UNIT"] = "agyh-test-no-such-unit"
os.environ["AGY_AT_HOME_SERVER_ENV"] = "/nonexistent/agy-at-home-test/server.env"

from agy_at_home import bridge, cli, commands, config, runner  # noqa: E402


def _done(stdout: str = "", rc: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class ArdiaBrowserTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "Chromium").mkdir()
        (self.tmp / "Chromium" / "ArdiaControl.json").write_text("{}")
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.dict(os.environ, {
            "AGY_AT_HOME_DRIVER": "ardia", "AGY_AT_HOME_ARDIA_DATA_DIR": str(self.tmp / "Chromium")}))
        self.stack.enter_context(mock.patch.object(bridge, "ARDIA", ["ardia"]))
        self.calls: list[list[str]] = []
        self.replies: list[subprocess.CompletedProcess] = []

        def fake_run(cmd, **kw):
            self.calls.append(list(cmd))
            return self.replies.pop(0) if self.replies else _done()
        self.stack.enter_context(mock.patch.object(bridge.subprocess, "run", side_effect=fake_run))
        self.stack.enter_context(mock.patch.object(bridge.time, "sleep"))
        self.addCleanup(self.stack.close)

    def _args(self, i: int = -1) -> list[str]:
        base = ["ardia", "browse", "--data-dir", str(self.tmp / "Chromium"), "--session", "s1"]
        self.assertEqual(self.calls[i][:len(base)], base)
        return self.calls[i][len(base):]

    def test_base_command_and_driver_switch(self) -> None:
        br = bridge.Browser(session="s1")
        self.assertTrue(br.ardia)
        self.assertEqual(br.name, "ardia browse")
        with mock.patch.dict(os.environ, {"AGY_AT_HOME_DRIVER": "agent-browser"}):
            self.assertFalse(bridge.Browser(session="s1").ardia)
        with mock.patch.object(bridge, "ARDIA", ["ardia", "--port", "9226"]):
            self.assertEqual(bridge.ardia_browse_base("s1"), ["ardia", "--port", "9226", "browse", "--session", "s1"])

    def test_run_translates_commands(self) -> None:
        br = bridge.Browser(session="s1")
        br.run("snapshot", "-i")
        self.assertEqual(self._args(), ["snapshot", "-i", "--full"])
        br.run("click", "@e3")
        self.assertEqual(self._args(), ["click", "@e3", "--no-changes"])
        br.run("get", "url")
        self.assertEqual(self._args(), ["get", "url"])
        br.run("type", "@e5", "hello @AGY")
        self.assertEqual(self._args(-2), ["focus", "@e5", "--no-changes"])
        self.assertEqual(self._args(-1), ["keyboard", "type", "hello @AGY", "--no-changes"])

    def test_run_strips_untrusted_markers_and_reports_errors(self) -> None:
        br = bridge.Browser(session="s1")
        self.replies = [_done("<<<UNTRUSTED_PAGE_CONTENT nonce=ab12>>>\nbutton \"Send\" [ref=e1]\n"
                              "<<<END_UNTRUSTED_PAGE_CONTENT nonce=ab12>>>")]
        self.assertEqual(br.run("snapshot", "-i"), 'button "Send" [ref=e1]')
        self.replies = [_done(rc=1, stderr="no such element")]
        with self.assertRaisesRegex(RuntimeError, "ardia browse click @e9: no such element"):
            br.run("click", "@e9")

    def test_slow_reads_are_retried_once_and_timeouts_become_errors(self) -> None:
        br = bridge.Browser(session="s1")
        self.replies = [subprocess.TimeoutExpired("ardia", 60), _done("snap")]
        orig = bridge.subprocess.run.side_effect

        def flaky(cmd, **kw):
            self.calls.append(list(cmd))
            r = self.replies.pop(0) if self.replies else _done()
            if isinstance(r, Exception):
                raise r
            return r
        bridge.subprocess.run.side_effect = flaky
        try:
            self.assertEqual(br.run("snapshot", "-i"), "snap")
            self.replies = [subprocess.TimeoutExpired("ardia", 60)]
            with self.assertRaisesRegex(RuntimeError, "click @e1: no answer in 60s"):
                br.run("click", "@e1")
            self.assertEqual(len(self.calls), 3)
        finally:
            bridge.subprocess.run.side_effect = orig

    def test_eval_reads_json_result(self) -> None:
        br = bridge.Browser(session="s1")
        self.replies = [_done(json.dumps({"success": True, "data": {"result": {"a": 1}}}))]
        self.assertEqual(br.eval("1"), {"a": 1})
        self.assertEqual(self._args(), ["--json", "eval", "1"])
        self.replies = [_done(json.dumps({"success": False, "error": "boom"}))]
        self.assertIsNone(br.eval("1"))
        self.replies = [_done("not json")]
        self.assertIsNone(br.eval("1"))

    def test_open_tab_port_mode_uses_show(self) -> None:
        with mock.patch.object(bridge, "ARDIA", ["ardia", "--port", "9226"]):
            bridge.Browser(session="s1").open_tab("https://gemini.google.com/app")
        self.assertEqual(self.calls, [["ardia", "--port", "9226", "browse", "--session", "s1",
                                       "tab", "new", "--show", "https://gemini.google.com/app"]])

    def _tabs_and_windows(self, url: str):
        tabs = {"success": True, "data": {"tabs": [
            {"openedBySession": True, "targetId": None, "url": url},
            {"openedBySession": False, "targetId": "T9", "url": "https://example.com"}]}}
        windows = [{"tabs": [{"id": 6, "targetId": None, "url": url, "active": True},
                             {"id": 7, "targetId": None, "url": url, "active": False},
                             {"id": 8, "targetId": "T9", "url": "https://example.com", "active": False}]}]
        return _done(json.dumps(tabs)), _done(json.dumps(windows))

    def test_open_tab_opens_in_background_then_activates(self) -> None:
        url = "https://gemini.google.com/app"
        self.replies = [_done(), *self._tabs_and_windows(url), _done()]
        bridge.Browser(session="s1").open_tab(url)
        self.assertEqual(self._args(0), ["tab", "new", url])
        self.assertEqual(self.calls[-1], ["ardia", "call", "activate_tab", "-p", "tab=7"])

    def test_open_tab_busy_page_with_a_tab_carries_on(self) -> None:
        url = "https://gemini.google.com/app"
        tabs, windows = self._tabs_and_windows(url)
        self.replies = [_done(rc=1, stderr="Page.enable got no answer in 3s (page_busy)"), tabs, tabs, windows, _done()]
        bridge.Browser(session="s1").open_tab(url)
        self.assertEqual(self.calls[-1], ["ardia", "call", "activate_tab", "-p", "tab=7"])

    def test_open_tab_other_errors_propagate(self) -> None:
        self.replies = [_done(rc=1, stderr="Ardia isn't running")]
        with self.assertRaisesRegex(RuntimeError, "isn't running"):
            bridge.Browser(session="s1").open_tab("https://gemini.google.com/app")
        self.assertEqual(len(self.calls), 1)
        self.calls.clear()
        no_tabs = _done(json.dumps({"success": True, "data": {"tabs": []}}))
        self.replies = [_done(rc=1, stderr="(page_busy)"), *[no_tabs] * 10,
                        _done(rc=1, stderr="(page_busy)"), *[no_tabs] * 10]
        with self.assertRaisesRegex(RuntimeError, "page_busy"):
            bridge.Browser(session="s1").open_tab("https://gemini.google.com/app")
        self.assertEqual(sum(1 for c in self.calls if c[-3:-1] == ["tab", "new"]), 2)

    def test_open_tab_busy_then_retry_succeeds(self) -> None:
        url = "https://gemini.google.com/app"
        tabs, windows = self._tabs_and_windows(url)
        no_tabs = _done(json.dumps({"success": True, "data": {"tabs": []}}))
        self.replies = [_done(rc=1, stderr="(page_busy)"), *[no_tabs] * 10, _done(), tabs, windows, _done()]
        bridge.Browser(session="s1").open_tab(url)
        self.assertEqual(self.calls[-1], ["ardia", "call", "activate_tab", "-p", "tab=7"])

    def test_busy_page_commands_are_retried(self) -> None:
        self.replies = [_done(rc=1, stderr="x (page_busy)"), _done(rc=1, stderr="x (page_busy)"), _done("ok")]
        self.assertEqual(bridge.Browser(session="s1").run("get", "url"), "ok")
        self.assertEqual(len(self.calls), 3)

    def test_detect_account_picks_the_active_tab(self) -> None:
        self.replies = [_done(), _done(json.dumps({"success": True, "data": {
            "result": "Google Account: Jane (jane@example.com)"}}))]
        with mock.patch.object(bridge, "browser_session", return_value="s1"):
            self.assertEqual(bridge.detect_signed_in_account(session="s1"), "jane@example.com")
        self.assertEqual(self._args(0), ["tab", "active"])

    def test_close_tabs(self) -> None:
        bridge.Browser(session="s1").close_tabs()
        self.assertEqual(self._args(), ["close"])


class FrontTabLockTest(unittest.TestCase):
    def test_ardia_chats_take_turns(self) -> None:
        import threading
        tmp = Path(tempfile.mkdtemp())
        inside, overlaps = [0], [0]
        br = mock.Mock(ardia=True)

        @bridge._takes_front_tab
        def step(b):
            inside[0] += 1
            overlaps[0] = max(overlaps[0], inside[0])
            import time as _t
            _t.sleep(0.2)
            inside[0] -= 1
            return "done"
        with mock.patch.object(bridge, "CACHE_DIR", tmp):
            ts = [threading.Thread(target=step, args=(br,)) for _ in range(3)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(overlaps[0], 1)
            self.assertEqual(step(mock.Mock(ardia=False)), "done")


class ArdiaLookupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_data_dir_lookup_order(self) -> None:
        data = self.tmp / "data"
        conf = self.tmp / "conf"
        env = {"XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(conf)}
        with mock.patch.object(Path, "home", return_value=self.tmp / "home"):
            self.assertIsNone(bridge.ardia_data_dir(env))
            (conf / "ardia").mkdir(parents=True)
            (conf / "ardia" / "ArdiaControl.json").write_text("{}")
            self.assertEqual(bridge.ardia_data_dir(env), str(conf / "ardia"))
            (data / "ardia-gpui/Chromium").mkdir(parents=True)
            (data / "ardia-gpui/Chromium/ArdiaControl.json").write_text("{}")
            self.assertEqual(bridge.ardia_data_dir(env), str(data / "ardia-gpui/Chromium"))
            self.assertEqual(bridge.ardia_data_dir({**env, "ARDIA_DATA_DIR": "/x"}), "/x")
            self.assertEqual(bridge.ardia_data_dir({**env, "AGY_AT_HOME_ARDIA_DATA_DIR": "/y",
                                                    "ARDIA_DATA_DIR": "/x"}), "/y")

    def test_is_ardia_app(self) -> None:
        launch = self.tmp / "lib/ardia/ardia-launch"
        launch.parent.mkdir(parents=True)
        launch.write_text("#!/bin/sh\n")
        script = self.tmp / "bin/ardia"
        script.parent.mkdir(parents=True)
        script.write_text(f'#!/bin/sh\nexec "{launch}" "$@"\n')
        cli_bin = self.tmp / "cli/ardia"
        cli_bin.parent.mkdir(parents=True)
        cli_bin.write_bytes(b"\x7fELF\x02\x01")
        self.assertTrue(bridge.is_ardia_app(str(launch)))
        self.assertTrue(bridge.is_ardia_app(str(script)))
        self.assertFalse(bridge.is_ardia_app(str(cli_bin)))
        self.assertFalse(bridge.is_ardia_app(str(self.tmp / "missing")))

    def test_ardia_app_found_from_the_running_browser(self) -> None:
        launch = self.tmp / "prefix/lib/ardia/ardia-launch"
        launch.parent.mkdir(parents=True)
        launch.write_text("#!/bin/sh\n")
        launch.chmod(0o755)
        with mock.patch.dict(os.environ, {"AGY_AT_HOME_BROWSER": ""}), \
             mock.patch.object(bridge, "_ardia_exe", return_value=str(self.tmp / "prefix/lib/ardia/ardia")):
            self.assertEqual(bridge.ardia_app(), str(launch))

    def test_strip_untrusted(self) -> None:
        text = "a\n  <<<UNTRUSTED_PAGE_CONTENT nonce=1>>>\nb\n<<<END_UNTRUSTED_PAGE_CONTENT nonce=1>>>\nc"
        self.assertEqual(bridge._strip_untrusted(text), "a\nb\nc")


class RunnerArdiaCloseTest(unittest.TestCase):
    def test_close_tab_uses_ardia_browse_close(self) -> None:
        env = {"AGY_AT_HOME_DRIVER": "ardia", "AGY_AT_HOME_ARDIA": "ardia",
               "AGY_AT_HOME_ARDIA_DATA_DIR": "/dd", "HTTP_PROXY": "http://p"}
        sess = runner.Session("x", "/tmp/proj", chat="https://gemini.google.com/app/abc123")
        with mock.patch.object(config, "child_env", return_value=env), \
             mock.patch.object(runner.subprocess, "run") as run:
            runner.close_tab(sess)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:4], ["ardia", "browse", "--data-dir", "/dd"])
        self.assertEqual(cmd[4], "--session")
        self.assertEqual(cmd[-1], "close")
        self.assertNotIn("HTTP_PROXY", run.call_args.kwargs["env"])

    def test_port_mode_skips_data_dir(self) -> None:
        env = {"AGY_AT_HOME_DRIVER": "ardia", "AGY_AT_HOME_ARDIA": "ardia --port 9226"}
        sess = runner.Session("x", "/tmp/proj")
        with mock.patch.object(config, "child_env", return_value=env), \
             mock.patch.object(runner.subprocess, "run") as run:
            runner.close_tab(sess)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:4], ["ardia", "--port", "9226", "browse"])
        self.assertNotIn("--data-dir", cmd)


def _run_main(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class ArdiaCommandsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.conf = self.tmp / "config"
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(config, "CONFIG", self.conf))
        self.stack.enter_context(mock.patch.dict(os.environ, {}, clear=False))
        for k in ("AGY_AT_HOME_DRIVER", "AGY_AT_HOME_BROWSER"):
            os.environ.pop(k, None)
        self.stack.enter_context(mock.patch.object(bridge, "ardia_app", return_value="/usr/lib/ardia/ardia-launch"))
        self.stack.enter_context(mock.patch.object(bridge, "_ardia_running", return_value=True))
        self.stack.enter_context(mock.patch.object(bridge, "ardia_up", return_value=(True, "")))
        self.stack.enter_context(mock.patch.object(bridge, "ardia_data_dir", return_value="/dd"))
        self.stack.enter_context(mock.patch("shutil.which", side_effect=lambda x: {
            "ardia": "/home/u/.local/bin/ardia", "brave-browser": "/usr/bin/brave-browser"}.get(x)))
        self.addCleanup(self.stack.close)

    def test_use_ardia_then_reset(self) -> None:
        rc, out, err = _run_main(["browser", "use", "ardia"])
        self.assertEqual(rc, 0, err)
        self.assertIn("AGY_AT_HOME_DRIVER=ardia", out)
        saved = config.read_env_file(self.conf)
        self.assertEqual(saved.get("AGY_AT_HOME_DRIVER"), "ardia")
        self.assertEqual(saved.get("AGY_AT_HOME_BROWSER"), "/usr/lib/ardia/ardia-launch")
        self.assertTrue(bridge.using_ardia())

        rc, out, _ = _run_main(["browser", "show"])
        self.assertEqual(rc, 0)
        self.assertIn("Ardia", out)
        self.assertIn("running, the ardia command controls it", out)

        rc, _, err = _run_main(["browser", "stop"])
        self.assertEqual(rc, 1)
        self.assertIn("doesn't stop it", err)

        rc, out, _ = _run_main(["browser", "reset"])
        self.assertEqual(rc, 0)
        self.assertIn("Cleared AGY_AT_HOME_DRIVER", out)
        saved = config.read_env_file(self.conf)
        self.assertNotIn("AGY_AT_HOME_DRIVER", saved)
        self.assertNotIn("AGY_AT_HOME_BROWSER", saved)
        self.assertFalse(bridge.using_ardia())

    def test_open_uses_an_ardia_tab(self) -> None:
        config.set_config_value("AGY_AT_HOME_DRIVER", "ardia")
        fake = mock.Mock()
        with mock.patch.object(bridge, "ensure_browser") as ens, \
             mock.patch.object(bridge, "Browser", return_value=fake) as br_cls:
            rc, out, err = _run_main(["browser", "open"])
        self.assertEqual(rc, 0, err)
        ens.assert_called_once()
        br_cls.assert_called_once_with(session="agyh-open")
        fake.open_tab.assert_called_once_with("https://gemini.google.com")
        self.assertIn("in Ardia", out)


if __name__ == "__main__":
    unittest.main()
