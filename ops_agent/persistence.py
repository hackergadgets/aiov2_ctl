"""Small durable file replacement shared by GUI settings and console preferences."""
import os
import stat
import tempfile


def sync_directory(directory):
    """Persist changes to a directory's entries, raising if sync fails."""
    fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ensure_directory(directory):
    """Create private parents and persist each new directory entry."""
    missing = []
    candidate = os.path.abspath(directory)
    while not os.path.exists(candidate):
        missing.append(candidate)
        candidate = os.path.dirname(candidate)
    if not os.path.isdir(candidate):
        raise NotADirectoryError(candidate)
    for created in reversed(missing):
        try:
            os.mkdir(created, mode=0o700)
        except FileExistsError:
            if not os.path.isdir(created):
                raise
        sync_directory(os.path.dirname(created))


def atomic_write_text(path, text, mode=None):
    """Durably replace UTF-8 text using the same publication rules as byte files."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def atomic_write_bytes(path, contents, mode=None):
    """Publish a complete sibling file, retaining permissions or using 0600 for a new file.

    A failure before replacement preserves the existing file. A directory-fsync failure afterwards is
    raised too: the new file is visible but its survival across power loss is unconfirmed. Never roll it
    back, since another writer may already have replaced it again.
    """
    path = os.fspath(path)
    directory = os.path.dirname(path) or "."
    ensure_directory(directory)
    try:
        existing = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        existing_mode = 0o600
    else:
        if not stat.S_ISREG(existing.st_mode):
            raise OSError(f"refusing to replace a non-regular file: {path}")
        existing_mode = stat.S_IMODE(existing.st_mode)
    mode = existing_mode if mode is None else mode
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
        sync_directory(directory)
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


def regular_file_opener(path, flags):
    """Read settings without following a link or waiting for a pipe writer."""
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Expected a regular settings file")
        return fd
    except BaseException:
        os.close(fd)
        raise


def file_matches_text(path, text):
    """Avoid rewriting a recovery copy that already contains the validated snapshot."""
    fd = None
    try:
        fd = regular_file_opener(path, os.O_RDONLY)
        with os.fdopen(fd, "rb") as stream:
            fd = None
            return stream.read() == text.encode("utf-8")
    except OSError:
        return False
    finally:
        if fd is not None:
            os.close(fd)
