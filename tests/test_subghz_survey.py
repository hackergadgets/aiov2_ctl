# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Sub-GHz survey: rtl_433 -A parsing, family classification, press verdicts, store and report export."""
import csv
import json
import os

from ops_agent import subghz_survey as sg

BLOCK = """Detected OOK package\t@0.2s
Analyzing pulses...
Total count:   25,  width: 30.50 ms\t\t(7625 S)
Pulse width distribution:
 [ 0] count:   16,  width:  320 us [316;324]\t(  80 S)
 [ 1] count:    9,  width:  960 us [956;964]\t( 240 S)
Gap width distribution:
 [ 0] count:   16,  width:  960 us [956;964]\t( 240 S)
 [ 1] count:    8,  width:  320 us [316;324]\t(  80 S)
Level estimates [high, low]:  15936,     22
RSSI: -0.1 dB SNR: 28.6 dB Noise: -28.7 dB
Guessing modulation: Pulse Width Modulation with sync/delimiter
Use a flex decoder with -X 'n=name,m=OOK_PWM,s=320,l=960,r=10000,g=0,t=0,y=0'
codes     : {%d}%s
"""


def _ev(chip_bits, closing=True):
    sliced = ''.join('1' if c == '0' else '0' for c in chip_bits) + ('1' if closing else '')
    n = len(sliced)
    h = '%0*x' % ((n + 7) // 8 * 2, int(sliced + '0' * (-n % 8), 2))
    return BLOCK % (n, h)


CHIP = format(0xABCDE, '020b') + '0101'


def test_parse_and_classify_ev1527():
    recs = sg.analyse_text(_ev(CHIP))
    assert len(recs) == 1
    r = recs[0]
    assert r['bits'] == 25 and r['family_key'] == 'ev1527'
    assert r['repeats'] == 'fixed' and r['confidence'] == 'likely'
    assert 0 < r['confidence_score'] < 1
    assert r['decoded'] == {'serial': 'ABCDE', 'button': '5'}
    assert 'serial ABCDE' in r['summary']
    assert r['flex']['s'] == 320 and r['rssi'] == -0.1


def test_press_verdict_overrides_timing():
    a = sg.analyse_text(_ev(CHIP))[0]
    b = sg.analyse_text(_ev(CHIP))[0]
    v = sg.verdict([a, b], label='front gate')
    assert v['repeats'] == 'fixed' and v['basis'] == 'presses' and v['replayable']
    assert v['confidence_score'] == sg.EMPIRICAL_SCORE
    assert 'FIXED' in v['summary'] and 'front gate' in v['summary']
    c = sg.analyse_text(_ev(format(0x12345, '020b') + '0001'))[0]
    v2 = sg.verdict([a, c])
    assert v2['repeats'] == 'rolling' and 'conflict' in v2


def test_single_press_is_timing_only():
    v = sg.verdict([sg.analyse_text(_ev(CHIP))[0]])
    assert v['basis'] == 'timing' and v['presses'] == 1


def test_noise_and_empty():
    assert sg.verdict([])['repeats'] == 'unknown'
    noise = sg.assess({'bits': 3, 'rows': [{'bits': 3, 'hex': 'a0', 'binary': '101'}], 'flex': {}})
    assert noise['noise'] and noise['confidence_score'] == 0.0
    assert sg.analyse_text('') == []


def test_keeloq_capture_decodes_serial():
    lsb = lambda v, n: ''.join('1' if (v >> i) & 1 else '0' for i in range(n))
    bits = lsb(0xDEADBEEF, 32) + lsb(0x0ABCDEF, 28) + '0100' + '00'
    rec = sg.assess({'bits': 66, 'rows': [{'bits': 66, 'hex': '', 'binary': bits}],
                     'flex': {'m': 'OOK_PWM', 's': 400, 'l': 800}, 'modulation': ''})
    assert rec['family_key'] == 'keeloq' and rec['repeats'] == 'rolling'
    assert rec['decoded']['serial'] == '0ABCDEF' and rec['decoded']['button'] == '1'
    assert 'cannot be replayed or opened' in rec['summary']


def test_pins_of():
    assert sg.pins_of('00110111') == '01F1'
    assert sg.pins_of('001101') == '01F'
    assert sg.pins_of('10') == 'X'


def test_store_round_trip(tmp_path):
    r = sg.analyse_text(_ev(CHIP))[0]
    p = sg.save_capture(r, label='gate/1', d=str(tmp_path), when=0)
    assert os.path.basename(p).endswith('gate-1.json')
    lst = sg.list_captures(d=str(tmp_path))
    assert lst[0]['family'] == r['family']
    assert sg.read_capture(lst[0]['file'], d=str(tmp_path))['code_hex'] == r['code_hex']
    assert sg.read_capture('../etc/passwd', d=str(tmp_path)) is None
    for i in range(5):
        sg.save_capture(r, label='x%d' % i, d=str(tmp_path), when=i + 10)
    assert sg.prune(d=str(tmp_path), keep=3) == 3


def test_export_report(tmp_path):
    v = sg.verdict([sg.analyse_text(_ev(CHIP))[0]] * 2, label='gate')
    j = sg.export_report([v], str(tmp_path / 'r.json'))
    data = json.load(open(j))
    assert data['remotes'][0]['serial'] == 'ABCDE' and data['remotes'][0]['replayable'] is True
    c = sg.export_report([v], str(tmp_path / 'r.csv'))
    rows = list(csv.DictReader(open(c)))
    assert rows[0]['repeats'] == 'fixed' and rows[0]['confidence_score'] == '0.95'


def test_analyzer_cmd_is_receive_argv():
    cmd = sg.analyzer_cmd(433.92, secs=10, gain=30)
    assert cmd[0] == 'rtl_433' and '-A' in cmd and '433920000' in cmd and cmd[-2:] == ['-g', '30']
    assert all(isinstance(x, str) for x in cmd)


def test_run_analyzer_mocked():
    seen = {}

    def runner(argv, timeout):
        seen['argv'], seen['timeout'] = argv, timeout
        return _ev(CHIP)
    recs = sg.run_analyzer(433.92, secs=5, runner=runner)
    assert seen['argv'][0] == 'rtl_433' and seen['timeout'] == 20
    assert recs[0]['family_key'] == 'ev1527'

    def broken(argv, timeout):
        raise OSError('no rtl_433')
    assert sg.run_analyzer(runner=broken) == []


def test_stdout_before_stderr_layout():
    blk = _ev(CHIP)
    codes = [ln for ln in blk.splitlines() if ln.startswith('codes')][0]
    text = codes + '\n' + blk.replace(codes, '')
    r = sg.analyse_text(text)[0]
    assert r['family_key'] == 'ev1527' and r['decoded']['serial'] == 'ABCDE'
