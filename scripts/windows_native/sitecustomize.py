"""Private embedded-runtime settings; never installed into system Python."""
import os
import sys

sys.dont_write_bytecode = True
if os.name == "nt":
    import ctypes
    # Enable graceful Ctrl+C delivery in each service's private console.
    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
