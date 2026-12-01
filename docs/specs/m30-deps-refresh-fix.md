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
- **Отказ безопасный в сторону решателя:** вызов `_detect_cloudflare` бросил →
  вызвать оригинал; `page.content()` бросил → см. «Раунд 2» (это признак
  навигации; оригинал — если ошибка держится до потолка опроса).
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

## Раунд 2 — короткий опрос вместо одного снимка

Постановщик перенёс обновлённую спеку и стенды в клон так же, как в раунде 1:
`git fetch origin` и `git rebase origin/main` ветки `m30-deps-refresh`; коммиты
исполнителя (M30 и `9978d94`) переписаны поверх новой вершины `main`
с тем же содержимым. Тег `m30-pre-rebase` (коммит M30 до первого переноса)
остаётся. В `main` к этому моменту есть чужие коммиты спеки M32
(`docs/specs/m32-*`, `docs/specs/checks/m32_*`, `tests/fixtures/*`) — они
приходят с rebase, это не правки исполнителя. Поэтому AC-109 в раунде 2
переписан: всё вне разрешённых путей сверяется с `main` (merge-base), а с
коммитом M30 — только результаты M30 вне четырёх файлов фикса.

Приёмка коммита исполнителя `9978d94` (машинная 9/9) отклонена по ревью Codex:

1. **Снимок промежуточной страницы.** Страница, которая через 50 мс после
   `load` уходит скриптом на CF-проверку, в момент единственной проверки ещё
   «Redirecting» без признаков → решатель пропущен, проба вернула промежуточный
   200. Исходный решатель (опрос до 5 с) дожидался конечной страницы.
   Воспроизведено постановщиком на `9978d94` (образ с этой пробой):
   `m30fix_stand.sh redirect` → `FAIL: /redir-cf: вернулась промежуточная
   страница: … "elapsed_ms":1372, "text":" Redirecting …"`.
2. **Нет теста одиночного маркера.** Позитивный тест берёт HTML с несколькими
   признаками; одиночный `__cf_chl` (`detect_challenge` → вердикт `none`, но
   правило `body_cf_chl` сработало) не проверен.

**Решение (координатор, дефолт): ограниченный опрос по шагам, без часов.**
Функция гейта (топ-уровневая, рядом с `_scrapling_needs_cf_solver`; имя на
выбор исполнителя) при `_attempts == 0`:

- проверка признаков S1–S4 (как сейчас) даёт три исхода: «есть» → сразу
  оригинал; «нет»; «ошибка» — `page.content()` бросил (идёт навигация);
- первая проверка «есть» → оригинал. Иначе цикл не более **20 шагов**; шаг —
  `page.wait_for_timeout(250)` (не `time.sleep`: в sync-API playwright ожидание
  страницы прокачивает события), затем проверка признаков; «есть» → оригинал;
- `_page_setup` дополнительно считает навигационные запросы главного фрейма:
  `page.on("request", …)` и `page.on("requestfailed", …)` с условием
  `request.is_navigation_request() and request.frame is page.main_frame`
  (по образцу существующего `_on_response`; слушатели снимаются в `finally`
  вместе с ним). Счётчики текущего `navigate` доступны гейту так же, как
  `recorded_docs`;
- состояние страницы — `(page.url, len(recorded_docs), запросы, отказы)`.
  Навигация «в полёте», если запросов больше, чем `len(recorded_docs) + отказы`.
  Шаг «спокойный», если проверка дала «нет», состояние не изменилось с
  прошлого шага и навигации в полёте нет; иначе счётчик спокойных шагов
  обнуляется;
- перед каждым ожиданием: если у пробы задан дедлайн (`_DEADLINE`) и до него
  меньше 1000 мс (или `remaining_s()` бросил `TimeoutError`) — пропуск без
  ожидания (решатель всё равно не успел бы, а лестнице нужен остаток бюджета);
- **4 спокойных шага подряд** → пропуск (`None`, оригинал не вызывать);
- 20 шагов исчерпаны → оригинал, если последняя проверка дала «ошибка», иначе
  пропуск.

Итог: чистая статичная страница — ровно 4 ожидания по 250 мс; редирект в
пределах ~1 с после предыдущего изменения ловится; потолок ~5 с, как у
исходного опроса. Счёт шагами, а не `monotonic()`, — чтобы тесты были
детерминированы (фейковый `wait_for_timeout` ничего не ждёт).
**Принятая цена:** клиентский редирект, стартующий позже ~1 с спокойной
страницы, не дожидается.

Проверено постановщиком на черновике ровно с этим алгоритмом (образ
one-shot M30 с подменённой пробой), `elapsed_ms`: `/clean` 1882–1992 (5
прогонов, строки решателя нет); `/redir-clean` 2287–2316 (решателя нет);
`/redir-cf` 6578, `/redir-cf?ms=700` 7030, `?ms=900` 6893 — итоговая страница
`/cfmark`, решатель вызван; `/cfmark` 5889. С учётом навигационных
запросов (второй черновик): `/clean` 1925–1980, `/redir-clean` 2329–2354,
`/redir-cf?to=2500` (ответ конечной страницы задержан на 2,5 с) 8713 —
решатель вызван. `m30fix_stand.sh scrapling` и `redirect` — `ok`; на образе с
пробой `9978d94` — `FAIL: /redir-cf: вернулась промежуточная страница`.
Замечено: в этом стеке (patchright + Google Chrome) `page.wait_for_timeout`
во время незавершённой навигации возвращается только после её ответа; учёт
запросов делает гейт независимым от этой особенности. Вариант с ограничением по часам и «ошибка `content()` →
сразу оригинал» на `/redir-clean` вызывал решатель (6313 мс) — отвергнут.
Пороги: `/clean` ≤ 3000 (AC-105 без изменений, запас ~1 с),
`/redir-clean` ≤ 3500.

**Что сделать в раунде 2** (разрешённые файлы те же; новым коммитом поверх
`9978d94`, не `--amend`):

1. Гейт по алгоритму выше в `probe.py`; обёртка в `ScraplingAdapter.start`
   зовёт его вместо одиночной проверки.
2. Тесты в `ScraplingAdapterTests` с этими именами; фейковая страница
   получает `url`, `wait_for_timeout` (счётчик вызовов и аргументов) и
   сценарий смены `content()`/`url` по номеру ожидания; судить по вызовам
   ОРИГИНАЛА и числу ожиданий, не по времени:
   - `test_scrapling_cf_gate_single_marker_calls_solver` — по отдельности
     тело только с `__cf_chl` и тело только со ссылкой на
     `https://challenges.cloudflare.com/` (без других признаков,
     `detect_challenge(...)[0] == "none"` — проверить в тесте): оригинал
     вызван ровно 1 раз с `_attempts == 0`, ожиданий 0;
   - `test_scrapling_cf_gate_polls_until_page_settles` — (а) статичная чистая
     страница: оригинал 0 раз, ровно 4 ожидания, все по 250; (б) после 2-го
     ожидания `url` меняется и тело становится CF-заглушкой: оригинал 1 раз;
     (в) после 2-го ожидания `url` меняется на чистую страницу: оригинал 0 раз,
     ровно 6 ожиданий; (г) после 3-го ожидания в `recorded_docs` добавляется
     документ при том же `url`, тело чистое: оригинал 0 раз, ровно 7 ожиданий;
     (д) после 2-го ожидания учтён навигационный запрос без ответа, после 5-го
     приходит ответ (документ в `recorded_docs`), тело всё время чистое:
     оригинал 0 раз, ровно 9 ожиданий; (е) у пробы дедлайн с остатком 0,5 с
     (подменить `probe._DEADLINE` объектом с `end` и `remaining_s()`): ни одного
     ожидания, оригинал 0 раз. В случае (б) — ровно 2 ожидания;
   - `test_scrapling_cf_gate_content_errors_are_bounded` — `content()` бросает
     всегда: ровно 20 ожиданий, затем оригинал 1 раз; бросает на первой
     проверке и двух следующих, потом чистое тело: оригинал 0 раз, ровно
     2 + 4 = 6 ожиданий; бросает на первой проверке и 19 следующих, а после
     20-го ожидания тело чистое: ровно 20 ожиданий, оригинал 0 раз.
   Навигационные запросы в тестах — через `page_setup` фейка (события
   `request`/`requestfailed`/`response`), как это уже сделано для ответов.
   Тесты раунда 1 остаются с теми же именами и должны проходить (фейки
   дополнить `url`/`wait_for_timeout`; ожидание «`content()` бросает →
   оригинал вызван» теперь — после 20 ожиданий).

## Раунд 3 — учёт навигаций по идентичности запроса и дедлайн

Коммит исполнителя раунда 2 — `f129334` (машинная приёмка `machine_pass`).
Codex отклонил по пяти пунктам; постановщик проверил каждый на черновике
(образ one-shot M30 с пробой `f129334`, стенд-цель `m30fix_target.py` с
новыми путями `/go`, `/stream`, `/nocontent`, `/download`):

1. **Заголовки ответа считаются концом навигации, пока HTML стримится.**
   Подтверждено: `/go?u=/stream?late=2400` (вторая часть HTML с `__cf_chl`
   через 2,4 с после заголовков) — решатель не вызван, вернулась первая часть.
2. **Чтение DOM без дедлайна.** Подтверждено и уточнено: в этом стеке
   `page.content()` во время незавершённой навигации блокируется до её
   ответа (замер: 2,26 с, затем `Error: Unable to retrieve content`), а
   `page.wait_for_timeout(250)` и `context.cookies()` — нет. Выход за бюджет
   при медленной навигации есть и в 0.1.9 (`/redir-cf?to=2500`,
   `--budget-ms 1500`: `elapsed_ms` 3914, в режиме cold он уже включает запуск
   браузера) и в scrapling 0.5.2 без гейта (6239) — блокирует уже scrapling после решателя
   (`_wait_for_page_stability`, чтение ответа); гейт не должен добавлять своё.
3. **204 и скачивания пишутся как документы главного фрейма.** Подтверждено,
   но статус 204 / пустое тело выбирает сам scrapling (`final_response` из
   своего обработчика `response`); так же ведут себя 0.1.9 и 0.5.2 без гейта.
   Наш фикс — не записывать такие ответы в `recorded_docs`, чтобы не
   подменять заголовки и не сбивать состояние гейта; статус/тело scrapling —
   вне вехи (записанный риск).
4. **`response` + `requestfailed` одного запроса — два завершения.** Верно по
   коду `f129334` (счётчики); закрывается учётом по идентичности.
5. **Фейк создаёт разные объекты запроса для событий.** Верно; см. тесты.

**Решение координатора (последний раунд).** Заменяет в разделе «Раунд 2»
пункты про счётчики запросов/отказов и про дедлайн; остальное (шаг 250 мс,
4 спокойных шага, потолок 20 шагов, исходы проверки) остаётся:

- **Незавершённые навигации — множество объектов запроса.** В `_page_setup`:
  `request` с `request.is_navigation_request() and request.frame is page.main_frame`
  → добавить объект в множество; `requestfinished` (тело дочитано) и
  `requestfailed` для такого же запроса → убрать (`discard`, повтор безвреден).
  Слушатели снимаются в `finally`, как остальные.
- **Документы главного фрейма** (`recorded_docs`) не записывать для статусов
  204 и 205 и для ответов, у которых `Content-Disposition` (без учёта регистра,
  после обрезки пробелов) начинается с `attachment`.
- **Состояние** — `(page.url, len(recorded_docs))`. Шаг спокойный, если
  множество незавершённых пусто, проверка дала «нет» и состояние не
  изменилось. Пока множество не пусто, **DOM не читать** (`page.content()` не
  вызывать), шаг не спокойный.
- **Первая проверка** — только если множество пусто и (при заданном дедлайне)
  остаток ≥ 1000 мс; иначе сразу цикл (при остатке < 1000 мс — пропуск).
- **Дедлайн** (если у пробы задан `_DEADLINE`; `remaining_s()` бросил
  `TimeoutError` = остаток 0): перед каждым ожиданием — если остаток ≤ 1000 мс,
  пропуск; ожидание = `min(250, остаток − 1000)` мс; перед каждым чтением DOM —
  если остаток < 1000 мс, пропуск. Без дедлайна — ровно 250 мс.
- **Потолок 20 шагов** → оригинал, только если ПОСЛЕДНЕЕ состоявшееся чтение
  DOM бросило; иначе пропуск.

Проверено постановщиком на черновике ровно с этим алгоритмом (`elapsed_ms`):
`/clean` 1875–1961 (без решателя); `/redir-clean` 2490; `/redir-cf` 6407,
`?ms=700` 6633, `?to=2500` 8612 — решатель вызван; `/cfmark` 5879;
`/go?u=/stream?late=2400` — решатель вызван (на `f129334` — нет);
`/redir-cf?to=2500` с `--budget-ms 1500` — `elapsed_ms` 841, `err` пуст (на
`f129334` 826: этот замер — страховка от регресса, а не различитель; порог
стенда 1700). Преждевременную передачу решателю при незавершённой навигации
ловит `/redir-clean` (решатель там вызываться не должен).
`m30fix_stand.sh redirect` — `ok` (на `f129334` —
`FAIL: /stream: решатель scrapling не вызван`), `scrapling` — `ok`.
**Остаточный риск** (записан): навигация, начавшаяся в миллисекунды между
проверкой множества и `page.content()`, блокирует чтение до ответа сервера;
статус/тело при переходе на 204/скачивание выбирает scrapling.

**Что сделать в раунде 3** (разрешённые файлы те же; новым коммитом поверх
`f129334`, не `--amend`):

1. Гейт и `_page_setup` — по решению выше.
2. Фейк в тестах: ОДИН объект запроса проходит `request` → `response` →
   `requestfinished` или `requestfailed`; события фейк шлёт внутри своего
   `wait_for_timeout` по номеру ожидания.
3. Тесты раунда 2 остаются с теми же именами и числами, кроме случая (д)
   и собственных подслучаев исполнителя, которые пересчитать по новому
   алгоритму (например, запрос после 2-го ожидания завершён `requestfailed`
   без ответа после 5-го: URL и документы не менялись, ровно 8 ожиданий).
   Случай (д):
   теперь запрос учтён после 2-го ожидания, `response` и `requestfinished` —
   после 5-го; итог тот же (оригинал 0 раз, ровно 9 ожиданий) плюс
   `content()` вызван ровно 7 раз (первая проверка, после 1-го ожидания и
   после 5–9-го). Тест (е) раунда 2 — как был.
4. Новые тесты в `ScraplingAdapterTests` с этими именами:
   - `test_scrapling_cf_gate_counts_navigation_by_request_identity` — запрос A
     проходит `request` → `response` → `requestfailed` (как скачивание) после
     1-го ожидания; затем после 2-го ожидания запрос B только `request`, без
     завершения до конца: оригинал 0 раз, ровно 20 ожиданий, `content()` после
     2-го ожидания не вызывается ни разу (всего 2 вызова: первая проверка и
     после 1-го ожидания);
   - `test_scrapling_cf_gate_waits_for_streamed_body` — после 1-го ожидания
     `request` и `response` документа, тело чистое; после 3-го —
     `requestfinished`, тело теперь с одиночным `__cf_chl`: оригинал 1 раз,
     ровно 3 ожидания, `content()` вызван ровно 2 раза (первая проверка и
     после 3-го ожидания);
   - `test_scrapling_skips_204_205_and_attachment_documents` — через
     `navigate` и `page_setup` фейка: ответы документа главного фрейма 200
     (`x-final: 1`), затем 204, 205 и 200 с `Content-Disposition: Attachment;
     filename=x` (каждый случай отдельно); фейковый ответ scrapling — 200 со
     своими заголовками: в результате заголовки последнего настоящего
     документа (`x-final`), а не scrapling;
   - `test_scrapling_cf_gate_respects_deadline` — тест зовёт обёртку
     напрямую (`adapter.session._cloudflare_solver(page)` после `start()`, без
     `navigate`), `probe._DEADLINE` подменён только на время этого вызова;
     (`end` задан, `remaining_s()` по сценарию; остаток проверяется ровно в
     трёх местах по порядку — перед первой проверкой, перед каждым ожиданием,
     перед каждым чтением после ожидания): ответы 1,2; 1,2; 0,9 → первая
     проверка есть, одно ожидание с аргументом 200, чтения после него нет,
     пропуск, оригинал 0 раз, `content()` ровно 1 раз;
     `remaining_s()` бросает `TimeoutError` с самого начала → ни ожиданий, ни
     чтений, оригинал 0 раз.

## Раунд 4 — только тесты: мутанты гейта

Коммит исполнителя раунда 3 — `b55c82a`, принят по коду (машинная 12/12;
находки Codex про клиентский переход на скачивание — записанные риски).
Независимый мутационный прогон: убито 30 из 35, выжили 5 — дыры в ТЕСТАХ.
**`bench/providers/docker/probe.py` не менять** (AC-113 сверяет его blob
`b1cbf9e01a96f966175b139e0dac1c051e91dd5d`); разрешён только
`tests/test_probe.py`, класс `ScraplingAdapterTests`; новым коммитом.

Пять новых тестов (черновик постановщика, проверенный на `b55c82a` и на
всех мутантах, — `docs/specs/checks/m30fix_r4_tests.txt`, можно перенести
дословно; фейки — существующие `_CfGatePage` и `_start_cf_gate_adapter`):

| Тест | Сценарий и ожидания (на `b55c82a`) | Мутант, который он убивает |
|---|---|---|
| `test_scrapling_cf_gate_navigation_started_during_read_is_not_quiet` | второе чтение `content()` само запускает навигацию главного фрейма (событие `request`), `requestfinished` — после 2-го ожидания: оригинал 0 раз, ровно 5 ожиданий по 250, `content()` 6 раз | M1: спокойный шаг без `not navigation.pending_requests` (4 ожидания) |
| `test_scrapling_cf_gate_deadline_boundaries` | прямой вызов обёртки, `remaining_s` списком (дополнен повторами, чтобы мутант ловился проверкой, а не исчерпанием Mock): вход 0,9 и вход `TimeoutError` → ожиданий нет, `content()` 0, `remaining_s` 1 раз; 1,2 затем 0,9 и 1,2 затем ровно 1,0 → ожиданий нет, `content()` 1, `remaining_s` 2 раза | M2: в цикле `<= 1000` → `< 0`; M2b: `<= 1000` → `< 1000`; M6: нет проверки на входе |
| `test_scrapling_cf_gate_first_read_waits_for_pending_navigation` | фейковый `fetch` запускает навигацию без завершения до вызова решателя, тело с `__cf_chl`, `requestfinished` после 2-го ожидания: оригинал `[(page, 0)]`, ожидания `[250, 250]`, `content()` 1 раз | M3: первое чтение без проверки незавершённых запросов |
| `test_scrapling_cf_gate_forgets_navigation_after_fetch` | `navigate` оставляет висящий запрос (после 1-го ожидания), затем прямой вызов обёртки на странице с `__cf_chl`: оригинал ровно `[(marked, 0)]`, у неё ожиданий нет | M4: в `finally` нет `self._navigation = None` |
| `test_scrapling_cf_gate_ignores_child_frame_requests` | после 1-го ожидания `request` дочернего фрейма без завершения: оригинал 0 раз, ровно 4 ожидания по 250, `content()` 5 раз | M5: в `_on_request` нет `request.frame is page.main_frame` |

Точные замены мутантов — в `docs/specs/checks/m30fix_mutants.py`
(владеет постановщик): копирует `bench/` и `tests/` во временный каталог,
без мутанта пять тестов проходят, на каждом мутанте свой тест падает
провалом проверки (`FAILED (failures=N)` без `errors=`). Черновик
постановщика: `ok`.

## Критерии приёмки

Порядок прогона — по номерам: AC-105, AC-107 и AC-111 гоняют образ one-shot
из AC-103, AC-106 — образ playwright из AC-104.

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
  `bash -c 'printf "%s\n" "a92dd6e7ffa446540acc4d26ed073853d64fcede4b855ccd2f2fcc2016e23533  docs/specs/checks/m24_cf_detector.py" "087f0534692c114e7358c72ddaa974639d5c8398c250ef13592e1f2cafe76b2d  docs/specs/checks/m25_turnstile_click.py" "934e6b16c590b021fa0fb51c5d07edaadc108e503d81dd9f86a1507ade9a287f  docs/specs/checks/m26_proxy_ladder.py" "7b150645988eac20ea43e78909fc2cab6e7a53c18d91e2f0b807e5a1367fd00e  docs/specs/checks/m26_stand.sh" "79cfb736d9eb73c0a107670c29b1e8e0de9b1ed983d525c47743970fec7f6074  docs/specs/checks/m26_target.py" "86449844e45d1b2ea7e3bdadd6caeca0c2a349a2719f04a052d82238e55f6fcc  docs/specs/checks/m27_proxy_relay.py" "5220a6f903e48f7200bd409d934363cbc18797199e56cb89e70529ddedc168ae  docs/specs/checks/m27_stand.sh" "c657ac0d254fa65fcbeb837b039964f00ec5be45bd59c9a3741c667a462877a0  docs/specs/checks/m27_target.py" "d460c4f50d7022dcbeb152db48c3f8750f78871fed9a0010a97f62dc50a2f4b7  docs/specs/checks/m29_stand.sh" "4b339d3f0c37b2c950abb1e20b68784612addcf35dbeadccc1f3f9ab22f01cc6  docs/specs/checks/m30_flags.py" "21c1df245cea8f4cb14e987d717f63f556dfd6d1b86c245e04e119a6eedf8d5b  docs/specs/checks/m30_image_lock.py" "a705cd28d544b0681420cdc73b31781debf6aef3870736c4d19a9703db2df1e4  docs/specs/checks/m30_images.sh" "5e9ac757cded61eaac6fa08f63d68bb4844bbef7033df50bcd1e23fc52563a54  docs/specs/checks/m30_pins.py" "754bb7c6ca9b7c611188a5404d0fa6b9319be013da81ac2e452fdef18ae5a990  docs/specs/checks/m31_stand.py" "86d4df1c06840b90b80fdfc123bc6955d752f4905cc5fcf33763d91f9104ed41  docs/specs/checks/m31_stand.sh" "8943be04c6c216de4ff3e1672bbd1426ce2b3e2fc3b16c6806c1f1c13fcb6eba  docs/specs/checks/m30fix_browsers.py" "b49c1951022db9710336ec3d2b0e8a7b1aff58788a6640aece21af372e0696c0  docs/specs/checks/m30fix_images.sh" "8965da772b045384d59ea600df5e8782650d6ea226dd9f1a66fe6f32379701a9  docs/specs/checks/m30fix_mutants.py" "a9ff8bca46c3dd59a88e489ac4aec483da53306804e6acef2a64310cba111557  docs/specs/checks/m30fix_pins.py" "635d5b9add7ad927aed59bce81daf9b4d9a0874a516039e7d2f19494e49a812d  docs/specs/checks/m30fix_r4_tests.txt" "4c0677c638484a010577b3ea35ef8a04387a8f0bedad0e185c013c28efae0544  docs/specs/checks/m30fix_stand.sh" "5464afb6ee8451ef7b0bf672da5f2428f837239cf2d48dd3ad9460387677047a  docs/specs/checks/m30fix_target.py" | sha256sum -c --quiet && for c in m24_cf_detector m25_turnstile_click m27_proxy_relay; do test "$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 timeout 300 python3 docs/specs/checks/$c.py)" = ok || exit 1; done'`
- **AC-109.** Вне разрешённых путей дерево равно main, результаты M30 вне четырёх файлов фикса не изменены, файлы фикса изменены, дерево чистое:
  `bash -c 'M=8b25b223f0f21d1165c87446b60518e74c0424d7; git cat-file -e "$M^{commit}" && git merge-base --is-ancestor 0ed4376d58559256576aec453876971dd235f37f HEAD && git diff --quiet origin/main HEAD -- docs/specs && git diff --quiet "$M" HEAD -- deploy/Dockerfile.oneshot deploy/Dockerfile deploy/oneshot-constraints.txt "bench/providers/docker/Dockerfile.*" ":(exclude)bench/providers/docker/Dockerfile.playwright" bench/providers/docker/constraints ":(exclude)bench/providers/docker/constraints/playwright.txt" tests/test_service.py && for f in bench/providers/docker/probe.py bench/providers/docker/Dockerfile.playwright bench/providers/docker/constraints/playwright.txt tests/test_probe.py; do test -n "$(git diff --name-only "$M" HEAD -- "$f")" || exit 1; done && b=$(git merge-base HEAD origin/main) && git diff --quiet "$b" HEAD -- . ":(exclude)deploy/Dockerfile.oneshot" ":(exclude)deploy/Dockerfile" ":(exclude)deploy/oneshot-constraints.txt" ":(exclude)bench/providers/docker/Dockerfile.*" ":(exclude)bench/providers/docker/constraints" ":(exclude)bench/providers/docker/probe.py" ":(exclude)tests/test_probe.py" ":(exclude)tests/test_service.py" && test "$(git ls-tree --name-only HEAD bench/providers/docker/constraints/ | tr "\n" " ")" = "bench/providers/docker/constraints/curl_cffi.txt bench/providers/docker/constraints/patchright.txt bench/providers/docker/constraints/playwright.txt bench/providers/docker/constraints/scrapling.txt " && test -z "$(git status --porcelain -- . ":(exclude)report.json" ":(exclude)report-blocked.md")"'`
- **AC-110.** Тесты раунда 2: одиночный маркер, опрос до успокоения страницы, ограничение ошибок content:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -v tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_single_marker_calls_solver tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_polls_until_page_settles tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_content_errors_are_bounded'`
- **AC-111.** Живой стенд редиректа: клиентский редирект на CF-разметку и стриминг с поздним маркером доходят до решателя, редирект на чистую страницу — без решателя за 3,5 с, бюджет 1,5 с соблюдён:
  `bash -c 'o=$(bash docs/specs/checks/m30fix_stand.sh redirect); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`
- **AC-112.** Тесты раунда 3: учёт навигаций по идентичности запроса, стриминг тела, 204/205/скачивание, дедлайн:
  `bash -c 'docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 -m unittest -v tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_counts_navigation_by_request_identity tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_waits_for_streamed_body tests.test_probe.ScraplingAdapterTests.test_scrapling_skips_204_205_and_attachment_documents tests.test_probe.ScraplingAdapterTests.test_scrapling_cf_gate_respects_deadline'`
- **AC-113.** Пять тестов раунда 4 проходят, каждый убивает свой мутант, проба не изменена:
  `bash -c 'test "$(git rev-parse HEAD:bench/providers/docker/probe.py)" = b1cbf9e01a96f966175b139e0dac1c051e91dd5d && o=$(docker run --rm --network none --user 1002:1002 -v "$PWD":/work:ro -w /work -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONHASHSEED=0 python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56 python3 docs/specs/checks/m30fix_mutants.py); r=$?; printf "%s\n" "$o"; test $r = 0 && test "$o" = ok'`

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

**Раунд 2.** До правки на текущем коммите исполнителя: AC-111 на образе с
текущей пробой (пересобрать AC-103) печатает `FAIL` по одному из сценариев
`/redir-cf…` (промежуточная страница или решатель не вызван); AC-110 падает
(тестов нет). Иное — blocker с выводом. Затем гейт
и тесты, AC-110, AC-101; AC-103 (пересборка с новой пробой); затем все
критерии AC-101…AC-111 по номерам.

**Раунд 3.** Постановщик перенёс спеку и стенды тем же способом (`git fetch
origin`, `git rebase origin/main`; коммиты исполнителя сохранены с тем же
содержимым, `f129334` в ветке теперь под новым хэшем). До правки на текущем
коммите исполнителя: AC-111 (после пересборки AC-103)
печатает `FAIL: /stream: решатель scrapling не вызван …`; AC-112 падает
(тестов нет). Иное — blocker с выводом. Затем гейт, `_page_setup` и тесты,
AC-112, AC-110, AC-101; AC-103; затем все AC-101…AC-112 по номерам.

**Раунд 4.** Спека перенесена тем же способом (`git fetch origin`,
`git rebase origin/main`; коммиты исполнителя сохранены, `b55c82a` теперь под
новым хэшем). До правки: AC-113 печатает `FAIL: без мутанта тесты раунда 4 не
прошли …` (тестов нет). Затем тесты, AC-113, AC-101; затем все
AC-101…AC-113 по номерам (стенды и образы — как в раунде 3; `probe.py` тот же).

## Авторевью

Перекрёстное ревью проводит постановщик при приёмке. Исполнитель обёртку ревью
не запускает и квитанций не пишет; его часть — зелёные критерии и честный
`report.json`.

## Контракт отчёта

`report.json` в корне клона, untracked, перезаписать целиком: ровно 13
записей AC-101…AC-113 (после раунда 4 — все заново прогнанные на финальном
коммите), `command` посимвольно из этой спеки:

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
присвоение атрибута экземпляру не перекрывает метод; AC-105 или AC-111 не
укладываются в пороги без правки стенда или порогов; алгоритм раунда 2 не
выполним буквально (например, у страницы scrapling нет `wait_for_timeout`); playwright 1.65.2 не собирается или
Chrome в нём ниже 156.0.8078.47; для зелёного сьюта или стенда нужна правка
файла вне разрешённых; сборка падает из-за сети/реестра (`blocked`, не обход).
Спеку, стенды, чекеры, критерии и BASE не менять, rc не выдумывать, наружу
ничего не публиковать.

## Стыки с соседними вехами

После приёмки — шаги постановщика из M30 (CHANGELOG, серия живых целей, выпуск
0.1.10 только с подтверждения владельца, пины в скиле `abg-fetch` и check-sites CI).
M31 (`docs/specs/m31-client-hints.md`) получает ту же лестницу с обёрткой.
