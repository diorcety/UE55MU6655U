#!/usr/bin/env python3
"""Enable the TV debug interface by running the Bus Pirate IR script.

The TV needs the IR sequence MUTE, 3, 6, 9, EXIT to turn on debug mode.  The
Bus Pirate stores that sequence as a script on its drive (default:
irdebug.scr).  This script runs it through the Bus Pirate terminal port.

Hardware for this step:
    IO0 -> 1 kOhm -> TV IR pin
    GND -> GND
Let the TV run for about 30 seconds before sending the IR sequence.

Usage:
    ./tv_debug_on.py [-p PORT] [-s SCRIPT] [-y]

Options:
    -p, --port PORT     Bus Pirate terminal port (default: BPIO2 terminal
                        by-id ...-if00, BUSPIRATE_PORT, or auto-detect)
    -s, --script FILE   Bus Pirate script file (default: irdebug.scr)
    -y, --yes           do not ask about the wiring

The debug mode notes say to repeat this before each test.  For the serial
dump/exploit step, connect:
    IO4 -> 1 kOhm -> TV RX
    IO5 <- TV TX
    GND -> GND
VOUT is not connected.  The serial unlock codes 20175686 / 20089999 are sent
by buspirate_wrapper.py.
"""

import argparse
import glob
import os
import re
import sys
import time

# Terminal port of the Bus Pirate 6 (BPIO2 is ...-if02).
DEFAULT_PORT = (
    "/dev/serial/by-id/usb-Bus_Pirate_Bus_Pirate_6_6buspirate-if00"
)

ANY_PROMPT = r"(\(Y/n\)|[A-Za-z0-9]+(-\([^)]*\))?>\s)"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x1b\x07]*(?:\x07|\x1b\\)")


def clean(text: str) -> str:
    """Remove terminal escape codes from Bus Pirate output."""
    return ANSI_RE.sub("", text)


def read_until(sp, pattern: str, seconds: float):
    """Read until regex pattern matches stably, or time runs out."""
    deadline = time.time() + seconds
    text = ""
    cleaned = ""
    settled = False
    while time.time() < deadline:
        n = sp.in_waiting
        if n:
            text += sp.read(n).decode("latin1", "replace")
            cleaned = clean(text)
        if re.search(pattern, cleaned, re.S):
            if settled:
                return True, cleaned
            settled = True       # wait once more: a partial redraw can match
            time.sleep(0.2)
            continue
        settled = False
        time.sleep(0.01)
    return False, cleaned


def send_line(sp, line: str) -> None:
    """Send one Bus Pirate terminal command with CR."""
    sp.write((line + "\r").encode("latin1"))
    sp.flush()


def get_prompt(sp, seconds: float) -> bool:
    """Get a Bus Pirate prompt; answer a (Y/n) prompt with 'n'."""
    send_line(sp, "")
    ok, text = read_until(sp, ANY_PROMPT, seconds)
    if ok and re.search(r"\(Y/n\)", text):
        send_line(sp, "n")
        ok, _ = read_until(sp, r"[A-Za-z0-9]+>\s", 4)
    return ok


def find_port(explicit: str | None) -> str | None:
    """Pick the Bus Pirate terminal port."""
    if explicit:
        return explicit
    env = os.environ.get("BUSPIRATE_PORT") or os.environ.get("PORT")
    if env:
        return env
    if os.path.exists(DEFAULT_PORT):
        return DEFAULT_PORT
    for pattern in ("/dev/ttyACM*", "/dev/ttyUSB*"):
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[0]
    return None


def run(port: str, script: str) -> int:
    """Run one Bus Pirate script and release the pins afterwards."""
    code = 2
    release = False
    sp = None
    try:
        import serial

        sp = serial.Serial(
            port,
            115200,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0,
            write_timeout=1,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        )
        try:
            sp.dtr = True       # Bus Pirate needs DTR/RTS or it drops output
            sp.rts = True
        except Exception:
            pass

        ready = get_prompt(sp, 3)
        if not ready:
            # Newer firmware can leave the terminal on UART bridge mode.
            try:
                sp.send_break(0.3)
            except Exception:
                time.sleep(0.3)
            ready = get_prompt(sp, 2)
        if not ready:
            print("Bus Pirate is still in bridge mode. "
                  "Press its button once (waiting 30 s)...", flush=True)
            deadline = time.time() + 30
            while not ready and time.time() < deadline:
                ready = get_prompt(sp, 1.5)

        if not ready:
            print(f"STOP: no prompt from the Bus Pirate on {port}.")
        else:
            print(f"Running {script} on the Bus Pirate, about 5 s...",
                  flush=True)
            release = True
            send_line(sp, "script " + script)
            # Send nothing while it runs: any character aborts the script.
            ok, text = read_until(
                sp, r"(?s)# finished.*[A-Za-z0-9]+>\s", 20
            )
            if not ok:
                print(f"STOP: '# finished' not seen. "
                      f"Is {script} on the Bus Pirate drive?\n{text}")
            elif re.search(r"\berror\b", text, re.I):
                print(f"STOP: the Bus Pirate reported an error.\n{text}")
            else:
                print("Codes sent. Waiting 10 s for the TV to save...",
                      flush=True)
                time.sleep(10)
                code = 0
    except Exception as exc:
        sys.stderr.write(f"tv_debug_on: cannot open {port}: {exc}\n")
    finally:
        if sp is not None and sp.is_open:
            try:
                if release:
                    send_line(sp, "m hiz")
                    ok, _ = read_until(sp, r"HiZ>\s", 5)
                    if ok:
                        print("Bus Pirate pins released (HiZ).")
                    else:
                        print("WARNING: HiZ not confirmed. "
                              "Type 'm hiz' in a terminal before rewiring.")
                        code = 2
            finally:
                sp.close()
    return code


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-p", "--port", help="Bus Pirate terminal port")
    ap.add_argument("-s", "--script", default="irdebug.scr",
                    help="Bus Pirate script file (default: irdebug.scr)")
    ap.add_argument("-y", "--yes", action="store_true",
                    help="do not ask about the wiring")
    args = ap.parse_args()

    port = find_port(args.port)
    if not port or not os.path.exists(port):
        print("tv_debug_on: no Bus Pirate serial port found "
              "(use -p PORT or BUSPIRATE_PORT)", file=sys.stderr)
        return 2

    if not args.yes:
        print("The Bus Pirate will drive ALL its IO pins. Check:")
        print("  - IO0 -> 1 kOhm -> TV IR pin, and GND -> GND")
        print("  - the TV has been plugged in for 30 s")
        answer = input("All correct? (y/n) ")
        if not re.match(r"^[yYoO]", answer):
            print("Stopped, nothing sent.")
            return 1

    code = run(port, args.script)
    if code == 0:
        print()
        print("NEXT: wire the serial port:")
        print("  IO4 -> 1 kOhm -> TV RX, IO5 <- TV TX, GND -> GND")
        print("  VOUT not connected. Never use MICOM and DEBUG together.")
        print("Then run:")
        print('  ./buspirate_wrapper.py "id;ls;id" > uart_capture.txt')
    return code


if __name__ == "__main__":
    sys.exit(main())
