# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
from ops_agent import bleadv as b


def setup_function(_):
    b.set_names({'co': {'004C': 'Apple, Inc.', '0059': 'Nordic Semiconductor ASA'}, 'svc': {'180F': 'Battery'}})


def ad(*fs):
    return bytes(x for t, v in fs for x in [len(v) + 1, t, *v])


def test_fields_stop_on_truncation():
    assert b.fields(bytes([2, 1, 6, 5, 9, 65])) == [(1, b'\x06')]
    assert b.fields(b'') == []


def test_airpods_hint_and_lines():
    raw = ad((0xFF, bytes([0x4C, 0, 0x07, 3, 0x01, 0x14, 0x20])))
    assert b.hint(raw.hex()) == 'AirPods Pro 2'
    lines = b.describe_hex(raw.hex())
    assert lines[0] == ['Maker', 'Apple, Inc. (0x004C)']
    assert 'AirPods Pro 2' in lines[1][1]


def test_find_my_forms():
    near = ad((0xFF, bytes([0x4C, 0, 0x12, 2, 0, 0])))
    far = ad((0xFF, bytes([0x4C, 0, 0x12, 25]) + bytes([0x40]) + bytes(24)))
    assert b.hint(near) == 'with its owner'
    assert b.hint([far.hex()]) == 'SEPARATED'
    assert 'battery medium' in b.describe_hex(far)[1][1]


def test_microsoft_and_short_company():
    assert b.hint(ad((0xFF, bytes([6, 0, 1, 0x0F, 0])))) == 'Windows laptop'
    assert b.microsoft(b'\x03') [0] == 'Swift Pair'
    assert b.hint(ad((0xFF, bytes([0x59, 0, 1])))) == 'Nordic Semiconduct'


def test_eddystone_url_and_tlm():
    url = ad((0x16, bytes([0xAA, 0xFE, 0x10, 0xEB, 3]) + b'abc' + bytes([7])))
    assert 'https://abc.com' in b.describe_hex(url)[0][1]
    tlm = bytes([0x20, 0, 0x0B, 0xB8, 0x14, 0x80, 0, 0, 0, 5, 0, 0, 0, 100])
    assert b.eddystone(tlm) == 'Eddystone telemetry: battery 3.00 V, 20.5 °C, 5 beacons sent, on for 10 s'
    assert 'not read' in b.eddystone(bytes([0x30]) + bytes(9))


def test_service_data_and_open_tracker():
    assert b.service_data(0xFE2C, b'\x01\x02\x03').endswith('(ready to pair)')
    sep = ad((0x16, bytes([0xB2, 0xFC, 0x01, 0x00])))
    assert b.hint(sep) == 'SEPARATED'
    assert 'SEPARATED' in b.describe_hex(sep)[0][1]
    assert b.service_data(0x180F, b'\x50') == 'Battery: 50'


def test_misc_lines_and_bad_input():
    raw = ad((1, b'\x06'), (9, b'Kit'), (0x0A, b'\xF8'), (0x19, (0x3C2).to_bytes(2, 'little')), (0x03, b'\x0F\x18'))
    rows = dict(b.describe_hex(raw))
    assert rows['Flags'] == 'discoverable, Bluetooth LE only'
    assert rows['Name'] == 'Kit' and rows['Transmit power'] == '-8 dBm'
    assert rows['Appearance'] == 'mouse (0x03C2)' and rows['Services (16-bit)'] == 'Battery (180F)'
    assert b.hint(raw) == 'mouse'
    assert b.hint(['zz', '', None]) == '' and b.describe_hex('xyz') == []
    assert b.hint([[raw.hex(), 1.0]]) == 'mouse'


def test_names_come_from_btnames_as_the_one_source():
    # With no injected table, bleadv reads the bundled Bluetooth SIG tables through btnames, so there is a
    # single name source rather than a second loader and set of name tables inside bleadv.
    from ops_agent import btnames
    btnames.clear_cache()
    b.set_names(None)
    assert b.names() is btnames.load()
    assert b.company(0x004C) == btnames.company(0x004C) and b.company(0x004C).startswith('Apple')
    assert b.service(0x180F) == btnames.service(0x180F) and 'Battery' in b.service(0x180F)
    assert b.short_company(0x0059) == btnames.short_company(0x0059)
    assert b.service(0xFEED) == 'Tile'                     # bleadv's member overrides still win over the tables


def test_device_dict_adapter_decodes_the_scan_fields():
    # The passive --bt-scan device dict (maker/service bytes kept as hex) is rebuilt and interpreted through
    # the same hint/describe pipeline the GUI and CLI share, with no parallel decoder.
    dev = {'name': 'Buds', 'mfr_data': {'004c': '0703011420'}, 'service_uuids': [], 'service_data': {}}
    assert b.device_hint(dev) == 'AirPods Pro 2'
    lines = dict(b.device_lines(dev))
    assert lines['Maker'].startswith('Apple') and 'AirPods Pro 2' in lines['Apple']
    assert b.device_hint({}) == '' and b.device_lines({}) == []
    assert b.device_hint({'mfr_data': {'zz': 'nothex'}}) == ''    # rubbish in, '' out, never raises


def test_raw_adv_is_preferred_over_the_rebuild():
    # dev['adv'] holds the raw AD bytes the scanner heard, so fields the rebuild cannot know (flags,
    # appearance) are decoded, and the hint comes from them.
    raw = ad((0x01, [0x06]), (0x19, (0x03C2).to_bytes(2, 'little')), (0x09, list(b'Mx')))
    dev = {'name': 'Mx', 'mfr_data': {}, 'service_uuids': [], 'service_data': {}, 'adv': raw.hex().upper()}
    assert b.device_advert(dev) == raw.hex()
    assert b.device_hint(dev) == 'mouse'
    labels = [k for k, _ in b.device_lines(dev)]
    assert 'Flags' in labels and 'Appearance' in labels
    rebuilt = [k for k, _ in b.device_lines(dict(dev, adv=None))]
    assert 'Flags' not in rebuilt and 'Appearance' not in rebuilt


def test_raw_adv_wins_for_the_hint_too():
    raw = ad((0xFF, [0x4C, 0x00, 0x07, 0x03, 0x01, 0x14, 0x20]))
    dev = {'name': '', 'mfr_data': {'004c': '1219'}, 'adv': raw.hex()}
    assert b.device_hint(dev) == 'AirPods Pro 2'


def test_bad_or_empty_adv_falls_back_to_the_rebuild():
    base = {'name': 'Buds', 'mfr_data': {'004c': '0703011420'}, 'service_uuids': [], 'service_data': {}}
    for bad in ('zz', 'abc', '', None, 12):
        dev = dict(base, adv=bad)
        assert b.device_advert(dev) == b.device_advert(base)
        assert b.device_hint(dev) == 'AirPods Pro 2'


def test_cli_sense_uses_the_raw_adv_as_well():
    from ops_agent import cli_sense
    raw = ad((0x01, [0x06]), (0x19, (0x03C1).to_bytes(2, 'little')))
    assert cli_sense.device_advert_hex({'name': 'K', 'adv': raw.hex()}) == raw.hex()
    assert cli_sense.device_advert_hex({'name': 'K', 'adv': 'nothex'}) != 'nothex'


def test_btscan_stores_the_latest_raw_advert_and_scan_response():
    import aiov2_ctl as a
    adv = ad((0x01, [0x06]), (0x09, list(b'Kitchen')))
    body = bytes([0x02, 1, 0x00, 0x00]) + bytes(6) + bytes([len(adv)]) + adv + bytes([0xC0])
    (r,) = a.bt_event(bytes([0x04, 0x3E, len(body)]) + body)[1]
    assert r['raw'] == adv.hex() and r['scan_rsp'] is False
    scan = a.BtScan()
    dev = scan.add(r, 1.0)
    assert dev['adv'] == adv.hex()
    rsp = ad((0x19, [0xC1, 0x03]))
    dev = scan.add(dict(r, raw=rsp.hex(), scan_rsp=True), 2.0)
    assert dev['adv'] == adv.hex() + rsp.hex()
    newer = ad((0x01, [0x02]))
    dev = scan.add(dict(r, raw=newer.hex()), 3.0)                 # overwritten, never appended
    assert dev['adv'] == newer.hex() + rsp.hex()
    assert b.device_hint(dev) == 'keyboard'
    dev = scan.add(dict(r, raw='ab' * (a.BT_ADV_BYTES + 5)), 4.0)                    # capped per part
    assert len(dev['adv']) == 2 * a.BT_ADV_BYTES + len(rsp.hex())
    assert scan.snapshot(5.0, 'hci0', 'passive')['devices'][0]['adv'] == dev['adv']


def test_response_boundary_cannot_complete_a_truncated_advert():
    from ops_agent import cli_sense
    rsp = ad((0x19, [0xc1, 3]))
    for prefix in (bytes([6, 9, 65]), bytes([0, 0, 0])):
        dev = {'adv': (prefix + rsp).hex(), 'adv_len': len(prefix)}
        assert b.device_hint(dev) == 'keyboard'
        assert cli_sense.device_advert_hex(dev) == rsp.hex()


def test_encrypted_advertisements_are_not_interpreted_or_displayed():
    hidden = ad((0x19, [0xc1, 3]))
    raw = ad((0x31, hidden), (0x09, b'Room\x1b\nOne'))
    assert b.describe_hex(raw) == [['Encrypted advertising data', 'not read'], ['Name', 'RoomOne']]
    assert b.hint(raw) == ''


def test_extended_advert_keeps_public_fields_after_byte_62():
    import aiov2_ctl as a
    from tests.test_bt_scan import ext_event, ADDR
    data = ad((0x09, b'A' * 70), (0x19, [0xc1, 3]))
    report, = a.bt_event(ext_event([(0x0013, 1, ADDR, data, -72)]))[1]
    dev = a.BtScan().add(report, 1)
    assert dev['adv'] == data.hex() and dev['adv_len'] == len(data)
    assert b.device_hint(dev) == 'keyboard'


def test_wide_services_resolve_sig_names_and_keep_opaque_frames_unread():
    battery = bytes.fromhex("fb349b5f80000080001000000f180000")
    raw = ad((0x07, battery), (0x05, bytes.fromhex("0f180000")),
             (0x20, bytes.fromhex("0f18000050")), (0x21, battery + b'\x51'))
    rows = dict(b.describe_hex(raw))
    assert rows["Services (128-bit)"].startswith("Battery (")
    assert rows["Services (32-bit)"] == "Battery"
    assert rows["Service data (32-bit)"] == "Battery: 50"
    assert rows["Service data (128-bit)"] == "Battery: 51"
    beacon = bytes.fromhex("fb349b5f8000008000100000aafe0000")
    for kind, uid in ((0x20, bytes.fromhex('aafe0000')), (0x21, beacon)):
        frame = ad((kind, uid + bytes.fromhex("2001deadbeef")))
        assert b.hint(frame) == 'Eddystone'
        assert b.describe_hex(frame)[0][1] == 'Eddystone telemetry (encrypted, not read)'
    assert 'incomplete' in b.eddystone(bytes.fromhex('2000'))
    assert b.describe_hex(ad((0x21, battery[:-1]), (0x20, b'abc'))) == []
    assert b.device_lines(None) == [] and b.device_hint(None) == ''


def test_history_keeps_distinct_packets_bounded_and_isolates_snapshot():
    import aiov2_ctl as a
    from tests.test_bt_scan import legacy_event, ADDR
    from ops_gui import bt_panel
    from ops_agent import cli_sense

    scan = a.BtScan()
    raw = bytes.fromhex("0201060319c203020af8")
    report, = a.bt_event(legacy_event([(0, 0, ADDR, raw, -60)]))[1]
    scan.add(report, 1)
    scan.add(dict(report, raw='020106'), 2)
    snap = scan.snapshot(2, 'hci1', 'legacy')
    dev = snap['devices'][0]
    assert dev['advertisements'] == ['020106', raw.hex()]
    assert 'mouse' in bt_panel.what_text(dev)
    assert 'Transmit power: -8 dBm' in bt_panel.advert_tip(dev)
    row, = cli_sense.run_ble_adv({}, iter([snap]))
    assert row['hint'] == 'mouse' and row['advert'] == b.device_lines(dev)
    assert sum(label == 'Flags' for label, _ in row['advert']) == 1
    for i in range(10):
        scan.add(dict(report, raw=ad((9, str(i).encode())).hex()), i + 3)
    assert dev['advertisements'] == ['020106', raw.hex()]
    packets = scan.snapshot(14, 'hci1', 'legacy')['devices'][0]['advertisements']
    assert len(packets) == 8 and len(set(packets)) == 8
    scan.add(dict(report, raw=packets[1]), 15)
    assert scan.snapshot(16, 'hci1', 'legacy')['devices'][0]['advertisements'] == [packets[1], packets[0], *packets[2:]]
    packets.clear()
    assert len(scan.snapshot(17, 'hci1', 'legacy')['devices'][0]['advertisements']) == 8


def test_rebuild_integer_keys_and_bounded_payloads():
    raw = b.device_advert({'service_uuids': [0x180F], 'service_data': {0x180F: '50'},
                           'mfr_data': {0x59: 'ab' * 500}})
    parsed = b.fields(bytes.fromhex(raw))
    assert parsed[0] == (3, bytes.fromhex('0f18'))
    assert len(parsed[1][1]) == 254
    assert parsed[2] == (0x16, bytes.fromhex('0f1850'))
