"""How the node agent writes files: never half a file where a reader may look, and fsynced."""
from __future__ import annotations

import os
from pathlib import Path

from awgscale.core.files import PRIVATE_FILE_MODE

PUBLIC_FILE_MODE = 0o644        # what firewall.sh's `printf > /etc/exit-firewall.conf` leaves under root's umask


def read_text(path: Path) -> str | None:
    """The file's text; None when it is not there."""
    try:
        return path.read_text()
    except FileNotFoundError:
        return None


def write_atomic(path: Path, text: str, mode: int = PRIVATE_FILE_MODE) -> None:
    """Written beside and moved into place: nobody ever reads half a file."""
    temporary = path.with_name(path.name + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def write_in_place(path: Path, text: str, mode: int = PUBLIC_FILE_MODE) -> None:
    """Truncated and written in one go, the file itself kept: a file mounted into the container by itself
    (`-v /etc/exit-firewall.conf:…`) cannot be replaced by a rename. Its previous text is kept elsewhere first."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
