#!/usr/bin/env python3
"""Normalize one provider fetch into the M2 one-line JSON contract.

Only Python's standard library is imported at module load time. Provider
packages are imported lazily by their adapters inside the corresponding image.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import html as html_module
import json
import os
import re
import resource
import selectors
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.error import HTTPError
from urllib.parse import unquote, urlencode, urljoin, urlparse, urlunparse
from urllib.request import ProxyHandler, Request, build_opener
from urllib.request import urlopen as _stdlib_urlopen
from weakref import WeakSet
from xml.etree import ElementTree


PROVIDERS = frozenset(
    {"curl", "curl_cffi", "primp", "playwright", "patchright", "camoufox",
     "pydoll", "scrapling", "wayback", "rss"}
)


class _Deadline:
    """Shared remaining budget; None end keeps historical adapter timeouts."""

    __slots__ = ("end", "clock")

    def __init__(self, start: float, budget_ms: int | None, clock):
        self.clock = clock
        self.end = None if budget_ms is None else start + budget_ms / 1000.0

    def remaining_s(self) -> float:
        left = self.end - self.clock()
        if left <= 0:
            raise TimeoutError("budget exceeded")
        return left


_DEADLINE: _Deadline | None = None


def _bound_timeout_s(default: float) -> float:
    deadline = _DEADLINE
    if deadline is None or deadline.end is None:
        return default
    return min(default, deadline.remaining_s())


def _bound_timeout_ms(default: int) -> int:
    deadline = _DEADLINE
    if deadline is None or deadline.end is None:
        return default
    return max(1, min(default, int(deadline.remaining_s() * 1000)))


_INERT_TAGS = frozenset({"script", "style", "template"})
_BREAK_TAGS = frozenset({"br", "hr"})
_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "body", "caption",
    "dd", "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hgroup", "html", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    "legend", "summary", "menu",
})


_DECIMAL_CHARREF = re.compile(r"&#([0-9]+)(;?)")


def _clip_oversized_charrefs(text: str) -> str:
    """Keep decimal references safe for unescape's integer conversion."""
    def replace(match: re.Match[str]) -> str:
        # The integer digit limit includes leading zeros. Strip them even
        # when the value fits Unicode; eight significant digits never fit.
        digits = match.group(1).lstrip("0") or "0"
        if len(digits) >= 8:
            return "\ufffd"
        return "&#" + digits + match.group(2)

    return _DECIMAL_CHARREF.sub(replace, text)


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _INERT_TAGS:
            self._skip += 1
        elif self._skip == 0 and tag in _BREAK_TAGS | _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag):
        if self._skip and tag in _INERT_TAGS:
            self._skip -= 1
        elif self._skip == 0 and tag in _BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data):
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def html_to_text(body: str) -> str:
    parser = _VisibleText()
    parser.feed(_clip_oversized_charrefs(body))
    parser.close()
    return parser.text()


_captured_proxy: str | None = None


def urlopen(url, timeout=120):
    timeout = _bound_timeout_s(timeout)
    proxy = _proxy_url()
    if proxy:
        return build_opener(ProxyHandler({"http": proxy, "https": proxy})).open(url, timeout=timeout)
    return _stdlib_urlopen(url, timeout=timeout)


def _proxy_url() -> str:
    if _captured_proxy is None:
        return os.environ.get("ABG_PROXY", "")
    return _captured_proxy


# A solved challenge travels as the browser's cookies and User-Agent: curl_cffi
# replays them (ABG_SESSION, JSON), browsers report them (ABG_SESSION_EXPORT=1).
# Measured 2026-10-09: rbc.ru (Qrator) and bizprofile.net (cf_clearance) then
# answer curl_cffi with the real page. The values never reach argv or logs.
SESSION_MAX_COOKIES = 64
SESSION_MAX_REDIRECTS = 10


def _valid_client_hints(ch: Any) -> bool:
    if not isinstance(ch, dict) or set(ch) != {"brands", "mobile", "platform"}:
        return False
    brands, mobile, platform = ch["brands"], ch["mobile"], ch["platform"]
    return (isinstance(mobile, bool)
            and isinstance(platform, str) and re.fullmatch(r"[ -~]{0,32}", platform) is not None
            and isinstance(brands, list) and 1 <= len(brands) <= 10
            and all(isinstance(item, dict) and set(item) == {"brand", "version"}
                    and all(isinstance(text, str) and re.fullmatch(r"[ -~]{1,64}", text)
                            for text in item.values())
                    for item in brands))


def _session_in() -> dict[str, Any] | None:
    raw = os.environ.get("ABG_SESSION")
    if not raw:
        return None
    try:
        value = json.loads(raw)
        ua, cookies = value["ua"], value["cookies"]
        if not isinstance(ua, str) or not ua or not isinstance(cookies, list):
            return None
        jar = [(c["name"], c["value"], c.get("domain", ""), c.get("path") or "/")
               for c in cookies[:SESSION_MAX_COOKIES]
               if isinstance(c["name"], str) and isinstance(c["value"], str)
               and isinstance(c.get("domain", ""), str) and isinstance(c.get("path") or "/", str)]
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not jar:
        return None
    session = {"ua": ua, "cookies": jar}
    ch = value.get("ch")
    if _valid_client_hints(ch):
        session["ch"] = ch
    return session


def _cookie_domain(domain: str, host: str) -> str:
    """The browser's own Domain when it covers host, else host itself."""
    bare = domain.lstrip(".").lower()
    if bare and (host == bare or host.endswith("." + bare)):
        return domain
    return host


def _exporting_session() -> bool:
    return os.environ.get("ABG_SESSION_EXPORT") == "1"


def _browser_session(context: Any, page: Any, url: str,
                     final_url: str) -> dict[str, Any] | None:
    # Cookies of a page reached by redirect to another host belong to that
    # host; they must never be filed under the one requested.
    final_host = urlparse(final_url).hostname
    if final_host != urlparse(url).hostname:
        return None
    try:
        cookies = context.cookies(url)
        ua_page = page
        if ua_page is None:
            ua_page = context.pages[0] if context.pages else None
        ua = ua_page.evaluate("navigator.userAgent") if ua_page is not None else None
    except Exception:
        return None
    if not cookies or not isinstance(ua, str) or not ua:
        return None
    session = {"ua": ua, "cookies": [{"name": c["name"], "value": c["value"],
                                     "domain": c.get("domain") or "", "path": c.get("path") or "/"}
                                    for c in cookies[:SESSION_MAX_COOKIES]]}
    try:
        if page is None:
            # Scrapling can leave an about:blank page without userAgentData.
            page = next((candidate for candidate in reversed(context.pages)
                         if urlparse(getattr(candidate, "url", "")).hostname == final_host), None)
        if page is not None:
            ch = page.evaluate("""() => {
                const data = navigator.userAgentData;
                if (!data) return null;
                const {brands, mobile, platform} = data;
                return {brands, mobile, platform};
            }""")
            if _valid_client_hints(ch):
                session["ch"] = ch
    except Exception:
        # A failed hint read still leaves a usable browser session.
        pass
    return session


def _client_hint_headers(ua: str, ch: dict[str, Any] | None) -> dict[str, str | None]:
    if ch is None:
        chrome = re.search(r"Chrome/([0-9]+)", ua)
        if chrome is None:
            # None removes curl_cffi's default impersonation headers.
            return {"Sec-Ch-Ua": None, "Sec-Ch-Ua-Mobile": None, "Sec-Ch-Ua-Platform": None}
        major = chrome.group(1)
        platforms = (("Windows", "Windows"), ("Android", "Android"), ("Macintosh", "macOS"),
                     ("Mac OS X", "macOS"), ("CrOS", "Chrome OS"), ("Linux", "Linux"))
        ch = {
            "brands": [{"brand": "Chromium", "version": major},
                       {"brand": "Not.A/Brand", "version": "24"},
                       {"brand": "Google Chrome", "version": major}],
            "mobile": "Mobile" in ua,
            "platform": next((name for token, name in platforms if token in ua), "Unknown"),
        }

    def quoted(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    return {
        "Sec-Ch-Ua": ", ".join(f'{quoted(item["brand"])};v={quoted(item["version"])}'
                               for item in ch["brands"]),
        "Sec-Ch-Ua-Mobile": "?1" if ch["mobile"] else "?0",
        "Sec-Ch-Ua-Platform": quoted(ch["platform"]),
    }


def playwright_proxy(url: str) -> dict[str, str]:
    """ProxySettings для playwright/patchright/camoufox: креды отдельно от server."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    # hostname отдаёт IPv6 без скобок; без них "http://fd00::1:8080" разберётся
    # как хост fd00 с мусором, и прокси молча окажется другим.
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    scheme = "socks5" if parsed.scheme == "socks5h" else parsed.scheme
    settings = {
        "server": urlunparse((scheme, netloc, parsed.path, parsed.params,
                              parsed.query, parsed.fragment)),
    }
    if parsed.username is not None:
        settings["username"] = unquote(parsed.username)
    if parsed.password is not None:
        settings["password"] = unquote(parsed.password)
    return settings


def pydoll_proxy_flag(url: str) -> str:
    """--proxy-server= с кредами внутри: их вырезает и применяет сам pydoll."""
    return "--proxy-server=" + url


# Схема — любая: измерено, что curl печатает URL прокси в stderr и для socks5,
# а пароль от socks-прокси утекает ровно так же, как от http.
_USERINFO_URL = re.compile(r"([a-z][a-z0-9+.\-]*://)([^/@\s'\"]+)@", re.I)


def redact(text: str) -> str:
    """Убирает userinfo из URL и пароль текущего прокси из текста.

    Сначала снимается точный userinfo текущего прокси (пароль может содержать
    «@»), затем любые userinfo по регулярке, и только потом голый пароль:
    иначе пароль вроде «%2F» испортил бы «://» и регулярка пропустила бы URL.
    """
    try:
        parts = urlparse(_proxy_url())
        password = parts.password
        userinfo = parts.netloc.rpartition("@")[0]
    except ValueError:
        password, userinfo = None, ""
    if userinfo:
        for form in (userinfo, unquote(userinfo)):
            text = text.replace(form + "@", "***@")
    text = _USERINFO_URL.sub(r"\1***@", text)
    if password:
        for form in (password, unquote(password)):
            if len(form) >= 3:
                text = text.replace(form, "***")
    return text


def _live_rss_kb() -> int:
    total = 0
    try:
        entries = os.scandir("/proc")
    except OSError:
        return 0
    with entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                with open(f"/proc/{entry.name}/status", encoding="ascii") as stream:
                    for line in stream:
                        if line.startswith("VmRSS:"):
                            total += int(line.split()[1])
                            break
            except (OSError, ValueError):
                pass
    return total


class _RssMonitor:
    def __init__(self) -> None:
        self.peak_kb = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._stop.is_set():
            self.peak_kb = max(self.peak_kb, _live_rss_kb())
            self._stop.wait(0.01)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> float:
        self._stop.set()
        self._thread.join()
        self.peak_kb = max(self.peak_kb, _live_rss_kb())
        return round(self.peak_kb / 1024, 3)


def _version(package: str) -> str:
    try:
        from importlib.metadata import version

        return version(package)
    except Exception:
        return "unknown"


def _title(body: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title\s*>", body, re.I | re.S)
    if not match:
        return ""
    title = _clip_oversized_charrefs(match.group(1))
    return html_module.unescape(re.sub(r"\s+", " ", title)).strip()


# A decision must not hang on the FIRST <title> in the file: a commented-out or
# scripted one wins over the real one, and a forum post quoting a block page
# would be read as a block page. _title() itself stays untouched — it feeds the
# output field, and changing it would change the probe's output contract.
_INERT_MARKUP = re.compile(
    r"<!--.*?-->|<script\b.*?</script\s*>|<template\b.*?</template\s*>",
    re.I | re.S,
)


def _decisive_title(body: str) -> str:
    """Title used for RULE decisions: comments, scripts and templates removed."""
    return _title(_INERT_MARKUP.sub(" ", body))


# Where every rule comes from, machine-readable on purpose: "fixture:<name>"
# means the rule was seen in that real body under tests/fixtures/, "assumed"
# means it was never measured. A comment would be deleted without anyone
# noticing; flipping a value here has to be written by hand and shows up in the
# diff. Tests enforce two things: the named fixture exists, and an "assumed"
# rule never decides a verdict on its own.
CF_INTERSTITIAL = "fixture:cf_interstitial_200body_403.html"
ASSUMED = "assumed"
RULE_PROVENANCE = {
    "header_cf_mitigated": "measured:bizprofile.net 403, 2026-09-06",
    "body_cf_challenges_host": CF_INTERSTITIAL,
    "body_cf_chl_opt": CF_INTERSTITIAL,
    "body_cf_chl": CF_INTERSTITIAL,
    "body_cf_challenge_platform": CF_INTERSTITIAL,
    "body_just_a_moment": CF_INTERSTITIAL,
    "body_noindex_nofollow": CF_INTERSTITIAL,
    "body_captcha": ASSUMED,
    "body_captcha_interactive": ASSUMED,
    "body_qrator_loader": "fixture:qrator_loader_401.html",
    "body_perimeterx_block": "fixture:perimeterx_block_429.html",
    "body_akamai_denied": "fixture:akamai_access_denied_403.html",
    "header_awswaf_challenge": "fixture:awswaf_challenge_202.html",
    "header_awswaf_captcha": "fixture:awswaf_captcha_405.html",
    "body_awswaf_challenge": "fixture:awswaf_challenge_202.html",
    "body_awswaf_captcha": "fixture:awswaf_captcha_405.html",
    "header_datadome": "fixture:datadome_device_check_403.html",
    "body_datadome_device_check": "fixture:datadome_device_check_403.html",
    "body_datadome_captcha": "fixture:datadome_captcha_403.html",
    "status_403": "protocol:HTTP 403",
    "status_429": "protocol:HTTP 429",
}

# A solved challenge redirects to `?__cf_chl_tk=...`; third-party iframes on
# the real page (ads) then carry that address percent-encoded in their own
# query. The encoded token names where the page came from, not a challenge.
_ENCODED_CF_TOKEN = re.compile(r"%(?:3f|26)__cf_chl_\w*tk%3d", re.IGNORECASE)


def _drop_encoded_cf_tokens(text: str) -> str:
    return _ENCODED_CF_TOKEN.sub("%3F", text)


# Title "just a moment" is enough on its own. The other four needles need two
# distinct body hits (title counts). noindex,nofollow is supporting only: it
# also appears on ordinary pages.
_BODY_RULES = (
    ("body_cf_challenges_host", "challenges.cloudflare.com"),
    ("body_cf_chl_opt", "cf_chl_opt"),
    ("body_cf_chl", "__cf_chl"),
    ("body_cf_challenge_platform", "/cdn-cgi/challenge-platform"),
    ("body_just_a_moment", "just a moment"),
)
_SUPPORTING_BODY_RULES = (
    ("body_noindex_nofollow", "noindex,nofollow"),
)
# No live captcha body has been measured. The attribute rule is kept, but the
# captcha verdict requires an independent challenge signal; the word alone
# is not enough.
_CAPTCHA_ATTR = re.compile(
    r'(?:src|class|id|name)\s*=\s*["\'][^"\']*captcha',
    re.I,
)
# Qrator answers 401 with an empty page whose only content is its loader
# script; the script sets a cookie and reloads to the real page (rbc.ru,
# 2026-10-09). The passed page carries no `/__qrator/` reference. Only a real
# <script src> counts: data-src, script strings and <template> never run.
class _QratorLoader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found = False
        self._template_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self._template_depth += 1
        elif tag == "script" and not self._template_depth:
            src = dict(reversed(attrs)).get("src") or ""
            if src.strip().startswith("/__qrator/"):
                self.found = True

    def handle_startendtag(self, tag, attrs):
        # HTML ignores the self-closing slash on non-void elements.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "template" and self._template_depth:
            self._template_depth -= 1


def _has_qrator_loader(text: str) -> bool:
    parser = _QratorLoader()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    return parser.found


# PerimeterX answers curl_cffi with 429 and its block page, while a browser
# gets the real page at once (wayfair.com, 2026-10-09): the 429 is bot
# detection, not a rate limit. Both the block title and the PX app id are
# required; PX-protected pages carry `_pxAppId` on every ordinary page too.
# Only a refusal status counts, and the id only inside a live <script>: an
# article quoting both at 200 is content, not a block.
_PX_BLOCK_TITLE = "access to this page has been denied"
_PX_APP_ID = "window._pxappid"
_PX_STATUSES = frozenset({403, 429})
# Script types a browser executes (WHATWG JavaScript MIME essences, plus an
# absent type and "module"); JSON and other data blocks never run.
_JS_SCRIPT_TYPES = frozenset({
    "", "module", "application/ecmascript", "application/javascript",
    "application/x-ecmascript", "application/x-javascript", "text/ecmascript",
    "text/javascript", "text/javascript1.0", "text/javascript1.1",
    "text/javascript1.2", "text/javascript1.3", "text/javascript1.4",
    "text/javascript1.5", "text/jscript", "text/livescript",
    "text/x-ecmascript", "text/x-javascript",
})


class _LiveScripts(HTMLParser):
    """Inline script text that runs: comments and <template> (nested too) never do."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []
        self._template_depth = 0
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self._template_depth += 1
        elif tag == "script":
            attributes = dict(reversed(attrs))
            kind = (attributes.get("type") or "").partition(";")[0].strip().lower()
            # With src the browser runs the fetched file, not the inline text.
            runs = kind in _JS_SCRIPT_TYPES and attributes.get("src") is None
            self._in_script = runs and not self._template_depth

    def handle_startendtag(self, tag, attrs):
        # HTML ignores the self-closing slash on non-void elements; <script/>
        # still opens raw script text, which HTMLParser only enters on <script>.
        self.handle_starttag(tag, attrs)
        if tag == "script":
            self.set_cdata_mode("script")

    def handle_endtag(self, tag):
        if tag == "template" and self._template_depth:
            self._template_depth -= 1
        elif tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.texts.append(data)


def _has_px_app_id(text: str) -> bool:
    parser = _LiveScripts()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    return any(_PX_APP_ID in script.lower() for script in parser.texts)
# Akamai's edge "Access Denied" is a verdict on the address: both browsers got
# the same 403 on homedepot.com and cnbc.com, a proxy got 200 on cnbc.com
# (2026-10-09). The reference link is entity-encoded in the body.
_AKAMAI_DENIED_TITLE = "access denied"
_AKAMAI_ERROR_HOST = "errors.edgesuite.net"


_CAPTCHA_WIDGET_CLASSES = frozenset({"g-recaptcha", "h-captcha", "cf-turnstile"})
_SPECIAL_URL_SCHEMES = frozenset({"http", "https", "ws", "wss", "ftp", "file"})


def _header_value(raw: Any) -> str:
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    return str(raw)


def _normalize_headers(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return None
    items = raw.items() if hasattr(raw, "items") else dict(raw).items()
    folded: dict[str, str] = {}
    for key, value in items:
        folded[str(key).lower()] = _header_value(value)
    return folded


def _needle_not_followed(text: str, needle: str, suffix: str) -> bool:
    """True when needle occurs in text without being immediately followed by suffix."""
    start = 0
    while True:
        pos = text.find(needle, start)
        if pos == -1:
            return False
        after = pos + len(needle)
        if text[after:after + len(suffix)].lower() != suffix.lower():
            return True
        start = after


# AWS WAF serves its challenge only as 202 and its CAPTCHA only as 405
# (5 of 5 measured, 2026-12-01; AWS WAF docs "CAPTCHA and Challenge actions").
_AWSWAF_STATUS = {"challenge": 202, "captcha": 405}
# DataDome: `rt` is read only from the first `var dd={` and a bounded window
# after it. A `[^}]*?` search across the body is quadratic on repeated
# unclosed openings (1.3 MB took over 120 s); this stays linear.
_DD_OPEN = re.compile(r"var[ \t\r\n]{1,16}dd[ \t\r\n]{0,16}=[ \t\r\n]{0,16}\{")
_DD_RT = re.compile(r"['\"]rt['\"][ \t\r\n]{0,16}:[ \t\r\n]{0,16}['\"]([a-z])['\"]")
_DD_WINDOW = 512
_DD_RULES = {"i": "body_datadome_device_check", "c": "body_datadome_captcha"}


def _vendor_rules(status, folded, text) -> tuple[str | None, list[str]]:
    """AWS WAF and DataDome stubs: the body decides, headers only confirm it.

    Headers never decide alone: scrapling may hand over the first response's
    headers, and DataDome cookies also come with real pages.
    """
    def header(name: str) -> str | None:
        if folded is None or name not in folded:
            return None
        return _header_value(folded[name]).strip().lower()

    names: list[str] = []
    if "gokuProps" in text and "AwsWafIntegration" in text:
        kind = "captcha" if "CaptchaScript.renderCaptcha" in text else "challenge"
        if status == _AWSWAF_STATUS[kind]:
            if header("x-amzn-waf-action") == kind:
                names.append("header_awswaf_" + kind)
            names.append("body_awswaf_" + kind)
    if status == 403 and "captcha-delivery.com" in text.lower():
        rt = ""
        opening = _DD_OPEN.search(text)
        if opening is not None:
            window = text[opening.end():opening.end() + _DD_WINDOW].partition("}")[0]
            match = _DD_RT.search(window)
            rt = match.group(1) if match else ""
        rule = _DD_RULES.get(rt)
        if rule is not None:
            if header("x-datadome") == "protected" or header("server") == "datadome":
                names.append("header_datadome")
            names.append(rule)
    if "body_awswaf_captcha" in names or "body_datadome_captcha" in names:
        return "captcha", names
    if "body_awswaf_challenge" in names:
        return "javascript_required", names
    if "body_datadome_device_check" in names:
        return "suspected", names
    return None, names


def detect_challenge(status, headers, body) -> tuple[str, tuple[str, ...]]:
    """Return (challenge type, names of rules that fired). Pure: no I/O."""
    text = body if isinstance(body, str) else body.decode("utf-8", "replace")
    text = _drop_encoded_cf_tokens(_clip_oversized_charrefs(text))
    lowered = text.lower()

    header_names: list[str] = []
    header_verdict: str | None = None
    folded = None
    if headers is not None:
        folded = {str(key).lower(): value for key, value in headers.items()}
        if "cf-mitigated" in folded:
            value = _header_value(folded["cf-mitigated"]).lower()
            header_names.append("header_cf_mitigated")
            if "interactive" in value:
                header_verdict = "interactive"
            else:
                header_verdict = "suspected"

    body_names: list[str] = []
    for name, needle in _BODY_RULES:
        haystack = _decisive_title(text).lower() if name == "body_just_a_moment" else lowered
        if name == "body_cf_challenge_platform":
            if _needle_not_followed(haystack, needle, "/scripts/jsd/"):
                body_names.append(name)
        elif name == "body_cf_challenges_host":
            if _needle_not_followed(haystack, needle, "/turnstile/v0/api.js"):
                body_names.append(name)
        elif needle in haystack:
            body_names.append(name)
    if body_names:
        for name, needle in _SUPPORTING_BODY_RULES:
            if needle in lowered:
                body_names.append(name)

    decisive_body = [name for name, _ in _BODY_RULES if name in body_names]
    body_enough = "body_just_a_moment" in body_names or len(decisive_body) >= 2

    # Widget markup is assumed evidence. Parse attributes so prose, comments
    # and script strings do not masquerade as widgets. Invisible v3 scripts
    # (render=<site key>) and grecaptcha.ready/execute calls are not interactive evidence.
    class InteractiveCaptcha(HTMLParser):
        found = False
        template_depth = 0

        def handle_starttag(self, tag, attrs):
            if tag == "template":
                self.template_depth += 1
            if self.template_depth:
                return
            # HTML keeps the first duplicate attribute and replaces NUL in values.
            attributes = {
                name: value.replace("\x00", "\ufffd") if value is not None else None
                for name, value in reversed(attrs)
            }
            classes = [token for token in re.split(r"[ \t\n\f\r]+", attributes.get("class") or "") if token]
            if "data-sitekey" in attributes or _CAPTCHA_WIDGET_CLASSES.intersection(classes):
                self.found = True
            if tag == "script":
                # WHATWG URL input cleanup precedes fragment/query parsing.
                src = re.sub(r"[\t\n\r]", "", attributes.get("src") or "")
                src = src.strip("".join(chr(codepoint) for codepoint in range(0x21)))
                scheme = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", src)
                if scheme is None or scheme.group(1).lower() in _SPECIAL_URL_SCHEMES:
                    src = src.replace("\\", "/")
                src = src.partition("#")[0]
                path, _, query = src.partition("?")
                render_values = [
                    part.partition("=")[2] for part in query.split("&")
                    if part.startswith("render=")
                ]
                if (path == "recaptcha/api.js" or path.endswith("/recaptcha/api.js")) and (
                    not render_values or "explicit" in render_values
                ):
                    self.found = True

        def handle_startendtag(self, tag, attrs):
            # HTML ignores the self-closing slash on non-void elements.
            self.handle_starttag(tag, attrs)

        def handle_endtag(self, tag):
            if tag == "template" and self.template_depth:
                self.template_depth -= 1

    widget = InteractiveCaptcha(convert_charrefs=False)
    widget.feed(text)
    # CF body markers still win: the live interstitial remains suspected.
    captcha_names: list[str] = []
    if _CAPTCHA_ATTR.search(text):
        captcha_names.append("body_captcha")
    if widget.found:
        captcha_names.append("body_captcha_interactive")
    captcha_confirmed = bool(decisive_body or status in (403, 429))

    status_names: list[str] = []
    status_verdict: str | None = None
    if status == 429:
        status_names.append("status_429")
        status_verdict = "rate_limited"
    elif status == 403:
        status_names.append("status_403")
        status_verdict = "access_denied"

    if header_verdict is not None:
        return header_verdict, tuple(header_names + body_names + captcha_names)
    if body_enough:
        return "suspected", tuple(body_names + captcha_names)
    if "body_captcha_interactive" in captcha_names and captcha_confirmed:
        return "captcha", tuple(body_names + captcha_names)
    vendor_verdict, vendor_names = _vendor_rules(status, folded, text)
    if vendor_verdict is not None:
        return vendor_verdict, tuple(body_names + captcha_names + vendor_names)
    if _has_qrator_loader(text):
        return "javascript_required", tuple(body_names + captcha_names + ["body_qrator_loader"])
    title = _decisive_title(text).lower()
    if status in _PX_STATUSES and title == _PX_BLOCK_TITLE and _has_px_app_id(text):
        return "suspected", tuple(body_names + captcha_names + ["body_perimeterx_block"])
    if (status == 403 and title == _AKAMAI_DENIED_TITLE
            and _AKAMAI_ERROR_HOST in html_module.unescape(lowered)):
        return "ip_blocked", tuple(body_names + captcha_names + ["body_akamai_denied"])
    if status_verdict is not None:
        return status_verdict, tuple(body_names + captcha_names + status_names)
    return "none", tuple(body_names + captcha_names)


def _metrics() -> tuple[int, float]:
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_ms = round(
        (own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime) * 1000
    )
    # A fresh container's cgroup CPU counter includes running browser and Xvfb
    # descendants, which RUSAGE_CHILDREN does not expose until they are reaped.
    try:
        with open("/sys/fs/cgroup/cpu.stat", encoding="ascii") as stream:
            for line in stream:
                key, _, value = line.partition(" ")
                if key == "usage_usec":
                    cpu_ms = round(int(value) / 1000)
                    break
    except (OSError, ValueError):
        pass
    # memory.peak includes page cache, so it is not RSS. Sum live process RSS
    # from /proc and retain ru_maxrss for the probe itself and reaped children.
    live_rss_kb = _live_rss_kb()
    peak_mb = max(live_rss_kb, own.ru_maxrss, children.ru_maxrss) / 1024
    return cpu_ms, round(peak_mb, 3)


def parse_wayback(payload: dict) -> tuple[str, str] | None:
    """Return (snapshot URL, UTC timestamp), or None when no closest exists."""
    if not isinstance(payload, dict):
        raise ValueError("Wayback payload must be an object")
    snapshots = payload.get("archived_snapshots", {})
    if not isinstance(snapshots, dict):
        raise ValueError("archived_snapshots must be an object")
    if not snapshots or "closest" not in snapshots:
        return None
    closest = snapshots["closest"]
    if not isinstance(closest, dict) or any(
        not isinstance(closest.get(key), str) or not closest[key]
        for key in ("url", "timestamp")
    ):
        raise ValueError("closest requires a snapshot URL and timestamp")
    return closest["url"], closest["timestamp"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _age_hours(published: datetime, now: datetime) -> float:
    # A future source date can reflect clock skew; elapsed age cannot be negative.
    return max(0.0, (now - published).total_seconds() / 3600)


# Measured 07.09.2026 on lowendtalk.com/categories/offers/feed.rss: the library
# default "Python-urllib/3.14" is refused with 403, while curl and a browser
# string get 200. An entrance that introduces itself as a script is turned away
# before anything else about it matters.
ENTRANCE_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36"
)


def _fetch_entrance(url: str) -> dict[str, Any]:
    request = Request(url, headers={"User-Agent": ENTRANCE_USER_AGENT})
    try:
        response = urlopen(request, timeout=120)
    except HTTPError as exc:
        # HTTP refusals are measured responses, including their detector evidence.
        response = exc
    with response:
        return _result(response.status, response.geturl(), response.read(), 0,
                       headers=_normalize_headers(response.headers))


class WaybackAdapter:
    version = "stdlib-" + sys.version.split()[0]

    def start(self) -> None:
        self.now = _utcnow()

    def navigate(self, url: str) -> dict[str, Any]:
        discovery = _fetch_entrance("https://archive.org/wayback/available?" + urlencode({"url": url}))
        if discovery["status"] >= 400:
            return discovery
        snapshot = parse_wayback(json.loads(discovery["body"]))
        if snapshot is None:
            missing = _result(discovery["status"], discovery["final_url"], b"", 0)
            missing["err"] = "content_missing"
            return missing
        snapshot_url, timestamp = snapshot
        if not re.fullmatch(r"[0-9]{14}", timestamp):
            raise ValueError("invalid Wayback timestamp")
        published = datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        response = _fetch_entrance(snapshot_url)
        response["entrance_age_hours"] = _age_hours(published, self.now)
        return response

    def close(self) -> None:
        pass


class RssAdapter:
    version = "stdlib-" + sys.version.split()[0]

    def start(self) -> None:
        self.now = _utcnow()

    def navigate(self, url: str) -> dict[str, Any]:
        response = _fetch_entrance(url)
        if response["status"] >= 400:
            return response
        root = ElementTree.fromstring(response["body"])
        dates = []
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] != "pubDate" or not element.text:
                continue
            try:
                published = parsedate_to_datetime(element.text.strip())
            except (TypeError, ValueError, OverflowError):
                continue
            # An absent timezone does not establish a UTC publication instant.
            if published.tzinfo is not None:
                dates.append(published)
        response["entrance_age_hours"] = _age_hours(max(dates), self.now) if dates else None
        return response

    def close(self) -> None:
        pass


def _curl_env() -> dict[str, str]:
    env = {}
    for key, value in os.environ.items():
        name = key.upper()
        if name == "NO_PROXY" or not name.endswith("_PROXY"):
            env[key] = value
    return env


class CurlAdapter:
    version = "unknown"

    def start(self) -> None:
        completed = subprocess.run(
            ["curl", "--version"], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=False, env=_curl_env(),
        )
        if completed.stdout:
            self.version = completed.stdout.split()[1]

    def navigate(self, url: str) -> dict[str, Any]:
        marker = "\nABG_CURL_META:"
        command = [
                "curl", "-L", "--cookie", "", "--silent", "--show-error", "--compressed",
                "--output", "-", "--write-out",
                marker + "%{http_code}\t%{url_effective}\t%{num_redirects}\t%{header_json}",
        ]
        if _DEADLINE is not None and _DEADLINE.end is not None:
            command.extend(["--max-time", str(_DEADLINE.remaining_s())])
        run_kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, env=_curl_env())
        proxy = _proxy_url()
        if proxy:
            escaped = proxy.replace("\\", "\\\\").replace('"', '\\"')
            escaped = escaped.replace("\r", "\\r").replace("\n", "\\n")
            command.extend(["--config", "-"])
            run_kwargs["input"] = f'proxy = "{escaped}"\n'.encode()
        command.append(url)
        completed = subprocess.run(command, **run_kwargs)
        raw_body, separator, raw_meta = completed.stdout.rpartition(marker.encode())
        if completed.returncode or not separator:
            detail = completed.stderr.decode("utf-8", "replace").strip()
            if completed.returncode == 28:
                raise TimeoutError(detail or "curl timed out")
            raise RuntimeError(detail or f"curl exited {completed.returncode}")
        status, final_url, redirects, header_json = raw_meta.decode("utf-8", "replace").split("\t", 3)
        header_map = _normalize_headers(json.loads(header_json))
        return _result(int(status), final_url, raw_body, int(redirects), headers=header_map)

    def close(self) -> None:
        pass


class CurlCffiAdapter:
    version = "unknown"

    def start(self) -> None:
        self.version = _version("curl_cffi")

    def navigate(self, url: str) -> dict[str, Any]:
        from curl_cffi import requests

        kwargs = dict(impersonate="chrome", allow_redirects=True, timeout=_bound_timeout_s(120))
        proxy = _proxy_url()
        if proxy:
            kwargs["proxy"] = proxy
        session = _session_in()
        if session is not None:
            # The replayed cookies keep no Secure flag or domain, so redirects
            # are followed by hand and only to https on the same host; any
            # other hop ends the replay at its 3xx.
            ua = session["ua"]
            kwargs.update(headers={"User-Agent": ua, **_client_hint_headers(ua, session.get("ch"))},
                          allow_redirects=False)
        # One client for the whole replay, so cookies set on a redirect reach
        # the next hop as they would in a browser.
        client = None
        if session is not None:
            client = requests.Session()
            host = urlparse(url).hostname or ""
            # The original Domain and Path let a later Set-Cookie replace the
            # value instead of adding a second cookie of the same name.
            for name, value, domain, path in session["cookies"]:
                client.cookies.set(name, value, domain=_cookie_domain(domain, host),
                                   path=path if path.startswith("/") else "/")
        try:
            get = client.get if client is not None else requests.get
            response = get(url, **kwargs)
            hops = len(response.history)
            while (session is not None and hops < SESSION_MAX_REDIRECTS
                   and response.status_code in (301, 302, 303, 307, 308)):
                target = urljoin(str(response.url), _header_value(
                    _normalize_headers(response.headers).get("location", "")))
                parsed = urlparse(target)
                if parsed.scheme != "https" or parsed.hostname != urlparse(url).hostname:
                    # Leaving the host ends the replay; fetch as if there were
                    # no session, so the ladder sees the ordinary answer.
                    kwargs.pop("headers")
                    kwargs.update(allow_redirects=True, timeout=_bound_timeout_s(120))
                    response = requests.get(url, **kwargs)
                    hops = len(response.history)
                    break
                kwargs["timeout"] = _bound_timeout_s(120)
                response = get(target, **kwargs)
                hops += 1
        except Exception as exc:
            if any(cls.__name__ == "Timeout" and cls.__module__ == "curl_cffi.requests.exceptions"
                   for cls in type(exc).__mro__):
                raise TimeoutError("curl_cffi request timed out") from exc
            raise
        finally:
            if client is not None:
                client.close()
        return _result(
            response.status_code, str(response.url), response.content, hops,
            headers=_normalize_headers(response.headers),
        )

    def close(self) -> None:
        pass


class PrimpAdapter:
    version = "unknown"
    profile = "chrome"

    def start(self) -> None:
        if self.profile != "chrome":
            raise ValueError(f"unsupported primp profile: {self.profile}")
        import primp

        self.version = _version("primp")
        kwargs = dict(impersonate=self.profile)
        proxy = _proxy_url()
        if proxy:
            kwargs["proxy"] = proxy
        self.client = primp.Client(**kwargs)

    def navigate(self, url: str) -> dict[str, Any]:
        response = self.client.get(url)
        body = response.content
        final_url = str(getattr(response, "url", url))
        history = getattr(response, "history", ())
        return _result(
            response.status_code, final_url, body, len(history),
            headers=_normalize_headers(getattr(response, "headers", None)),
        )

    def close(self) -> None:
        pass


_PROXIED_WEBRTC_FLAG = "--webrtc-ip-handling-policy=disable_non_proxied_udp"


class ProxyRelayError(Exception):
    """Отказ прокси, который проба отдаёт наружу дословным текстом."""


_RELAY_BIND_HOST = "127.0.0.1"
_RELAY_HEAD_LIMIT = 64 * 1024
# Предел блока заголовков ответа: столько же держит сам Chromium, поэтому
# легальный большой ответ проходит, а бесконечный поток без пустой строки — нет.
_RELAY_RESPONSE_LIMIT = 256 * 1024
_RELAY_CHUNK = 65536
_RELAY_TIMEOUT_S = 30.0
_RELAY_JOIN_TIMEOUT_S = 5.0
_RELAY_PORTS = {"http": 80, "https": 443, "socks5": 1080, "socks5h": 1080}
# Заголовки соединения Chromium->релей: наверх они не имеют смысла, а
# Proxy-Authorization клиента обязан исчезнуть — авторизацию добавляет релей.
_RELAY_DROP_HEADERS = frozenset({"proxy-authorization", "proxy-connection", "connection"})
_RELAY_ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"
_RELAY_BAD_REQUEST = (b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n"
                      b"Connection: close\r\n\r\n")
_RELAY_BAD_GATEWAY = (b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n"
                      b"Connection: close\r\n\r\n")
SOCKS5_CREDENTIAL_LIMIT = 255

# Причины уровня прокси: их читает шлюз; пароля в них нет по построению.
UPSTREAM_UNREACHABLE = "upstream proxy unreachable"
UPSTREAM_TLS_FAILED = "upstream proxy TLS failed"
UPSTREAM_REJECTED_HTTP = "upstream proxy rejected credentials (HTTP 407)"
UPSTREAM_REJECTED_SOCKS = "upstream proxy rejected credentials (SOCKS5)"


def _relay_close(sock: socket.socket | None) -> None:
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.close()


def _relay_halt(sock: socket.socket | None, mode: int = socket.SHUT_RDWR) -> None:
    """Разбудить чужой recv/send: close() из другого потока оставляет поток ждать.

    ValueError нужен рядом с OSError: ssl.SSLSocket.shutdown() зовёт
    checkClosed() и бросает его на уже закрытом сокете.
    """
    if sock is not None:
        with contextlib.suppress(OSError, ValueError):
            sock.shutdown(mode)


def _relay_send(sock: socket.socket, data: bytes) -> None:
    with contextlib.suppress(OSError):
        sock.sendall(data)


def _relay_recv_exact(sock: socket.socket, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def _relay_read_head(sock: socket.socket) -> tuple[str, bytes]:
    """Заголовок до \\r\\n\\r\\n и байты после него; пустой заголовок — вход не читается."""
    buffer = b""
    try:
        while b"\r\n\r\n" not in buffer:
            # +4 — длина разделителя: граница не зависит от разбиения на порции.
            if len(buffer) >= _RELAY_HEAD_LIMIT + 4:
                return "", b""
            chunk = sock.recv(_RELAY_CHUNK)
            if not chunk:
                return "", b""
            buffer += chunk
    except OSError:
        return "", b""  # обрыв или таймаут: вызывающий отвечает 502, а не молча рвёт
    head, _, rest = buffer.partition(b"\r\n\r\n")
    if len(head) > _RELAY_HEAD_LIMIT:
        return "", b""
    return head.decode("latin-1"), rest


def _relay_read_block(sock: socket.socket, buffer: bytes = b"",
                      limit: int = _RELAY_RESPONSE_LIMIT) -> tuple[bytes, bytes] | None:
    """Блок заголовков до \\r\\n\\r\\n байт в байт и остаток после него.

    None — ответа нет вовсе: прокси молчит, сбросил соединение, не уложился в
    таймаут или прислал блок больше лимита.
    """
    try:
        while b"\r\n\r\n" not in buffer:
            # +4 — длина самого разделителя: блок ровно в limit байт обязан
            # пройти при любом разбиении на порции, а решение принимает только
            # проверка длины блока ниже.
            if len(buffer) >= limit + 4:
                return None
            chunk = sock.recv(_RELAY_CHUNK)
            if not chunk:
                return None
            buffer += chunk
    except OSError:
        return None
    index = buffer.find(b"\r\n\r\n")
    if index > limit:
        # Лимит не должен зависеть от того, какими порциями пришёл блок: одна
        # большая порция с разделителем за пределом даёт тот же отказ.
        return None
    return buffer[:index + 4], buffer[index + 4:]


def _relay_status(head: str) -> int | None:
    parts = head.split("\r\n", 1)[0].split(" ", 2)
    if len(parts) >= 2 and parts[0].startswith("HTTP/") and parts[1].isdigit():
        return int(parts[1])
    return None


def _relay_authority(target: str) -> tuple[str, int] | None:
    """host:port из цели CONNECT; скобки IPv6 сохраняются."""
    host, separator, port = target.rpartition(":")
    if not separator or not host or not port.isdigit():
        return None
    return host, int(port)


def _relay_origin_form(parsed: Any) -> str:
    return (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")


class _ProxyRelay:
    """Релей прокси для браузерных ступеней: Chromium не знает ни адреса прокси,
    ни кредов. Слушает только loopback и эфемерный порт внутри процесса пробы,
    пересылает трафик внешнему прокси и сам добавляет авторизацию:
    `Proxy-Authorization: Basic` для http/https, RFC 1929 для socks5/socks5h.
    Один daemon-поток на соединение и один на приём.
    """

    def __init__(self, upstream_url: str) -> None:
        parsed = urlparse(upstream_url)
        scheme = parsed.scheme.lower()
        if scheme not in _RELAY_PORTS or not parsed.hostname:
            raise ProxyRelayError(f"proxy scheme not relayed: {scheme or 'none'}")
        self.scheme = scheme
        self.socks = scheme.startswith("socks5")
        self.tls = scheme == "https"
        self.host = parsed.hostname
        self.port = parsed.port or _RELAY_PORTS[scheme]
        self.username = unquote(parsed.username or "")
        self.password = unquote(parsed.password or "")
        if self.socks and any(len(value.encode("utf-8")) > SOCKS5_CREDENTIAL_LIMIT
                             for value in (self.username, self.password)):
            # RFC 1929 хранит длину в одном байте: прокси такой вход не примет.
            raise ProxyRelayError(f"socks5 credential over {SOCKS5_CREDENTIAL_LIMIT} bytes")
        self.fatal: str | None = None
        self._basic = base64.b64encode(
            f"{self.username}:{self.password}".encode("utf-8")).decode("ascii")
        self._lock = threading.Lock()
        self._sockets: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []
        self._closed = False
        self._listener: socket.socket | None = None

    def start(self) -> str:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind((_RELAY_BIND_HOST, 0))
        listener.listen(128)
        self._listener = listener
        self._track(listener)
        self._spawn(self._accept_loop, "proxy-relay-accept", listener)
        return f"http://{_RELAY_BIND_HOST}:{listener.getsockname()[1]}"

    def close(self) -> None:
        with self._lock:
            self._closed = True
        deadline = time.monotonic() + _RELAY_JOIN_TIMEOUT_S
        while True:
            with self._lock:
                sockets, threads = list(self._sockets), list(self._threads)
            for sock in sockets:
                _relay_halt(sock)
            alive = False
            for thread in threads:
                thread.join(max(0.0, deadline - time.monotonic()))
                alive = alive or thread.is_alive()
            if not alive or time.monotonic() >= deadline:
                break
        _relay_close(self._listener)
        with self._lock:
            self._sockets.clear()
            self._threads.clear()

    def _track(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.add(sock)

    def _release(self, sock: socket.socket | None) -> None:
        if sock is None:
            return
        _relay_halt(sock)
        _relay_close(sock)
        with self._lock:
            self._sockets.discard(sock)

    def _spawn(self, target, name: str, *args) -> threading.Thread:
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        with self._lock:
            # Старт до добавления в список: close() не должен получить поток,
            # которому join() ещё запрещён, и бросить слушатель незакрытым.
            thread.start()
            # Страница открывает десятки соединений: завершившиеся потоки
            # убираются, чтобы close() не перебирал всю историю сессии.
            self._threads = [entry for entry in self._threads if entry.is_alive()]
            self._threads.append(thread)
        return thread

    def _accept_loop(self, listener: socket.socket) -> None:
        selector = selectors.DefaultSelector()
        try:
            selector.register(listener, selectors.EVENT_READ)
            while not self._closed:
                # Опрос с таймаутом: close() не будит заблокированный accept().
                if not selector.select(0.2):
                    continue
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                self._track(client)
                self._spawn(self._serve, "proxy-relay-connection", client)
        finally:
            selector.close()
            _relay_close(listener)

    def _fatal_reason(self, reason: str) -> None:
        with self._lock:
            if self.fatal is None:
                self.fatal = reason

    def _open_upstream(self) -> socket.socket | None:
        try:
            sock: socket.socket = socket.create_connection((self.host, self.port),
                                                           _RELAY_TIMEOUT_S)
        except OSError:
            self._fatal_reason(UPSTREAM_UNREACHABLE)
            return None
        if not self.tls:
            self._track(sock)
            return sock
        # До wrap_socket надзор ведёт дубликат fd: обёртка отсоединяет сырой
        # объект (fileno() == -1), а shutdown по дубликату бьёт по тому же сокету
        # ядра, поэтому окна, где зависшее рукопожатие некому разбудить, нет.
        try:
            watcher = sock.dup()
        except OSError:
            _relay_close(sock)
            self._fatal_reason(UPSTREAM_UNREACHABLE)
            return None
        self._track(watcher)
        try:
            # Проверки сертификата прокси не ослабляются: доверие из CA образа,
            # включая SSL_CERT_FILE/SSL_CERT_DIR окружения пробы.
            # do_handshake_on_connect=False: обёртка регистрируется до
            # рукопожатия, и close() может его разбудить.
            wrapped = ssl.create_default_context().wrap_socket(
                sock, server_hostname=self.host, do_handshake_on_connect=False)
        except (OSError, ValueError):
            self._release(watcher)
            _relay_close(sock)
            self._fatal_reason(UPSTREAM_TLS_FAILED)
            return None
        with self._lock:
            # Передача надзора атомарна, и наблюдателя закрывает тот же владелец,
            # который снял его под блокировкой: в снимке close() не оказывается
            # сокет, который здесь же закрывают.
            self._sockets.discard(watcher)
            self._sockets.add(wrapped)
            _relay_close(watcher)
        try:
            wrapped.do_handshake()
        except (OSError, ValueError):
            self._release(wrapped)
            self._fatal_reason(UPSTREAM_TLS_FAILED)
            return None
        return wrapped

    def _proxy_handshake(self, upstream: socket.socket, host: str, port: int) -> bytes | None:
        """CONNECT внешнему http/https-прокси; None — отказ, иначе байты до туннеля."""
        authority = f"{host}:{port}"
        request = (f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n"
                   f"Proxy-Authorization: Basic {self._basic}\r\n\r\n")
        try:
            upstream.sendall(request.encode("latin-1"))
        except (OSError, UnicodeError):
            self._fatal_reason(UPSTREAM_UNREACHABLE)
            return None
        pending = b""
        while True:
            block = _relay_read_block(upstream, pending)
            if block is None:
                # Прокси не ответил вовсе: TCP до него есть, разговора нет.
                self._fatal_reason(UPSTREAM_UNREACHABLE)
                return None
            head, pending = block
            status = _relay_status(head.decode("latin-1"))
            if status is None:
                # Блок прочитан, но строки статуса HTTP в нём нет: прокси не
                # ответил по протоколу, это его сбой, а не отказ цели.
                self._fatal_reason(UPSTREAM_UNREACHABLE)
                return None
            if status == 200:
                return pending  # прелюдия — байты после финального блока
            if status == 407:
                self._fatal_reason(UPSTREAM_REJECTED_HTTP)
                return None
            if 100 <= status < 200:
                continue  # промежуточный 1xx ответом на CONNECT не является
            # Прочие статусы — отказ цели, а не прокси: fatal остаётся нетронутым.
            return None

    def _socks_handshake(self, upstream: socket.socket, host: str, port: int) -> bytes | None:
        """RFC 1929 и CONNECT с ATYP=0x03: имя цели резолвит прокси, не проба."""
        user = self.username.encode("utf-8")
        password = self.password.encode("utf-8")
        name = host.encode("utf-8")
        try:
            upstream.sendall(b"\x05\x01\x02")
            method = _relay_recv_exact(upstream, 2)
            if method is None or method[1] != 0x02:
                self._fatal_reason(UPSTREAM_REJECTED_SOCKS)
                return None
            upstream.sendall(b"\x01" + bytes((len(user),)) + user
                             + bytes((len(password),)) + password)
            verdict = _relay_recv_exact(upstream, 2)
            if verdict is None or verdict[1] != 0x00:
                self._fatal_reason(UPSTREAM_REJECTED_SOCKS)
                return None
            upstream.sendall(b"\x05\x01\x00\x03" + bytes((len(name),)) + name
                             + port.to_bytes(2, "big"))
            reply = _relay_recv_exact(upstream, 4)
            if reply is None or reply[0] != 0x05:
                self._fatal_reason(UPSTREAM_UNREACHABLE)
                return None
            if reply[1] != 0x00:
                return None  # отказ цели: прокси жив, адрес ему не отдался
            if reply[3] == 0x03:
                length = _relay_recv_exact(upstream, 1)
                bound = None if length is None else length[0]
            else:
                bound = {0x01: 4, 0x04: 16}.get(reply[3])
            if bound is None or _relay_recv_exact(upstream, bound) is None:
                return None
            return b"" if _relay_recv_exact(upstream, 2) is not None else None
        except (OSError, UnicodeError):
            self._fatal_reason(UPSTREAM_UNREACHABLE)
            return None

    def _pump(self, source: socket.socket, target: socket.socket, first: bytes = b"",
              halt: bool = True) -> None:
        try:
            if first:
                target.sendall(first)
            while True:
                chunk = source.recv(_RELAY_CHUNK)
                if not chunk:
                    break
                target.sendall(chunk)
        except OSError:
            pass
        finally:
            if halt:
                _relay_halt(target, socket.SHUT_WR)

    def _pump_request_body(self, client: socket.socket, upstream: socket.socket,
                           first: bytes) -> None:
        """Тело запроса наверх без полузакрытия: ответ приходит по тому же сокету.

        `shutdown(SHUT_WR)` на ssl.SSLSocket отправляет close_notify и закрывает
        TLS-состояние, поэтому прокси может не отдать ответ, который ещё в пути.
        Конец тела прокси знает из Content-Length или chunked, а соединение
        закрывает `_serve` после ответа.
        """
        self._pump(client, upstream, first, halt=False)

    def _tunnel(self, upstream_first: bytes, client_first: bytes,
                client: socket.socket, upstream: socket.socket) -> None:
        pump = self._spawn(self._pump, "proxy-relay-tunnel", upstream, client, upstream_first)
        # На ssl.SSLSocket полузакрытие отправляет close_notify и рвёт соединение
        # целиком, поэтому направление «клиент -> прокси» его не делает: туннель
        # закрывается полностью, когда встречное направление закончилось или
        # дедлайн join истёк.
        self._pump(client, upstream, client_first, halt=not self.tls)
        pump.join(_RELAY_JOIN_TIMEOUT_S)
        if pump.is_alive():
            _relay_halt(upstream)
            _relay_halt(client)
            pump.join(1.0)

    def _serve(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            if self._closed:
                return
            client.settimeout(_RELAY_TIMEOUT_S)
            head, rest = _relay_read_head(client)
            if not head:
                _relay_send(client, _RELAY_BAD_REQUEST)
                return
            client.settimeout(None)
            request_line, *header_lines = head.split("\r\n")
            parts = request_line.split(" ")
            if len(parts) != 3:
                _relay_send(client, _RELAY_BAD_REQUEST)
                return
            method, target, version = parts
            if method == "CONNECT":
                authority = _relay_authority(target)
                if authority is None:
                    _relay_send(client, _RELAY_BAD_REQUEST)
                    return
                upstream = self._open_upstream()
                if upstream is None:
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    return
                handshake = self._socks_handshake if self.socks else self._proxy_handshake
                prelude = handshake(upstream, *authority)
                if prelude is None:
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    return
                _relay_send(client, _RELAY_ESTABLISHED)
                upstream.settimeout(None)
                self._tunnel(prelude, rest, client, upstream)
                return
            parsed = urlparse(target)
            if parsed.scheme.lower() != "http" or not parsed.hostname:
                _relay_send(client, _RELAY_BAD_REQUEST)
                return
            port = parsed.port or 80
            upstream = self._open_upstream()
            if upstream is None:
                _relay_send(client, _RELAY_BAD_GATEWAY)
                return
            if self.socks:
                # У SOCKS5 нет absolute-URI: туннель к цели и origin-form запрос.
                if self._socks_handshake(upstream, parsed.hostname, port) is None:
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    return
                target = _relay_origin_form(parsed)
            kept = [line for line in header_lines
                    if line.partition(":")[0].strip().lower() not in _RELAY_DROP_HEADERS]
            # Только close: на keep-alive следующий запрос ушёл бы без авторизации.
            kept.append("Connection: close")
            if not self.socks:
                kept.append(f"Proxy-Authorization: Basic {self._basic}")
            outbound = "\r\n".join([f"{method} {target} {version}", *kept]) + "\r\n\r\n"
            try:
                upstream.sendall(outbound.encode("latin-1"))
            except (OSError, UnicodeError):
                self._fatal_reason(UPSTREAM_UNREACHABLE)
                _relay_send(client, _RELAY_BAD_GATEWAY)
                return
            body = self._spawn(self._pump_request_body, "proxy-relay-body",
                               client, upstream, rest)
            pending = b""
            while True:
                block = _relay_read_block(upstream, pending)
                if block is None:
                    # Прокси не ответил вовсе: молчание, обрыв или таймаут.
                    self._fatal_reason(UPSTREAM_UNREACHABLE)
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    break
                response_head, pending = block
                status = _relay_status(response_head.decode("latin-1"))
                if status is None:
                    # Блок есть, но строки статуса HTTP в нём нет: прокси не
                    # ответил по протоколу, клиенту мусор отдавать нельзя.
                    self._fatal_reason(UPSTREAM_UNREACHABLE)
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    break
                if status == 407:
                    # Ответ прокси клиенту не достаётся: ни 407, ни его текст.
                    self._fatal_reason(UPSTREAM_REJECTED_HTTP)
                    _relay_send(client, _RELAY_BAD_GATEWAY)
                    break
                if 100 <= status < 200:
                    # Промежуточный 1xx уходит как есть, финальный статус впереди.
                    _relay_send(client, response_head)
                    continue
                # Заголовки ответа не переписываются: запрос наверх уже несёт
                # Connection: close, поэтому ответ уходит байт в байт.
                _relay_send(client, response_head + pending)
                self._pump(upstream, client)
                break
            # Ответ отдан: соединение закрывается, спящий насос тела будится.
            _relay_halt(client)
            body.join(_RELAY_JOIN_TIMEOUT_S)
        except (OSError, ValueError, UnicodeError):
            pass
        finally:
            self._release(client)
            self._release(upstream)


def _browser_proxy(url: str) -> tuple[dict[str, str], _ProxyRelay | None]:
    """Прокси запуска Chromium: с кредами — релей на loopback, без — как прежде.

    Без кредов все схемы у Chromium работают напрямую: прямой путь не добавляет
    хоп и точку отказа, а SOCKS5 сохраняет нативный удалённый DNS браузера.
    """
    if urlparse(url).username is None:
        return playwright_proxy(url), None
    relay = _ProxyRelay(url)
    return {"server": relay.start()}, relay


def _cancel_auth_handler():
    """Обработчик CDP для работы через релей: на любой вызов авторизации CancelAuth.

    Креды прокси знает только релей, браузеру отдавать нечего. Без ответа
    главный документ с 401 сайта даёт net::ERR_INVALID_AUTH_CREDENTIALS, а
    same-origin iframe поднимает окно входа headful Chrome и подвешивает
    загрузку (измерено).
    """
    attached = WeakSet()

    def attach(page):
        if page in attached:
            return
        # Register and remove a route so Patchright releases its default Fetch
        # interceptor and this session receives the auth challenges.
        def passthrough(route):
            route.fallback()

        page.route("**/*", passthrough)
        page.unroute("**/*", passthrough)
        cdp = page.context.new_cdp_session(page)

        def continue_request(event):
            cdp.send("Fetch.continueRequest", {"requestId": event["requestId"]})

        def cancel_auth(event):
            cdp.send("Fetch.continueWithAuth", {"requestId": event["requestId"],
                                                "authChallengeResponse": {
                                                    "response": "CancelAuth"}})

        cdp.on("Fetch.requestPaused", continue_request)
        cdp.on("Fetch.authRequired", cancel_auth)
        cdp.send("Fetch.enable", {"handleAuthRequests": True, "patterns": [{"urlPattern": "*"}]})
        attached.add(page)

    return attach


class PlaywrightAdapter:
    package = "playwright"
    _relay = None

    @property
    def fatal(self) -> str | None:
        return None if self._relay is None else self._relay.fatal

    def start(self) -> None:
        if self.package == "playwright":
            from playwright.sync_api import sync_playwright
        else:
            from patchright.sync_api import sync_playwright
        self.version = _version(self.package)
        self.runtime = sync_playwright().start()
        launch_options = {"headless": self.package == "playwright"}
        if self.package == "patchright":
            launch_options["channel"] = "chrome"
        proxy = _proxy_url()
        if proxy:
            if self.package == "patchright":
                # Релей стартует до launch и хранится в адаптере: упавший
                # launch не должен оставить слушатель в процессе пробы.
                launch_options["proxy"], self._relay = _browser_proxy(proxy)
                launch_options["args"] = [_PROXIED_WEBRTC_FLAG]
            else:
                launch_options["proxy"] = playwright_proxy(proxy)
        self.browser = self.runtime.chromium.launch(**launch_options)
        self.page = self.browser.new_page()
        if self._relay is not None:
            attach = _cancel_auth_handler()
            attach(self.page)
            self.page.context.on("page", attach)

    def navigate(self, url: str) -> dict[str, Any]:
        documents: list[Any] = []

        def record(response):
            if (response.request.resource_type == "document"
                    and response.frame == self.page.main_frame
                    and not 300 <= response.status < 400):
                documents.append(response)

        # Registered before goto: a JS challenge may reload before goto returns.
        self.page.on("response", record)
        try:
            response = self.page.goto(url, wait_until="load", timeout=_bound_timeout_ms(120_000))
            sentinel = getattr(self, "sentinel", "")
            latest, body = _document_and_body(self.page, documents, response, sentinel)
            status = latest.status if latest is not None else None
            headers = None if latest is None else _normalize_headers(latest.headers)
            # Turnstile click for patchright only, before the JS-wait branch.
            turnstile_failed = False
            if self.package == "patchright" and latest is not None:
                verdict, rules = detect_challenge(status, headers, body)
                rules_set = set(rules)
                if verdict in ("suspected", "interactive") and "header_cf_mitigated" in rules_set and (
                        "body_just_a_moment" in rules_set or "body_cf_chl_opt" in rules_set):
                    if _try_turnstile_click(self.page, documents, sentinel):
                        latest, body = _document_and_body(self.page, documents, response, sentinel)
                        if latest is not None:
                            status = latest.status
                            headers = _normalize_headers(latest.headers)
                    else:
                        turnstile_failed = True
            # A document after goto's own may still be loading: only a settled
            # read past the challenge is trusted. An unsettled one reports the
            # challenge as such, so the ladder moves on instead of giving up.
            # Skip the JS-wait branch only after a failed Turnstile click: the
            # original 403 must not be replaced by a 200 without cf_clearance.
            # After a successful click the new document still has to settle.
            unsettled = False
            if not turnstile_failed and (latest is not response or detect_challenge(
                    status, headers, body)[0] == "javascript_required"):
                settled = _await_reload(self.page, documents, sentinel)
                if settled is None:
                    unsettled = True
                else:
                    latest, body = settled
                if latest is not None:
                    status = latest.status
                    headers = _normalize_headers(latest.headers)
        finally:
            self.page.remove_listener("response", record)
        result = _result(status, self.page.url, body.encode(), 0, self.page.title(),
                         headers=headers)
        if unsettled:
            result["err"] = "javascript_required"
        elif _exporting_session():
            result["session"] = _browser_session(self.page.context, self.page, url, self.page.url)
        return result

    def close(self) -> None:
        try:
            if hasattr(self, "browser"):
                self.browser.close()
            if hasattr(self, "runtime"):
                self.runtime.stop()
        finally:
            # Релей закрывается, даже если browser.close() или runtime.stop() бросили.
            if self._relay is not None:
                self._relay.close()


# Measured: the Qrator loader reloads rbc.ru 1.4–3.3 s after the 401.
JS_CHALLENGE_WAIT_MS = 15_000
# rbc.ru reaches "interactive" ~0.1 s after the reload, while ads hold
# "complete" back 3 s or (once in four) over 30 s. "interactive" comes before
# deferred scripts run, so a parsed DOM is trusted only after a grace period.
INTERACTIVE_GRACE_MS = 2_000
DOM_READ_ATTEMPTS = 5
# Measured: patchright passes CF Turnstile in 6.3–7.3 s with exactly two clicks
# (first ~1.5 s, too early; second ~4 s later, succeeds). Half the remaining
# budget leaves scrapling time if the click fails.
TURNSTILE_CLICK_CAP_MS = 10_000
TURNSTILE_POLL_MS = 250
TURNSTILE_CLICK_COOLDOWN_MS = 4_000
TURNSTILE_MISS_COOLDOWN_MS = 500
TURNSTILE_PLAYWRIGHT_TIMEOUT_MS = 1_000


def _document_and_body(page: Any, documents: list[Any], response: Any,
                       sentinel: str) -> tuple[Any, str]:
    """Read the DOM together with the main-frame response it belongs to.

    A JS challenge can reload the page at any moment, so the DOM read is
    repeated until no newer document arrived during it. A page that keeps
    reloading gets the latest response with an empty body: its DOM is unknown.
    """
    for _ in range(DOM_READ_ATTEMPTS):
        before = documents[-1] if documents else response
        body = _playwright_body(page, sentinel)
        after = documents[-1] if documents else response
        if after is before:
            return after, body
    return after, ""


def _await_reload(page: Any, documents: list[Any], sentinel: str) -> tuple[Any, str] | None:
    """Wait until the latest main-frame document has loaded past the challenge.

    A load-state wait could resolve on the challenge document itself, so the
    loop checks the latest document's parsing state and DOM instead; the
    challenge's own DOM keeps the loader and never ends the wait. The DOM is
    accepted only when no newer document arrived while it was read.
    """
    try:
        timeout_ms = _bound_timeout_ms(JS_CHALLENGE_WAIT_MS)
    except TimeoutError:
        return None
    deadline = time.monotonic() + timeout_ms / 1000
    parsed = None  # (document, monotonic time it was first seen parsed)
    while True:
        if documents:
            latest = documents[-1]
            try:
                state = page.evaluate("document.readyState")
                if state == "interactive" and (parsed is None or parsed[0] is not latest):
                    parsed = (latest, time.monotonic())
                ready = state == "complete" or (
                    state == "interactive"
                    and time.monotonic() - parsed[1] >= INTERACTIVE_GRACE_MS / 1000)
                body = _playwright_body(page, sentinel) if ready else ""
            except Exception:
                ready = False
            if ready and documents[-1] is latest and detect_challenge(
                    latest.status, _normalize_headers(latest.headers), body
            )[0] != "javascript_required":
                return latest, body
        if time.monotonic() >= deadline:
            return None
        page.wait_for_timeout(100)


def _turnstile_cap_ms() -> int:
    """Ceiling for the Turnstile click loop: min(10 s, half the remaining budget)."""
    limit = TURNSTILE_CLICK_CAP_MS
    deadline = _DEADLINE
    if deadline is not None and deadline.end is not None:
        try:
            half_remaining = int(deadline.remaining_s() * 1000 / 2)
            limit = min(limit, half_remaining)
        except TimeoutError:
            return 0
    return limit


def _turnstile_deadline(cap_ms: int) -> float:
    """Monotonic deadline for the Turnstile click loop."""
    return time.monotonic() + cap_ms / 1000


def _turnstile_pw_timeout(cap_deadline: float) -> int:
    """Playwright call timeout: min(1 s, remaining cap)."""
    remaining_ms = max(0, int((cap_deadline - time.monotonic()) * 1000))
    return max(1, min(TURNSTILE_PLAYWRIGHT_TIMEOUT_MS, remaining_ms))


def _turnstile_gone(page: Any) -> bool:
    """True when the interstitial is gone: title and challenge script both clear.

    page.title() and locator.count() take no timeout: both read the current DOM.
    """
    try:
        title = page.title().lower()
        if "just a moment" in title:
            return False
    except Exception:
        return False
    try:
        scripts = page.locator('script[src*="/cdn-cgi/challenge-platform/h/"]')
        if scripts.count() > 0:
            return False
    except Exception:
        return False
    return True


def _turnstile_has_clearance(context: Any, url: str) -> bool:
    """True when context cookies carry cf_clearance applicable to url's host."""
    try:
        cookies = context.cookies()
        host = urlparse(url).hostname or ""
        if not host:
            return False
        for c in cookies:
            if not isinstance(c, dict):
                continue
            if c.get("name") != "cf_clearance":
                continue
            raw = c.get("domain", "").lower()
            domain = raw.lstrip(".")
            if not domain:
                continue
            # A leading dot marks a domain cookie (sent to subdomains);
            # without it the cookie is host-only.
            if host == domain or (raw.startswith(".") and host.endswith("." + domain)):
                return True
        return False
    except Exception:
        return False


def _turnstile_find_container(page: Any, cap_deadline: float) -> tuple[float, float, float] | None:
    """Find the Turnstile widget container by Byparr pattern.

    Returns (click_x, click_y, box_height) or None.
    """
    try:
        for depth in range(1, 5):
            try:
                ancestor = page.locator(
                    f'input[name="cf-turnstile-response"] >> xpath=ancestor::div[{depth}]'
                ).first
                # Re-measured per call: four lookups must not overrun the cap.
                box = ancestor.bounding_box(timeout=_turnstile_pw_timeout(cap_deadline))
                if box is None:
                    continue
                width = box.get("width", 0)
                height = box.get("height", 0)
                if width > 40 and 20 < height < 120:
                    x = box.get("x", 0)
                    y = box.get("y", 0)
                    return (x + 25, y + height / 2, height)
            except Exception:
                continue
    except Exception:
        pass
    return None


def _turnstile_token_filled(page: Any, pw_timeout: int) -> bool:
    """True when the Turnstile token input is already filled."""
    try:
        token = page.locator('input[name="cf-turnstile-response"]').first.input_value(timeout=pw_timeout)
        return bool(token)
    except Exception:
        return False


def _try_turnstile_click(page: Any, documents: list[Any], sentinel: str) -> bool:
    """Click the Turnstile checkbox and wait for cf_clearance.

    Returns True on success (interstitial gone + cf_clearance cookie),
    False on failure (caller should keep the original 403 result).
    """
    cap_ms = _turnstile_cap_ms()
    if cap_ms <= 0:
        return False
    deadline = _turnstile_deadline(cap_ms)
    next_click_at = 0.0
    gone_confirmed_at = None
    seen_gone = False

    while time.monotonic() < deadline:
        if gone_confirmed_at is None and _turnstile_gone(page):
            gone_confirmed_at = time.monotonic()
            seen_gone = True
        if gone_confirmed_at is not None:
            if time.monotonic() - gone_confirmed_at >= 0.25:
                if _turnstile_gone(page) and _turnstile_has_clearance(page.context, page.url):
                    return True
                gone_confirmed_at = None
        if time.monotonic() >= deadline:
            break
        # Do not click or query the DOM after the interstitial is gone.
        # Once seen gone, the page may carry its own Turnstile: never click it.
        if not seen_gone and time.monotonic() >= next_click_at:
            pw_timeout = _turnstile_pw_timeout(deadline)
            if not _turnstile_token_filled(page, pw_timeout) and time.monotonic() < deadline:
                container = _turnstile_find_container(page, deadline)
                if container is not None:
                    click_x, click_y, _ = container
                    try:
                        page.mouse.move(click_x, click_y)
                        page.mouse.down()
                        page.mouse.up()
                        next_click_at = time.monotonic() + TURNSTILE_CLICK_COOLDOWN_MS / 1000
                    except Exception:
                        next_click_at = time.monotonic() + TURNSTILE_MISS_COOLDOWN_MS / 1000
                else:
                    next_click_at = time.monotonic() + TURNSTILE_MISS_COOLDOWN_MS / 1000
            else:
                next_click_at = time.monotonic() + TURNSTILE_MISS_COOLDOWN_MS / 1000
        try:
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            poll_ms = min(TURNSTILE_POLL_MS, remaining_ms)
            page.wait_for_timeout(poll_ms)
        except Exception:
            return False
    return False


class PatchrightAdapter(PlaywrightAdapter):
    package = "patchright"


def _scrapling_has_clearance(response: Any, final_url: str) -> bool:
    """True when response cookies carry cf_clearance applicable to final_url's host."""
    cookies = getattr(response, "cookies", None)
    if not cookies:
        return False
    host = urlparse(final_url).hostname or ""
    if not host:
        return False
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        if cookie.get("name") != "cf_clearance":
            continue
        domain = cookie.get("domain", "").lstrip(".").lower()
        if not domain:
            continue
        if host == domain or host.endswith("." + domain):
            return True
    return False


_SCRAPLING_CF_RULES = frozenset({
    "header_cf_mitigated",
    "body_cf_challenges_host",
    "body_cf_chl_opt",
    "body_cf_chl",
    "body_cf_challenge_platform",
    "body_just_a_moment",
})


def _scrapling_needs_cf_solver(
    page: Any, recorded_docs: list[tuple[int | None, Any]], detector: Any,
) -> bool | None:
    """Return None if the page content could not be read."""
    try:
        content = page.content()
    except Exception:
        return None

    status, headers = recorded_docs[-1] if recorded_docs else (None, None)
    _, markers = detect_challenge(status, headers, content)
    if not _SCRAPLING_CF_RULES.isdisjoint(markers):
        return True

    try:
        if callable(detector) and detector(content) is not None:
            return True
    except Exception:
        return True

    text = content.lower()
    return "cf-turnstile" in text or "cf_turnstile" in text or any(
        frame.url.startswith(("https://challenges.cloudflare.com/",
                              "http://challenges.cloudflare.com/"))
        for frame in page.frames
    )


class _ScraplingNavigation:
    def __init__(self) -> None:
        self.documents: list[tuple[int | None, Any]] = []
        self.pending_requests: set[Any] = set()

    def snapshot(self, page: Any) -> tuple[str, int]:
        return page.url, len(self.documents)


def _scrapling_remaining_ms() -> float:
    deadline = _DEADLINE
    if deadline is None or deadline.end is None:
        return float("inf")
    try:
        return deadline.remaining_s() * 1000
    except TimeoutError:
        return 0


def _scrapling_poll_for_cf(
    page: Any, navigation: _ScraplingNavigation | None, detector: Any,
) -> bool:
    if navigation is None:
        navigation = _ScraplingNavigation()
    if _scrapling_remaining_ms() < 1000:
        return False
    last_detection: bool | None = False
    if not navigation.pending_requests:
        last_detection = _scrapling_needs_cf_solver(page, navigation.documents, detector)
        if last_detection is True:
            return True

    previous = navigation.snapshot(page)
    quiet_steps = 0
    for _ in range(20):
        remaining_ms = _scrapling_remaining_ms()
        if remaining_ms <= 1000:
            return False
        page.wait_for_timeout(min(250, remaining_ms - 1000))

        detected = None
        if not navigation.pending_requests:
            if _scrapling_remaining_ms() < 1000:
                return False
            detected = _scrapling_needs_cf_solver(page, navigation.documents, detector)
            last_detection = detected
            if detected is True:
                return True

        current = navigation.snapshot(page)
        if detected is False and current == previous and not navigation.pending_requests:
            quiet_steps += 1
            if quiet_steps == 4:
                return False
        else:
            quiet_steps = 0
        previous = current
    return last_detection is None


class ScraplingAdapter:
    version = "unknown"
    solve_cloudflare = True
    _relay = None
    _cancel_auth = None

    @property
    def fatal(self) -> str | None:
        return None if self._relay is None else self._relay.fatal

    def start(self) -> None:
        from scrapling.fetchers import StealthySession

        self.version = _version("scrapling")
        options: dict[str, Any] = {
            "headless": False,
            "real_chrome": True,
            "solve_cloudflare": self.solve_cloudflare,
            "google_search": False,
            "timeout": _bound_timeout_ms(120_000),
            "retries": 1,
        }
        proxy = _proxy_url()
        if proxy:
            options["proxy"], self._relay = _browser_proxy(proxy)
            options["block_webrtc"] = True
        if self._relay is not None:
            self._cancel_auth = _cancel_auth_handler()
        self.session = StealthySession(**options)
        self._navigation: _ScraplingNavigation | None = None
        original = getattr(self.session, "_cloudflare_solver", None)
        if callable(original):
            detector = getattr(type(self.session), "_detect_cloudflare", None)

            def _solve_cloudflare_if_needed(page: Any, _attempts: int = 0) -> Any:
                # The solver calls itself through the session on retries.
                if _attempts > 0 or _scrapling_poll_for_cf(page, self._navigation, detector):
                    return original(page, _attempts)
                return None

            self.session._cloudflare_solver = _solve_cloudflare_if_needed
        self.session.__enter__()

    def navigate(self, url: str) -> dict[str, Any]:
        if url == "about:blank":
            return _result(None, url, b"", 0, headers=None)
        fetch_kwargs: dict[str, Any] = {"solve_cloudflare": self.solve_cloudflare}
        if _DEADLINE is not None and _DEADLINE.end is not None:
            fetch_kwargs["timeout"] = _bound_timeout_ms(120_000)
        navigation = _ScraplingNavigation()
        recorded_docs = navigation.documents

        def _page_setup(page: Any) -> None:
            if self._cancel_auth is not None:
                self._cancel_auth(page)

            def _on_response(response: Any) -> None:
                try:
                    if (response.request.resource_type == "document"
                            and response.frame is page.main_frame):
                        status = response.status
                        if status in (204, 205):
                            return
                        # response.headers is synchronous (no reordering between
                        # handlers) and omits Set-Cookie, unlike all_headers().
                        headers = response.headers
                        if any(
                            name.lower() == "content-disposition"
                            and _header_value(value).strip().lower().startswith("attachment")
                            for name, value in (headers or {}).items()
                        ):
                            return
                        recorded_docs.append((status, headers))
                except Exception:
                    pass

            def _on_request(request: Any) -> None:
                try:
                    if request.is_navigation_request() and request.frame is page.main_frame:
                        navigation.pending_requests.add(request)
                except Exception:
                    pass

            def _on_request_done(request: Any) -> None:
                navigation.pending_requests.discard(request)

            for event, callback in (
                ("response", _on_response),
                ("request", _on_request),
                ("requestfinished", _on_request_done),
                ("requestfailed", _on_request_done),
            ):
                page.on(event, callback)
                hooked.append((page, event, callback))

        hooked: list[tuple[Any, str, Any]] = []
        fetch_kwargs["page_setup"] = _page_setup
        self._navigation = navigation
        try:
            response = self.session.fetch(url, **fetch_kwargs)
        finally:
            self._navigation = None
            # Scrapling reuses pages across fetches. Drop this fetch's listeners.
            for hooked_page, event, callback in hooked:
                try:
                    hooked_page.remove_listener(event, callback)
                except Exception:
                    pass
        body = getattr(response, "body", b"")
        if callable(body):
            body = body()
        if not isinstance(body, bytes):
            body = b"" if body is None else str(body).encode("utf-8")
        scrapling_headers = getattr(response, "headers", None)
        headers = _normalize_headers(scrapling_headers)
        history = getattr(response, "history", None) or ()
        status = getattr(response, "status", None)
        final_url = str(getattr(response, "url", url) or url)
        # Primary path: last recorded main-frame document with matching status.
        primary = bool(recorded_docs) and recorded_docs[-1][0] == status
        if primary:
            headers = _normalize_headers(recorded_docs[-1][1])
        # Fallback (no document recorded or status mismatch): strip cf-mitigated
        # when the body is clean and cf_clearance covers the final host.
        elif (headers is not None and "cf-mitigated" in headers
              and status is not None and 200 <= status < 300
              and detect_challenge(status, None, body)[0] == "none"
              and _scrapling_has_clearance(response, final_url)):
            headers = {k: v for k, v in headers.items() if k != "cf-mitigated"}
        result = _result(status, final_url, body, len(history), headers=headers)
        if _exporting_session():
            result["session"] = _browser_session(
                getattr(self.session, "context", None), None, url, final_url)
        return result

    def close(self) -> None:
        try:
            if hasattr(self, "session"):
                self.session.__exit__(None, None, None)
        finally:
            # Релей закрывается, даже если сессия браузера бросила на выходе.
            if self._relay is not None:
                self._relay.close()


class CamoufoxAdapter:
    version = "unknown"

    def start(self) -> None:
        from camoufox.sync_api import Camoufox

        self.version = _version("camoufox")
        options = {"headless": False}
        proxy = _proxy_url()
        if proxy:
            options["proxy"] = playwright_proxy(proxy)
        self.manager = Camoufox(**options)
        self.browser = self.manager.__enter__()
        self.page = self.browser.new_page()

    def navigate(self, url: str) -> dict[str, Any]:
        response = self.page.goto(url, wait_until="load", timeout=_bound_timeout_ms(120_000))
        body = _playwright_body(self.page, getattr(self, "sentinel", ""))
        status = response.status if response is not None else None
        headers = None if response is None else _normalize_headers(response.headers)
        return _result(status, self.page.url, body.encode(), 0, self.page.title(), headers=headers)

    def close(self) -> None:
        if hasattr(self, "manager"):
            self.manager.__exit__(None, None, None)


def _cdp_value(envelope: dict[str, Any]) -> Any:
    return envelope["result"]["result"]["value"]


class PydollAdapter:
    version = "unknown"

    def start(self) -> None:
        from pydoll.browser.chromium import Chrome
        from pydoll.browser.options import ChromiumOptions

        self.version = _version("pydoll-python")
        self.loop = asyncio.new_event_loop()
        options = ChromiumOptions()
        options.binary_location = "/usr/bin/chromium"
        options.headless = True
        options.start_timeout = 60
        # Debian's chromium ships the setuid sandbox helper, which a container
        # without CAP_SYS_ADMIN cannot use: without these flags the browser never
        # starts and every cell fails with FailedToStartBrowser after start_timeout.
        for flag in ("--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--disable-dbus"):
            options.add_argument(flag)
        proxy = _proxy_url()
        if proxy:
            options.add_argument(pydoll_proxy_flag(proxy))
        self.browser = Chrome(options=options)
        self.tab = self.loop.run_until_complete(self.browser.start())

    def navigate(self, url: str) -> dict[str, Any]:
        self.loop.run_until_complete(self.tab.go_to(url, timeout=_bound_timeout_s(120)))
        script = """(() => {
          const docs = [document];
          for (const frame of Array.from(window.frames)) {
            try { docs.push(frame.document); } catch (_) {}
          }
          return {html: docs.map(d => d.documentElement.outerHTML).join('\\n'),
                  title: document.title, url: location.href};
        })()"""

        async def snapshot():
            deadline = time.monotonic() + 5
            while True:
                current = await self.tab.execute_script(script, return_by_value=True)
                value = _cdp_value(current)
                if (
                    not getattr(self, "sentinel", "")
                    or self.sentinel in value["html"]
                    or time.monotonic() >= deadline
                ):
                    return current
                await asyncio.sleep(0.05)

        envelope = self.loop.run_until_complete(snapshot())
        value = _cdp_value(envelope)
        body = value["html"].encode()
        # pydoll navigates via CDP go_to(); there is no response object, so
        # headers are unavailable. None is distinct from {} ("no headers arrived").
        return _result(None, value["url"], body, 0, value["title"], headers=None)

    def close(self) -> None:
        if hasattr(self, "browser"):
            self.loop.run_until_complete(self.browser.stop())
        if hasattr(self, "loop"):
            self.loop.close()


def _result(
    status: int | None,
    final_url: str,
    body: bytes,
    redirects: int,
    title: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    text = body.decode("utf-8", "replace")
    return {
        "status": status,
        "final_url": final_url,
        "body": text,
        "bytes": len(body),
        "title": _title(text) if title is None else title,
        "redirects": redirects,
        "headers": headers,
    }


def _playwright_body(page: Any, sentinel: str, timeout_ms: int = 5_000) -> str:
    """Collect main and iframe DOM, waiting briefly for asynchronous rendering."""
    timeout_ms = _bound_timeout_ms(timeout_ms)
    deadline = time.monotonic() + timeout_ms / 1000
    body = ""
    main_frame = getattr(page, "main_frame", None)
    while True:
        parts = []
        for frame in page.frames:
            try:
                if (main_frame is not None
                        and frame is not main_frame
                        and urlparse(getattr(frame, "url", "")).hostname
                        == "challenges.cloudflare.com"):
                    continue
                parts.append(frame.content())
            except Exception:
                continue
        body = "\n".join(parts)
        if not sentinel or sentinel in body or time.monotonic() >= deadline:
            return body
        if hasattr(page, "wait_for_timeout"):
            page.wait_for_timeout(50)
        else:
            return body


def make_adapter(provider: str):
    adapters = {
        "curl": CurlAdapter,
        "curl_cffi": CurlCffiAdapter,
        "primp": PrimpAdapter,
        "playwright": PlaywrightAdapter,
        "patchright": PatchrightAdapter,
        "scrapling": ScraplingAdapter,
        "camoufox": CamoufoxAdapter,
        "pydoll": PydollAdapter,
        "wayback": WaybackAdapter,
        "rss": RssAdapter,
    }
    if provider not in adapters:
        raise ValueError(f"unknown provider: {provider}")
    return adapters[provider]()


def run_probe(
    provider: str,
    url: str,
    sentinel: str | None = None,
    *,
    mode: str,
    adapter_factory=make_adapter,
    clock=time.perf_counter,
    metrics=_metrics,
    include_content=False,
    budget_ms=None,
    content_only=False,
) -> dict[str, Any]:
    if budget_ms is not None and (type(budget_ms) is not int or budget_ms <= 0):
        raise ValueError("invalid budget")
    include_content = include_content or content_only
    adapter = None
    rss_monitor = _RssMonitor() if metrics is _metrics else None
    if rss_monitor is not None:
        rss_monitor.start()
    start = clock()
    startup_ms = 0
    navigation_start = start
    global _DEADLINE
    previous_deadline = _DEADLINE
    _DEADLINE = _Deadline(start, budget_ms, clock)
    try:
        if not content_only and not sentinel:
            raise ValueError("empty sentinel")
        if content_only:
            sentinel = ""
        adapter = adapter_factory(provider)
        adapter.sentinel = sentinel
        adapter.start()
        started = clock()
        startup_ms = round((started - start) * 1000)
        if mode == "warm":
            adapter.sentinel = ""
            adapter.navigate("about:blank")
            adapter.sentinel = sentinel
            navigation_start = clock()
        response = adapter.navigate(url)
        relay_fatal = getattr(adapter, "fatal", None)
        if relay_fatal:
            # Часть запросов страницы не получила авторизации прокси: шлюз не
            # должен принимать такой результат, поэтому payload строится так же,
            # как при исключении навигации.
            raise ProxyRelayError(relay_fatal)
        finished = clock()
        elapsed_ms = round((finished - navigation_start) * 1000)
        body = response.get("body", "")
        found = not content_only and sentinel in body
        status = response.get("status")
        headers = response.get("headers")
        challenge, markers = detect_challenge(status, headers, body)
        cpu_ms, peak_rss_mb = metrics()
        if rss_monitor is not None:
            peak_rss_mb = max(peak_rss_mb, rss_monitor.stop())
            rss_monitor = None
        payload = {
            "ok": found and (status is None or status < 400),
            "status": status,
            "final_url": response.get("final_url", url),
            "bytes": response.get("bytes", len(body.encode("utf-8"))),
            "sentinel": found,
            "challenge": challenge,
            "title": response.get("title", _title(body)),
            "startup_ms": startup_ms,
            "elapsed_ms": elapsed_ms,
            "peak_rss_mb": peak_rss_mb,
            "cpu_ms": cpu_ms,
            "err": response.get("err", ""),
            "entrance_age_hours": response.get("entrance_age_hours"),
            "provider_version": getattr(adapter, "version", "unknown"),
            "redirects": response.get("redirects", 0),
            "headers": headers,
            "challenge_markers": list(markers),
        }
        if include_content:
            html = body if isinstance(body, str) else ""
            payload["html"] = html
            payload["text"] = html_to_text(html)
            # Only a page that passed is worth replaying.
            session = response.get("session")
            if (session and isinstance(status, int) and 200 <= status < 300
                    and challenge == "none" and not payload["err"]):
                payload["session"] = session
        return payload
    except Exception as exc:
        finished = clock()
        cpu_ms, peak_rss_mb = metrics()
        if rss_monitor is not None:
            peak_rss_mb = max(peak_rss_mb, rss_monitor.stop())
            rss_monitor = None
        if startup_ms == 0:
            startup_ms = round((finished - start) * 1000)
        name = type(exc).__name__
        relay_fatal = getattr(adapter, "fatal", None)
        if relay_fatal:
            # Отказ прокси объясняет и таймаут навигации: без него причина
            # теряется, а креды в тексте не появляются по построению.
            err = redact(f"ProxyRelayError: {relay_fatal}")
        elif (
            isinstance(exc, (TimeoutError, subprocess.TimeoutExpired))
            or name in ("TimeoutError", "TimeoutExpired")
        ):
            err = "timeout"
        else:
            err = redact(f"{name}: {exc}")
            if err.startswith(("TimeoutError:", "TimeoutExpired:")):
                err = "timeout"
        payload = {
            "ok": False, "status": None, "final_url": url, "bytes": 0,
            "sentinel": False, "challenge": "none", "title": "",
            "startup_ms": startup_ms,
            "elapsed_ms": round((finished - navigation_start) * 1000),
            "peak_rss_mb": peak_rss_mb, "cpu_ms": cpu_ms,
            "err": err,
            "provider_version": getattr(adapter, "version", "unknown"),
            "redirects": 0,
            "headers": None,
            "challenge_markers": [],
            "entrance_age_hours": None,
        }
        if include_content:
            payload["html"] = ""
            payload["text"] = ""
        return payload
    finally:
        _DEADLINE = previous_deadline
        if rss_monitor is not None:
            rss_monitor.stop()
        if adapter is not None:
            try:
                adapter.close()
            except Exception:
                pass


def _positive_budget(value: str) -> int:
    if not value.isdigit() or int(value) <= 0:
        raise argparse.ArgumentTypeError("budget-ms must be a positive integer")
    return int(value)


def main(argv: list[str] | None = None) -> int:
    global _captured_proxy
    _captured_proxy = os.environ.pop("ABG_PROXY", "")
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("sentinel", nargs="?")
    parser.add_argument("--content-only", action="store_true")
    parser.add_argument("--mode", choices=("cold", "warm"), default="cold")
    parser.add_argument("--include-content", action="store_true")
    parser.add_argument("--budget-ms", type=_positive_budget, default=None)
    args = parser.parse_args(argv)
    if not args.content_only and not args.sentinel:
        parser.error("sentinel is required without --content-only")
    provider = os.environ.get("ABG_PROVIDER", "")
    with contextlib.redirect_stdout(sys.stderr):
        if provider not in PROVIDERS:
            payload = run_probe(
                provider, args.url, args.sentinel, mode=args.mode,
                adapter_factory=make_adapter,
                include_content=args.include_content,
                budget_ms=args.budget_ms,
                content_only=args.content_only,
            )
        else:
            payload = run_probe(
                provider, args.url, args.sentinel, mode=args.mode,
                include_content=args.include_content,
                budget_ms=args.budget_ms,
                content_only=args.content_only,
            )
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
