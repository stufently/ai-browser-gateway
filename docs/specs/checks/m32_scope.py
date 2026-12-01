"""Чекер M32: правки только в разрешённых функциях, старые тесты не тронуты.

Владеет постановщик; исполнитель его не правит. Запуск из корня клона:
  python3 docs/specs/checks/m32_scope.py <каталог-base>      ->  печатает `ok`

<каталог-base> содержит те же пять файлов из BASE по тем же относительным
путям (`git show BASE:<путь>`). Сравнивает исходник каждого верхнеуровневого
определения (с декораторами; у классов — заголовка и каждого метода) в
рабочем дереве с BASE. Удалённые и изменённые — только из списка ниже;
новые имена и импорты — только в файлах из NEW_NAMES_OK / NEW_IMPORTS_OK.
"""
import ast
import sys
from pathlib import Path

ALLOWED = {
    "bench/providers/docker/probe.py": {"detect_challenge", "RULE_PROVENANCE"},
    "gateway/product.py": {"accept_page"},
    "tests/test_detect.py": {"RuleProvenanceTests.test_provenance_covers_every_rule_and_nothing_else"},
    "tests/test_probe.py": set(),
    "tests/test_gateway_product.py": set(),
}
# Где разрешены новые верхнеуровневые имена (помощник детектора, тесты).
NEW_NAMES_OK = {"bench/providers/docker/probe.py", "tests/test_detect.py",
                "tests/test_probe.py", "tests/test_gateway_product.py"}
# Где разрешены новые импорты.
NEW_IMPORTS_OK = {"tests/test_detect.py", "tests/test_probe.py", "tests/test_gateway_product.py"}
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
# Модульные хуки unittest влияют на все тесты файла.
MODULE_HOOKS = {"setUpModule", "tearDownModule", "load_tests"}


def text(source, node):
    """Исходник узла вместе с декораторами."""
    parts = [ast.get_source_segment(source, item) for item in getattr(node, "decorator_list", ())]
    return "\n".join(map(str, parts + [ast.get_source_segment(source, node)]))


def units(source):
    tree = ast.parse(source)
    found, imports, other = {}, set(), []
    for node in tree.body:
        if isinstance(node, DEFS):
            found[node.name] = text(source, node)
        elif isinstance(node, ast.ClassDef):
            header = [ast.unparse(item) for item in node.decorator_list]
            header += [ast.unparse(item) for item in node.bases + node.keywords]
            header += [ast.get_source_segment(source, item) for item in node.body
                       if not isinstance(item, DEFS)]
            found[node.name] = "\n".join(map(str, header))
            for item in node.body:
                if isinstance(item, DEFS):
                    key = f"{node.name}.{item.name}"
                    found[key] = text(source, item)
                    if item.decorator_list:
                        found[f"decorated:{key}"] = ""
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if names:
                for name in names:
                    found[name] = ast.get_source_segment(source, node)
            else:
                other.append(ast.unparse(node))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.add(ast.unparse(node))
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound in MODULE_HOOKS:
                    found[bound] = ast.unparse(node)
        else:
            other.append(ast.unparse(node))
    return found, imports, other


def main(base):
    failures = []
    for path, allowed in ALLOWED.items():
        old = (Path(base) / path).read_text(encoding="utf-8")
        with open(path, encoding="utf-8") as stream:
            new = stream.read()
        (before, old_imports, old_other) = units(old)
        (after, new_imports, new_other) = units(new)
        for name, source in before.items():
            if name not in after:
                failures.append(f"{path}: удалено {name}")
            elif after[name] != source and name not in allowed:
                failures.append(f"{path}: изменено {name}")
        added = sorted(set(after) - set(before))
        if added and path not in NEW_NAMES_OK:
            failures.append(f"{path}: новые имена {added}")
        for name in added:
            owner, _, member = name.partition(".")
            if name.startswith("decorated:"):
                cls = name.split(":", 1)[1].partition(".")[0]
                if cls in before:
                    failures.append(f"{path}: декоратор у метода существующего класса {name}")
            elif member and owner in before and not member.startswith("test_"):
                # В существующий класс — только новые test_-методы: setUp,
                # setUpClass и помощники меняют поведение старых тестов.
                failures.append(f"{path}: новый не-test метод в существующем классе {name}")
            elif name in MODULE_HOOKS:
                failures.append(f"{path}: модульный хук {name}")
        if old_imports - new_imports:
            failures.append(f"{path}: удалены импорты {sorted(old_imports - new_imports)}")
        if new_imports - old_imports and path not in NEW_IMPORTS_OK:
            failures.append(f"{path}: новые импорты {sorted(new_imports - old_imports)}")
        if old_other != new_other:
            failures.append(f"{path}: изменены прочие верхнеуровневые инструкции")
    if failures:
        print("\n".join(failures))
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
