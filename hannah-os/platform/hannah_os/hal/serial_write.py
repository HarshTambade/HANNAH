"""Write bytes to a serial port at a baud rate, raw mode, then exit.

Run by the broker as a fixed argument vector:
    python3 -m hannah_os.hal.serial_write PORT BAUD HEX
Prints one JSON line: {"port", "baud", "written"}. Standard library only
(termios), so it needs no tool on the system beyond Python.
"""
from __future__ import annotations

import json
import os
import sys
import termios

BAUD = {rate: getattr(termios, f"B{rate}") for rate in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400,
                                                      460800, 500000, 576000, 921600, 1000000, 1500000, 2000000)
        if hasattr(termios, f"B{rate}")}


def write(port: str, baud: int, data: bytes) -> int:
    if baud not in BAUD:
        raise ValueError(f"{baud} baud isn't supported here")
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, _ispeed, _ospeed, cc = attrs
        # cfmakeraw: no input processing, no output processing, 8 data bits, no echo or signals.
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP | termios.INLCR | termios.IGNCR
                   | termios.ICRNL | termios.IXON)
        oflag &= ~termios.OPOST
        lflag &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        cflag &= ~(termios.CSIZE | termios.PARENB)
        cflag |= termios.CS8 | termios.CLOCAL | termios.CREAD
        speed = BAUD[baud]
        termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, speed, speed, cc])
        os.set_blocking(fd, True)
        written = 0
        while written < len(data):
            written += os.write(fd, data[written:])
        termios.tcdrain(fd)
        return written
    finally:
        os.close(fd)


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        print("usage: serial_write PORT BAUD HEX", file=sys.stderr)
        return 2
    port, baud, data_hex = args
    try:
        written = write(port, int(baud), bytes.fromhex(data_hex))
    except (OSError, ValueError, termios.error) as error:
        print(f"serial write failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"port": port, "baud": int(baud), "written": written}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
