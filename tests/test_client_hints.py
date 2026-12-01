"""Client Hints at the browser, replay, and session-store boundaries."""

import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from gateway.sessions import MAX_SESSION_BYTES, FileSessionStore, SessionStore, valid_session
from tests.test_probe import load_probe

URL = 'https://source.example/'
HOST = 'source.example'
UA = 'Mozilla/5.0 (X11; Linux x86_64) Chrome/158.0.0.0'
FIREFOX = 'Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Firefox/158.0'
COOKIES = [{'name': 'clearance', 'value': 'fixture', 'domain': HOST, 'path': '/'}]
SESSION = {'ua': UA, 'cookies': COOKIES}
CH = {
    'brands': [
        {'brand': 'Chromium', 'version': '158'},
        {'brand': 'Not.A/Brand', 'version': '24'},
        {'brand': 'Google Chrome', 'version': '158'},
    ],
    'mobile': False,
    'platform': 'Linux',
}
CHROME_HEADERS = {
    'Sec-Ch-Ua': '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
    'Sec-Ch-Ua-Mobile': '?0',
    'Sec-Ch-Ua-Platform': '"Linux"',
}
NO_HINT_HEADERS = {
    'Sec-Ch-Ua': None,
    'Sec-Ch-Ua-Mobile': None,
    'Sec-Ch-Ua-Platform': None,
}
EXPORTED_CH = {'brands': [{'brand': 'Fixture Browser', 'version': '33'}],
               'mobile': True, 'platform': 'Fixture Platform'}
EXPORTED_HEADERS = {
    'Sec-Ch-Ua': '"Fixture Browser";v="33"',
    'Sec-Ch-Ua-Mobile': '?1',
    'Sec-Ch-Ua-Platform': '"Fixture Platform"',
}
BOUNDARY_CH = {'brands': [{'brand': ' ' * 64, 'version': '~' * 64}] * 10,
               'mobile': True, 'platform': ''}

INVALID_HINTS = {
    'null': None,
    'not a mapping': 'bad',
    'extra key': dict(CH, extra=True),
    'missing key': {'brands': CH['brands'], 'mobile': False},
    'empty brands': dict(CH, brands=[]),
    'eleven brands': dict(CH, brands=[CH['brands'][0]] * 11),
    'not a list': dict(CH, brands=CH['brands'][0]),
    'not a brand mapping': dict(CH, brands=['Chromium']),
    'extra brand key': dict(CH, brands=[dict(CH['brands'][0], extra=True)]),
    'extra string brand key': dict(CH, brands=[dict(CH['brands'][0], extra='x')]),
    'missing brand key': dict(CH, brands=[{'brand': 'Chromium'}]),
    'too long brand': dict(CH, brands=[{'brand': 'a' * 65, 'version': '158'}]),
    'too long version': dict(CH, brands=[{'brand': 'Chromium', 'version': '1' * 65}]),
    'empty version': dict(CH, brands=[{'brand': 'Chromium', 'version': ''}]),
    'non-ASCII brand': dict(CH, brands=[{'brand': 'ブラウザ', 'version': '158'}]),
    'non-ASCII version': dict(CH, brands=[{'brand': 'Chromium', 'version': '１５８'}]),
    'CRLF brand': dict(CH, brands=[{'brand': 'Chrom\r\nium', 'version': '1'}]),
    'LF version': dict(CH, brands=[{'brand': 'A', 'version': '1\n'}]),
    'tab version': dict(CH, brands=[{'brand': 'A', 'version': '1\t'}]),
    'non-string version': dict(CH, brands=[{'brand': 'Chromium', 'version': 158}]),
    'non-bool mobile': dict(CH, mobile=1),
    'non-string platform': dict(CH, platform=False),
    'non-ASCII platform': dict(CH, platform='Linuxé'),
    'control character in platform': dict(CH, platform='Linux\n'),
    'too long platform': dict(CH, platform='a' * 33),
}


class ClientHintsProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def hint_headers(self, ua, hints):
        headers = getattr(self.probe, '_client_hint_headers', None)
        self.assertIsNotNone(headers, 'probe must provide Client Hints headers')
        return headers(ua, hints)

    def test_browser_hints_serialize_in_brand_order(self):
        self.assertEqual(self.hint_headers(UA, CH), CHROME_HEADERS)

    def test_browser_hints_preserve_non_default_brand_order(self):
        hints = dict(CH, brands=[
            {'brand': 'Not=A?Brand', 'version': '99'},
            {'brand': 'Google Chrome', 'version': '158'},
            {'brand': 'Chromium', 'version': '158'},
        ])
        self.assertEqual(self.hint_headers(UA, hints)['Sec-Ch-Ua'],
                         '"Not=A?Brand";v="99", "Google Chrome";v="158", "Chromium";v="158"')

    def test_structured_strings_escape_quotes_and_backslashes(self):
        hints = {
            'brands': [{'brand': 'A"B\\C', 'version': '1\\2"3'}],
            'mobile': True,
            'platform': 'X\\Y"Z',
        }
        self.assertEqual(self.hint_headers(UA, hints), {
            'Sec-Ch-Ua': r'"A\"B\\C";v="1\\2\"3"',
            'Sec-Ch-Ua-Mobile': '?1',
            'Sec-Ch-Ua-Platform': r'"X\\Y\"Z"',
        })

    def test_chrome_hints_derived_from_ua(self):
        for system, platform, mobile in (
            ('X11; Linux x86_64', 'Linux', '?0'),
            ('Windows NT 10.0; Win64; x64; Linux', 'Windows', '?0'),
            ('Macintosh; Intel Mac OS X 10_15_7', 'macOS', '?0'),
            ('Intel Mac OS X 10_15_7', 'macOS', '?0'),
            ('Linux; Android 15; Mobile', 'Android', '?1'),
            ('Linux; Android 15', 'Android', '?0'),
            ('X11; CrOS x86_64; Linux', 'Chrome OS', '?0'),
            ('Other OS', 'Unknown', '?0'),
        ):
            with self.subTest(system=system):
                ua = f'Mozilla/5.0 ({system}) Chrome/158.0.0.0'
                expected = CHROME_HEADERS | {
                    'Sec-Ch-Ua-Mobile': mobile, 'Sec-Ch-Ua-Platform': f'"{platform}"',
                }
                self.assertEqual(self.hint_headers(ua, None), expected)

    def test_non_chrome_ua_removes_all_default_hints(self):
        self.assertEqual(self.hint_headers(FIREFOX, None), NO_HINT_HEADERS)

    def curl_chain(self, session, responses):
        def response(status, url, location=None):
            return SimpleNamespace(status_code=status, url=url, content=b'<p>x</p>', history=[],
                                   headers={'location': location} if location else {})

        calls = []
        chain = iter(response(*item) for item in responses)

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return next(chain)

        curl_cffi = ModuleType('curl_cffi')
        requests = ModuleType('curl_cffi.requests')
        requests.Session = lambda: SimpleNamespace(get=get, cookies=Mock(), close=Mock())
        requests.get = get
        curl_cffi.requests = requests
        environment = {'ABG_SESSION': json.dumps(session)} if session is not None else {}
        with patch.dict(sys.modules, {'curl_cffi': curl_cffi, 'curl_cffi.requests': requests}):
            with patch.dict(os.environ, environment, clear=True):
                self.probe.CurlCffiAdapter().navigate(URL)
        return calls

    def test_replay_headers_on_initial_request_and_same_host_redirect(self):
        for session, hints in (
            (dict(SESSION, ch=EXPORTED_CH), EXPORTED_HEADERS),
            (SESSION, CHROME_HEADERS),
            (dict(SESSION, ch=dict(CH, mobile=1)), CHROME_HEADERS),
            (dict(SESSION, ua=FIREFOX), NO_HINT_HEADERS),
        ):
            with self.subTest(session=session):
                calls = self.curl_chain(session, [(302, URL, '/next'), (200, URL + 'next')])
                self.assertEqual([url for url, _ in calls], [URL, URL + 'next'])
                expected = {'User-Agent': session['ua'], **hints}
                self.assertEqual([kw['headers'] for _, kw in calls], [expected, expected])

    def test_cross_host_redirect_restarts_without_replay_headers(self):
        other = 'https://other.invalid/'
        calls = self.curl_chain(dict(SESSION, ch=EXPORTED_CH),
                                [(302, URL, other), (200, other)])
        self.assertEqual([url for url, _ in calls], [URL, URL])
        self.assertNotIn('headers', calls[1][1])
        self.assertEqual(calls[0][1]['headers'], {'User-Agent': UA, **EXPORTED_HEADERS})

    def test_ordinary_request_omits_headers_while_replay_sets_them(self):
        ordinary = self.curl_chain(None, [(200, URL)])
        self.assertNotIn('headers', ordinary[0][1])
        replay = self.curl_chain(SESSION, [(200, URL)])
        self.assertEqual(replay[0][1]['headers'], {'User-Agent': UA, **CHROME_HEADERS})

    def browser_page(self, url, hints):
        def evaluate(script):
            if script == 'navigator.userAgent':
                return UA
            self.assertIn('navigator.userAgentData', script)
            if isinstance(hints, Exception):
                raise hints
            return hints

        return SimpleNamespace(url=url, evaluate=Mock(side_effect=evaluate))

    def test_browser_exports_hints_from_the_supplied_page(self):
        context = SimpleNamespace(cookies=Mock(return_value=COOKIES), pages=[])
        for hints in (CH, BOUNDARY_CH, dict(CH, platform='x' * 32)):
            with self.subTest(hints=hints):
                page = self.browser_page(URL, hints)
                self.assertEqual(self.probe._browser_session(context, page, URL, URL),
                                 dict(SESSION, ch=hints))
                self.assertEqual(page.evaluate.call_args_list[0].args, ('navigator.userAgent',))
                self.assertEqual(page.evaluate.call_count, 2)

    def test_browser_keeps_session_when_hint_evaluation_fails_or_is_invalid(self):
        context = SimpleNamespace(cookies=Mock(return_value=COOKIES))
        for hints in (ValueError('hint evaluation failed'), *INVALID_HINTS.values()):
            with self.subTest(hints=hints):
                page = self.browser_page(URL, hints)
                self.assertEqual(self.probe._browser_session(context, page, URL, URL), SESSION)
                self.assertEqual(page.evaluate.call_count, 2)

    def test_browser_uses_last_page_for_final_host_when_page_is_missing(self):
        blank = self.browser_page('about:blank', None)
        first = self.browser_page(URL, EXPORTED_CH)
        last = self.browser_page(URL + 'final', CH)
        unrelated = self.browser_page('https://unrelated.invalid/', EXPORTED_CH)
        context = SimpleNamespace(cookies=Mock(return_value=COOKIES),
                                  pages=[blank, first, last, unrelated])
        self.assertEqual(self.probe._browser_session(context, None, URL, URL + 'final'),
                         dict(SESSION, ch=CH))
        blank.evaluate.assert_called_once_with('navigator.userAgent')
        first.evaluate.assert_not_called()
        last.evaluate.assert_called_once()
        unrelated.evaluate.assert_not_called()

    def test_browser_skips_hints_if_no_page_matches_final_host(self):
        blank = self.browser_page('about:blank', EXPORTED_CH)
        context = SimpleNamespace(cookies=Mock(return_value=COOKIES), pages=[blank])
        self.assertEqual(self.probe._browser_session(context, None, URL, URL), SESSION)
        blank.evaluate.assert_called_once_with('navigator.userAgent')
        # A later matching page enables export without changing the UA page.
        context.pages.append(self.browser_page(URL, CH))
        self.assertEqual(self.probe._browser_session(context, None, URL, URL),
                         dict(SESSION, ch=CH))

    def session_in(self, session):
        with patch.dict(os.environ, {'ABG_SESSION': json.dumps(session)}):
            return self.probe._session_in()

    def test_session_import_drops_only_invalid_hints(self):
        expected = {'ua': UA, 'cookies': [('clearance', 'fixture', HOST, '/')]}
        self.assertEqual(self.session_in(SESSION), expected)
        for case, hints in INVALID_HINTS.items():
            with self.subTest(case=case):
                self.assertEqual(self.session_in(dict(SESSION, ch=hints)), expected)
        for hints in (CH, BOUNDARY_CH, dict(CH, platform='x' * 32)):
            with self.subTest(hints=hints):
                self.assertEqual(self.session_in(dict(SESSION, ch=hints)),
                                 dict(expected, ch=hints))


class ClientHintsStoreTests(unittest.TestCase):
    def test_valid_session_accepts_only_well_formed_optional_hints(self):
        self.assertTrue(valid_session(SESSION))
        for case, hints in INVALID_HINTS.items():
            with self.subTest(case=case):
                self.assertFalse(valid_session(dict(SESSION, ch=hints)))
        for hints in (CH, BOUNDARY_CH, dict(CH, platform='x' * 32)):
            with self.subTest(hints=hints):
                self.assertTrue(valid_session(dict(SESSION, ch=hints)))

    def test_serialized_session_limit_counts_hints(self):
        session = dict(SESSION, ch=CH, cookies=[
            {'name': f'n{i}', 'value': 'v' * 4000} for i in range(8)
        ])
        session['cookies'].append({'name': 'tail', 'value': ''})
        session['cookies'][-1]['value'] = 'v' * (MAX_SESSION_BYTES - len(json.dumps(session)))
        self.assertTrue(valid_session(session))
        session['cookies'][-1]['value'] += 'v'
        self.assertFalse(valid_session(session))
        session.pop('ch')
        self.assertTrue(valid_session(session))

    def test_stores_return_independent_copies_of_hints(self):
        with tempfile.TemporaryDirectory() as directory:
            for store in (SessionStore(), FileSessionStore(directory)):
                with self.subTest(store=type(store).__name__):
                    session = dict(SESSION, ch=deepcopy(CH))
                    store.put(HOST, session)
                    fetched = store.get(HOST)
                    self.assertEqual(fetched, dict(SESSION, ch=CH))
                    fetched['ch']['brands'][0]['brand'] = 'changed'
                    fetched['ch']['brands'].pop()
                    fetched['ch']['platform'] = 'changed'
                    self.assertEqual(store.get(HOST), dict(SESSION, ch=CH))

    def test_checked_drop_keeps_sessions_with_different_hints(self):
        with tempfile.TemporaryDirectory() as directory:
            for store in (SessionStore(), FileSessionStore(directory)):
                with self.subTest(store=type(store).__name__):
                    current = dict(SESSION, ch=CH)
                    store.put(HOST, current)
                    store.drop(HOST, dict(SESSION, ch=dict(CH, mobile=True)))
                    self.assertEqual(store.get(HOST), current)
                    store.drop(HOST, SESSION)
                    self.assertEqual(store.get(HOST), current)
                    store.drop(HOST, deepcopy(current))
                    self.assertIsNone(store.get(HOST))
