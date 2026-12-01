# M30 — patchright 1.64.4, scrapling 0.5.2 и пины образов

## Шапка и где работать

Репозиторий ai-browser-gateway, 01.12.2026.

BASE_SHA: 0010b416b6e8d964ff391fccfd3934b6a754e644 (коммит спеки и стендов; следующий коммит только вписывает эту строку и BASE в AC-010)

Клон делается от вершины `main` не раньше BASE_SHA; в базе есть выпуск
0.1.9 (M29), эта спека, спека следующей вехи `docs/specs/m31-client-hints.md`
(её не трогать) и файлы стенда `docs/specs/checks/m30_*`, `m31_*`.
Критерий границ считает дифф от `git merge-base HEAD origin/main`, поэтому
клон делается только `make_clone.sh`. Исполнитель — `cx`; мутаций по новым
тестам у вехи почти нет (правятся пины в тестах), независимую проверку
гоняет постановщик.

Новая ветка: `m30-deps-refresh`. Живое дерево постановщика не трогать.
git pull в клоне не делать; push в origin запрещён, работу заберёт
постановщик через `git fetch` из клона. Базовые образы постановщик стянул
заранее (дайджесты ниже и в `docs/specs/checks/m30_pins.py`).

## Задача и почему

1. **patchright 1.62.3 палится.** В дефолтном `--disable-features`
   patchright до 1.64.2 стоит `MediaRouter`; Fingerprint Pro по нему
   ставит `chromium_automation` (issue patchright #255, фикс #256).
   Последний stable — 1.64.4 (02.11.2026). playwright — 1.64.1 (последний
   1.64.x; 1.65.x не брать: в 1.65 менялась обработка запросов, а
   patchright 1.65 на PyPI нет).
2. **scrapling 0.4.15 → 0.5.2** (29.11.2026): решалка Cloudflare лучше
   (отложенный виджет, ограниченные повторы); требует patchright ≥1.64.4,
   playwright ≥1.64.1.
3. **Образы провайдеров не воспроизводимы.** `bench/providers/docker/Dockerfile.*`
   собираются от плавающего `python:3.14-slim-bookworm` / `python:3.14-slim`
   без lock: сборка того же коммита сегодня даёт другой набор пакетов
   (`scrapling[fetchers]==0.4.15` сейчас тянет playwright 1.65.2, а
   `scrapling==0.5.2` без ограничений — тоже 1.65.2). Нужны дайджест
   базового образа и constraints-файл транзитивных зависимостей.
4. **Гигиена:** python 3.14.7 → 3.14.10 (one-shot, сервис, провайдеры),
   docker CLI 29.8.0 → 29.10.1 в рантайм-образе сервиса.

Ломается и чинится в этой же вехе: тест пина scrapling в
`tests/test_probe.py` (`DockerDescriptorTests`) и тест дайджестов
`tests/test_service.py` (`ImageContractTests`).

## Что проверено вживую, а что предположение

Проверено постановщиком 01.12.2026 (реестры, Docker, исходники):

- PyPI: patchright 1.64.4 — последний (после него на PyPI ничего);
  playwright: 1.64.0, 1.64.1, затем 1.65.0–1.65.2 → берём 1.64.1;
  scrapling 0.5.2, его `requires_dist` (fetchers): `curl_cffi>=0.17.0`,
  `playwright>=1.64.1`, `patchright>=1.64.4`, `browserforge>=1.2.4`,
  `apify-fingerprint-datapoints>=0.16.0`, `msgspec`, `anyio`, `protego`,
  `click`. curl_cffi 0.17.0 — последний, остаётся.
- Docker Hub: `python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d`
  (тот же дайджест у `3.14-slim-bookworm`), `python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604`,
  `docker:29.10.1-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25`
  (`docker --version` → `Docker version 29.10.1, build c48360f`). Все три
  стянуты на хост. Python 3.15 уже вышел, но веха остаётся на ветке 3.14
  (патч-апгрейд; смена минорной версии — отдельное решение).
- `pip install --dry-run` в `python:3.14.10-slim-bookworm` для
  `curl_cffi==0.17.0 patchright==1.64.4 playwright==1.64.1 "scrapling[fetchers]==0.5.2"`
  разрешается без конфликтов в 23 дистрибутива: anyio 4.16.0,
  apify-fingerprint-datapoints 0.17.0, browserforge 1.2.4, certifi 2026.11.20,
  cffi 2.1.1, click 8.5.1, cssselect 1.6.0, curl-cffi 0.17.0, frostwork 0.2.2,
  greenlet 3.5.6, idna 3.20, lxml 6.2.1, msgspec 0.23.0, orjson 3.13.0,
  patchright 1.64.4, playwright 1.64.1, protego 0.7.0, pycparser 3.12,
  pyee 14.0.0, scrapling 0.5.2, tld 0.13.2, typing-extensions 4.16.0, w3lib 2.6.0.
  По отдельности: `curl_cffi==0.17.0` → 4 (certifi, cffi, curl-cffi,
  pycparser), `patchright==1.64.4` → 4 (greenlet, patchright, pyee,
  typing-extensions), `playwright==1.64.1` → 4, `scrapling[fetchers]==0.5.2`
  → те же 23, но с playwright 1.65.2 — поэтому constraints обязательны.
  Если к моменту прогона у транзитивных пакетов вышли новые версии,
  constraints фиксируют то, что даёт резолвер в день прогона; четыре
  главных пина (curl-cffi 0.17.0, patchright 1.64.4, playwright 1.64.1,
  scrapling 0.5.2) не меняются.
- Колёса manylinux x86_64: `patchright/driver/node` и `playwright/driver/node`
  у 1.64.4 и 1.64.1 побайтно равны (sha256 `e32e2d16…cfafb`), поэтому
  `cmp` + `ln -f` в `deploy/Dockerfile.oneshot` остаются рабочими.
  В `coreBundle.js` patchright 1.64.4 список `disabledFeatures`
  отфильтрован `feature !== "MediaRouter"`; у playwright 1.64.1 MediaRouter
  остаётся (ванильный контроль, это нормально).
- Черновая сборка постановщика (не в репозитории): `deploy/Dockerfile.oneshot`
  с новыми FROM и пинами собирается за ~1,5 мин; Chrome в образе
  158.0.8127.88; `m30_flags.py patchright` и `scrapling` — `ok`
  (на образе 0.1.9 оба `FAIL: MediaRouter в --disable-features`);
  все стенды на черновом образе `ok`: `m29_stand.sh patchright|scrapling`,
  `m27_stand.sh relay|frame|sw|socks|auth|tls|refuse`,
  `m26_stand.sh http|socks|compat`. То есть `_cancel_auth_handler`
  (route/unroute, M27) на patchright 1.64.4 работает: сценарий `auth` зелёный.
- Черновое дерево с constraints (копия репозитория в песочнице постановщика:
  `COPY constraints/<p>.txt /tmp/constraints.txt` перед `RUN pip install --no-cache-dir -c /tmp/constraints.txt …`)
  проходит `m30_pins.py` — `ok` (на BASE — FAIL по каждому файлу) и
  `m30_images.sh runtime|oneshot|providers` — все `ok` (4 с, 85 с, 264 с
  при прогретом кэше apt/pip слоёв). Черновой `scrapling.txt` совпал с
  `oneshot-constraints.txt` (23 строки).
- **scrapling 0.5.2, прочитан исходник sdist** (`scrapling-0.5.2.tar.gz`,
  sha256 `fb5af283…c73cd`): `scrapling.fetchers.StealthySession` есть
  (ленивый импорт); `StealthConfig` принимает все опции, которые передаёт
  `ScraplingAdapter.start` (`headless`, `real_chrome`, `solve_cloudflare`,
  `google_search`, `timeout`, `retries` — 1..10, `proxy`, `block_webrtc`);
  `fetch()` принимает `solve_cloudflare`, `timeout` и **`page_setup`**:
  он вызывается один раз на попытку ДО `page.goto`, исключение внутри
  только логируется (`log.error`), не роняет fetch; `session.context`
  есть (`_base.py`, `self.context`). `executable_path` теперь из env
  `SCRAPLING_EXECUTABLE_PATH`, `cdp_url` — только в `RemoteSession`;
  проба не использует ни то, ни другое. `real_chrome=True` → канал `chrome`.
  Правка `probe.py` для 0.5.2 не нужна.

Предположения (не проверены): образы `camoufox`, `primp`, `pydoll` на
новом базовом образе собираются (тот же Debian bookworm, пакеты не
меняются; в критериях их сборки нет — только статический пин FROM).
Google Chrome ставится `patchright install chrome` из репозитория Google в
момент сборки и дайджестом не фиксируется — это осознанный остаток.

## Решения постановщика

- **FROM:** все `bench/providers/docker/Dockerfile.*` и
  `deploy/Dockerfile.oneshot` — `python:3.14.10-slim-bookworm@sha256:e60ad028…`;
  `Dockerfile.rss` и `Dockerfile.wayback` (были `python:3.14-slim`) —
  `python:3.14.10-slim@sha256:f57c4c23…`; `deploy/Dockerfile` —
  `python:3.14.10-slim@sha256:f57c4c23…` и
  `COPY --from=docker:29.10.1-cli@sha256:4e60c316…`. Полные строки — в
  `docs/specs/checks/m30_pins.py`.
- **Пакеты:** one-shot — `curl_cffi==0.17.0 patchright==1.64.4
  playwright==1.64.1 "scrapling[fetchers]==0.5.2"`; `Dockerfile.patchright` —
  `"patchright==1.64.4"`; `Dockerfile.playwright` — `"playwright==1.64.1"`;
  `Dockerfile.scrapling` — `"scrapling[fetchers]==0.5.2"`;
  `Dockerfile.curl_cffi` — `"curl_cffi==0.17.0"` (без изменений). Остальное
  в Dockerfile'ах (порядок шагов, `cmp`/`ln -f` node, `pip uninstall -y pip`
  в one-shot, apt, ENV, ENTRYPOINT) не менять.
- **Constraints** — по файлу на образ с pip-установкой из лестницы и
  ванильный контроль:
  `deploy/oneshot-constraints.txt`,
  `bench/providers/docker/constraints/{curl_cffi,patchright,playwright,scrapling}.txt`.
  Формат: строки `имя==версия`, имя в нормальной форме PEP 503 (строчные,
  разделитель `-`), отсортированы, без дублей, без pip/setuptools/wheel;
  строки `#` допустимы (комментарий-заголовок, как перегенерировать).
  Набор ровно равен установленному в образе (кроме pip) — это сверяет
  `m30_image_lock.py`. Форма в Dockerfile строгая (её сверяет
  `m30_pins.py`): отдельная строка `COPY constraints/<провайдер>.txt /tmp/constraints.txt`
  (в one-shot — `COPY deploy/oneshot-constraints.txt /tmp/constraints.txt`)
  перед единственной строкой, начинающейся с
  `RUN pip install --no-cache-dir -c /tmp/constraints.txt `, дальше пакеты
  как сейчас. В каталоге `bench/providers/docker/constraints/` — ровно
  четыре файла.
  Хэши (`--require-hashes`) не вводим: с `patchright install` и
  extras это отдельная работа.
- **camoufox, primp, pydoll** (только бенчмарк, не лестница): только пин
  FROM, без constraints и без смены версий пакетов.
- **Стенды** `m26/m27/m29_stand.sh` постановщик научил брать образ из
  `ABG_STAND_IMAGE` (по умолчанию — прежний дайджест); критерии вехи
  гоняют их на собранном `abg-m30-oneshot:test`.

## Что сделать

Разрешённые файлы: `deploy/Dockerfile.oneshot`, `deploy/Dockerfile`,
новый `deploy/oneshot-constraints.txt`, `bench/providers/docker/Dockerfile.*`,
новые `bench/providers/docker/constraints/{curl_cffi,patchright,playwright,scrapling}.txt`,
`tests/test_probe.py` (только класс `DockerDescriptorTests`),
`tests/test_service.py` (только класс `ImageContractTests`).

1. FROM и пины пакетов — по «Решениям постановщика».
2. Constraints: сгенерировать резолвером в целевом базовом образе, например
   `docker run --rm --user 1002:1002 -e HOME=/tmp <BOOKWORM> sh -c 'pip install -q --dry-run --report /tmp/r.json --no-cache-dir <пакеты> && cat /tmp/r.json'`
   (сохранить в файл, выбрать `install[].metadata.name/version`,
   нормализовать имя), для `scrapling.txt` — вместе с `playwright==1.64.1`
   (иначе резолвер возьмёт 1.65.2). Затем образ собирается с `-c`, и
   `m30_image_lock.py` подтверждает равенство.
3. `tests/test_probe.py`, `DockerDescriptorTests`: пин scrapling → 0.5.2;
   добавить проверку пинов `patchright==1.64.4` (patchright) и
   `playwright==1.64.1` (playwright) и того, что FROM каждого
   провайдерского Dockerfile содержит `@sha256:`.
4. `tests/test_service.py`, `ImageContractTests`: новые дайджесты python и
   docker CLI.

## Не трогать

- 🚨 `bench/providers/docker/probe.py` — веха без правок кода пробы
  (проверено: 0.5.2 совместим). Если стенд или сьют без правки пробы не
  зелёные — стоп по контракту, а не правка.
- Спеки и стенды (`docs/specs/**`, включая `docs/specs/checks/**` и
  `docs/specs/m31-client-hints.md`) — критерии сверяют sha256.
- `gateway/`, `bench/runner/`, `bench/providers/registry.py`, `scripts/`,
  `deploy/compose.yaml`, `README.md`, `docs/`, `TASKS.md`, `CHANGELOG.md`,
  `pyproject.toml`, прочие тесты, `tests/probe_*.py`, `tests/fixtures/*`,
  `tests/mutation_gate_*.py`.
- Версии `curl_cffi`, `camoufox`, `primp`, `pydoll-python` — без изменений.
- 🚨 Боевые образы и теги: `abg-*:m2`, `abg-*:m4`, `abg-*:m8`,
  `abg-runtime:*`, `ghcr.io/stufently/*` не собирать, не перетегировать,
  не удалять. Сборка — только под тегами `abg-m30-*:test` (так делает
  `m30_images.sh`). Без `docker push`, `docker system prune`, `docker rmi`
  чужих образов.
- 🚨 Репозиторий публичный: ни внутренних доменов, IP, путей `/home/...`.

## Разрешения

Можно: читать весь репозиторий; Docker под `--user 1002:1002` для
сьюта, резолвера и проверок; `docker build` с сетью (PyPI, Debian,
Google Chrome, CDN браузера playwright) только под тегами `abg-m30-*:test`;
стенды (сами создают и удаляют сети/контейнеры с префиксами
`m26-`/`m27-`/`m29-`); локальные коммиты в ветке `m30-deps-refresh`.
Нельзя: push, `docker pull` базовых образов не из спеки, установки на
хост, sudo, правка чужих контейнеров/сетей/образов.

## Критерии приёмки

Критерии с шестого по восьмой гоняют стенды на образе, который собирает
третий критерий; порядок прогона — по номерам.

- **AC-001.** Полный сьют и замороженные пробы зелёные:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest discover -q -s tests -t . && docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -q tests.probe_m9_transport tests.probe_m10_product tests.probe_m11_api_cli tests.probe_m12_service tests.probe_m12_service_regressions tests.probe_m13_late_container'`
- **AC-002.** Пины FROM, пакетов и constraints во всех Dockerfile:
  `bash -c 'o=$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e PYTHONDONTWRITEBYTECODE=1 python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d python3 docs/specs/checks/m30_pins.py); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-003.** Образ one-shot собирается, равен своему constraints, Chrome без MediaRouter у patchright и scrapling:
  `bash -c 'o=$(bash docs/specs/checks/m30_images.sh oneshot); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-004.** Образы провайдеров curl_cffi, patchright, playwright, scrapling, curl, rss, wayback собираются и равны своим constraints:
  `bash -c 'o=$(bash docs/specs/checks/m30_images.sh providers); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-005.** Рантайм-образ сервиса на python 3.14.10 и docker CLI 29.10.1:
  `bash -c 'o=$(bash docs/specs/checks/m30_images.sh runtime); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-006.** Стенд M29 на новом образе у patchright и scrapling:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && for p in patchright scrapling; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m29_stand.sh $p); r=$?; printf "%s: %s\n" "$p" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-007.** Стенд M27 на новом образе, все семь сценариев:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && for s in relay frame sw socks auth tls refuse; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m27_stand.sh $s); r=$?; printf "%s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-008.** Стенд M26 на новом образе:
  `bash -c 'docker image inspect abg-m30-oneshot:test >/dev/null && for s in http socks compat; do o=$(ABG_STAND_IMAGE=abg-m30-oneshot:test bash docs/specs/checks/m26_stand.sh $s); r=$?; printf "%s: %s\n" "$s" "$o"; test $r = 0 && test "$o" = ok || exit 1; done'`
- **AC-009.** Стенды и чекеры не изменены, чекеры M24, M25 и M27 печатают ok:
  `bash -c 'printf "%s\n" "a92dd6e7ffa446540acc4d26ed073853d64fcede4b855ccd2f2fcc2016e23533  docs/specs/checks/m24_cf_detector.py" "087f0534692c114e7358c72ddaa974639d5c8398c250ef13592e1f2cafe76b2d  docs/specs/checks/m25_turnstile_click.py" "934e6b16c590b021fa0fb51c5d07edaadc108e503d81dd9f86a1507ade9a287f  docs/specs/checks/m26_proxy_ladder.py" "7b150645988eac20ea43e78909fc2cab6e7a53c18d91e2f0b807e5a1367fd00e  docs/specs/checks/m26_stand.sh" "79cfb736d9eb73c0a107670c29b1e8e0de9b1ed983d525c47743970fec7f6074  docs/specs/checks/m26_target.py" "86449844e45d1b2ea7e3bdadd6caeca0c2a349a2719f04a052d82238e55f6fcc  docs/specs/checks/m27_proxy_relay.py" "5220a6f903e48f7200bd409d934363cbc18797199e56cb89e70529ddedc168ae  docs/specs/checks/m27_stand.sh" "c657ac0d254fa65fcbeb837b039964f00ec5be45bd59c9a3741c667a462877a0  docs/specs/checks/m27_target.py" "d460c4f50d7022dcbeb152db48c3f8750f78871fed9a0010a97f62dc50a2f4b7  docs/specs/checks/m29_stand.sh" "4b339d3f0c37b2c950abb1e20b68784612addcf35dbeadccc1f3f9ab22f01cc6  docs/specs/checks/m30_flags.py" "21c1df245cea8f4cb14e987d717f63f556dfd6d1b86c245e04e119a6eedf8d5b  docs/specs/checks/m30_image_lock.py" "a705cd28d544b0681420cdc73b31781debf6aef3870736c4d19a9703db2df1e4  docs/specs/checks/m30_images.sh" "5e9ac757cded61eaac6fa08f63d68bb4844bbef7033df50bcd1e23fc52563a54  docs/specs/checks/m30_pins.py" "754bb7c6ca9b7c611188a5404d0fa6b9319be013da81ac2e452fdef18ae5a990  docs/specs/checks/m31_stand.py" "86d4df1c06840b90b80fdfc123bc6955d752f4905cc5fcf33763d91f9104ed41  docs/specs/checks/m31_stand.sh" | sha256sum -c --quiet && for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-010.** Изменения только в разрешённых путях, constraints-файлы есть, дерево чистое:
  `bash -c 'git merge-base --is-ancestor 0010b416b6e8d964ff391fccfd3934b6a754e644 HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD -- . ":(exclude)deploy/Dockerfile.oneshot" ":(exclude)deploy/Dockerfile" ":(exclude)deploy/oneshot-constraints.txt" ":(exclude)bench/providers/docker/Dockerfile.*" ":(exclude)bench/providers/docker/constraints" ":(exclude)tests/test_probe.py" ":(exclude)tests/test_service.py" && for f in deploy/oneshot-constraints.txt bench/providers/docker/constraints/curl_cffi.txt bench/providers/docker/constraints/patchright.txt bench/providers/docker/constraints/playwright.txt bench/providers/docker/constraints/scrapling.txt deploy/Dockerfile.oneshot deploy/Dockerfile; do test -n "$(git diff --name-only "$b" HEAD -- "$f")" || exit 1; done && test "$(git ls-tree --name-only HEAD bench/providers/docker/constraints/ | tr "\n" " ")" = "bench/providers/docker/constraints/curl_cffi.txt bench/providers/docker/constraints/patchright.txt bench/providers/docker/constraints/playwright.txt bench/providers/docker/constraints/scrapling.txt " && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`

## Порядок работы

До первой правки — на свежем клоне первая половина AC-010:
`git merge-base --is-ancestor 0010b416b6e8d964ff391fccfd3934b6a754e644 HEAD && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD`
(rc 0 обязателен, иначе blocker) и AC-002 (на BASE обязан печатать `FAIL` по
Dockerfile'ам; `ok` или Python-ошибка — blocker с выводом). Затем пины и
constraints, тесты, AC-002, AC-003, AC-004, AC-005, стенды AC-006–AC-008,
AC-009 и полный сьют.

## Авторевью

Перекрёстное ревью проводит постановщик при приёмке (свой разбор диффа,
два внешних ревьюера, живой стенд и серия живых целей). Исполнитель
обёртку ревью не запускает и квитанций не пишет; его часть — зелёные
критерии и честный `report.json`.

Спека `docs/specs/m30-deps-refresh.md` и стенды уже закоммичены в `main` до создания клона.
Если в клоне они untracked или отличаются от `origin/main` — клон сделан
не от того коммита: это blocker, ничего не коммитить.

## Контракт отчёта

`report.json` в корне клона, untracked, ровно 10 записей AC-001…AC-010,
`command` посимвольно из спеки:

```json
{"criteria": [{"id": "AC-001", "status": "pass|fail|blocked",
               "command": "<команда из спеки>", "rc": 0, "note": "<улика>"}]}
```

`blocked` — `"rc": null` и дословная ошибка в `note`. Обходить
несовместимость запрещено (`--no-deps`, `|| true`, `set +e` в команде и т. п.).

## Контракт на невыполнимое

Остановиться и записать один список blocker с уликами в
`report-blocked.md` (вывод стенда/сборки), если: первая половина AC-010
на свежем клоне не rc 0; AC-002 на BASE ведёт себя не так, как описано;
резолвер не сводит главные пины без конфликта; для зелёного стенда или
сьюта нужна правка `probe.py` или файла вне разрешённых; `cmp` node в
one-shot падает; сборка падает из-за сети/реестра (это `blocked`, а не
обход: не менять источники пакетов, не ставить `--no-deps`); стенд или
чекер требуют поведения, противоречащего спеке. Спеку, стенды, чекеры,
критерии и BASE не менять, rc не выдумывать, наружу ничего не публиковать.

## Стыки с соседними вехами

Опирается на M29 (0.1.9). Обещает следующей вехе (Client Hints в
curl_cffi): patchright 1.64.4 / scrapling 0.5.2 в one-shot и образах,
constraints-файлы, которые она при необходимости обновляет тем же способом.

**После приёмки — шаг постановщика:** CHANGELOG, серия живых целей,
выпуск образа 0.1.10 (только с подтверждения владельца), пересборка образов
провайдеров сервиса, пины в скиле `abg-fetch` (ансибль) и check-sites CI.
