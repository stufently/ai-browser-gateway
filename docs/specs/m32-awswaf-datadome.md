# M32 — детектор AWS WAF и DataDome

## Шапка и где работать

Репозиторий ai-browser-gateway, 01.12.2026. Спеку написали до приёмки
двух предыдущих вех: исправления обновления зависимостей (M30) и Client
Hints (M31). Все три правят `bench/providers/docker/probe.py`; обе вехи
приняты и влиты в `main`, BASE стоит после них. Номера строк ниже сверены
с BASE.

BASE_SHA: 206dbb803ec325da17bf7a38f7225fa26357403d (тот же sha стоит в AC-009)

Образ живых критериев: `abg-m32-oneshot:base` (локальный, ID
`sha256:f562238e30f951412eee66171c8a9044ec08cf4936a545854a3704447f889ead`):
one-shot, собранный постановщиком из `deploy/Dockerfile.oneshot` дерева
BASE. Он уже есть на хосте; код вехи монтируется поверх него в AC-005…AC-008.

Клон делается от вершины `main` не раньше BASE_SHA и только через
`make_clone.sh`: критерий границ считает дифф от
`git merge-base HEAD origin/main`. Исполнитель — `cx`. Мутации по новым
тестам потом гоняет постановщик отдельным прогоном (Opus-субагент, не
автор кода).

Новая ветка: `m32-awswaf-datadome`. Живое дерево постановщика не трогать.
git pull в клоне не делать; push в origin запрещён, работу заберёт постановщик через `git fetch` из клона.

## Задача и почему

Выпуск 0.1.9 не распознаёт две распространённые защиты:

1. **AWS WAF challenge.** Ответ `202`, заголовок `x-amzn-waf-action: challenge`,
   тело ~1,4 КБ с пустым `<title>`, `window.gokuProps`,
   `token.awswaf.com/…/challenge.js` и `AwsWafIntegration.getToken()`
   с перезагрузкой страницы. Детектор отвечает `none`, и шлюз отдаёт эту
   заглушку как `ok:true`: на imdb, dribbble и binance её принял curl_cffi,
   на amazon — patchright (202 через 0,8 с, перезагрузки он не дождался).
   Нужно вернуть `javascript_required`. Тогда curl_cffi уйдёт в браузер
   (`accept_page` для 2xx), а patchright включит уже существующее ожидание
   перезагрузки (`_await_reload`).
2. **AWS WAF CAPTCHA.** Ответ `405`, `x-amzn-waf-action: captcha`, `<title>Human Verification</title>`,
   `captcha.awswaf.com/…/captcha.js`, `CaptchaScript.renderCaptcha`.
   Сейчас получается `none`, потом `content_mismatch`, потом `give_up`.
   Нужно: `captcha`, затем `interactive_challenge`, затем `human`.
3. **DataDome.** Ответ `403` с телом `var dd={'rt':'…', …}` и скриптом
   `ct.captcha-delivery.com/{i,c}.js`, обычно ещё `x-datadome: protected`
   и/или `server: DataDome`. При `rt:'i'` это проверка устройства: браузер
   иногда её проходит (etsy прошёл scrapling в прогоне 0.1.9). При
   `rt:'c'` это капча. Сейчас оба случая дают `access_denied`/`http_403`,
   то есть браузеры, а потом `human`. Нужно: `rt:'i'` → `suspected`
   (маршрут тот же, browser), `rt:'c'` → `captcha`, затем
   `interactive_challenge`, затем `human` сразу, без браузеров.

Что сломается и чинится в этой же вехе:
`tests/test_detect.py::RuleProvenanceTests::test_provenance_covers_every_rule_and_nothing_else`
перечисляет все имена правил. В него надо добавить семь новых имён, других
правок в этом тесте нет.

## Что проверено вживую, а что предположение

Проверено постановщиком 01.12.2026. Docker запускался под 1002:1002, образ
`python:3.14.7-slim-bookworm@sha256:82bc…dff56`, выпуск
one-shot 0.1.9 (`sha256:1b371cfb…3ca0`).

- **Существующий код** (прочитаны тела функций):
  - `detect_challenge(status, headers, body)` (`probe.py`, ~607) — чистая
    функция. `headers` бывает `None` или словарём, имена сводятся к нижнему
    регистру (`folded`). Порядок решений такой: вердикт заголовка
    `cf-mitigated`, затем `body_enough` (Cloudflare), затем виджет капчи
    при `captcha_confirmed`, затем Qrator, PX, Akamai, затем статус
    403/429, иначе `none`. Возвращаемые имена правил:
    `body_names + captcha_names (+ имя вендора)`.
  - `_header_value(raw)` (~578) берёт первый элемент списка или кортежа и
    приводит его к `str`.
  - `RULE_PROVENANCE` (~417): у каждого имени правила есть провенанс.
    Тесты `RuleProvenanceTests` проверяют, что множество имён совпадает с
    перечисленным, что указанная фикстура существует и что правило
    `assumed` в одиночку вердикт не решает.
  - Заголовки у ступеней. curl_cffi передаёт заголовки ответа. Patchright
    (`PlaywrightAdapter.navigate`, ~1597) передаёт заголовки последнего
    документа главного фрейма (`_normalize_headers(latest.headers)`) и
    зовёт `_await_reload`, если `latest is not response` или вердикт
    `javascript_required`. `_await_reload` (~1701) ждёт до
    `JS_CHALLENGE_WAIT_MS` (15 с), пока вердикт нового документа не
    перестанет быть `javascript_required`; не дождался — `err:
    javascript_required`. Scrapling (`ScraplingAdapter.navigate`, ~2062) берёт заголовки последнего
    документа, если его статус совпал. Иначе берёт заголовки ответа
    scrapling, а это заголовки ПЕРВОГО ответа цепочки (M24), то есть они
    могут быть устаревшими. `detect_challenge(status, None, body)`
    вызывается в запасном пути scrapling. Поэтому каждое новое правило
    обязано работать и при `headers=None`, по одному телу. Заголовки
    вендоров поэтому только подтверждают тело и сами вердикт не решают
    (устаревший `x-amzn-waf-action` у scrapling на настоящей 200 или 202
    ничего не меняет).
  - `accept_page` (`gateway/product.py`, ~59). Ветка `403` возвращает
    `http_403` (или `ip_blocked`) при ЛЮБОМ `challenge`. Ветка «не 2xx,
    4xx» пропускает только `javascript_required` (Qrator 401), всё
    остальное становится `content_mismatch`. На 2xx `captcha` даёт
    `interactive_challenge`, `javascript_required` даёт `javascript_required`.
    В `run_product` `interactive_challenge` ведёт в `human` сразу,
    `content_mismatch` — в `give_up`, а `http_403` и `javascript_required`
    — в следующую браузерную ступень.
- **Текущие вердикты (BASE) на фикстурах вехи** — заголовки из
  `tests/fixtures/waf_vendor_headers.json`. Вердикт с заголовками и без
  них совпадает:
  `awswaf_challenge_202` → `("none", ())`;
  `awswaf_captcha_405` → `("none", ("body_captcha",))`, `accept_page` →
  `content_mismatch`; `awswaf_sdk_page_200` → `("none", ("body_captcha",))`;
  все три фикстуры DataDome → `("access_denied", ("body_captcha", "status_403"))`;
  контроль DataDome 200 (`real_page_head.html` + заголовки vinted) →
  `("none", ())`. Чекер `m32_vendor_detector.py` на BASE падает по делу
  (30 расхождений, первое — `aws challenge 202 + заголовки`), а все его контрольные (отрицательные) проверки уже
  проходят: они стерегут регрессию.
- **Эталон постановщика** (черновая копия вне репо по правилам ниже):
  чекер вехи печатает `ok`, полный сьют 961 тест зелёный после
  дописывания семи имён в тест провенанса, замороженные пробы зелёные,
  чекеры M24/M25/M27 печатают `ok`. Чекер границ `m32_scope.py` на эталоне
  `ok`; на копии с изменённым `JS_CHALLENGE_WAIT_MS`, `_await_reload` и
  старым тестом `JsChallengeReloadTests` — отказ с именами всех трёх; на
  копии с `setUp` и `@skip`-тестом в существующем классе и `setUpModule` —
  отказ по всем трём, `load_tests` через импорт с псевдонимом — тоже
  отказ. Чекер детектора на копии эталона с прежней регуляркой `[^}]*?`
  (в том числе с предварительной проверкой наличия `}`) — отказ
  «патологические тела DataDome за 10 с». Команды живых критериев
  прогнаны постановщиком на подставленных ответах (тела фикстур): pass,
  `BLOCKED` (rc 3) без заглушки, `FAIL: вердикт пробы` (rc 4) и rc 1 при
  неверном маршруте.
  (Живой прогон ниже — на ранней версии эталона, где заголовок AWS решал
  сам; на этих целях тело и заголовок приходят вместе, исход тот же.)
- **Живой прогон эталона** (образ 0.1.9 с примонтированными `bench/`,
  `gateway/`, `probe.py`; бюджет 90 с; по одному запросу на цель):
  - imdb: curl_cffi `202 javascript_required → browser`, patchright
    `200 none` за 3,3 с, текст «The Shawshank Redemption (1994) - IMDb»;
  - amazon: то же, patchright `200` за 2,1 с, настоящая главная;
  - uitinvlaanderen: одна попытка, `405 captcha interactive_challenge`, `human`;
  - etsy (`rt:'i'`): три попытки по `403`, `human` за 7 с при `suspected`.
    Для сравнения: в черновике с `javascript_required` patchright ждал
    перезагрузку 15 с впустую (общее время 21 с). Отсюда решение
    `rt:'i'` → `suspected`;
  - tripadvisor в этом прогоне отдал `rt:'i'` (в разведке был `rt:'c'`):
    вариант `rt` у одной цели меняется от запроса к запросу.
- **Перепроверка на BASE (после M30/M31)**: эталон наложен на BASE без
  конфликтов; чекер детектора на BASE — те же 30 расхождений, на эталоне
  `ok`; сьют 961 тест, замороженные пробы, чекеры M24/M25/M27 и
  `m32_scope.py` — зелёные. Живые AC-005…AC-008 на образе
  `abg-m32-oneshot:base`, по одному прогону: все rc 0 (imdb — patchright
  `200` за 3,6 с; uitinvlaanderen — `405 captcha` → `human`; tripadvisor
  отдал `rt:'i'` → `suspected` → браузеры → `human`; cityline — `200`
  первой ступенью).

Предположения (честно):
- Patchright проходит AWS challenge после ожидания перезагрузки. Это
  видно 2 из 2 раз, но гарантии нет. AC-005 фиксирует исход как замер и
  веху на нём не валит.
- AWS отдаёт challenge только с `202`, CAPTCHA только с `405` (5 из 5
  замеров; так же в документации AWS WAF «CAPTCHA and Challenge actions»).
  На этом держится защита от статьи с примером заглушки на 200/404.
- Риск, принятый сознательно: строка `'rt':'c'` внутри значения другого
  поля объекта `dd` перед настоящим `rt` даст неверный вид (разбор не
  учитывает строковые литералы JS); в замеренных телах `rt` — первое поле.
- Риск, принятый сознательно: страница `403` с цитатой заглушки DataDome
  (`var dd={'rt':'c'…}` и `captcha-delivery.com`) уйдёт к человеку.
- `gokuProps` вместе с `AwsWafIntegration` встречаются только на
  заглушке. На настоящей странице с SDK (cityline) есть только
  `captcha-sdk.awswaf.com/jsapi.js`. Страница с интеграцией
  `AwsWafIntegration` на самом сайте не замерена.
- Значения `rt`, кроме `i` и `c`, не замерены. Для них правило DataDome не
  срабатывает (поведение BASE).

## Решения постановщика

Новая функция-помощник рядом с `detect_challenge` (имя на выбор
исполнителя) считает имена вендорных правил по `status`, `folded` (или
`None`) и `text` (тело после той же нормализации, что и сейчас).

**AWS WAF** (только когда в `text` есть обе подстроки `gokuProps` и
`AwsWafIntegration`, с учётом регистра; каждый вид — только на своём
статусе):
- `body_awswaf_captcha`: есть ещё `CaptchaScript.renderCaptcha` и
  `status == 405`;
- `body_awswaf_challenge`: `CaptchaScript.renderCaptcha` нет и
  `status == 202`;
- вид не совпал со статусом (challenge на 405, captcha на 202, любое тело
  AWS на 200/403/404) — правило AWS не срабатывает вовсе, вердикт как на
  BASE (например, 405 с примером challenge → `("none", ())`);
- `header_awswaf_challenge` пишется в имена, только когда сработало
  `body_awswaf_challenge`, а `header_awswaf_captcha` — только при
  `body_awswaf_captcha`. Условие для обоих: в `folded` есть ключ ровно
  `x-amzn-waf-action` (сравнивается ИМЯ заголовка, а не подстрока в
  значениях других заголовков), а `_header_value(…).strip().lower()` равно
  виду тела (`"challenge"` / `"captcha"`). Заголовок другого вида не
  пишется: у scrapling он может быть устаревшим. Заголовок вердикт не
  решает и не меняет: вид определяет тело. 202 с заголовком и пустым телом
  остаётся `none` и уходит в браузер по `content_missing`.

**DataDome** (только при `status == 403`):
- тело: в `text.lower()` есть `captcha-delivery.com`; `rt` ищется ЛИНЕЙНО
  и только у ПЕРВОГО открытия объекта: регулярка
  `var[ \t\r\n]{1,16}dd[ \t\r\n]{0,16}=[ \t\r\n]{0,16}\{` (`search`),
  затем окно `text[конец_совпадения : конец_совпадения + 512]`, обрезанное
  по первой `}`, и в окне — `['"]rt['"][ \t\r\n]{0,16}:[ \t\r\n]{0,16}['"]([a-z])['"]`.
  Регулярка с `[^}]*?` по всему телу запрещена: на теле из повторяющихся
  незакрытых `var dd={` она квадратична (замер постановщика: 1,3 МБ — больше
  120 с, линейный разбор — 0,08 с; на BASE то же тело — 0,08 с). Чекер
  гоняет четыре патологических тела (одно — с поздней `}` в конце) в
  подпроцессе с пределом 10 с.
  `rt == "i"` даёт `body_datadome_device_check`, `rt == "c"` —
  `body_datadome_captcha`, любое другое значение или его отсутствие —
  ничего (и заголовок тогда тоже не именуется);
- `header_datadome` пишется в имена, только когда одно из правил тела
  сработало, а в `folded` `x-datadome` со значением `protected` или
  `server` со значением `datadome` (после `strip().lower()`). Сам по себе
  заголовок вердикт не решает: кука и заголовки DataDome бывают и на
  настоящей 200.

**Вердикт вендора:** `captcha`, если есть `body_awswaf_captcha` или
`body_datadome_captcha`. Иначе `javascript_required`, если есть
`body_awswaf_challenge`. Иначе `suspected`, если есть
`body_datadome_device_check`. Иначе вендора нет.

**Место в `detect_challenge`:** сразу после ветки виджета капчи и до
Qrator. Вердикт заголовка `cf-mitigated`, `body_enough` и виджет
сохраняют приоритет. Имена возвращаются как
`body_names + captcha_names + vendor_names`. Порядок `vendor_names`:
`header_awswaf_*`, `body_awswaf_*`, `header_datadome`, `body_datadome_*`.
Чекер сверяет кортежи точно.

**`RULE_PROVENANCE`** — семь новых записей:
`header_awswaf_challenge` и `body_awswaf_challenge` →
`fixture:awswaf_challenge_202.html`; `header_awswaf_captcha` и
`body_awswaf_captcha` → `fixture:awswaf_captcha_405.html`;
`header_datadome` и `body_datadome_device_check` →
`fixture:datadome_device_check_403.html`; `body_datadome_captcha` →
`fixture:datadome_captcha_403.html`.

**`accept_page`:** первой проверкой после проверки типа `status` (до ветки
`403`):
`if status in (403, 405) and result.challenge == C.captcha: return False, F.interactive_challenge`.
Только эти два статуса: прочие 4xx с капчей (404, 401, 400) сохраняют
прежний исход `content_mismatch` → `give_up`, `429` — `http_429`; это
стражи в чекере. Следствие, принятое сознательно: обычный виджет капчи на
`403` (вердикт `captcha` по существующему правилу) теперь тоже идёт к
человеку, а не в браузер. Различить вендора по `ChallengeType` нельзя, а
браузер такой виджет не решает (клик Turnstile M25 срабатывает только на
заглушке Cloudflare с `cf-mitigated`, а она даёт `suspected`, не `captcha`).

## Что сделать

Разрешённые файлы:
- `bench/providers/docker/probe.py`: только `detect_challenge`, новый
  помощник и регулярка рядом с ним, `RULE_PROVENANCE`;
- `gateway/product.py`: только `accept_page`;
- `tests/test_detect.py`: новые тесты; из существующих менять можно только
  `test_provenance_covers_every_rule_and_nothing_else` (дописать семь имён);
- `tests/test_probe.py`, `tests/test_gateway_product.py`: только новые тесты.

Чекер `m32_scope.py` (AC-009) сверяет исходники с BASE: в существующие
тестовые классы можно добавлять ТОЛЬКО новые методы `test_*` без
декораторов (никаких `setUp`/`setUpClass`/помощников/`@skip`/`@patch` —
используй `with patch…`). Помощники и фикстуры — в новых классах или на
верхнем уровне; модульные хуки (`setUpModule`, `tearDownModule`,
`load_tests`, в том числе через импорт с псевдонимом) запрещены. В `gateway/product.py` новых имён нет, в
`probe.py` новые верхнеуровневые имена разрешены (помощник, регулярки).

Тесты (`unittest`, без сети). Тела берутся только из фикстур, заголовки —
из `waf_vendor_headers.json`. У каждого отрицательного теста проверяется
ПРИЧИНА:
- все шесть фикстур: точные кортежи с заголовками и без них, как в чекере;
- отрицательные: имя `x-amzn-waf-action` только в значении
  `access-control-expose-headers` — и с обычным телом, и с телом AWS
  (заголовок не именуется); заголовок AWS другого вида, чем тело;
  202 от API без заголовка; cityline 200;
  только `gokuProps` и только `AwsWafIntegration`; тело AWS на 200/404/403;
  тело challenge на 405 и тело captcha на 202;
  заголовок AWS с пустым телом и не на своём статусе; тело DataDome на 200 и
  на 429; заголовки DataDome на 403 без `var dd=`; `rt:'b'`; `var dd=` без
  `captcha-delivery.com`; `captcha-delivery.com` без `var dd=`;
- `cf-mitigated` по-прежнему выше AWS;
- патологическое тело DataDome (≥1 МБ повторяющихся незакрытых `var dd={`)
  обрабатывается быстрее 2 с (страж; на BASE зелёный);
- patchright (поддельная страница, по образцу `JsChallengeReloadTests`):
  - первый документ `202` с телом `awswaf_challenge_202.html` и
    перезагрузкой на `200` — результат `200` и тело настоящей страницы;
  - тот же `202` без перезагрузки — `err == "javascript_required"` в
    пределах ожидания;
  - `403` с `datadome_device_check_403.html` — ожидания перезагрузки нет
    (`waited == 0`), результат `403`;
- `accept_page` и `run_product`: `405`/`403` + `captcha` дают `human` за
  одну попытку; `202` + `javascript_required` → браузер; `429` + `captcha`
  → `http_429`, `404` + `captcha` → `content_mismatch`/`give_up` (без
  изменений).

Каждый новый тест НОВОГО поведения обязан падать на BASE (проверь, откатив
код). Исключение — тесты-стражи сохранённого поведения, которые на BASE
зелёные по замыслу: отрицательные контроли детектора, `429 + captcha`,
`404 + captcha`, патологическое тело,
`202 + javascript_required` → браузер в `accept_page`/`run_product`,
отсутствие ожидания на `403` DataDome. Их список — в `note` AC-001.

## Не трогать

- Спеки, чекеры и стенды (`docs/specs/**`), фикстуры `tests/fixtures/*` и
  их README: их положил постановщик, критерии сверяют sha256.
- Остальной `probe.py`: адаптеры, `_await_reload`, `JS_CHALLENGE_WAIT_MS`,
  клик Turnstile (M25), прокси (M26, M27, M29), гейт решателя scrapling
  (M30: `_scrapling_has_clearance`, `_scrapling_needs_cf_solver` и соседи),
  Client Hints (M31) и сессии.
- `bench/escalate.py`, `bench/runner/`, остальной `gateway/`, Dockerfile'ы,
  constraints, `deploy/`, `scripts/`, `README.md`, `docs/`, `TASKS.md`,
  `CHANGELOG.md`, `pyproject.toml`, `tests/probe_*.py`,
  `tests/mutation_gate_*.py`.
- Версии пакетов и образов.
- 🚨 Репозиторий публичный: в новых тестах для адресов только
  `.invalid`/`.example`, тела — из фикстур.

## Разрешения

Можно: читать весь репозиторий; Docker под `--user 1002:1002`; живые
критерии AC-005…AC-008 (по одному прогону на критерий за попытку, не
чаще; проба внутри команды критерия входит в этот прогон); локальные коммиты в ветке `m32-awswaf-datadome`. Нельзя: push,
`docker pull`, `docker build`, установки на хост, sudo, другие живые
запросы к целям.

## Критерии приёмки

- **AC-001.** Полный сьют и замороженные пробы зелёные:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest discover -q -s tests -t . && docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -q tests.probe_m9_transport tests.probe_m10_product tests.probe_m11_api_cli tests.probe_m12_service tests.probe_m12_service_regressions tests.probe_m13_late_container'`
- **AC-002.** Чекеры вехи и фикстуры не изменены, чекер детектора печатает ok:
  `bash -c 'printf "%s\n" "390f542a747b38a5b353b032d120b0c8c8510429396bfb74ff87ec6d4491b632  docs/specs/checks/m32_vendor_detector.py" "83a9cdf9836845e2a3d84fbb66a99228e690474beb7bb54f4aaa5cd9932a6bfc  docs/specs/checks/m32_scope.py" "d08e4c87aefd4c15b0a2cdfb95bf3d81f6e0fe5b219ceab0eec9f4a636d1758e  tests/fixtures/awswaf_captcha_405.html" "3327c83919faaf45358d76caa773e9528b3fb251592b3835248dcafb30a3d0b1  tests/fixtures/awswaf_challenge_202.html" "f330b293cb28c7c2c47e699d785effc1c4fe4081f4e13a3bcd1fe120b94adf28  tests/fixtures/awswaf_sdk_page_200.html" "089e4471eca2850904be3f7c30e2bf86cf5a3a12bfabbf843cd2a2cdee80651b  tests/fixtures/datadome_captcha_403.html" "34c7dac895d65d40e72f15895af0714cc27aac6ad61be58ed7151f096eeccdbf  tests/fixtures/datadome_device_check_403.html" "35f25fe29845036b3b5c56d7ccea71d9778aec5d03e695c6179c10cb7c9c5cdc  tests/fixtures/datadome_device_check_cf_jsd_403.html" "33a8e8befacd89f970b974f6126014c95a0026cf9f0b062c0acad6505a9de81d  tests/fixtures/waf_vendor_headers.json" | sha256sum -c --quiet && test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 docs/specs/checks/m32_vendor_detector.py)" = ok'`
- **AC-003.** Чекеры прошлых вех детектора и браузера печатают ok:
  `bash -c 'for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-004.** Тесты вехи используют все шесть новых фикстур и файл заголовков:
  `bash -c 'for f in awswaf_challenge_202 awswaf_captcha_405 awswaf_sdk_page_200 datadome_device_check_403 datadome_captcha_403 datadome_device_check_cf_jsd_403; do grep -q "$f.html" tests/test_detect.py || exit 1; done && grep -q waf_vendor_headers.json tests/test_detect.py && grep -q awswaf_challenge_202.html tests/test_probe.py && grep -q datadome_device_check_403.html tests/test_probe.py'`
- **AC-005.** Живой замер AWS challenge: проба видит заглушку 202, лестница уходит из curl_cffi в patchright, исход patchright записан в note:
  `bash -c 'd=$(mktemp -d) || exit 7; docker run --rm --init --user 1002:1002 -e ABG_PROVIDER=curl_cffi --entrypoint python3 -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base /opt/abg/probe.py https://www.imdb.com/title/tt0111161/ --content-only --budget-ms 30000 > "$d/p.json" || exit 5; jq -c "{status, challenge, challenge_markers}" "$d/p.json"; jq -e ".status == 202 and (.html | contains(\"gokuProps\") and contains(\"AwsWafIntegration\") and (contains(\"CaptchaScript.renderCaptcha\") | not))" "$d/p.json" >/dev/null || { echo "BLOCKED: цель не показала заглушку"; exit 3; }; jq -e ".challenge == \"javascript_required\" and (.challenge_markers | index(\"body_awswaf_challenge\") != null)" "$d/p.json" >/dev/null || { echo "FAIL: вердикт пробы"; exit 4; }; docker run --rm --init --user 1002:1002 -e ABG_SESSION_DIR= -v "$PWD/bench":/opt/abg-src/bench:ro -v "$PWD/gateway":/opt/abg-src/gateway:ro -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base https://www.imdb.com/title/tt0111161/ --budget-ms 90000 > "$d/out.json"; r=$?; test $r -le 1 || exit 6; jq -e ".attempts[0].provider == \"curl_cffi\" and .attempts[0].status == 202 and .attempts[0].challenge == \"javascript_required\" and .attempts[0].next_step == \"browser\" and .attempts[1].provider == \"patchright\" and (.ok == false or .provider != \"curl_cffi\")" "$d/out.json" && jq -c "{ok, provider, step, attempts: [.attempts[] | [.provider, .status, .challenge, .error_type, .next_step, .elapsed_ms]]}" "$d/out.json"'`
- **AC-006.** Живой прогон AWS CAPTCHA: проба видит заглушку 405, лестница — одна попытка и сразу человеку:
  `bash -c 'd=$(mktemp -d) || exit 7; docker run --rm --init --user 1002:1002 -e ABG_PROVIDER=curl_cffi --entrypoint python3 -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base /opt/abg/probe.py https://www.uitinvlaanderen.be/ --content-only --budget-ms 30000 > "$d/p.json" || exit 5; jq -c "{status, challenge, challenge_markers}" "$d/p.json"; jq -e ".status == 405 and (.html | contains(\"gokuProps\") and contains(\"AwsWafIntegration\") and contains(\"CaptchaScript.renderCaptcha\"))" "$d/p.json" >/dev/null || { echo "BLOCKED: цель не показала заглушку"; exit 3; }; jq -e ".challenge == \"captcha\" and (.challenge_markers | index(\"body_awswaf_captcha\") != null)" "$d/p.json" >/dev/null || { echo "FAIL: вердикт пробы"; exit 4; }; docker run --rm --init --user 1002:1002 -e ABG_SESSION_DIR= -v "$PWD/bench":/opt/abg-src/bench:ro -v "$PWD/gateway":/opt/abg-src/gateway:ro -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base https://www.uitinvlaanderen.be/ --budget-ms 90000 > "$d/out.json"; r=$?; test $r -le 1 || exit 6; jq -e "(.ok | not) and .step == \"human\" and .error_type == \"interactive_challenge\" and (.attempts | length) == 1 and .attempts[0].status == 405 and .attempts[0].challenge == \"captcha\"" "$d/out.json" && jq -c "{ok, provider, step, attempts: [.attempts[] | [.provider, .status, .challenge, .error_type, .next_step, .elapsed_ms]]}" "$d/out.json"'`
- **AC-007.** Живой прогон DataDome: вердикт пробы совпадает с rt из её же тела, лестница по вердикту своей первой попытки — captcha сразу человеку, suspected в patchright:
  `bash -c 'd=$(mktemp -d) || exit 7; docker run --rm --init --user 1002:1002 -e ABG_PROVIDER=curl_cffi --entrypoint python3 -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base /opt/abg/probe.py https://www.tripadvisor.com/ --content-only --budget-ms 30000 > "$d/p.json" || exit 5; jq -c "{status, challenge, challenge_markers}" "$d/p.json"; jq -e ".status == 403 and (.html | contains(\"captcha-delivery.com\") and contains(\"var dd=\") and ([contains(\"\u0027rt\u0027:\u0027c\u0027\"), contains(\"\u0027rt\u0027:\u0027i\u0027\")] | map(select(.)) | length) == 1)" "$d/p.json" >/dev/null || { echo "BLOCKED: цель не показала заглушку"; exit 3; }; jq -e "if (.html | contains(\"\u0027rt\u0027:\u0027c\u0027\")) then .challenge == \"captcha\" and (.challenge_markers | index(\"body_datadome_captcha\") != null) else .challenge == \"suspected\" and (.challenge_markers | index(\"body_datadome_device_check\") != null) end" "$d/p.json" >/dev/null || { echo "FAIL: вердикт пробы"; exit 4; }; docker run --rm --init --user 1002:1002 -e ABG_SESSION_DIR= -v "$PWD/bench":/opt/abg-src/bench:ro -v "$PWD/gateway":/opt/abg-src/gateway:ro -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base https://www.tripadvisor.com/ --budget-ms 90000 > "$d/out.json"; r=$?; test $r -le 1 || exit 6; jq -e ".attempts[0].status == 403 and ((.attempts[0].challenge == \"captcha\" and .attempts[0].next_step == \"human\" and (.attempts | length) == 1) or (.attempts[0].challenge == \"suspected\" and .attempts[0].next_step == \"browser\" and .attempts[1].provider == \"patchright\"))" "$d/out.json" && jq -c "{ok, provider, step, attempts: [.attempts[] | [.provider, .status, .challenge, .error_type, .next_step, .elapsed_ms]]}" "$d/out.json"'`
- **AC-008.** Живой контроль: проба видит настоящую страницу 200 с SDK AWS, лестница принимает её первой ступенью:
  `bash -c 'd=$(mktemp -d) || exit 7; docker run --rm --init --user 1002:1002 -e ABG_PROVIDER=curl_cffi --entrypoint python3 -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base /opt/abg/probe.py https://www.cityline.com/ --content-only --budget-ms 30000 > "$d/p.json" || exit 5; jq -c "{status, challenge, challenge_markers}" "$d/p.json"; jq -e ".status == 200 and (.html | contains(\"captcha-sdk.awswaf.com\")) and (.html | contains(\"gokuProps\") | not)" "$d/p.json" >/dev/null || { echo "BLOCKED: цель не показала заглушку"; exit 3; }; jq -e ".challenge == \"none\"" "$d/p.json" >/dev/null || { echo "FAIL: вердикт пробы"; exit 4; }; docker run --rm --init --user 1002:1002 -e ABG_SESSION_DIR= -v "$PWD/bench":/opt/abg-src/bench:ro -v "$PWD/gateway":/opt/abg-src/gateway:ro -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro abg-m32-oneshot:base https://www.cityline.com/ --budget-ms 90000 > "$d/out.json"; r=$?; test $r -le 1 || exit 6; jq -e ".ok and .provider == \"curl_cffi\" and (.attempts | length) == 1 and .attempts[0].status == 200 and .attempts[0].challenge == \"none\"" "$d/out.json" && jq -c "{ok, provider, step, attempts: [.attempts[] | [.provider, .status, .challenge, .error_type, .next_step, .elapsed_ms]]}" "$d/out.json"'`
- **AC-009.** Изменения только в разрешённых путях и функциях, старые тесты не тронуты, дерево чистое:
  `bash -c 'git merge-base --is-ancestor 206dbb803ec325da17bf7a38f7225fa26357403d HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD -- . ":(exclude)bench/providers/docker/probe.py" ":(exclude)gateway/product.py" ":(exclude)tests/test_detect.py" ":(exclude)tests/test_probe.py" ":(exclude)tests/test_gateway_product.py" && for f in bench/providers/docker/probe.py gateway/product.py tests/test_detect.py tests/test_probe.py tests/test_gateway_product.py; do test -n "$(git diff --name-only "$b" HEAD -- "$f")" || exit 1; done && t=$(mktemp -d) && for f in bench/providers/docker/probe.py gateway/product.py tests/test_detect.py tests/test_probe.py tests/test_gateway_product.py; do mkdir -p "$t/$(dirname "$f")" && git show "206dbb803ec325da17bf7a38f7225fa26357403d:$f" > "$t/$f" || exit 1; done && test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -v "$t":/base:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 docs/specs/checks/m32_scope.py /base)" = ok && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`

Живые критерии (AC-005…AC-008) ходят в сеть с адреса хоста, и каждый
устроен одинаково. Сначала диагностическая проба curl_cffi напрямую
(`--entrypoint python3`, `ABG_PROVIDER=curl_cffi`; постановщик проверил
на образе 0.1.9, что она отдаёт `status`, `headers`, `challenge_markers` и
`html`) смотрит, показывает ли цель ожидаемую заглушку. Это проверяется
по коду ответа и подстрокам тела, независимо от детектора; для AC-008 —
настоящая 200 с `captcha-sdk.awswaf.com`. Затем проверяется вердикт
детектора на этой пробе, и только после этого — маршрут по envelope
one-shot (ступень, вердикт, исход). Как ставить статус:
- проба не увидела заглушку: команда печатает
  `BLOCKED: цель не показала заглушку` и выходит с rc 3. Критерий
  получает `blocked` с этой строкой и выводом пробы в `note`, код не
  правится. Сбой сети или DNS — тоже `blocked`;
- заглушка есть, а вердикт пробы не тот: `FAIL: вердикт пробы`, rc 4,
  `fail`;
- заглушка есть, а маршрут envelope не тот: rc 1 от `jq -e`, `fail`.

Ограничение (честно): one-shot не хранит тело и маркеры своей первой
попытки (`.content` при `ok:false` пустой), а проба — это отдельный
запрос в тот же момент. Совпадение вида защиты в двух ответах не
гарантировано. Маршрут сверяется с вердиктом ПЕРВОЙ попытки самого
envelope: в AC-007 `captcha` должна идти к человеку, а `suspected` — в
patchright, даже если `rt` пробы был другим. В AC-007 вердикт пробы
сверяется с `rt` из её же тела: принимается только форма `'rt':'c'` /
`'rt':'i'`, как в замеренных телах; другая запись — `blocked`. В `note`
AC-005 записать исход patchright (статус, вердикт, время), в `note`
AC-007 — `rt` пробы и вердикт первой попытки envelope. Других живых
запросов сверх команд критериев не делать.

## Порядок работы

До первой правки на свежем клоне:
1. Первая половина AC-009:
   `git merge-base --is-ancestor 206dbb803ec325da17bf7a38f7225fa26357403d HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD`
   (rc 0 обязателен, иначе blocker).
2. Чекер `m32_vendor_detector.py`: на BASE он обязан упасть, и первая
   строка вывода — `aws challenge 202 + заголовки: …`. Другой вывод — это
   blocker с выводом.

Затем код, тесты (каждый тест нового поведения красный на BASE, стражи —
см. «Что сделать»), AC-002, AC-003, полный
сьют, живые критерии.

## Авторевью

Перекрёстное ревью проводит постановщик при приёмке: свой разбор диффа,
два внешних ревьюера, живой стенд и мутационный прогон. Исполнитель
обёртку ревью не запускает и квитанций не пишет.

Мутанты, которые новые тесты обязаны убивать (их прогонит постановщик):
- сравнение подстрокой вместо имени заголовка;
- снять условие статуса 202/405 у правил AWS;
- заголовок AWS решает без тела;
- одно из двух условий тела AWS (`gokuProps`/`AwsWafIntegration`);
- снять различение `CaptchaScript.renderCaptcha`;
- снять `status == 403` у DataDome;
- `rt` `i`↔`c`;
- снять `captcha-delivery.com`;
- заголовок DataDome решает без тела;
- вердикт `rt:'i'` → `javascript_required`;
- расширить ветку `captcha` в `accept_page` на все 4xx или снять её;
- поменять статусы видов AWS местами или разрешить любой из 202/405;
- квадратичная регулярка DataDome по всему телу;
- вендор выше `cf-mitigated`.

Спека `docs/specs/m32-awswaf-datadome.md`, чекер и фикстуры закоммичены в `main` до клона. Если в клоне они
untracked или отличаются от `origin/main`, клон сделан не от того
коммита: это blocker, ничего не коммитить.

## Контракт отчёта

`report.json` в корне клона, untracked, ровно 9 записей AC-001…AC-009,
`command` посимвольно из спеки:

```json
{"criteria": [{"id": "AC-001", "status": "pass|fail|blocked",
               "command": "<команда из спеки>", "rc": 0, "note": "<улика>"}]}
```

`blocked` — `"rc": null` и дословная ошибка в `note`. Обходить
несовместимость запрещено (`--no-deps`, `|| true`, `set +e` и т. п.).

## Контракт на невыполнимое

Остановиться и записать blocker с уликами в `report-blocked.md`, если:
- первая половина AC-009 даёт не rc 0;
- чекер на BASE падает не так, как описано;
- образа `abg-m32-oneshot:base` нет на хосте;
- чекер требует поведения, противоречащего спеке;
- существующий тест (кроме теста провенанса) падает из-за требования спеки;
- нужна правка вне разрешённых файлов или функций.

Спеку, чекер, фикстуры, критерии и BASE не менять, rc не выдумывать.

## Стыки с соседними вехами

Опирается на вехи обновления зависимостей и Client Hints (только тем, что
они уже приняты и BASE от них). Обещает: AWS challenge уходит в браузер с
ожиданием перезагрузки, AWS CAPTCHA и DataDome `rt:'c'` сразу идут к
человеку, а DataDome `rt:'i'` маркируется и идёт по прежнему маршруту
браузеров без 15-секундного ожидания. Не решает: прохождение проверки
устройства DataDome (браузеры 0 из 2 в замере) и TLS-отпечаток.

**После приёмки — шаг постановщика:** CHANGELOG, мутации, выпуск
(с подтверждения владельца).
