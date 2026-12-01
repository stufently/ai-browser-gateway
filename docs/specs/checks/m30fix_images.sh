#!/bin/bash
# Стенд M30-fix: образы провайдеров как m30_images.sh providers, но образ
# playwright сверяется с constraints по пину playwright==1.65.2.
# Владеет постановщик. Запуск из корня клона: bash docs/specs/checks/m30fix_images.sh
# Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.
# m30_images.sh не меняется: его копия во временном каталоге получает ровно
# одну подстановку в строке проверки образа abg-m30-playwright:test.
set -euo pipefail
fail() { echo "FAIL: $*"; exit 1; }
src="$PWD/docs/specs/checks/m30_images.sh"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
old='"$PYV" playwright==1.64.1'
new='"$PYV" playwright==1.65.2'
[ "$(grep -cF "abg-m30-playwright:test /chk/m30_image_lock.py" "$src")" = 1 ] || fail "в m30_images.sh не одна строка проверки playwright"
awk -v old="$old" -v new="$new" '
    index($0, "abg-m30-playwright:test /chk/m30_image_lock.py") && index($0, old) {
        sub(/playwright==1\.64\.1$/, "playwright==1.65.2"); n++ }
    { print } END { if (n != 1) exit 3 }' "$src" > "$work/m30_images.sh" || fail "подстановка не легла"
[ "$(diff "$src" "$work/m30_images.sh" | grep -c '^[<>]')" = 2 ] || fail "подстановка изменила не одну строку"
grep -qF "$new" "$work/m30_images.sh" || fail "подстановка не легла"
bash "$work/m30_images.sh" providers
