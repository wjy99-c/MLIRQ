"""Repeat the same grid with automatic cyclic GC disabled during the experiment."""
import gc
from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    enabled = gc.isenabled()
    gc.disable()
    try:
        # Keep the harness's explicit collections outside the timed regions.
        run_path(str(Path(__file__).with_name("evaluate-compiler-overhead.py")), run_name="__main__")
    finally:
        if enabled:
            gc.enable()
