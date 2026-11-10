"""The package's shape: two layers, modules imported as modules, no module grown past 500 lines."""

import ast
import glob
import os

from support import PLUGIN

PKG = os.path.join(PLUGIN, "nellie")
# the layers as nellie/__init__.py's docstring states them: one list, and this checks the code keeps to it
_DOC = ast.get_docstring(ast.parse(open(os.path.join(PKG, "__init__.py"), encoding="utf-8").read()))
DOMAIN, APP = (
    {w.strip(",") for w in line.split()[1:]} for line in _DOC.splitlines() if line.split()[:1] in (["domain"], ["app"])
)


def modules():
    return {
        os.path.basename(p)[:-3]: ast.parse(open(p, encoding="utf-8").read())
        for p in glob.glob(os.path.join(PKG, "*.py"))
        if not os.path.basename(p).startswith("__")
    }


def nellie_imports(tree):
    """[(module it imports from nellie, how)] for every import of the package, at any depth."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "nellie":
            out += [(a.name, "from nellie" if n.module == "nellie" else f"from {n.module}") for a in n.names]
        elif isinstance(n, ast.Import):
            out += [(a.name, "import") for a in n.names if a.name.split(".")[0] == "nellie"]
    return out


def test_every_module_is_in_exactly_one_layer():
    mods = set(modules())
    assert not DOMAIN & APP and mods == DOMAIN | APP, (
        "nellie/__init__.py's layers and the modules disagree",
        mods ^ (DOMAIN | APP),
    )


def test_the_domain_never_imports_the_app():
    for name, tree in modules().items():
        if name in DOMAIN:
            bad = [m for m, _ in nellie_imports(tree) if m in APP]
            assert not bad, f"{name} (domain) imports {bad} (app)"


def test_modules_import_modules_never_names():
    """`from nellie import disk`, then disk.read(): a test that patches disk.read reaches every caller."""
    for name, tree in modules().items():
        for m, how in nellie_imports(tree):
            assert how == "from nellie" and m in DOMAIN | APP, f"{name}: {how} import {m}"


def test_no_module_grows_past_500_lines():
    for p in glob.glob(os.path.join(PKG, "*.py")):
        n = sum(1 for _ in open(p, encoding="utf-8"))
        assert n <= 500, f"{os.path.basename(p)} has {n} lines: split it along a seam before adding to it"
