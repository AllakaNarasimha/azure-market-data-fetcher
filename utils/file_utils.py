"""Small filesystem helpers shared by local-disk writers across the codebase."""
import os
import time
from pathlib import Path


def replace_file(temporary: Path, destination: Path) -> None:
    """Atomically replace `destination` with `temporary`, retrying briefly on Windows file locks."""
    for attempt in range(5):
        try:
            temporary.replace(destination)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))
