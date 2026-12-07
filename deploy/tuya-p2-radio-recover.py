#!/usr/bin/env python3
"""Reset the USB Bluetooth adapter when it stops radiating.

The RTL8761B can log ``Unexpected advertising set terminated event`` and then
keep accepting HCI commands while no advertisements leave the radio. Home
Assistant cannot see that from the HCI responses, so watch the kernel log and
rebind the dedicated btusb interface. Home Assistant reopens the adapter on the
next command; no container restart is needed.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import time

HCI = "hci0"
EVENT = "Unexpected advertising set terminated event"
DEBOUNCE_SECONDS = 15.0
BTUSB = pathlib.Path("/sys/bus/usb/drivers/btusb")


def adapter_interface() -> str:
    """Return the btusb interface name, for example ``1-3:1.0``."""
    device = pathlib.Path(f"/sys/class/bluetooth/{HCI}/device").resolve()
    return device.name


def run(*args: str) -> None:
    subprocess.run(args, check=False)


def reset(interface: str) -> None:
    """Rebind the adapter and restore power/LE settings."""
    run("systemctl", "stop", "tuya-p2-radio-watch.timer")
    try:
        (BTUSB / "unbind").write_text(interface)
        time.sleep(2)
        (BTUSB / "bind").write_text(interface)
        time.sleep(4)
        run("systemctl", "restart", "tuya-p2-radio.service")
    finally:
        run("systemctl", "start", "tuya-p2-radio-watch.timer")


def main() -> int:
    try:
        interface = adapter_interface()
    except OSError as err:
        print(f"cannot find {HCI}: {err}", file=sys.stderr, flush=True)
        return 1

    last_reset = 0.0
    with subprocess.Popen(
        ["journalctl", "-k", "-f", "-n", "0", "-o", "cat"],
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    ) as journal:
        assert journal.stdout is not None
        for line in journal.stdout:
            if EVENT not in line:
                continue
            now = time.monotonic()
            if now - last_reset < DEBOUNCE_SECONDS:
                continue
            last_reset = now
            print(
                f"resetting {HCI} ({interface}) after: {line.strip()}",
                flush=True,
            )
            reset(interface)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
