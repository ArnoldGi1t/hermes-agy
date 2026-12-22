"""Offline unit tests for Tailscale + Tailscale Funnel preflight checks.

Run: python3 -m unittest tests.test_tailscale -v
"""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from unittest import mock

# Never touch this machine's own MCP server.
os.environ["AGY_AT_HOME_SERVER_UNIT"] = "agyh-test-no-such-unit"
os.environ["AGY_AT_HOME_SERVER_ENV"] = "/nonexistent/agy-at-home-test/server.env"

from agy_at_home import tailscale  # noqa: E402


def _cp(cmd: list[str], rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, rc, stdout, stderr)


HEALTHY_STATUS_JSON = json.dumps({
    "BackendState": "Running",
    "Self": {"DNSName": "devbox.tail1234.ts.net."},
})

HEALTHY_FUNNEL_JSON = json.dumps({
    "TCP": {"443": {"HTTPS": True}},
    "Web": {
        "devbox.tail1234.ts.net:443": {
            "Handlers": {"/": {"Proxy": "http://127.0.0.1:8791"}}
        }
    },
    "AllowFunnel": {"devbox.tail1234.ts.net:443": True},
})

WRONG_PORT_FUNNEL_JSON = json.dumps({
    "TCP": {"443": {"HTTPS": True}},
    "Web": {
        "devbox.tail1234.ts.net:443": {
            "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}
        }
    },
    "AllowFunnel": {"devbox.tail1234.ts.net:443": True},
})


class TailscalePreflightTest(unittest.TestCase):
    def _mock_run(self, status_cp: subprocess.CompletedProcess[str], funnel_cp: subprocess.CompletedProcess[str] | None = None):
        def fake_run(cmd, *args, **kwargs):
            if cmd[1:3] == ["status", "--json"]:
                return status_cp
            if cmd[1:3] == ["funnel", "status"]:
                return funnel_cp if funnel_cp is not None else _cp(cmd, 0, "{}")
            if cmd[1:3] == ["serve", "status"]:
                return _cp(cmd, 0, "{}")
            return _cp(cmd, 1, "", "unexpected command")

        return fake_run

    def test_healthy_funnel_json(self) -> None:
        fake = self._mock_run(
            _cp(["tailscale", "status", "--json"], 0, HEALTHY_STATUS_JSON),
            _cp(["tailscale", "funnel", "status", "--json"], 0, HEALTHY_FUNNEL_JSON),
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake),
        ):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertTrue(st.ok, st.errors)
        self.assertTrue(st.installed)
        self.assertTrue(st.daemon_running)
        self.assertEqual(st.backend_state, "Running")
        self.assertEqual(st.dns_name, "devbox.tail1234.ts.net")
        self.assertEqual(st.public_url, "https://devbox.tail1234.ts.net")
        self.assertTrue(st.funnel_active)
        self.assertTrue(st.funnel_target_match)
        self.assertTrue(st.public_url_matches)
        self.assertEqual(st.errors, ())

    def test_healthy_funnel_text_output(self) -> None:
        text_funnel = (
            "https://devbox.tail1234.ts.net (Funnel on)\n"
            "|-- / proxy http://127.0.0.1:8791\n"
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd[1:3] == ["status", "--json"]:
                return _cp(cmd, 0, HEALTHY_STATUS_JSON)
            if cmd[1:] == ["funnel", "status", "--json"]:
                return _cp(cmd, 1, "", "flag provided but not defined: -json")
            if cmd[1:] == ["funnel", "status"]:
                return _cp(cmd, 0, text_funnel)
            return _cp(cmd, 1, "", "")

        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake_run),
        ):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertTrue(st.ok, st.errors)
        self.assertTrue(st.funnel_target_match)
        self.assertEqual(st.funnel_https_ports, (443,))

    def test_tailscale_not_installed(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertFalse(st.ok)
        self.assertFalse(st.installed)
        self.assertTrue(any("not installed" in e for e in st.errors))

    def test_stopped_tailscaled(self) -> None:
        fake = self._mock_run(
            _cp(["tailscale", "status", "--json"], 1, "", "failed to connect to local tailscaled"),
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake),
        ):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertFalse(st.ok)
        self.assertFalse(st.daemon_running)
        self.assertTrue(any("tailscaled" in e for e in st.errors))
        self.assertTrue(any("systemctl enable --now tailscaled" in r for r in st.remediation))

    def test_logged_out_needs_login(self) -> None:
        logged_out = json.dumps({"BackendState": "NeedsLogin", "Self": {"DNSName": ""}})
        fake = self._mock_run(_cp(["tailscale", "status", "--json"], 0, logged_out))
        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake),
        ):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertFalse(st.ok)
        self.assertEqual(st.backend_state, "NeedsLogin")
        self.assertTrue(any("NeedsLogin" in e for e in st.errors))
        self.assertIn("tailscale up", st.remediation)

    def test_funnel_missing_or_wrong_port(self) -> None:
        fake = self._mock_run(
            _cp(["tailscale", "status", "--json"], 0, HEALTHY_STATUS_JSON),
            _cp(["tailscale", "funnel", "status", "--json"], 0, WRONG_PORT_FUNNEL_JSON),
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake),
        ):
            st = tailscale.check_tailscale_funnel(port=8791, configured_public_url="https://devbox.tail1234.ts.net")
        self.assertFalse(st.ok)
        self.assertTrue(st.funnel_active)
        self.assertFalse(st.funnel_target_match)
        self.assertTrue(any("8791" in e for e in st.errors))
        self.assertTrue(any("tailscale funnel --bg 8791" in r for r in st.remediation))

    def test_public_url_mismatch_fails_loudly_no_fallback(self) -> None:
        fake = self._mock_run(
            _cp(["tailscale", "status", "--json"], 0, HEALTHY_STATUS_JSON),
            _cp(["tailscale", "funnel", "status", "--json"], 0, HEALTHY_FUNNEL_JSON),
        )
        with (
            mock.patch("shutil.which", return_value="/usr/bin/tailscale"),
            mock.patch("subprocess.run", side_effect=fake),
        ):
            with self.assertRaises(tailscale.TailscaleError) as ctx:
                tailscale.require_tailscale_funnel(
                    port=8791,
                    configured_public_url="https://random.trycloudflare.com",
                )
        self.assertEqual(ctx.exception.exit_code, 8)
        self.assertFalse(ctx.exception.status.public_url_matches)
        self.assertIn("does not match Tailscale Funnel URL", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
