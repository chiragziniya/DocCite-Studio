"""Create dist/doccite-studio-<version>.zip from the source files, and check it."""

import re
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "dist", "build", "data", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".idea", ".vscode", ".claude", ".cursor",
}  # fmt: skip
SKIP_SUFFIXES = {".pyc", ".db", ".db-wal", ".db-shm", ".sqlite", ".log", ".zip"}
SKIP_NAMES = {"HANDOFF.md"}
SECRET = re.compile(rb"AIza[0-9A-Za-z_-]{35}|pcsk_[0-9A-Za-z_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY")


def source_files() -> list[Path]:
    files = [ROOT / "data" / ".gitkeep"]
    for path in sorted(ROOT.rglob("*")):
        parts = path.relative_to(ROOT).parts
        is_env = path.name.startswith(".env") and path.name != ".env.example"
        if (
            path.is_file()
            and not path.is_symlink()
            and not SKIP_DIRS.intersection(parts)
            and not any(part.endswith(".egg-info") for part in parts)
            and path.suffix not in SKIP_SUFFIXES
            and path.name not in SKIP_NAMES
            and not is_env
        ):
            files.append(path)
    return files


def main() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    name = f"doccite-studio-{version}"
    files = source_files()
    leaks = [str(p.relative_to(ROOT)) for p in files if SECRET.search(p.read_bytes())]
    if leaks:
        raise SystemExit(f"Refusing to package: possible secrets in {', '.join(leaks)}")
    target = ROOT / "dist" / f"{name}.zip"
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, f"{name}/{path.relative_to(ROOT)}")
    with zipfile.ZipFile(target) as archive:
        if archive.testzip() is not None:
            raise SystemExit("The archive is damaged.")
    print(f"{target.relative_to(ROOT)}: {len(files)} files, {target.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
