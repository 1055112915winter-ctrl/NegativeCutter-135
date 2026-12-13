"""Fail early with actionable setup instructions, rather than an import traceback."""
import importlib
import sys


def main():
    errors = []
    if sys.version_info < (3, 10):
        errors.append("Python 3.10+ required (validated with Python 3.12)")
    for name in ("numpy", "PIL.Image", "PyQt6.QtWidgets", "rawpy", "hypothesis"):
        try:
            importlib.import_module(name)
        except (ImportError, OSError) as exc:
            errors.append(f"{name}: {exc}")
    if errors:
        print(f"Development environment unavailable: {sys.executable}", file=sys.stderr)
        print("\n".join(errors), file=sys.stderr)
        print("Create .venv with Python 3.12, then run .venv/bin/python3 -m pip install -r requirements-dev.txt.\n"
              "Or set NEGATIVECUTTER_PYTHON to a prepared Python executable.", file=sys.stderr)
        return 1
    print(f"Development Python: {sys.executable} ({sys.version.split()[0]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
