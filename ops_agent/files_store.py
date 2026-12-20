# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Files and notes backend: the operator's own captures and notes, with one shared path guard and safe delete.

Ported from Spectral's digifiles.py (safe_path, listing, summary, read_text, clean_note_name, write_note, shred)
and adapted to our folders: the SDR recorder, satellite passes, rtl_433 sensors, Flock sightings, sub-GHz
captures and a notes folder. Field notes can sit next to a capture as <capture>.note.txt.

Every path is resolved (symlinks included) and checked to be inside one of the roots before anything is
opened, written or deleted. A name with .. in it, an absolute path, a NUL byte or a link pointing out is refused.

ON DELETION, PLAINLY: shred overwrites a file's blocks and then unlinks it. On an SD card or other flash that
does NOT guarantee the data is gone: wear levelling and copy on write can keep old blocks the filesystem cannot
reach. "Overwritten and deleted" is hygiene, not a forensic wipe. For data that must not be recoverable, keep it
in the encrypted vault from the start.
"""
import ntpath
import os
import re
import shutil
import stat
import subprocess
import time

from .persistence import atomic_write_text
from .preferences import PREFERENCES_DIR

MAX_LIST = 400
MAX_NOTE = 64 * 1024
TEXT_EXT = {'.txt', '.md', '.json', '.csv', '.log', '.cfg', '.ini', '.jsonl'}
SHRED_PASSES = 1
NOTE_SUFFIX = '.note.txt'
VAULT_KEY = 'vault'
FLASH_WARNING = ('On flash this is hygiene, not a forensic wipe: the card may keep old blocks the filesystem '
                 'cannot reach. Use the vault for real protection.')


def default_roots():
    """name -> (path, what it holds, may notes be written here)."""
    home = os.path.expanduser('~')
    return {
        'recordings': (os.path.join(PREFERENCES_DIR, 'recordings'), 'SDR recordings: sound and raw I/Q', False),
        'satpass': (os.path.join(PREFERENCES_DIR, 'satpass'), 'Satellite passes and images', False),
        'sensors': (os.path.join(PREFERENCES_DIR, 'sensors433'), 'rtl_433 sensor logs', False),
        'flock': (os.path.join(PREFERENCES_DIR, 'flock'), 'Flock camera sightings: when and where', False),
        'subghz': (os.environ.get('OPS_SUBGHZ_DIR') or os.path.join(home, 'Recordings', 'SubGHz'),
                   'Sub-GHz survey captures', False),
        'notes': (os.path.join(PREFERENCES_DIR, 'notes'), 'Notes written here', True),
    }


class Denied(Exception):
    """A path outside the roots, or a request that will not be served. Nothing is touched."""


class FilesStore:
    def __init__(self, roots=None, run=subprocess.run, which=shutil.which):
        self.roots = dict(roots or default_roots())
        self._run, self._which = run, which

    def register_vault(self, path):
        """Show the unlocked vault's working folder as the 'Vault' root (notes may be written there)."""
        self.roots[VAULT_KEY] = (path, 'Vault (unlocked)', True)

    def unregister_vault(self):
        self.roots.pop(VAULT_KEY, None)

    def root_of(self, key):
        r = self.roots.get(str(key or ''))
        if not r:
            raise Denied('there is no such folder here')
        return r

    def safe_path(self, key, name):
        """The real path of name inside root key, or Denied. Symlinks are resolved before the check."""
        base = os.path.realpath(self.root_of(key)[0])
        n = str(name or '')
        if not n or ntpath.splitdrive(n)[0] or n in ('.', '..') or n.startswith(('/', '\\')) or '\x00' in n:
            raise Denied('that is not a file name')
        if '..' in re.split(r'[\\/]', n):
            raise Denied('that file is outside the folders this screen can reach')
        p = os.path.realpath(os.path.join(base, n))
        if p == base or not p.startswith(base + os.sep) or p != os.path.abspath(os.path.join(base, n)):
            raise Denied('that file is outside the folders this screen can reach')
        return p

    def listing(self, key, limit=MAX_LIST):
        """A folder's contents, newest first. Field notes are shown against their capture, not listed."""
        base = self.root_of(key)[0]
        try:
            names = os.listdir(base)
        except OSError:
            return []
        out = []
        for n in names:
            if n.startswith('.') or n.endswith(NOTE_SUFFIX) and n[:-len(NOTE_SUFFIX)] in names:
                continue
            try:
                p = self.safe_path(key, n)
                st = os.stat(p)
            except (Denied, OSError):
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            out.append({'name': n, 'dir': is_dir, 'bytes': 0 if is_dir else st.st_size, 'mtime': st.st_mtime,
                        'text': os.path.splitext(n)[1].lower() in TEXT_EXT,
                        'note': (n + NOTE_SUFFIX) in names})
        out.sort(key=lambda e: (-e['mtime'], e['name']))
        return out[:int(limit)]

    def recordings(self, now=None):
        """The SDR recordings catalogue, newest first: the one shared source for the Media tab's
        player and the Files tab's browser. It delegates to the recorder's reader over this store's
        own recordings root, so the rich per capture metadata (kind, frequency, length, sidecar
        state) is parsed in exactly one place and both tabs see the very same captures. Returns []
        when the recorder cannot be imported, so a build without it still loads.
        """
        try:
            from ops_agent import recorder
        except Exception:
            return []
        return recorder.list_recordings(self.root_of('recordings')[0], now=now)

    def recording_path(self, path):
        """The real path of a recording, checked to be inside this store's recordings root, or Denied.

        Media hands back a full path from the catalogue rather than a bare name, so this is the guard
        for recording file management, mirroring safe_path for the name based folders.
        """
        base = os.path.realpath(self.root_of('recordings')[0])
        supplied = str(path or '')
        if not supplied or '\x00' in supplied:
            raise Denied('invalid recording name')
        parent, name = os.path.split(supplied)
        p = os.path.realpath(supplied)
        if p == base or os.path.realpath(parent) != base or p != os.path.join(base, name) or os.path.islink(supplied):
            raise Denied('that file is outside the recordings folder')
        return p

    def recover_recording(self, path):
        """Only finalise a stale I/Q file while no writer owns it."""
        import fcntl
        from ops_agent import recorder

        path = self.recording_path(path)
        if not path.lower().endswith(recorder.IQ_EXT):
            raise Denied("Select an interrupted I/Q recording.")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Denied("This recording is still in use.") from exc
            current = os.fstat(fd)
            if (not stat.S_ISREG(current.st_mode) or not os.path.samestat(current, os.lstat(path))
                    or time.time() - current.st_mtime <= recorder.INTERRUPTED_AFTER_S):
                raise Denied("The recording changed recently. Refresh and try again.")
            if recorder.read_sidecar(path).get("complete"):
                raise Denied("This recording is already complete.")
            return recorder.recover(path)
        finally:
            os.close(fd)

    def delete_recording(self, path):
        """Remove one recording and its sidecar through the recorder, once the path is confirmed to be
        inside the recordings root. This is the shared delete, so removing a capture in the Media tab
        and removing it in the Files tab take the same route and the other tab reflects it at once.
        """
        p = self.recording_path(path)
        from ops_agent import recorder
        return recorder.delete_recording(p)

    def summary(self):
        out = []
        for key, (path, what, writable) in self.roots.items():
            n = total = 0
            try:
                for e in os.scandir(path):
                    if e.name.startswith('.'):
                        continue
                    n += 1
                    try:
                        total += 0 if e.is_dir() else e.stat().st_size
                    except OSError:
                        pass
            except OSError:
                pass
            out.append({'key': key, 'what': what, 'files': n, 'bytes': total, 'writable': writable,
                        'there': os.path.isdir(path)})
        return out

    def read_text(self, key, name, limit=MAX_NOTE):
        p = self.safe_path(key, name)
        if not os.path.isfile(p):
            raise Denied('choose a regular file')
        if os.path.splitext(p)[1].lower() not in TEXT_EXT:
            raise Denied('that is not a text file')
        try:
            if os.path.getsize(p) > limit:
                raise Denied('that file is too big to show here')
            with open(p, encoding='utf-8', errors='replace') as fh:
                return fh.read(limit)
        except OSError as exc:
            raise Denied('it could not be read: %s' % str(exc)[:60])

    def write_note(self, name, text):
        """Write a note into the notes folder (atomic, private, size capped)."""
        body = self._body(text)
        self.safe_path('notes', name or 'note')
        p = self.safe_path('notes', clean_note_name(name))
        if os.path.lexists(p):
            raise Denied('a note with that name already exists')
        atomic_write_text(p, body, mode=0o600)
        return os.path.basename(p)

    def write_field_note(self, key, capture, text):
        """A field note next to a capture: <capture>.note.txt in the same folder."""
        body = self._body(text)
        cap = self.safe_path(key, capture)
        if not os.path.isfile(cap):
            raise Denied('there is no such capture')
        p = self.safe_path(key, os.path.relpath(cap, os.path.realpath(self.root_of(key)[0])) + NOTE_SUFFIX)
        atomic_write_text(p, body, mode=0o600)
        return os.path.basename(p)

    def read_field_note(self, key, capture):
        p = self.safe_path(key, str(capture) + NOTE_SUFFIX)
        if not os.path.isfile(p):
            return ''
        return self.read_text(key, str(capture) + NOTE_SUFFIX)

    @staticmethod
    def _body(text):
        body = str(text or '')
        if len(body.encode('utf-8')) > MAX_NOTE:
            raise Denied('that note is too long')
        return body

    def shred(self, key, name, with_note=True, expected=None):
        """Overwrite and delete one file (and its field note). Not a forensic wipe on flash."""
        p = self.safe_path(key, name)
        if os.path.isdir(p):
            raise Denied('this removes files, not folders')
        if not os.path.isfile(p):
            raise Denied('that file is already gone')
        if os.stat(p).st_nlink != 1:
            raise Denied('cannot overwrite a file with multiple links')
        field = None
        if with_note and not name.endswith(NOTE_SUFFIX) and os.path.lexists(p + NOTE_SUFFIX):
            field = self.safe_path(key, name + NOTE_SUFFIX)
            if not os.path.isfile(field) or os.stat(field).st_nlink != 1:
                raise Denied('the field note is not a private regular file')
        original = os.stat(p, follow_symlinks=False)
        size = original.st_size
        overwritten = False
        try:
            fd = os.open(p, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            raise Denied('could not open for overwrite: %s' % exc)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(original, opened):
                raise Denied('the file changed before deletion')
            if expected is not None and (not os.path.samestat(expected, opened)
                                         or expected.st_ctime_ns != opened.st_ctime_ns):
                raise Denied('the file changed after encryption')
            if self._which('shred'):
                # Shred the already checked descriptor. Only unlink a name we still recognise.
                try:
                    result = self._run(['shred', '-n', str(SHRED_PASSES), '--', '/proc/self/fd/%d' % fd],
                                       capture_output=True, pass_fds=(fd,), timeout=120 + size // (2 * 1024 * 1024),
                                       check=False)
                    overwritten = result.returncode == 0
                except (subprocess.TimeoutExpired, OSError):
                    pass
            if not overwritten:
                overwritten = _overwrite(fd, size)
            if not os.path.samestat(opened, os.stat(p, follow_symlinks=False)):
                raise Denied('the file changed during deletion')
            os.unlink(p)
        except OSError as exc:
            raise Denied('it could not be removed: %s' % str(exc)[:60])
        finally:
            os.close(fd)
        result = {'name': os.path.basename(p), 'bytes': size, 'overwritten': overwritten,
                  'note': ('overwritten and deleted. ' if overwritten else
                           'deleted, but it could NOT be overwritten first. ') + FLASH_WARNING}
        if field:
            try:
                removed = self.shred(key, name + NOTE_SUFFIX, with_note=False)
            except (Denied, OSError) as exc:
                result['note'] += ' The field note could not be removed: %s' % exc
            else:
                result['field_note'] = removed['name']
                if not removed['overwritten']:
                    result['note'] += ' The field note was deleted without an overwrite.'
        return result


def _overwrite(fd, size):
    """Overwrite the already checked descriptor and flush before unlinking."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        left = size
        while left > 0:
            n = min(left, 1024 * 1024)
            written = os.write(fd, os.urandom(n))
            if written <= 0:
                return False
            left -= written
        os.fsync(fd)
        return True
    except OSError:
        return False


def clean_note_name(name):
    n = re.sub(r'\s+', '-', str(name or '').strip())
    n = re.sub(r'[^A-Za-z0-9._-]+', '', n).strip('.-')[:60]
    if not n:
        n = time.strftime('note-%Y%m%d-%H%M%S')
    return n if n.lower().endswith(('.txt', '.md')) else n + '.txt'
