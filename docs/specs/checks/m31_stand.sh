#!/bin/bash
# Живой стенд M31: согласованные Sec-Ch-Ua* при повторе сессии в curl_cffi.
# Владеет постановщик. Запуск из корня клона: bash docs/specs/checks/m31_stand.sh
# Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.
# Контейнер без сети, код ветки (probe.py) монтируется поверх образа
# one-shot; образ переопределяется через ABG_STAND_IMAGE (критерий вехи
# гоняет его на образе прошлой вехи abg-m30-oneshot:test). Сценарии — в
# docs/specs/checks/m31_stand.py.
set -euo pipefail
IMG="${ABG_STAND_IMAGE:-ghcr.io/stufently/ai-browser-gateway-oneshot@sha256:1b371cfba96040cef3f52df57bb5323035fbc173648a268601c0f3d685693ca0}"
exec docker run --rm --init --network none --user 1002:1002 --shm-size=1g \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -v "$PWD/bench/providers/docker/probe.py":/opt/abg/probe.py:ro \
    -v "$PWD/docs/specs/checks/m31_stand.py":/opt/m31_stand.py:ro \
    --entrypoint python3 "$IMG" -I /opt/m31_stand.py
