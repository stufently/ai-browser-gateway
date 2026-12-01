#!/bin/bash
# Стенд M30: сборка образов ветки и проверка их содержимого. Владеет постановщик.
# Запуск из корня клона: bash docs/specs/checks/m30_images.sh <oneshot|providers|runtime>
# Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.
# Собирает ТОЛЬКО под тестовыми тегами abg-m30-*:test (боевые теги сервиса
# abg-*:m2/m4/m8 и ghcr.io/... не трогает). Сборке нужна сеть (PyPI, Debian,
# Google Chrome); проверки внутри образов идут с --network none.
set -euo pipefail
what="${1:?oneshot|providers|runtime}"
PYV=3.14.10
CHK="$PWD/docs/specs/checks"
fail() { echo "FAIL: $*"; exit 1; }

build() { # build <тег> <Dockerfile> <контекст>
    docker build -q -f "$2" -t "$1" "$3" > /dev/null 2> "$work/build.err" \
        || fail "сборка $1: $(tail -c 600 "$work/build.err")"
}
inimg() { # inimg <тег> <файл-внутри> <аргументы...>: python3 из образа, вывод должен быть ok
    local img="$1"; shift
    local out
    out=$(docker run --rm --init --network none --user 1002:1002 --shm-size=1g \
        -e PYTHONDONTWRITEBYTECODE=1 -v "$CHK":/chk:ro -v "$PWD":/src:ro \
        --entrypoint python3 "$img" -I "$@" 2>&1 | tail -n 1) || :
    [ "$out" = ok ] || fail "$img: $* -> $out"
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

case "$what" in
oneshot)
    build abg-m30-oneshot:test deploy/Dockerfile.oneshot .
    inimg abg-m30-oneshot:test /chk/m30_image_lock.py /src/deploy/oneshot-constraints.txt "$PYV" \
        curl-cffi==0.17.0 patchright==1.64.4 playwright==1.64.1 scrapling==0.5.2
    inimg abg-m30-oneshot:test /chk/m30_flags.py patchright
    inimg abg-m30-oneshot:test /chk/m30_flags.py scrapling
    ;;
providers)
    D=bench/providers/docker
    for p in curl_cffi patchright playwright scrapling; do
        build "abg-m30-$p:test" "$D/Dockerfile.$p" "$D"
    done
    inimg abg-m30-curl_cffi:test /chk/m30_image_lock.py "/src/$D/constraints/curl_cffi.txt" "$PYV" curl-cffi==0.17.0
    inimg abg-m30-patchright:test /chk/m30_image_lock.py "/src/$D/constraints/patchright.txt" "$PYV" patchright==1.64.4
    inimg abg-m30-playwright:test /chk/m30_image_lock.py "/src/$D/constraints/playwright.txt" "$PYV" playwright==1.64.1
    inimg abg-m30-scrapling:test /chk/m30_image_lock.py "/src/$D/constraints/scrapling.txt" "$PYV" \
        scrapling==0.5.2 patchright==1.64.4 playwright==1.64.1 curl-cffi==0.17.0
    inimg abg-m30-patchright:test /chk/m30_flags.py patchright
    inimg abg-m30-scrapling:test /chk/m30_flags.py scrapling
    for p in curl rss wayback; do
        build "abg-m30-$p:test" "$D/Dockerfile.$p" "$D"
        v=$(docker run --rm --network none --entrypoint python3 "abg-m30-$p:test" -c 'import platform; print(platform.python_version())')
        [ "$v" = "$PYV" ] || fail "abg-m30-$p:test: python $v"
    done
    ;;
runtime)
    build abg-m30-runtime:test deploy/Dockerfile .
    v=$(docker run --rm --network none abg-m30-runtime:test python3 --version)
    [ "$v" = "Python $PYV" ] || fail "runtime: $v"
    v=$(docker run --rm --network none abg-m30-runtime:test docker --version)
    case "$v" in "Docker version 29.10.1, build "*) ;; *) fail "runtime: $v" ;; esac
    ;;
*) fail "неизвестный режим $what" ;;
esac
echo ok
