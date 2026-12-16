"""CLI 子进程代理透传：netcheck.proxy_env() 的 HTTPS_PROXY/HTTP_PROXY/NO_PROXY。"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from noetis.engines import codebuddy_cli, engines, opencode_cli


PROXY_ENV = {"HTTPS_PROXY": "http://127.0.0.1:7897", "HTTP_PROXY": "http://127.0.0.1:7897",
             "NO_PROXY": "localhost,127.0.0.1,ignored.example", "PATH": "/usr/bin"}


class ProxyPassthroughTest(unittest.TestCase):
    def test_engines_popen_forwards_proxy_env(self):
        with mock.patch.object(engines.netcheck, "proxy_env", return_value=PROXY_ENV), \
                mock.patch.object(engines.subprocess, "Popen", return_value="proc") as popen:
            self.assertEqual(engines._popen(["codex"], Path(".")), "proc")
        self.assertEqual(popen.call_args.kwargs["env"], PROXY_ENV)

    def test_opencode_environment_keeps_proxy_env(self):
        with mock.patch.object(opencode_cli.netcheck, "proxy_env", return_value=PROXY_ENV):
            env = opencode_cli.environment(chat=True)
        for key, value in PROXY_ENV.items():
            self.assertEqual(env[key], value)

    def test_codebuddy_subprocess_receives_proxy_env(self):
        calls = []

        class Proc:
            returncode = 0

            def poll(self):
                return 0

            def wait(self):
                return 0

        def popen(args, **kwargs):
            calls.append(kwargs)
            return Proc()

        out = json.dumps({"type": "result", "subtype": "success", "result": "ok"})
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(codebuddy_cli, "path", return_value="codebuddy"), \
                mock.patch.object(codebuddy_cli.netcheck, "proxy_env", return_value=PROXY_ENV), \
                mock.patch.object(codebuddy_cli.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(engines, "_communicate", return_value=out):
            self.assertEqual(codebuddy_cli.run({}, "q", Path(directory), []), "ok")
        env = calls[0]["env"]
        self.assertEqual(env["HTTPS_PROXY"], PROXY_ENV["HTTPS_PROXY"])
        self.assertEqual(env["HTTP_PROXY"], PROXY_ENV["HTTP_PROXY"])
        self.assertEqual(env["NO_PROXY"], PROXY_ENV["NO_PROXY"])


if __name__ == "__main__":
    unittest.main()
