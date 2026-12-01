#!/bin/bash
# Живой стенд M30-fix. Владеет постановщик; исполнитель его не правит.
# Запуск из корня клона: bash docs/specs/checks/m30fix_stand.sh <scrapling|redirect|playwright>
# Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.
#
# scrapling  — образ one-shot (ABG_STAND_IMAGE, по умолчанию abg-m30-oneshot:test),
#              проба из образа (/opt/abg/probe.py), ступень scrapling:
#              /clean трижды с --budget-ms 7000: rc 0, status 200, текст на месте,
#              elapsed_ms <= 3000 и в stderr нет строки решателя scrapling
#              «No Cloudflare challenge found.» (решатель не вызывался);
#              /cfmark (заголовок «Just a moment...») с --budget-ms 20000:
#              status 200 и эта строка в stderr есть (решатель вызван).
# redirect   — тот же образ и ступень (раунд 2, клиентский редирект после load):
#              /redir-cf (50 мс), /redir-cf?ms=700 и /redir-cf?to=2500 (ответ
#              конечной страницы задержан на 2,5 с) с --budget-ms 20000: rc 0,
#              status 200, итоговый текст «m30fix cf marker», строка решателя
#              в stderr есть; /redir-clean (50 мс) с --budget-ms 7000: rc 0,
#              status 200, текст «m30fix clean page», строки решателя нет,
#              elapsed_ms <= 3500.
#              Раунд 3: /go → /stream?late=2400 (вторая часть HTML с `__cf_chl`
#              приходит через 2,4 с после заголовков) с --budget-ms 20000: rc 0,
#              строка решателя есть; /redir-cf?to=2500 с --budget-ms 1500: rc 0,
#              status 200, err пуст, elapsed_ms <= 1700 (в режиме cold elapsed_ms
#              уже включает запуск браузера).
# playwright — образ провайдера (ABG_STAND_IMAGE, по умолчанию abg-m30-playwright:test):
#              chrome и chrome-headless-shell >= 156.0.8078.47 и равны browsers.json;
#              проба читает /clean напрямую и через http-прокси с паролем.
# Сети --internal, цель только во внутренней сети; креды — тестовые, для локального gost.
set -euo pipefail

mode="${1:?scrapling|redirect|playwright}"
PY=python:3.14.7-slim-bookworm@sha256:82bc3c539b8813ada9d68c63b40158fa002f7f33de9bf3312a3dfdc0620dff56
GOST=gogost/gost:3.3.3@sha256:f266f957c6e4f8d433ed23202a5745fa4969d08f3f0ef034fb9357345e16ad67
FIXED=156.0.8078.47
FAST_MS=3000
REDIR_MS=3500
BUDGET_TOTAL_MS=1700
SOLVER_LOG="No Cloudflare challenge found."
id="m30fix-$$-$RANDOM"
work=$(mktemp -d)
chmod 0755 "$work"

cleanup() {
    docker rm -f "$id-target" "$id-p" >/dev/null 2>&1 || :
    docker network rm "$id-int" "$id-ext" >/dev/null 2>&1 || :
    rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAIL: $*"; exit 1; }

target() { # target <сеть>
    docker run -d --name "$id-target" --network "$1" --network-alias tgt \
        --user 1002:1002 -v "$PWD/docs/specs/checks/m30fix_target.py:/t.py:ro" "$PY" python3 -u /t.py >/dev/null
    for _ in $(seq 1 50); do
        if docker exec "$id-target" python3 -c 'import urllib.request;urllib.request.urlopen("http://127.0.0.1:8000/clean",timeout=1)' >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.2
    done
    fail "цель не поднялась"
}

scrapling_setup() {
    IMG="${ABG_STAND_IMAGE:-abg-m30-oneshot:test}"
    docker image inspect "$IMG" >/dev/null 2>&1 || fail "нет образа $IMG"
    docker network create --internal "$id-int" >/dev/null
    target "$id-int"
}
probe() { # probe <путь> <бюджет> <файл>
    local rc=0
    docker run --rm --init --network "$id-int" --user 1002:1002 --shm-size=1g \
        -e ABG_PROVIDER=scrapling --entrypoint xvfb-run "$IMG" -a -s "-screen 0 1920x1080x24" \
        python3 /opt/abg/probe.py "http://tgt:8000$1" --content-only --include-content --budget-ms "$2" \
        > "$work/$3.json" 2> "$work/$3.err" || rc=$?
    echo "$rc"
}

case "$mode" in
redirect)
    scrapling_setup
    n=0
    for path in "/redir-cf" "/redir-cf?ms=700" "/redir-cf?to=2500"; do
        n=$((n + 1))
        rc=$(probe "$path" 20000 "cf$n")
        [ "$rc" = 0 ] || fail "$path: rc $rc: $(head -c 300 "$work/cf$n.json") $(tail -c 300 "$work/cf$n.err")"
        jq -e '.status == 200 and (.text | contains("m30fix cf marker"))' "$work/cf$n.json" >/dev/null \
            || fail "$path: вернулась промежуточная страница: $(jq -c '{status,err,elapsed_ms,text:(.text[0:40])}' "$work/cf$n.json" 2>&1 | head -c 300)"
        grep -qF "$SOLVER_LOG" "$work/cf$n.err" \
            || fail "$path: решатель scrapling не вызван: $(tail -c 300 "$work/cf$n.err")"
    done
    rc=$(probe "/go?u=%2Fstream%3Flate%3D2400" 20000 stream)
    [ "$rc" = 0 ] || fail "/stream: rc $rc: $(head -c 300 "$work/stream.json") $(tail -c 300 "$work/stream.err")"
    jq -e '.status == 200 and (.text | contains("m30fix stream start"))' "$work/stream.json" >/dev/null \
        || fail "/stream: $(jq -c '{status,err,elapsed_ms,text:(.text[0:40])}' "$work/stream.json" 2>&1 | head -c 300)"
    grep -qF "$SOLVER_LOG" "$work/stream.err" \
        || fail "/stream: решатель scrapling не вызван (маркер в поздней части HTML пропущен)"
    rc=$(probe "/redir-cf?to=2500" 1500 budget)
    [ "$rc" = 0 ] || fail "budget: rc $rc: $(head -c 300 "$work/budget.json") $(tail -c 300 "$work/budget.err")"
    jq -e --argjson m "$BUDGET_TOTAL_MS" '.status == 200 and .err == "" and (.elapsed_ms | type) == "number" and .elapsed_ms <= $m' \
        "$work/budget.json" >/dev/null \
        || fail "budget: проба вышла за бюджет 1500 мс или вернула ошибку: $(jq -c '{status,err,startup_ms,elapsed_ms}' "$work/budget.json" 2>&1 | head -c 300)"
    rc=$(probe "/redir-clean" 7000 rclean)
    [ "$rc" = 0 ] || fail "/redir-clean: rc $rc: $(head -c 300 "$work/rclean.json") $(tail -c 300 "$work/rclean.err")"
    jq -e --argjson m "$REDIR_MS" '.status == 200 and (.text | contains("m30fix clean page")) and (.elapsed_ms | type) == "number" and .elapsed_ms <= $m' \
        "$work/rclean.json" >/dev/null \
        || fail "/redir-clean: $(jq -c '{status,err,elapsed_ms,text:(.text[0:40])}' "$work/rclean.json" 2>&1 | head -c 300)"
    if grep -qF "$SOLVER_LOG" "$work/rclean.err"; then
        fail "/redir-clean: решатель scrapling вызван на странице без Cloudflare"
    fi
    ;;
scrapling)
    scrapling_setup
    for i in 1 2 3; do
        rc=$(probe /clean 7000 "clean$i")
        [ "$rc" = 0 ] || fail "/clean #$i: rc $rc: $(head -c 300 "$work/clean$i.json") $(tail -c 300 "$work/clean$i.err")"
        jq -e --argjson m "$FAST_MS" '.status == 200 and (.text | contains("m30fix clean page")) and (.elapsed_ms | type) == "number" and .elapsed_ms <= $m' \
            "$work/clean$i.json" >/dev/null \
            || fail "/clean #$i: $(jq -c '{status,err,challenge,elapsed_ms}' "$work/clean$i.json" 2>&1 | head -c 300)"
        if grep -qF "$SOLVER_LOG" "$work/clean$i.err"; then
            fail "/clean #$i: решатель scrapling вызван на странице без Cloudflare"
        fi
    done
    rc=$(probe /cfmark 20000 cfmark)
    [ "$rc" = 0 ] || fail "/cfmark: rc $rc: $(head -c 300 "$work/cfmark.json") $(tail -c 300 "$work/cfmark.err")"
    jq -e '.status == 200 and (.text | contains("m30fix cf marker"))' "$work/cfmark.json" >/dev/null \
        || fail "/cfmark: страница не прочитана: $(jq -c '{status,err,challenge,elapsed_ms}' "$work/cfmark.json" 2>&1 | head -c 300)"
    grep -qF "$SOLVER_LOG" "$work/cfmark.err" \
        || fail "/cfmark: решатель scrapling не вызван: $(tail -c 300 "$work/cfmark.err")"
    ;;
playwright)
    IMG="${ABG_STAND_IMAGE:-abg-m30-playwright:test}"
    docker image inspect "$IMG" >/dev/null 2>&1 || fail "нет образа $IMG"
    # Обе сборки браузера пакета: headless=True у playwright 1.65 запускает
    # chrome-headless-shell, headful — chrome. Каждая: версия бинаря равна
    # browsers.json и не ниже FIXED.
    docker run --rm --network none --user 1002:1002 -v "$PWD/docs/specs/checks/m30fix_browsers.py:/b.py:ro" \
        --entrypoint python3 "$IMG" -I /b.py > "$work/ver.txt" 2> "$work/ver.err" \
        || fail "версии Chrome: $(tail -c 300 "$work/ver.txt") $(tail -c 300 "$work/ver.err")"
    [ "$(wc -l < "$work/ver.txt")" = 2 ] || fail "ожидались две сборки Chrome: $(head -c 300 "$work/ver.txt")"
    while read -r name bin pkg; do
        [ -n "$bin" ] && [ "$bin" = "$pkg" ] || fail "$name: бинарь $bin, browsers.json $pkg"
        [ "$(printf '%s\n%s\n' "$FIXED" "$bin" | sort -V | head -n 1)" = "$FIXED" ] || fail "$name $bin < $FIXED"
    done < "$work/ver.txt"
    docker network create --internal "$id-int" >/dev/null
    docker network create --internal "$id-ext" >/dev/null
    target "$id-ext"
    docker run -d --name "$id-p" --network "$id-int" --user 1002:1002 "$GOST" -L "http://u1:pw1@:8080" >/dev/null
    docker network connect "$id-ext" "$id-p"
    for _ in $(seq 1 50); do
        if docker logs "$id-p" 2>&1 | grep -q '8080/tcp'; then
            break
        fi
        sleep 0.2
    done
    run() { # run <файл> <сеть> [аргументы docker run...]
        local out="$1" net="$2"; shift 2
        local rc=0
        docker run --rm --init --network "$net" --user 1002:1002 --shm-size=1g "$@" "$IMG" \
            "http://tgt:8000/clean" --content-only --include-content --budget-ms 30000 \
            > "$work/$out.json" 2> "$work/$out.err" || rc=$?
        [ "$rc" = 0 ] || fail "$out: rc $rc: $(head -c 300 "$work/$out.json") $(tail -c 300 "$work/$out.err")"
        jq -e '.status == 200 and (.text | contains("m30fix clean page"))' "$work/$out.json" >/dev/null \
            || fail "$out: $(jq -c '{status,err,challenge,elapsed_ms}' "$work/$out.json" 2>&1 | head -c 300)"
    }
    run direct "$id-ext"
    run proxied "$id-int" -e ABG_PROXY="http://u1:pw1@$id-p:8080"
    docker logs "$id-target" 2>&1 | grep -q 'TARGET /clean' || fail "цель не видела запросов"
    ;;
*) fail "неизвестный режим $mode" ;;
esac
echo ok
