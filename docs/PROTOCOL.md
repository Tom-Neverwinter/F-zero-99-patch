# F-Zero 99 online protocol notes

Reverse-engineered from F-Zero 99 **1.5.6** (executable build `BBB005CC…`). All addresses are
offsets in that executable. These notes are what `server/` implements.

## Overview

1. **NEX** (PRUDP Lite over WebSocket): login, Ranking2 leaderboards, then
   `MatchmakeExtension::AutoMatchmakeWithParam_Postpone`.
2. After matchmaking, the server sends NEX notification **type 200000** (revision 1, `m_mapParam`).
   The game connects to the URL with the token from it:

   | Field | Value |
   |---|---|
   | `param1` | gathering id |
   | `map` | `{"url": "ws://<host>:<eagle port>/<gid>", "token": <base64 JSON>}` |

3. **Eagle**, Nintendo's relay/game server for the 99 games, then runs the match. See
   [kinnay's Eagle protocol notes](https://github.com/kinnay/NintendoClients/wiki/Eagle-Protocol).

F-Zero 99's Eagle login values:

| Field | Value |
|---|---|
| eagle_version | 3 |
| app_version | `0x800000000000001F` |
| ddl_hash | `0x134b6949` |
| version string | `"2.5.5"` |
| N / M | 11 / 1024 |

## Eagle details F-Zero 99 depends on

| What | Requirement | If wrong |
|---|---|---|
| NodeNotice type 4 (all nodes) | Must include **node 0** (the server). libeagle `FUN_00217980` rejects the notice otherwise. | The server node never becomes "connected", every server RPC is dropped silently, and error 2623-0001 appears after about 9 s. |
| LOGIN_RESULT | `u32 result`, **`u8 status` = 1**, `u16 len` + user id. `FUN_000e9ee0` marks the race connection ready only if status is 1. | Stuck on the loading screen. |

## RPC encoding

- **Wire id** = decoder index + 16. Each payload starts with a 64-bit timestamp.
- Fields are packed MSB-first at their DDL bit widths.
- `bytes` = 8-bit length, then the bytes.
- Some arguments are **fixed-size arrays**. A payload that is too short fails to decode and is
  **dropped without any error**.
- The decoder is `FUN_000ea020`. Its callback table maps each index to a stub, and the stub calls a
  slot of the client vtable at `0xeb6908`.

## Match flow

C→S = game to server, S→C = server to game.

### Queue

| Dir | Wire | Payload | Meaning |
|---|---|---|---|
| C→S | 70 | s64 | Echo it back. |
| C→S | 71 | `int8:1 mode`, `int8:7 index`, bytes name, bytes settings (26), `uint8:3`, `uint8:1` | Race request. Mode 0: name is a layout. Mode 1: name is an event (e.g. `MiniPrix031`). The server relays it back as S→C 71. |
| C→S | 26 | name[32] + player fields | Player info. |
| S→C | 28 | **s8 count + exactly 4 entries** | Roster. Entry = name[32] followed by fields of these bit widths: `4 4 4 1 5 5 5 3 1 8 8 16 16 16 16 5 7 4 7 8 8 8 5 5 5`. See the next table. |
| S→C | 29 | 1 entry | Roster add, sent to the other players. |
| C→S | 27 | — | Unknown. |

Roster entry fields used by the game:

| Field | Meaning |
|---|---|
| 8 | Fake-player (AI) flag |
| 9 | Index into `FakePlayerInfoList` |
| 10 | **Racer slot** (unique per racer) |
| 11 | Node id (`0x402` = none) |

### Vote

| Dir | Wire | Payload | Meaning |
|---|---|---|---|
| S→C | 37 | 6 × u8: two options `[TrackId, VariationId, TrackType]` | Vote options. **Send after 71**, because 71 clears them. The first TrackId must be non-zero. |
| S→C | 55 | — | The vote countdown runs. |
| S→C | 59 | s16 | **The countdown digit.** The server sends 5, 4 … 0, one per second. |
| C→S | 56 | u8 | The player's highlighted option. |
| S→C | 38 | — | End of vote; locks the choice. |
| S→C | 39 | bytes: votes per option | Tally. The game then shows the winner. |

### Race decided and course load

| Dir | Wire | Payload | Meaning |
|---|---|---|---|
| S→C | 69 | s8 winner, bytes StageName, bytes settings | Race decided. |
| S→C | 51 | bytes (≥ 30) | Race config (meaning unknown). |
| S→C | 57 | bytes StageName, u32, s64 start time | With 69 and 51, this loads the course. **The AI cars start at this time.** |
| C→S | 34 | s8 | Unknown. |
| C→S | 40 | s64 | Course loaded. |

### Race

| Dir | Wire | Payload | Meaning |
|---|---|---|---|
| S→C | 60 | s64 delay (ms) from the packet timestamp | Race start. **Must count down to the same moment as wire 57's start time.** |
| C→S | 88 | every frame: race time (ms), x/y/z, 5 packed values, `f32` progress (laps), s16 | Player state. Relay it to the others as **S→C 87**: the first 9 fields, sourced from the sender's node. |
| C→S | 47 | u32, u32 | Unknown counter during the race (score?). |
| C→S | 61 | s8, s8 (seen `00 ff`) | Crashed out. |
| S→C | 81 | u8 racer slot, s64 finish time | A player finished. Detected when progress reaches the lap count. |
| S→C | 45 | — | Race over; the results screen follows. |

## 26-byte race settings

Field names come from the game (`FUN_001dd210`):

| Byte | Field | Byte | Field |
|---|---|---|---|
| 0 | lapCount | 10 | teamKOReward |
| 1 | rankCap | 11 | turboMomentumLoss |
| 2 | rankOutMode | 12 | turboSystemType |
| 3 | snailCPUMode | 13 | turboAvailability |
| 4 | gameType | 14 | superTurboType |
| 5 | gameSubType | 20 | difficulty |
| 6 | maxNumAIPlayers | 21 | forceAIVehicle |
| 7 | maxNumClients | 22 | aiColorMode |
| 8 | teamCount | 25 | aiFlightEnabled |
| 9 | teamCars | | |

## Tracks

TrackIds come from the game's list:

| ID | Track | ID | Track |
|---|---|---|---|
| 0 | INVALID | 13 | Port_Town_II |
| 1 | Mute_City_I | 14 | Red_Canyon_II |
| 2 | Big_Blue | 15 | Fire_Field |
| 3 | Sand_Ocean | 16–19 | Mystery_1..4 |
| 4 | Death_Wind_I | 20 | Mute_City_IV |
| 5 | Silence | 21 | Sand_Storm_I |
| 6 | Mute_City_II | 22 | Big_Blue_II |
| 7 | Port_Town_I | 23 | Sand_Storm_II |
| 8 | Red_Canyon_I | 24 | Silence_II |
| 9 | White_Land_I | | |
| 10 | White_Land_II | | |
| 11 | Mute_City_III | | |
| 12 | Death_Wind_II | | |

Layouts (StageNames such as `BB_BoostCircular`) and events come from the game's StageList; see
`server/fz99_data.py`.
