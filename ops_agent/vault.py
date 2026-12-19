"""An encrypted vault for captures and logs, kept with age and a passphrase.

The vault folder holds one <name>.age blob per file. Unlocking decrypts every blob into a private (0700)
working folder on tmpfs (XDG_RUNTIME_DIR, else /dev/shm), so plaintext never lands on the SD card. Locking
re-encrypts the files that are new or changed, removes the blobs of files deleted while unlocked, then shreds
and removes the plaintext. add() encrypts a capture or log into the vault and shreds the original.

Locked when the app closes: an atexit hook locks the vault, and if the app died without running it, the next
start sweeps the stale plaintext left in the working folder (that working folder is on tmpfs, so a reboot
clears it too). A file changed after the last lock and not yet re-encrypted is lost in that case; the vault
copy from the last lock is kept.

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

from .files_store import _overwrite
from .preferences import PREFERENCES_DIR

BLOB = '.age'
CHECK = '.check'           # a small canary, so a wrong passphrase is caught even on an empty vault
OWNER = '.owner'           # pid of the process with the vault unlocked, for the stale sweep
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
    for d in (os.environ.get('XDG_RUNTIME_DIR'), '/dev/shm'):
        if d and os.path.isdir(d) and os.access(d, os.W_OK):
            return d
    return tempfile.gettempdir()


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


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Vault:
    def __init__(self, vault_dir=None, work_dir=None, runner=pty_age, which=shutil.which,
                 run=subprocess.run, register_atexit=True):
        self.vault_dir = vault_dir or default_vault_dir()
        self.work_dir = work_dir or default_work_dir()
        self._runner, self._which, self._run = runner, which, run
        self._pass = None
        self._hashes = {}
        self.swept = self.sweep_stale()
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
        tmp = blob + '.part'
        try:
            self._age(['-p', '-o', tmp, src], os.path.getsize(src))
            os.chmod(tmp, 0o600)
            os.replace(tmp, blob)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _decrypt(self, blob, dst):
        self._age(['-d', '-o', dst, blob], os.path.getsize(blob))
        os.chmod(dst, 0o600)

    # ---- shredding
    def shred_file(self, path):
        """Overwrite then unlink one file; True if it was overwritten first. Not a forensic wipe on flash."""
        if not os.path.lexists(path):
            return True
        if os.path.islink(path) or not os.path.isfile(path):
            os.unlink(path)
            return False
        size = os.path.getsize(path)
        if self._which('shred'):
            try:
                r = self._run(['shred', '-u', '-n', '1', '--', path], capture_output=True,
                              timeout=120 + size // (2 * 1024 * 1024), check=False)
                if r.returncode == 0 and not os.path.exists(path):
                    return True
            except (subprocess.TimeoutExpired, OSError):
                pass
        done = _overwrite(path, size)
        os.unlink(path)
        return done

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

    def sweep_stale(self):
        """At start: shred plaintext a crashed app left behind, unless a live app still has it unlocked."""
        owner = os.path.join(self.work_dir, OWNER)
        if not os.path.isdir(self.work_dir):
            return 0
        try:
            with open(owner) as fh:
                pid = int(fh.read().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid and pid != os.getpid() and _alive(pid):
            return 0
        return self._wipe_work()

    # ---- unlock / lock
    def unlock(self, passphrase):
        """Decrypt the vault into the working folder. Raises WrongPassphrase, AgeMissing or VaultError."""
        if self.unlocked:
            return self.status()
        if not passphrase:
            raise VaultError('Type the passphrase first.')
        if not self.age_ready():
            raise AgeMissing(AGE_HINT)
        if os.path.isdir(self.work_dir):
            if self.sweep_stale() == 0 and os.path.isdir(self.work_dir):
                raise VaultError('The vault is already open in another running copy of the app.')
        os.makedirs(self.vault_dir, mode=0o700, exist_ok=True)
        os.makedirs(self.work_dir, mode=0o700)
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
        try:
            return sorted(n for n in os.listdir(self.work_dir) if not n.startswith('.')
                          and stat.S_ISREG(os.lstat(os.path.join(self.work_dir, n)).st_mode))
        except OSError:
            return []

    def lock(self):
        """Encrypt what changed, drop blobs of deleted files, shred the plaintext. Returns a summary.

        If age fails the vault stays unlocked (nothing is shredded) and VaultError is raised, so no work is lost.
        """
        if not self.unlocked:
            return {'saved': 0, 'removed': 0, 'shredded': 0}
        names = self.plaintext()
        saved = 0
        for name in names:
            p = os.path.join(self.work_dir, name)
            if self._hashes.get(name) != _sha256(p):
                self._encrypt(p, os.path.join(self.vault_dir, name + BLOB))
                self._hashes[name] = _sha256(p)
                saved += 1
        removed = 0
        for name in set(self._hashes) - set(names):
            blob = os.path.join(self.vault_dir, name + BLOB)
            if os.path.exists(blob):
                os.unlink(blob)
                removed += 1
        self._pass = None
        self._hashes = {}
        return {'saved': saved, 'removed': removed, 'shredded': self._wipe_work()}

    def close(self):
        """The atexit hook: lock, and if that fails still shred the plaintext so nothing stays readable."""
        if not self.unlocked:
            return
        try:
            self.lock()
        except Exception:
            self._pass = None
            self._hashes = {}
            self._wipe_work()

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
        if os.path.islink(path) or not os.path.isfile(path):
            raise VaultError('Only a single file can be moved into the vault.')
        name = self._free_name(os.path.basename(path))
        self._encrypt(path, os.path.join(self.vault_dir, name + BLOB))
        dst = os.path.join(self.work_dir, name)
        shutil.copyfile(path, dst)
        os.chmod(dst, 0o600)
        self._hashes[name] = _sha256(dst)
        overwritten = self.shred_file(path)
        return {'name': name, 'overwritten': overwritten}
