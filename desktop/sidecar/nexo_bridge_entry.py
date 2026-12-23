from __future__ import annotations

import sys

from nexo.cli import main

if __name__ == "__main__":
    main(["bridge", *sys.argv[1:]])
