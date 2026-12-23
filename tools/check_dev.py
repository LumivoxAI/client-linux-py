"""Reject incompatible source installs before uv can change the client environment."""

import os
import sys
import shutil
import tomllib
from pathlib import Path


def main() -> None:
    env = Path(os.environ["UV_PROJECT_ENVIRONMENT"])
    if env.exists():
        config = env / "pyvenv.cfg"
        if not config.is_file() or "include-system-site-packages = false" not in config.read_text().lower():
            sys.exit("Keep the existing .venv separate. Use just wheel-install or start with a clean dev checkout.")

    lock = Path(sys.argv[1])
    if not lock.is_file():
        sys.exit("No development lock. Use just wheel-install WHEEL SHA256 NEW_VENV.")
    with lock.open("rb") as stream:
        packages = tomllib.load(stream)["package"]
    versions = [pkg["version"] for pkg in packages if pkg["name"] == "lumivox-devicelab"]
    if not versions or any(tuple(map(int, version.split(".")[:2])) < (0, 2) for version in versions):
        sys.exit("The active lock lacks native Devicelab 0.2.0+. Use just wheel-install WHEEL SHA256 NEW_VENV.")
    if not shutil.which("cargo") or not shutil.which("rustc"):
        sys.exit("A Rust toolchain is required for development. Use just wheel-install WHEEL SHA256 NEW_VENV instead.")


if __name__ == "__main__":
    main()
