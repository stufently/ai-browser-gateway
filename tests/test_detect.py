"""Challenge detection on the real fixture bodies, not invented markup."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROBE_PATH = ROOT / "bench" / "providers" / "docker" / "probe.py"
FIXTURES = ROOT / "tests" / "fixtures"


def load_probe():
    spec = importlib.util.spec_from_file_location("container_probe_detect", PROBE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class DetectChallengeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def detect(self, status, headers, body):
        return self.probe.detect_challenge(status, headers, body)

    def test_interstitial_fixture_is_suspected_with_named_rules(self):
        verdict, markers = self.detect(
            403, {}, fixture("cf_interstitial_200body_403.html")
        )
        self.assertGreaterEqual(len(markers), 3)
        self.assertEqual(verdict, "suspected")

    def test_js_shell_fixture_is_none_with_no_rules(self):
        verdict, markers = self.detect(200, {}, fixture("js_shell_200.html"))
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_real_page_fixture_is_none_with_no_rules(self):
        verdict, markers = self.detect(200, {}, fixture("real_page_head.html"))
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_qrator_loader_fixture_is_javascript_required(self):
        for status in (401, 200, None):
            with self.subTest(status=status):
                verdict, markers = self.detect(status, {}, fixture("qrator_loader_401.html"))
                self.assertEqual(verdict, "javascript_required")
                self.assertEqual(markers, ("body_qrator_loader",))

    def test_qrator_loader_outranks_status_but_not_cf_header(self):
        body = fixture("qrator_loader_401.html")
        self.assertEqual(self.detect(403, {}, body)[0], "javascript_required")
        self.assertEqual(self.detect(401, {"cf-mitigated": "challenge"}, body)[0], "suspected")

    def test_qrator_mention_outside_script_src_is_none(self):
        for body in ('<p>/__qrator/ldr.js</p>',
                     '<!-- <script src="/__qrator/ldr.js"></script> -->',
                     '<script src="https://cdn.test/__qrator/x.js"></script>',
                     '<img src="/__qrator/x.png">',
                     '<script data-src="/__qrator/l.js"></script>',
                     '<script>var s = \'<script src="/__qrator/l.js">\';</script>',
                     '<template><script src="/__qrator/l.js"></script></template>',
                     '<template/><script src="/__qrator/l.js"></script></template>'):
            with self.subTest(body=body):
                self.assertEqual(self.detect(401, {}, body), ("none", ()))

    def test_qrator_loader_attribute_variants(self):
        for tag in ("<SCRIPT charset=utf-8 SRC='/__qrator/l.js'>",
                    "<script src=/__qrator/l.js>",
                    '<script src=" /__qrator/l.js" src="/x.js"></script>',
                    '<template></template><script src="/__qrator/l.js"></script>'):
            with self.subTest(tag=tag):
                self.assertEqual(self.detect(401, {}, tag)[0], "javascript_required")

    def test_perimeterx_block_fixture_is_suspected_on_refusal_statuses(self):
        body = fixture("perimeterx_block_429.html")
        for status in (429, 403):
            with self.subTest(status=status):
                verdict, markers = self.detect(status, {}, body)
                self.assertEqual(verdict, "suspected")
                self.assertEqual(markers[-1], "body_perimeterx_block")
        for status in (200, 401, None):
            with self.subTest(status=status):
                self.assertNotIn("body_perimeterx_block", self.detect(status, {}, body)[1])

    def test_perimeterx_needs_both_title_and_app_id(self):
        title = "<title>Access to this page has been denied</title>"
        app_id = "<script>window._pxAppId = 'PX1';</script>"
        for body in (title + "<p>slow down</p>",
                     "<title>Home</title>" + app_id,
                     "<!-- " + title + " -->" + app_id,
                     "<title>Access to this page has been denied.</title>" + app_id,
                     title + "<p>window._pxAppId = 'PX1';</p>",
                     title + "<!-- <script>window._pxAppId = 'PX1';</script> -->",
                     title + "<template><script>window._pxAppId = 1;</script></template>",
                     title + "<template><template></template>"
                             "<script>window._pxAppId = 1;</script></template>",
                     title + "<script>var a = 1;</script><p>window._pxAppId</p>",
                     title + '<script type="application/json">{"k": "window._pxAppId"}</script>',
                     title + "<template/><script>window._pxAppId = 1;</script></template>",
                     title + '<script type="application/notjavascript">window._pxAppId=1</script>',
                     title + '<script src="/px.js">window._pxAppId = 1;</script>',
                     title + '<script type="application/json"/>"<script>window._pxAppId"</script>'):
            with self.subTest(body=body):
                self.assertEqual(self.detect(429, {}, body)[0], "rate_limited")
        for body in (title + app_id, title + "<template></template>" + app_id,
                     title + "<SCRIPT type=module>window._pxAppId='X'</SCRIPT>",
                     title + '<script type="text/javascript">window._pxAppId=1</script>',
                     title + '<script type="text/x-javascript">window._pxAppId=1</script>',
                     title + '<script type="text/ecmascript">window._pxAppId=1</script>',
                     title + '<script type="Text/JavaScript1.5; charset=utf-8">window._pxAppId=1</script>',
                     title + "<script/>window._pxAppId = 1;</script>",
                     title + '<script/>var s = "<script type=application/json>";'
                             ' window._pxAppId = 1;</script>'):
            with self.subTest(body=body):
                self.assertEqual(self.detect(429, {}, body),
                                 ("suspected", ("body_perimeterx_block",)))

    def test_akamai_denial_fixture_is_ip_blocked_only_on_403(self):
        body = fixture("akamai_access_denied_403.html")
        self.assertEqual(self.detect(403, {}, body), ("ip_blocked", ("body_akamai_denied",)))
        self.assertEqual(self.detect(200, {}, body), ("none", ()))
        self.assertEqual(self.detect(429, {}, body)[0], "rate_limited")

    def test_akamai_needs_title_and_edge_error_host(self):
        for body in ("<title>Access Denied</title><p>nope</p>",
                     "<title>Denied</title><p>errors.edgesuite.net</p>",
                     "<!-- <title>Access Denied</title> --><p>errors.edgesuite.net</p>"):
            with self.subTest(body=body):
                self.assertEqual(self.detect(403, {}, body)[0], "access_denied")
        self.assertEqual(
            self.detect(403, {}, "<TITLE> Access  Denied </TITLE>errors&#46;edgesuite&#46;net")[0],
            "ip_blocked")

    def test_cf_header_outranks_vendor_block_pages(self):
        for name, status in (("perimeterx_block_429.html", 429),
                             ("akamai_access_denied_403.html", 403)):
            with self.subTest(name=name):
                verdict, markers = self.detect(
                    status, {"cf-mitigated": "challenge"}, fixture(name))
                self.assertEqual(verdict, "suspected")
                self.assertEqual(markers[0], "header_cf_mitigated")

    def test_cf_mitigated_header_outranks_clean_body(self):
        verdict, markers = self.detect(
            200, {"cf-mitigated": "challenge"}, "<html><body>hello</body></html>"
        )
        self.assertEqual(verdict, "suspected")
        self.assertTrue(markers)

    def test_header_name_is_matched_case_insensitively(self):
        verdict, markers = self.detect(
            200, {"CF-Mitigated": "Challenge"}, "<p>plain</p>"
        )
        self.assertEqual(verdict, "suspected")
        self.assertTrue(markers)

    def test_short_body_without_markers_is_none(self):
        body = "short body without any challenge marker!"
        self.assertEqual(len(body), 40)
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_bare_403_is_access_denied_not_suspected(self):
        verdict, markers = self.detect(
            403, {}, "<html><body>nope</body></html>"
        )
        self.assertEqual(verdict, "access_denied")
        self.assertEqual(markers, ("status_403",))

    def test_prose_captcha_is_not_a_challenge_without_second_signal(self):
        body = fixture("real_page_head.html") + (
            "\n<p>The article mentions a captcha in passing, nothing more.</p>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_conflict_order_is_header_then_body_then_status(self):
        interstitial = fixture("cf_interstitial_200body_403.html")
        header_verdict, _ = self.detect(
            403, {"cf-mitigated": "interactive"}, interstitial
        )
        self.assertEqual(header_verdict, "interactive")
        body_verdict, _ = self.detect(403, {}, interstitial)
        self.assertEqual(body_verdict, "suspected")
        status_verdict, _ = self.detect(403, {}, "<html><body>nope</body></html>")
        self.assertEqual(status_verdict, "access_denied")

    def test_interactive_header_outranks_body_markers(self):
        verdict, markers = self.detect(
            403,
            {"cf-mitigated": "interactive"},
            fixture("cf_interstitial_200body_403.html"),
        )
        self.assertEqual(verdict, "interactive")
        self.assertIn("header_cf_mitigated", markers)

    def test_noindex_nofollow_alone_is_not_a_challenge(self):
        verdict, markers = self.detect(
            200, {}, '<meta name="robots" content="noindex,nofollow">'
        )
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_interactive_cf_mitigated_value_is_interactive(self):
        verdict, markers = self.detect(
            403, {"cf-mitigated": "interactive"}, "<p>x</p>"
        )
        self.assertEqual(verdict, "interactive")
        self.assertTrue(markers)

    def test_status_429_without_markers_is_rate_limited(self):
        verdict, markers = self.detect(429, {}, "<p>slow down</p>")
        self.assertEqual(verdict, "rate_limited")
        self.assertEqual(markers, ("status_429",))

    def test_missing_headers_skip_header_rules(self):
        verdict, markers = self.detect(200, None, "<p>hello</p>")
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_just_a_moment_in_body_prose_is_not_a_challenge(self):
        body = (
            "<html><head><title>Offers — LowEndTalk</title></head>"
            "<body><p>Wait just a moment before you order.</p></body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_just_a_moment_in_title_is_suspected(self):
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body><p>x</p></body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "suspected")
        self.assertIn("body_just_a_moment", markers)

    def test_single_body_cf_challenges_host_is_not_suspected(self):
        verdict, markers = self.detect(
            200, {}, "<p>See challenges.cloudflare.com for details.</p>"
        )
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_challenges_host", markers)

    def test_single_body_marker_on_403_keeps_rule_name(self):
        verdict, markers = self.detect(
            403, {}, "<p>See challenges.cloudflare.com for details.</p>"
        )
        self.assertIn("body_cf_challenges_host", markers)
        self.assertEqual(verdict, "access_denied")
        self.assertIn("status_403", markers)

    def test_single_body_marker_on_429_keeps_rule_name(self):
        verdict, markers = self.detect(
            429, {}, "<p>See challenges.cloudflare.com for details.</p>"
        )
        self.assertIn("body_cf_challenges_host", markers)
        self.assertEqual(verdict, "rate_limited")
        self.assertIn("status_429", markers)

    def test_single_body_cf_chl_opt_is_not_suspected(self):
        verdict, markers = self.detect(200, {}, "<p>window._cf_chl_opt = {}</p>")
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_chl_opt", markers)

    def test_single_body_cf_chl_is_not_suspected(self):
        verdict, markers = self.detect(200, {}, "<p>token=__cf_chl_tk</p>")
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_chl", markers)

    def test_encoded_cf_token_in_foreign_url_is_not_a_marker(self):
        for sep in ("%3F", "%3f", "%26"):
            with self.subTest(sep=sep):
                body = ('<iframe src="https://ads.invalid/x?ref=https%3A%2F%2Fsite.invalid'
                        f'%2F{sep}__cf_chl_tk%3DP.abc-1.0"></iframe>')
                verdict, markers = self.detect(200, {}, body)
                self.assertEqual(verdict, "none")
                self.assertNotIn("body_cf_chl", markers)

    def test_raw_cf_token_stays_a_marker(self):
        body = '<form action="/?__cf_chl_tk=P.abc"></form><p>__cf_chl_f_tk%3D</p>'
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_chl", markers)

    def test_single_body_cf_challenge_platform_is_not_suspected(self):
        verdict, markers = self.detect(
            200, {}, "<script src='/cdn-cgi/challenge-platform/x.js'></script>"
        )
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_challenge_platform", markers)

    def test_two_body_markers_are_suspected(self):
        verdict, markers = self.detect(
            200, {}, "<p>challenges.cloudflare.com cf_chl_opt</p>"
        )
        self.assertEqual(verdict, "suspected")
        self.assertIn("body_cf_challenges_host", markers)
        self.assertIn("body_cf_chl_opt", markers)

    def test_body_cf_challenges_host_is_named_with_title(self):
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body>challenges.cloudflare.com</body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertIn("body_cf_challenges_host", markers)
        self.assertEqual(verdict, "suspected")

    def test_body_cf_chl_opt_is_named_with_title(self):
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body>cf_chl_opt</body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertIn("body_cf_chl_opt", markers)
        self.assertEqual(verdict, "suspected")

    def test_body_cf_chl_is_named_with_title(self):
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body>__cf_chl</body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertIn("body_cf_chl", markers)
        self.assertEqual(verdict, "suspected")

    def test_body_cf_challenge_platform_is_named_with_title(self):
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body>/cdn-cgi/challenge-platform</body></html>"
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertIn("body_cf_challenge_platform", markers)
        self.assertEqual(verdict, "suspected")

    def test_supporting_noindex_is_named_on_interstitial(self):
        verdict, markers = self.detect(
            403, {}, fixture("cf_interstitial_200body_403.html")
        )
        self.assertIn("body_noindex_nofollow", markers)
        self.assertEqual(verdict, "suspected")

    def test_lone_captcha_attribute_is_none_but_named(self):
        body = (
            '<html><body><img id="captcha-history" '
            'src="/img/captcha-example.png"></body></html>'
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertIn("body_captcha", markers)

    def test_captcha_with_403_is_access_denied_and_named(self):
        body = (
            '<html><body><img id="captcha-history" '
            'src="/img/captcha-example.png"></body></html>'
        )
        verdict, markers = self.detect(403, {}, body)
        self.assertEqual(verdict, "access_denied")
        self.assertEqual(markers, ("body_captcha", "status_403"))

    def test_captcha_with_429_is_rate_limited_and_named(self):
        body = '<div class="g-captcha" id="box"></div>'
        verdict, markers = self.detect(429, {}, body)
        self.assertEqual(verdict, "rate_limited")
        self.assertEqual(markers, ("body_captcha", "status_429"))

    def test_captcha_plus_one_body_marker_is_none_but_named(self):
        body = (
            '<p>See challenges.cloudflare.com</p>'
            '<img id="captcha-history" src="/x.png">'
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertIn("body_captcha", markers)
        self.assertIn("body_cf_challenges_host", markers)

    def test_lowendtalk_grecaptcha_on_200_is_none_but_named(self):
        verdict, markers = self.detect(
            200, {}, fixture("lowendtalk_200_grecaptcha.html")
        )
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ("body_captcha",))

    def test_lowendtalk_grecaptcha_on_403_is_access_denied(self):
        verdict, markers = self.detect(
            403, {}, fixture("lowendtalk_200_grecaptcha.html")
        )
        self.assertEqual(verdict, "access_denied")
        self.assertEqual(
            markers, ("body_captcha", "status_403")
        )

    def test_lowendtalk_grecaptcha_with_second_body_marker_is_suspected(self):
        body = (fixture("lowendtalk_200_grecaptcha.html")
                + '<div class=cf_chl_opt></div>'
                + '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script>')
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "suspected")
        self.assertIn("body_cf_chl_opt", markers)
        self.assertIn("body_cf_challenge_platform", markers)
        self.assertIn("body_captcha", markers)

    def test_interactive_widget_plus_one_cf_marker_is_captcha_and_named(self):
        body = (
            '<title>Offers</title>'
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<div class="g-recaptcha" data-sitekey="k"></div>'
        )
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "captcha")
        self.assertIn("body_captcha", markers)
        self.assertEqual(markers, (
            "body_cf_challenge_platform", "body_captcha", "body_captcha_interactive",
        ))

    def test_interactive_widget_without_cf_on_200_is_none(self):
        verdict, markers = self.detect(200, {}, '<div class="g-recaptcha"></div>')
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ("body_captcha", "body_captcha_interactive"))

    def test_interactive_widget_on_other_error_status_is_none(self):
        for status in (404, 500):
            with self.subTest(status=status):
                verdict, markers = self.detect(
                    status, {}, '<div class="g-recaptcha" data-sitekey="k"></div>'
                )
                self.assertEqual(verdict, "none")
                self.assertEqual(markers, ("body_captcha", "body_captcha_interactive"))

    def test_interactive_widget_on_403_and_429_is_captcha(self):
        for status in (403, 429):
            with self.subTest(status=status):
                self.assertEqual(
                    self.detect(status, {}, '<div data-sitekey="k"></div>'),
                    ("captcha", ("body_captcha_interactive",)),
                )

    def test_interactive_markup_is_recognized_independently(self):
        cases = (
            ('<div class="g-recaptcha"></div>', ("body_captcha",)),
            ("<div class='form h-captcha active'></div>", ("body_captcha",)),
            ('<div class="cf-turnstile"></div>', ()),
            ('<div class=cf-turnstile></div>', ()),
            ('<div data-sitekey="k"></div>', ()),
            ('<DIV DATA-SITEKEY=k></DIV>', ()),
            ('<script src="https://www.google.com/recaptcha/api.js"></script>',
             ("body_captcha",)),
            ('<script src="https://www.google.com/recaptcha/api.js?hl=en"></script>',
             ("body_captcha",)),
            ('<script src=https://www.google.com/recaptcha/api.js></script>', ()),
        )
        for body, old_markers in cases:
            with self.subTest(body=body):
                self.assertEqual(
                    self.detect(200, {}, body),
                    ("none", old_markers + ("body_captcha_interactive",)),
                )

    def test_noninteractive_captcha_with_cf_never_becomes_captcha(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        bodies = (
            '<img id="captcha-history">',
            '<script src="https://www.google.com/recaptcha/api.js?render=KEY"></script>',
            '<script src="https://www.google.com/recaptcha/api.js?hl=en&amp;render=KEY"></script>',
            '<script src="https://www.google.com/recaptcha/api.js?render="></script>',
            '<script>grecaptcha.ready(function() { grecaptcha.execute("KEY"); });</script>',
        )
        for body in bodies:
            for status, expected in ((200, "none"), (403, "access_denied"), (429, "rate_limited")):
                with self.subTest(body=body, status=status):
                    verdict, markers = self.detect(status, {}, cf + body)
                    self.assertEqual(verdict, expected)
                    self.assertNotIn("body_captcha_interactive", markers)

    def test_widget_words_outside_attributes_are_not_interactive(self):
        bodies = (
            '<p>g-recaptcha h-captcha cf-turnstile data-sitekey recaptcha/api.js</p>',
            '<div class="g-recaptcha-history h-captcha-example cf-turnstile-info"></div>',
            '<div data-example="data-sitekey" id="g-recaptcha"></div>',
            '<!-- <div data-sitekey="k"></div> -->',
            '<script>const example = \'<div data-sitekey="k"></div>\';</script>',
        )
        for body in bodies:
            with self.subTest(body=body):
                verdict, markers = self.detect(403, {}, body)
                self.assertEqual(verdict, "access_denied")
                self.assertNotIn("body_captcha_interactive", markers)

    def test_v3_script_does_not_hide_a_separate_interactive_widget(self):
        body = (
            '<script src="https://www.google.com/recaptcha/api.js?render=KEY"></script>'
            '<div data-sitekey="k"></div>'
        )
        self.assertEqual(self.detect(403, {}, body), (
            "captcha", ("body_captcha", "body_captcha_interactive"),
        ))

    def test_explicit_render_with_cf_is_interactive(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for query in (
            "render=explicit", "onload=cb&render=explicit",
            "onload=cb&amp;render=explicit", "render=KEY&render=explicit",
            "render=explicit&render=KEY", "render=&render=explicit",
        ):
            with self.subTest(query=query):
                body = cf + f'<script src="https://www.google.com/recaptcha/api.js?{query}"></script>'
                verdict, markers = self.detect(200, {}, body)
                self.assertEqual(verdict, "captcha")
                self.assertEqual(markers, (
                    "body_cf_challenge_platform", "body_captcha", "body_captcha_interactive",
                ))

    def test_nonexplicit_render_with_cf_is_not_interactive(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for query in (
            "onload=cb&render=KEY", "render=KEY&render=OTHER",
            "render=explicitKEY", "render=KEY&onload=explicit", "render=",
        ):
            with self.subTest(query=query):
                body = cf + f'<script src="https://www.google.com/recaptcha/api.js?{query}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_oversized_character_reference_does_not_raise(self):
        bad = "&#" + "9" * 5000 + ";"
        self.assertEqual(self.detect(200, {}, bad), ("none", ()))
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        attr = '<div title="' + bad + '"></div>'
        for body in (cf + widget + bad, cf + bad + widget, cf + attr + widget):
            with self.subTest(widget_before_bad=body.endswith(bad)):
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                ))

    def test_parser_error_preserves_recognized_widget(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        # Attribute references are decoded even with convert_charrefs=False.
        for bad in ('<span title="&#' + "9" * 5000 + ';">', '<![invalid]>'):
            with self.subTest(bad_kind=bad[:6]):
                expected = (
                    "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                )
                for body in (cf + widget + bad, cf + bad + widget):
                    self.assertEqual(self.detect(200, {}, body), expected)

    def test_parser_error_preserves_header_and_status_verdicts(self):
        bad = '<span title="&#' + "9" * 5000 + ';">'
        for status, headers, expected in (
            (200, {}, ("none", ())),
            (403, {}, ("access_denied", ("status_403",))),
            (429, {}, ("rate_limited", ("status_429",))),
            (200, {"cf-mitigated": "interactive"}, ("interactive", ("header_cf_mitigated",))),
        ):
            with self.subTest(status=status, headers=headers):
                self.assertEqual(self.detect(status, headers, bad), expected)

    def test_widget_class_tokens_are_case_sensitive(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        body = cf + '<div class="G-reCAPTCHA"></div>'
        self.assertEqual(self.detect(200, {}, body), (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_widget_parser_preserves_attribute_value_case(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<div class="G-reCAPTCHA"></div>'
            '<script src="https://www.google.com/recaptcha/api.js?render=EXPLICIT"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_explicit_render_value_is_case_sensitive(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="https://www.google.com/recaptcha/api.js?render=EXPLICIT"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_empty_or_valueless_sitekey_is_interactive(self):
        for attribute in ('data-sitekey=""', 'data-sitekey'):
            with self.subTest(attribute=attribute):
                body = f'<div {attribute}></div>'
                self.assertEqual(self.detect(403, {}, body), (
                    "captcha", ("body_captcha_interactive",),
                ))

    def test_script_fragment_is_removed_before_render_query(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for suffix in ('#frag?render=explicit', '?render=explicit#frag'):
            with self.subTest(suffix=suffix):
                body = cf + f'<script src="recaptcha/api.js{suffix}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_render_key_inside_fragment_is_not_a_query_parameter(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="recaptcha/api.js#frag?render=KEY"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "captcha", ("body_cf_challenge_platform", "body_captcha",
                        "body_captcha_interactive"),
        ))

    def test_semicolon_does_not_split_render_query(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="recaptcha/api.js?render=explicit;foo=1"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_render_parameter_name_is_case_sensitive(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="recaptcha/api.js?RENDER=KEY"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "captcha", ("body_cf_challenge_platform", "body_captcha",
                        "body_captcha_interactive"),
        ))

    def test_render_value_preserves_surrounding_spaces(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for value in (' explicit', 'explicit &foo=1', 'explicit #frag'):
            with self.subTest(value=value):
                body = cf + f'<script src="recaptcha/api.js?render={value}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))
        body = cf + '<script src="recaptcha/api.js?render=explicit "></script>'
        self.assertEqual(self.detect(200, {}, body), (
            "captcha", ("body_cf_challenge_platform", "body_captcha",
                        "body_captcha_interactive"),
        ))

    def test_script_src_removes_tabs_and_newlines(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for src in ('recaptcha/api.js?render=explicit\n',
                    'recaptcha/api.js?render=exp\tlicit',
                    'recaptcha/\rapi.js?render=explicit',
                    '\t recaptcha/api.js?render=explicit \r\n'):
            with self.subTest(src=src):
                body = cf + f'<script src="{src}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_script_src_trims_c0_and_space_at_edges(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for codepoint in range(0x01, 0x21):
            char = chr(codepoint)
            for src in (f'{char}recaptcha/api.js?render=explicit',
                        f'recaptcha/api.js?render=explicit{char}'):
                with self.subTest(src=src):
                    body = cf + f'<script src="{src}"></script>'
                    self.assertEqual(self.detect(200, {}, body), (
                        "captcha", ("body_cf_challenge_platform", "body_captcha",
                                    "body_captcha_interactive"),
                    ))

    def test_script_src_replaces_nul_before_url_cleanup(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for src in ('recaptcha/api.js?render=explicit\x00',
                    '\x00recaptcha/api.js?render=explicit',
                    'recaptcha/api.js?render=explicit\x00 \t\n'):
            with self.subTest(src=src):
                body = cf + f'<script src="{src}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_script_src_normalizes_backslashes(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for src in (r'recaptcha\api.js?render=explicit',
                    r'https:\\www.google.com\recaptcha\api.js?render=explicit'):
            with self.subTest(src=src):
                body = cf + f'<script src="{src}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_script_src_internal_spaces_parse_within_time_budget(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="recaptcha/api.js?render=' + ' ' * 32000 + 'KEY"></script>'
        )
        started = time.perf_counter()
        result = self.detect(200, {}, body)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(result, (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_script_src_preserves_non_url_whitespace(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for value in ('explicit\x7f', 'explicit\u00a0', 'explicit\u2003',
                      'exp\x00licit', 'exp\x0blicit', 'exp licit'):
            with self.subTest(value=value):
                body = cf + f'<script src="recaptcha/api.js?render={value}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_non_special_script_src_preserves_backslashes(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for src in (
            r'data:text/javascript,//recaptcha\api.js?render=explicit',
            r'blob:https://e/recaptcha\api.js?render=explicit',
            r'javascript://recaptcha\api.js?render=explicit',
            r'custom+v1.2-test://recaptcha\api.js?render=explicit',
            ' \t\nDATA:text/javascript,//recaptcha\\api.js?render=explicit\r ',
            'da\tta:text/javascript,//recaptcha\\api.js?render=explicit',
        ):
            with self.subTest(src=src):
                body = cf + f'<script src="{src}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_special_and_relative_script_src_normalizes_backslashes(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        sources = [r'recaptcha\api.js?render=explicit']
        for scheme in ('http', 'https', 'ws', 'wss', 'ftp', 'file', 'HTTPS'):
            sources.append(scheme + r':\\www.google.com\recaptcha\api.js?render=explicit')
        sources.extend((
            ' \tHTTPS:\\\\www.google.com\\recaptcha\\api.js?render=explicit\r ',
            r'./data:folder/recaptcha\api.js?render=explicit',
            r'1custom://recaptcha\api.js?render=explicit',
        ))
        for src in sources:
            with self.subTest(src=src):
                body = cf + f'<script src="{src}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_duplicate_class_uses_first_attribute(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for attrs in ('class="foo" class="g-recaptcha"',
                      'CLASS="foo" class="g-recaptcha"',
                      'class class="g-recaptcha"',
                      'class="g-recaptcha\x00" class="g-recaptcha"'):
            with self.subTest(attrs=attrs):
                body = cf + f'<div {attrs}></div>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))
                self.assertEqual(self.detect(403, {}, f'<div {attrs}></div>'), (
                    "access_denied", ("body_captcha", "status_403"),
                ))

    def test_duplicate_class_keeps_first_widget(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<div class="g-recaptcha" class="foo"></div>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "captcha", ("body_cf_challenge_platform", "body_captcha",
                        "body_captcha_interactive"),
        ))

    def test_duplicate_src_uses_first_attribute(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for first in ('src="one.js"', 'SRC="one.js"', 'src'):
            with self.subTest(first=first):
                body = cf + f'<script {first} src="recaptcha/api.js?render=explicit"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_duplicate_src_keeps_first_widget(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<script src="recaptcha/api.js?render=explicit" src="one.js"></script>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "captcha", ("body_cf_challenge_platform", "body_captcha",
                        "body_captcha_interactive"),
        ))

    def test_recaptcha_path_rejects_prefixed_names(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for path in ('xrecaptcha/api.js', 'not-recaptcha/api.js', 'grecaptcha/api.js'):
            with self.subTest(path=path):
                body = cf + f'<script src="{path}?render=explicit"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "none", ("body_cf_challenge_platform", "body_captcha"),
                ))

    def test_iframe_src_is_not_an_interactive_script(self):
        body = (
            '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
            '<iframe src="recaptcha/api.js?render=explicit"></iframe>'
        )
        self.assertEqual(self.detect(200, {}, body), (
            "none", ("body_cf_challenge_platform", "body_captcha"),
        ))

    def test_sitekey_is_interactive_on_any_tag(self):
        for tag in ('span', 'input', 'button', 'p', 'section', 'img'):
            with self.subTest(tag=tag):
                body = f'<{tag} data-sitekey="k">'
                if tag not in ('input', 'img'):
                    body += f'</{tag}>'
                self.assertEqual(self.detect(403, {}, body), (
                    "captcha", ("body_captcha_interactive",),
                ))

    def test_widget_class_tokens_split_on_ascii_whitespace(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for whitespace in (' ', '\t', '\n', '\f', '\r'):
            with self.subTest(whitespace=whitespace):
                body = cf + f'<div class="g-recaptcha{whitespace}foo"></div>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_widget_class_keeps_non_ascii_whitespace_in_token(self):
        for whitespace in ('\u00a0', '\x0b'):
            with self.subTest(whitespace=whitespace):
                body = f'<div class="g-recaptcha{whitespace}foo"></div>'
                self.assertEqual(self.detect(403, {}, body), (
                    "access_denied", ("body_captcha", "status_403"),
                ))

    def test_widget_class_nul_does_not_form_widget_token(self):
        body = '<div class="g-recaptcha\x00 foo"></div>'
        self.assertEqual(self.detect(403, {}, body), (
            "access_denied", ("body_captcha", "status_403"),
        ))

    def test_boolean_class_preserves_access_denied_verdict(self):
        body = '<div class></div>'
        self.assertEqual(self.detect(403, {}, body), (
            "access_denied", ("status_403",),
        ))

    def test_render_substring_is_not_a_render_parameter(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for query in ('onload=render', 'hl=render', 'rendering=KEY', 'foo=renderer'):
            with self.subTest(query=query):
                body = cf + f'<script src="recaptcha/api.js?{query}"></script>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha",
                                "body_captcha_interactive"),
                ))

    def test_template_widgets_with_cf_are_not_interactive(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for widget in (
            '<div data-sitekey="k"></div>', '<div class="g-recaptcha"></div>',
            '<div class="h-captcha"></div>', '<div class="cf-turnstile"></div>',
            '<script src="https://www.google.com/recaptcha/api.js?render=explicit"></script>',
        ):
            for template in (
                f'<template>{widget}</template>',
                f'<template><template>{widget}</template></template>',
                f'<template><template></template>{widget}</template>',
                f'<template data-sitekey="k">{widget}</template>',
            ):
                with self.subTest(template=template):
                    verdict, markers = self.detect(200, {}, cf + template)
                    self.assertEqual(verdict, "none")
                    self.assertIn("body_cf_challenge_platform", markers)
                    self.assertNotIn("body_captcha_interactive", markers)

    def test_widget_after_closed_templates_is_interactive(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for template in (
            '<template><span></span></template>',
            '<template><template></template></template>',
            '</template><template></template>',
        ):
            with self.subTest(template=template):
                body = cf + template + '<div data-sitekey="k"></div>'
                self.assertEqual(self.detect(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                ))

    def test_uppercase_body_needles_are_suspected_and_named(self):
        verdict, markers = self.detect(200, {}, '<p>CHALLENGES.CLOUDFLARE.COM CF_CHL_OPT</p>')
        self.assertEqual(verdict, "suspected")
        self.assertEqual(markers, ("body_cf_challenges_host", "body_cf_chl_opt"))

    def test_header_and_body_verdicts_outrank_interactive_widget(self):
        widget = '<div data-sitekey="k"></div>'
        body = '<p>challenges.cloudflare.com cf_chl_opt</p>' + widget
        self.assertEqual(self.detect(403, {}, body), (
            "suspected", ("body_cf_challenges_host", "body_cf_chl_opt", "body_captcha_interactive"),
        ))
        for value, expected in (("challenge", "suspected"), ("interactive", "interactive")):
            with self.subTest(value=value):
                self.assertEqual(self.detect(403, {"cf-mitigated": value}, body), (
                    expected, ("header_cf_mitigated", "body_cf_challenges_host",
                               "body_cf_chl_opt", "body_captcha_interactive"),
                ))


class M24NewFixtureTests(unittest.TestCase):
    """M24: passed CF pages are not rejected; JSD and widget loader are passive."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def detect(self, status, headers, body):
        return self.probe.detect_challenge(status, headers, body)

    def test_gitlab_signin_200_is_none(self):
        for headers in (None, {}):
            with self.subTest(headers=headers):
                verdict, markers = self.detect(200, headers, fixture("cf_passed_gitlab_signin_200.html"))
                self.assertEqual(verdict, "none")
                self.assertEqual(markers, ())

    def test_scrapingcourse_200_is_none(self):
        for headers in (None, {}):
            with self.subTest(headers=headers):
                verdict, markers = self.detect(200, headers, fixture("cf_passed_scrapingcourse_200.html"))
                self.assertEqual(verdict, "none")
                self.assertEqual(markers, ())

    def test_jsd_turnstile_widget_200_is_none_with_interactive_only(self):
        for headers in (None, {}):
            with self.subTest(headers=headers):
                verdict, markers = self.detect(200, headers, fixture("cf_jsd_turnstile_widget_200.html"))
                self.assertEqual(verdict, "none")
                self.assertEqual(markers, ("body_captcha_interactive",))

    def test_jsd_turnstile_widget_403_is_captcha(self):
        verdict, markers = self.detect(403, {}, fixture("cf_jsd_turnstile_widget_200.html"))
        self.assertEqual(verdict, "captcha")
        self.assertIn("body_captcha_interactive", markers)

    def test_managed_interstitial_200_is_suspected_with_named_rules(self):
        verdict, markers = self.detect(200, {}, fixture("cf_managed_interstitial_403.html"))
        self.assertEqual(verdict, "suspected")
        for rule in ("body_just_a_moment", "body_cf_chl_opt",
                     "body_cf_challenge_platform", "body_cf_challenges_host"):
            self.assertIn(rule, markers)

    def test_managed_interstitial_403_is_suspected_with_named_rules(self):
        verdict, markers = self.detect(403, {}, fixture("cf_managed_interstitial_403.html"))
        self.assertEqual(verdict, "suspected")
        for rule in ("body_just_a_moment", "body_cf_chl_opt",
                     "body_cf_challenge_platform", "body_cf_challenges_host"):
            self.assertIn(rule, markers)

    def test_jsd_alone_does_not_decide(self):
        body = '<html><title>Shop</title><p>Real</p><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertNotIn("body_cf_challenge_platform", markers)

    def test_turnstile_loader_alone_does_not_decide(self):
        body = '<html><title>Shop</title><p>Real</p><script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>'
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertNotIn("body_cf_challenges_host", markers)

    def test_loader_does_not_hide_later_challenge_host(self):
        body = ('<html><title>Shop</title>'
                '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
                '<iframe src="https://challenges.cloudflare.com/cdn-cgi/x/h/b"></iframe>')
        _, markers = self.detect(200, {}, body)
        self.assertIn("body_cf_challenges_host", markers)

    def test_jsd_and_loader_together_do_not_decide(self):
        body = ('<html><title>Shop</title><p>Real</p>'
                '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
                '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>')
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertEqual(markers, ())

    def test_non_jsd_challenge_platform_still_decides(self):
        body = '<html><title>Shop</title><script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script>'
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "none")
        self.assertIn("body_cf_challenge_platform", markers)

    def test_bare_challenges_host_still_decides(self):
        body = '<html><p>challenges.cloudflare.com</p><p>cf_chl_opt</p></html>'
        verdict, markers = self.detect(200, {}, body)
        self.assertEqual(verdict, "suspected")
        self.assertIn("body_cf_challenges_host", markers)
        self.assertIn("body_cf_chl_opt", markers)


class CharacterReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_ampersand_without_hash_is_not_a_numeric_reference(self):
        self.assertEqual(self.probe._title("<title>&65;6</title>"), "&65;6")
        self.assertEqual(self.probe.html_to_text("<p>&65;</p>"), " &65; ")

    def test_empty_numeric_reference_is_preserved(self):
        self.assertEqual(self.probe._title("<title>L&#;R</title>"), "L&#;R")
        self.assertEqual(self.probe.html_to_text("<p>&#;</p>"), " &#; ")

    def test_title_reference_semicolon_separates_following_digit(self):
        self.assertEqual(self.probe._title("<title>&#65;6</title>"), "A6")

    def test_text_reference_semicolon_separates_following_digit(self):
        self.assertEqual(self.probe.html_to_text("<p>&#65;6</p>"), " A6 ")

    def test_title_replaces_all_oversized_references(self):
        references = "&#" + "9" * 5000 + ";X&#" + "9" * 5000 + ";"
        body = "<title>" + references + "</title>"
        self.assertEqual(self.probe._title(body), "\ufffdX\ufffd")

    def test_text_replaces_all_oversized_references(self):
        body = "&#" + "9" * 5000 + ";X&#" + "9" * 5000 + ";"
        self.assertEqual(self.probe.html_to_text(body), "\ufffdX\ufffd")

    def test_widget_after_multiple_oversized_references_is_recognized(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        references = "&#" + "9" * 5000 + ";X&#" + "9" * 5000 + ";"
        for fragment in (references, '<div title="' + references + '"></div>'):
            with self.subTest(attribute=fragment.startswith("<")):
                body = cf + fragment + widget
                self.assertEqual(self.probe.detect_challenge(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                ))

    def test_widget_after_oversized_reference_is_recognized(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        expected = ("captcha", ("body_cf_challenge_platform", "body_captcha_interactive"))
        for suffix in (";", ""):
            reference = "&#" + "9" * 5000 + suffix
            for fragment in (reference, '<div title="' + reference + '"></div>'):
                for body in (cf + fragment + widget, cf + widget + fragment):
                    for as_bytes in (False, True):
                        with self.subTest(semicolon=bool(suffix), attribute=fragment.startswith("<"),
                                          widget_last=body.endswith(widget), as_bytes=as_bytes):
                            payload = body.encode("utf-8") if as_bytes else body
                            self.assertEqual(self.probe.detect_challenge(200, {}, payload), expected)

    def test_oversized_title_preserves_header_and_status_verdicts(self):
        for suffix in (";", ""):
            body = "<title>&#" + "9" * 5000 + suffix + "</title><p>page</p>"
            for status, verdict, markers in (
                (200, "none", ()),
                (403, "access_denied", ("status_403",)),
                (429, "rate_limited", ("status_429",)),
            ):
                for headers, expected in (
                    ({}, (verdict, markers)),
                    ({"cf-mitigated": "challenge"}, ("suspected", ("header_cf_mitigated",))),
                    ({"cf-mitigated": "interactive"}, ("interactive", ("header_cf_mitigated",))),
                ):
                    with self.subTest(semicolon=bool(suffix), status=status, headers=headers):
                        self.assertEqual(self.probe.detect_challenge(status, headers, body), expected)

    def test_html_to_text_keeps_text_after_oversized_reference(self):
        for suffix in (";", ""):
            reference = "&#" + "9" * 5000 + suffix
            for body, expected in (
                ("<p>before " + reference + " after</p>", " before \ufffd after "),
                ('<p title="' + reference + '">after</p>', " after "),
            ):
                with self.subTest(semicolon=bool(suffix), attribute='title=' in body):
                    self.assertEqual(self.probe.html_to_text(body), expected)

    def test_title_replaces_oversized_decimal_reference(self):
        for suffix in (";", ""):
            body = "<title>before &#" + "9" * 5000 + suffix + " after</title>"
            with self.subTest(semicolon=bool(suffix)):
                self.assertEqual(self.probe._title(body), "before \ufffd after")

    def test_title_character_reference_boundaries_are_unchanged(self):
        for reference, expected in (
            ("&#1114111;", ""), ("&#x10FFFF;", ""),
            ("&#1114109;", "\U0010fffd"), ("&#1114112;", "\ufffd"),
            ("&#9999999;", "\ufffd"), ("&#10000000;", "\ufffd"),
            ("&#65;", "A"), ("&#x41;", "A"), ("&#0000065;", "A"),
            ("&#x" + "f" * 5000 + ";", "\ufffd"),
            ("&amp;", "&"), ("&nbsp;", "\xa0"),
        ):
            with self.subTest(reference=reference[:24]):
                self.assertEqual(self.probe._title("<title>L" + reference + "R</title>"),
                                 "L" + expected + "R")

    def test_zero_padded_references_preserve_their_value(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        for suffix in (";", ""):
            for digits, expected in (("0" * 5000 + "65", "A"), ("0" * 5000, "\ufffd")):
                reference = "&#" + digits + suffix
                with self.subTest(semicolon=bool(suffix), all_zero=digits.endswith("0")):
                    self.assertEqual(self.probe._title("<title>" + reference + "</title>"), expected)
                    self.assertEqual(self.probe.html_to_text("<p>" + reference + "</p>"),
                                     " " + expected + " ")
                    body = cf + '<div title="' + reference + '"></div>' + widget
                    self.assertEqual(self.probe.detect_challenge(200, {}, body), (
                        "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                    ))


class SelfClosingWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_self_closing_template_keeps_widgets_inert(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        widget = '<div data-sitekey="k"></div>'
        for template in (
            '<template/>' + widget + '</template>',
            '<template/><template/></template>' + widget + '</template>',
            '<template/>' + widget,
        ):
            with self.subTest(template=template):
                self.assertEqual(self.probe.detect_challenge(200, {}, cf + template), (
                    "none", ("body_cf_challenge_platform",),
                ))

    def test_self_closing_widget_is_recognized_after_template(self):
        cf = '<script src=/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1></script>'
        for prefix in ("", "<template/></template>"):
            with self.subTest(prefix=prefix):
                body = cf + prefix + '<div data-sitekey="k"/>'
                self.assertEqual(self.probe.detect_challenge(200, {}, body), (
                    "captcha", ("body_cf_challenge_platform", "body_captcha_interactive"),
                ))


class RuleProvenanceTests(unittest.TestCase):
    """Where a rule came from is data, not a comment: it must survive review."""

    # One minimal body per unmeasured rule: firing that rule and nothing else.
    ASSUMED_SAMPLES = {
        "body_captcha": '<html><body><img id="captcha-history" src="/x.png"></body></html>',
        "body_captcha_interactive": '<html><body><div data-sitekey="k"></div></body></html>',
    }

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_provenance_covers_every_rule_and_nothing_else(self):
        named = {name for name, _ in self.probe._BODY_RULES}
        named |= {name for name, _ in self.probe._SUPPORTING_BODY_RULES}
        named |= {"header_cf_mitigated", "body_captcha", "status_403", "status_429"}
        named |= {"body_captcha_interactive", "body_qrator_loader"}
        named |= {"body_perimeterx_block", "body_akamai_denied"}
        named |= {"header_awswaf_challenge", "header_awswaf_captcha", "body_awswaf_challenge",
                  "body_awswaf_captcha", "header_datadome", "body_datadome_device_check",
                  "body_datadome_captcha"}
        self.assertEqual(set(self.probe.RULE_PROVENANCE), named)

    def test_measured_rules_name_a_fixture_that_exists(self):
        for name, origin in self.probe.RULE_PROVENANCE.items():
            if not origin.startswith("fixture:"):
                continue
            with self.subTest(rule=name):
                # A renamed fixture must break the claim, not outlive it.
                self.assertTrue((FIXTURES / origin.split(":", 1)[1]).is_file(), origin)

    def test_assumed_rule_never_decides_a_verdict_alone(self):
        assumed = {n for n, o in self.probe.RULE_PROVENANCE.items()
                   if o == self.probe.ASSUMED}
        self.assertEqual(assumed, set(self.ASSUMED_SAMPLES), "sample missing for a rule")
        for name, body in self.ASSUMED_SAMPLES.items():
            with self.subTest(rule=name):
                verdict, markers = self.probe.detect_challenge(200, {}, body)
                self.assertEqual(verdict, "none")
                self.assertEqual(markers, (name,))

    def test_exact_provenance_of_both_unmeasured_rules(self):
        # Flipping this to "measured" has to be typed here as well: an assumption
        # cannot quietly become a fact between milestones.
        self.assertEqual(self.probe.RULE_PROVENANCE["body_captcha"], "assumed")
        self.assertEqual(self.probe.RULE_PROVENANCE["body_captcha_interactive"], "assumed")
        self.assertEqual(
            self.probe.RULE_PROVENANCE["body_just_a_moment"],
            "fixture:cf_interstitial_200body_403.html",
        )


class DecisiveTitleTests(unittest.TestCase):
    """The single decisive rule must not hang on the first <title> in the file."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_inert_title_never_decides(self):
        cases = {
            "comment": '<html><head><!-- <title>Just a moment...</title> -->'
                       "<title>Offers</title></head><body>post</body></html>",
            "script": '<html><head><script>var t = "<title>Just a moment...</title>";'
                      "</script><title>Forum</title></head><body>post</body></html>",
            "template": "<html><head><template><title>Just a moment...</title></template>"
                        "<title>Shop</title></head><body>post</body></html>",
        }
        for where, body in cases.items():
            with self.subTest(where=where):
                # A forum post quoting a block page is not a block page.
                self.assertEqual(self.probe.detect_challenge(200, {}, body), ("none", ()))

    def test_real_title_still_decides(self):
        body = "<html><head><title>Just a moment...</title></head><body>x</body></html>"
        verdict, markers = self.probe.detect_challenge(200, {}, body)
        self.assertEqual(verdict, "suspected")
        self.assertEqual(markers, ("body_just_a_moment",))

    def test_output_title_field_is_left_alone(self):
        # _title() feeds the probe's output contract and must keep its behaviour.
        body = "<html><head><!-- <title>Ghost</title> --><title>Real</title></head></html>"
        self.assertEqual(self.probe._title(body), "Ghost")
        self.assertEqual(self.probe._decisive_title(body), "Real")


class M24InterstitialVerdictTests(unittest.TestCase):
    """Real CF interstitials stay suspected on both 200 and 403 bodies."""

    MARKERS = ("body_cf_challenges_host", "body_cf_chl_opt", "body_cf_chl",
               "body_cf_challenge_platform", "body_just_a_moment",
               "body_noindex_nofollow")

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_interstitials_exact_verdict_on_200_and_403(self):
        for name in ("cf_interstitial_200body_403.html", "cf_managed_interstitial_403.html"):
            for status in (200, 403):
                with self.subTest(fixture=name, status=status):
                    self.assertEqual(
                        self.probe.detect_challenge(status, {}, fixture(name)),
                        ("suspected", self.MARKERS))



def vendor_headers(name: str) -> dict:
    meta = json.loads(fixture("waf_vendor_headers.json"))
    return dict(meta[name]["headers"])


AWS_CHALLENGE = "awswaf_challenge_202.html"
AWS_CAPTCHA = "awswaf_captcha_405.html"
AWS_SDK_PAGE = "awswaf_sdk_page_200.html"
DD_DEVICE = "datadome_device_check_403.html"
DD_CAPTCHA = "datadome_captcha_403.html"
DD_DEVICE_CF = "datadome_device_check_cf_jsd_403.html"
REAL = "real_page_head.html"

# A DataDome body of >= 1 MB with repeated unclosed `var dd={`: a `[^}]*?`
# search over the whole body is quadratic on it, the bounded window is not.
_PATHOLOGICAL_DD = r"""
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("m32_dd_redos", sys.argv[1])
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
bodies = ("captcha-delivery.com " + "var dd={'x':'" * 100000,
          "captcha-delivery.com " + "var dd={" * 200000,
          "captcha-delivery.com " + "var dd={'x':'" * 100000 + "}")
start = time.perf_counter()
for body in bodies:
    probe.detect_challenge(403, None, body)
print(f"{time.perf_counter() - start:.3f}")
"""


class M32VendorDetectorTests(unittest.TestCase):
    """AWS WAF and DataDome stubs: the body decides, headers only confirm it."""

    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def detect(self, status, headers, body):
        return self.probe.detect_challenge(status, headers, body)

    def test_fixtures_exact_verdicts_with_and_without_headers(self):
        cases = (
            (AWS_CHALLENGE, 202, ("javascript_required", ("header_awswaf_challenge", "body_awswaf_challenge")),
             ("javascript_required", ("body_awswaf_challenge",))),
            (AWS_CAPTCHA, 405, ("captcha", ("body_captcha", "header_awswaf_captcha", "body_awswaf_captcha")),
             ("captcha", ("body_captcha", "body_awswaf_captcha"))),
            (AWS_SDK_PAGE, 200, ("none", ("body_captcha",)), ("none", ("body_captcha",))),
            (DD_DEVICE, 403, ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")),
             ("suspected", ("body_captcha", "body_datadome_device_check"))),
            (DD_CAPTCHA, 403, ("captcha", ("body_captcha", "header_datadome", "body_datadome_captcha")),
             ("captcha", ("body_captcha", "body_datadome_captcha"))),
            (DD_DEVICE_CF, 403, ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")),
             ("suspected", ("body_captcha", "body_datadome_device_check"))),
        )
        for name, status, with_headers, without in cases:
            # The status is the one measured with the fixture, not a guess.
            self.assertEqual(json.loads(fixture("waf_vendor_headers.json"))[name]["status"], status)
            with self.subTest(fixture=name, headers=True):
                self.assertEqual(self.detect(status, vendor_headers(name), fixture(name)), with_headers)
            for empty in (None, {}):
                with self.subTest(fixture=name, headers=empty):
                    self.assertEqual(self.detect(status, empty, fixture(name)), without)

    def test_aws_challenge_bytes_body(self):
        self.assertEqual(self.detect(202, None, fixture(AWS_CHALLENGE).encode()),
                         ("javascript_required", ("body_awswaf_challenge",)))

    def test_aws_header_name_folded_and_value_stripped(self):
        self.assertEqual(self.detect(202, {"X-Amzn-Waf-Action": " Challenge "}, fixture(AWS_CHALLENGE)),
                         ("javascript_required", ("header_awswaf_challenge", "body_awswaf_challenge")))
        self.assertEqual(self.detect(405, {"x-amzn-waf-action": ["CAPTCHA"]}, fixture(AWS_CAPTCHA)),
                         ("captcha", ("body_captcha", "header_awswaf_captcha", "body_awswaf_captcha")))

    def test_datadome_server_header_alone_confirms(self):
        self.assertEqual(self.detect(403, {"Server": " DataDome "}, fixture(DD_DEVICE)),
                         ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")))
        self.assertEqual(self.detect(403, {"x-datadome": "PROTECTED"}, fixture(DD_CAPTCHA)),
                         ("captcha", ("body_captcha", "header_datadome", "body_datadome_captcha")))

    def test_aws_header_name_only_in_expose_headers_is_not_named(self):
        expose = {"access-control-expose-headers": "x-amzn-waf-action"}
        # The name sits in a value: a real page stays a page.
        self.assertEqual(self.detect(202, expose, fixture(REAL)), ("none", ()))
        # With the stub body the body still decides, but no header rule is named.
        self.assertEqual(self.detect(202, expose, fixture(AWS_CHALLENGE)),
                         ("javascript_required", ("body_awswaf_challenge",)))
        self.assertEqual(self.detect(405, dict(expose, **{"x-amz-waf": "captcha"}), fixture(AWS_CAPTCHA)),
                         ("captcha", ("body_captcha", "body_awswaf_captcha")))

    def test_aws_header_of_the_other_kind_is_not_named(self):
        self.assertEqual(self.detect(202, {"x-amzn-waf-action": "captcha"}, fixture(AWS_CHALLENGE)),
                         ("javascript_required", ("body_awswaf_challenge",)))
        self.assertEqual(self.detect(405, {"x-amzn-waf-action": "challenge"}, fixture(AWS_CAPTCHA)),
                         ("captcha", ("body_captcha", "body_awswaf_captcha")))

    def test_aws_header_never_decides_without_the_body(self):
        self.assertEqual(self.detect(202, {"x-amzn-waf-action": "challenge"}, ""), ("none", ()))
        self.assertEqual(self.detect(405, {"x-amzn-waf-action": "captcha"}, ""), ("none", ()))
        for status, value in ((200, "challenge"), (200, "captcha"), (405, "challenge"),
                              (202, "captcha"), (202, "challenge"), (405, "captcha")):
            with self.subTest(status=status, value=value):
                self.assertEqual(self.detect(status, {"x-amzn-waf-action": value}, fixture(REAL)),
                                 ("none", ()))

    def test_api_202_without_header_or_markers(self):
        self.assertEqual(self.detect(202, {"content-type": "application/json"},
                                     '{"status":"accepted","id":"42"}'), ("none", ()))

    def test_one_aws_body_marker_without_the_other(self):
        body = fixture(AWS_CHALLENGE)
        goku_only = body.replace("AwsWafIntegration", "AwsWafSdk")
        integration_only = body.replace("gokuProps", "pageProps")
        headers = vendor_headers(AWS_CHALLENGE)
        self.assertNotEqual(goku_only, body)
        self.assertNotEqual(integration_only, body)
        # Both together decide; either alone decides nothing, header or not.
        self.assertEqual(self.detect(202, headers, body)[0], "javascript_required")
        self.assertEqual(self.detect(202, headers, goku_only), ("none", ()))
        self.assertEqual(self.detect(202, headers, integration_only), ("none", ()))
        captcha = fixture(AWS_CAPTCHA)
        self.assertEqual(self.detect(405, vendor_headers(AWS_CAPTCHA),
                                     captcha.replace("gokuProps", "pageProps")),
                         ("none", ("body_captcha",)))

    def test_aws_body_off_its_status_is_ordinary(self):
        for status, expected in ((200, ("none", ())), (404, ("none", ())),
                                 (403, ("access_denied", ("status_403",)))):
            with self.subTest(body="challenge", status=status):
                self.assertEqual(self.detect(status, None, fixture(AWS_CHALLENGE)), expected)
        for status, expected in ((200, ("none", ("body_captcha",))), (404, ("none", ("body_captcha",))),
                                 (403, ("access_denied", ("body_captcha", "status_403")))):
            with self.subTest(body="captcha", status=status):
                self.assertEqual(self.detect(status, None, fixture(AWS_CAPTCHA)), expected)

    def test_each_aws_kind_only_on_its_own_status(self):
        self.assertEqual(self.detect(405, vendor_headers(AWS_CAPTCHA), fixture(AWS_CHALLENGE)),
                         ("none", ()))
        self.assertEqual(self.detect(202, vendor_headers(AWS_CHALLENGE), fixture(AWS_CAPTCHA)),
                         ("none", ("body_captcha",)))

    def test_cf_mitigated_still_outranks_aws(self):
        self.assertEqual(self.detect(202, {"cf-mitigated": "challenge"}, fixture(AWS_CHALLENGE)),
                         ("suspected", ("header_cf_mitigated",)))

    def test_datadome_body_off_403_is_not_datadome(self):
        self.assertEqual(self.detect(200, vendor_headers(DD_DEVICE), fixture(DD_DEVICE)),
                         ("none", ("body_captcha",)))
        self.assertEqual(self.detect(429, vendor_headers(DD_CAPTCHA), fixture(DD_CAPTCHA)),
                         ("rate_limited", ("body_captcha", "status_429")))

    def test_datadome_headers_and_cookie_never_decide(self):
        self.assertEqual(self.detect(403, vendor_headers(DD_DEVICE), fixture(REAL)),
                         ("access_denied", ("status_403",)))
        self.assertEqual(self.detect(200, vendor_headers("datadome_200_control"), fixture(REAL)),
                         ("none", ()))

    def test_datadome_unknown_rt_names_nothing(self):
        body = fixture(DD_DEVICE).replace("'rt':'i'", "'rt':'b'")
        self.assertIn("'rt':'b'", body)
        self.assertEqual(self.detect(403, vendor_headers(DD_DEVICE), body),
                         ("access_denied", ("body_captcha", "status_403")))

    def test_datadome_needs_both_object_and_host(self):
        no_host = fixture(DD_CAPTCHA).replace("captcha-delivery.com", "cdn.example")
        self.assertIn("var dd=", no_host)
        self.assertEqual(self.detect(403, vendor_headers(DD_CAPTCHA), no_host),
                         ("access_denied", ("status_403",)))
        no_object = fixture(DD_CAPTCHA).replace("var dd=", "var xx=")
        self.assertIn("captcha-delivery.com", no_object)
        self.assertEqual(self.detect(403, vendor_headers(DD_CAPTCHA), no_object),
                         ("access_denied", ("body_captcha", "status_403")))

    def test_datadome_spacing_and_double_quotes(self):
        spaced = fixture(DD_CAPTCHA).replace("var dd={'rt':'c'", 'var  dd = { "rt" : "c"')
        self.assertNotEqual(spaced, fixture(DD_CAPTCHA))
        self.assertEqual(self.detect(403, None, spaced),
                         ("captcha", ("body_captcha", "body_datadome_captcha")))

    def test_datadome_rt_only_inside_the_first_object(self):
        body = fixture(DD_CAPTCHA)
        # `rt` after the first object's closing brace is not the object's own.
        moved = body.replace("var dd={'rt':'c',", "var dd={'x':'y'};var ee={'rt':'c',")
        self.assertNotEqual(moved, body)
        self.assertEqual(self.detect(403, None, moved),
                         ("access_denied", ("body_captcha", "status_403")))
        # Only the first `var dd={` counts: a later object does not override it.
        second = body.replace("var dd={'rt':'c',", "var dd={'x':'y'};var dd={'rt':'c',")
        self.assertEqual(self.detect(403, None, second),
                         ("access_denied", ("body_captcha", "status_403")))

    def test_vendor_header_names_match_exactly(self):
        for headers in ({"x-amzn-waf-action-extra": "challenge"},
                        {"x-amzn-waf-actions": "challenge"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.detect(202, headers, fixture(AWS_CHALLENGE)),
                                 ("javascript_required", ("body_awswaf_challenge",)))
        for headers in ({"x-datadome-extra": "protected"}, {"server-timing": "datadome"},
                        {"x-datadome-cid": "protected", "x-server": "DataDome"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.detect(403, headers, fixture(DD_DEVICE)),
                                 ("suspected", ("body_captcha", "body_datadome_device_check")))

    def test_confirmed_captcha_widget_outranks_datadome(self):
        mixed = fixture("cf_jsd_turnstile_widget_200.html") + fixture(DD_DEVICE)
        self.assertEqual(self.detect(403, vendor_headers(DD_DEVICE), mixed),
                         ("captcha", ("body_captcha", "body_captcha_interactive")))

    def test_decisive_cf_body_outranks_datadome(self):
        cf_names = ("body_cf_challenges_host", "body_cf_chl_opt", "body_cf_chl",
                    "body_cf_challenge_platform", "body_just_a_moment",
                    "body_noindex_nofollow", "body_captcha")
        for name in (DD_CAPTCHA, DD_DEVICE):
            with self.subTest(fixture=name):
                mixed = fixture("cf_managed_interstitial_403.html") + fixture(name)
                self.assertEqual(self.detect(403, vendor_headers(name), mixed),
                                 ("suspected", cf_names))

    def test_datadome_rt_read_only_within_512_chars_of_the_opening(self):
        body = fixture(DD_CAPTCHA)
        self.assertIn("var dd={'rt':'c',", body)

        def padded(n):
            # `'rt':'c'` starts n + 7 chars after `{`, with no `}` before it.
            return body.replace("var dd={'rt':'c',", "var dd={'p':'" + "x" * n + "','rt':'c',")

        # Ends exactly at char 512 of the window: still read.
        self.assertEqual(self.detect(403, None, padded(497)),
                         ("captcha", ("body_captcha", "body_datadome_captcha")))
        # One char later it crosses the window edge; far later it is out of reach.
        for n in (498, 2000):
            with self.subTest(pad=n):
                self.assertEqual(self.detect(403, None, padded(n)),
                                 ("access_denied", ("body_captcha", "status_403")))

    def test_aws_captcha_needs_the_render_call_not_just_the_name(self):
        body = fixture(AWS_CHALLENGE) + "<script>CaptchaScript.init()</script>"
        self.assertEqual(self.detect(202, None, body),
                         ("javascript_required", ("body_awswaf_challenge",)))

    def test_datadome_host_is_case_insensitive(self):
        body = fixture(DD_CAPTCHA).replace("captcha-delivery.com", "Captcha-Delivery.COM")
        self.assertNotIn("captcha-delivery.com", body)
        self.assertEqual(self.detect(403, None, body),
                         ("captcha", ("body_captcha", "body_datadome_captcha")))

    def test_datadome_opening_whitespace_bounds(self):
        body = fixture(DD_CAPTCHA)
        opening = "var dd={"
        self.assertEqual(body.count(opening), 1)
        captcha = ("captcha", ("body_captcha", "body_datadome_captcha"))
        denied = ("access_denied", ("body_captcha", "status_403"))
        cases = (
            ("vardd={", denied),  # `var` needs a separator
            ("var\n\tdd={", captcha),  # tab and newline count
            ("var\r dd={", captcha),
            ("var" + " " * 16 + "dd={", captcha),
            ("var" + " " * 17 + "dd={", denied),
            ("var dd" + " " * 16 + "=" + " " * 16 + "{", captcha),
            ("var dd" + " " * 17 + "={", denied),
            ("var dd=" + " " * 17 + "{", denied),
            ("var dd\t=\n{", captcha),
        )
        for opening_variant, expected in cases:
            with self.subTest(opening=opening_variant):
                self.assertEqual(self.detect(403, None, body.replace(opening, opening_variant)),
                                 expected)

    def test_datadome_rt_value_is_one_letter_with_bounded_spacing(self):
        body = fixture(DD_CAPTCHA)
        rt = "'rt':'c'"
        self.assertEqual(body.count(rt), 1)
        captcha = ("captcha", ("body_captcha", "body_datadome_captcha"))
        denied = ("access_denied", ("body_captcha", "status_403"))
        cases = (
            ("'rt':'ca'", denied),
            ("'rt'" + " " * 16 + ":" + " " * 16 + "'c'", captcha),
            ("'rt'" + " " * 17 + ":'c'", denied),
            ("'rt':" + " " * 17 + "'c'", denied),
        )
        for variant, expected in cases:
            with self.subTest(rt=variant):
                self.assertEqual(self.detect(403, None, body.replace(rt, variant)), expected)

    def test_datadome_outranks_qrator_loader(self):
        body = fixture("qrator_loader_401.html") + fixture(DD_CAPTCHA)
        self.assertEqual(self.detect(403, None, body),
                         ("captcha", ("body_captcha", "body_datadome_captcha")))

    def test_vendor_verdict_keeps_cf_body_names(self):
        body = (fixture(DD_CAPTCHA)
                + "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/x.js'></script>")
        self.assertEqual(self.detect(403, None, body),
                         ("captcha", ("body_cf_challenge_platform", "body_captcha",
                                      "body_datadome_captcha")))

    def test_pathological_datadome_body_is_linear(self):
        result = subprocess.run([sys.executable, "-c", _PATHOLOGICAL_DD, str(PROBE_PATH)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(float(result.stdout.strip()), 2.0)


if __name__ == "__main__":
    unittest.main()
