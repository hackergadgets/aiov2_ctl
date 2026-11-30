"""Small durable file replacement shared by GUI settings and console preferences."""
import os
import stat
import tempfile


def atomic_write_text(path, text):
    """Durably replace UTF-8 text using the same publication rules as byte files."""
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_bytes(path, contents):
    """Publish a complete sibling file, retaining permissions or using 0600 for a new file.

    A failure before replacement preserves the existing file. A directory-fsync failure afterwards is
    raised too: the new file is visible but its survival across power loss is unconfirmed. Never roll it
    back, since another writer may already have replaced it again.
    """
    path = os.fspath(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        existing = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        mode = 0o600
    else:
        if not stat.S_ISREG(existing.st_mode):
            raise OSError(f"refusing to replace a non-regular file: {path}")
        mode = stat.S_IMODE(existing.st_mode)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            fd = None
            os.fchmod(stream.fileno(), mode)
            if stream.write(contents) != len(contents):
                raise OSError("incomplete staged file write")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def file_matches_text(path, text):
    """Avoid rewriting a recovery copy that already contains the validated snapshot."""
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        with os.fdopen(fd, "rb") as stream:
            fd = None
            return stream.read() == text.encode("utf-8")
    except OSError:
        return False
    finally:
        if fd is not None:
            os.close(fd)
