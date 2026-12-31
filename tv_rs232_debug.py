#!/usr/bin/env python3
"""Set the TV "RS232 jack" setting to Debug (0) once, over BPIO2.

This sends the TIFADaemon setting frame at 9600 baud:

    1F 08 83 00 8B

The frame is sent every 0.6 s from 4.0 s to 9.0 s after the first TV byte.
The TV confirms with "OpCode[0X83] Result[1]" or the raw reply
1F 0C 83 01 8E.  The next boot should show "RS232 is 0".

WARNING: the first frame also resets picture and sound settings and writes
4 factory items back to their default values.  It was ALREADY RUN once on
this TV.  Do not run this script again unless needed.

Hardware (serial wiring, TV debug mode enabled first):
    IO4 -> 1 kOhm -> TV RX
    IO5 <- TV TX
    GND -> GND
    VOUT not connected

Usage:
    ./tv_rs232_debug.py -y
    ./tv_rs232_debug.py -p /dev/serial/by-id/...-if02 -y

The script resets the TV through BPIO2 IO7, so the boot timing starts fresh.
TV UART bytes go to stdout; status messages go to stderr.
"""

import argparse
import os
import re
import sys
import time

DEFAULT_PORT = (
    "/dev/serial/by-id/usb-Bus_Pirate_Bus_Pirate_6_6buspirate-if02"
)

# Length 1 << 3, command 0x83, data 0, checksum = XOR of middle bytes:
#   0x08 ^ 0x83 ^ 0x00 = 0x8B
#   0x0C ^ 0x83 ^ 0x01 = 0x8E
#   0x0C ^ 0x83 ^ 0x00 = 0x8F
DEBUG_FRAME = bytes.fromhex("1f0883008b")
RAW_SAVED = bytes.fromhex("1f0c83018e")
RAW_REFUSED = bytes.fromhex("1f0c83008f")

FIRST_FRAME = 4.0       # seconds after first TV byte
LAST_FRAME = 9.0
FRAME_PERIOD = 0.6
WAIT_RESULT = 12.0      # seconds after first TV byte


def read_async(client) -> bytes:
    """Drain all available BPIO2 UART bytes."""
    out = bytearray()
    while True:
        item = client.check_async_data(timeout=0)
        if not item:
            break
        data = item.get("data_read")
        if data:
            out.extend(bytes(data))
    return bytes(out)


def reset_tv(client) -> None:
    """Pulse BPIO2 IO7 (NRESET) low, then release it to input/HiZ."""
    if not client.configuration_request(
        io_direction_mask=0x80,
        io_direction=0x80,
        io_value_mask=0x80,
        io_value=0x00,
    ):
        raise SystemExit("IO7 low failed")
    time.sleep(0.3)
    if not client.configuration_request(
        io_direction_mask=0x80, io_direction=0x00
    ):
        raise SystemExit("IO7 reset release failed")
    client.clear_async_queue()


def check_reply(data: bytes):
    """Return 'saved', 'refused', or None from the captured UART bytes."""
    if RAW_SAVED in data:
        return "saved"
    if RAW_REFUSED in data:
        return "refused"
    text = data.replace(b"\x00", b"").decode("latin1", "replace")
    if re.search(r"OpCode\[0X83\]\s*Result\[1\]", text, re.I):
        return "saved"
    if re.search(r"OpCode\[0X83\]\s*Result\[0\]", text, re.I):
        return "refused"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-p", "--port",
                    default=os.environ.get("BPIO2_PORT", DEFAULT_PORT),
                    help="Bus Pirate BPIO2 port")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="skip the side-effect warning")
    args = ap.parse_args()

    if not args.yes:
        print("WARNING: RS232 jack was already set to Debug (0) once.")
        print("The first frame resets picture/sound and 4 factory items.")
        answer = input("Run the setting frame again? (y/n) ")
        if not re.match(r"^[yYoO]", answer):
            print("Stopped, nothing sent.")
            return 1

    def log(*a) -> None:
        print(*a, file=sys.stderr, flush=True)

    from pybpio.bpio_client import BPIOClient
    from pybpio.bpio_uart import BPIOUART

    with BPIOClient(args.port) as client:
        uart = BPIOUART(client)
        ok = uart.configure(
            speed=9600,
            data_bits=8,
            parity=False,
            stop_bits=1,
            psu_enable=True,
            psu_set_mv=3300,
            psu_set_ma=50,
        )
        if not ok:
            raise SystemExit("UART configuration failed")
        uart._stop_async_monitoring()

        reset_tv(client)
        log("TV reset via IO7; waiting for first TV byte at 9600...")

        capture = bytearray()
        first = None
        boot_deadline = time.time() + 15.0
        while time.time() < boot_deadline:
            data = read_async(client)
            if data:
                capture.extend(data)
                sys.stdout.buffer.write(data.replace(b"\x00", b""))
                sys.stdout.buffer.flush()
                if any(b != 0 for b in data):
                    first = time.time()
                    break
            else:
                time.sleep(0.005)

        if first is None:
            log("STOP: no TV byte seen within 15 s.")
            client.configuration_request(psu_disable=True)
            return 2

        next_frame = first + FIRST_FRAME
        last_frame = first + LAST_FRAME
        deadline = first + WAIT_RESULT
        tries = 0
        result = None

        while time.time() < deadline:
            data = read_async(client)
            if data:
                capture.extend(data)
                sys.stdout.buffer.write(data.replace(b"\x00", b""))
                sys.stdout.buffer.flush()
                result = check_reply(bytes(capture))
                if result:
                    break

            now = time.time()
            if now >= next_frame and next_frame < last_frame:
                if uart.write(DEBUG_FRAME) is False:
                    raise SystemExit("UART write failed")
                tries += 1
                log(f"{now - first:.2f} s after first byte: "
                    f"frame 1F 08 83 00 8B sent, try {tries}")
                next_frame += FRAME_PERIOD
            else:
                time.sleep(0.005)

        client.configuration_request(psu_disable=True)
        if result is None:
            result = check_reply(bytes(capture))

        if result == "saved":
            log("SAVED: TV answered Result[1]. RS232 jack = Debug (0).")
            return 0
        if result == "refused":
            log("FAILED: TV answered Result[0]; setting was not saved.")
            return 1
        log(f"No result seen after {tries} frame(s).")
        return 1


if __name__ == "__main__":
    sys.exit(main())
