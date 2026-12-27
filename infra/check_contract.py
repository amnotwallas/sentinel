"""Verify the committed OpenAPI contract without rewriting the checkout."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    committed = root / "docs/contracts/openapi.json"

    # Contract output must not depend on an operator's runtime configuration or secrets.
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("SENTINEL_")
    }
    with TemporaryDirectory(prefix="sentinel-contract-") as directory:
        generated = Path(directory) / "openapi.json"
        subprocess.run(
            [sys.executable, "-m", "sentinel.api.export", str(generated)],
            cwd=root,
            env=environment,
            check=True,
        )
        if not committed.exists() or generated.read_bytes() != committed.read_bytes():
            print(
                f"Contract drift: {committed.relative_to(root)}; run make export-contract.",
                file=sys.stderr,
            )
            return 1
    print("OpenAPI contract matches; checkout artifacts were not rewritten.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from None
