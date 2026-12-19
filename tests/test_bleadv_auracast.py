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


def subgroup(config, streams, codec=b'\x06\0\0\0\0', metadata=b''):
    def block(data):
        return bytes([len(data)]) + data
    return (bytes([len(streams)]) + codec + block(config) + block(metadata)
            + b''.join(bytes([index]) + block(conf) for index, conf in streams))


def base(*groups):
    return b'\x40\x9c\x00' + bytes([len(groups)]) + b''.join(groups)


def location(mask):
    return ad(3, mask.to_bytes(4, 'little'))


def stereo():
    shared = ad(1, b'\x08') + ad(2, b'\x01') + ad(4, b'\x64\x00')
    return base(subgroup(shared, [(1, location(1)), (2, location(2))], metadata=ad(4, b'eng')))


def test_complete_base_from_extended_scan_to_display_and_no_stale_streams():
    import aiov2_ctl as ctl
    from tests.test_bt_scan import ADDR, ext_event
    scan = ctl.BtScan(names=False)

    def receive(payload, stamp):
        report, = ctl.bt_event(ext_event([(0, 0, ADDR, payload, -58)]))[1]
        scan.add(report, stamp)
        return scan.snapshot(stamp, 'hci1', 'extended')['devices'][0]

    first = receive(bcast(1) + pbp(5) + ad(0x16, b'\x51\x18' + stereo()), 1)
    assert first['service_data']['1851'] == stereo().hex()
    result = b.auracast(first)
    assert result['encrypted'] is True
    assert result['streams'] == [
        {'group': 1, 'bis': 1, 'codec': 'LC3', 'rate_hz': 48000, 'channels': ['front left']},
        {'group': 1, 'bis': 2, 'codec': 'LC3', 'rate_hz': 48000, 'channels': ['front right']}]
    panel = bt_panel.build_auracast_list()
    panel.update_from([first])
    assert 'BIS 2 LC3 48 kHz front right' in panel.list.item(0).text()
    next_report = receive(bcast(2), 2)
    assert '1851' not in next_report['service_data']
    assert 'streams' not in b.auracast(next_report)
    assert 'LC3' not in bt_panel.advert_tip(next_report)
    isolated = receive(ad(0x16, b'\x51\x18' + stereo()), 3)
    assert '1852' not in isolated['service_data']
    assert b.auracast(isolated)['broadcast_id'] is None
    assert 'ID unavailable' in bt_panel.auracast_rows([isolated])[0][1]


def test_base_overrides_and_unknown_codec_stays_opaque():
    data = base(subgroup(ad(1, b'\x05') + location(3), [(1, b''), (2, location(4) + ad(1, b'\x07'))]),
                subgroup(location(3), [(3, location(1))], codec=b'\xff\x01\0\x02\0'))
    first, second, vendor = b.basic_audio(data)
    assert first['channels'] == ['front left', 'front right'] and first['rate_hz'] == 24000
    assert second['channels'] == ['front centre'] and second['rate_hz'] == 44100
    assert vendor == {'group': 2, 'bis': 3, 'codec': 'ID ff01000200'}
    assert '44.1 kHz' in b.service_data(0x1851, data)
    assert b.basic_audio(base(subgroup(ad(1, b'\xff'), [(1, b'')])))[0] == {
        'group': 1, 'bis': 1, 'codec': 'LC3'}


def test_truncated_base_never_exposes_partial_configuration():
    data = stereo()
    for pos in range(len(data)):
        assert not b.basic_audio(data[:pos])
        result = b.auracast({'service_data': {'1852': '010000', '1851': data[:pos].hex()}})
        assert 'streams' not in result and result['broadcast_id'] == '000001'
    assert not b.auracast(b.fields(ad(0x31, ad(0x16, b'\x51\x18' + data))))
    assert not b.auracast(b.fields(ad(0x16, b'\x51\x18' + data) * 2))


@pytest.mark.parametrize('bad', [
    base(), base(subgroup(b'', [])), stereo() + b'\0',
    base(subgroup(b'', [(0, b'')])), base(subgroup(b'', [(32, b'')])),
    base(subgroup(b'', [(1, b'')]), subgroup(b'', [(1, b'')])),
    base(subgroup(b'', [(1, ad(3, b'\x01'))])),
    base(subgroup(location(1) + location(2), [(1, b'')])),
    base(subgroup(b'\x09\x03', [(1, b'')])),
    base(subgroup(b'', [(1, b'')], metadata=b'\x04\x03a')),
])
def test_bad_base_is_discarded(bad):
    assert not b.basic_audio(bad)


def test_oversize_service_data_is_never_clipped_to_a_valid_base():
    data = base(subgroup(b'', [(1, b'')], metadata=ad(3, b'A' * 236)))
    assert len(data) == 252 and b.basic_audio(data)
    assert not b.auracast({'service_data': {'1851': data + b'X'}})
