"""Allow ``python -m musik`` as an alternative to the ``musik`` command."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
