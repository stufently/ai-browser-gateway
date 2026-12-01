# M30-fix — быстрый пропуск решателя scrapling и Chromium с фиксом CVE в образе playwright

## Шапка и где работать

Репозиторий ai-browser-gateway, 01.12.2026. Корректирующая спека к НЕПРИНЯТОЙ
M30 (`docs/specs/m30-deps-refresh.md`), тот же исполнитель `cx`, тот же клон,
та же ветка `m30-deps-refresh`.

BASE_SHA: 0ed4376d58559256576aec453876971dd235f37f (коммит спеки и стендов `m30fix_*`; следующий коммит только вписывает эту строку и BASE в AC-109)

M30_SHA: 8b25b223f0f21d1165c87446b60518e74c0424d7 (коммит исполнителя M30 до
переноса; машинная приёмка M30 — 10/10).

Постановщик перенёс спеку в клон так: `git fetch origin` и `git rebase origin/main`
ветки `m30-deps-refresh` (коммит M30 переписан поверх вершины `main` со спекой;
содержимое не изменилось, `git diff 8b25b22 HEAD` показывает только
`docs/specs/**`). Объект `8b25b22` в клоне сохранён тегом `m30-pre-rebase`;
AC-109 сравнивает с ним дерево, поэтому приёмка идёт в клоне. git pull/push в клоне не делать; работу заберёт постановщик
через `git fetch` из клона. `report.json` перезаписать (см. «Контракт отчёта»).

## Задача и почему

Перекрёстное ревью M30 нашло два подтверждённых дефекта.

1. **scrapling 0.5.2 с `solve_cloudflare=True` ждёт ~5 с на любой странице без
   Cloudflare.** `StealthySession._cloudflare_solver`
   (`scrapling/engines/_browsers/_stealth.py`, sdist 0.5.2, стр. 107–129) в
   цикле до 51 опроса с дедлайном 5 с ищет отложенный виджет Turnstile и только
   потом сдаётся («No Cloudflare challenge found.»). Замер постановщика на
   локальной чистой странице, ступень scrapling напрямую, `--budget-ms 7000`:
   образ 0.1.9 (scrapling 0.4.15) — `elapsed_ms` 1372–1412; образ M30
   (`abg-m30-oneshot:test`) — 5843–5879. В лестнице one-shot с бюджетом 7 с
   ступень на такой странице уходит в `timeout` при HTTP 200.
   Решение владельца: оставить 0.5.2 и вызывать решатель scrapling только
   когда на странице есть признаки Cloudflare. **Принятая цена:** отложенный
   встроенный виджет, которого нет в DOM к моменту проверки, на обычной
   странице не решается.
2. **Образ провайдера playwright на playwright 1.64.1 ставит Chrome for
   Testing 156.0.8078.4** (revision 1248) — до фикса CVE-2026-113339
   (use-after-free в SVG, исправлено в 156.0.8078.47). Выпуска 1.64.2 нет.

## Что проверено вживую, а что предположение

Проверено постановщиком 01.12.2026:

- **Путь вызова решателя (исходник sdist 0.5.2).** Синхронный
  `StealthySession.fetch` зовёт `self._cloudflare_solver(page)` (стр. 288–289)
  после `page.goto` и `_wait_for_page_stability`, только при
  `params.solve_cloudflare`. Повторы внутри решателя — рекурсия через
  `self._cloudflare_solver(page, _attempts + 1)` (стр. 157, 182, 196, 222):
  они тоже идут через атрибут экземпляра. Других вызовов в синхронном коде
  нет. `AsyncStealthySession` (стр. 340+) проба не импортирует
  (`from scrapling.fetchers import StealthySession` — синхронный класс,
  проверено `is` в образе).
- **Подмена на экземпляре работает.** У `StealthySession` есть `__slots__`, но
  у баз `SyncSession`, `StealthySessionMixin`, `BaseSessionMixin` их нет, у
  экземпляра есть `__dict__`; в образе M30 присвоение
  `session._cloudflare_solver = f` перекрывает метод класса, вызов идёт в `f`.
- **`StealthySession._detect_cloudflare(content)`** — статический метод
  (`_base.py:608`): ищет `cType: 'non-interactive'|'managed'|'interactive'`,
  иначе `"embedded"` при `script[src*="challenges.cloudflare.com/turnstile/v"]`,
  иначе `None`. Один вызов без ожиданий. Наш `detect_challenge` такой скрипт
  намеренно не считает (`body_cf_challenges_host` исключает
  `/turnstile/v0/api.js`), поэтому оба детектора нужны вместе.
- **Черновик постановщика** (не в репозитории; ровно механизм из «Что
  сделать») на образе M30 с подменённой пробой: `m30fix_stand.sh scrapling` —
  `ok`; `/clean` — `elapsed_ms` 829–1189 (шесть прогонов), в stderr нет
  строки решателя scrapling `INFO: No Cloudflare challenge found.`; `/cfmark` —
  5842 и эта строка есть (решатель вызван и отработал опрос); на
  `abg-m30-oneshot:test` без правки — `FAIL: /clean #1 … elapsed_ms 5894`.
  Отсюда порог `/clean` ≤ 3000 мс; вызов решателя стенд судит по строке лога
  scrapling, а не по времени.
- **PyPI playwright** (колёса manylinux x86_64,
  `playwright/driver/package/browsers.json`, chromium):
  1.64.1 → 156.0.8078.4 (r1248); 1.65.0 и 1.65.1 → 158.0.8127.18 (r1254);
  1.65.2 → 159.0.8154.6 (r1255). 1.65.2 — последний выпуск (14.11.2026), его и
  берём. Его `requires_dist` — только `greenlet<4,>=3.1.1`; резолвер в
  `python:3.14.10-slim-bookworm` даёт ровно `greenlet==3.5.6`,
  `playwright==1.65.2`.
- **Драйвер node в playwright 1.65.0–1.65.2 не стартует без `libatomic1`**
  (`error while loading shared libraries: libatomic.so.1`, проверено на всех
  трёх); в slim-bookworm её нет. С отдельной строкой
  `RUN apt-get … install … libatomic1` перед `RUN pip install` черновой образ
  собирается (~2 мин), `chrome --version` → `Google Chrome for Testing
  159.0.8154.6`, `m30fix_pins.py` — `ok`, `m30fix_images.sh` — `ok`
  (все провайдеры, lock образа playwright сверен с 1.65.2),
  `m30fix_stand.sh playwright` — `ok` (обе сборки браузера — `chrome` и
  `chrome-headless-shell`, которую playwright 1.65 запускает при
  `headless=True`, — 159.0.8154.6; проба читает страницу напрямую и через
  http-прокси с паролем); на образе M30 —
  `FAIL: chromium 156.0.8078.4 < 156.0.8078.47`.
- **One-shot playwright-Chromium не содержит:** в `abg-m30-oneshot:test` в
  `~/.cache/ms-playwright` только `ffmpeg-1013`, `/ms-playwright` нет, браузер —
  Google Chrome из `patchright install chrome`. Пакет playwright там нужен
  scrapling 0.5.2 (`playwright>=1.64.1`) и для `cmp`/`ln -f` драйвера node:
  **пин playwright в one-shot и в образе scrapling остаётся 1.64.1.**

Предположение (не проверено): Chrome for Testing 159.0.8154.6 — ветка старше
156, фикс CVE влит в trunk до ветвления 158/159 (обычная практика Chromium;
бюллетень называет уязвимыми версии «prior to 156.0.8078.47»).

## Решения постановщика

- **Механизм пропуска — обёртка метода на экземпляре сессии**, не подкласс и
  не патч класса: затрагивает ровно один объект `self.session`, не меняет тип
  (фейковые сессии чекера M24 и тестов без `_cloudflare_solver` продолжают
  работать), не трогает `AsyncStealthySession` и другие сессии в процессе.
- **Признаки Cloudflare** (любой → вызвать оригинал):
  S1 — `detect_challenge(status, headers, content)[1]` пересекается с
  `{"header_cf_mitigated", "body_cf_challenges_host", "body_cf_chl_opt",
  "body_cf_chl", "body_cf_challenge_platform", "body_just_a_moment"}`, где
  `status, headers` — последний записанный `_page_setup` документ главного
  фрейма в ТЕКУЩЕМ `navigate` (нет записей → `None, None`);
  S2 — `_detect_cloudflare` класса сессии есть и вернул не `None`;
  S3 — у `page.frames` есть фрейм с URL, начинающимся с
  `https://challenges.cloudflare.com/` или `http://challenges.cloudflare.com/`;
  S4 — в `content` (без учёта регистра) есть `cf-turnstile` или `cf_turnstile`
  (разметка виджета уже в DOM, а скрипт Turnstile ещё не подгружен: прежний
  пятисекундный опрос scrapling такой виджет дожидался).
  Одиночное попадание S1 (например, только `__cf_chl` или ссылка на
  `challenges.cloudflare.com`) намеренно достаточно: лишние 5 с на редкой
  обычной странице с таким упоминанием дешевле пропущенной заглушки.
  Вердикты без признаков CF (`access_denied`, `rate_limited`, Qrator, Akamai,
  PerimeterX, капча без CF) решатель не вызывают.
- **Отказ безопасный в сторону решателя:** `page.content()` бросил, или вызов
  `_detect_cloudflare` бросил → вызвать оригинал.
- **Повторы:** `_attempts > 0` → оригинал без проверки (рекурсия решателя идёт
  через обёртку).
- **playwright в образе провайдера playwright → 1.65.2** + `libatomic1`.

## Что сделать

Разрешённые файлы: `bench/providers/docker/probe.py` (только `ScraplingAdapter`
и новые функции/константы рядом с ним), `bench/providers/docker/Dockerfile.playwright`,
`bench/providers/docker/constraints/playwright.txt`, `tests/test_probe.py`
(только классы `ScraplingAdapterTests` и `DockerDescriptorTests`).

1. **`ScraplingAdapter.start`:** после `self.session = StealthySession(**options)`
   и до `__enter__` взять `original = getattr(self.session, "_cloudflare_solver", None)`;
   если `callable(original)` — присвоить `self.session._cloudflare_solver`
   обёртку `(page, _attempts=0)` по «Решениям постановщика»; без
   `_cloudflare_solver` (фейки) — ничего не подменять. Обёртка возвращает
   `None`, если признаков нет, иначе `return original(page, _attempts)`.
2. **`ScraplingAdapter.navigate`:** сделать `recorded_docs` текущего вызова
   доступным обёртке (например, `self._recorded_docs = recorded_docs` до
   `fetch`). Существующие строки `navigate` и `start` не переписывать сверх
   нужного (на них ссылаются мутационные ворота `tests/mutation_gate_scrapling.py`).
   Известно: мутант № 3 этих ворот ищет строку, которой нет уже на
   `23ab333` (до M30), — это не дефект вехи, ворота не чинить.
3. **Тесты** в `ScraplingAdapterTests`, именно с этими именами (фейковая
   сессия с `_cloudflare_solver`-счётчиком и `_detect_cloudflare`, фейковая
   страница с `content()`/`frames`; `fetch` фейка зовёт `page_setup`, шлёт
   ответы документа и затем `self._cloudflare_solver(page)`, как sync-путь
   scrapling; судить по числу и аргументам вызовов ОРИГИНАЛА, не по времени):
   - `test_scrapling_cf_gate_skips_solver_without_cloudflare` — чистая
     страница (и страница с `/cdn-cgi/challenge-platform/scripts/jsd/main.js`,
     и 403 без CF-признаков): оригинал вызван 0 раз, `navigate` вернул
     страницу;
   - `test_scrapling_cf_gate_calls_solver_on_cloudflare` — по одному случаю на
     S1-тело (фикстура `tests/fixtures/cf_interstitial_200body_403.html`),
     S1-заголовок (`cf-mitigated` в записанном документе при чистом теле),
     S2 (`_detect_cloudflare` → `"embedded"`), S3 (фрейм
     `https://challenges.cloudflare.com/...`), S4 (`<div class="cf-turnstile"
     data-sitekey="x">` без скрипта Turnstile): оригинал вызван ровно 1 раз с той
     же страницей и `_attempts == 0`;
   - `test_scrapling_cf_gate_delegates_retries_and_errors` — вызов обёртки с
     `_attempts=1` на чистой странице доходит до оригинала с `_attempts == 1`
     без чтения `content()`; `content()` бросает → оригинал вызван; сессия без
     `_cloudflare_solver` → `start`/`navigate` работают, атрибут не появился.
4. **`Dockerfile.playwright`:** пакет `"playwright==1.65.2"`; перед строкой
   `RUN pip install --no-cache-dir -c /tmp/constraints.txt …` — отдельная
   строка `RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*`
   (в одну `RUN pip install …` её не вносить: `m30_pins.py` требует, чтобы
   строка начиналась с `RUN pip install`). Остальное без изменений.
5. **`constraints/playwright.txt`** — перегенерировать резолвером так же, как в
   M30 (ожидаемо `greenlet==3.5.6`, `playwright==1.65.2`; если резолвер в день
   прогона даёт другое — то, что он даёт, `m30_image_lock.py` сверит).
6. **`DockerDescriptorTests.test_patchright_and_playwright_versions_are_pinned`:**
   ожидать `playwright==1.65.2` в `Dockerfile.playwright`.

## Не трогать

- Пины one-shot (`deploy/Dockerfile.oneshot`, `deploy/oneshot-constraints.txt`)
  и образа scrapling (`Dockerfile.scrapling`, `constraints/scrapling.txt`) —
  playwright там остаётся 1.64.1; версии scrapling, patchright, curl_cffi.
- Остальные адаптеры `probe.py`, `detect_challenge` и его правила,
  `_cancel_auth_handler`, релей.
- Спеки и стенды (`docs/specs/**`, включая `docs/specs/checks/**`) — критерии
  сверяют sha256 и равенство с `origin/main`.
- Всё, что «Не трогать» у M30: `gateway/`, `bench/runner/`,
  `bench/providers/registry.py`, `scripts/`, `deploy/compose.yaml`, `README.md`,
  `docs/`, `TASKS.md`, `CHANGELOG.md`, `pyproject.toml`, прочие тесты,
  `tests/probe_*.py`, `tests/fixtures/*`, `tests/mutation_gate_*.py`,
  `tests/test_service.py`.
- 🚨 Боевые образы и теги (`abg-*:m2/m4/m8`, `abg-runtime:*`,
  `ghcr.io/stufently/*`) не собирать, не перетегировать, не удалять. Сборка —
  только `abg-m30-*:test` (так делают стенды). Без `docker push`,
  `docker system prune`, `docker rmi` чужих образов.
- 🚨 Репозиторий публичный: ни внутренних доменов, IP, путей `/home/...`.

## Разрешения

Можно: читать весь репозиторий; Docker под `--user 1002:1002` для сьюта,
резолвера и проверок; `docker build` с сетью под тегами `abg-m30-*:test`;
стенды (сами создают и удаляют сети/контейнеры с префиксами
`m26-`/`m27-`/`m29-`/`m30fix-`); локальные коммиты в ветке `m30-deps-refresh`
(новым коммитом поверх M30, не `--amend`, не rebase).
Нельзя: push, pull, установки на хост, sudo, хостовый python в клоне,
правка чужих контейнеров/сетей/образов.

## Критерии приёмки

Порядок прогона — по номерам: AC-105 и AC-107 гоняют образ one-shot из AC-103,
AC-106 — образ playwright из AC-104.

- **AC-101.** Полный сьют, замороженные пробы и три новых теста обёртки зелёные:
  `bash -c 'I=python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56; R="docker run --rm --network none --user 1002:1002 -v $PWD:/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 $I python3 -m unittest"; $R discover -q -s tests -t . && $R -q tests.probe_m9_transport tests.probe_m10_product tests.probe_m11_api_cli tests.probe_m12_service tests.probe_m12_service_regressions tests.probe_m13_late_container && $R -v tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_skips_solver_without_cloudflare tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_calls_solver_on_cloudflare tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_delegates_retries_and_errors tests.test_probe.DockerDescriptorTests.test_patchright_and_playwright_versions_are_pinned && grep -q "playwright==1.65.2" tests/test_probe.py'`
- **AC-102.** Пины M30 с playwright 1.65.2 и libatomic1 в образе playwright:
  `bash -c 'o=$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e PYTHONDONTWRITEBYTECODE=1 python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d python3 docs/specs/checks/m30fix_pins.py); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-103.** Образ one-shot с новой пробой собирается, равен своему constraints, флаги Chrome как в M30:
  `bash -c 'o=$(bash docs/specs/checks/m30_images.sh oneshot); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-104.** Образы провайдеров (playwright сверен с 1.65.2) и рантайм-образ сервиса:
  `bash -c 'o=$(bash docs/specs/checks/m30fix_images.sh); r=$?; printf "providers: %s\n" "$o"; test $r = 0 && test "$o" = ok || exit 1; o=$(bash docs/specs/checks/m30_images.sh runtime); r=$?; printf "runtime: %s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-105.** Живой замер ступени scrapling: чистая страница за 3 с в бюджете 7 с без вызова решателя, страница с признаком CF доходит до решателя:
  `bash -c 'o=$(bash docs/specs/checks/m30fix_stand.sh scrapling); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-106.** Обе сборки Chrome в образе playwright не ниже 156.0.8078.47, проба читает страницу напрямую и через прокси:
  `bash -c 'o=$(bash docs/specs/checks/m30fix_stand.sh playwright); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-107.** Стенды M29, M27 и M26 на новом образе one-shot:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && for p in patchright scrapling; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m29_stand.sh $p); r=$?; printf "m29 %s: %s\n" "$p" "$o"; test $r = 0 && test "$o" = ok || exit 1; done && for s in relay frame sw socks auth tls refuse; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m27_stand.sh $s); r=$?; printf "m27 %s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done && for s in http socks compat; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m26_stand.sh $s); r=$?; printf "m26 %s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-108.** Стенды и чекеры не изменены, чекеры M24, M25 и M27 печатают ok:
  `bash -c 'printf "%s\n" "a92dd6e7ffa446540acc4d26ed073853d64fcede4b855ccd2f2fcc2016e23533  docs/specs/checks/m24_cf_detector.py" "087f0534692c114e7358c72ddaa974639d5c8398c250ef13592e1f2cafe76b2d  docs/specs/checks/m25_turnstile_click.py" "934e6b16c590b021fa0fb51c5d07edaadc108e503d81dd9f86a1507ade9a287f  docs/specs/checks/m26_proxy_ladder.py" "7b150645988eac20ea43e78909fc2cab6e7a53c18d91e2f0b807e5a1367fd00e  docs/specs/checks/m26_stand.sh" "79cfb736d9eb73c0a107670c29b1e8e0de9b1ed983d525c47743970fec7f6074  docs/specs/checks/m26_target.py" "86449844e45d1b2ea7e3bdadd6caeca0c2a349a2719f04a052d82238e55f6fcc  docs/specs/checks/m27_proxy_relay.py" "5220a6f903e48f7200bd409d934363cbc18797199e56cb89e70529ddedc168ae  docs/specs/checks/m27_stand.sh" "c657ac0d254fa65fcbeb837b039964f00ec5be45bd59c9a3741c667a462877a0  docs/specs/checks/m27_target.py" "d460c4f50d7022dcbeb152db48c3f8750f78871fed9a0010a97f62dc50a2f4b7  docs/specs/checks/m29_stand.sh" "4b339d3f0c37b2c950abb1e20b68784612addcf35dbeadccc1f3f9ab22f01cc6  docs/specs/checks/m30_flags.py" "21c1df245cea8f4cb14e987d717f63f556dfd6d1b86c245e04e119a6eedf8d5b  docs/specs/checks/m30_image_lock.py" "a705cd28d544b0681420cdc73b31781debf6aef3870736c4d19a9703db2df1e4  docs/specs/checks/m30_images.sh" "5e9ac757cded61eaac6fa08f63d68bb4844bbef7033df50bcd1e23fc52563a54  docs/specs/checks/m30_pins.py" "754bb7c6ca9b7c611188a5404d0fa6b9319be013da81ac2e452fdef18ae5a990  docs/specs/checks/m31_stand.py" "86d4df1c06840b90b80fdfc123bc6955d752f4905cc5fcf33763d91f9104ed41  docs/specs/checks/m31_stand.sh" "8943be04c6c216de4ff3e1672bbd1426ce2b3e2fc3b16c6806c1f1c13fcb6eba  docs/specs/checks/m30fix_browsers.py" "b49c1951022db9710336ec3d2b0e8a7b1aff58788a6640aece21af372e0696c0  docs/specs/checks/m30fix_images.sh" "a9ff8bca46c3dd59a88e489ac4aec483da53306804e6acef2a64310cba111557  docs/specs/checks/m30fix_pins.py" "51f05e7a8ed4ca06d96ef039c1cbd8d48dddc086f9862c3d1564dadaa3c7b143  docs/specs/checks/m30fix_stand.sh" "cfd0fb3e310ff2d7c8f8141bdaae62f64b25b1a4353385cd4527e1b835e5cb8d  docs/specs/checks/m30fix_target.py" | sha256sum -c --quiet && for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-109.** Изменения поверх M30 только в разрешённых путях, границы M30 соблюдены, дерево чистое:
  `bash -c 'M=8b25b223f0f21d1165c87446b60518e74c0424d7; git cat-file -e "$M^{commit}" && git merge-base --is-ancestor 0ed4376d58559256576aec453876971dd235f37f HEAD && git diff --quiet origin/main HEAD -- docs/specs && git diff --quiet "$M" HEAD -- . ":(exclude)docs/specs" ":(exclude)bench/providers/docker/probe.py" ":(exclude)bench/providers/docker/Dockerfile.playwright" ":(exclude)bench/providers/docker/constraints/playwright.txt" ":(exclude)tests/test_probe.py" && for f in bench/providers/docker/probe.py bench/providers/docker/Dockerfile.playwright bench/providers/docker/constraints/playwright.txt tests/test_probe.py; do test -n "$(git diff --name-only "$M" HEAD -- "$f")" || exit 1; done && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD -- . ":(exclude)deploy/Dockerfile.oneshot" ":(exclude)deploy/Dockerfile" ":(exclude)deploy/oneshot-constraints.txt" ":(exclude)bench/providers/docker/Dockerfile.*" ":(exclude)bench/providers/docker/constraints" ":(exclude)bench/providers/docker/probe.py" ":(exclude)tests/test_probe.py" ":(exclude)tests/test_service.py" && test "$(git ls-tree --name-only HEAD bench/providers/docker/constraints/ | tr "\n" " ")" = "bench/providers/docker/constraints/curl_cffi.txt bench/providers/docker/constraints/patchright.txt bench/providers/docker/constraints/playwright.txt bench/providers/docker/constraints/scrapling.txt " && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`

Соответствие критериям M30 (по номерам 1–10 из её спеки): 1 → AC-101;
2 → AC-102 (заменён: пин playwright образа playwright меняется намеренно);
3 → AC-103; 4 → AC-104 (заменён тем же образом); 5 → AC-104; 6–8 → AC-107;
9 → AC-108; 10 → AC-109 (заменён: добавлен `probe.py`). Машинная приёмка
M30 по её спеке после этой вехи на критериях 2, 4 и 10 ожидаемо красная.

## Порядок работы

До первой правки на клоне как есть: AC-109 обязан падать только на проверке
«`probe.py`, `Dockerfile.playwright`, `constraints/playwright.txt`,
`tests/test_probe.py` изменены относительно M30» (условия до неё —
`cat-file`, `--is-ancestor`, равенство `docs/specs` с `origin/main` и дифф с
M30 вне разрешённых — rc 0); AC-105 на `abg-m30-oneshot:test` печатает
`FAIL: /clean #1 … elapsed_ms ~5800`. Иное — blocker с выводом. Затем
обёртка и тесты, AC-101; Dockerfile и constraints, AC-102; AC-103, AC-104,
AC-105, AC-106, AC-107, AC-108, AC-109. Один новый коммит (или несколько)
поверх M30.

## Авторевью

Перекрёстное ревью проводит постановщик при приёмке. Исполнитель обёртку ревью
не запускает и квитанций не пишет; его часть — зелёные критерии и честный
`report.json`.

## Контракт отчёта

`report.json` в корне клона, untracked, перезаписать: ровно 9 записей
AC-101…AC-109, `command` посимвольно из этой спеки:

```json
{"criteria": [{"id": "AC-101", "status": "pass|fail|blocked",
               "command": "<команда из спеки>", "rc": 0, "note": "<улика>"}]}
```

`blocked` — `"rc": null` и дословная ошибка в `note`. Обходить
несовместимость запрещено (`--no-deps`, `|| true`, `set +e` в команде и т. п.).

## Контракт на невыполнимое

Остановиться и записать один список blocker с уликами в `report-blocked.md`,
если: проверка «до первой правки» ведёт себя не так, как описано; у
установленного scrapling `fetch` не зовёт `self._cloudflare_solver(page)` или
присвоение атрибута экземпляру не перекрывает метод; AC-105 не укладывается в
пороги без правки стенда или порогов; playwright 1.65.2 не собирается или
Chrome в нём ниже 156.0.8078.47; для зелёного сьюта или стенда нужна правка
файла вне разрешённых; сборка падает из-за сети/реестра (`blocked`, не обход).
Спеку, стенды, чекеры, критерии и BASE не менять, rc не выдумывать, наружу
ничего не публиковать.

## Стыки с соседними вехами

После приёмки — шаги постановщика из M30 (CHANGELOG, серия живых целей, выпуск
0.1.10 только с подтверждения владельца, пины в скиле `abg-fetch` и check-sites CI).
M31 (`docs/specs/m31-client-hints.md`) получает ту же лестницу с обёрткой.
