#!/usr/bin/env python3
"""Build the optional "AI drive" patch for F-Zero 99 1.5.6 (exefs IPS).

In an online race the game parks every car that isn't the player's on the network controller, so
the server's AI racers (roster entries with node 0x402, see server/ --ai) would never drive.

This patch hooks the moment the race goes GO (FUN_0016b6d0 sets the car manager to state 4 at
0x16b7f8). After that call it runs a copy of the game's own "all cars to autopilot" loop
(FUN_0012e1c8) with one extra condition: only cars whose node is 0x402 get the AI pilot
(FUN_00124448, without re-initialising it). The player's car and real players are never touched. The AI cars start from the grid
at GO, like everyone else.

The added code lives in zero padding at the end of the code segment (0x5a68d0..0x5a7000).

    python make_ai_patch.py <path to the 1.5.6 main executable as a flat image (main.reloc)>
    -> patches/ai-drive-1.5.6.ips and mod folders in out/

The flat image is only read to copy the game's own loop instructions; nothing from it is written
except those few instruction words, which the patch must contain anyway.
"""
import os
import struct
import sys

BUILD_ID = "BBB005CC4AF2C31F187E70BCEEF2EEFC9114FE0D"  # F-Zero 99 1.5.6
NSO_HEADER = 0x100  # IPS offsets are relative to the NSO file; the code starts after the header

GO_CALL = 0x16B7F8        # bl FUN_0012d2e4 (car manager state 4 = racing), scene in x19
SET_STATE = 0x12D2E4
CAR_LIST = 0x246990       # scene + 0x246990 = car list (as passed by FUN_0016cb78)
AUTOPILOT_LOOP = 0x12E1C8 # FUN_0012e1c8, copied below
IS_BUILTIN = 0x12500C
TO_AI_PILOT = 0x124448
CAVE = 0x5A68E0           # zero padding after the end of .text


def bl(pc, t): return 0x94000000 | (((t - pc) >> 2) & 0x3FFFFFF)
def b(pc, t): return 0x14000000 | (((t - pc) >> 2) & 0x3FFFFFF)
def bcond(pc, t, cond): return 0x54000000 | ((((t - pc) >> 2) & 0x7FFFF) << 5) | cond
def tbz0(pc, t, rt): return 0x36000000 | ((((t - pc) >> 2) & 0x3FFF) << 5) | rt  # tbz wRt, #0
EQ, NE = 0, 1


def build(orig):
    """orig(addr) -> the game's instruction word at addr."""
    words, labels, fix = [], {}, []
    def emit(w): words.append(w); return CAVE + 4 * (len(words) - 1)
    def here(): return CAVE + 4 * len(words)
    def copy(addr): return emit(orig(addr))

    # --- hook: original call, then the AI loop over scene + CAR_LIST -----------------------------
    emit(0xA9BF7BFD)                       # stp x29, x30, [sp, #-16]!
    emit(0x910003FD)                       # mov x29, sp
    fix.append((emit(0), "bl", SET_STATE)) # bl FUN_0012d2e4 (x0, w1 unchanged = original call)
    emit(0xD2800009 | ((CAR_LIST & 0xFFFF) << 5))        # movz x9, #lo
    emit(0xF2A00009 | ((CAR_LIST >> 16) << 5))           # movk x9, #hi, lsl #16
    emit(0x8B090260)                       # add x0, x19, x9
    fix.append((emit(0), "bl", "loop"))    # bl loop
    emit(0xA8C17BFD)                       # ldp x29, x30, [sp], #16
    emit(0xD65F03C0)                       # ret

    # --- loop: FUN_0012e1c8 with "node == 0x402" added, no autopilot flag ------------------------
    labels["loop"] = here()
    for a in range(0x12E1C8, 0x12E1E4, 4): copy(a)      # prologue .. cmp x8, x0
    fix.append((emit(0), "b.eq", "end"))                 # b.eq end            (was 0x12e1e4)
    for a in range(0x12E1E8, 0x12E200, 4): copy(a)      # ldrsw .. sub x20,x8,x21
    fix.append((emit(0), "b", "check"))                  # b check             (was 0x12e200)
    labels["next"] = here()
    for a in range(0x12E204, 0x12E21C, 4): copy(a)      # advance to the next car, cmp
    fix.append((emit(0), "b.eq", "end"))                 # b.eq end            (was 0x12e21c)
    labels["check"] = here()
    copy(0x12E220)                                       # mov x0, x20
    fix.append((emit(0), "bl", IS_BUILTIN))              # bl FUN_0012500c (still on built-in?)
    fix.append((emit(0), "tbz", "next"))                 # tbz w0, #0, next
    emit(0xF9400288)                                     # ldr  x8, [x20]       ; player entry
    emit(0x79400508)                                     # ldrh w8, [x8, #2]    ; node
    emit(0x7110091F)                                     # cmp  w8, #0x402      ; AI racer?
    fix.append((emit(0), "b.ne", "next"))                # b.ne next
    copy(0x12E22C)                                       # mov x0, x20
    emit(0x2A1F03E1)                                     # mov w1, wzr  (no re-init: keep the
                                                         # start-area spot and the AI data set up
                                                         # at race setup, as offline races do)
    fix.append((emit(0), "bl", TO_AI_PILOT))             # bl FUN_00124448 (AI pilot)
    fix.append((emit(0), "b", "next"))                   # b next
    labels["end"] = here()
    for a in range(0x12E240, 0x12E254, 4): copy(a)      # epilogue .. ret

    for pc, kind, t in fix:
        t = labels.get(t, t)
        w = {"bl": bl(pc, t), "b": b(pc, t), "b.eq": bcond(pc, t, EQ), "b.ne": bcond(pc, t, NE),
             "tbz": tbz0(pc, t, 0)}[kind]
        words[(pc - CAVE) // 4] = w
    return words


def ips(records):
    out = bytearray(b"PATCH")
    for offset, data in records:
        out += (offset + NSO_HEADER).to_bytes(3, "big") + len(data).to_bytes(2, "big") + data
    return bytes(out + b"EOF")


def main():
    image = open(sys.argv[1], "rb").read()
    orig = lambda a: struct.unpack_from("<I", image, a)[0]
    assert orig(GO_CALL) == bl(GO_CALL, SET_STATE), "not the expected 1.5.6 executable"
    assert orig(0x12E234) == bl(0x12E234, TO_AI_PILOT), "not the expected 1.5.6 executable"
    assert image[CAVE:CAVE + 0x100] == bytes(0x100), "cave area is not free"
    cave = b"".join(struct.pack("<I", w) for w in build(orig))
    data = ips([(GO_CALL, struct.pack("<I", bl(GO_CALL, CAVE))), (CAVE, cave)])
    for root in ("out/eden-load/0100CCF019C8C000/fz99 ai drive/exefs",
                 "out/ryujinx-mods/contents/0100CCF019C8C000/fz99 ai drive/exefs"):
        os.makedirs(root, exist_ok=True)
        open(os.path.join(root, BUILD_ID + ".ips"), "wb").write(data)
    os.makedirs("patches", exist_ok=True)
    open("patches/ai-drive-1.5.6.ips", "wb").write(data)
    print("wrote patches/ai-drive-1.5.6.ips (%d bytes, %d cave instructions)" % (len(data), len(cave) // 4))


if __name__ == "__main__":
    main()
