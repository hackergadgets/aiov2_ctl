"""Ask the SX1262 on the AIO board whether it is there, with nothing sent over the air (#556).

Two commands from the chip's datasheet, both reads: GetStatus, and ReadRegister on the LoRa sync word, which holds a
known value from power-on. No mode is set and no register is written, so the radio stays in standby. Only for use
while no mesh program has the radio."""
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


if __name__ == "__main__":
    print(probe())
