# AI Browser Gateway

Единый шлюз доступа к веб-страницам для агентов и автоматизации: один API, за
которым спрятаны все способы достать страницу — от обычного HTTP-запроса до
браузера с антидетектом, — и который выбирает **самый дешёвый достаточный**.

Проект заводится вместо того, чтобы в пятый раз повторять один и тот же бой с
Cloudflare в очередном проекте: сейчас скрапинг размазан по `cf-fetch`,
`gpt-web-gateway`, мониторингу и SEO-парсерам, и каждый решает его заново.

## Статус: фаза 1 измерена

Стек выбран **по числам, а не по описаниям**. Главный вывод замера 06.09.2026:

> **Браузер окупается рендерингом, а не обходом блокировок.**

Ни один из пяти движков (playwright, patchright с настоящим Chrome, camoufox,
pydoll, playwright+stealth) не добавил **ни одной** цели к обычному `curl` с
браузерными заголовками. Зато на стенде способностей браузер берёт 7 сценариев из
12 против 5 — и вся разница там, где нужен JS. Признак для запуска браузера,
следовательно, не отказ, а `content_missing`: ответ пришёл, а содержимого в нём
нет.

Лестница по итогам замера:

```
обходной вход (RSS, sitemap, JSON, архив) → HTTP с браузерными заголовками →
patchright → смена egress → человек
```

14.09.2026 замер M8: `scrapling` с `solve_cloudflare` взял `cf-bizprofile`,
которую patchright на том же прогоне не взял (incremental 1). В лестницу ядра
ещё не встроен — это следующий шаг, если владелец подтвердит. Числа:
`docs/research/05-scrapling.md`.

| Документ | Что в нём |
|---|---|
| `docs/research/05-scrapling.md` | M8: scrapling vs patchright vs curl, в том числе живой Instagram |
| `docs/research/04-phase1-verdict.md` | вердикт: кто остаётся, кто исключён и на каком основании |
| `docs/research/03-stand-b-results.md` | измеренные таблицы: проходимость и способности |
| `docs/research/01-candidates.md` | 25 кандидатов, сверенных с реестрами |
| `docs/research/02-egress-and-managed-browser.md` | свой egress и managed-браузер Cloudflare |
| `docs/BENCHMARK_PLAN.md` | как меряем: два стенда, 12 сценариев, признак успеха |
| `TASKS.md` | статус работ |

## Ядро шлюза

Пакет `gateway/` исполняет лестницу для одного URL: `curl`, затем по решению
`bench.escalate.next_step` — `patchright` для рендеринга или `curl` через другой
egress. После повторной блокировки на новом egress требуется человек.
При `max_age_hours > 0` перед HTTP пробуются `rss` и `wayback`; успех входа
требует найденного sentinel и известного возраста не больше заданного допуска.
При нулевом допуске входов в плане нет.

```python
from gateway.engine import run
from gateway.fetch import BenchFetcher
from gateway.models import GatewayRequest

request = GatewayRequest(url="https://example.invalid/page", sentinel="PAGE_OK")
fetcher = BenchFetcher(request.url, request.sentinel)
outcome = run(request, fetcher)
print(outcome.ok, outcome.provider, outcome.step)
```

`BenchFetcher` запускает провайдер в Docker (`--user 1002:1002`, образы из
реестра). Нужен работающий Docker; провайдерам не монтируется Docker socket.
Ядро требует sentinel. Python-вход M10:

```python
from gateway.fetch import ProductFetcher
from gateway.product import ProductRequest, run_product

request = ProductRequest("https://example.org")
outcome = run_product(request, ProductFetcher(request.url))
```

URL-only не подтверждает смысл. `expected_text` клиента — точная подстрока
HTML/text; HTTP-ошибки и interactive challenge она не отменяет.
Trace с challenge — `outcome.attempts`; отказ: пустые html/text,
причина `error_type`, решение `step`.
Docker UID/GID `1002:1002`; live: `python3 tests/live_m10_product.py`.
[Контракт M10](specs/m10-product-contract.md).
HTTP API/CLI — M11, сервис — M12.

Имена `profiles` и `entrances` у `BenchFetcher` обязаны совпадать с именами в
`GatewayRequest` (`egress_profiles` и входы плана). Несовпадение сейчас даёт
`not_measured` на транспорте, а ядро M7 на этом reason не продолжает лестницу —
это ограничение согласованного контракта, а не безопасный продуктовый запрос.

Контракт транспорта: `fetcher(step, budget_ms) -> ProviderReply`. Ядро передаёт
остаток общего бюджета перед каждой попыткой, записывает её результат и решение
в `outcome.attempts`. На отказе содержимое пустое, `provider` и `age_hours` равны
`None`, а `error_type` и `step` объясняют остановку. Исключения адаптера выходят
вызывающему; штатные отказы адаптер возвращает как `FetchResult`.

## Харнесс

```bash
python3 -m bench.server            # поднять стенд A (12 детерминированных сценариев)
python3 -m unittest discover -s tests -t .
python3 tests/mutation_gate.py     # 17 мутаций, каждая обязана быть убита
python3 tests/mutation_gate_gateway.py  # 5 мутаций ядра M7
```

Ни одной сторонней зависимости: только стандартная библиотека Python.

## Правила проекта

- **Сначала измерить, потом выбрать.** Провайдер попадает в стек не потому, что
  хорошо выглядит, а потому что закрывает страницы, которые не закрывают более
  дешёвые.
- **HTTP 200 успехом не считается.** Заглушка Cloudflare тоже приходит с 200 и
  бывает длиннее настоящей страницы. Успех — найденный sentinel на ответе,
  который не является отказом.
- **Строка ожидания не должна встречаться на странице отказа.** Оплачено:
  `expect = "bizprofile"` совпадал с заглушкой, которая называет заблокированный
  хост, и провал засчитывался успехом.
- **Замер без egress ничего не доказывает.** Один и тот же образ с одним
  отпечатком получает 200 с одного адреса и 403 с другого.

## M11 HTTP / CLI

Local interfaces; deployed service/pool/monitoring belong to M12.
From the clone root, with an existing test `ABG_TOKEN`:

```bash
docker run --rm --user 1002:1002 \
  --group-add "$(stat -c %g /var/run/docker.sock)" \
  -p 127.0.0.1:8765:8765 -v "$PWD:$PWD:ro" -w "$PWD" \
  -v /usr/bin/docker:/usr/bin/docker:ro \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e ABG_TOKEN \
  python@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 \
  python3 -m gateway.httpapi
scripts/abg-fetch https://example.org markdown
```

`abg-fetch URL [text|html|markdown|links|meta]` defaults to text. Docker client:
UID1002, host network, RO file, symlinks supported; image override `ABG_CLIENT_IMAGE`.
`ABG_TOKEN` precedes `ABG_TOKEN_FILE`. CLI mounts the file (default host
`$HOME/.config/abg/client-token`); server needs a RO mount readable by UID1002.
Missing/invalid token fails closed. No token values in argv/repo.

Env defaults (all names prefixed `ABG_`): server `BIND=0.0.0.0`, `PORT=8765`,
`BROWSER_LIMIT=1`; client `URL=http://127.0.0.1:8765/v1/fetch`, `BUDGET_MS=30000`
(cap 180000), `MAX_AGE_HOURS=0`, `ALLOW_BROWSER=1` (only 0/1), `EXPECTED_TEXT` unset/null.

`GET /health` needs no auth. `POST /v1/fetch` requires Bearer, Content-Length,
application/json: `url`, optional `format`, `budget_ms`, `max_age_hours`,
`allow_browser`, `expected_text`. Invalid input: 400; product outcomes: 200,
even `ok:false` (empty content). CLI prints selected strings or JSON links/meta.
HTTP/network/schema/okfalse: nonzero rc, empty stdout, static JSON stderr; no redirects.
Trace `attempts`: provider/profile names, status/challenge, timing, decisions;
no proxy credentials/intermediate pages. Total budget includes shared browser-slot
waiting; HTTP/RSS/Wayback/health bypass slots. M10 owns policy.
Live JS/Docker assertions: `python3 tests/live_m11_api.py`.

## MCP server

`scripts/abg-mcp` (Python 3.12+, stdlib only) exposes one MCP tool, `fetch_page`,
over stdio. It calls the existing gateway API and its full provider ladder.
Add a stdio server to your MCP client's configuration, using absolute paths:

```json
{
  "mcpServers": {
    "ai-browser-gateway": {
      "command": "/path/to/ai-browser-gateway/scripts/abg-mcp",
      "env": {
        "ABG_URL": "http://127.0.0.1:8765/v1/fetch",
        "ABG_TOKEN_FILE": "/home/you/.config/abg/client-token"
      }
    }
  }
}
```

From the checkout, `python3 -m gateway.mcp_stdio` is equivalent. The API must
already be running; the adapter opens no listening socket. `ABG_TOKEN` takes
precedence over `ABG_TOKEN_FILE`, whose default is `~/.config/abg/client-token`.
The API URL above is the default. HTTP uses no system proxy or redirects.

`fetch_page` requires `url`; optional arguments are `format`
(`text|html|markdown|links|meta`, default `text`), `expected_text` (default null),
`budget_ms` (1–180000, default 30000), `allow_browser` (default true), and
`max_age_hours` (default 0). Fetch options come from tool arguments.
Results include page content plus provider/attempt metadata; gateway and
transport failures are tool errors. Credentials are redacted from results.
Tool calls run concurrently (up to 8), while ping is answered immediately.
Invalid tool arguments are reported as tool errors with `isError: true`.
Page text (or error text) appears in both the text content block and
`structuredContent.content`, alongside the available provider/attempt metadata.
The server negotiates MCP `2025-11-25` or `2025-06-18`, falling back to
`2025-11-25` for an unsupported version. Stdout carries only JSON-RPC lines.

## M12a local service

Local Docker API + profile pool + health sidecar. Production/15-proxy is M12b.

```bash
docker build -t abg-runtime:m12a -f deploy/Dockerfile .
scripts/abg-release prepare --repo . --sha <40-char-sha> --root "$HOME/services/ai-browser-gateway"
# 0600 token, proxies.toml, ping file; values never in argv/env
export ABG_RELEASE="$HOME/services/ai-browser-gateway/releases/<40-char-sha>"
export ABG_TOKEN_FILE=... ABG_PROFILES_FILE=... ABG_PING_FILE=...
export ABG_INSTANCE=local-m12a ABG_RUNTIME_IMAGE=abg-runtime:m12a
export ABG_DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
docker compose -f deploy/compose.yaml -p ai-browser-gateway up -d
scripts/abg-fetch https://example.org text
docker compose -f deploy/compose.yaml -p ai-browser-gateway down
# rollback: ABG_RELEASE=.../releases/<older-sha> and up again
```

`GET /health` unauthenticated; `POST /v1/fetch` is M11 Bearer JSON.
Host publish `127.0.0.1:8765`. Live: `python3 tests/live_m12_service.py`.

SIGTERM closes provider admission immediately, drains already admitted Docker
calls, then performs the final owner/instance/role-scoped cleanup. Compose allows
260 seconds before SIGKILL to cover the existing 180-second request budget,
Docker launcher's 30-second timeout cleanup and final bounded sweeps. Normal
shutdown removes running providers while draining and finishes sooner.

## M12b deployed service

Since 2026-12-05 stand-host runs release `11c8f42d20742fac0bed63e50a3c74a7087e7a4c`
(same image `abg-runtime:75737eab452d`; adds the Docker socket self-heal
healthcheck, CHANGELOG 2026-12-05; configuration before it is kept as
`compose.env.pre-sockheal`). Before that, since 2026-12-02, it ran release
`75737eab452dd0dd9880db5a547d851d4d238154` (image `abg-runtime:75737eab452d`, CHANGELOG 0.1.10: M30 dependency refresh,
M31 client hints, M32 AWS WAF and DataDome detection; configuration before it
is kept as `compose.env.pre-0.1.10`, and the provider images it replaced are
tagged `*-pre-0.1.10`). The rollback is release
`cc1adbc8bc9c8623b68a6c47df656de388360096`
(image `abg-runtime:cc1adbc8bc9c`, M29 proxy password out of the browser
environment, deployed 2026-11-26; configuration before it is kept as
`compose.env.pre-0.1.9`, and the provider images it replaced are tagged
`*-pre-0.1.9`). Before that it ran release
`0c3df98ec9339001ce6ef41e036646b37e919cf2`
(image `abg-runtime:0c3df98ec933`, M27 proxy relay and M28 provider image
health, deployed 2026-11-24; configuration before it is kept as
`compose.env.pre-0.1.8`, and the provider images it replaced are tagged
`*-pre-0.1.8`). Before that it ran release
`0b8951244e6ce7fd780697a68b7f1b48543ee596`
(image `abg-runtime:0b8951244e6c`, CHANGELOG 0.1.7, deployed earlier the same
day; configuration before it is kept as `compose.env.pre-cfclick`). Before that it ran release
`407c1ba5b2657d01259c57a2bd7d2439e79907a4`
(image `abg-runtime:407c1ba5b265`, deployed 2026-10-09) under
`/home/user/services/ai-browser-gateway`, with the API published at
`127.0.0.1:8765`. It adds the per-host session cache (CHANGELOG
2026-10-09, 0.1.5; sessions live in the API process memory and vanish on
restart) to release `ee898f0d531c` (the rollback; its configuration is
kept as `compose.env.pre-sessions`), which added PerimeterX 429 and Akamai `ip_blocked`
detection (CHANGELOG 2026-10-09, 0.1.4) to release `6031421c3b0a` (its
configuration is kept as `compose.env.pre-vendor`), which
added the Qrator JS-challenge handling (CHANGELOG 2026-10-09) to release `2fa1b21e9e38` (2026-09-24; its
configuration is kept as `compose.env.pre-qrator`), which in turn differs
from the M16c release `db4fc359171c` only by the detector fix for Cloudflare
tokens inside encoded third-party URLs; the measurements below were taken on
M16c. Measured outcomes and image identity:
[M16c deployment results](research/04-phase1-verdict.md#после-выкладки-m16c).
Deployment and target checks passed. The executor's AC-954 run hit
`worker_internal_error`, a catch-all the harness reports for any worker failure
— including a gateway HTTP 500 — so that one request stays unexplained. The
coordinator reran the same egress-rotation check on this release and it passed;
the release was accepted with AC-954 open.
The [M12b report](research/07-deployed-service.md) retains the original
profile-pool and target measurements.

Start or stop the service using its explicit configuration:

```bash
service_root=/home/user/services/ai-browser-gateway
release_sha=75737eab452dd0dd9880db5a547d851d4d238154
env -u ABG_RELEASE -u ABG_RUNTIME_IMAGE docker compose --env-file "$service_root/compose.env" \
  -f "$service_root/releases/$release_sha/deploy/compose.yaml" \
  -p ai-browser-gateway up -d
env -u ABG_RELEASE -u ABG_RUNTIME_IMAGE docker compose --env-file "$service_root/compose.env" \
  -f "$service_root/releases/$release_sha/deploy/compose.yaml" \
  -p ai-browser-gateway stop
```

`compose.env` contains paths and non-secret settings. Private files are
`secrets/token`, `secrets/proxies.toml`, and the coordinator-managed
`secrets/hc-ping` (files `0600`, directory `0700`). Preserve these files across
releases. The monitor mounts only its ping file and release; API credentials
and Docker socket are absent. Production leaves `ABG_PROVIDER_NETWORK` unset.

The client reads `~/.config/abg/client-token`, a symlink to `secrets/token`:

```bash
scripts/abg-fetch https://example.com/ text
```

The retained rollback release is `db4fc359171c304470d7edae3d60cb13394e7881`
(M16c), with image `abg-runtime:db4fc359171c`; the configuration before the
2026-09-24 deployment is saved as `compose.env.pre-cftoken`. The older
rollback release `ae72bfe1bae927a0297edfa273632df14ac89689` (image
`abg-runtime:ae72bfe1bae9`) is kept as well. M16c preserves the earlier releases,
their manifests and images, and `compose.env.pre-m13c` /
`compose.env.pre-m14b` / `compose.env.pre-m15b` / `compose.env.pre-m16b`.
The configuration before M16c is saved as `compose.env.pre-m16c`.
Saved configurations are mode `0600` and never overwritten. Restore one byte
for byte to roll back, here to M16c:

```bash
cp "$service_root/compose.env.pre-cftoken" "$service_root/compose.env"
rollback_sha=db4fc359171c304470d7edae3d60cb13394e7881
env -u ABG_RELEASE -u ABG_RUNTIME_IMAGE docker compose --env-file "$service_root/compose.env" \
  -f "$service_root/releases/$rollback_sha/deploy/compose.yaml" \
  -p ai-browser-gateway up -d
```

Clearing these two variables prevents earlier shell exports from overriding
`compose.env`. Keep the secret paths, project name and instance unchanged.
Prepare a release with host Python and Git, then build its runtime image:

```bash
python3 scripts/abg-release prepare --repo "$PWD" --sha "$release_sha" --root "$service_root"
docker build -t "abg-runtime:${release_sha:0:12}" \
  -f "$service_root/releases/$release_sha/deploy/Dockerfile" "$service_root/releases/$release_sha"
```

The API launches every ladder step as a separate provider container, so the
host also needs the provider images named in `bench/providers/registry.py`.
The production ladder uses `abg-rss:m4`, `abg-wayback:m4`, `abg-curl_cffi:m2`,
`abg-patchright:m2` and `abg-scrapling:m8`. Build them from the release being
deployed (its Dockerfiles pin the provider packages; see
[container preparation](m2-runner-usage.md#container-preparation-operator-not-executed-by-acceptance)):

```bash
docker_dir="$service_root/releases/$release_sha/bench/providers/docker"
for image in rss:m4 wayback:m4 curl_cffi:m2 patchright:m2 scrapling:m8; do
  docker build -f "$docker_dir/Dockerfile.${image%%:*}" -t "abg-$image" "$docker_dir"
done
```

These images are used only by short-lived containers, so
`docker image prune -a` treats them as unused and deletes them. Without them
every request fails with `environment_error` within a second. Since M28
`/health` answers `503` with the missing tags (the container turns unhealthy)
and `--check-deploy` fails with `provider_images_missing`; the image list is
cached for 15 seconds.

Run these checks sequentially from the clone, with no other API clients.
The service root and the expected `ABG_INSTANCE` are arguments; the defaults
are `$HOME/services/ai-browser-gateway` and `stand-host`:

```bash
evidence=/home/user/.cache/abg-deploy-checks/$(date -u +%Y%m%d)
host=(--release "$release_sha" --service-root "$service_root" --instance stand-host --evidence "$evidence")
python3 tests/deployed_m12b.py --check-deploy "${host[@]}"
python3 tests/deployed_m12b.py --check-profiles "${host[@]}"
python3 tests/deployed_m12b.py --check-api-egress "${host[@]}"
python3 tests/deployed_m12b.py --check-bizprofile "${host[@]}"
python3 tests/deployed_m12b.py --run-targets "${host[@]}"
```

The 2026-10-09 deployment passed `--check-deploy` and `--check-bizprofile`.

The healthcheck and `--check-deploy` only check that provider images exist;
they do not start provider containers. Finish every deployment with live
API calls through the ladder, for example a plain page and one behind a
Cloudflare challenge; each must exit `0` and print the page title
(a failed fetch exits `1`):

```bash
scripts/abg-fetch https://example.com/ meta
scripts/abg-fetch https://www.scrapingcourse.com/cloudflare-challenge meta
```

The 2026-11-24 deployment (release `0b8951244e6c`) passed `--check-deploy`.
`--check-bizprofile` reported `bizprofile_not_passed`: both pages opened with
their markers, but on the first step (`curl_cffi` 0.17.0), while the check
then required Scrapling. Since M28 it accepts any provider.

The later 2026-11-24 deployment (release `0c3df98ec933`, provider images
rebuilt from it because `probe.py` is baked into them) passed `--check-deploy`,
`--check-bizprofile` (both pages on `curl_cffi`), `--check-api-egress` and
`--run-targets`. `--check-profiles` failed twice with `no_auth_407_missing`:
the unauthenticated probe goes to `ms1`, and that proxy timed out along with
`ms8` and `ms11`; 12 profiles answered, so this is a proxy outage, not the
release. Live calls: steamdb, scrapingcourse and gitlab sign-in opened through
patchright in 8.5–9.6 s after a `curl_cffi` 403, lowendtalk on `curl_cffi` in
0.9 s. Untagging `abg-wayback:m4` turned `/health` into `503` with
`missing: ["abg-wayback:m4"]` within 8 s; restoring the tag returned `200`.

The 2026-11-26 deployment (release `cc1adbc8bc9c`, provider images rebuilt
from it; `abg-patchright:m2` carries the M29 `probe.py`) passed `/health`
(`200`), `--check-deploy` and `--check-bizprofile` (both pages on
`curl_cffi`). `--check-profiles` failed with `no_auth_407_missing` again:
`ms1`, `ms8` and `ms11` timed out and `ms12` refused the connection, 11
profiles answered, so this is the same proxy outage, not the release. Live
calls: steamdb, scrapingcourse and gitlab sign-in opened through patchright
in 9.0–10.0 s after a `curl_cffi` 403, lowendtalk on `curl_cffi` in 1.1 s.

The 2026-12-02 deployment (release `75737eab452d`, provider images rebuilt
from it: patchright 1.64.4, scrapling 0.5.2 with playwright 1.64.1) passed
`/health` (`200`), `--check-deploy` and `--check-bizprofile` (both pages on
`curl_cffi`). Live calls: example.com in 1.2 s, the imdb title page returned
the real page in 6.2 s, scrapingcourse passed the Cloudflare challenge in
10.4 s. `verify_release` passed for the new release and for the rollback.

Proxy profiles are generated once into `secrets/proxies.toml` from a file with
`PROXY_LOGIN` and `PROXY_PASSWORD`; the proxy domain is an argument, hosts are
`ms1…ms15.<domain>`:

```bash
scripts/abg-provision --source <credentials-file> --output "$service_root/secrets/proxies.toml" \
  --domain <proxy-domain>
```

`--release` requires 40 lowercase hex characters; `--evidence` and
`--service-root` require absolute paths. Omitting them gives release
`929bded313e371808b0747fd9a400696a36638aa` (M12b), evidence directory
`~/.cache/abg-deploy-checks/m12b/`, service root
`~/services/ai-browser-gateway` and instance `stand-host`. The existing `--check-profiles`
and `--check-api-egress` modes accept the same options; run profiles first
when measuring rotation. Profile checks take at least eight minutes.

Network checks run inside Docker and write sanitized JSON. Bizprofile checks
request the homepage and Elevate Electric LLC card without `expected_text`,
then check their content markers locally. Both pages must succeed with
`challenge=none`, the response provider must match the last attempt, and the
result lists the provider of each page. Each run preserves `bizprofile-<UTC>.json`
exclusively and updates `bizprofile.json`; failed pages are recorded without
retrying. Page content and URLs are omitted from this evidence. Requests to
the same hostname are spaced by at least 30 seconds across runner launches.

Run the API rotation and target checks with no other API clients. Refusals in
the six-target matrix are recorded as outcomes; Docker/API transport failures
fail the check. Healthchecks history and automatic failure/recovery verification
remain the coordinator's checks.

M16c deploys browser-parity normalization in the detector: NUL replacement,
ASCII-only class-token splitting, backslash handling in relative script URLs,
and linear-time edge trimming. AC-956 imports the deployed `probe.py` offline
and checks four fixtures plus a 32,000-space input against a two-second budget.
Provider images are preserved; `probe.py` is mounted from the release directory.
The single additional M16c request to `https://lowendtalk.com/` omits
`expected_text`; its full response is retained as `lowendtalk.json` in the
M16c evidence directory. Keep that measurement separate from the target matrix,
which supplies expected text, and do not repeat it during acceptance.

## One-shot image

Самодостаточный образ запускает лестницу `curl_cffi → patchright → scrapling`
локальными процессами. Развёрнутый API и Docker-демон внутри контейнера не нужны.
Внутри direct: без входов RSS/Wayback, токенов и кэша.
Переменные окружения `http_proxy`, `https_proxy`, `all_proxy`, `ftp_proxy` и
`no_proxy` в любом регистре игнорируются. Прокси используется только из
`ABG_EGRESS_PROXY` (URL со схемой `http`, `https`, `socks5`, `socks5h`): тогда
лестница заканчивается одной попыткой `curl_cffi` через него (профиль `proxy`)
— для сайтов, которые режут адрес хоста. Передавать как
`docker run -e ABG_EGRESS_PROXY`, чтобы креды не попали в командную строку;
неверный URL — код `2`.

Сборка из корня репозитория и запуск:

```sh
docker build -f deploy/Dockerfile.oneshot -t abg-oneshot:m19 .
docker run --rm abg-oneshot:m19 https://example.org/ --format meta
```

CLI: `python3 -m gateway.oneshot URL [--format text|html|markdown|links|meta]
[--expected-text TEXT] [--budget-ms N] [--no-browser]`. По умолчанию формат
`text`, бюджет 30000 мс; `--no-browser` оставляет только HTTP-провайдер.
Для локального запуска нужны зависимости и probe из образа.

stdout содержит одну строку JSON с теми же полями, что `/v1/fetch`, включая
`content` и `attempts`. Коды возврата: `0` — `ok=true`; `1` — `ok=false`;
`2` — неверные аргументы; `3` — внутренняя ошибка; `4` — прерван сигналом
SIGTERM, SIGINT или SIGHUP во время прогона лестницы. При кодах `2`, `3` и `4`
stdout пуст, stderr содержит одну строку `{"error": "invalid_request"}`,
`{"error": "internal_error"}` или `{"error": "interrupted"}` соответственно.
При прерывании группы всех активных probe уничтожаются SIGKILL.
Образ работает от root и от UID 1002 без увеличения `/dev/shm`.
