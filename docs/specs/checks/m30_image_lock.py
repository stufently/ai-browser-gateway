"""Чекер M30: набор пакетов образа равен его constraints-файлу.

Владеет постановщик. Запуск ВНУТРИ собранного образа:
  python3 m30_image_lock.py <constraints.txt> <python-версия> [имя==версия ...]
Печатает `ok` и выходит 0 или печатает `FAIL: ...` и выходит 1.

Проверяет: версия интерпретатора равна заданной; каждая непустая строка
файла без `#` имеет вид `имя==версия` с именем в нормальной форме PEP 503
(строчные, разделитель `-`); установленные дистрибутивы (кроме pip) ровно
совпадают с файлом — ни лишних, ни недостающих, ни других версий; заданные
аргументами пины присутствуют.
"""
import importlib.metadata as md
import platform
import re
import sys

LINE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*==[A-Za-z0-9.+!_-]+")


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def main(argv):
    if len(argv) < 3:
        print("FAIL: usage: m30_image_lock.py <constraints> <python> [pin ...]")
        return 1
    path, want_python, pins = argv[1], argv[2], argv[3:]
    if platform.python_version() != want_python:
        print(f"FAIL: python {platform.python_version()} вместо {want_python}")
        return 1
    locked = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if not LINE.fullmatch(line):
                print(f"FAIL: строка не вида имя==версия в нормальной форме: {line!r}")
                return 1
            name, version = line.split("==", 1)
            if name in locked:
                print(f"FAIL: {name} дважды")
                return 1
            locked[name] = version
    installed = {norm(d.metadata["Name"]): d.version for d in md.distributions()}
    installed.pop("pip", None)
    if "pip" in locked:
        print("FAIL: pip в constraints")
        return 1
    extra = sorted(set(installed) - set(locked))
    missing = sorted(set(locked) - set(installed))
    differ = sorted(n for n in set(locked) & set(installed) if locked[n] != installed[n])
    if extra or missing or differ:
        print(f"FAIL: образ != constraints: лишние {extra}, нет {missing}, "
              f"другие версии {[(n, installed[n], locked[n]) for n in differ]}")
        return 1
    for pin in pins:
        name, _, version = pin.partition("==")
        if locked.get(norm(name)) != version:
            print(f"FAIL: нет пина {pin} (в файле {locked.get(norm(name))})")
            return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
