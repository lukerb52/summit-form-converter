import os
from pathlib import Path
import platform
import subprocess

def open_file(path: str):
    """
    Open a file using the system's default application.
    Works on Windows, macOS, Linux, FreeBSD.
    """
    if not path:
        raise FileNotFoundError("No file path was provided.")
    target = Path(path).expanduser().resolve(strict=True)

    system = platform.system()
    import sys
    options = {}
    if getattr(sys, 'frozen', False):
        from appinfo import external_environment
        options['env'] = external_environment()
    try:
        if system == "Windows":
            os.startfile(str(target))
        elif system == "Darwin":
            subprocess.run(["open", str(target)], check=True, **options)
        else:
            # Respect the user's default viewer (xdg-mime) on Linux/BSD.
            subprocess.run(["xdg-open", str(target)], check=True, **options)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Failed to open '{target}': {error}") from error
    return str(target)
