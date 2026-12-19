import socket
import unittest

from ops_agent.rigctld import MemoryBackend, RigBackend, RigctlServer, RigctlSession


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.rig = MemoryBackend(hz=145_500_000, mode="FM", levels={"STRENGTH": -23.4})
        self.s = RigctlSession(self.rig)

    def test_frequency(self):
        self.assertEqual(self.s.handle_line("f"), "145500000\n")
        self.assertEqual(self.s.handle_line("F 433920000"), "RPRT 0\n")
        self.assertEqual(self.rig.hz, 433_920_000)
        self.assertEqual(self.s.handle_line("\\set_freq 100000000.0"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("F 5"), "RPRT -1\n")
        self.assertEqual(self.s.handle_line("F abc"), "RPRT -1\n")

    def test_mode(self):
        self.assertEqual(self.s.handle_line("m"), "FM\n12500\n")
        self.assertEqual(self.s.handle_line("M USB 2400"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("m"), "USB\n2400\n")
        self.assertEqual(self.s.handle_line("M AM 0"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("m"), "AM\n10000\n")
        self.assertEqual(self.s.handle_line("M AM -1"), "RPRT 0\n")
        self.assertEqual(self.rig.passband_hz, 10000)
        self.assertEqual(self.s.handle_line("M BOGUS 1"), "RPRT -1\n")

    def test_levels_read_only(self):
        self.assertEqual(self.s.handle_line("l STRENGTH"), "-23\n")
        self.assertEqual(self.s.handle_line("l AF"), "RPRT -11\n")
        self.assertEqual(self.s.handle_line("l NOPE"), "RPRT -1\n")
        self.assertEqual(self.s.handle_line("L AF -6"), "RPRT 0\n")
        self.assertEqual(self.rig.levels["AF"], -6.0)
        self.assertEqual(self.s.handle_line("L SQL -60"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("L RF 1"), "RPRT -1\n")
        self.assertEqual(self.s.handle_line("L AF inf"), "RPRT -1\n")
        self.assertEqual(self.s.handle_line("L AF"), "RPRT -1\n")

    def test_set_level_unavailable_on_plain_backend(self):
        class Plain(RigBackend):
            pass
        self.assertEqual(RigctlSession(Plain()).handle_line("L AF -6"), "RPRT -11\n")
        self.assertEqual(RigctlSession(Plain()).handle_line("u RECORD"), "RPRT -11\n")
        self.assertEqual(RigctlSession(Plain()).handle_line("p RDS_PI"), "RPRT -11\n")

    def test_inf_and_nan_frequency(self):
        # From Spectral: one bad "F inf" line must not end remote control. int(round(inf)) raises
        # OverflowError, not ValueError, so it is caught explicitly.
        for bad in ("inf", "-inf", "nan", "1e400"):
            self.assertEqual(self.s.handle_line(f"F {bad}"), "RPRT -1\n")
        self.assertEqual(self.rig.hz, 145_500_000)

    def test_funcs_params_and_probes(self):
        self.assertEqual(self.s.handle_line("u RECORD"), "0\n")
        self.assertEqual(self.s.handle_line("U RECORD 1"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("u RECORD"), "1\n")
        self.assertEqual(self.s.handle_line("U RECORD 2"), "RPRT -1\n")
        self.assertEqual(self.s.handle_line("u NOPE"), "RPRT -1\n")
        self.rig.params["RDS_PS_NAME"] = "BBC R2"
        self.assertEqual(self.s.handle_line("p RDS_PS_NAME"), "BBC R2\n")
        self.assertEqual(self.s.handle_line("p RDS_PI"), "RPRT -11\n")
        self.assertEqual(self.s.handle_line("p ?"), "RDS_PI RDS_PS_NAME RDS_RADIOTEXT\n")
        self.assertEqual(self.s.handle_line("s"), "0\nVFOA\n")
        self.assertEqual(self.s.handle_line("AOS"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("LOS"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("\\get_powerstat"), "1\n")
        self.assertIn("receive only", self.s.handle_line("_"))

    def test_wfm_stereo_alias(self):
        self.assertEqual(self.s.handle_line("M WFM_ST 0"), "RPRT 0\n")
        self.assertEqual(self.s.handle_line("m"), "WFM\n160000\n")
        self.assertTrue(self.rig.stereo)
        self.assertEqual(self.s.handle_line("M WFM 0"), "RPRT 0\n")
        self.assertFalse(self.rig.stereo)
        self.assertEqual(self.s.handle_line("M AMS 0"), "RPRT 0\n")
        self.assertEqual(self.rig.mode, "AM")

    def test_misc_and_no_transmit(self):
        self.assertEqual(self.s.handle_line("\\chk_vfo"), "0\n")
        self.assertEqual(self.s.handle_line("T 1"), "RPRT -11\n")
        self.assertEqual(self.s.handle_line("t"), "0\n")
        self.assertEqual(self.s.handle_line("X"), "RPRT -4\n")
        state = self.s.handle_line("\\dump_state").splitlines()
        self.assertEqual(state[0], "0")
        self.assertEqual(state[5], "0 0 0 0 0 0 0")  # no transmit ranges
        self.assertEqual(self.s.handle_line("q"), "")
        self.assertTrue(self.s.closed)

    def test_backend_fault(self):
        class Broken(MemoryBackend):
            def get_frequency(self):
                raise RuntimeError("gone")
        self.assertEqual(RigctlSession(Broken()).handle_line("f"), "RPRT -1\n")


class SocketTests(unittest.TestCase):
    def setUp(self):
        self.rig = MemoryBackend(hz=145_500_000, mode="FM", levels={"STRENGTH": -10})
        self.server = RigctlServer(self.rig, port=0)
        self.host, self.port = self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_binds_localhost(self):
        self.assertEqual(self.host, "127.0.0.1")

    def test_round_trip(self):
        with socket.create_connection((self.host, self.port), timeout=3) as sock:
            f = sock.makefile("rwb")
            f.write(b"F 98500000\nf\nm\nl STRENGTH\n\\chk_vfo\nq\n")
            f.flush()
            self.assertEqual(f.readline(), b"RPRT 0\n")
            self.assertEqual(f.readline(), b"98500000\n")
            self.assertEqual(f.readline(), b"FM\n")
            self.assertEqual(f.readline(), b"12500\n")
            self.assertEqual(f.readline(), b"-10\n")
            self.assertEqual(f.readline(), b"0\n")
            self.assertEqual(f.readline(), b"")  # closed after q
        self.assertEqual(self.rig.hz, 98_500_000)

    def test_two_clients(self):
        a = socket.create_connection((self.host, self.port), timeout=3)
        b = socket.create_connection((self.host, self.port), timeout=3)
        try:
            a.sendall(b"F 120000000\n")
            self.assertEqual(a.makefile("rb").readline(), b"RPRT 0\n")
            b.sendall(b"f\n")
            self.assertEqual(b.makefile("rb").readline(), b"120000000\n")
        finally:
            a.close()
            b.close()

    def test_stop_drops_existing_clients(self):
        # A client connected when the server stops must lose tuning control: its socket is closed.
        sock = socket.create_connection((self.host, self.port), timeout=3)
        self.addCleanup(sock.close)
        f = sock.makefile("rwb")
        f.write(b"F 120000000\n")
        f.flush()
        self.assertEqual(f.readline(), b"RPRT 0\n")  # tuning works while running
        self.server.stop()
        sock.settimeout(3)
        # The server end is gone, so the read returns EOF and no further tune is answered.
        self.assertEqual(f.readline(), b"")


class ClientCapTests(unittest.TestCase):
    def test_extra_client_refused(self):
        rig = MemoryBackend()
        server = RigctlServer(rig, port=0, max_clients=2)
        host, port = server.start()
        socks = []
        try:
            for _ in range(2):
                c = socket.create_connection((host, port), timeout=3)
                c.sendall(b"f\n")
                self.assertEqual(c.makefile("rb").readline(), b"100000000\n")
                socks.append(c)
            extra = socket.create_connection((host, port), timeout=3)
            socks.append(extra)
            try:
                extra.sendall(b"f\n")
                self.assertEqual(extra.makefile("rb").readline(), b"")  # closed, no reply
            except (ConnectionResetError, BrokenPipeError):
                pass
            socks[0].close()
            socks.pop(0)
            import time
            for _ in range(50):  # the freed slot comes back once the handler thread ends
                c = socket.create_connection((host, port), timeout=3)
                try:
                    c.sendall(b"f\n")
                    if c.makefile("rb").readline() == b"100000000\n":
                        break
                except (ConnectionResetError, BrokenPipeError):
                    pass
                c.close()
                time.sleep(0.05)
            else:
                self.fail("slot was not freed")
            c.close()
        finally:
            for c in socks:
                c.close()
            server.stop()


if __name__ == "__main__":
    unittest.main()
