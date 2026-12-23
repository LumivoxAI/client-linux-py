"""Install or exercise a binary Devicelab without syncing either workspace environment."""

import os
import sys
import shutil
import hashlib
import argparse
import tempfile
import subprocess
from pathlib import Path
from zipfile import ZipFile
from importlib.util import find_spec
from importlib.metadata import distribution
from importlib.machinery import EXTENSION_SUFFIXES


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_origin(wheel: Path) -> Path:
    if find_spec("gi") is not None:
        raise RuntimeError("PyGObject visible in candidate environment")
    import lumivox_devicelab as devices

    import lumivox_client_linux.audio as client

    prefix = Path(sys.prefix).resolve()
    for module in (client, devices):
        if not module.__file__:
            raise RuntimeError(f"Missing import origin: {module.__name__}")
        origin = Path(module.__file__).resolve()
        if not origin.is_relative_to(prefix):
            raise RuntimeError(f"Unexpected import: {origin}")
        print(origin, file=sys.stderr)
    dist = distribution("lumivox-devicelab")
    if dist.version != "0.2.0":
        raise RuntimeError(f"Expected native Devicelab 0.2.0, found {dist.version}")
    native = sys.modules.get("lumivox_devicelab._native")
    if native is None or not native.__file__ or not native.__file__.endswith(tuple(EXTENSION_SUFFIXES)):
        raise RuntimeError("Missing native Devicelab extension")
    path = Path(native.__file__).resolve()
    name = f"lumivox_devicelab/{path.name}"
    if not path.is_relative_to(prefix) or path != Path(str(dist.locate_file(name))).resolve():
        raise RuntimeError(f"Unexpected extension origin: {path}")
    expected = hashlib.sha256()
    with ZipFile(wheel) as archive, archive.open(name) as stream:
        while block := stream.read(1 << 20):
            expected.update(block)
    if digest(path) != expected.hexdigest():
        raise RuntimeError(f"Installed extension differs from wheel: {path}")
    return path


def install(root: Path, env: Path, wheel: Path, sha256: str) -> str:
    workspace = Path(subprocess.check_output(["uv", "workspace", "dir"], cwd=root, text=True).strip())
    python = env / "bin/python"
    env.mkdir()
    try:
        subprocess.run(["uv", "venv", "--python", sys.executable, env], check=True)
        pip = ["uv", "--no-config", "pip", "install", "--python", str(python)]
        binary = f"lumivox-devicelab @ {wheel.as_uri()}#sha256={sha256}"
        if workspace == root:
            # Keep the standalone lock's other pins, not its legacy Devicelab Git source.
            subprocess.run(
                ["uv", "sync", "--locked", "--no-dev", "--no-editable", "--no-install-package", "lumivox-devicelab"],
                cwd=root,
                env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)},
                check=True,
            )
            subprocess.run([*pip, "--only-binary", ":all:", "--no-deps", binary], check=True)
        else:
            # Parent workspace sources otherwise select editable Devicelab and suppress CPU ORT.
            with tempfile.NamedTemporaryFile(mode="w") as overrides:
                overrides.write(
                    f"lumivox-core @ {(workspace / 'core').as_uri()}\n"
                    f"lumivox-wakelab @ {(workspace / 'wakelab').as_uri()}\n"
                    f"{binary}\n"
                )
                overrides.flush()
                command = [*pip, "--overrides", overrides.name, "--only-binary", "lumivox-devicelab", str(root)]
                subprocess.run(command, check=True)
        subprocess.run(["uv", "pip", "check", "--python", python], check=True)
        probe = [str(python), "-I", __file__, str(wheel), sha256, "--inspect"]
        return subprocess.check_output(probe, text=True).strip()
    except BaseException:
        # Only the empty directory created by this invocation is ours.
        shutil.rmtree(env)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("sha256")
    parser.add_argument("--install", type=Path, metavar="NEW_VENV")
    parser.add_argument("--inspect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True)
    sha256 = args.sha256.lower()
    if wheel.suffix != ".whl" or digest(wheel) != sha256:
        parser.error("expected a wheel matching the supplied SHA-256")
    if args.inspect:
        print(inspect_origin(wheel))
        return

    root = Path(__file__).resolve().parents[1]
    if args.install is not None:
        target = args.install.absolute()
        if target.name == ".venv" or target.exists() or target.is_symlink():
            parser.error("choose a new environment directory other than .venv")
        extension = install(root, target, wheel, sha256)
        print(f"Verified Devicelab 0.2.0: {extension}")
        print(f"Client: {target / 'bin/lumivox-client'}")
        return

    with tempfile.TemporaryDirectory() as work:
        env = Path(work) / "venv"
        extension = install(root, env, wheel, sha256)
        subprocess.run(["just", "audio-smoke", env], check=True)
        for recipe in ("rtc-smoke", "rtc-latency-smoke"):
            subprocess.run(["just", recipe, env, extension], check=True)


if __name__ == "__main__":
    main()
