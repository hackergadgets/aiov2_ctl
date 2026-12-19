"""Auracast (LE Audio broadcast) detection from passive adverts: bleadv.auracast and the Bluetooth page's list."""
import os

import pytest

from ops_agent import bleadv as b
from ops_gui import bt_panel

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def ad(t, v):
    return bytes([len(v) + 1, t]) + v


def bcast(bid=0x123456):
    return ad(0x16, b'\x52\x18' + bid.to_bytes(3, 'little'))


def pbp(features, meta=b''):
    return ad(0x16, b'\x56\x18' + bytes([features, len(meta)]) + meta)


def test_encrypted_hq_with_broadcast_name():
    meta = ad(0x03, b'Gate 12') + ad(0x04, b'eng')
    adv = bcast() + pbp(0b101, meta) + ad(0x30, 'Airport TV'.encode())
    r = b.auracast(b.fields(adv))
    assert r == {'broadcast_id': '123456', 'name': 'Airport TV', 'encrypted': True,
                 'quality': 'high quality', 'program': 'Gate 12', 'language': 'eng'}


def test_unencrypted_sq_named_from_device_name():
    adv = ad(0x09, b'Gym') + bcast(0xABCDEF) + pbp(0b010)
    r = b.auracast(b.fields(adv))
    assert r['broadcast_id'] == 'ABCDEF' and r['name'] == 'Gym'
    assert r['encrypted'] is False and r['quality'] == 'standard quality' and r['program'] == ''


def test_broadcast_name_wins_over_device_name():
    r = b.auracast(b.fields(ad(0x30, b'Real') + ad(0x09, b'Dev') + bcast()))
    assert r['name'] == 'Real'


def test_broadcast_id_only():
    r = b.auracast(b.fields(bcast(1)))
    assert r['broadcast_id'] == '000001' and r['encrypted'] is None and r['quality'] == '' and r['name'] == ''


@pytest.mark.parametrize('adv', [
    b'', ad(0x16, b'\x52\x18\x01'), pbp(0b101), ad(0x16, b'\x56'), b'\x09\x16\x52\x18\x01',
    ad(0xFF, b'\x4c\x00\x07'),
])
def test_not_a_broadcast_or_cut_short(adv):
    assert b.auracast(b.fields(adv)) is None


def test_truncated_metadata_is_ignored():
    meta = ad(0x03, b'Ok') + b'\x09\x04en'          # second entry claims more than is there
    r = b.auracast(b.fields(bcast() + ad(0x16, b'\x56\x18\x01\x30' + meta)))
    assert r['program'] == 'Ok' and r['language'] == '' and r['encrypted'] is True


def test_from_scan_device_dict():
    dev = {'addr': 'AA', 'name': 'Cafe', 'service_data': {'1852': '563412', '1856': '0600'}}
    r = b.auracast(dev)
    assert r['broadcast_id'] == '123456' and r['name'] == 'Cafe'
    assert r['quality'] == 'standard quality and high quality' and r['encrypted'] is False
    assert b.auracast({'addr': 'BB', 'service_data': {'1852': 'zz'}}) is None
    assert b.auracast({'addr': 'CC', 'broadcast_name': 'Hall', 'service_data': {'1852': '010000'}})['name'] == 'Hall'


def test_service_data_reads_in_words():
    assert b.service_data(0x1852, b'\x56\x34\x12') == 'Auracast broadcast: Broadcast ID 123456'
    assert 'cut short' in b.service_data(0x1852, b'\x01')
    line = b.service_data(0x1856, b'\x05\x05' + ad(0x04, b'fra'))
    assert line == 'Auracast public broadcast: encrypted, high quality, language fra'
    assert 'cut short' in b.service_data(0x1856, b'')
    rows = b.describe_hex(bcast().hex())
    assert rows == [['Service data', 'Auracast broadcast: Broadcast ID 123456']]


def test_panel_text_and_rows():
    devs = [{'addr': 'X1', 'name': 'Phone'},
            {'addr': 'X2', 'name': 'TV', 'service_data': {'1852': '563412', '1856': '0500'}}]
    rows = bt_panel.auracast_rows(devs)
    assert rows == [('X2', 'TV, encrypted (needs a code), high quality  [ID 123456]')]
    assert 'encryption not said' in bt_panel.auracast_text({'broadcast_id': '000001', 'encrypted': None})
    assert 'periodic sync' in bt_panel.AURACAST_NOTE


def test_auracast_section_lists_a_fake_broadcast():
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    sec = bt_panel.build_auracast_list()
    assert sec.isHidden()
    devs = [{'addr': 'A', 'name': 'Bar', 'service_data': {'1852': '010000'}},
            {'addr': 'B', 'name': 'Gym', 'service_data': {'1852': '020000', '1856': '0200'}}]
    assert sec.update_from(devs) == 2
    assert not sec.isHidden() and sec.title.text() == 'Auracast broadcasts (2)'
    assert sec.list.count() == 2 and sec.list.item(1).text().startswith('Gym, not encrypted')
    assert sec.list.item(0).toolTip() == 'A'
    assert sec.list.focusPolicy() == Qt.FocusPolicy.StrongFocus and sec.list.currentRow() == 0
    sec.list.setCurrentRow(1)
    sec.update_from(devs)                            # the same list again keeps the selection
    assert sec.list.currentRow() == 1
    assert sec.update_from([]) == 0 and sec.isHidden()


def test_extended_controller_snapshot_to_page_long_programme_then_reused_address():
    import json
    import aiov2_ctl as ctl
    from tests.test_bt_scan import ADDR, ext_event

    scan = ctl.BtScan(names=False)

    def receive(payload, stamp):
        packet = ext_event([(0, 0, ADDR, payload, -58)])
        report, = ctl.bt_event(packet)[1]
        scan.add(report, stamp)
        return bt_panel.parse_snapshot(json.dumps(scan.snapshot(stamp, "hci1", "extended")))["devices"][0]

    programme = b"Departure information at the international terminal"
    metadata = ad(3, programme) + ad(4, b"eng")
    first = receive(ad(0x30, b"Airport\x1b TV") + bcast(1) + pbp(5, metadata), 1)
    assert first["broadcast_name"] == "Airport TV"
    assert bytes.fromhex(first["service_data"]["1856"]).endswith(metadata)
    row, = bt_panel.auracast_rows([first])
    assert 'Airport TV' in row[1] and programme.decode() in row[1] and 'language eng' in row[1]

    second = receive(bcast(2), 2)
    assert "broadcast_name" not in second and "1856" not in second["service_data"]
    assert b.auracast(second) == {'broadcast_id': '000002', 'name': '', 'encrypted': None,
                                 'quality': '', 'program': '', 'language': ''}
    assert 'high quality' not in bt_panel.advert_tip(second)
    assert b.auracast(first)['encrypted'] is True
    third = receive(bcast(2) + pbp(2), 3)
    assert b.auracast(third)['encrypted'] is False
    assert b.auracast(third)['quality'] == 'standard quality'


def test_do_not_borrow_encryption_flags_from_scan_response_or_encrypted_fields():
    direct = bcast(1) + ad(0x31, pbp(5) + ad(0x30, b"Private"))
    response = pbp(3) + ad(0x30, b"Elsewhere")
    result = b.auracast({'adv': (direct + response).hex(), 'adv_len': len(direct)})
    assert result['encrypted'] is None and result['name'] == ''
    assert b.auracast({'advertisements': [ad(0x31, bcast()).hex()]}) is None
    assert b.auracast({'advertisements': [response.hex(), direct.hex()]}) == result


def test_same_title_different_address_updates_list_tooltip():
    panel = bt_panel.build_auracast_list()
    payload = bcast(1).hex()
    panel.update_from([{'addr': 'A', 'adv': payload}])
    panel.update_from([{'addr': 'B', 'adv': payload}])
    assert panel.list.item(0).toolTip() == 'B'
