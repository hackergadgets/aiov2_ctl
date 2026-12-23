"""Ask the SX1262 on the AIO board whether it is there, with nothing sent over the air (#556).

Two commands from the chip's datasheet, both reads: GetStatus, and ReadRegister on the LoRa sync word, which holds a
known value from power-on. No mode is set and no register is written, so the radio stays in standby. Only for use
while no mesh program has the radio.

Receiver goes one step further and listens, for LoRaWAN (#478). It cannot send: see COMMANDS."""
import contextlib
import ctypes
import fcntl
import os
import struct
import time

DEVICE = "/dev/spidev1.0"
SPEED_HZ = 1_000_000
SPI_IOC_WR_MODE = 0x40016B01
SPI_IOC_MESSAGE_1 = 0x40206B00
GET_STATUS = bytes((0xC0, 0x00))
READ_SYNC_WORD = bytes((0x1D, 0x07, 0x40, 0x00, 0x00, 0x00))


def exchange(fd, out):
    """One full-duplex SPI transfer; the bytes that came back."""
    tx = ctypes.create_string_buffer(bytes(out), len(out))
    rx = ctypes.create_string_buffer(len(out))
    fcntl.ioctl(fd, SPI_IOC_MESSAGE_1, struct.pack("=QQIIHBBBBBB", ctypes.addressof(tx), ctypes.addressof(rx), len(out),
                                                   SPEED_HZ, 0, 8, 0, 0, 0, 0, 0))
    return rx.raw


def answered(status, sync):
    """Whether these are a chip's answers: a real mode in the status (standby to transmit are 2 to 6), and a sync
    word that is not what an empty bus reads as."""
    return 2 <= (status >> 4) & 7 <= 6 and status not in (0x00, 0xFF) and sync not in (0x0000, 0xFFFF)


def probe(path=DEVICE, tries=6, sleep=time.sleep, transfer=exchange):
    """(found, words). found is None when the port could not be used at all."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
    except FileNotFoundError:
        return False, f"{path} is missing, so nothing can reach the radio"
    except OSError as exc:
        return None, f"{path} could not be opened ({exc.strerror})"
    last = None
    try:
        fcntl.ioctl(fd, SPI_IOC_WR_MODE, b"\0") if transfer is exchange else None
        for _ in range(tries):
            status = transfer(fd, GET_STATUS)[1]
            sync = int.from_bytes(transfer(fd, READ_SYNC_WORD)[4:6], "big")
            if answered(status, sync) and (status, sync) == last:       # the same twice: not noise on the line
                return True, "the SX1262 radio answered, and nothing was sent"
            last = (status, sync)
            sleep(0.3)
    except OSError as exc:
        return None, f"the radio's port gave an error ({exc.strerror})"
    finally:
        os.close(fd)
    return False, "the radio did not answer. Check the board is seated"


# ---- listening (#478)

RESET_PIN = "25"            # held low by the Pi until a program lifts it, and the radio is silent while it is
PUBLIC_SYNC = 0x3444        # public LoRaWAN networks, 0x34 in the older single byte form
BANDWIDTH = {125: 4, 250: 5, 500: 6}
RX_DONE, HEADER_VALID, HEADER_ERROR, CRC_ERROR = 0x02, 0x10, 0x20, 0x40
# Values from Semtech's own driver, github.com/Lora-net/sx126x_driver. Only what receiving needs is listed, and
# Receiver refuses everything else: no command that sets up or starts a transmission is here.
COMMANDS = {
    "clear_irq": 0x02, "clear_errors": 0x07, "irq_params": 0x08, "write_register": 0x0D, "get_irq": 0x12,
    "buffer_status": 0x13, "packet_status": 0x14, "get_errors": 0x17, "read_register": 0x1D, "read_buffer": 0x1E,
    "standby": 0x80, "receive": 0x82, "frequency": 0x86, "calibrate": 0x89, "packet_type": 0x8A, "modulation": 0x8B,
    "packet": 0x8C, "buffer_base": 0x8F, "tcxo": 0x97, "calibrate_image": 0x98, "rf_switch": 0x9D, "status": 0xC0}
IQ_POLARITY, SYNC_WORD, HEADER_CRC, RX_GAIN = 0x0736, 0x0740, 0x076B, 0x08AC
WRITABLE = (IQ_POLARITY, SYNC_WORD, RX_GAIN)


class RadioError(Exception):
    pass


@contextlib.contextmanager
def out_of_reset(run, sleep=time.sleep, restart=False, ours=lambda: True):
    """Lift the radio's reset line, and give it back as it was found while the radio is still `ours`. `restart` drops
    it first, which clears whatever the last program left. `run` takes a command and returns what it printed."""
    before = run(["pinctrl", "get", RESET_PIN], 5) or ""
    free = " no " in before or " ip " in before             # an input: nobody is driving it
    if restart:
        run(["pinctrl", "set", RESET_PIN, "op", "dl"], 5)
        sleep(0.01)
    if free or restart:
        run(["pinctrl", "set", RESET_PIN, "op", "dh"], 5)
    try:
        yield before
    finally:
        if free and ours():
            run(["pinctrl", "set", RESET_PIN, "ip" if " ip " in before else "no", "pd"], 5)


def steps(mhz):
    return round(mhz * 1e6 * 2 ** 25 / 32e6)


class Receiver:
    """The SX1262 as a LoRa receiver. One frequency, one spreading factor, one direction at a time."""

    def __init__(self, path=DEVICE, transfer=exchange, sleep=time.sleep):
        self.transfer, self.sleep = transfer, sleep
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            if transfer is exchange:
                fcntl.ioctl(self.fd, SPI_IOC_WR_MODE, b"\0")
        except OSError as exc:
            raise RadioError(f"{path} could not be opened ({exc.strerror})") from exc

    def send(self, name, *data, answer=0, settle=0.001):
        """One command to the chip. `settle` covers its busy time, as the busy line is not read here."""
        if name not in COMMANDS:
            raise RadioError(f"{name} is not a receive command")
        if name == "write_register" and (data[0] << 8 | data[1]) not in WRITABLE:
            raise RadioError("that register is not one receiving needs")
        out = bytes((COMMANDS[name], *data)) + bytes(answer)
        try:
            back = self.transfer(self.fd, out)
        except OSError as exc:
            raise RadioError(f"the radio's port gave an error ({exc.strerror})") from exc
        if settle:
            self.sleep(settle)
        return back[len(out) - answer:] if answer else b""

    def register(self, address, count=1):
        return self.send("read_register", address >> 8, address & 0xFF, 0, answer=count, settle=0)

    def write(self, address, data):
        self.send("write_register", address >> 8, address & 0xFF, *data)

    def start(self):
        """After a reset. The board feeds its clock from DIO3 and switches its aerial with DIO2, as its Meshtastic
        settings say (DIO3_TCXO_VOLTAGE, which Meshtastic takes as 1.8 V, and DIO2_AS_RF_SWITCH)."""
        self.send("standby", 0)
        self.send("tcxo", 0x02, *(320).to_bytes(3, "big"))          # 1.8 V, 5 ms to start
        self.send("calibrate", 0x7F, settle=0.02)
        self.send("clear_errors", 0, 0)
        self.send("rf_switch", 1)
        self.send("packet_type", 1)
        self.send("buffer_base", 0, 0)
        every = RX_DONE | HEADER_VALID | HEADER_ERROR | CRC_ERROR
        self.send("irq_params", *every.to_bytes(2, "big"), 0, 0, 0, 0, 0, 0)

    def tune(self, mhz, sf, khz=125, down=False):
        """Listen here until told otherwise. Networks send with the signal's direction flipped, so devices do not hear
        each other, and one setting hears only one of the two."""
        self.send("standby", 0)
        self.send("calibrate_image", *((0xE1, 0xE9) if mhz > 900 else (0xD7, 0xDB)), settle=0.02)
        self.send("frequency", *steps(mhz).to_bytes(4, "big"))
        self.send("modulation", sf, BANDWIDTH[khz], 1, int(2 ** sf / khz > 16))     # slow symbols need the drift setting
        self.send("packet", 0, 8, 0, 255, int(not down), int(down))
        polarity = self.register(IQ_POLARITY)[0]
        self.write(IQ_POLARITY, (polarity & ~4 if down else polarity | 4,))
        self.write(SYNC_WORD, PUBLIC_SYNC.to_bytes(2, "big"))
        self.write(RX_GAIN, (0x96,))
        self.send("clear_irq", 0xFF, 0xFF)
        self.send("receive", 0xFF, 0xFF, 0xFF, settle=0.02)
        self.pending = False
        if int.from_bytes(self.register(SYNC_WORD, 2), "big") != PUBLIC_SYNC or not self.listening():
            raise RadioError("the radio did not start listening. Check the LoRa rail is on and the board is seated"
                             + (" (its clock did not start)" if self.clock_failed() else ""))

    def clock_failed(self):
        errors = int.from_bytes(self.send("get_errors", 0, answer=2, settle=0), "big")
        return errors != 0xFFFF and bool(errors & 0x20)

    def listening(self):
        return self.send("status", answer=1, settle=0)[0] >> 4 & 7 == 5

    def poll(self):
        """None, 'bad' for a damaged frame, or {'raw', 'crc', 'rssi', 'snr'}."""
        irq = int.from_bytes(self.send("get_irq", 0, answer=2, settle=0), "big")
        if not irq or irq == 0xFFFF:
            return None
        self.pending = bool(irq & HEADER_VALID and not irq & RX_DONE)
        if not irq & (RX_DONE | HEADER_ERROR | CRC_ERROR):
            return None
        found = "bad"
        if irq & RX_DONE and not irq & CRC_ERROR:
            size, start = self.send("buffer_status", 0, answer=2, settle=0)
            raw = self.send("read_buffer", start, 0, answer=size, settle=0) if size else b""
            level, ratio, _ = self.send("packet_status", 0, answer=3, settle=0)
            found = {"raw": raw, "crc": bool(self.register(HEADER_CRC)[0] & 0x10), "rssi": -level / 2,
                     "snr": (ratio - 256 if ratio > 127 else ratio) / 4}
        self.send("clear_irq", 0xFF, 0xFF, settle=0)
        self.pending = False
        return found

    def close(self, quiet=True):
        """Stop listening. `quiet` False leaves the chip alone, for when another program has it now."""
        try:
            if quiet:
                self.send("standby", 0)
        except RadioError:
            pass
        finally:
            os.close(self.fd)


if __name__ == "__main__":
    print(probe())
