"""Build the candidate wheel and run the selected black-box checks against it."""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smokepod", required=True, type=Path, help="Smokepod 1.4.0 executable"
    )
    parser.add_argument(
        "--checks", action="append", type=Path, help="check directory (default: smoke)"
    )
    args = parser.parse_args()
    smokepod = args.smokepod.resolve(strict=True)
    checks = [path.resolve(strict=True) for path in (args.checks or [Path("smoke")])]
    version = subprocess.check_output([smokepod, "--version"], text=True, timeout=10)
    if version.split()[:3] != ["smokepod", "version", "1.4.0"]:
        parser.error(f"expected Smokepod 1.4.0, got {version.strip()}")

    with TemporaryDirectory(prefix="diffchunk-") as temporary:
        work = Path(temporary)
        venv = work / "venv"
        env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
        subprocess.run(
            [
                "uv",
                "sync",
                "--locked",
                "--no-dev",
                "--no-install-project",
                "--python",
                sys.executable,
            ],
            env=env,
            check=True,
        )
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", work, "--python", sys.executable],
            check=True,
        )
        (wheel,) = work.glob("*.whl")
        if os.name == "nt":
            python = venv / "Scripts/python.exe"
            launcher = venv / "Scripts/diffchunk-mcp.exe"
        else:
            python = venv / "bin/python"
            launcher = venv / "bin/diffchunk-mcp"
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                python,
                "--no-index",
                "--no-deps",
                wheel,
            ],
            check=True,
        )
        passed = True
        for directory in checks:
            print(f"Checking {wheel.name} with {directory}", flush=True)
            companion = subprocess.run(
                [python, "-I", directory / "contract.py", launcher],
                cwd=work,
                timeout=90,
                check=False,
            )
            suite = subprocess.run(
                [
                    smokepod,
                    "check",
                    "--suite",
                    directory / "suite.json",
                    "--target",
                    launcher,
                ],
                cwd=work,
                timeout=150,
                check=False,
            )
            if suite.returncode or companion.returncode:
                passed = False
        return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
