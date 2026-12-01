# M31 — Sec-Ch-Ua*, согласованные с UA браузера, при повторе сессии в curl_cffi

## Шапка и где работать

Репозиторий ai-browser-gateway, 01.12.2026. Спека написана до приёмки
вехи M30 (обновление зависимостей, гейт решателя Scrapling) и
перепроверена постановщиком на дереве после её вливания (BASE ниже).

BASE_SHA: 03cc30b2c7f2817d23f2fa6172610f10a50aa7f8

Клон делается от вершины `main` не раньше BASE_SHA только `make_clone.sh`
(критерий границ считает дифф от `git merge-base HEAD origin/main`).
Исполнитель — `cx`; мутации по новым тестам потом гоняет постановщик
отдельным прогоном (Opus-субагент, не автор кода).

Новая ветка: `m31-client-hints`. Живое дерево постановщика не трогать.
git pull в клоне не делать; push в origin запрещён, работу заберёт
постановщик через `git fetch` из клона. Образы стенда: `abg-m30-oneshot:test`
(собран при приёмке прошлой вехи, постановщик проверяет его наличие до
запуска), `python:3.14.7-slim-bookworm`, `gogost/gost:3.3.3` и образ
one-shot стенда M26 (дайджест в `m26_stand.sh`) — на хосте есть.

## Задача и почему

Браузерная ступень, пройдя челлендж, отдаёт сессию — cookies и
`navigator.userAgent` (`_browser_session` в `bench/providers/docker/probe.py`);
`CurlCffiAdapter.navigate` повторяет её с `impersonate="chrome"` и
заголовком `User-Agent` браузера. Но `impersonate="chrome"` (= chrome152 в
curl_cffi 0.17.0) сам ставит `Sec-Ch-Ua: "Chromium";v="152", ...`,
`Sec-Ch-Ua-Platform: "Windows"`, а UA браузера — Linux, Chrome/158.
Расхождение UA и Client Hints — дешёвый сигнал бота для WAF.

Цель: при повторе сессии `Sec-Ch-Ua`, `Sec-Ch-Ua-Mobile` и
`Sec-Ch-Ua-Platform` совпадают с тем, что присылал сам браузер; если
браузер подсказок не отдал — выводятся из UA; если UA не Chrome — этих
заголовков в запросе нет вовсе.

Ломается и чинится здесь же: `gateway/sessions.py` принимает только
ключи `{"ua", "cookies"}` (`valid_session`: `set(value) != {'ua', 'cookies'}`
→ отказ), и `SessionStore.get` / `FileSessionStore.get` возвращают только
эти два ключа — новый ключ сессии без правки шлюза молча потеряется.

## Что проверено вживую, а что предположение

Проверено постановщиком 01.12.2026:

- `abg-curl_cffi:m2` (curl_cffi 0.17.0), локальный echo-сервер: без
  подсказок запрос несёт `sec-ch-ua: "Chromium";v="152", "Not?A_Brand";v="24", "Google Chrome";v="152"`,
  `sec-ch-ua-mobile: ?0`, `sec-ch-ua-platform: "Windows"` при UA Linux
  Chrome/158. Заголовки, переданные в `headers=` (любой регистр имени),
  ЗАМЕНЯЮТ эти три на месте (порядок заголовков impersonate сохраняется,
  дублей нет), и в `requests.get`, и в `requests.Session().get`.
  Значение `None` УДАЛЯЕТ заголовок из запроса; пустая строка шлёт пустой
  заголовок (не годится).
- Черновой образ one-shot прошлой вехи (patchright 1.64.4, Chrome 158 под xvfb):
  `navigator.userAgentData` = `{"brands": [{"brand": "Chromium", "version": "158"}, {"brand": "Not.A/Brand", "version": "24"}, {"brand": "Google Chrome", "version": "158"}], "mobile": false, "platform": "Linux"}`;
  Chrome шлёт `sec-ch-ua: "Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"`,
  `sec-ch-ua-mobile: ?0`, `sec-ch-ua-platform: "Linux"` — то есть заголовок
  = бренды в порядке массива, `"<brand>";v="<version>"` через `, `.
- Стенд `docs/specs/checks/m31_stand.sh` на коде BASE (черновой образ
  прошлой вехи): `FAIL: hints (patchright): sec-ch-ua: curl_cffi
  '..."152"...' != Chrome '..."158"...'`. С черновой правкой постановщика
  (копия `probe.py` вне репозитория, правила ниже) на том же образе — `ok`.
  Перепроверено на BASE (после M30, с гейтом решателя в `ScraplingAdapter`):
  на `abg-m30-oneshot:test` и на образе, заново собранном из
  `deploy/Dockerfile.oneshot` BASE (те же curl_cffi 0.17.0, patchright
  1.64.4, scrapling 0.5.2, Chrome 158.0.8127.88), — тот же `FAIL: hints
  (patchright)` на коде BASE и `ok` с черновой правкой; полный сьют
  (AC-001), AC-003 и AC-004 на BASE зелёные.
- Код, на который опирается спека (прочитан): `_browser_session(context,
  page, url, final_url)` берёт `page.evaluate("navigator.userAgent")`
  (для scrapling `page=None` → `context.pages[0]`) и возвращает
  `{"ua", "cookies"}` или `None`; вызывается из `PlaywrightAdapter` и
  `ScraplingAdapter` при `ABG_SESSION_EXPORT=1`. `_session_in()` читает
  `ABG_SESSION` и возвращает `{"ua", "cookies": [(name, value, domain, path)]}`
  или `None`. `CurlCffiAdapter.navigate` при сессии ставит
  `headers={"User-Agent": session["ua"]}`; при уходе редиректа на другой
  хост делает `kwargs.pop("headers")` и обычный запрос без сессии.
  `bench/runner/fetch.py` передаёт сессию как `json.dumps(session)` в
  `ABG_SESSION` и отдаёт `payload["session"]` в `on_session` без фильтра
  ключей. `gateway/fetch.py` кладёт сессию в стор `put` и берёт `get`.
- 🚨 Фейковая страница в `TurnstileClickTests` (`tests/test_probe.py`, зона
  M25, не трогать) на ЛЮБОЕ выражение с подстрокой `userAgent` возвращает
  строку `"Mozilla/5.0 fixture"`, на прочие — `"complete"`, и проверяет,
  что сессия с `cf_clearance` экспортируется. Поэтому прежний вызов
  `page.evaluate("navigator.userAgent")` остаётся как есть, а подсказки
  читаются ОТДЕЛЬНЫМ вызовом; не-dict или исключение второго вызова →
  сессия без `ch`, но сессия возвращается.
- 🚨 То же в `tests/test_sessions.py::test_browser_session_shape_and_cookie_cap`:
  фейковая `Page.evaluate` делает `assert script == 'navigator.userAgent'`,
  у фейковой страницы нет `url`. Тест не меняется и обязан пройти: второй
  `evaluate` (или выбор страницы) бросает → ловится → сессия без `ch`.
- 🚨 Проверено в one-shot (scrapling 0.5.2, Chrome 158): у scrapling
  `context.pages[0]` — `about:blank`, `isSecureContext=false`,
  `typeof navigator.userAgentData` = `undefined`; у страницы цели
  (`http://127.0.0.1:<порт>/`) — `isSecureContext=true`, `userAgentData`
  с брендами Chrome 158. `userAgentData` есть только в secure context,
  поэтому читать подсказки с `pages[0]` нельзя (черновик постановщика так
  и упал: `FAIL: hints (scrapling): в сессии нет ch`). С выбором страницы
  по правилу ниже стенд `ok` у обоих браузеров. На BASE после M30 (гейт
  решателя Scrapling) ловушка та же: чтение с `pages[0]` снова дало
  `FAIL: hints (scrapling): в сессии нет ch`, выбор по хосту `final_url` — `ok`.
- `tests/test_sessions.py::test_curl_replays_user_agent_with_impersonation`
  требует `headers == {"User-Agent": SESSION["ua"]}` (UA
  `Mozilla/5.0 Chrome/153`, без `ch`) — по новому правилу он обязан стать
  `{"User-Agent": …, "Sec-Ch-Ua": '"Chromium";v="153", "Not.A/Brand";v="24", "Google Chrome";v="153"', "Sec-Ch-Ua-Mobile": "?0", "Sec-Ch-Ua-Platform": '"Unknown"'}`;
  этот тест править разрешено ровно так.

Предположение: прочие браузеры лестницы (scrapling) отдают
`userAgentData` так же — стенд проверяет только patchright.

## Решения постановщика

- **Форма сессии:** необязательный ключ `"ch"`:
  `{"brands": [{"brand": str, "version": str}, ...], "mobile": bool, "platform": str}`.
  Валиден, если: `brands` — список из 1..10 объектов ровно с ключами
  `brand` и `version`, обе строки длиной 1..64 из печатных ASCII
  (0x20–0x7E); `mobile` — `bool`; `platform` — строка 0..32 печатных ASCII;
  других ключей нет. Сессия без `"ch"` по-прежнему валидна (старые файлы
  стора, браузер без `userAgentData`).
- **Экспорт** (`_browser_session`): чтение cookies и UA — как сейчас
  (в том же `try`, та же логика `None`). Затем ОТДЕЛЬНЫЙ `try`: страница
  для подсказок — переданный `page`, если он не `None`; иначе последняя из
  `context.pages`, у которой `urlparse(page.url).hostname` равен хосту
  `final_url` (`url` читать через `getattr(…, "url", "")`); нет такой —
  подсказок нет. С неё один `evaluate`, возвращающий
  `navigator.userAgentData ? {brands, mobile, platform} : null`; валидный
  результат кладётся в `"ch"`, иначе (не-dict, невалиден, любое исключение)
  ключа нет, а сессия возвращается.
- **Приём** (`_session_in`): валидный `"ch"` проходит в сессию; невалидный
  или отсутствующий — сессия без подсказок (НЕ отказ всей сессии).
- **Заголовки** — одна функция модуля `probe.py` (имя на выбор
  исполнителя), которая по `ua` и `ch` возвращает словарь из трёх имён
  `Sec-Ch-Ua`, `Sec-Ch-Ua-Mobile`, `Sec-Ch-Ua-Platform`:
  - есть `ch`: `Sec-Ch-Ua` = `", ".join('"<brand>";v="<version>"')` в порядке
    `brands`, где в brand и version `\` → `\\`, `"` → `\"` (строка
    structured field, RFC 8941); `Sec-Ch-Ua-Mobile` = `?1` при `mobile`,
    иначе `?0`; `Sec-Ch-Ua-Platform` = `"<platform>"` с тем же экранированием;
  - нет `ch`, в UA есть `Chrome/<цифры>`: major = эти цифры; `Sec-Ch-Ua` =
    `"Chromium";v="<major>", "Not.A/Brand";v="24", "Google Chrome";v="<major>"`;
    платформа по первому совпадению: `Windows` → `Windows`; `Android` →
    `Android`; `Macintosh` или `Mac OS X` → `macOS`; `CrOS` → `Chrome OS`;
    `Linux` → `Linux`; иначе `Unknown`; `Sec-Ch-Ua-Mobile` = `?1`, если в UA
    есть `Mobile`, иначе `?0`;
  - нет `ch` и нет `Chrome/<цифры>` (Firefox и пр.): все три значения
    `None` — curl_cffi удалит заголовки.
- **curl_cffi** (`CurlCffiAdapter.navigate`): при сессии `headers` =
  `{"User-Agent": ua, **три заголовка}`; на всех хопах повтора те же.
  Без сессии и при уходе на чужой хост (`kwargs.pop("headers")`) — как
  сейчас, impersonate без переопределений.
- **Шлюз** (`gateway/sessions.py`): `valid_session` принимает ключи
  `{"ua", "cookies"}` или `{"ua", "cookies", "ch"}` с проверкой `ch` по тем
  же правилам (своя функция в шлюзе, импорт из `probe.py` запрещён);
  `MAX_SESSION_BYTES` считается по всей сессии с `ch`; `SessionStore.get` и
  `FileSessionStore.get` возвращают `ch`, если он был (копией); `_same`
  сравнивает и `ch` (отсутствие ≠ наличие).

## Что сделать

Разрешённые файлы: `bench/providers/docker/probe.py` (только
`_browser_session`, `_session_in`, `CurlCffiAdapter` и новая функция
заголовков рядом с ними), `gateway/sessions.py`, новый
`tests/test_client_hints.py`, `tests/test_sessions.py` (добавлять тесты; из существующих менять
можно только `test_curl_replays_user_agent_with_impersonation` — как
описано выше — и проверки строгого набора ключей `{"ua", "cookies"}`,
если такие найдутся, с объяснением в `note` AC-001).

Тесты (`unittest`, без сети, браузера и curl_cffi — подменённый модуль
`curl_cffi.requests`, как в `tests/test_probe.py`):
- функция заголовков: `ch` из примера выше → ровно строки Chrome 158;
  экранирование `"` и `\` в brand/platform; `mobile=True` → `?1`;
  fallback для UA Linux/Windows/macOS/Android-Mobile/CrOS/неизвестной ОС
  с `Chrome/158` — ожидаемые строки; UA Firefox → три `None`;
- `CurlCffiAdapter.navigate` с `ABG_SESSION` (с `ch`, без `ch`, с невалидным
  `ch`, с UA Firefox): переданные `headers` на первом запросе и на
  редиректе того же хоста; при уходе на чужой хост — без `headers`;
  без сессии — без `headers`;
- `_browser_session` с фейковой страницей: `userAgentData` валиден → `ch`
  в сессии; `evaluate` для подсказок бросает или возвращает строку/`None`
  → сессия без `ch`, cookies и `ua` на месте; при `page=None` подсказки
  берутся со страницы хоста `final_url`, а не с `about:blank` в
  `pages[0]`;
- `_session_in`: валидный `ch` проходит, невалидные варианты (лишний ключ,
  11 брендов, бренд 65 символов, не-ASCII, `mobile` не bool) → без `ch`;
- `gateway/sessions.py`: `valid_session` с `ch` и без; невалидные `ch` →
  `False`; `SessionStore` и `FileSessionStore` возвращают `ch`; `drop` с
  сессией, отличающейся только `ch`, не удаляет новую.
Каждый новый тест обязан падать на BASE (проверь, откатив код).

## Не трогать

- Спеки и стенды (`docs/specs/**`, в т. ч. `docs/specs/checks/**`) —
  критерий сверяет sha256.
- 🚨 Зону M25 и класс `TurnstileClickTests`; `_ProxyRelay`,
  `_browser_proxy`, `_cancel_auth_handler` (M27); забор `ABG_PROXY` (M29).
- `bench/runner/`, прочий `gateway/`, Dockerfile'ы, constraints, `deploy/`,
  `scripts/`, `README.md`, `docs/`, `TASKS.md`, `CHANGELOG.md`,
  `pyproject.toml`, `tests/probe_*.py`, `tests/fixtures/*`,
  `tests/mutation_gate_*.py`.
- `impersonate="chrome"` не менять; версий пакетов не трогать.
- 🚨 Репозиторий публичный: в тестах только `.invalid`/`.example`/`127.0.0.1`.

## Разрешения

Можно: читать весь репозиторий; Docker под `--user 1002:1002` (сьют,
стенды; стенды сами создают и удаляют свои контейнеры и сети);
локальные коммиты в ветке `m31-client-hints`. Нельзя: push, сеть наружу,
`docker pull`, `docker build`, установки на хост, sudo.

## Критерии приёмки

- **AC-001.** Полный сьют и замороженные пробы зелёные:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest discover -q -s tests -t . && docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -q tests.probe_m9_transport tests.probe_m10_product tests.probe_m11_api_cli tests.probe_m12_service tests.probe_m12_service_regressions tests.probe_m13_late_container'`
- **AC-002.** Стенд на образе прошлой вехи: patchright и scrapling экспортируют подсказки, curl_cffi повторяет их, fallback из UA, UA Firefox без подсказок:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m31_stand.sh); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-003.** Стенд M26 без изменений, curl_cffi через прокси:
  `bash -c 'for s in http socks compat; do o=$(bash docs/specs/checks/m26_stand.sh $s); r=$?; printf "%s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-004.** Стенды и чекеры не изменены, чекеры M24, M25 и M27 печатают ok:
  `bash -c 'printf "%s\n" "a92dd6e7ffa446540acc4d26ed073853d64fcede4b855ccd2f2fcc2016e23533  docs/specs/checks/m24_cf_detector.py" "087f0534692c114e7358c72ddaa974639d5c8398c250ef13592e1f2cafe76b2d  docs/specs/checks/m25_turnstile_click.py" "934e6b16c590b021fa0fb51c5d07edaadc108e503d81dd9f86a1507ade9a287f  docs/specs/checks/m26_proxy_ladder.py" "7b150645988eac20ea43e78909fc2cab6e7a53c18d91e2f0b807e5a1367fd00e  docs/specs/checks/m26_stand.sh" "79cfb736d9eb73c0a107670c29b1e8e0de9b1ed983d525c47743970fec7f6074  docs/specs/checks/m26_target.py" "86449844e45d1b2ea7e3bdadd6caeca0c2a349a2719f04a052d82238e55f6fcc  docs/specs/checks/m27_proxy_relay.py" "5220a6f903e48f7200bd409d934363cbc18797199e56cb89e70529ddedc168ae  docs/specs/checks/m27_stand.sh" "c657ac0d254fa65fcbeb837b039964f00ec5be45bd59c9a3741c667a462877a0  docs/specs/checks/m27_target.py" "d460c4f50d7022dcbeb152db48c3f8750f78871fed9a0010a97f62dc50a2f4b7  docs/specs/checks/m29_stand.sh" "4b339d3f0c37b2c950abb1e20b68784612addcf35dbeadccc1f3f9ab22f01cc6  docs/specs/checks/m30_flags.py" "21c1df245cea8f4cb14e987d717f63f556dfd6d1b86c245e04e119a6eedf8d5b  docs/specs/checks/m30_image_lock.py" "a705cd28d544b0681420cdc73b31781debf6aef3870736c4d19a9703db2df1e4  docs/specs/checks/m30_images.sh" "5e9ac757cded61eaac6fa08f63d68bb4844bbef7033df50bcd1e23fc52563a54  docs/specs/checks/m30_pins.py" "754bb7c6ca9b7c611188a5404d0fa6b9319be013da81ac2e452fdef18ae5a990  docs/specs/checks/m31_stand.py" "86d4df1c06840b90b80fdfc123bc6955d752f4905cc5fcf33763d91f9104ed41  docs/specs/checks/m31_stand.sh" | sha256sum -c --quiet && for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-005.** Изменения только в разрешённых путях, новый тест есть, дерево чистое:
  `bash -c 'git merge-base --is-ancestor 03cc30b2c7f2817d23f2fa6172610f10a50aa7f8 HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD -- . ":(exclude)bench/providers/docker/probe.py" ":(exclude)gateway/sessions.py" ":(exclude)tests/test_client_hints.py" ":(exclude)tests/test_sessions.py" && for f in bench/providers/docker/probe.py gateway/sessions.py tests/test_client_hints.py; do test -n "$(git diff --name-only "$b" HEAD -- "$f")" || exit 1; done && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`

## Порядок работы

До первой правки — на свежем клоне первая половина AC-005:
`git merge-base --is-ancestor 03cc30b2c7f2817d23f2fa6172610f10a50aa7f8 HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD`
(rc 0 обязателен, иначе blocker) и AC-002 (на BASE обязан печатать `FAIL: hints (patchright): sec-ch-ua: …`;
другой FAIL — blocker с выводом). Затем код, тесты (каждый новый —
красный на BASE), AC-002, AC-003, AC-004 и полный сьют.

## Авторевью

Перекрёстное ревью проводит постановщик при приёмке (свой разбор диффа,
два внешних ревьюера, живой стенд и мутационный прогон). Исполнитель
обёртку ревью не запускает и квитанций не пишет.

Спека `docs/specs/m31-client-hints.md` и стенд закоммичены в `main` до клона.
Если в клоне они untracked или отличаются от `origin/main` — клон сделан
не от того коммита: это blocker, ничего не коммитить.

## Контракт отчёта

`report.json` в корне клона, untracked, ровно 10 записей AC-001…AC-010 (с раунда 2; первый проход сдавал 5),
`command` посимвольно из спеки:

```json
{"criteria": [{"id": "AC-001", "status": "pass|fail|blocked",
               "command": "<команда из спеки>", "rc": 0, "note": "<улика>"}]}
```

`blocked` — `"rc": null` и дословная ошибка в `note`. Обходить
несовместимость запрещено (`--no-deps`, `|| true`, `set +e` и т. п.).

## Контракт на невыполнимое

Остановиться и записать blocker с уликами в `report-blocked.md`, если:
первая половина AC-005 не rc 0; AC-002 на BASE падает не на `hints`;
образа `abg-m30-oneshot:test` нет на хосте;
для зелёного стенда нужна правка вне разрешённых файлов или в зонах
M25/M27/M29; curl_cffi в образе стенда не принимает `None`/замену
заголовков так, как описано; стенд требует поведения, противоречащего
спеке. Спеку, стенды, критерии и BASE не менять, rc не выдумывать.


## Раунд 2 (после приёмки первого прохода)

Первый проход (коммит исполнителя «Replay browser client hints») принят
машинно 5/5; ревью и мутационный прогон постановщика нашли дыры в тестах и
дублирование. Ветка клона перебазирована постановщиком на `main` с этим
разделом; коммит первого прохода сохранён (новый SHA, то же сообщение).
Раунд 2 — новыми коммитами поверх него в той же ветке; `--amend` и
переписывание истории запрещены.

Что сделать:

1. `tests/test_client_hints.py`, словарь `INVALID_HINTS` — добавить
   случаи (каждый — полный `ch`, как соседние): `'CRLF brand'` — бренд
   `{'brand': 'Chrom\r\nium', 'version': '1'}`; `'LF version'` —
   `{'brand': 'A', 'version': '1\n'}`; `'tab version'` —
   `{'brand': 'A', 'version': '1\t'}`; `'non-ASCII platform'` — платформа
   `'Linuxé'`; `'extra string brand key'` —
   `dict(CH['brands'][0], extra='x')` (строковое значение: прежний
   `extra=True` отсекался проверкой типа, а не набора ключей). Они идут
   через три существующих теста: `valid_session` → `False`, `_session_in`
   и `_browser_session` отбрасывают `ch`.
2. `test_chrome_hints_derived_from_ua` — добавить планшет
   `('Linux; Android 15', 'Android', '?0')` (Android без `Mobile` — не
   мобильный).
3. Новый тест порядка брендов: `ch`, где порядок отличается от вывода из
   UA (GREASE первым, например `Not=A?Brand`/99, затем `Google Chrome`,
   `Chromium`) → `Sec-Ch-Ua` повторяет порядок `brands` как есть.
4. Рефакторинг `probe.py`: проверка `ch`, продублированная в
   `_session_in` и `_browser_session`, — одна функция модуля
   `_valid_client_hints(ch) -> bool` рядом с ними; оба места зовут её.
   Поведение не меняется. Внутри функции сохранить дословно (каждый
   фрагмент ровно один раз во всём `probe.py` — по ним чекер ставит
   мутанты): `re.fullmatch(r"[ -~]{0,32}", platform)`,
   `set(item) == {"brand", "version"}`, `re.fullmatch(r"[ -~]{1,64}", text)`;
   в `_client_hint_headers` не трогать `"mobile": "Mobile" in ua,` и
   `for item in ch["brands"])`. `gateway/sessions.py` не менять (свой
   валидатор: `probe.py` автономен в образах, импорт из шлюза запрещён).

Разрешённые файлы раунда: `bench/providers/docker/probe.py`,
`tests/test_client_hints.py`, `tests/test_sessions.py`. Всё из «Не
трогать» в силе; `docs/specs/checks/m31r2_mutants.py` — чекер
постановщика, не править.

Проверено постановщиком на черновике (копия клона с правками выше): AC-001…
AC-004 и AC-006…AC-010 зелёные. На коде первого прохода AC-010 красный
(`FAIL: в probe.py нет ровно одной функции модуля _valid_client_hints`); с
рефакторингом, но старыми тестами выживают все мутанты, кроме «prefix
match» (его уже убивает `'too long brand'`).

Критерии раунда (AC-001…AC-005 тоже перепрогнать: на перебазированной
ветке они обязаны остаться pass):

- **AC-006.** Полный сьют и замороженные пробы зелёные:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest discover -q -s tests -t . && docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -q tests.probe_m9_transport tests.probe_m10_product tests.probe_m11_api_cli tests.probe_m12_service tests.probe_m12_service_regressions tests.probe_m13_late_container'`
- **AC-007.** Стенд M31 на образе прошлой вехи и стенд M26 печатают ok:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m31_stand.sh); r=$?; printf "m31: %s\n" "$o"; test $r = 0 && test "$o" = ok || exit 1; for s in http socks compat; do o=$(bash docs/specs/checks/m26_stand.sh $s); r=$?; printf "m26 %s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-008.** Стенды и чекеры не изменены, включая чекер мутантов раунда 2; чекеры M24, M25 и M27 печатают ok:
  `bash -c 'printf "%s\n" "a92dd6e7ffa446540acc4d26ed073853d64fcede4b855ccd2f2fcc2016e23533  docs/specs/checks/m24_cf_detector.py" "087f0534692c114e7358c72ddaa974639d5c8398c250ef13592e1f2cafe76b2d  docs/specs/checks/m25_turnstile_click.py" "934e6b16c590b021fa0fb51c5d07edaadc108e503d81dd9f86a1507ade9a287f  docs/specs/checks/m26_proxy_ladder.py" "7b150645988eac20ea43e78909fc2cab6e7a53c18d91e2f0b807e5a1367fd00e  docs/specs/checks/m26_stand.sh" "79cfb736d9eb73c0a107670c29b1e8e0de9b1ed983d525c47743970fec7f6074  docs/specs/checks/m26_target.py" "86449844e45d1b2ea7e3bdadd6caeca0c2a349a2719f04a052d82238e55f6fcc  docs/specs/checks/m27_proxy_relay.py" "5220a6f903e48f7200bd409d934363cbc18797199e56cb89e70529ddedc168ae  docs/specs/checks/m27_stand.sh" "c657ac0d254fa65fcbeb837b039964f00ec5be45bd59c9a3741c667a462877a0  docs/specs/checks/m27_target.py" "d460c4f50d7022dcbeb152db48c3f8750f78871fed9a0010a97f62dc50a2f4b7  docs/specs/checks/m29_stand.sh" "4b339d3f0c37b2c950abb1e20b68784612addcf35dbeadccc1f3f9ab22f01cc6  docs/specs/checks/m30_flags.py" "21c1df245cea8f4cb14e987d717f63f556dfd6d1b86c245e04e119a6eedf8d5b  docs/specs/checks/m30_image_lock.py" "a705cd28d544b0681420cdc73b31781debf6aef3870736c4d19a9703db2df1e4  docs/specs/checks/m30_images.sh" "5e9ac757cded61eaac6fa08f63d68bb4844bbef7033df50bcd1e23fc52563a54  docs/specs/checks/m30_pins.py" "754bb7c6ca9b7c611188a5404d0fa6b9319be013da81ac2e452fdef18ae5a990  docs/specs/checks/m31_stand.py" "86d4df1c06840b90b80fdfc123bc6955d752f4905cc5fcf33763d91f9104ed41  docs/specs/checks/m31_stand.sh" "2822eda070de397f007c4a2f0b2ce809a1b2d56bfee44bf7c962f6d7370bb02b  docs/specs/checks/m31r2_mutants.py" | sha256sum -c --quiet && for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-009.** С коммита первого прохода изменены только probe.py и тесты, оба изменены, дерево чистое:
  `bash -c 'r1=$(git log --format=%H --grep="^Replay browser client hints$" origin/main..HEAD) && test $(printf "%s\n" "$r1" | grep -c .) = 1 && git diff --quiet "$r1" HEAD -- . ":(exclude)bench/providers/docker/probe.py" ":(exclude)tests/test_client_hints.py" ":(exclude)tests/test_sessions.py" && for f in bench/providers/docker/probe.py tests/test_client_hints.py; do test -n "$(git diff --name-only "$r1" HEAD -- "$f")" || exit 1; done && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`
- **AC-010.** Новые тесты убивают мутанты валидатора, Android и порядка брендов по assert:
  `bash -c 'test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 1200 python3 docs/specs/checks/m31r2_mutants.py)" = ok'`

Контракт отчёта раунда: `report.json` перезаписать, ровно 10 записей
AC-001…AC-010, `command` посимвольно из спеки. Контракт на невыполнимое
— прежний; дополнительно blocker, если AC-009 или AC-001…AC-005 падают до
первой правки раунда по причине, не связанной с отсутствием работы раунда
(например, ветка не перебазирована: коммита первого прохода нет поверх
`origin/main`).

## Стыки с соседними вехами

Опирается на веху обновления зависимостей (patchright 1.64.4,
scrapling 0.5.2). Обещает: сессия несёт `ch`, curl_cffi при повторе шлёт
Client Hints, согласованные с UA. Не решает: TLS/HTTP2-отпечаток
chrome152 при UA Chrome/158 (`impersonate="chrome"` в curl_cffi 0.17.0
= chrome152) — отдельный вопрос.

**После приёмки — шаг постановщика:** CHANGELOG, мутации, выпуск
(с подтверждения владельца).
