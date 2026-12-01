"""Чекер M32: AWS WAF и DataDome распознаются, настоящие страницы — нет.

Владеет постановщик; исполнитель его не правит. Запуск из корня клона:
  python3 docs/specs/checks/m32_vendor_detector.py      ->  печатает `ok`

Без сети и без браузера: настоящие тела и заголовки из tests/fixtures/
(снято 01.12.2026). Каждая отрицательная проверка отделяет ПРИЧИНУ: один
признак без второго, правильный признак на чужом статусе, имя заголовка в
значении другого заголовка.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT))
FAILURES = []

AWS_CHALLENGE = "awswaf_challenge_202.html"
AWS_CAPTCHA = "awswaf_captcha_405.html"
AWS_SDK_PAGE = "awswaf_sdk_page_200.html"
DD_DEVICE = "datadome_device_check_403.html"
DD_CAPTCHA = "datadome_captcha_403.html"
DD_DEVICE_CF = "datadome_device_check_cf_jsd_403.html"
REAL = "real_page_head.html"


def load_probe():
    path = ROOT / "bench" / "providers" / "docker" / "probe.py"
    spec = importlib.util.spec_from_file_location("m32_probe", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def body(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


META = json.loads((FIXTURES / "waf_vendor_headers.json").read_text(encoding="utf-8"))


def headers(name):
    return dict(META[name]["headers"])


def check(label, actual, expected):
    if actual != expected:
        FAILURES.append(f"{label}: ожидалось {expected!r}, получено {actual!r}")


def detector(probe):
    d = probe.detect_challenge
    # Положительные: заголовок и тело вместе, затем одно тело (заголовков нет).
    check("aws challenge 202 + заголовки", d(202, headers(AWS_CHALLENGE), body(AWS_CHALLENGE)),
          ("javascript_required", ("header_awswaf_challenge", "body_awswaf_challenge")))
    check("aws challenge 202 без заголовков", d(202, None, body(AWS_CHALLENGE)),
          ("javascript_required", ("body_awswaf_challenge",)))
    check("aws challenge 202 пустые заголовки", d(202, {}, body(AWS_CHALLENGE)),
          ("javascript_required", ("body_awswaf_challenge",)))
    check("aws captcha 405 + заголовки", d(405, headers(AWS_CAPTCHA), body(AWS_CAPTCHA)),
          ("captcha", ("body_captcha", "header_awswaf_captcha", "body_awswaf_captcha")))
    check("aws captcha 405 без заголовков", d(405, None, body(AWS_CAPTCHA)),
          ("captcha", ("body_captcha", "body_awswaf_captcha")))
    check("datadome rt:i 403 + заголовки", d(403, headers(DD_DEVICE), body(DD_DEVICE)),
          ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")))
    check("datadome rt:i 403 без заголовков", d(403, None, body(DD_DEVICE)),
          ("suspected", ("body_captcha", "body_datadome_device_check")))
    check("datadome rt:c 403 + заголовки", d(403, headers(DD_CAPTCHA), body(DD_CAPTCHA)),
          ("captcha", ("body_captcha", "header_datadome", "body_datadome_captcha")))
    check("datadome rt:c 403 без заголовков", d(403, None, body(DD_CAPTCHA)),
          ("captcha", ("body_captcha", "body_datadome_captcha")))
    # g2: server cloudflare, только x-datadome; пассивный JSD Cloudflare не мешает.
    check("datadome rt:i + CF JSD 403", d(403, headers(DD_DEVICE_CF), body(DD_DEVICE_CF)),
          ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")))
    only_server = {"server": "DataDome"}
    check("datadome server: DataDome без x-datadome", d(403, only_server, body(DD_DEVICE)),
          ("suspected", ("body_captcha", "header_datadome", "body_datadome_device_check")))

    # Имя заголовка AWS — без учёта регистра, значение — после strip().lower().
    check("aws заголовок с регистром и пробелами", d(202, {"X-Amzn-Waf-Action": " Challenge "}, body(AWS_CHALLENGE)),
          ("javascript_required", ("header_awswaf_challenge", "body_awswaf_challenge")))
    check("aws заголовок CAPTCHA", d(405, {"x-amzn-waf-action": "CAPTCHA"}, body(AWS_CAPTCHA)),
          ("captcha", ("body_captcha", "header_awswaf_captcha", "body_awswaf_captcha")))
    # Заголовок AWS только подтверждает тело: сам он вердикт не решает (у
    # scrapling заголовки бывают от ПЕРВОГО ответа цепочки).
    check("aws заголовок challenge, пустое тело", d(202, {"x-amzn-waf-action": "challenge"}, ""),
          ("none", ()))
    check("aws заголовок captcha, пустое тело", d(405, {"x-amzn-waf-action": "captcha"}, ""),
          ("none", ()))
    for status, value in ((200, "challenge"), (200, "captcha"), (405, "challenge"), (202, "captcha")):
        check(f"aws заголовок {value} на {status}",
              d(status, {"x-amzn-waf-action": value}, body(REAL)), ("none", ()))
    for value in ("block", "challenge-x", "", "allow"):
        check(f"aws заголовок со значением {value!r}",
              d(202, {"x-amzn-waf-action": value}, body(REAL)), ("none", ()))
    # Конфликт решает тело: заголовок другого вида не именуется и не решает
    # (у scrapling он бывает устаревшим, от первого ответа цепочки).
    check("aws заголовок captcha + тело challenge", d(202, {"x-amzn-waf-action": "captcha"}, body(AWS_CHALLENGE)),
          ("javascript_required", ("body_awswaf_challenge",)))
    check("aws заголовок challenge + тело captcha", d(405, {"x-amzn-waf-action": "challenge"}, body(AWS_CAPTCHA)),
          ("captcha", ("body_captcha", "body_awswaf_captcha")))

    # Ложные срабатывания: причина отделена.
    expose_only = {"access-control-expose-headers": "x-amzn-waf-action"}
    check("имя x-amzn-waf-action только в значении expose-headers",
          d(202, expose_only, body(REAL)), ("none", ()))
    check("expose-headers с телом AWS: заголовок не именуется",
          d(202, expose_only, body(AWS_CHALLENGE)), ("javascript_required", ("body_awswaf_challenge",)))
    check("expose-headers с телом AWS captcha: заголовок не именуется",
          d(405, {"access-control-expose-headers": "x-amzn-waf-action", "x-amz-waf": "captcha"},
            body(AWS_CAPTCHA)), ("captcha", ("body_captcha", "body_awswaf_captcha")))
    check("202 API без заголовка и маркеров", d(202, {"content-type": "application/json"},
                                               '{"status":"accepted","id":"42"}'), ("none", ()))
    for h in (headers(AWS_SDK_PAGE), None):
        check(f"cityline 200 c SDK captcha-sdk.awswaf.com headers={h is not None}",
              d(200, h, body(AWS_SDK_PAGE)), ("none", ("body_captcha",)))
    # Тело AWS решает только на 202/405: статья с примером заглушки на 200
    # или 404 — контент.
    for status in (200, 404, 403):
        check(f"тело aws challenge на {status}", d(status, None, body(AWS_CHALLENGE)),
              ("access_denied", ("status_403",)) if status == 403 else ("none", ()))
        check(f"тело aws captcha на {status}", d(status, None, body(AWS_CAPTCHA))[0],
              {200: "none", 404: "none", 403: "access_denied"}[status])
    # Каждый вид AWS — только на своём статусе.
    check("тело aws challenge на 405", d(405, headers(AWS_CAPTCHA), body(AWS_CHALLENGE)), ("none", ()))
    check("тело aws captcha на 202", d(202, headers(AWS_CHALLENGE), body(AWS_CAPTCHA)),
          ("none", ("body_captcha",)))
    goku_only = body(REAL) + '<script>window.gokuProps = {"key":"k"};</script>'
    sdk_only = body(REAL) + '<script>AwsWafIntegration.getToken().then(load);</script>'
    check("только gokuProps на 202", d(202, None, goku_only), ("none", ()))
    check("только AwsWafIntegration на 202 (SDK)", d(202, None, sdk_only), ("none", ()))
    check("datadome кука на настоящей 200",
          d(200, headers("datadome_200_control"), body(REAL)), ("none", ()))
    check("тело datadome на 200 с заголовками DataDome",
          d(200, headers(DD_DEVICE), body(DD_DEVICE)), ("none", ("body_captcha",)))
    check("тело datadome rt:c на 429", d(429, headers(DD_CAPTCHA), body(DD_CAPTCHA)),
          ("rate_limited", ("body_captcha", "status_429")))
    check("заголовки DataDome на 403 без var dd=", d(403, headers(DD_DEVICE), body(REAL)),
          ("access_denied", ("status_403",)))
    spaced = body(DD_CAPTCHA).replace("var dd={'rt':'c'", "var dd = { 'rt' : 'c'")
    check("datadome с пробелами в var dd", d(403, None, spaced),
          ("captcha", ("body_captcha", "body_datadome_captcha")))
    unknown_rt = body(DD_DEVICE).replace("'rt':'i'", "'rt':'b'")
    check("datadome rt:b (неизвестный)", d(403, headers(DD_DEVICE), unknown_rt),
          ("access_denied", ("body_captcha", "status_403")))
    no_host = body(DD_CAPTCHA).replace("captcha-delivery.com", "cdn.example")
    check("var dd= без captcha-delivery.com", d(403, headers(DD_CAPTCHA), no_host),
          ("access_denied", ("status_403",)))
    no_dd = body(DD_CAPTCHA).replace("var dd=", "var xx=")
    check("captcha-delivery.com без var dd=", d(403, headers(DD_CAPTCHA), no_dd),
          ("access_denied", ("body_captcha", "status_403")))
    # Приоритет Cloudflare-заголовка сохраняется.
    check("cf-mitigated выше AWS", d(202, {"cf-mitigated": "challenge"}, body(AWS_CHALLENGE)),
          ("suspected", ("header_cf_mitigated",)))
    # Байтовое тело.
    check("aws challenge байтами", d(202, None, body(AWS_CHALLENGE).encode()),
          ("javascript_required", ("body_awswaf_challenge",)))


def provenance(probe):
    expected = {
        "header_awswaf_challenge": "fixture:" + AWS_CHALLENGE,
        "body_awswaf_challenge": "fixture:" + AWS_CHALLENGE,
        "header_awswaf_captcha": "fixture:" + AWS_CAPTCHA,
        "body_awswaf_captcha": "fixture:" + AWS_CAPTCHA,
        "header_datadome": "fixture:" + DD_DEVICE,
        "body_datadome_device_check": "fixture:" + DD_DEVICE,
        "body_datadome_captcha": "fixture:" + DD_CAPTCHA,
    }
    for name, origin in expected.items():
        check(f"RULE_PROVENANCE[{name}]", probe.RULE_PROVENANCE.get(name), origin)


def product():
    from bench.escalate import Step
    from bench.models import ChallengeType as C, FailureReason as F, FetchResult
    from gateway.models import ProviderReply
    from gateway.product import ProductRequest, accept_page, run_product

    def page(status, challenge, provider="curl_cffi"):
        return FetchResult(provider, "test", "https://a.invalid/", "https://a.invalid/", status,
                           "<p>visible</p>", "visible", 1, 0, 0, 0.0, 14, 0, F.none, challenge)

    cases = (
        (405, C.captcha, F.interactive_challenge),
        (403, C.captcha, F.interactive_challenge),
        (202, C.javascript_required, F.javascript_required),
        (403, C.suspected, F.http_403),
        (403, C.javascript_required, F.http_403),
        (403, C.access_denied, F.http_403),
        (403, C.ip_blocked, F.ip_blocked),
        (429, C.captcha, F.http_429),
        (429, C.suspected, F.challenge_suspected),
        (401, C.javascript_required, F.javascript_required),
        (405, C.none, F.content_mismatch),
        (404, C.captcha, F.content_mismatch),
        (401, C.captcha, F.content_mismatch),
        (400, C.captcha, F.content_mismatch),
        (404, C.suspected, F.content_mismatch),
        (200, C.captcha, F.interactive_challenge),
        (202, C.none, F.none),
    )
    for status, challenge, reason in cases:
        check(f"accept_page {status} {challenge.value}", accept_page(page(status, challenge))[1], reason)

    def ladder(first):
        replies = iter([first, page(200, C.none, "patchright")])
        outcome = run_product(ProductRequest("https://a.invalid/"),
                              lambda step, budget: ProviderReply(next(replies)))
        return [(a.provider, a.error_type, a.next_step) for a in outcome.attempts], outcome.step

    check("лестница: AWS captcha 405 сразу человеку", ladder(page(405, C.captcha)),
          ([("curl_cffi", F.interactive_challenge, Step.human)], Step.human))
    check("лестница: DataDome captcha 403 сразу человеку", ladder(page(403, C.captcha)),
          ([("curl_cffi", F.interactive_challenge, Step.human)], Step.human))
    check("лестница: капча на 404 — прежний give_up", ladder(page(404, C.captcha)),
          ([("curl_cffi", F.content_mismatch, Step.give_up)], Step.give_up))
    check("лестница: AWS challenge 202 в браузер", ladder(page(202, C.javascript_required)),
          ([("curl_cffi", F.javascript_required, Step.browser),
            ("patchright", F.none, Step.stop)], Step.stop))
    check("лестница: DataDome rt:i 403 в браузер", ladder(page(403, C.suspected)),
          ([("curl_cffi", F.http_403, Step.browser),
            ("patchright", F.none, Step.stop)], Step.stop))


PATHOLOGICAL = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import importlib.util
spec = importlib.util.spec_from_file_location("m32_redos", sys.argv[1] + "/bench/providers/docker/probe.py")
probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe)
bodies = ("captcha-delivery.com " + "var dd={'x':'" * 100000,
          "captcha-delivery.com " + "var dd={" * 200000,
          "captcha-delivery.com var dd={" + "'rt' " * 200000,
          "captcha-delivery.com " + "var dd={'x':'" * 100000 + "}")
for body in bodies:
    probe.detect_challenge(403, None, body)
print("done")
"""


def pathological():
    # Незакрытые `var dd={` подряд (и с поздней `}` в конце): квадратичная регулярка уходит в минуты,
    # линейный разбор укладывается в доли секунды (эталон: < 0,1 с на тело).
    try:
        out = subprocess.run([sys.executable, "-c", PATHOLOGICAL, str(ROOT)], capture_output=True,
                             text=True, timeout=10).stdout.strip()
    except subprocess.TimeoutExpired:
        out = "timeout"
    check("патологические тела DataDome за 10 с", out, "done")


def main():
    probe = load_probe()
    for part in (lambda: detector(probe), lambda: provenance(probe), product, pathological):
        try:
            part()
        except Exception as exc:  # noqa: BLE001 - чекер обязан дойти до сводки
            FAILURES.append(f"исключение: {type(exc).__name__}: {exc}")
    if FAILURES:
        print("\n".join(FAILURES))
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
