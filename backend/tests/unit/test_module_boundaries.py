import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src/sentinel"
FORBIDDEN = ("fastapi", "sqlalchemy", "sentinel.api", "sentinel.persistence", "sentinel.worker")


@pytest.mark.parametrize("package", ["catalog", "execution", "regression", "security", "telemetry"])
def test_domain_package_does_not_import_outer_layers(package: str) -> None:
    violations = []
    for path in sorted((SOURCE / package).rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            else:
                continue
            violations += [
                f"{path.name}:{node.lineno} {name}"
                for name in names
                if any(name == item or name.startswith(f"{item}.") for item in FORBIDDEN)
            ]
    assert violations == []
