# F-Zero 99 online patch

A small exefs patch that lets **F-Zero 99** on Switch emulators (Eden and other yuzu-based
emulators, Ryujinx-based emulators) connect to a **community-run game server** instead of
Nintendo's. Emulators can't use Nintendo Switch Online, so this is the only way to play online.

You need your own legal copy of F-Zero 99, your own keys and firmware, and a server to connect to.
This repository contains **no Nintendo code or assets**.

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
| 1.5.6 | `BBB005CC4AF2C31F187E70BCEEF2EEFC9114FE0D` | same patch, checked against the game files; not yet run |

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

Early. Login, the online menu and leaderboards work against the test server. Matchmaking and
races have not been tested yet.

## Disclaimer

Not affiliated with or endorsed by Nintendo. F-Zero is a trademark of Nintendo.
