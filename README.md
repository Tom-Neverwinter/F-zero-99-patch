# F-Zero 99 online patch

A small exefs patch that lets **F-Zero 99** on Switch emulators (Eden and other yuzu-based
emulators, Ryujinx-based emulators) connect to a **community-run game server** instead of
Nintendo's. Emulators can't use Nintendo Switch Online, so this is the only way to play online.

You need your own legal copy of F-Zero 99, your own keys and firmware, and a server to connect to.
This repository contains **no Nintendo code or assets**.

The repository has three parts:

| Part | What it is | License |
|---|---|---|
| `make_patch.py`, `patches/` | The game patch | MIT |
| [`server/`](server/) | A community server you can run yourself: login, matchmaking and the race server | AGPL-3.0, based on kinnay/SMB35 |
| [`docs/PROTOCOL.md`](docs/PROTOCOL.md) | The online protocol, as reverse-engineered | |

## What the patch changes

Each `.ips` file is 86 bytes and replaces a few short text strings in the game's executable:

| Original | Patched | Why |
|---|---|---|
| `g%08x-%%.s.n.srv.nintendo.net` | the server's address, e.g. `203.0.113.5:8080` | connect to the community server |
| `https://%s/` | `http://%s/` | plain WebSocket, so the emulator's TLS layer isn't needed |
| the game's NEX access key (2 copies) | `nex99fz0` | a public key of our own, so servers never need Nintendo's |

It doesn't add or change any code.

| Game version | Build ID | Status |
|---|---|---|
| 1.0.0 | `83F7DC0EC25FEEB664A67712D85C7329137A155A` | tested in Eden: login, online menu, leaderboards |
| 1.5.6 | `BBB005CC4AF2C31F187E70BCEEF2EEFC9114FE0D` | tested in Eden: full races against `server/` |

## Use

1. Make a patch for your server's address (the prebuilt one in `patches/` points at `127.0.0.1:8080`,
   i.e. a server on the same PC):

   ```
   python make_patch.py <server-ip>:<port>
   ```

2. Copy the generated mod folder into your emulator:
   - **Eden / yuzu forks:** `out/eden-load/0100CCF019C8C000/nex99 online` →
     `%APPDATA%\eden\load\0100CCF019C8C000\` (or *Open Mod Data Location* in the game's right-click menu)
   - **Ryujinx forks:** `out/ryujinx-mods/contents/0100CCF019C8C000/nex99 online` →
     `%APPDATA%\Ryujinx\mods\contents\0100CCF019C8C000\`
3. In Eden: **Emulation > Configure > Network**, untick *Enable Airplane Mode*.
4. Make sure the mod is ticked under the game's *Properties > Add-Ons*, start the game and press A.

## Status

With game 1.5.6 in Eden against `server/`, a full online race works for one player:

- login and matchmaking;
- the 99-player queue;
- the track vote, with countdown and winner;
- the race, with finish, crash-out and results;
- optional AI racers.

Not yet done:

- **Multiplayer** between two games is untested.
- **Points/XP on the results screen.**
- **Mini Prix events** stop after the first race.

See [`server/README.md`](server/README.md).

## Disclaimer

Not affiliated with or endorsed by Nintendo. F-Zero is a trademark of Nintendo.
