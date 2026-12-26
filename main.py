"""Stable entry point. The supervisor never overwrites this file or local settings."""
import signal
import sys
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    from src import launcher
    sys.exit(launcher.start(root))
else:
    # Preserve the Python API used by existing integrations.
    from src import runtime
    sys.modules[__name__] = runtime
