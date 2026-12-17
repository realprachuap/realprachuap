"""Allow running the package via `python -m tuya_local`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
