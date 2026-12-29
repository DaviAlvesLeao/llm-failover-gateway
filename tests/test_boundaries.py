import ast
import sys
from pathlib import Path

PACKAGE = Path(__file__).parents[1] / "src" / "llm_gateway"
CORE = ("domain", "application")
ALLOWED = tuple(f"llm_gateway.{layer}" for layer in CORE)


def imported_modules(source: str) -> list[str]:
    modules = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "use absolute imports"
            modules.append(node.module)
    return modules


def test_core_does_not_import_frameworks():
    files = [file for layer in CORE for file in (PACKAGE / layer).rglob("*.py")]
    assert PACKAGE / "domain" / "routes.py" in files
    for file in files:
        for module in imported_modules(file.read_text()):
            standard = module.split(".")[0] in sys.stdlib_module_names
            assert standard or module.startswith(ALLOWED), f"{file.name} imports {module}"
