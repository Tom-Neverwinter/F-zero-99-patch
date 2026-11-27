#!/usr/bin/env python3
"""Generate the F-Zero 99 online patch for a given server address.

usage:  python make_patch.py <server address>      e.g.  python make_patch.py 203.0.113.5:8080
Writes ready-to-copy mod folders into ./out/ for Eden/yuzu-based and Ryujinx-based emulators.
Standard library only.
"""
import os
import sys

TITLE_ID = "0100CCF019C8C000"
MOD_NAME = "nex99 online"

# Per game build: main NSO build id, address of the NEX login hostname format string
# ("g%08x-%%.s.n.srv.nintendo.net", 30 bytes) and of the login URL format ("https://%s/", 12 bytes).
BUILDS = [
    ("1.0.0", "83F7DC0EC25FEEB664A67712D85C7329137A155A", 0x5F9CE6, 0x618617),
    ("1.5.6", "BBB005CC4AF2C31F187E70BCEEF2EEFC9114FE0D", 0x6EE053, 0x71282D),
]
HOST_SLOT = 30        # bytes available for the address, including the terminating NUL
NSO_HEADER = 0x100    # IPS offsets for exefs patches are relative to the NSO header


def record(offset, data):
    return offset.to_bytes(3, "big") + len(data).to_bytes(2, "big") + data


def build_ips(addr, host_fmt, url_fmt):
    host = addr.encode("ascii").ljust(HOST_SLOT, b"\0")
    url = b"http://%s/\0\0"  # replaces "https://%s/\0": plain WebSocket, no TLS
    assert len(host) == HOST_SLOT and len(url) == 12
    return b"PATCH" + record(host_fmt + NSO_HEADER, host) + record(url_fmt + NSO_HEADER, url) + b"EOF"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    addr = sys.argv[1]
    if len(addr) > HOST_SLOT - 1 or not addr.isascii() or "%" in addr:
        sys.exit(f"address must be plain ASCII, no '%', at most {HOST_SLOT - 1} characters")
    for version, build_id, host_fmt, url_fmt in BUILDS:
        ips = build_ips(addr, host_fmt, url_fmt)
        for base in (os.path.join("out", "eden-load", TITLE_ID, MOD_NAME, "exefs"),
                     os.path.join("out", "ryujinx-mods", "contents", TITLE_ID, MOD_NAME, "exefs")):
            os.makedirs(base, exist_ok=True)
            with open(os.path.join(base, build_id + ".ips"), "wb") as f:
                f.write(ips)
        print(f"F-Zero 99 {version} ({build_id[:8]}) -> {addr}")
    print("done: copy the folder from out/ into your emulator (see README)")


if __name__ == "__main__":
    main()
