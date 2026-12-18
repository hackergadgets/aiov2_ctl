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
