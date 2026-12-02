"""Contract tests for the provider-container probe."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import io
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from bench.egress import load_profiles


ROOT = Path(__file__).resolve().parents[1]
PROBE_PATH = ROOT / "bench" / "providers" / "docker" / "probe.py"


def load_probe():
    spec = importlib.util.spec_from_file_location("container_probe", PROBE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Clock:
    def __init__(self):
        self.values = []

    def __call__(self):
        value = __import__("time").perf_counter()
        self.values.append(value)
        return value


class FakeAdapter:
    version = "observed-version"

    def __init__(self, events):
        self.events = events

    def start(self):
        self.events.append("start")

    def navigate(self, url):
        self.events.append(("navigate", url))
        return {
            "status": 200,
            "final_url": url + "#final",
            "body": "<title>Observed</title> expected marker",
            "title": "Observed",
            "redirects": 1,
        }

    def close(self):
        self.events.append("close")


class ProbeTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_warm_opens_blank_before_timer_and_target_exactly_once(self):
        events = []
        clock_values = []

        def clock():
            events.append("clock")
            value = __import__("time").perf_counter()
            clock_values.append(value)
            return value

        result = self.probe.run_probe(
            "playwright",
            "https://target.invalid/path",
            "expected marker",
            mode="warm",
            adapter_factory=lambda _: FakeAdapter(events),
            clock=clock,
            metrics=lambda: (0, 0),
        )

        self.assertEqual(
            events,
            [
                "clock",
                "start",
                "clock",
                ("navigate", "about:blank"),
                "clock",
                ("navigate", "https://target.invalid/path"),
                "clock",
                "close",
            ],
        )
        self.assertEqual(result["startup_ms"], round((clock_values[1] - clock_values[0]) * 1000))
        self.assertEqual(result["elapsed_ms"], round((clock_values[3] - clock_values[2]) * 1000))
        self.assertTrue(result["ok"])
        self.assertTrue(result["sentinel"])

    def test_cold_timer_includes_startup_and_target_is_loaded_once(self):
        events = []
        observed_metrics = self.probe._metrics()
        clock = Clock()
        result = self.probe.run_probe(
            "camoufox",
            "https://target.invalid/",
            "expected marker",
            mode="cold",
            adapter_factory=lambda _: FakeAdapter(events),
            clock=clock,
            metrics=lambda: observed_metrics,
        )

        self.assertEqual(
            events,
            ["start", ("navigate", "https://target.invalid/"), "close"],
        )
        self.assertEqual(result["startup_ms"], round((clock.values[1] - clock.values[0]) * 1000))
        self.assertEqual(result["elapsed_ms"], round((clock.values[2] - clock.values[0]) * 1000))
        self.assertEqual((result["cpu_ms"], result["peak_rss_mb"]), observed_metrics)

    def test_failure_is_normalized_as_json_compatible_result(self):
        class Broken:
            version = "unknown"

            def start(self):
                raise RuntimeError("browser unavailable")

            def close(self):
                pass

        result = self.probe.run_probe(
            "patchright",
            "https://target.invalid/",
            "marker",
            mode="cold",
            adapter_factory=lambda _: Broken(),
            clock=Clock(),
            metrics=lambda: (0, 0),
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], None)
        self.assertIn("browser unavailable", result["err"])
        required = {
            "ok", "status", "final_url", "bytes", "sentinel", "challenge",
            "title", "startup_ms", "elapsed_ms", "peak_rss_mb", "cpu_ms", "err",
        }
        self.assertTrue(required.issubset(result))
        json.dumps(result)


class ProbeCliTests(unittest.TestCase):
    def test_unknown_provider_prints_one_error_json_line(self):
        env = dict(os.environ, ABG_PROVIDER="not-a-provider")
        completed = subprocess.run(
            [sys.executable, str(PROBE_PATH), "https://target.invalid/", "marker"],
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        lines = completed.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertFalse(payload["ok"])
        self.assertIn("unknown provider", payload["err"])

    def test_completed_probe_failure_still_exits_zero(self):
        probe = load_probe()
        payload = {
            "ok": False, "status": 403, "final_url": "u", "bytes": 1,
            "sentinel": False, "challenge": "access_denied", "title": "",
            "startup_ms": 0, "elapsed_ms": 0, "peak_rss_mb": 0,
            "cpu_ms": 0, "err": "",
        }
        with patch.object(probe, "run_probe", return_value=payload), patch.object(
            sys, "stdout", new_callable=io.StringIO
        ):
            self.assertEqual(probe.main(["u", "s"]), 0)

    def test_provider_stdout_is_redirected_so_stdout_has_one_json_line(self):
        probe = load_probe()
        payload = {
            "ok": False, "status": None, "final_url": "u", "bytes": 0,
            "sentinel": False, "challenge": "none", "title": "",
            "startup_ms": 0, "elapsed_ms": 0, "peak_rss_mb": 0,
            "cpu_ms": 0, "err": "provider noise",
        }

        def noisy(*args, **kwargs):
            print("library diagnostic")
            return payload

        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(probe, "run_probe", side_effect=noisy), patch.object(
            sys, "stdout", stdout
        ), patch.object(sys, "stderr", stderr):
            self.assertEqual(probe.main(["u", "s"]), 0)
        self.assertEqual(len(stdout.getvalue().splitlines()), 1)
        self.assertIn("library diagnostic", stderr.getvalue())


class AdapterContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_primp_rejects_an_unrecognized_profile_before_importing_provider(self):
        adapter = self.probe.PrimpAdapter()
        adapter.profile = "chrome_140"
        with self.assertRaisesRegex(ValueError, "unsupported primp profile"):
            adapter.start()

    def test_empty_sentinel_fails_before_adapter_construction(self):
        constructed = []
        result = self.probe.run_probe(
            "curl", "https://target.invalid/", "", mode="cold",
            adapter_factory=lambda provider: constructed.append(provider),
            clock=Clock(), metrics=lambda: (0, 0),
        )
        self.assertEqual(constructed, [])
        self.assertFalse(result["ok"])
        self.assertIn("empty sentinel", result["err"])

    def test_response_byte_count_preserves_non_utf8_transport_size(self):
        normalized = self.probe._result(
            200, "https://target.invalid/", b"\xffmarker", 0
        )
        events = []

        class Adapter(FakeAdapter):
            def navigate(self, url):
                events.append(("navigate", url))
                return normalized

        result = self.probe.run_probe(
            "curl",
            "https://target.invalid/",
            "marker",
            mode="cold",
            adapter_factory=lambda _: Adapter(events),
            clock=Clock(),
            metrics=lambda: (0, 0),
        )
        self.assertEqual(result["bytes"], 7)

    def test_challenge_metadata_does_not_override_sentinel_success(self):
        class Challenged(FakeAdapter):
            def navigate(self, url):
                return {
                    "status": 200, "final_url": url,
                    "body": (
                        "<html><head><title>Just a moment...</title></head>"
                        "<body><p>expected marker</p></body></html>"
                    ),
                    "title": "", "redirects": 0,
                }

        result = self.probe.run_probe(
            "playwright", "https://target.invalid/", "expected marker",
            mode="cold", adapter_factory=lambda _: Challenged([]),
            clock=Clock(), metrics=lambda: (0, 0),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["challenge"], "suspected")

    def test_adapters_honor_abg_proxy_and_direct_when_unset(self):
        proxy = "http://user:pass@proxy.invalid:8080"
        completed = subprocess.CompletedProcess(
            [], 0, stdout=b"marker\nABG_CURL_META:200\thttps://final.invalid/\t1\t{}",
            stderr=b"",
        )

        class Response:
            status_code = 200
            url = "https://final.invalid/"
            content = b"marker"
            history = ()
            headers = {}

        with patch.dict(os.environ):
            os.environ.pop("ABG_PROXY", None)
            with patch.object(self.probe.subprocess, "run", return_value=completed) as run:
                self.probe.CurlAdapter().navigate("https://target.invalid/")
                self.assertNotIn("--proxy", run.call_args.args[0])

        with patch.dict(os.environ, {"ABG_PROXY": proxy}):
            with patch.object(self.probe.subprocess, "run", return_value=completed) as run:
                self.probe.CurlAdapter().navigate("https://target.invalid/")
                command = run.call_args.args[0]
            self.assertNotIn("--proxy", command)
            self.assertFalse(any("pass@" in part for part in command))
            self.assertNotIn("ALL_PROXY", run.call_args.kwargs["env"])

            captured = {}

            def get(*args, **kwargs):
                captured.update(kwargs)
                return Response()

            curl_cffi = types.ModuleType("curl_cffi")
            requests_mod = types.ModuleType("curl_cffi.requests")
            requests_mod.get = get
            curl_cffi.requests = requests_mod
            with patch.dict(sys.modules, {
                "curl_cffi": curl_cffi,
                "curl_cffi.requests": requests_mod,
            }):
                for supplied in (proxy, "socks5://proxy.invalid:1080", "socks5h://proxy.invalid:1080"):
                    with self.subTest(proxy=supplied), patch.dict(os.environ, {"ABG_PROXY": supplied}):
                        captured.clear()
                        self.probe.CurlCffiAdapter().navigate("https://target.invalid/")
                        self.assertEqual(captured.get("proxy"), supplied)

            primp_kwargs = {}

            class Client:
                def __init__(self, **kwargs):
                    primp_kwargs.update(kwargs)

                def get(self, url):
                    return Response()

            primp_mod = types.ModuleType("primp")
            primp_mod.Client = Client
            adapter = self.probe.PrimpAdapter()
            with patch.dict(sys.modules, {"primp": primp_mod}):
                adapter.start()
            self.assertEqual(primp_kwargs.get("proxy"), proxy)
            self.assertEqual(primp_kwargs.get("impersonate"), "chrome")

    def test_browser_adapters_pass_proxy_server_on_launch(self):
        proxy = "http://user:pass@proxy.invalid:8080"
        launched = {}

        class Browser:
            def new_page(self):
                return Mock(context=Mock(pages=[]))

            def close(self):
                pass

        class Chromium:
            def launch(self, **kwargs):
                launched["playwright"] = kwargs
                return Browser()

        class Runtime:
            chromium = Chromium()

            def start(self):
                return self

            def stop(self):
                pass

        class SyncApi:
            def start(self):
                return Runtime()

        def sync_playwright():
            return SyncApi()

        playwright_mod = types.ModuleType("playwright")
        sync_mod = types.ModuleType("playwright.sync_api")
        sync_mod.sync_playwright = sync_playwright
        playwright_mod.sync_api = sync_mod
        patchright_mod = types.ModuleType("patchright")
        patchright_sync = types.ModuleType("patchright.sync_api")
        patchright_sync.sync_playwright = sync_playwright
        patchright_mod.sync_api = patchright_sync

        class Camoufox:
            def __init__(self, **kwargs):
                launched["camoufox"] = kwargs

            def __enter__(self):
                return Browser()

            def __exit__(self, *args):
                return None

        camoufox_mod = types.ModuleType("camoufox")
        camoufox_sync = types.ModuleType("camoufox.sync_api")
        camoufox_sync.Camoufox = Camoufox
        camoufox_mod.sync_api = camoufox_sync

        with patch.dict(os.environ, {"ABG_PROXY": proxy}), patch.dict(sys.modules, {
            "playwright": playwright_mod,
            "playwright.sync_api": sync_mod,
            "patchright": patchright_mod,
            "patchright.sync_api": patchright_sync,
            "camoufox": camoufox_mod,
            "camoufox.sync_api": camoufox_sync,
        }):
            expected = self.probe.playwright_proxy(proxy)
            self.probe.PlaywrightAdapter().start()
            self.assertEqual(launched["playwright"].get("proxy"), expected)
            self.probe.PatchrightAdapter().start()
            self.probe.CamoufoxAdapter().start()
            self.assertEqual(launched["camoufox"].get("proxy"), expected)

    def test_pydoll_adds_proxy_server_argument_when_set(self):
        proxy = "http://user:pass@proxy.invalid:8080"
        captured = {}

        class Awaitable:
            def __init__(self, value):
                self.value = value

            def __await__(self):
                if False:
                    yield None
                return self.value

        class ChromiumOptions:
            def __init__(self):
                self.arguments = []

            def add_argument(self, argument):
                self.arguments.append(argument)

        class Chrome:
            def __init__(self, options):
                captured["options"] = options

            def start(self):
                return Awaitable(object())

            def stop(self):
                return Awaitable(None)

        chromium = types.ModuleType("pydoll.browser.chromium")
        chromium.Chrome = Chrome
        options_module = types.ModuleType("pydoll.browser.options")
        options_module.ChromiumOptions = ChromiumOptions
        browser = types.ModuleType("pydoll.browser")
        browser.__path__ = []
        pydoll = types.ModuleType("pydoll")
        pydoll.__path__ = []
        modules = {
            "pydoll": pydoll,
            "pydoll.browser": browser,
            "pydoll.browser.chromium": chromium,
            "pydoll.browser.options": options_module,
        }
        with patch.dict(os.environ, {"ABG_PROXY": proxy}), patch.dict(sys.modules, modules):
            adapter = self.probe.PydollAdapter()
            adapter.start()
        self.assertIn("--proxy-server=" + proxy, captured["options"].arguments)

    def test_entrance_fetch_uses_proxy_handler_when_set(self):
        proxy = "http://user:pass@proxy.invalid:8080"
        opened = {}

        class FakeOpener:
            def open(self, request, timeout=120):
                opened["request"] = request
                opened["timeout"] = timeout

                class Resp:
                    status = 200
                    headers = {}

                    def geturl(self):
                        return "https://example.invalid/"

                    def read(self):
                        return b"<rss></rss>"

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return None

                return Resp()

        fake = FakeOpener()
        with patch.dict(os.environ, {"ABG_PROXY": proxy}):
            with patch.object(self.probe, "build_opener", return_value=fake) as build:
                self.probe._fetch_entrance("https://example.invalid/")
        self.assertEqual(build.call_count, 1)
        handler = build.call_args.args[0]
        self.assertEqual(handler.proxies.get("http"), proxy)
        self.assertEqual(handler.proxies.get("https"), proxy)
        self.assertEqual(opened["timeout"], 120)

    def test_curl_enables_cookie_engine_for_session_redirects(self):
        captured = []
        completed = subprocess.CompletedProcess(
            [], 0, stdout=b"marker\nABG_CURL_META:200\thttps://final.invalid/\t1\t{}",
            stderr=b"",
        )
        with patch.object(self.probe.subprocess, "run", return_value=completed) as run:
            self.probe.CurlAdapter().navigate("https://target.invalid/")
            captured = run.call_args.args[0]
        self.assertIn("--cookie", captured)
        self.assertEqual(captured[captured.index("--cookie") + 1], "")

    def test_browser_snapshot_waits_for_spa_and_reads_iframe_without_renavigation(self):
        events = []

        class Frame:
            def __init__(self, contents):
                self.contents = iter(contents)

            def content(self):
                value = next(self.contents)
                events.append(("content", value))
                return value

        class Page:
            frames = [Frame(["spa-shell", "spa-shell"]), Frame(["", "marker"])]

            def wait_for_timeout(self, milliseconds):
                events.append(("wait", milliseconds))

        body = self.probe._playwright_body(Page(), "marker")
        self.assertIn("marker", body)
        self.assertEqual(events.count(("wait", 50)), 1)

    def test_pydoll_uses_required_start_options_and_unwraps_nested_cdp_value(self):
        calls = []

        class Awaitable:
            def __init__(self, value):
                self.value = value

            def __await__(self):
                if False:
                    yield None
                return self.value

        class Tab:
            def go_to(self, url, timeout):
                calls.append(("go_to", url, timeout))
                return Awaitable(None)

            def execute_script(self, script, return_by_value=False):
                calls.append(("script", script, return_by_value))
                return Awaitable({
                    "result": {"result": {"value": {
                        "html": "<html><title>CDP</title>marker</html>",
                        "title": "CDP",
                        "url": "https://final.invalid/",
                    }}}
                })

        class ChromiumOptions:
            def __init__(self):
                self.arguments = []

            def add_argument(self, argument):
                self.arguments.append(argument)

        class Chrome:
            def __init__(self, options):
                calls.append(("options", options))

            def start(self):
                return Awaitable(Tab())

            def stop(self):
                return Awaitable(None)

        chromium = types.ModuleType("pydoll.browser.chromium")
        chromium.Chrome = Chrome
        options_module = types.ModuleType("pydoll.browser.options")
        options_module.ChromiumOptions = ChromiumOptions
        browser = types.ModuleType("pydoll.browser")
        browser.__path__ = []
        pydoll = types.ModuleType("pydoll")
        pydoll.__path__ = []
        modules = {
            "pydoll": pydoll,
            "pydoll.browser": browser,
            "pydoll.browser.chromium": chromium,
            "pydoll.browser.options": options_module,
        }
        with patch.dict(sys.modules, modules):
            adapter = self.probe.PydollAdapter()
            adapter.start()
            result = adapter.navigate("https://target.invalid/")
            adapter.close()

        options = calls[0][1]
        self.assertEqual(options.binary_location, "/usr/bin/chromium")
        self.assertIs(options.headless, True)
        self.assertEqual(options.start_timeout, 60)
        # Without these the Debian chromium sandbox refuses to start under
        # --user 1002:1002, and every cell fails on the start timeout.
        self.assertEqual(options.arguments,
                         ["--no-sandbox", "--disable-dev-shm-usage",
                          "--disable-gpu", "--disable-dbus"])
        self.assertEqual(calls[1], ("go_to", "https://target.invalid/", 120))
        self.assertEqual(result["final_url"], "https://final.invalid/")
        self.assertEqual(result["title"], "CDP")
        self.assertIn("marker", result["body"])
        self.assertIs(calls[2][2], True)
        # pydoll navigates through CDP go_to() and has no response object.
        self.assertIsNone(result["headers"])

    def test_empty_headers_and_missing_headers_are_distinct(self):
        events = []

        class EmptyHeaders(FakeAdapter):
            def navigate(self, url):
                payload = super().navigate(url)
                payload["headers"] = {}
                return payload

        class MissingHeaders(FakeAdapter):
            def navigate(self, url):
                payload = super().navigate(url)
                payload["headers"] = None
                return payload

        empty = self.probe.run_probe(
            "curl", "https://target.invalid/", "expected marker",
            mode="cold", adapter_factory=lambda _: EmptyHeaders(events),
            clock=Clock(), metrics=lambda: (0, 0),
        )
        missing = self.probe.run_probe(
            "curl", "https://target.invalid/", "expected marker",
            mode="cold", adapter_factory=lambda _: MissingHeaders(events),
            clock=Clock(), metrics=lambda: (0, 0),
        )
        self.assertEqual(empty["headers"], {})
        self.assertIsNone(missing["headers"])
        self.assertNotEqual(json.dumps(empty["headers"]), json.dumps(missing["headers"]))
        self.assertIn("challenge_markers", empty)
        self.assertIn("challenge_markers", missing)

    def test_curl_parses_header_json_as_last_write_out_field(self):
        header_json = '{\n  "cf-mitigated":\t"challenge"\n}'
        completed = subprocess.CompletedProcess(
            [], 0,
            stdout=(
                b"marker body"
                + b"\nABG_CURL_META:200\thttps://final.invalid/\t1\t"
                + header_json.encode()
            ),
            stderr=b"",
        )
        with patch.object(self.probe.subprocess, "run", return_value=completed) as run:
            result = self.probe.CurlAdapter().navigate("https://target.invalid/")
            write_out = run.call_args.args[0][run.call_args.args[0].index("--write-out") + 1]
        self.assertEqual(result["headers"]["cf-mitigated"], "challenge")
        self.assertEqual(result["body"], "marker body")
        self.assertTrue(write_out.endswith("%{header_json}"))
        self.assertEqual(write_out.count("%{header_json}"), 1)

    def test_curl_cffi_navigation_classifies_only_provider_timeouts(self):
        class CurlError(OSError):
            pass

        class RequestException(CurlError):
            pass

        class Timeout(RequestException):
            __module__ = "curl_cffi.requests.exceptions"

        class ConnectTimeout(Timeout):
            pass

        class ConnectionError(RequestException):
            __module__ = "curl_cffi.requests.exceptions"

        unrelated_timeout = type("Timeout", (OSError,), {"__module__": "other.requests"})
        curl_cffi = types.ModuleType("curl_cffi")
        requests_mod = types.ModuleType("curl_cffi.requests")
        curl_cffi.requests = requests_mod
        for error_type, expected_err in (
            (Timeout, "timeout"),
            (ConnectTimeout, "timeout"),
            (ConnectionError, "ConnectionError: request failed"),
            (TimeoutError, "timeout"),
            (unrelated_timeout, "Timeout: request failed"),
        ):
            with self.subTest(error_type=error_type):
                def get(*args, **kwargs):
                    raise error_type("request failed")

                requests_mod.get = get
                with patch.dict(sys.modules, {
                    "curl_cffi": curl_cffi,
                    "curl_cffi.requests": requests_mod,
                }):
                    payload = self.probe.run_probe(
                        "curl_cffi", "https://target.invalid/", "marker",
                        mode="cold", metrics=lambda: (0, 0),
                    )
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["err"], expected_err)

    def test_curl_cffi_timeout_translation_preserves_cause_without_credentials(self):
        class RequestException(OSError):
            pass

        class Timeout(RequestException):
            __module__ = "curl_cffi.requests.exceptions"

        original = Timeout("request failed via http://user:secret@proxy.invalid:8080")

        def get(*args, **kwargs):
            raise original

        curl_cffi = types.ModuleType("curl_cffi")
        requests_mod = types.ModuleType("curl_cffi.requests")
        requests_mod.get = get
        curl_cffi.requests = requests_mod
        with patch.dict(sys.modules, {
            "curl_cffi": curl_cffi,
            "curl_cffi.requests": requests_mod,
        }):
            with self.assertRaises(TimeoutError) as caught:
                self.probe.CurlCffiAdapter().navigate("https://target.invalid/")
        self.assertIs(caught.exception.__cause__, original)
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("proxy.invalid", str(caught.exception))

    def test_curl_cffi_and_primp_pass_response_headers(self):
        class Response:
            status_code = 200
            url = "https://final.invalid/"
            content = b"marker"
            history = ()
            headers = {"Cf-Mitigated": "challenge"}

        curl_cffi = types.ModuleType("curl_cffi")
        requests_mod = types.ModuleType("curl_cffi.requests")
        requests_mod.get = lambda *args, **kwargs: Response()
        curl_cffi.requests = requests_mod
        with patch.dict(sys.modules, {
            "curl_cffi": curl_cffi,
            "curl_cffi.requests": requests_mod,
        }):
            cffi_result = self.probe.CurlCffiAdapter().navigate("https://target.invalid/")
        self.assertEqual(cffi_result["headers"]["cf-mitigated"], "challenge")

        class Client:
            def get(self, url):
                return Response()

        primp = self.probe.PrimpAdapter()
        primp.client = Client()
        primp_result = primp.navigate("https://target.invalid/")
        self.assertEqual(primp_result["headers"]["cf-mitigated"], "challenge")

    def test_playwright_family_uses_goto_headers_or_none(self):
        class Frame:
            def content(self):
                return "<html>marker</html>"

        class Page:
            url = "https://final.invalid/"
            frames = [Frame()]

            def __init__(self, response):
                self._response = response

            def goto(self, url, wait_until="load", timeout=0):
                return self._response

            def on(self, event, handler):
                pass

            def remove_listener(self, event, handler):
                pass

            def title(self):
                return "Observed"

        class Response:
            status = 200
            headers = {"cf-mitigated": "challenge"}

        for adapter_cls in (
            self.probe.PlaywrightAdapter,
            self.probe.PatchrightAdapter,
            self.probe.CamoufoxAdapter,
        ):
            with self.subTest(adapter=adapter_cls.__name__):
                adapter = adapter_cls()
                adapter.page = Page(Response())
                adapter.sentinel = "marker"
                present = adapter.navigate("https://target.invalid/")
                self.assertEqual(present["headers"]["cf-mitigated"], "challenge")
                adapter.page = Page(None)
                missing = adapter.navigate("https://target.invalid/")
                self.assertIsNone(missing["headers"])


class ScraplingAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def _fake_modules(self, session_cls):
        fetchers = types.ModuleType("scrapling.fetchers")
        fetchers.StealthySession = session_cls
        scrapling = types.ModuleType("scrapling")
        scrapling.fetchers = fetchers
        return {"scrapling": scrapling, "scrapling.fetchers": fetchers}

    class _CfGatePage:
        class Request:
            resource_type = "document"

            def __init__(self, frame):
                self.frame = frame

            def is_navigation_request(self):
                return True

        def __init__(self, body, *, documents=(), frame_urls=(), after_wait=None):
            self.body = body
            self.status = 200
            self.content = Mock(return_value=body)
            self.documents = documents
            self.main_frame = self
            self.frames = [self, *(types.SimpleNamespace(url=url) for url in frame_urls)]
            self.url = "https://target.invalid/"
            self.listeners = {}
            self.waits = []
            self.after_wait = after_wait or {}

        def on(self, event, callback):
            self.listeners[event] = callback

        def remove_listener(self, event, callback):
            del self.listeners[event]

        def wait_for_timeout(self, ms):
            self.waits.append(ms)
            action = self.after_wait.get(len(self.waits))
            if action is not None:
                action(self)

        def redirect(self, body):
            self.url = "https://target.invalid/final"
            self.set_body(body)

        def set_body(self, body):
            self.body = body
            self.content.return_value = body

        def start_navigation(self):
            request = self.Request(self.main_frame)
            self.emit_navigation("request", request)
            return request

        def emit_navigation(self, event, request):
            callback = self.listeners.get(event)
            if callback is not None:
                callback(request)

        def emit_document(self, request, status, headers):
            self.status = status
            self.listeners["response"](types.SimpleNamespace(
                request=request, frame=request.frame, status=status, headers=headers,
            ))

    def _start_cf_gate_adapter(
        self, *, detected=None, with_solver=True, response_status=None, response_headers=None,
    ):
        class Session:
            def __init__(self, **kwargs):
                self.solver_calls = []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def fetch(self, url, *, page_setup, solve_cloudflare, **kwargs):
                page = self.page
                page_setup(page)
                for status, headers in page.documents:
                    request = page.start_navigation()
                    page.emit_document(request, status, headers)
                    page.emit_navigation("requestfinished", request)
                if solve_cloudflare and hasattr(self, "_cloudflare_solver"):
                    self._cloudflare_solver(page)
                return types.SimpleNamespace(
                    status=page.status if response_status is None else response_status,
                    url=page.url, body=page.body, headers=response_headers,
                )

        class SessionWithSolver(Session):
            @staticmethod
            def _detect_cloudflare(content):
                if isinstance(detected, Exception):
                    raise detected
                return detected

            def _cloudflare_solver(self, page, _attempts=0):
                self.solver_calls.append((page, _attempts))
                return page

        session_cls = SessionWithSolver if with_solver else Session
        adapter = self.probe.ScraplingAdapter()
        with patch.dict(sys.modules, self._fake_modules(session_cls)):
            adapter.start()
        self.addCleanup(adapter.close)
        return adapter

    def test_scrapling_cf_gate_skips_solver_without_cloudflare(self):
        clean = "<html><p>Real content</p></html>"
        jsd = '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        adapter = self._start_cf_gate_adapter()
        for body, status in ((clean, 200), (jsd, 200), (clean, 403)):
            with self.subTest(body=body, status=status):
                page = self._CfGatePage(body, documents=((status, {}),))
                adapter.session.page = page
                result = adapter.navigate(page.url)
                self.assertEqual(adapter.session.solver_calls, [])
                self.assertEqual(result["body"], body)
                self.assertEqual(result["status"], status)

    def test_scrapling_cf_gate_calls_solver_on_cloudflare(self):
        clean = "<html><p>Real content</p></html>"
        interstitial = (ROOT / "tests/fixtures/cf_interstitial_200body_403.html").read_text()
        marked = self._CfGatePage(
            clean, documents=((302, {}), (200, {"cf-mitigated": "challenge"})),
        )
        cases = (
            ("body", self._CfGatePage(interstitial), None),
            ("header", marked, None),
            ("embedded", self._CfGatePage(clean), "embedded"),
            ("frame", self._CfGatePage(
                clean, frame_urls=("https://challenges.cloudflare.com/widget",)), None),
            ("widget", self._CfGatePage('<div class="cf-turnstile" data-sitekey="x">'), None),
        )
        for signal, page, detected in cases:
            with self.subTest(signal=signal):
                adapter = self._start_cf_gate_adapter(detected=detected)
                adapter.session.page = page
                adapter.navigate(page.url)
                self.assertEqual(adapter.session.solver_calls, [(page, 0)])

        adapter = self._start_cf_gate_adapter()
        adapter.session.page = marked
        adapter.navigate(marked.url)
        unmarked = self._CfGatePage(clean)
        adapter.session.page = unmarked
        adapter.navigate(unmarked.url)
        self.assertEqual(adapter.session.solver_calls, [(marked, 0)])

    def test_scrapling_cf_gate_delegates_retries_and_errors(self):
        clean = "<html><p>Real content</p></html>"
        adapter = self._start_cf_gate_adapter()
        page = self._CfGatePage(clean)
        self.assertIs(adapter.session._cloudflare_solver(page, _attempts=1), page)
        self.assertEqual(adapter.session.solver_calls, [(page, 1)])
        page.content.assert_not_called()
        self.assertEqual(page.waits, [])

        for failure in ("content", "detector"):
            with self.subTest(failure=failure):
                error = RuntimeError(f"{failure} unavailable")
                adapter = self._start_cf_gate_adapter(
                    detected=error if failure == "detector" else None,
                )
                page = self._CfGatePage(clean)
                if failure == "content":
                    page.content.side_effect = error
                adapter.session.page = page
                adapter.navigate(page.url)
                self.assertEqual(adapter.session.solver_calls, [(page, 0)])
                self.assertEqual(page.waits, [250] * (20 if failure == "content" else 0))

        adapter = self._start_cf_gate_adapter(with_solver=False)
        adapter.session.page = self._CfGatePage(clean)
        result = adapter.navigate(adapter.session.page.url)
        self.assertEqual(result["body"], clean)
        self.assertFalse(hasattr(adapter.session, "_cloudflare_solver"))

    def test_scrapling_cf_gate_single_marker_calls_solver(self):
        adapter = self._start_cf_gate_adapter()
        for body in (
            "<html><p>__cf_chl</p></html>",
            '<html><a href="https://challenges.cloudflare.com/">Link</a></html>',
        ):
            with self.subTest(body=body):
                self.assertEqual(self.probe.detect_challenge(200, {}, body)[0], "none")
                page = self._CfGatePage(body)
                adapter.session.page = page
                adapter.session.solver_calls.clear()
                adapter.navigate(page.url)
                self.assertEqual(adapter.session.solver_calls, [(page, 0)])
                self.assertEqual(page.waits, [])

    def test_scrapling_cf_gate_polls_until_page_settles(self):
        clean = "<html><p>Real content</p></html>"
        marked = "<html><title>Just a moment...</title></html>"

        def request(page):
            page.pending_request = page.start_navigation()

        def respond(page):
            page.emit_document(page.pending_request, 200, {})
            page.emit_navigation("requestfinished", page.pending_request)

        def fail(page):
            page.emit_navigation("requestfailed", page.pending_request)

        def reload(page):
            request(page)
            respond(page)

        cases = (
            ("static", {}, 4, False, 5),
            ("redirect to CF", {2: lambda page: page.redirect(marked)}, 2, True, 3),
            ("redirect to clean", {2: lambda page: page.redirect(clean)}, 6, False, 7),
            ("same URL document", {3: reload}, 7, False, 8),
            ("pending navigation", {2: request, 5: respond}, 9, False, 7),
            ("failed navigation", {2: request, 5: fail}, 8, False, 6),
        )
        for label, after_wait, waits, solve, content_reads in cases:
            with self.subTest(label=label):
                adapter = self._start_cf_gate_adapter()
                page = self._CfGatePage(clean, after_wait=after_wait)
                adapter.session.page = page
                adapter.navigate(page.url)
                self.assertEqual(page.waits, [250] * waits)
                self.assertEqual(adapter.session.solver_calls, [(page, 0)] if solve else [])
                self.assertEqual(page.content.call_count, content_reads)
                self.assertEqual(page.listeners, {})

        for remaining in (0.5, TimeoutError("budget exceeded")):
            with self.subTest(remaining=remaining):
                # The first budget read happens when navigate sets fetch's timeout.
                deadline = types.SimpleNamespace(end=1, remaining_s=Mock(side_effect=[1.0, remaining]))
                adapter = self._start_cf_gate_adapter()
                page = self._CfGatePage(clean)
                adapter.session.page = page
                with patch.object(self.probe, "_DEADLINE", deadline):
                    adapter.navigate(page.url)
                self.assertEqual(page.waits, [])
                self.assertEqual(adapter.session.solver_calls, [])
                page.content.assert_not_called()

    def test_scrapling_cf_gate_content_errors_are_bounded(self):
        clean = "<html><p>Real content</p></html>"
        for errors, waits, solve in ((21, 20, True), (3, 6, False), (20, 20, False)):
            with self.subTest(errors=errors):
                adapter = self._start_cf_gate_adapter()
                page = self._CfGatePage(clean)
                page.content.side_effect = [RuntimeError("navigating")] * errors + [clean] * (21 - errors)
                adapter.session.page = page
                adapter.navigate(page.url)
                self.assertEqual(page.waits, [250] * waits)
                self.assertEqual(adapter.session.solver_calls, [(page, 0)] if solve else [])

    def test_scrapling_cf_gate_counts_navigation_by_request_identity(self):
        def fail_after_response(page):
            request = page.start_navigation()
            page.emit_document(request, 200, {})
            page.emit_navigation("requestfailed", request)

        adapter = self._start_cf_gate_adapter()
        page = self._CfGatePage(
            "<html><p>Real content</p></html>",
            after_wait={1: fail_after_response, 2: self._CfGatePage.start_navigation},
        )
        adapter.session.page = page
        adapter.navigate(page.url)
        self.assertEqual(adapter.session.solver_calls, [])
        self.assertEqual(page.waits, [250] * 20)
        self.assertEqual(page.content.call_count, 2)

    def test_scrapling_cf_gate_waits_for_streamed_body(self):
        clean = "<html><p>Real content</p></html>"

        def receive_headers(page):
            page.pending_request = page.start_navigation()
            page.emit_document(page.pending_request, 200, {})

        def finish_body(page):
            page.set_body("<html><p>Real content __cf_chl</p></html>")
            page.emit_navigation("requestfinished", page.pending_request)

        adapter = self._start_cf_gate_adapter()
        page = self._CfGatePage(clean, after_wait={1: receive_headers, 3: finish_body})
        adapter.session.page = page
        adapter.navigate(page.url)
        self.assertEqual(adapter.session.solver_calls, [(page, 0)])
        self.assertEqual(page.waits, [250] * 3)
        self.assertEqual(page.content.call_count, 2)

    def test_scrapling_skips_204_205_and_attachment_documents(self):
        cases = (
            (204, {"x-ignored": "204"}),
            (205, {"x-ignored": "205"}),
            (200, {"Content-Disposition": "  Attachment; filename=x "}),
        )
        for status, headers in cases:
            with self.subTest(status=status, headers=headers):
                adapter = self._start_cf_gate_adapter(
                    response_status=200, response_headers={"x-scrapling": "fallback"},
                )
                page = self._CfGatePage(
                    "<html><p>Real content</p></html>",
                    documents=((200, {"x-final": "1"}), (status, headers)),
                )
                adapter.session.page = page
                result = adapter.navigate(page.url)
                self.assertEqual(result["headers"], {"x-final": "1"})

    def test_scrapling_cf_gate_respects_deadline(self):
        cases = (
            ("budget shrinks during wait", [1.2, 1.2, 0.9], [200], 1),
            ("expired budget", [TimeoutError("budget exceeded")], [], 0),
        )
        for label, remaining, waits, content_reads in cases:
            with self.subTest(label=label):
                adapter = self._start_cf_gate_adapter()
                page = self._CfGatePage("<html><p>Real content</p></html>")
                deadline = types.SimpleNamespace(end=1, remaining_s=Mock(side_effect=remaining))
                with patch.object(self.probe, "_DEADLINE", deadline):
                    adapter.session._cloudflare_solver(page)
                self.assertEqual(adapter.session.solver_calls, [])
                self.assertEqual(page.waits, waits)
                self.assertEqual(page.content.call_count, content_reads)
                self.assertEqual(deadline.remaining_s.call_count, len(remaining))

    def test_scrapling_cf_gate_navigation_started_during_read_is_not_quiet(self):
        clean = "<html><p>Real content</p></html>"
        page = self._CfGatePage(clean)
        reads = []

        def read():
            reads.append(len(page.waits))
            if len(reads) == 2:
                page.pending_request = page.start_navigation()
            return clean

        def finish(page):
            page.emit_navigation("requestfinished", page.pending_request)

        page.content.side_effect = read
        page.after_wait = {2: finish}
        adapter = self._start_cf_gate_adapter()
        adapter.session.page = page
        adapter.navigate(page.url)
        self.assertEqual(adapter.session.solver_calls, [])
        self.assertEqual(page.waits, [250] * 5)
        self.assertEqual(page.content.call_count, 6)

    def test_scrapling_cf_gate_deadline_boundaries(self):
        cases = (
            ("entry below 1 s", [0.9] * 60, [], 0, 1),
            ("entry expired", [TimeoutError("budget exceeded")] * 60, [], 0, 1),
            ("loop below 1 s", [1.2] + [0.9] * 60, [], 1, 2),
            ("loop exactly 1 s", [1.2] + [1.0] * 60, [], 1, 2),
        )
        for label, remaining, waits, content_reads, calls in cases:
            with self.subTest(label=label):
                adapter = self._start_cf_gate_adapter()
                page = self._CfGatePage("<html><p>Real content</p></html>")
                deadline = types.SimpleNamespace(end=1, remaining_s=Mock(side_effect=remaining))
                with patch.object(self.probe, "_DEADLINE", deadline):
                    adapter.session._cloudflare_solver(page)
                self.assertEqual(adapter.session.solver_calls, [])
                self.assertEqual(page.waits, waits)
                self.assertEqual(page.content.call_count, content_reads)
                self.assertEqual(deadline.remaining_s.call_count, calls)

    def test_scrapling_cf_gate_first_read_waits_for_pending_navigation(self):
        marked = "<html><p>Real content __cf_chl</p></html>"
        page = self._CfGatePage(marked)

        class StartBeforeSolver:
            def __iter__(self):
                page.pending_request = page.start_navigation()
                return iter(())

        def finish(page):
            page.emit_navigation("requestfinished", page.pending_request)

        page.documents = StartBeforeSolver()
        page.after_wait = {2: finish}
        adapter = self._start_cf_gate_adapter()
        adapter.session.page = page
        adapter.navigate(page.url)
        self.assertEqual(adapter.session.solver_calls, [(page, 0)])
        self.assertEqual(page.waits, [250, 250])
        self.assertEqual(page.content.call_count, 1)

    def test_scrapling_cf_gate_forgets_navigation_after_fetch(self):
        adapter = self._start_cf_gate_adapter()
        hanging = self._CfGatePage(
            "<html><p>Real content</p></html>",
            after_wait={1: self._CfGatePage.start_navigation},
        )
        adapter.session.page = hanging
        adapter.navigate(hanging.url)
        self.assertEqual(adapter.session.solver_calls, [])
        marked = self._CfGatePage("<html><p>Real content __cf_chl</p></html>")
        adapter.session._cloudflare_solver(marked)
        self.assertEqual(adapter.session.solver_calls, [(marked, 0)])
        self.assertEqual(marked.waits, [])

    def test_scrapling_cf_gate_ignores_child_frame_requests(self):
        clean = "<html><p>Real content</p></html>"
        child = object()

        def child_navigation(page):
            page.emit_navigation("request", page.Request(child))

        adapter = self._start_cf_gate_adapter()
        page = self._CfGatePage(clean, after_wait={1: child_navigation})
        adapter.session.page = page
        adapter.navigate(page.url)
        self.assertEqual(adapter.session.solver_calls, [])
        self.assertEqual(page.waits, [250] * 4)
        self.assertEqual(page.content.call_count, 5)

    def test_scrapling_requests_cloudflare_solver(self):
        captured = {}

        class Page:
            status = 200
            url = "https://final.invalid/"
            body = b"<html>marker</html>"
            headers = {"cf-mitigated": "challenge"}
            history = ()

        class Session:
            def __init__(self, **kwargs):
                captured["init"] = kwargs

            def __enter__(self):
                return self

            def __exit__(self, *args):
                captured["closed"] = True

            def fetch(self, url, **kwargs):
                captured["fetch"] = (url, kwargs)
                return Page()

        with patch.dict(sys.modules, self._fake_modules(Session)):
            adapter = self.probe.ScraplingAdapter()
            adapter.start()
            result = adapter.navigate("https://target.invalid/")
            adapter.close()
        self.assertIs(captured["fetch"][1]["solve_cloudflare"], True)
        self.assertIs(captured["init"]["solve_cloudflare"], True)
        self.assertEqual(captured["init"]["retries"], 1)
        self.assertEqual(captured["fetch"][0], "https://target.invalid/")
        self.assertTrue(captured.get("closed"))

    def test_scrapling_warm_blank_does_not_call_fetch(self):
        captured = {}

        class Page:
            status = 200
            url = "https://final.invalid/"
            body = b"<html>marker</html>"
            headers = {}
            history = ()

        class Session:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def fetch(self, url, **kwargs):
                captured.setdefault("urls", []).append(url)
                if url == "about:blank":
                    raise RuntimeError(f"Failed to get response for {url}")
                return Page()

        with patch.dict(sys.modules, self._fake_modules(Session)):
            result = self.probe.run_probe(
                "scrapling",
                "https://target.invalid/",
                "marker",
                mode="warm",
                adapter_factory=lambda _: self.probe.ScraplingAdapter(),
                clock=Clock(),
                metrics=lambda: (0, 0),
            )
        self.assertNotIn("about:blank", captured.get("urls", []))
        self.assertTrue(result["ok"])
        self.assertTrue(result["sentinel"])

    def _probe_response(self, status, body, headers, cookies=None):
        page = types.SimpleNamespace(
            status=status, url="https://final.invalid/", body=body,
            headers=headers, history=(), cookies=cookies,
        )

        class Session:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def fetch(self, url, **kwargs):
                return page

        with patch.dict(sys.modules, self._fake_modules(Session)):
            return self.probe.run_probe(
                "scrapling", "https://target.invalid/", mode="cold",
                content_only=True, clock=Clock(), metrics=lambda: (0, 0),
            )

    def test_scrapling_drops_stale_cf_header_on_clean_2xx(self):
        body = (b"<html><title>Directory</title><body>Real content"
                b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js">'
                b"</script></body></html>")
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        for status in (200, 204, 299):
            with self.subTest(status=status):
                headers = {"CF-Mitigated": "challenge", "Content-Type": "text/html",
                           "X-Keep": "present"}
                result = self._probe_response(status, body, headers, cookies=clearance)
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"],
                                 {"content-type": "text/html", "x-keep": "present"})
                self.assertEqual(result["challenge"], "none")
                self.assertEqual(result["challenge_markers"], [])
                self.assertEqual(headers["CF-Mitigated"], "challenge")

    def test_scrapling_drops_stale_cf_header_with_platform_and_noindex(self):
        body = (b'<html><meta name="robots" content="noindex,nofollow">'
                b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js">'
                b'</script></html>')
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        headers = {"cf-mitigated": "challenge"}
        result = self._probe_response(200, body, headers, cookies=clearance)
        self.assertEqual(result["err"], "")
        self.assertEqual(result["headers"], {})
        self.assertEqual(headers, {"cf-mitigated": "challenge"})
        self.assertEqual(result["challenge"], "none")
        self.assertEqual(result["challenge_markers"], [])

    def test_scrapling_drops_stale_cf_header_with_ad_referrer_token(self):
        # A solved page whose ad iframe carries the solver's redirect URL.
        body = (b"<html><title>Directory</title><body>Real content"
                b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
                b'<iframe src="https://ads.invalid/x?ref=https%3A%2F%2Fsite.invalid%2F'
                b'%3F__cf_chl_tk%3DP.abc-1.0"></iframe></body></html>')
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        result = self._probe_response(200, body, {"cf-mitigated": "challenge"}, cookies=clearance)
        self.assertEqual(result["err"], "")
        self.assertEqual(result["headers"], {})
        self.assertEqual(result["challenge"], "none")
        self.assertEqual(result["challenge_markers"], [])

    def test_scrapling_preserves_cf_header_with_raw_cf_token(self):
        body = (b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
                b'<form action="/?__cf_chl_tk=P.abc"></form>')
        result = self._probe_response(200, body, {"cf-mitigated": "challenge"})
        self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
        self.assertEqual(result["challenge"], "suspected")

    def test_scrapling_preserves_cf_header_on_non_jsd_platform_path(self):
        for path in (
            "/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=x",
            "/CDN-CGI/CHALLENGE-PLATFORM/H/G/ORCHESTRATE/CHL_PAGE/V1?ray=x",
            "/cdn-cgi/challenge-platform",
            "/cdn-cgi/challenge-platform/scripts/jsd",
            "/cdn-cgi/challenge-platform/scripts/jsd-other/main.js",
        ):
            with self.subTest(path=path):
                body = f'<script src="{path}"></script>'.encode()
                headers = {"cf-mitigated": "challenge"}
                result = self._probe_response(200, body, headers)
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
                self.assertEqual(result["challenge"], "suspected")
                self.assertEqual(result["challenge_markers"],
                                 ["header_cf_mitigated", "body_cf_challenge_platform"])
                self.assertEqual(headers, {"cf-mitigated": "challenge"})

    def test_scrapling_preserves_cf_header_on_mixed_platform_paths(self):
        jsd = b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        orchestrate = (b'<script src="/cdn-cgi/challenge-platform/'
                       b'h/g/orchestrate/chl_page/v1?ray=x"></script>')
        for body in (jsd + orchestrate, orchestrate + jsd):
            with self.subTest(body=body):
                result = self._probe_response(200, body, {"cf-mitigated": "challenge"})
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
                self.assertEqual(result["challenge"], "suspected")
                self.assertEqual(result["challenge_markers"],
                                 ["header_cf_mitigated", "body_cf_challenge_platform"])

    def test_scrapling_drops_stale_cf_header_with_only_jsd_paths(self):
        scripts = ('<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
                   '<script src="/CDN-CGI/CHALLENGE-PLATFORM/SCRIPTS/JSD/main.js"></script>')
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        for body in (scripts, b"\xff" + scripts.encode()):
            with self.subTest(body=body):
                result = self._probe_response(200, body, {"cf-mitigated": "challenge"}, cookies=clearance)
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {})
                self.assertEqual(result["challenge"], "none")
                self.assertEqual(result["challenge_markers"], [])

    def test_scrapling_drops_stale_cf_header_with_mixed_case_jsd_paths(self):
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        for suffix in ("/SCRIPTS/JSD/main.js", "/Scripts/Jsd/main.js"):
            html = f'<script src="/cdn-cgi/challenge-platform{suffix}"></script>'
            for body in (html, html.encode()):
                with self.subTest(suffix=suffix, body_type=type(body).__name__):
                    result = self._probe_response(200, body, {"cf-mitigated": "challenge"}, cookies=clearance)
                    self.assertEqual(result["err"], "")
                    self.assertEqual(result["headers"], {})
                    self.assertEqual(result["challenge"], "none")
                    self.assertEqual(result["challenge_markers"], [])

    def test_scrapling_drops_stale_header_with_clearance_keeps_without(self):
        # The old word veto is gone; the fallback rule needs cf_clearance.
        jsd = '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        loader = '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>'
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        for body_text in (jsd + loader, jsd, loader):
            for body in (f'<html><p>Checking</p>{body_text}</html>',
                         b"\xff" + f'<html><p>Checking</p>{body_text}</html>'.encode()):
                with self.subTest(body_type=type(body).__name__):
                    headers = {"cf-mitigated": "challenge"}
                    # With cf_clearance the stale header is dropped.
                    result = self._probe_response(200, body, headers, cookies=clearance)
                    self.assertEqual(result["err"], "")
                    self.assertEqual(result["headers"], {})
                    self.assertEqual(result["challenge"], "none")
                    # Without cf_clearance the header stays (reason: no cookie).
                    headers2 = {"cf-mitigated": "challenge"}
                    result2 = self._probe_response(200, body, headers2, cookies=None)
                    self.assertEqual(result2["headers"], {"cf-mitigated": "challenge"})
                    self.assertEqual(result2["challenge"], "suspected")
                    self.assertIn("header_cf_mitigated", result2["challenge_markers"])

    def test_scrapling_drops_stale_cf_header_with_jsd_and_ordinary_words(self):
        body = (b'<html><p>A business challenge: cloudflare integration.</p>'
                b'<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
                b'</html>')
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        result = self._probe_response(200, body, {"cf-mitigated": "challenge"}, cookies=clearance)
        self.assertEqual(result["err"], "")
        self.assertEqual(result["headers"], {})
        self.assertEqual(result["challenge"], "none")
        self.assertEqual(result["challenge_markers"], [])

    def test_scrapling_preserves_cf_header_on_single_cf_body_marker(self):
        for marker, rule in (("cf_chl_opt", "body_cf_chl_opt"),
                             ("__cf_chl", "body_cf_chl"),
                             ("challenges.cloudflare.com", "body_cf_challenges_host")):
            with self.subTest(marker=marker):
                body = f"<html>{marker}</html>".encode()
                headers = {"cf-mitigated": "challenge"}
                result = self._probe_response(200, body, headers)
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
                self.assertEqual(result["challenge"], "suspected")
                self.assertEqual(result["challenge_markers"], ["header_cf_mitigated", rule])
                self.assertEqual(headers, {"cf-mitigated": "challenge"})

    def test_scrapling_preserves_cf_header_outside_2xx(self):
        for status in (None, 199, 300, 403, 429, 500):
            with self.subTest(status=status):
                result = self._probe_response(
                    status, b"<html>Real content</html>", {"cf-mitigated": "challenge"})
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
                self.assertEqual(result["challenge"], "suspected")
                self.assertIn("header_cf_mitigated", result["challenge_markers"])

    def test_scrapling_preserves_cf_header_on_2xx_interstitial(self):
        body = (ROOT / "tests/fixtures/cf_interstitial_200body_403.html").read_bytes()
        for value, verdict in (("challenge", "suspected"), ("interactive", "interactive")):
            with self.subTest(value=value):
                result = self._probe_response(200, body, {"cf-mitigated": value})
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], {"cf-mitigated": value})
                self.assertEqual(result["challenge"], verdict)
                self.assertIn("header_cf_mitigated", result["challenge_markers"])

    def test_scrapling_preserves_cf_header_on_2xx_captcha(self):
        for attr in ("src", "class", "id", "name"):
            for extra in ("", '<script src="/cdn-cgi/challenge-platform/jsd.js"></script>'):
                with self.subTest(attr=attr, extra=extra):
                    body = f'<html><input {attr}="captcha">{extra}</html>'.encode()
                    headers = {"cf-mitigated": "challenge"}
                    result = self._probe_response(200, body, headers)
                    self.assertEqual(result["err"], "")
                    self.assertEqual(result["headers"], {"cf-mitigated": "challenge"})
                    self.assertEqual(result["challenge"], "suspected")
                    self.assertIn("body_captcha", result["challenge_markers"])
                    self.assertIn("header_cf_mitigated", result["challenge_markers"])
                    self.assertEqual(headers, {"cf-mitigated": "challenge"})

    def test_scrapling_keeps_missing_and_empty_headers_distinct(self):
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".final.invalid"},)
        for headers, expected, cookies in ((None, None, None), ({}, {}, None),
                                           ({"cf-mitigated": "challenge"}, {}, clearance)):
            with self.subTest(headers=headers):
                result = self._probe_response(200, b"<html>Real content</html>", headers, cookies=cookies)
                self.assertEqual(result["err"], "")
                self.assertEqual(result["headers"], expected)
                self.assertEqual(result["challenge"], "none")

    def test_scrapling_engine_failure_is_normalized_not_raised(self):
        class Boom:
            def __init__(self, **kwargs):
                raise RuntimeError("browser unavailable")

        with patch.dict(sys.modules, self._fake_modules(Boom)):
            result = self.probe.run_probe(
                "scrapling",
                "https://target.invalid/",
                "marker",
                mode="cold",
                adapter_factory=lambda _: self.probe.ScraplingAdapter(),
                clock=Clock(),
                metrics=lambda: (0, 0),
            )
        self.assertFalse(result["ok"])
        self.assertIn("browser unavailable", result["err"])

    def test_scrapling_reports_package_version(self):
        class Page:
            status = 200
            url = "https://final.invalid/"
            body = b"marker"
            headers = {}
            history = ()

        class Session:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def fetch(self, url, **kwargs):
                return Page()

        with patch.dict(sys.modules, self._fake_modules(Session)), patch.object(
            self.probe, "_version", return_value="0.4.15"
        ):
            result = self.probe.run_probe(
                "scrapling",
                "https://target.invalid/",
                "marker",
                mode="cold",
                adapter_factory=lambda _: self.probe.ScraplingAdapter(),
                clock=Clock(),
                metrics=lambda: (0, 0),
            )
        self.assertEqual(result["provider_version"], "0.4.15")

    def test_make_adapter_selects_scrapling(self):
        adapter = None
        try:
            adapter = self.probe.make_adapter("scrapling")
        except ValueError:
            pass
        self.assertIsInstance(adapter, self.probe.ScraplingAdapter)


class M24ScraplingHeaderTests(unittest.TestCase):
    """M24: scrapling header logic uses page_setup and cf_clearance fallback."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def _run_scrapling(self, *, status, first_headers, html, cookies, events, calls_setup=True,
                       final_url="https://site.invalid/"):
        seen = {}

        class Session:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def fetch(self, url, **kwargs):
                seen["kwargs"] = kwargs
                main, child = object(), object()
                handlers = []
                page = types.SimpleNamespace(
                    main_frame=main,
                    on=lambda name, cb: handlers.append((name, cb)),
                    remove_listener=lambda name, cb: handlers.remove((name, cb)))
                seen["handlers"] = handlers
                if calls_setup and callable(kwargs.get("page_setup")):
                    kwargs["page_setup"](page)
                    for code, headers, where, kind in events:
                        frame_obj = main if where == "main" else child

                        class Req:
                            resource_type = kind

                        class Resp:
                            def __init__(self, s, h, f):
                                self.status = s
                                self.headers = dict(h)
                                self.frame = f
                                self.request = Req()

                            def all_headers(self):
                                return {**self.headers, "set-cookie": "sid=secret"}

                        response = Resp(code, headers, frame_obj)
                        for name, callback in handlers:
                            if name == "response":
                                callback(response)
                return types.SimpleNamespace(
                    status=status, url=final_url,
                    body=html.encode(), headers=dict(first_headers),
                    history=(), cookies=cookies)

        fetchers = types.ModuleType("scrapling.fetchers")
        fetchers.StealthySession = Session
        package = types.ModuleType("scrapling")
        package.fetchers = fetchers
        with patch.dict(sys.modules, {"scrapling": package, "scrapling.fetchers": fetchers}):
            adapter = self.probe.ScraplingAdapter()
            adapter.start()
            try:
                result = adapter.navigate("https://site.invalid/")
            finally:
                adapter.close()
        return result, seen

    def test_scrapling_primary_path_uses_last_document_headers(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        chain = [(307, {"location": "/x"}, "main", "document"),
                 (403, {"cf-mitigated": "challenge", "server": "cloudflare"}, "main", "document"),
                 (200, {"server": "cloudflare", "x-final": "1"}, "main", "document"),
                 (200, {"x-frame": "1"}, "child", "document"),
                 (200, {"x-asset": "1"}, "main", "script")]
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, seen = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=(({"name": "session", "value": "v", "domain": ".site.invalid"},),),
            events=chain)
        self.assertTrue(callable(seen["kwargs"].get("page_setup")))
        self.assertEqual(result["headers"], {"server": "cloudflare", "x-final": "1"})

    def test_scrapling_primary_path_status_mismatch_falls_back(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        mismatch = [(403, {"cf-mitigated": "challenge"}, "main", "document")]
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=({"name": "session", "value": "v", "domain": ".site.invalid"},),
            events=mismatch)
        self.assertEqual(result["headers"], stale)

    def test_scrapling_status_mismatch_with_clearance_uses_fallback(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        mismatch = [(403, {"cf-mitigated": "challenge"}, "main", "document")]
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=({"name": "cf_clearance", "value": "v", "domain": ".site.invalid"},),
            events=mismatch)
        self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_removes_response_listener_after_fetch(self):
        final = [(200, {"server": "cloudflare"}, "main", "document")]
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, seen = self._run_scrapling(
            status=200, first_headers={"server": "cloudflare"}, html=gitlab,
            cookies=(), events=final)
        self.assertEqual(result["headers"], {"server": "cloudflare"})
        self.assertEqual(seen["handlers"], [])

    def test_scrapling_fallback_drops_header_for_subdomain_host(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=({"name": "cf_clearance", "value": "v", "domain": ".site.invalid"},),
            events=[], final_url="https://www.site.invalid/")
        self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_fallback_skips_non_dict_cookie(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=("cf_clearance=v",
                     {"name": "cf_clearance", "value": "v", "domain": ".site.invalid"}),
            events=[])
        self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_primary_path_omits_set_cookie(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        final = [(200, {"server": "cloudflare"}, "main", "document")]
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab, cookies=(),
            events=final)
        self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_fallback_drops_header_with_clearance(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".site.invalid"},)
        for name in ("cf_passed_gitlab_signin_200.html",
                     "cf_passed_scrapingcourse_200.html",
                     "cf_jsd_turnstile_widget_200.html"):
            html = (ROOT / "tests" / "fixtures" / name).read_text()
            result, _ = self._run_scrapling(
                status=200, first_headers=stale, html=html,
                cookies=clearance, events=(), calls_setup=False)
            with self.subTest(name=name):
                self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_fallback_keeps_header_without_clearance(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        other = ({"name": "session", "value": "v", "domain": ".site.invalid"},)
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=other, events=(), calls_setup=False)
        self.assertEqual(result["headers"], stale)

    def test_scrapling_fallback_keeps_header_with_foreign_clearance(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        foreign = ({"name": "cf_clearance", "value": "v", "domain": ".other.invalid"},)
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=foreign, events=(), calls_setup=False)
        self.assertEqual(result["headers"], stale)

    def test_scrapling_fallback_keeps_header_with_bare_suffix_clearance(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        suffix = ({"name": "cf_clearance", "value": "v", "domain": "ite.invalid"},)
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=suffix, events=(), calls_setup=False)
        self.assertEqual(result["headers"], stale)

    def test_scrapling_fallback_drops_header_with_host_only_clearance(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        host_only = ({"name": "cf_clearance", "value": "v", "domain": "site.invalid"},)
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=host_only, events=(), calls_setup=False)
        self.assertEqual(result["headers"], {"server": "cloudflare"})

    def test_scrapling_fallback_keeps_header_when_cookies_missing(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        result, _ = self._run_scrapling(
            status=200, first_headers=stale, html=gitlab,
            cookies=None, events=(), calls_setup=False)
        self.assertEqual(result["headers"], stale)

    def test_scrapling_fallback_keeps_header_on_interstitial_body(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".site.invalid"},)
        for name in ("cf_interstitial_200body_403.html", "cf_managed_interstitial_403.html"):
            html = (ROOT / "tests" / "fixtures" / name).read_text()
            result, _ = self._run_scrapling(
                status=200, first_headers=stale, html=html,
                cookies=clearance, events=(), calls_setup=False)
            with self.subTest(name=name):
                self.assertEqual(result["headers"], stale)

    def test_scrapling_fallback_keeps_header_outside_2xx(self):
        stale = {"cf-mitigated": "challenge", "server": "cloudflare"}
        clearance = ({"name": "cf_clearance", "value": "v", "domain": ".site.invalid"},)
        gitlab = (ROOT / "tests/fixtures/cf_passed_gitlab_signin_200.html").read_text()
        for code in (403, 302, 500):
            result, _ = self._run_scrapling(
                status=code, first_headers=stale, html=gitlab,
                cookies=clearance, events=(), calls_setup=False)
            with self.subTest(code=code):
                self.assertEqual(result["headers"], stale)


class M24PatchrightBodyTests(unittest.TestCase):
    """M24: patchright body skips the Turnstile widget iframe."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_patchright_body_skips_turnstile_iframe(self):
        class MainFrame:
            url = "https://site.invalid/"
            def content(self):
                return "<p>MAIN</p>"

        class WidgetFrame:
            url = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/if/x"
            def content(self):
                return "<p>WIDGET cf_chl_opt</p>"

        class OtherFrame:
            url = "https://ads.invalid/frame"
            def content(self):
                return "<p>OTHER</p>"

        main = MainFrame()
        page = types.SimpleNamespace(
            main_frame=main,
            frames=[main, WidgetFrame(), OtherFrame()],
            wait_for_timeout=lambda ms: None)
        text = self.probe._playwright_body(page, "")
        self.assertIn("MAIN", text)
        self.assertIn("OTHER", text)
        self.assertNotIn("WIDGET", text)

    def test_patchright_body_reads_main_frame_on_challenge_host(self):
        class CfMain:
            url = "https://challenges.cloudflare.com/"
            def content(self):
                return "<p>CFMAIN</p>"

        cf = CfMain()
        page = types.SimpleNamespace(
            main_frame=cf, frames=[cf], wait_for_timeout=lambda ms: None)
        text = self.probe._playwright_body(page, "")
        self.assertIn("CFMAIN", text)


class ProxyWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_redact_covers_any_proxy_scheme(self):
        """socks5 у провайдеров прокси — обычное дело; curl печатает его так же."""
        leaked = "curl: (7) Unsupported proxy scheme for 'socks5://user:pass@h:1080/'"
        cleaned = self.probe.redact(leaked)
        self.assertNotIn("pass", cleaned)
        self.assertIn("socks5://***@h:1080", cleaned)

    def test_redact_proxy_password_in_raw_and_decoded_form(self):
        url = "http://user1:s3cr%40t@proxy.invalid:8080"
        with patch.dict(os.environ, {"ABG_PROXY": url}):
            self.assertEqual(self.probe.redact(f"raw=s3cr%40t decoded='s3cr@t' url={url}"),
                             "raw=*** decoded='***' url=http://***@proxy.invalid:8080")
        for bad_or_empty in ("http://[::1", "http://user1:@proxy.invalid"):
            with self.subTest(proxy=bad_or_empty), patch.dict(
                    os.environ, {"ABG_PROXY": bad_or_empty}):
                self.assertEqual(self.probe.redact(f"{url} refused"),
                                 "http://***@proxy.invalid:8080 refused")

    def test_redact_masks_password_before_stripping_userinfo(self):
        for configured in ("p@ss%40w", "p%40ss%40w", "p@ss@w"):
            proxy = f"http://user1:{configured}@proxy.invalid:8080"
            for shown in (configured, "p@ss@w"):
                with self.subTest(configured=configured, shown=shown), patch.dict(
                        os.environ, {"ABG_PROXY": proxy}):
                    logged = f"launch failed via http://user1:{shown}@proxy.invalid:8080"
                    self.assertEqual(self.probe.redact(logged),
                                     "launch failed via http://***@proxy.invalid:8080")

    def test_redact_password_that_decodes_to_url_syntax(self):
        proxy = "http://user1:%2F@proxy.invalid:8080"
        with patch.dict(os.environ, {"ABG_PROXY": proxy}):
            logged = f"err via {proxy} at /path"
            self.assertEqual(self.probe.redact(logged),
                             "err via http://***@proxy.invalid:8080 at /path")

    def test_proxied_chromium_disables_non_proxied_webrtc_udp(self):
        flag = "--webrtc-ip-handling-policy=disable_non_proxied_udp"
        for proxy in ("", "http://proxy.invalid:8080"):
            runtime = Mock()
            sync_playwright = Mock()
            sync_playwright.return_value.start.return_value = runtime
            session = MagicMock()
            modules = {
                "patchright.sync_api": types.SimpleNamespace(sync_playwright=sync_playwright),
                "scrapling.fetchers": types.SimpleNamespace(StealthySession=session),
            }
            with self.subTest(proxy=proxy), patch.dict(sys.modules, modules), patch.dict(
                    os.environ, {"ABG_PROXY": proxy}):
                self.probe.PatchrightAdapter().start()
                self.probe.ScraplingAdapter().start()
                patchright_flags = runtime.chromium.launch.call_args.kwargs.get("args", [])
                self.assertEqual(flag in patchright_flags, bool(proxy))
                self.assertIs(session.call_args.kwargs.get("block_webrtc", False), bool(proxy))

    def test_relay_answers_any_auth_challenge_with_cancel_auth(self):
        """Креды прокси знает только релей: браузер получает адрес релея, а CDP
        на любой source отвечает CancelAuth — отдавать браузеру нечего."""
        proxy = "http://user1:s3cr%40t@127.0.0.1:9"
        expected = [
            call("Fetch.enable", {"handleAuthRequests": True, "patterns": [{"urlPattern": "*"}]}),
            call("Fetch.continueRequest", {"requestId": "request"}),
            call("Fetch.continueWithAuth", {"requestId": "407",
                                            "authChallengeResponse": {"response": "CancelAuth"}}),
            call("Fetch.continueWithAuth", {"requestId": "401",
                                            "authChallengeResponse": {"response": "CancelAuth"}}),
        ]
        events = (("Fetch.requestPaused", {"requestId": "request"}),
                  ("Fetch.authRequired", {"requestId": "407", "authChallenge": {"source": "Proxy"}}),
                  ("Fetch.authRequired", {"requestId": "401",
                                          "authChallenge": {"source": "Server"}}))

        def replay(cdp):
            # События уходят во ВСЕ подписки сессии: второй подписчик не должен
            # отвечать на вызов авторизации ничем, кроме CancelAuth.
            for name, event in events:
                for entry in cdp.on.call_args_list:
                    if entry.args[0] == name:
                        entry.args[1](event)

        for adapter_name in ("patchright", "scrapling"):
            runtime = Mock()
            context = Mock()
            page = Mock(context=context)
            runtime.chromium.launch.return_value.new_page.return_value = page
            sync_playwright = Mock()
            sync_playwright.return_value.start.return_value = runtime
            session = MagicMock()

            def fetch(url, *, page_setup=None, **kwargs):
                if page_setup is not None:
                    page_setup(page)
                return types.SimpleNamespace(status=200, url=url, body=b"ok")

            session.return_value.fetch.side_effect = fetch
            created = []

            def new_cdp_session(target):
                created.append((target, Mock()))
                return created[-1][1]

            context.new_cdp_session.side_effect = new_cdp_session
            modules = {
                "patchright.sync_api": types.SimpleNamespace(sync_playwright=sync_playwright),
                "scrapling.fetchers": types.SimpleNamespace(StealthySession=session),
            }
            with self.subTest(adapter=adapter_name), patch.dict(sys.modules, modules), patch.dict(
                    os.environ, {"ABG_PROXY": proxy}):
                adapter = self.probe.make_adapter(adapter_name)
                adapter.start()
                try:
                    if adapter_name == "scrapling":
                        for _ in range(2):
                            adapter.navigate("http://target.invalid/")
                    launch = runtime.chromium.launch if adapter_name == "patchright" else session
                    settings = launch.call_args.kwargs["proxy"]
                    self.assertEqual(list(settings), ["server"])
                    self.assertRegex(settings["server"], r"^http://127\.0\.0\.1:\d+$")
                    # Одна CDP-сессия на страницу: повторный page_setup её не множит.
                    self.assertEqual([target for target, _ in created], [page])
                    cdp = created[0][1]
                    replay(cdp)
                    self.assertEqual(cdp.send.call_args_list, expected)
                    for needle in ("ProvideCredentials", "s3cr@t", "s3cr%40t", "user1"):
                        self.assertNotIn(needle, repr(cdp.mock_calls))
                    if adapter_name == "patchright":
                        hooks = [entry.args[1] for entry in context.on.call_args_list
                                 if entry.args[:1] == ("page",)]
                        self.assertEqual(len(hooks), 1)
                        popup = Mock(context=context)
                        hooks[0](popup)
                        # Новая страница (popup) получает свой обработчик.
                        self.assertEqual([target for target, _ in created], [page, popup])
                        replay(created[1][1])
                        self.assertEqual(created[1][1].send.call_args_list, expected)
                        self.assertNotIn("ProvideCredentials", repr(created[1][1].mock_calls))
                finally:
                    adapter.close()

    def test_playwright_proxy_maps_socks5h_to_socks5(self):
        for scheme in ("socks5h", "SOCKS5H", "socks5"):
            with self.subTest(scheme=scheme):
                self.assertEqual(self.probe.playwright_proxy(f"{scheme}://proxy.invalid:1080"),
                                 {"server": "socks5://proxy.invalid:1080"})

    def test_playwright_proxy_keeps_ipv6_brackets(self):
        """Без скобок host стал бы fd00, то есть прокси молча оказался бы другим."""
        settings = self.probe.playwright_proxy("http://user:pass@[fd00::1]:8080")
        self.assertEqual(settings["server"], "http://[fd00::1]:8080")

    def test_both_playwright_packages_get_proxy_server(self):
        proxy = "http://user:pass@proxy.invalid:8080"
        expected = self.probe.playwright_proxy(proxy)
        self.assertEqual(expected["password"], "pass")
        self.assertNotIn("pass@", expected["server"])

        class Browser:
            def close(self):
                pass

            def new_page(self):
                return Mock(context=Mock(pages=[]))

        class Runtime:
            def __init__(self, bucket):
                self.bucket = bucket

            @property
            def chromium(self):
                parent = self

                class Chromium:
                    def launch(self, **kwargs):
                        parent.bucket["proxy"] = kwargs.get("proxy")
                        return Browser()

                return Chromium()

            def start(self):
                return self

            def stop(self):
                pass

        launched = {"playwright": {}, "patchright": {}}

        def sync_for(name):
            def sync_playwright():
                class Api:
                    def start(self):
                        return Runtime(launched[name])
                return Api()
            return sync_playwright

        playwright_mod = types.ModuleType("playwright")
        playwright_sync = types.ModuleType("playwright.sync_api")
        playwright_sync.sync_playwright = sync_for("playwright")
        playwright_mod.sync_api = playwright_sync
        patchright_mod = types.ModuleType("patchright")
        patchright_sync = types.ModuleType("patchright.sync_api")
        patchright_sync.sync_playwright = sync_for("patchright")
        patchright_mod.sync_api = patchright_sync
        adapters = {}
        with patch.dict(os.environ, {"ABG_PROXY": proxy}), patch.dict(sys.modules, {
            "playwright": playwright_mod,
            "playwright.sync_api": playwright_sync,
            "patchright": patchright_mod,
            "patchright.sync_api": patchright_sync,
        }):
            adapters["playwright"] = self.probe.PlaywrightAdapter()
            adapters["playwright"].start()
            adapters["patchright"] = self.probe.PatchrightAdapter()
            adapters["patchright"].start()
        try:
            # Пакет playwright (только бенч) получает креды как прежде: нативно.
            self.assertEqual(launched["playwright"]["proxy"], expected)
            self.assertIsNone(adapters["playwright"]._relay)
            # patchright получает один адрес релея: ни хоста прокси, ни кредов.
            relayed = launched["patchright"]["proxy"]
            self.assertEqual(list(relayed), ["server"])
            self.assertRegex(relayed["server"], r"^http://127\.0\.0\.1:\d+$")
            self.assertIsNotNone(adapters["patchright"]._relay)
            self.assertNotIn("pass", json.dumps(relayed))
        finally:
            for adapter in adapters.values():
                adapter.close()

    def test_result_without_url_key(self):
        with tempfile.TemporaryDirectory() as box:
            path = Path(box) / "proxies.toml"
            path.write_text("[profile.gold]\nnote = \"no url\"\n", encoding="utf-8")
            os.chmod(path, 0o600)
            loaded = True
            try:
                profiles = load_profiles(path)
            except KeyError:
                loaded = False
            self.assertTrue(loaded)
            self.assertEqual(profiles.get("gold"), "")

    def test_playwright_proxy_splits_userinfo(self):
        got = self.probe.playwright_proxy("http://user:p%40ss@proxy.invalid:8080")
        self.assertEqual(got, {
            "server": "http://proxy.invalid:8080",
            "username": "user",
            "password": "p@ss",
        })
        self.assertEqual(
            self.probe.playwright_proxy("http://proxy.invalid:8080"),
            {"server": "http://proxy.invalid:8080"},
        )

    def test_redact_strips_userinfo_and_leaves_plain_text(self):
        text = self.probe.redact(
            "curl: (5) Unsupported proxy syntax in 'http://user:pass@proxy.invalid:8080/'"
        )
        self.assertNotIn("pass", text)
        self.assertIn("proxy.invalid:8080", text)
        self.assertEqual(
            self.probe.redact("curl: (7) connection refused"),
            "curl: (7) connection refused",
        )


class DockerDescriptorTests(unittest.TestCase):
    def dockerfile(self, provider):
        return (PROBE_PATH.parent / f"Dockerfile.{provider}").read_text()

    def test_provider_base_images_are_pinned_by_digest(self):
        for path in sorted(PROBE_PATH.parent.glob("Dockerfile.*")):
            with self.subTest(dockerfile=path.name):
                from_lines = [line for line in path.read_text().splitlines()
                              if line.startswith("FROM ")]
                self.assertTrue(from_lines)
                for line in from_lines:
                    self.assertIn("@sha256:", line)

    def test_all_seven_images_select_their_adapter_and_copy_common_probe(self):
        providers = (
            "curl", "curl_cffi", "primp", "playwright", "patchright",
            "camoufox", "pydoll", "scrapling",
        )
        for provider in providers:
            with self.subTest(provider=provider):
                text = self.dockerfile(provider)
                self.assertIn(f"ENV ABG_PROVIDER={provider}", text)
                self.assertIn("COPY probe.py /opt/abg/probe.py", text)

    def test_xvfb_images_have_tini_xauth_socket_and_exact_entrypoint_prefix(self):
        for provider in ("patchright", "camoufox", "scrapling"):
            with self.subTest(provider=provider):
                text = self.dockerfile(provider)
                self.assertIn("xvfb xauth tini", text)
                self.assertIn("mkdir -p /tmp/.X11-unix", text)
                self.assertIn("chmod 1777 /tmp/.X11-unix", text)
                self.assertIn(
                    'ENTRYPOINT ["/usr/bin/tini","-g","--","xvfb-run","-a"', text
                )

    def test_playwright_browser_store_is_shared_with_non_root_user(self):
        text = self.dockerfile("playwright")
        self.assertIn("ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright", text)
        self.assertIn("chmod -R a+rX /ms-playwright", text)

    def test_patchright_and_playwright_versions_are_pinned(self):
        for provider, pin in (("patchright", "patchright==1.64.4"),
                              ("playwright", "playwright==1.65.2")):
            with self.subTest(provider=provider):
                self.assertIn(f'"{pin}"', self.dockerfile(provider))

    def test_pydoll_installs_and_selects_system_chromium(self):
        text = self.dockerfile("pydoll")
        self.assertIn("chromium ca-certificates", text)
        self.assertNotIn("google-chrome", text)

    def test_browser_images_provide_writable_runtime_home(self):
        for provider in ("playwright", "patchright", "camoufox", "pydoll", "scrapling"):
            with self.subTest(provider=provider):
                text = self.dockerfile(provider)
                self.assertIn("HOME=/opt/home", text)
                self.assertIn("chmod 0777 /opt/home", text)

    def test_camoufox_uses_shared_browser_cache_and_installs_browser_deps(self):
        text = self.dockerfile("camoufox")
        self.assertNotIn("XDG_CACHE_HOME", text)
        self.assertNotIn("CAMOUFOX_CACHE_DIR", text)
        self.assertIn("camoufox[geoip]==0.5.6", text)
        self.assertIn("chmod -R a+rwX /opt/home", text)

    def test_scrapling_pins_fetchers_extra_and_installs_chrome(self):
        text = self.dockerfile("scrapling")
        self.assertIn("scrapling[fetchers]==0.5.2", text)
        self.assertIn("patchright install --with-deps chrome", text)
        self.assertIn("ENV ABG_PROVIDER=scrapling", text)
        self.assertIn("chmod a+rX /opt/abg/probe.py", text)


class JsChallengeReloadTests(unittest.TestCase):
    """Playwright adapters wait for a JS challenge to reload the page."""

    LOADER = '<html><head><script src="/__qrator/l.js"></script></head><body></body></html>'
    ARTICLE = '<html><body><article>real text</article></body></html>'

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def make_page(self, first_status=401, first_body=None, reload_after=None,
                  reload_status=200, redirect_first=True, main_reload=True,
                  ready_after=0, body_lag=0, reload_during_read=False,
                  endless_reload=False, partial=False, parsed_state="complete"):
        test = self

        class Request:
            def __init__(self, kind):
                self.resource_type = kind

        class Response:
            def __init__(self, status, frame, kind="document"):
                self.status = status
                self.frame = frame
                self.request = Request(kind)
                self.headers = {"x-status": str(status)}

        class Frame:
            def content(self):
                page.content_calls += 1
                if (reload_during_read and not page.reloaded) or endless_reload:
                    page.reload()
                    page.reads += 1
                return page.body

        class Page:
            def __init__(self):
                self.main_frame = Frame()
                self.frames = [self.main_frame]
                self.listeners = []
                self.body = test.LOADER if first_body is None else first_body
                self.url = "https://a.test/news/1"
                self.waited = 0
                self.reloaded_at = None
                self.reloaded = False
                self.reads = 0
                self.content_calls = 0

            def on(self, event, handler):
                self.listeners.append((event, handler))

            def remove_listener(self, event, handler):
                self.listeners.remove((event, handler))

            def emit(self, response):
                for event, handler in list(self.listeners):
                    if event == "response":
                        handler(response)

            def goto(self, url, **kwargs):
                first = Response(first_status, self.main_frame)
                self.emit(first)
                return first

            def wait_for_timeout(self, milliseconds):
                self.waited += milliseconds
                if reload_after is None:
                    return
                if self.waited == reload_after:
                    # Subresource, foreign-frame and redirect responses never count.
                    self.emit(Response(200, self.main_frame, kind="script"))
                    self.emit(Response(200, Frame()))
                    if redirect_first:
                        self.emit(Response(301, self.main_frame))
                elif self.waited == reload_after + 100 and main_reload:
                    self.reload()

            def reload(self):
                self.reloaded = True
                self.reloaded_at = self.waited
                self.emit(Response(reload_status, self.main_frame))
                self.url = "https://a.test/education/1"
                if not body_lag:
                    self.body = test.ARTICLE
                elif partial:
                    self.body = "<html><body><nav>menu</nav>"

            def evaluate(self, script):
                assert script == "document.readyState"
                if self.reloaded and self.waited - self.reloaded_at >= body_lag:
                    self.body = test.ARTICLE
                return (parsed_state if self.reloaded
                        and self.waited - self.reloaded_at >= ready_after else "loading")

            def title(self):
                return ""

        page = Page()
        return page

    def navigate(self, page):
        adapter = self.probe.PatchrightAdapter()
        adapter.page = page
        return adapter.navigate("https://a.test/news/1")

    def test_reload_after_challenge_returns_the_real_page(self):
        page = self.make_page(reload_after=300)
        result = self.navigate(page)
        self.assertEqual(page.waited, 400)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["headers"], {"x-status": "200"})
        self.assertIn("real text", result["body"])
        self.assertEqual(result["final_url"], "https://a.test/education/1")
        self.assertEqual(page.listeners, [])

    def test_no_reload_keeps_the_challenge_within_the_wait_limit(self):
        page = self.make_page()
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 400), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], result["err"]), (401, "javascript_required"))
        self.assertIn("__qrator", result["body"])
        self.assertEqual(page.waited, 400)
        self.assertEqual(page.listeners, [])

    def test_reload_during_dom_read_reports_the_new_status(self):
        page = self.make_page(reload_during_read=True)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 0))
        self.assertEqual(result["headers"], {"x-status": "200"})
        self.assertIn("real text", result["body"])

    def test_endless_reload_never_pairs_status_with_an_unconfirmed_dom(self):
        page = self.make_page(endless_reload=True)
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 300), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], result["body"], page.waited), (200, "", 300))
        self.assertEqual(result["err"], "javascript_required")

    def test_dom_read_is_retried_a_bounded_number_of_times(self):
        page = self.make_page(endless_reload=True)
        documents = []
        response = object()
        page.on("response", documents.append)
        latest, body = self.probe._document_and_body(page, documents, response, "")
        self.assertEqual(page.reads, self.probe.DOM_READ_ATTEMPTS)
        self.assertEqual((latest.status, body), (200, ""))

    def test_new_document_still_loading_is_awaited_even_without_loader(self):
        page = self.make_page(reload_during_read=True, partial=True, body_lag=200,
                              ready_after=200)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 200))
        self.assertIn("real text", result["body"])

    def test_unsettled_new_document_reports_the_challenge(self):
        page = self.make_page(reload_during_read=True, partial=True, body_lag=10_000,
                              ready_after=10_000)
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 300), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 300))
        self.assertEqual(result["err"], "javascript_required")

    def test_unsettled_second_challenge_is_not_a_plain_401(self):
        page = self.make_page(reload_during_read=True, reload_status=401, body_lag=10_000,
                              ready_after=10_000)
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 300), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], result["err"]), (401, "javascript_required"))

    def test_challenge_without_any_response_keeps_none_status(self):
        page = self.make_page()
        page.goto = lambda url, **kwargs: None
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 200), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertIsNone(result["status"])
        self.assertEqual(result["err"], "javascript_required")
        self.assertIn("__qrator", result["body"])

    def test_document_arriving_during_wait_check_is_rechecked(self):
        page = self.make_page(reload_after=100)
        original = page.evaluate
        calls = []

        def evaluate(script):
            if page.reloaded:
                calls.append(page.waited)
                if len(calls) == 1:
                    page.reload()  # A newer document lands mid-check.
            return original(script)

        page.evaluate = evaluate
        result = self.navigate(page)
        self.assertEqual(result["status"], 200)
        # The mixed check is discarded; the next poll accepts the new document.
        self.assertEqual(calls, [200, 300])

    def test_parsed_dom_is_accepted_after_the_grace_period(self):
        page = self.make_page(reload_after=100, parsed_state="interactive")
        with patch.object(self.probe, "INTERACTIVE_GRACE_MS", 450), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        # Parsed from 200 on; the first poll 450+ ms later on that document wins.
        self.assertEqual((result["status"], page.waited), (200, 700))
        self.assertNotIn("err", result)

    def test_grace_period_restarts_for_a_newer_document(self):
        page = self.make_page(reload_after=100, parsed_state="interactive")
        original = page.wait_for_timeout

        def wait(milliseconds):
            original(milliseconds)
            if page.waited == 500:
                page.reload()  # Another document replaces the parsed one.

        page.wait_for_timeout = wait
        with patch.object(self.probe, "INTERACTIVE_GRACE_MS", 450), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 1000))

    def test_complete_dom_needs_no_grace_period(self):
        page = self.make_page(reload_after=100)
        with patch.object(self.probe, "INTERACTIVE_GRACE_MS", 10_000), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 200))

    def test_unknown_ready_state_is_not_accepted(self):
        page = self.make_page(reload_after=100, parsed_state="uninitialized")
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 400), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual(result["err"], "javascript_required")

    def test_wait_continues_until_new_document_is_complete(self):
        page = self.make_page(reload_after=100, ready_after=300)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 500))

    def test_wait_continues_while_dom_still_shows_the_challenge(self):
        page = self.make_page(reload_after=100, body_lag=200)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 400))
        self.assertIn("real text", result["body"])

    def test_second_challenge_document_does_not_end_the_wait(self):
        page = self.make_page(reload_after=100, reload_status=401, body_lag=10_000)
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 600), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (401, 600))
        self.assertEqual(result["err"], "javascript_required")

    def test_only_foreign_documents_do_not_end_the_wait(self):
        page = self.make_page(reload_after=100, main_reload=False)
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 500), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            result = self.navigate(page)
        self.assertEqual((result["status"], result["err"]), (401, "javascript_required"))
        self.assertEqual(page.waited, 500)

    def test_ordinary_page_is_not_held(self):
        page = self.make_page(first_status=200, first_body=self.ARTICLE)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited, page.content_calls), (200, 0, 1))
        self.assertNotIn("err", result)
        page = self.make_page(first_status=401, first_body="<p>nope</p>")
        self.assertEqual((self.navigate(page)["status"], page.waited), (401, 0))

    def test_expired_deadline_skips_the_wait(self):
        page = self.make_page(reload_after=100)
        def bound(default):
            if default == self.probe.JS_CHALLENGE_WAIT_MS:
                raise TimeoutError("budget exceeded")
            return default

        with patch.object(self.probe, "_bound_timeout_ms", side_effect=bound):
            result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (401, 0))
        self.assertEqual(result["err"], "javascript_required")

    def test_listener_is_removed_when_goto_raises(self):
        page = self.make_page()
        page.goto = lambda url, **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.navigate(page)
        self.assertEqual(page.listeners, [])


class TurnstileClickTests(unittest.TestCase):
    """M25: patchright clicks the Turnstile checkbox on CF interstitial."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()
        cls.INTERSTITIAL = (ROOT / "tests" / "fixtures" / "cf_managed_interstitial_403.html").read_text(encoding="utf-8")
        cls.AKAMAI = (ROOT / "tests" / "fixtures" / "akamai_access_denied_403.html").read_text(encoding="utf-8")
        cls.REAL = "<html><head><title>Real page</title></head><body>REAL-CONTENT</body></html>"
        cls.CF_HEADERS = {"cf-mitigated": "challenge", "server": "cloudflare"}
        cls.FINAL_HEADERS = {"server": "cloudflare", "x-final": "1"}
        cls.BOXES = {1: {"x": 10, "y": 10, "width": 30, "height": 10},
                     2: {"x": 100, "y": 200, "width": 300, "height": 65},
                     3: {"x": 0, "y": 0, "width": 1280, "height": 720},
                     4: {"x": 0, "y": 0, "width": 1280, "height": 720}}

    class Response:
        def __init__(self, status, headers, frame):
            self.status = status
            self.headers = dict(headers)
            self.frame = frame
            self.request = types.SimpleNamespace(resource_type="document",
                                                 is_navigation_request=lambda: True)

        def all_headers(self):
            return dict(self.headers)

    class Locator:
        def __init__(self, page, selector):
            self.page = page
            self.selector = selector

        @property
        def first(self):
            return self

        def _depth(self):
            if "cf-turnstile-response" in self.selector and "ancestor" in self.selector:
                digits = [c for c in self.selector.rsplit("ancestor", 1)[1] if c.isdigit()]
                return int("".join(digits)) if digits else 1
            return None

        def count(self):
            if not self.page.up:
                return 0
            if "cf-turnstile-response" in self.selector:
                depth = self._depth()
                return 1 if depth is None or self.page.boxes.get(depth) else 0
            if "challenge-platform" in self.selector or "challenge" in self.selector:
                return 1
            return 0

        def bounding_box(self, timeout=None):
            self.page.pw_calls.append(("bounding_box", timeout, self.page._now()))
            depth = self._depth()
            return dict(self.page.boxes[depth]) if depth in self.page.boxes else None

        def input_value(self, timeout=None):
            self.page.pw_calls.append(("input_value", timeout, self.page._now()))
            return self.page.token

        def wait_for(self, *args, **kwargs):
            return None

    class Mouse:
        def __init__(self, page):
            self.page = page
            self.at = None

        def move(self, x, y, **kwargs):
            self.at = (x, y)

        def down(self, **kwargs):
            self.page.downs.append((round(self.page._now() - self.page.t0, 2), self.at))

        def up(self, **kwargs):
            self.page.on_click()

    class Frame:
        def __init__(self, page):
            self.page = page
            self.url = "https://site.invalid/"

        def content(self):
            return self.page.INTERSTITIAL if self.page.up else self.page.REAL

    class Page:
        def __init__(self, test, *, pass_on_click_after_s=1.0, passes_by_itself_after_s=None,
                     sets_clearance=True, token="", boxes=None, body=None, status=403, headers=None,
                     clock=None):
            self.test = test
            # clock: a VirtualClock; wait_for_timeout then advances it instead of sleeping.
            self.clock = clock
            self.waits = []  # (virtual time, ms) for every wait_for_timeout
            self.pw_calls = []  # (method, timeout=, virtual time)
            self.gone_reads = []  # virtual times of title() reads with the interstitial gone
            self.INTERSTITIAL = test.INTERSTITIAL
            self.REAL = test.REAL
            self.pass_on_click_after_s = pass_on_click_after_s
            self.passes_by_itself_after_s = passes_by_itself_after_s
            self.sets_clearance = sets_clearance
            self.token = token
            self.boxes = test.BOXES if boxes is None else boxes
            self.first_body = body
            self.first_status = status
            self.first_headers = test.CF_HEADERS if headers is None else headers
            self.handlers = []
            self.downs = []
            self.evaluates_while_up = 0
            self.cookies_list = [{"name": "__cf_bm", "value": "b", "domain": ".site.invalid", "path": "/"}]
            self.mouse = self.test.Mouse(self)
            self.main_frame = self.test.Frame(self)
            self.frames = [self.main_frame]
            self.url = "https://site.invalid/"
            self.up = True
            self.t0 = self._now()
            self.cookie_reads = []
            def cookies(*a, **k):
                self.cookie_reads.append(self._now())
                return list(self.cookies_list)
            self.context = types.SimpleNamespace(cookies=cookies)

        def _now(self):
            if self.clock is not None:
                return self.clock()
            import time as _time
            return _time.monotonic()

        def on(self, event, handler):
            self.handlers.append(handler)

        def remove_listener(self, event, handler):
            if handler in self.handlers:
                self.handlers.remove(handler)

        def _emit(self, response):
            for handler in list(self.handlers):
                handler(response)

        def goto(self, url, **kwargs):
            self.t0 = self._now()
            response = self.test.Response(self.first_status, self.first_headers, self.main_frame)
            self._emit(response)
            if self.first_body is not None:
                self.up = False
            return response

        def _pass(self):
            if not self.up:
                return
            self.up = False
            if self.sets_clearance:
                self.cookies_list.append({"name": "cf_clearance", "value": "c",
                                          "domain": ".site.invalid", "path": "/"})
            self._emit(self.test.Response(200, self.test.FINAL_HEADERS, self.main_frame))

        def _tick(self):
            if (self.up and self.passes_by_itself_after_s is not None
                    and self._now() - self.t0 >= self.passes_by_itself_after_s):
                self._pass()

        def on_click(self):
            if (self.pass_on_click_after_s is not None
                    and self._now() - self.t0 >= self.pass_on_click_after_s):
                self._pass()

        def title(self):
            self._tick()
            if not self.up:
                self.gone_reads.append(self._now())
            if self.first_body is not None:
                return "Access Denied"
            return "Just a moment..." if self.up else "Real page"

        def locator(self, selector):
            self._tick()
            return self.test.Locator(self, selector)

        def wait_for_timeout(self, ms):
            if self.clock is not None:
                self.waits.append((self.clock(), ms))
                self.clock.advance(ms / 1000)
            else:
                import time as _time
                _time.sleep(ms / 1000)
            self._tick()

        def evaluate(self, expression, *args):
            self._tick()
            if self.up:
                self.evaluates_while_up += 1
            if "userAgent" in expression:
                return "Mozilla/5.0 fixture"
            return "complete"

        def content(self):
            return self.main_frame.content()

    class VirtualClock:
        """Deterministic monotonic clock; time moves only when advanced."""

        def __init__(self, start=1000.0):
            self.now = start

        def __call__(self):
            return self.now

        def advance(self, seconds):
            self.now += seconds

    def click_on_virtual_clock(self, page, budget_ms=None):
        """Run _try_turnstile_click with probe's time.monotonic bound to page.clock.

        Only the probe module's own `time` name is replaced, so the real clock
        stays untouched for unittest. The budget deadline runs on the same
        virtual clock (None: no budget, cap is TURNSTILE_CLICK_CAP_MS).
        """
        clock = page.clock
        deadline = None if budget_ms is None else self.probe._Deadline(clock(), budget_ms, clock)
        fake_time = types.SimpleNamespace(monotonic=clock)
        with patch.object(self.probe, "time", fake_time), \
                patch.object(self.probe, "_DEADLINE", deadline):
            return self.probe._try_turnstile_click(page, [], "")

    def never_passing_virtual_page(self):
        clock = self.VirtualClock()
        # No widget box: every container lookup misses.
        page = self.Page(self, pass_on_click_after_s=None, boxes={}, clock=clock)
        start = clock()
        # Half of 19.25 s: a 9625 ms cap, not a multiple of the 250 ms poll.
        # All times stay exact binary fractions, so no float rounding.
        self.assertFalse(self.click_on_virtual_clock(page, budget_ms=19_250))
        return page, start, start + 9.625

    def test_last_poll_pause_is_capped_by_remaining_time(self):
        page, start, deadline = self.never_passing_virtual_page()
        last_at, last_ms = page.waits[-1]
        self.assertEqual(last_at, start + 9.5)
        self.assertEqual(last_ms, 125)
        self.assertEqual([ms for _, ms in page.waits[:-1]], [250] * (len(page.waits) - 1))
        # The loop ends on the cap, not one full poll past it.
        self.assertEqual(page.clock(), deadline)

    def test_playwright_timeout_is_capped_by_remaining_time(self):
        page, start, deadline = self.never_passing_virtual_page()
        reads = [(timeout, at) for method, timeout, at in page.pw_calls if method == "input_value"]
        self.assertEqual(reads[0], (1000, start))
        # The last token read, 125 ms before the cap, gets only those 125 ms.
        self.assertEqual(reads[-1], (125, start + 9.5))
        boxes = [(timeout, at) for method, timeout, at in page.pw_calls if method == "bounding_box"]
        self.assertEqual(boxes[-4:], [(125, start + 9.5)] * 4)

    def test_next_lookup_is_exactly_500_ms_after_a_miss(self):
        page, start, deadline = self.never_passing_virtual_page()
        lookups = [at - start for method, _, at in page.pw_calls if method == "input_value"]
        self.assertEqual(lookups, [0.5 * i for i in range(20)])

    def test_success_waits_250_ms_after_interstitial_first_seen_gone(self):
        clock = self.VirtualClock()
        page = self.Page(self, pass_on_click_after_s=0.0, clock=clock)
        self.assertTrue(self.click_on_virtual_clock(page))
        self.assertEqual(len(page.downs), 1)
        first_gone = page.gone_reads[0]
        # The confirming re-read and the cookie check come 250 ms later, not at once.
        self.assertEqual(round((page.gone_reads[-1] - first_gone) * 1000), 250)
        self.assertEqual(len(page.cookie_reads), 1)
        self.assertGreaterEqual(round((page.cookie_reads[0] - first_gone) * 1000), 250)
        self.assertEqual(round((clock() - first_gone) * 1000), 250)

    def navigate(self, page, *, adapter="patchright", budget_ms=30_000):
        base = self.probe.PatchrightAdapter if adapter == "patchright" else self.probe.PlaywrightAdapter

        class Fake(base):
            def start(self):
                self.version = "fixture"
                self.page = page

            def close(self):
                pass

        if page.first_body is not None:
            page.main_frame.content = lambda: page.first_body
        return self.probe.run_probe(adapter, "https://site.invalid/", mode="cold", content_only=True,
                                    budget_ms=budget_ms, adapter_factory=lambda _: Fake(),
                                    metrics=lambda: (0, 0))

    def test_pass_with_second_click_and_correct_point(self):
        page = self.Page(self, pass_on_click_after_s=1.0)
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["challenge"], "none")
        self.assertEqual(result["headers"], self.FINAL_HEADERS)
        self.assertIn("REAL-CONTENT", result["html"])
        self.assertEqual(len(page.downs), 2)
        click_point = (125, 232.5)
        self.assertEqual([at for _, at in page.downs], [click_point] * 2)

    def test_pause_between_clicks_is_about_4_seconds(self):
        page = self.Page(self, pass_on_click_after_s=1.0)
        self.navigate(page, budget_ms=30_000)
        self.assertEqual(len(page.downs), 2)
        gap = page.downs[1][0] - page.downs[0][0]
        self.assertGreaterEqual(gap, 3.5)
        self.assertLessEqual(gap, 5.0)

    def test_no_click_when_token_already_filled(self):
        page = self.Page(self, pass_on_click_after_s=None, passes_by_itself_after_s=1.0, token="already-filled")
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(page.downs, [])
        self.assertEqual(result["status"], 200)

    def test_gone_without_clearance_returns_403(self):
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        result = self.navigate(page, budget_ms=8_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))
        self.assertEqual(len(page.downs), 1)

    def test_never_passes_returns_403_and_hits_cap(self):
        page = self.Page(self, pass_on_click_after_s=None)
        import time as _time
        started = _time.monotonic()
        result = self.navigate(page, budget_ms=30_000)
        elapsed = _time.monotonic() - started
        self.assertEqual((result["status"], result["challenge"], result.get("err", "")),
                         (403, "suspected", ""))
        self.assertGreaterEqual(len(page.downs), 2)
        self.assertGreaterEqual(elapsed, 8.5)
        self.assertLessEqual(elapsed, 12.0)

    def test_container_too_narrow_no_click(self):
        box = {"x": 100, "y": 200, "width": 40, "height": 65}
        page = self.Page(self, pass_on_click_after_s=0.0, boxes={d: dict(box) for d in (1, 2, 3, 4)})
        self.navigate(page, budget_ms=3_000)
        self.assertEqual(page.downs, [])

    def test_container_too_low_no_click(self):
        box = {"x": 100, "y": 200, "width": 300, "height": 20}
        page = self.Page(self, pass_on_click_after_s=0.0, boxes={d: dict(box) for d in (1, 2, 3, 4)})
        self.navigate(page, budget_ms=3_000)
        self.assertEqual(page.downs, [])

    def test_container_too_tall_no_click(self):
        box = {"x": 100, "y": 200, "width": 300, "height": 120}
        page = self.Page(self, pass_on_click_after_s=0.0, boxes={d: dict(box) for d in (1, 2, 3, 4)})
        self.navigate(page, budget_ms=3_000)
        self.assertEqual(page.downs, [])

    def test_interstitial_body_without_cf_mitigated_no_click(self):
        page = self.Page(self, pass_on_click_after_s=0.0, headers={"server": "cloudflare"})
        import time as _time
        started = _time.monotonic()
        result = self.navigate(page, budget_ms=30_000)
        elapsed = _time.monotonic() - started
        self.assertEqual(page.downs, [])
        self.assertLess(elapsed, 2.0)

    def test_playwright_adapter_no_click(self):
        page = self.Page(self, pass_on_click_after_s=0.0)
        import time as _time
        started = _time.monotonic()
        result = self.navigate(page, budget_ms=30_000, adapter="playwright")
        elapsed = _time.monotonic() - started
        self.assertEqual(page.downs, [])
        self.assertLess(elapsed, 2.0)

    def test_akamai_403_no_click(self):
        page = self.Page(self, pass_on_click_after_s=0.0, body=self.AKAMAI, headers={"server": "AkamaiGHost"})
        import time as _time
        started = _time.monotonic()
        result = self.navigate(page, budget_ms=30_000)
        elapsed = _time.monotonic() - started
        self.assertEqual(page.downs, [])
        self.assertLess(elapsed, 2.0)
        self.assertEqual(result["challenge"], "ip_blocked")

    def test_no_evaluate_while_interstitial_up(self):
        page = self.Page(self, pass_on_click_after_s=1.0)
        self.navigate(page, budget_ms=30_000)
        self.assertEqual(page.evaluates_while_up, 0)

    def test_session_carries_cf_clearance_after_pass(self):
        import os
        old = os.environ.get("ABG_SESSION_EXPORT")
        os.environ["ABG_SESSION_EXPORT"] = "1"
        try:
            page = self.Page(self, pass_on_click_after_s=1.0)
            result = self.navigate(page, budget_ms=30_000)
            names = [c["name"] for c in (result.get("session") or {}).get("cookies", [])]
            self.assertIn("cf_clearance", names)
        finally:
            if old is None:
                os.environ.pop("ABG_SESSION_EXPORT", None)
            else:
                os.environ["ABG_SESSION_EXPORT"] = old

    def test_no_click_or_dom_queries_after_interstitial_gone(self):
        page = self.Page(self, pass_on_click_after_s=0.0)
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)
        clicks_after_gone = [d for d in page.downs if d[0] > 0.3]
        self.assertEqual(clicks_after_gone, [])

    def test_cycle_time_does_not_exceed_cap_by_more_than_0_3s(self):
        page = self.Page(self, pass_on_click_after_s=None)
        import time as _time
        started = _time.monotonic()
        self.navigate(page, budget_ms=30_000)
        elapsed = _time.monotonic() - started
        self.assertLessEqual(elapsed, 10.3)

    def test_failed_click_does_not_get_replaced_by_200_without_clearance(self):
        page = self.Page(self, pass_on_click_after_s=None, passes_by_itself_after_s=0.5, sets_clearance=False)
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))

    def test_clearance_cookie_wrong_domain_not_accepted(self):
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        page.cookies_list.append({"name": "cf_clearance", "value": "c",
                                  "domain": ".other.invalid", "path": "/"})
        result = self.navigate(page, budget_ms=3_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))

    def test_clearance_cookie_bare_suffix_not_accepted(self):
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        page.cookies_list.append({"name": "cf_clearance", "value": "c",
                                  "domain": "ite.invalid", "path": "/"})
        result = self.navigate(page, budget_ms=3_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))

    def test_clearance_cookie_subdomain_accepted(self):
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        page.cookies_list.append({"name": "cf_clearance", "value": "c",
                                  "domain": ".site.invalid", "path": "/"})
        page.url = "https://sub.site.invalid/"
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)

    def test_no_second_click_after_gone_without_clearance(self):
        # The page left the interstitial but no cookie arrived; the fake still
        # reports a widget box, as a real page with its own Turnstile would.
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))
        self.assertEqual(len(page.downs), 1)

    def test_successful_click_still_waits_for_document_to_settle(self):
        page = self.Page(self, pass_on_click_after_s=1.0)
        calls_after_pass = []
        original = page.evaluate
        def evaluate(expression, *args):
            if not page.up:
                calls_after_pass.append(expression)
            return original(expression, *args)
        page.evaluate = evaluate
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)
        self.assertTrue(any("readyState" in e for e in calls_after_pass), calls_after_pass)

    def test_host_only_clearance_cookie_not_accepted_on_subdomain(self):
        page = self.Page(self, pass_on_click_after_s=0.0, sets_clearance=False)
        page.cookies_list.append({"name": "cf_clearance", "value": "c",
                                  "domain": "site.invalid", "path": "/"})
        page.url = "https://sub.site.invalid/"
        result = self.navigate(page, budget_ms=3_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))

    def test_wait_for_timeout_exception_exits_cycle_immediately(self):
        page = self.Page(self, pass_on_click_after_s=None)
        call_count = [0]
        original_wait = page.wait_for_timeout
        def failing_wait(ms):
            call_count[0] += 1
            if call_count[0] > 1:
                raise RuntimeError("page closed")
            original_wait(ms)
        page.wait_for_timeout = failing_wait
        import time as _time
        started = _time.monotonic()
        result = self.navigate(page, budget_ms=30_000)
        elapsed = _time.monotonic() - started
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))
        self.assertLess(elapsed, 2.0)

    def test_half_budget_cap_with_small_budget(self):
        page = self.Page(self, pass_on_click_after_s=None)
        import time as _time
        started = _time.monotonic()
        self.navigate(page, budget_ms=4_000)
        elapsed = _time.monotonic() - started
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLessEqual(elapsed, 3.0)

    def test_click_with_only_just_a_moment_marker(self):
        # M21: тело с только body_just_a_moment (без body_cf_chl_opt) должно запускать клик
        page = self.Page(self, pass_on_click_after_s=0.0, headers={"cf-mitigated": "challenge"})
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)
        self.assertGreaterEqual(len(page.downs), 1)

    def test_container_at_depth_4_is_found(self):
        # M25: контейнер на глубине 4 должен быть найден
        box = {"x": 100, "y": 200, "width": 300, "height": 65}
        page = self.Page(self, pass_on_click_after_s=0.0, boxes={4: box})
        result = self.navigate(page, budget_ms=30_000)
        self.assertEqual(result["status"], 200)
        self.assertGreaterEqual(len(page.downs), 1)

    def test_cap_is_zero_when_deadline_already_passed(self):
        class Expired:
            end = 1.0
            def remaining_s(self):
                raise TimeoutError("budget exhausted")
        with patch.object(self.probe, "_DEADLINE", Expired()):
            self.assertEqual(self.probe._turnstile_cap_ms(), 0)

    def test_challenge_script_keeps_interstitial_even_with_real_title(self):
        class Loc:
            def __init__(self, selector):
                self.selector = selector
            def count(self):
                return 1 if "challenge-platform/h/" in self.selector else 0
        page = types.SimpleNamespace(title=lambda: "Real page", locator=Loc)
        self.assertFalse(self.probe._turnstile_gone(page))
        page.locator = lambda selector: types.SimpleNamespace(count=lambda: 0)
        self.assertTrue(self.probe._turnstile_gone(page))

    def test_failed_click_skips_reload_even_if_page_clears_later(self):
        # The interstitial clears by itself during the loop but no cf_clearance
        # arrives, so the loop gives up at its cap: the 403 must stand and the
        # reload wait must not pick up the cookie-less 200 instead.
        page = self.Page(self, pass_on_click_after_s=None, passes_by_itself_after_s=1.0,
                         sets_clearance=False)
        original_goto = page.goto
        def goto_with_interstitial_reload(url, **kwargs):
            response = original_goto(url, **kwargs)
            # The interstitial reloads itself once: the latest document is no
            # longer goto's own, which is what would open the reload wait.
            page._emit(self.Response(403, self.CF_HEADERS, page.main_frame))
            return response
        page.goto = goto_with_interstitial_reload
        result = self.navigate(page, budget_ms=4_000)
        self.assertEqual((result["status"], result["challenge"]), (403, "suspected"))



M32_FIXTURES = ROOT / "tests" / "fixtures"


def m32_reply(name):
    """Body of a measured WAF fixture and its measured status and headers."""
    meta = json.loads((M32_FIXTURES / "waf_vendor_headers.json").read_text(encoding="utf-8"))
    body = (M32_FIXTURES / name).read_text(encoding="utf-8")
    return meta[name]["status"], dict(meta[name]["headers"]), body


class M32VendorReloadTests(unittest.TestCase):
    """Patchright waits for the AWS WAF challenge reload, never on a DataDome 403."""

    ARTICLE = "<html><body><article>real text</article></body></html>"

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def make_page(self, name, reload_after=None):
        status, headers, body = m32_reply(name)
        article = self.ARTICLE

        class Request:
            resource_type = "document"

        class Response:
            def __init__(self, status, headers):
                self.status = status
                self.headers = headers
                self.frame = page.main_frame
                self.request = Request()

        class Frame:
            def content(self):
                return page.body

        class Page:
            def __init__(self):
                self.main_frame = Frame()
                self.frames = [self.main_frame]
                self.listeners = []
                self.body = body
                self.url = "https://waf.invalid/title/1"
                self.waited = 0
                self.reloaded = False

            def on(self, event, handler):
                self.listeners.append((event, handler))

            def remove_listener(self, event, handler):
                self.listeners.remove((event, handler))

            def emit(self, response):
                for event, handler in list(self.listeners):
                    if event == "response":
                        handler(response)

            def goto(self, url, **kwargs):
                first = Response(status, headers)
                self.emit(first)
                return first

            def wait_for_timeout(self, milliseconds):
                self.waited += milliseconds
                if reload_after is not None and self.waited == reload_after:
                    # AwsWafIntegration.getToken() resolves and reloads the page.
                    self.reloaded = True
                    self.emit(Response(200, {"content-type": "text/html"}))
                    self.body = article

            def evaluate(self, script):
                assert script == "document.readyState"
                return "complete" if self.reloaded else "loading"

            def title(self):
                return ""

        page = Page()
        return page

    def navigate(self, page):
        adapter = self.probe.PatchrightAdapter()
        adapter.page = page
        with patch.object(self.probe, "JS_CHALLENGE_WAIT_MS", 400), \
                patch.object(self.probe.time, "monotonic",
                             side_effect=lambda: page.waited / 1000):
            return adapter.navigate("https://waf.invalid/title/1")

    def test_aws_challenge_202_waits_for_the_reload(self):
        page = self.make_page("awswaf_challenge_202.html", reload_after=300)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (200, 300))
        self.assertIn("real text", result["body"])
        self.assertNotIn("gokuProps", result["body"])
        self.assertNotIn("err", result)
        self.assertEqual(page.listeners, [])

    def test_aws_challenge_202_without_reload_is_javascript_required(self):
        page = self.make_page("awswaf_challenge_202.html")
        result = self.navigate(page)
        self.assertEqual((result["status"], result["err"]), (202, "javascript_required"))
        self.assertEqual(page.waited, 400)
        self.assertIn("gokuProps", result["body"])
        self.assertEqual(page.listeners, [])

    def test_datadome_device_check_403_is_not_held(self):
        # Guard: a device check is not a JS reload, so there is no 15 s wait.
        page = self.make_page("datadome_device_check_403.html", reload_after=300)
        result = self.navigate(page)
        self.assertEqual((result["status"], page.waited), (403, 0))
        self.assertNotIn("err", result)
        self.assertIn("captcha-delivery.com", result["body"])


if __name__ == "__main__":
    unittest.main()
