import json

import pytest

from ops_agent import favourites as fav


def sample():
    return fav.valid({'groups': [{'id': 'fav', 'name': 'Mine', 'items': [
        {'n': 'Local', 'f': 99000000, 'm': 'wfm'}]}]})


@pytest.mark.parametrize('damage', [b'{', b'{}', b'\xff', b'[' * 5000])
def test_recovery_does_not_rewrite_on_read(tmp_path, damage, caplog):
    path = tmp_path / 'favourites.json'
    saved = fav.save(sample(), path)
    backup = tmp_path / 'favourites.json.bak'
    assert backup.stat().st_mode & 0o777 == 0o600
    path.write_bytes(damage)
    assert fav.load(path) == saved
    assert 'recovery copy' in caplog.text
    assert path.read_bytes() == damage
    fav.save(saved, path)
    assert (tmp_path / 'favourites.json.corrupt').read_bytes() == damage
    assert fav.load(path) == saved


def test_salvage_does_not_migrate_or_overwrite(tmp_path, monkeypatch, caplog):
    path = tmp_path / 'favourites.json'
    monkeypatch.setattr(fav, 'FAVOURITES_PATH', path)
    monkeypatch.setattr(fav, 'migrate_legacy', lambda *_: pytest.fail('automatic migration'))
    damaged = sample()
    damaged['groups'].append({'items': 1})
    original = json.dumps(damaged)
    path.write_text(original)
    assert fav.load() == sample()
    assert 'Skipped invalid' in caplog.text
    assert path.read_text() == original


def test_no_recovery_copy_leaves_damage_intact(tmp_path):
    path = tmp_path / 'favourites.json'
    path.write_bytes(b'{')
    assert fav.load(path, home=tmp_path)['groups']
    assert path.read_bytes() == b'{'
    assert not (tmp_path / 'favourites.json.bak').exists()


def test_failed_save_keeps_revision_and_original(tmp_path, monkeypatch):
    path = tmp_path / 'favourites.json'
    original = fav.save(sample(), path)
    before = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError('full')

    monkeypatch.setattr(fav, 'atomic_write_text', fail)
    with pytest.raises(OSError):
        fav.save(original, path)
    assert original == json.loads(before)
    assert path.read_bytes() == before


def test_cannot_archive_damage_aborts_replacement(tmp_path):
    path = tmp_path / 'favourites.json'
    path.write_bytes(b'{')
    (tmp_path / 'favourites.json.corrupt').mkdir()
    doc = sample()
    with pytest.raises(OSError):
        fav.save(doc, path)
    assert doc == sample()
    assert path.read_bytes() == b'{'


def test_backup_failure_reports_success_of_primary_only(tmp_path, caplog):
    path = tmp_path / 'favourites.json'
    (tmp_path / 'favourites.json.bak').mkdir()
    doc = fav.save(sample(), path)
    assert fav.load(path) == doc
    assert 'could not refresh' in caplog.text


def test_stale_edit_cannot_replace_saved_place_or_backup(tmp_path):
    path = tmp_path / 'favourites.json'
    first = fav.save(sample(), path)
    stale = fav.load(path)
    fav.group(first, 'fav')['items'].append(fav.place('Camp', 52, 0))
    fav.save(first, path)
    latest = path.read_bytes()
    with pytest.raises(OSError, match='changed elsewhere'):
        fav.save(stale, path)
    assert path.read_bytes() == (tmp_path / 'favourites.json.bak').read_bytes() == latest
    assert stale['seq'] < first['seq']


def test_mixed_list_edits_and_radio_replacement_preserve_places(tmp_path):
    path = tmp_path / 'favourites.json'
    doc = sample()
    camp = fav.place('', 52, 0)
    fav.group(doc, 'fav')['items'].append(camp)
    assert fav.change(doc, 'add', {'g': 'fav', 'f': 101000000, 'm': 'wfm'})[0]
    fav.set_fm_presets(doc, [])
    assert fav.change(doc, 'move_to', {'g': 'fav', 'i': 1, 'to': 'fm'})[0]
    assert fav.fm_presets(doc) == []
    fav.set_fm_presets(doc, [{'f': 100000000}])
    saved = fav.save(doc, path)
    assert fav.places(fav.load(path)) == [camp]
    assert not fav.change(saved, 'set', {'g': 'fm', 'i': 1})[0]
    assert fav.change(saved, 'delete', {'g': 'fm', 'i': 1})[0]


def test_stale_edit_cannot_replace_newer_recovery_copy(tmp_path):
    path = tmp_path / 'favourites.json'
    latest = fav.save(sample(), path)
    stale = fav.load(path)
    fav.group(latest, 'fav')['items'].append(fav.place('Camp', 52, 0))
    fav.save(latest, path)
    path.write_bytes(b'{')
    with pytest.raises(OSError, match='changed elsewhere'):
        fav.save(stale, path)
    assert path.read_bytes() == b'{'
    assert fav.load(path) == latest
