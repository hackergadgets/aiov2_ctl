"""Tests for ops_agent.vault with a fake age runner, and the Files tab's vault helpers (no Qt)."""
import hashlib
import os
import stat
import sys

import pytest

from ops_agent import vault as vault_mod
from ops_agent.files_store import VAULT_KEY, FilesStore
from ops_agent.vault import AgeMissing, Vault, VaultError, WrongPassphrase
from ops_gui import files_panel


class FakeAge:
    """Stands in for age: 'encrypts' by XOR with a key from the passphrase, keeps a tag to spot a wrong one."""

    def __init__(self):
        self.calls = []

    @staticmethod
    def _key(passphrase):
        return hashlib.sha256(passphrase.encode()).digest()

    def __call__(self, argv, passphrase, timeout):
        self.calls.append(list(argv))
        assert argv[0] == 'age' and passphrase not in argv
        out, src = argv[argv.index('-o') + 1], argv[-1]
        key = self._key(passphrase)
        data = open(src, 'rb').read()
        if '-p' in argv:
            body = bytes(b ^ key[i % 32] for i, b in enumerate(data))
            open(out, 'wb').write(b'FAKEAGE' + key[:8] + body)
            return 0, 'Enter passphrase:\r\nConfirm passphrase:\r\n'
        if data[7:15] != key[:8]:
            return 1, 'Enter passphrase:\r\nage: error: incorrect passphrase\r\n'
        body = data[15:]
        open(out, 'wb').write(bytes(b ^ key[i % 32] for i, b in enumerate(body)))
        return 0, 'Enter passphrase:\r\n'


@pytest.fixture
def fake():
    return FakeAge()


@pytest.fixture
def make(tmp_path, fake):
    def build(which=lambda n: '/usr/bin/age' if n == 'age' else None):
        return Vault(str(tmp_path / 'vault'), str(tmp_path / 'run' / 'work'), runner=fake, which=which,
                     register_atexit=False)
    (tmp_path / 'run').mkdir()
    return build


def test_round_trip_and_lock_shreds_plaintext(tmp_path, make):
    v = make()
    v.unlock('pw')
    assert stat.S_IMODE(os.stat(v.work_dir).st_mode) == 0o700
    (tmp_path / 'run' / 'work' / 'log.txt').write_text('secret field log')
    done = v.lock()
    assert done['saved'] == 1 and not v.unlocked
    assert not os.path.exists(v.work_dir)
    blob = (tmp_path / 'vault' / 'log.txt.age').read_bytes()
    assert b'secret field log' not in blob
    v.unlock('pw')
    assert open(os.path.join(v.work_dir, 'log.txt')).read() == 'secret field log'
    assert v.lock()['saved'] == 0        # unchanged files are not encrypted again


def test_changed_and_deleted_files(tmp_path, make):
    v = make()
    v.unlock('pw')
    (tmp_path / 'run' / 'work' / 'a.txt').write_text('one')
    (tmp_path / 'run' / 'work' / 'b.txt').write_text('two')
    v.lock()
    v.unlock('pw')
    (tmp_path / 'run' / 'work' / 'a.txt').write_text('changed')
    os.unlink(tmp_path / 'run' / 'work' / 'b.txt')
    done = v.lock()
    assert done['saved'] == 1 and done['removed'] == 1
    assert v.blobs() == ['a.txt']
    v.unlock('pw')
    assert open(os.path.join(v.work_dir, 'a.txt')).read() == 'changed'


def test_wrong_passphrase_leaves_no_plaintext(tmp_path, make):
    v = make()
    v.unlock('right')
    (tmp_path / 'run' / 'work' / 'x.txt').write_text('x')
    v.lock()
    with pytest.raises(WrongPassphrase):
        v.unlock('wrong')
    assert not v.unlocked and not os.path.exists(v.work_dir)


def test_wrong_passphrase_caught_on_empty_vault(make):
    v = make()
    v.unlock('right')
    v.lock()
    with pytest.raises(WrongPassphrase):
        v.unlock('wrong')


def test_age_missing(make):
    v = make(which=lambda n: None)
    assert v.status()['age'] is False
    with pytest.raises(AgeMissing) as exc:
        v.unlock('pw')
    assert 'apt install age' in str(exc.value)
    vs, unlocked = files_panel.vault_state(v)
    assert 'install age' in vs and not unlocked


def test_atexit_close_locks(tmp_path, make):
    v = make()
    v.unlock('pw')
    (tmp_path / 'run' / 'work' / 'c.txt').write_text('c')
    v.close()
    assert not v.unlocked and not os.path.exists(v.work_dir)
    assert v.blobs() == ['c.txt']


def test_close_preserves_unsaved_when_age_fails(tmp_path, make, fake):
    v = make()
    v.unlock('pw')
    (tmp_path / 'run' / 'work' / 'c.txt').write_text('c')
    v._runner = lambda argv, p, t: (1, 'age: error: disk full')
    with pytest.raises(VaultError):
        v.lock()
    assert v.unlocked                    # a plain lock keeps the work when age fails
    with pytest.raises(VaultError):
        v.close()
    assert v.unlocked and (tmp_path / "run/work/c.txt").read_text() == "c"


def test_atexit_registered(tmp_path, fake, monkeypatch):
    seen = []
    monkeypatch.setattr(vault_mod.atexit, 'register', seen.append)
    v = Vault(str(tmp_path / 'v'), str(tmp_path / 'w'), runner=fake, which=lambda n: None)
    assert seen == [v.close]


def test_stale_recovery_at_start(tmp_path, fake):
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'left.iq').write_bytes(b'plain')
    (work / '.owner').write_text('999999999')          # a process that no longer exists
    v = Vault(str(tmp_path / 'v'), str(work), runner=fake, register_atexit=False)
    assert (work / "left.iq").read_bytes() == b"plain"


def test_stale_sweep_spares_a_live_owner(tmp_path, fake):
    work = tmp_path / 'work'
    work.mkdir()
    (work / 'open.iq').write_bytes(b'plain')
    (work / '.owner').write_text(str(os.getppid()))
    v = Vault(str(tmp_path / 'v'), str(work), runner=fake, register_atexit=False,
              which=lambda n: '/usr/bin/age' if n == 'age' else None)
    assert (work / 'open.iq').exists()
    with pytest.raises(VaultError):
        v.unlock('pw')


def test_add_encrypts_and_shreds_original(tmp_path, make):
    v = make()
    with pytest.raises(VaultError):
        v.add(str(tmp_path / 'nothing'))
    v.unlock('pw')
    cap = tmp_path / 'capture.iq'
    cap.write_bytes(b'IQIQ')
    r = v.add(str(cap))
    assert r['name'] == 'capture.iq' and not cap.exists()
    cap.write_bytes(b'second')
    assert v.add(str(cap))['name'] == 'capture-1.iq'
    assert v.lock()['saved'] == 0        # already encrypted when it was added
    v.unlock('pw')
    assert open(os.path.join(v.work_dir, 'capture.iq'), 'rb').read() == b'IQIQ'


def test_panel_helpers_register_vault_root(tmp_path, make):
    rec = tmp_path / 'recordings'
    rec.mkdir()
    (rec / 'pass.wav').write_bytes(b'RIFF')
    store = FilesStore(roots={'recordings': (str(rec), 'SDR recordings', False)})
    v = make()
    ok, msg = files_panel.move_to_vault(v, store, 'recordings', 'pass.wav')
    assert not ok and 'Unlock' in msg
    ok, msg = files_panel.unlock_vault(v, store, '')
    assert not ok
    ok, msg = files_panel.unlock_vault(v, store, 'pw')
    assert ok and VAULT_KEY in store.roots
    assert files_panel.vault_state(v) == ('Vault unlocked, 0 files', True)
    ok, msg = files_panel.move_to_vault(v, store, 'recordings', 'pass.wav')
    assert ok and not (rec / 'pass.wav').exists()
    assert [r['name'] for r in files_panel.file_rows(store, VAULT_KEY)] == ['pass.wav']
    ok, _ = files_panel.move_to_vault(v, store, VAULT_KEY, 'pass.wav')
    assert not ok
    ok, msg = files_panel.lock_vault(v, store)
    assert ok and VAULT_KEY not in store.roots
    assert files_panel.vault_state(v) == ('Vault locked, 1 file', False)


def test_pty_age_answers_prompt_without_argv(tmp_path):
    """The real pty runner against a stand-in age that reads its passphrase from the terminal."""
    script = tmp_path / 'age'
    script.write_text('#!%s\nimport sys\nsys.stdout.write("Enter passphrase: "); sys.stdout.flush()\n'
                      'p = sys.stdin.readline().strip()\n'
                      'if p != "s3cret":\n    print("age: error: incorrect passphrase"); sys.exit(1)\n'
                      'open(sys.argv[-1], "w").write("ok")\n' % sys.executable)
    script.chmod(0o755)
    rc, text = vault_mod.pty_age([str(script), str(tmp_path / 'out')], 's3cret', 10)
    assert rc == 0 and (tmp_path / 'out').read_text() == 'ok' and 's3cret' not in text
    rc, text = vault_mod.pty_age([str(script), str(tmp_path / 'out')], 'nope', 10)
    assert rc == 1 and 'incorrect passphrase' in text and 'nope' not in text


def test_second_panel_cannot_wipe_live_work(tmp_path, make):
    v = make()
    v.unlock('pw')
    path = tmp_path / 'run/work/new.txt'
    path.write_text('keep')
    with pytest.raises(VaultError):
        make().unlock('pw')
    assert path.read_text() == 'keep'


def test_links_are_never_shredded(tmp_path, make):
    v = make()
    v.unlock('pw')
    src = tmp_path / 'outside'
    src.write_text('keep')
    linked = tmp_path / 'run/work/link'
    os.link(src, linked)
    with pytest.raises(VaultError):
        v.add(str(src))
    with pytest.raises(VaultError):
        v.lock()
    assert src.read_text() == 'keep'


def test_missing_work_folder_never_deletes_blobs(tmp_path, make):
    v = make()
    v.unlock('pw')
    src = tmp_path / 'cap'
    src.write_text('keep')
    v.add(str(src))
    os.rename(v.work_dir, tmp_path / 'elsewhere')
    with pytest.raises(OSError):
        v.lock()
    assert v.blobs() == ['cap']


def test_recording_changed_during_import(tmp_path, make, fake):
    v = make()
    v.unlock('pw')
    src = tmp_path / 'cap'
    src.write_text('initial')

    def writing(*args):
        src.write_text('still recording')
        return fake(*args)

    v._runner = writing
    with pytest.raises(VaultError, match='retained'):
        v.add(str(src))
    assert src.read_text() == 'still recording'


def test_files_exit_guard(tmp_path, make, monkeypatch):
    widgets = pytest.importorskip('PyQt6.QtWidgets')
    app = widgets.QApplication.instance() or widgets.QApplication([])
    vault = make()
    monkeypatch.setattr(files_panel, 'Vault', lambda: vault)
    monkeypatch.setattr(widgets.QMessageBox, 'warning', lambda *args: None)
    panel, _, stop = files_panel.build_panel(None, None)
    vault.unlock('pw')
    path = tmp_path / 'run/work/field.txt'
    path.write_text('keep')
    age = vault._runner
    vault._runner = lambda *args: (1, 'disk full')
    assert not panel.lock_for_exit()
    assert vault.unlocked and path.read_text() == 'keep'
    vault._runner = age
    assert panel.lock_for_exit() and not vault.unlocked
    assert not path.exists()
    stop()
    panel.deleteLater()
    app.processEvents()


def test_partial_cleanup_never_deletes_saved_data(tmp_path, make, monkeypatch):
    v = make()
    v.unlock('pw')
    first = tmp_path / 'run/work/first'
    first.write_bytes(b'saved')

    def interrupted():
        first.unlink()
        raise OSError('interrupted')

    with monkeypatch.context() as m:
        m.setattr(v, '_wipe_work', interrupted)
        with pytest.raises(OSError):
            v.lock()
    assert v.unlocked
    v.lock()
    v.unlock('pw')
    assert first.read_bytes() == b'saved'


@pytest.mark.parametrize("entry", ["first", "new", "deleted"])
def test_interrupted_cleanup_retains_late_edits(tmp_path, make, monkeypatch, entry):
    v = make()
    v.unlock('pw')
    folder = tmp_path / 'run/work'
    (folder / 'deleted').write_bytes(b'old')
    v.lock()
    v.unlock('pw')
    (folder / 'deleted').unlink()
    (folder / 'first').write_bytes(b'saved')

    def interrupted():
        raise OSError('interrupted')

    with monkeypatch.context() as m:
        m.setattr(v, '_wipe_work', interrupted)
        with pytest.raises(OSError):
            v.lock()
    path = folder / entry
    content = b'old' if entry == 'deleted' else b'late change'
    path.write_bytes(content)
    from ops_agent.vault import VaultError
    with pytest.raises(VaultError, match='Working files changed'):
        v.lock()
    assert path.read_bytes() == content and v.unlocked
    path.rename(tmp_path / 'rescued')
    v.lock()
    v.unlock('pw')
    assert (folder / 'first').read_bytes() == b'saved'
    assert not (folder / 'deleted').exists()
    v.lock()
