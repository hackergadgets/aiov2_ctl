# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""police: position resolution, the on-air check argv/parse, P25 call tallies (encrypted skipped and
labelled), and the DMR gate reader. No dongle, no network; the classifier in dmrgate.py is optional."""
import json
import types

import pytest

from ops_agent import police


# ---- position and last fix ----

def test_position_prefers_gps_then_last_then_none():
    gps = {'mode': 3, 'lat': 40.0, 'lon': -105.0}
    assert police.position(gps, None, now=100) == (40.0, -105.0, 'gps', 0.0)
    assert police.position({'mode': 0}, (40.0, -105.0, 40), now=100) == (40.0, -105.0, 'last', 60.0)
    assert police.position(None, None) is None
    assert police.position({'mode': 1, 'lat': 40.0, 'lon': -105.0}, None) is None   # no 2D fix, no fallback


def test_last_fix_round_trips(tmp_path):
    p = str(tmp_path / 'fix.json')
    assert police.save_last_fix(40.123, -105.456, p, now=1000) is True
    assert police.load_last_fix(p) == (40.12, -105.46, 1000)
    assert police.load_last_fix(str(tmp_path / 'nope.json')) is None


# ---- rtl_power on-air check ----

def test_power_spans_groups_close_frequencies():
    spans = police.power_spans([851.0, 851.5, 900.0])
    assert spans == [[851.0, 851.5], [900.0]]
    assert police.power_spans([]) == []


def test_rtl_power_argv_pads_narrow_spans():
    argv = police.rtl_power_argv([851.0125], '/tmp/x.csv')
    assert argv[0] == 'rtl_power' and argv[-1] == '/tmp/x.csv'
    lo, hi = argv[2].split(':')[0], argv[2].split(':')[1]
    assert float(hi[:-1]) - float(lo[:-1]) >= 1.19


def test_parse_power_csv_gives_db_over_median():
    # header columns then eight bins across 851.0-851.001 MHz; one bin spikes
    csv = '2026-12-18, 00:00:00, 851000000, 851008000, 1000, 8, -40, -40, -40, -10, -40, -40, -40, -40\n'
    levels = police.parse_power_csv(csv, [851.003])
    assert 851.003 in levels and levels[851.003] > 20


def test_run_check_uses_injected_runner(tmp_path):
    calls = []

    def fake_run(argv, timeout=None):
        calls.append(argv)
        out = argv[-1]
        with open(out, 'w') as f:
            f.write('x,y,851000000,851008000,1000,8,-40,-40,-40,-10,-40,-40,-40,-40\n')
        return types.SimpleNamespace(returncode=0, stderr='')

    levels = police.run_check([851.003], run=fake_run, scratch=str(tmp_path))
    assert levels[851.003] > 20 and calls and calls[0][0] == 'rtl_power'


def test_run_check_raises_when_sdr_silent(tmp_path):
    def fake_run(argv, timeout=None):
        return types.SimpleNamespace(returncode=1, stderr='no device')
    with pytest.raises(RuntimeError):
        police.run_check([851.0], run=fake_run, scratch=str(tmp_path))


def test_op25_cc_args_caps_and_formats():
    s, mod = police.op25_cc_args([851.0125, 852.2375], modulation='cqpsk')
    assert s == '851.01250,852.23750' and mod == 'cqpsk'
    long_s, _ = police.op25_cc_args([800 + i / 10 for i in range(40)])
    assert len(long_s.split(',')) == 16


# ---- the Police screen with a fake Near ----

class FakeNear:
    def __init__(self):
        self.q = {'p25': [{'key': 's1', 'mi': 3.0, 'name': 'Example County Sheriff', 'city': 'Boulder',
                           'towers': 2, 'kind': 'P25', 'freqs': [851.0125, 852.2375]}],
                  'analog': [{'mhz': 154.28, 'mi': 2.0, 'name': 'Boulder FD', 'city': 'Boulder',
                              'cat': 'national', 'nat': 'VFIRE21 fire mutual aid', 'others': 0}],
                  'digital': [{'mhz': 460.1, 'mi': 2.5, 'name': 'Acme EMS', 'city': 'Boulder', 'cat': 'ems',
                               'modes': ['dmr'], 'analog': False, 'trunked': False, 'others': 0},
                              {'mhz': 460.2, 'mi': 2.6, 'name': 'Acme EMS', 'city': 'Boulder', 'cat': 'ems',
                               'modes': ['nxdn'], 'analog': False, 'trunked': False, 'others': 0}],
                  'hidden': 0, 'hidden_digital': 0, 'source': 'test fixture'}

    def available(self):
        return True

    def query(self, lat, lon, **opts):
        return dict(self.q)

    def place(self, lat, lon):
        return 'Boulder'


def test_snapshot_shapes_lists_and_dv_row():
    p = police.Police(near=FakeNear(), scratch='/tmp', lastfix='/nonexistent/fix.json')
    snap = p.snapshot({'gps': {'mode': 3, 'lat': 40.0, 'lon': -105.0}, 'rails': {'GPS': True}}, now=100)
    assert snap['installed'] and snap['src'] == 'gps' and snap['place'] == 'Boulder'
    assert snap['p25'][0]['n'] == 2 and snap['p25'][0]['heard'] is None
    assert snap['digital'][0]['modes'] == ['dmr']
    # the DMR row can be listened to; the NXDN row cannot
    assert p.dv_row(0) == (460.1, 'Acme EMS')
    assert p.dv_row(1)[0] is None and 'NXDN' in p.dv_row(1)[1]
    fs, name = p.site('s1')
    assert fs == [851.0125, 852.2375] and 'Sheriff' in name


def test_snapshot_not_installed_without_db():
    p = police.Police(near=None)
    p.near = None
    assert p.snapshot({}) == {'installed': False}


def test_snapshot_nopos_without_fix():
    p = police.Police(near=FakeNear(), lastfix='/nonexistent/fix.json')
    p.last = None
    snap = p.snapshot({'gps': {'mode': 0}}, now=100)
    assert snap['installed'] and snap['nopos'] and snap['p25'] == []


# ---- P25 calls: encrypted skipped and labelled, clear-then-encrypted demoted ----

def _channel_update(tgid, enc=False):
    return [{'json_type': 'channel_update', 'channels': [0],
             '0': {'msgqid': 5, 'tgid': tgid, 'tag': 'TG%s' % tgid, 'encrypted': enc}}]


def test_p25_clear_and_encrypted_tally_separately():
    p = police.P25Calls()
    p.ingest(_channel_update(100, enc=False), now=1.0)
    p.ingest(_channel_update(200, enc=True), now=2.0)
    g = {x['tgid']: x for x in p.snapshot(now=3.0)['groups']}
    assert g[100]['clear'] == 1 and g[100]['enc'] == 0
    assert g[200]['enc'] == 1 and g[200]['clear'] == 0


def test_p25_clear_then_encrypted_is_demoted():
    p = police.P25Calls()
    p.ingest(_channel_update(100, enc=False), now=1.0)      # grant seen as clear
    p.ingest(_channel_update(100, enc=True), now=1.2)       # same call, now known encrypted
    g = {x['tgid']: x for x in p.snapshot(now=2.0)['groups']}
    assert g[100]['clear'] == 0 and g[100]['enc'] == 1      # never counted as a clear call
    assert p.snapshot(now=2.0)['calls'][0]['enc'] is True


def test_p25_command_needs_a_system():
    p = police.P25Calls()
    assert 'not following' in p.command('hold')


# ---- the DMR gate reader ----

def _gate(now, slots):
    return json.dumps({'t': now, 'rx': [{'sync': True, 'cc': 1, 'slots': slots,
                                         'calls': [], 'groups': []}]})


def test_dv_reads_clear_and_labels_encrypted(tmp_path):
    dv = police.Dv(str(tmp_path))
    text = _gate(100.0, [{'slot': 1, 'state': 'clear', 'kind': 'group', 'tg': 1},
                         {'slot': 2, 'state': 'encrypted', 'kind': 'group', 'tg': 2, 'alg': 0x21, 'key': 3}])
    out = dv.read(text, now=100.5)
    assert out['ok'] and out['sync']
    states = {s['slot']: s['state'] for s in out['slots']}
    assert states == {1: 'clear', 2: 'encrypted'}            # encrypted slot shown and labelled, never decoded


def test_dv_stale_file_is_flagged(tmp_path):
    dv = police.Dv(str(tmp_path))
    out = dv.read(_gate(100.0, []), now=110.0)
    assert out['ok'] is False and 'stopped answering' in out['err']


def test_dv_garbage_is_rejected(tmp_path):
    dv = police.Dv(str(tmp_path))
    out = dv.read('not json', now=100.0)
    assert out['ok'] is False and out['slots'] == []


def test_dv_snapshot_without_file(tmp_path):
    dv = police.Dv(str(tmp_path))
    out = dv.snapshot(now=100.0)
    assert out['ok'] is False and 'has not said anything' in out['err']


def test_dv_classify_falls_back_without_dmrgate(monkeypatch):
    # with the classifier absent (its normal state here), the gate's own state field is used
    monkeypatch.setattr(police, '_dmrgate', None)
    assert police.Dv.classify_slot({'state': 'clear'}) == 'clear'
    assert police.Dv.classify_slot({'state': 'encrypted'}) == 'encrypted'
    assert police.Dv.classify_slot({'state': 'bogus'}) == 'waiting'


def test_dv_want_validates(tmp_path):
    dv = police.Dv(str(tmp_path))
    assert dv.want(1) is True
    assert dv.want(3) is False and dv.want('1') is False
