"""An encrypted vault for captures and logs, kept with age and a passphrase.

The vault folder holds one <name>.age blob per file. Unlocking decrypts every blob into a private (0700)
working folder on tmpfs (/dev/shm), so plaintext never lands on the SD card. Locking
re-encrypts the files that are new or changed, removes the blobs of files deleted while unlocked, then shreds
and removes the plaintext. add() encrypts a capture or log into the vault and shreds the original.

Normal exit locks the vault. If saving fails, preserve the private RAM folder for manual recovery
until reboot. Never remove an existing folder on startup.

The passphrase goes to age through a pseudo terminal, the only way age reads one: it is never put in argv or
the environment, never written to disk, and only kept in memory while the vault is unlocked, because locking
needs it to encrypt again. age is chosen over a LUKS container because it needs no root, losetup or cryptsetup.
"""
import atexit
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import time

from .files_store import Denied, FilesStore, NOTE_SUFFIX
from .preferences import PREFERENCES_DIR

BLOB = '.age'
CHECK = '.check'           # a small canary, so a wrong passphrase is caught even on an empty vault
OWNER = '.owner'           # pid for manual recovery
AGE_HINT = 'age is not installed, so the vault cannot be used. Install it with: sudo apt install age'


class VaultError(Exception):
    """The vault could not do what was asked. The message is fit to show."""


class AgeMissing(VaultError):
    pass


class WrongPassphrase(VaultError):
    pass


def default_vault_dir():
    return os.path.join(PREFERENCES_DIR, 'vault')


def runtime_dir():
    """Where plaintext may live: a RAM backed folder that a reboot clears."""
    return '/dev/shm'


def default_work_dir():
    return os.path.join(runtime_dir(), 'ops-vault-%d' % os.getuid())


def pty_age(argv, passphrase, timeout):
    """Run age on a pseudo terminal, answering each passphrase prompt. Returns (returncode, output text).

    Echo is switched off in the child before age starts, and the passphrase is scrubbed from the output in
    case anything echoes it anyway, so it can never show up in a message.
    """
    import pty
    import select
    import signal
    import termios

    pid, fd = pty.fork()
    if pid == 0:   # child
        try:
            attrs = termios.tcgetattr(0)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(0, termios.TCSANOW, attrs)
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)
    secret = passphrase.encode('utf-8') + b'\n'
    out, pending = b'', b''
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                os.kill(pid, signal.SIGKILL)
                break
            ready, _, _ = select.select([fd], [], [], min(left, 0.5))
            if not ready:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:      # EIO: the child closed the terminal
                break
            if not chunk:
                break
            out += chunk
            pending += chunk
            tail = pending.rstrip().lower()
            if b'passphrase' in tail and tail.endswith(b':'):
                os.write(fd, secret)
                pending = b''
    finally:
        _, status = os.waitpid(pid, 0)
        os.close(fd)
    text = out.replace(passphrase.encode('utf-8'), b'***').decode('utf-8', 'replace')
    if timed_out:
        return 124, text + '\nage timed out'
    return (os.waitstatus_to_exitcode(status), text)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


class Vault:
    def __init__(self, vault_dir=None, work_dir=None, runner=pty_age, which=shutil.which,
                 run=subprocess.run, register_atexit=True):
        self.vault_dir = vault_dir or default_vault_dir()
        self.work_dir = work_dir or default_work_dir()
        self._runner, self._which, self._run = runner, which, run
        self._pass = None
        self._hashes = {}
        self._cleanup_pending = False
        if register_atexit:
            atexit.register(self.close)

    # ---- state
    @property
    def unlocked(self):
        return self._pass is not None

    def age_ready(self):
        return bool(self._which('age'))

    def blobs(self):
        try:
            names = os.listdir(self.vault_dir)
        except OSError:
            return []
        return sorted(n[:-len(BLOB)] for n in names
                      if n.endswith(BLOB) and not n.startswith('.') and len(n) > len(BLOB))

    def status(self):
        return {'unlocked': self.unlocked, 'age': self.age_ready(), 'files': len(self.blobs()),
                'path': self.work_dir if self.unlocked else self.vault_dir}

    # ---- age
    def _age(self, argv, size=0):
        if not self.age_ready():
            raise AgeMissing(AGE_HINT)
        timeout = 60 + size // (4 * 1024 * 1024)
        try:
            rc, text = self._runner(['age'] + argv, self._pass, timeout)
        except OSError as exc:
            raise VaultError('age could not be run: %s' % str(exc)[:60])
        if rc != 0:
            if 'incorrect passphrase' in text.lower() or 'no identity matched' in text.lower():
                raise WrongPassphrase('That passphrase does not open this vault.')
            last = [ln.strip() for ln in text.splitlines() if ln.strip()]
            raise VaultError('age failed: %s' % (last[-1][:80] if last else 'exit %d' % rc))

    def _encrypt(self, src, blob):
        fd, tmp = tempfile.mkstemp(dir=self.vault_dir)
        os.close(fd)
        try:
            self._age(['-p', '-o', tmp, src], os.path.getsize(src))
            os.chmod(tmp, 0o600)
            with open(tmp, 'rb') as stream:
                os.fsync(stream.fileno())
            os.replace(tmp, blob)
            fd = os.open(self.vault_dir, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _decrypt(self, blob, dst):
        self._age(['-d', '-o', dst, blob], os.path.getsize(blob))
        os.chmod(dst, 0o600)

    # ---- shredding
    def shred_file(self, path, expected=None):
        store = FilesStore(roots={'src': (os.path.dirname(path), 'Source', False)},
                           which=self._which, run=self._run)
        try:
            return store.shred('src', os.path.basename(path), with_note=False,
                               expected=expected)['overwritten']
        except Denied as exc:
            raise VaultError(str(exc)) from exc

    def _wipe_work(self):
        """Shred every plaintext file in the working folder and remove it."""
        if not os.path.isdir(self.work_dir) or os.path.islink(self.work_dir):
            return 0
        n = 0
        for here, dirs, files in os.walk(self.work_dir, topdown=False):
            for f in files:
                self.shred_file(os.path.join(here, f))
                n += 1
            for d in dirs:
                p = os.path.join(here, d)
                if os.path.islink(p):
                    os.unlink(p)
                else:
                    os.rmdir(p)
        os.rmdir(self.work_dir)
        return n

    # ---- unlock / lock
    def unlock(self, passphrase):
        """Decrypt the vault into the working folder. Raises WrongPassphrase, AgeMissing or VaultError."""
        if self.unlocked:
            return self.status()
        if not passphrase:
            raise VaultError('Type the passphrase first.')
        if not self.age_ready():
            raise AgeMissing(AGE_HINT)
        if not passphrase.isprintable() or len(passphrase.encode()) > 512:
            raise VaultError('Use a printable passphrase of at most 512 bytes.')
        if os.path.lexists(self.work_dir):
            raise VaultError('Vault open or unsaved files found. Check %s before reboot.' % self.work_dir)
        if os.path.islink(self.vault_dir):
            raise VaultError('The vault cannot be a link.')
        os.makedirs(self.vault_dir, mode=0o700, exist_ok=True)
        if os.stat(self.vault_dir).st_uid != os.getuid():
            raise VaultError('The vault belongs to another user.')
        os.chmod(self.vault_dir, 0o700)
        os.mkdir(self.work_dir, mode=0o700)
        os.chmod(self.work_dir, 0o700)
        with open(os.path.join(self.work_dir, OWNER), 'w') as fh:
            fh.write(str(os.getpid()))
        self._pass = passphrase
        self._hashes = {}
        try:
            check = os.path.join(self.vault_dir, CHECK + BLOB)
            probe = os.path.join(self.work_dir, CHECK)
            if os.path.exists(check):
                self._decrypt(check, probe)
            else:
                with open(probe, 'w') as fh:
                    fh.write('ops vault\n')
                if not self.blobs():
                    self._encrypt(probe, check)
            for name in self.blobs():
                dst = os.path.join(self.work_dir, name)
                self._decrypt(os.path.join(self.vault_dir, name + BLOB), dst)
                self._hashes[name] = _sha256(dst)
            if not os.path.exists(check):
                self._encrypt(probe, check)     # an older vault with files but no canary: add one now
        except BaseException:
            self._pass = None
            self._hashes = {}
            self._wipe_work()
            raise
        return self.status()

    def plaintext(self):
        """The plain files currently in the working folder (names)."""
        names = []
        for name in os.listdir(self.work_dir):
            if name in (OWNER, CHECK):
                continue
            info = os.lstat(os.path.join(self.work_dir, name))
            if name.startswith('.') or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise VaultError('Move hidden files, links and subfolders out before locking.')
            names.append(name)
        return sorted(names)

    def lock(self):
        """Encrypt what changed, drop blobs of deleted files, shred the plaintext. Returns a summary.

        If age fails the vault stays unlocked (nothing is shredded) and VaultError is raised, so no work is lost.
        """
        if not self.unlocked:
            return {'saved': 0, 'removed': 0, 'shredded': 0}
        if self._cleanup_pending:
            return self._finish_lock(0, 0)
        names = self.plaintext()
        saved = 0
        for name in names:
            p = os.path.join(self.work_dir, name)
            digest = _sha256(p)
            if self._hashes.get(name) != digest:
                self._encrypt(p, os.path.join(self.vault_dir, name + BLOB))
                if digest != _sha256(p):
                    raise VaultError('File changed during encryption. Stop recording and retry.')
                self._hashes[name] = digest
                saved += 1
        if names != self.plaintext() or any(
                self._hashes[n] != _sha256(os.path.join(self.work_dir, n)) for n in names):
            raise VaultError('Files changed while locking. Please retry.')
        removed = 0
        for name in set(self._hashes) - set(names):
            blob = os.path.join(self.vault_dir, name + BLOB)
            if os.path.exists(blob):
                os.unlink(blob)
                removed += 1
        self._hashes = {name: self._hashes[name] for name in names}
        self._cleanup_pending = True
        return self._finish_lock(saved, removed)

    def _finish_lock(self, saved, removed):
        # A failed cleanup can leave only some files. Never infer deletions on retry.
        # A user can edit the working folder outside the app between retries.
        # Never overwrite a saved blob with a partially shredded file either.
        for name in self.plaintext():
            if self._hashes.get(name) != _sha256(os.path.join(self.work_dir, name)):
                raise VaultError('Working files changed during cleanup. Move the changed files '
                                 'somewhere safe before retrying Lock.')
        count = self._wipe_work()
        self._cleanup_pending = False
        self._pass = None
        self._hashes = {}
        return {'saved': saved, 'removed': removed, 'shredded': count}

    def close(self):
        """Let atexit report a save failure and retain unsaved edits for recovery."""
        self.lock()

    # ---- moving files in
    def _free_name(self, name):
        stem, ext = os.path.splitext(name)
        taken = set(self.blobs()) | set(self.plaintext())
        n, out = 1, name
        while out in taken or out.startswith('.'):
            out = '%s-%d%s' % (stem.lstrip('.') or 'file', n, ext)
            n += 1
        return out

    def add(self, path):
        """Encrypt one file into the vault and shred the original. The vault must be unlocked."""
        if not self.unlocked:
            raise VaultError('Unlock the vault first.')
        if self._cleanup_pending:
            raise VaultError('Finish locking the vault first.')
        if os.path.islink(path) or not os.path.isfile(path) or os.lstat(path).st_nlink != 1:
            raise VaultError('Only a single file can be moved into the vault.')
        if os.path.lexists(path + NOTE_SUFFIX):
            raise VaultError('Save the attached field note separately before moving this file.')
        name = self._free_name(os.path.basename(path))
        original = os.lstat(path)
        dst = os.path.join(self.work_dir, name)
        blob = os.path.join(self.vault_dir, name + BLOB)
        with tempfile.TemporaryDirectory(dir=self.work_dir) as stage:
            snapshot = os.path.join(stage, 'snapshot')
            shutil.copyfile(path, snapshot)
            digest = _sha256(snapshot)
            self._encrypt(snapshot, blob)
            verified = os.path.join(stage, 'verified')
            self._decrypt(blob, verified)
            if _sha256(verified) != digest:
                raise VaultError('Verification failed. Original retained.')
            os.replace(verified, dst)
        self._hashes[name] = digest
        current = os.lstat(path)
        if (not os.path.samestat(original, current) or current.st_nlink != 1
                or original.st_mtime_ns != current.st_mtime_ns or _sha256(path) != digest):
            raise VaultError('Source changed. Encrypted snapshot saved and original retained.')
        overwritten = self.shred_file(path, original)
        return {'name': name, 'overwritten': overwritten}
