# F-Zero 99 community server

A server that replaces Nintendo's online service for **F-Zero 99**. Its two parts run in one Python
process:

- **NEX:** login, leaderboards, matchmaking.
- **Eagle:** the race server. It runs the queue, track vote, race start, finish and results.

It is based on [kinnay/SMB35](https://github.com/kinnay/SMB35) and
[NintendoClients](https://github.com/kinnay/NintendoClients). It is licensed **AGPL-3.0** (see
`LICENSE`), so if you run a modified version for other people, you must share your changes.

## Run

Python 3.11 or newer:

```
pip install -r requirements.txt
python main.py --host <address players use to reach this PC>
```

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Address that goes into the race-server URL sent to players. Use your LAN or public IP when others join. |
| `--port` | 8080 | Game server port. Must match the address in the game patch. |
| `--eagle-port` | 8081 | Race server port. |
| `--dashboard-port` | 8082 | Simple status page. |
| `--ai N` | 0 | Adds N AI racers (the game's own "fake players") to every race, up to 98. |

Each player needs the game patch from this repo, made for the server's `--host:--port`.

## What works (tested with one player in Eden, game 1.5.6)

- Login, leaderboards, matchmaking.
- Queue, track vote (two real layouts, server-driven countdown, majority wins), race start.
- Finish detection (lap count from the race settings), crash-outs, results screen.
- AI racers with `--ai`.

## Not done yet

- **Multiplayer.** Players' positions are relayed to each other (wire 87), but this is untested with
  two games.
- **Points/XP on the results screen**, and a full ranking.
- **Mini Prix / Classic Mini Prix:** only race 1 of an event is started.
- **Race-config block (wire 51):** sent as zeros.
- **Most player-card fields:** sent as zeros.

The message-by-message protocol is in [`../docs/PROTOCOL.md`](../docs/PROTOCOL.md).
