# F-Zero 99 community server. Based on kinnay/SMB35 (https://github.com/kinnay/SMB35, AGPL-3.0),
# modified for F-Zero 99. Licensed under the GNU Affero General Public License v3; see LICENSE.

from anynet import util, http, websocket, streams
import contextlib
import secrets
import fz99_data
import struct
import random
import hashlib
import base64
import anyio
import time
import hmac
import json

import logging
logger = logging.getLogger(__name__)


SIGNATURE_KEY = secrets.token_bytes(32)

# F-Zero 99 race layouts offered in the vote: (TrackId, VariationId, StageName), from the game's own
# StageList (1.5.6, IsRandomViable). TrackId indexes the game's list "INVALID_STAGE_ID, Mute_City_I,
# Big_Blue, ..." (FUN_00031620). The game maps a StageName back to its TrackId (FUN_001cce38) to show
# which option won, so the announced name must be the winner's.
# Only the standard layouts: 1.5.6 also lists Mirror/Frozen/Festival variants and the Mystery tracks,
# which look event-specific. Tracks 20-23 (MC4, SS1, BB2, SS2) need game version 1.5.x.
STAGES = [
	(1, 1, b"MC1_BoostCircular"), (1, 2, b"MC1_JumpDirtCircular"), (2, 1, b"BB_BoostCircular"),
	(2, 2, b"BB_JumpDirtCircular"), (3, 1, b"SO_JumpOverUnder"), (3, 2, b"SO_Runways"),
	(4, 1, b"DW1_BoostCircular"), (4, 2, b"DW1_MotoCross"), (6, 1, b"MC2_BoostCircular"),
	(6, 2, b"MC2_JumpDirtCircular"), (7, 1, b"PT1_Runways"), (7, 2, b"PT1_MotoCross"),
	(8, 1, b"RC1_MotoCross"), (8, 2, b"RC1_JumpOverUnder"), (9, 1, b"WL1_Runways"),
	(9, 2, b"WL1_Chicane"), (11, 1, b"MC3_BoostCircular"), (11, 2, b"MC3_JumpDirtCircular"),
	(12, 1, b"DW2_MotoCross"), (12, 2, b"DW2_JumpDirtCircular"), (13, 1, b"PT2_Chicane"),
	(13, 2, b"PT2_Runways"), (14, 1, b"RC2_JumpOverUnder"), (14, 2, b"RC2_Chicane"),
	(20, 1, b"MC4_BoostCircular"), (20, 3, b"MC4_Runways"), (21, 1, b"SS1_Motocross"),
	(21, 3, b"SS1_Runways"), (22, 1, b"BB2_JumpDirtCircular"), (22, 3, b"BB2_JumpOverUnder"),
	(23, 1, b"SS2_JumpOverUnder"), (23, 3, b"SS2_Chicane"),
]


# Wire 51 payload: the game's SystemData/RaceSettings (1.5.6 values), in the packed layout copied by
# FUN_000f0278 into the struct parsed by FUN_000f0188 (field names from that parser), little-endian:
RACE_SETTINGS_51 = struct.pack("<HfHHHfHHHff",
	100,      # Position update frequency
	3000.0,   # View size (u)
	10,       # Update rate (frames it takes to update all player dots)
	3,        # Type
	20,       # Max ranks below safe rank
	0.01,     # Max move rate
	1,        # Snail spawn mode
	3,        # Snail takeover mode
	1,        # Snail control mode
	0.8,      # Safe Car Progress for warning
	0.9)      # Safe Car Progress for referee
assert len(RACE_SETTINGS_51) == 30

NOISY_RPCS = (87, 88)  # per-frame player state; not logged

# Wire 88 (C->S, decoder case 0x48): player state, sent every frame during a race. Fields:
# race time (ms), x, y, z, 5 packed values, progress (float, laps; starts below 0 behind the line),
# s16 (energy?). Wire 87 (S->C, case 0x47) is the same without the last two fields.
STATE_FIELDS = [("s", 21), ("s", 22), ("s", 22), ("u", 13), ("u", 16), ("u", 16), ("u", 9), ("s", 4), ("u", 9), ("f", 32), ("s", 16)]
STATE87_BITS = sum(w for _, w in STATE_FIELDS[:9])


def parse_player_state(payload):
	bits = int.from_bytes(payload, "big")
	total = len(payload) * 8
	pos, out = 0, []
	for kind, width in STATE_FIELDS:
		value = (bits >> (total - pos - width)) & ((1 << width) - 1)
		pos += width
		if kind == "s" and value >> (width - 1):
			value -= 1 << width
		elif kind == "f":
			value = struct.unpack(">f", value.to_bytes(4, "big"))[0]
		out.append(value)
	return out


# Machine selection in a roster entry (FUN_000e8298 -> player slot +4/+6/+5/+7/+0xc, the same bytes
# the queue fills from the player's save in FUN_00175ea8): field 0 = machine (4 base machines), fields
# 1 and 2 = two per-machine choices (unknown, 4 bits), fields 4 and 5 = two per-machine effects
# (5 bits; the game has 28 thruster colours and 23 spin effects).
# shortcut: conservative ranges until each field's meaning and limit are confirmed.
def random_look():
	# Machine, car colour (f1, 0-15), decal (f2), turbo colour (f4, 28), spin colour (f5, 23); then the
	# pilot card (AchievementData counts): background f18 (80), border f6 (27), badges f19-21 (255 =
	# none, like a player without badges), car rotation f15 (11 or 13 like the built-in rivals).
	# Zeros there drew some AI cards as black boxes.
	return {0: random.randrange(4), 1: random.randrange(4), 2: random.randrange(4),
		4: random.randrange(23), 5: random.randrange(23),
		18: random.randrange(80), 6: random.randrange(27), 19: 255, 20: 255, 21: 255,
		15: random.choice((11, 13)),
		# Field 7 (3 bits) -> slot +0x44: an AI racer's start group. FUN_00014ff0 gives a fake player
		# start spot (value - 1); 0 means spot -1, i.e. no start-area spot (placed on the track).
		7: random.randint(1, 7)}


# --ai random: each race picks a size group, then a total number of racers in it.
RACE_SIZE_GROUPS = ((20, 40), (41, 70), (71, 99))  # small, medium, large


def pick_race_size():
	low, high = random.choice(RACE_SIZE_GROUPS)
	return random.randint(low, high)


# Extra layout groups for --tracks (all in the 1.5.6 romfs StageData): Mystery_1-4 (TrackId 16-19),
# StageList EventId 3 "Frozen" (winter) and EventId 2 "Festival" layouts.
# shortcut: event mirror layouts are left out (the vote sends TrackType 0); add them once the
# Mirror TrackType value is confirmed.
def stage_pool(groups):
	groups = {"standard", "mystery", "frozen", "festival"} if "all" in groups else set(groups)
	pool = list(STAGES) if "standard" in groups else []
	for track, variations in fz99_data.TRACK_STAGES.items():
		for variation, name in variations.items():
			if "Mirror" in name:
				continue
			if ("mystery" in groups and 16 <= track <= 19) or ("frozen" in groups and "Frozen" in name) 					or ("festival" in groups and "Festival" in name):
				pool.append((track, variation, name.encode()))
	assert len({t for t, _, _ in pool}) >= 2, "--tracks needs layouts on at least two tracks"
	return pool


def pick_vote_options():
	"""Two random layouts on different tracks (the game compares options by TrackId)."""
	first = random.choice(STAGES)
	second = random.choice([s for s in STAGES if s[0] != first[0]])
	return [first, second]

N = 11
M = 1024

EAGLE_VERSION = 3
APP_VERSION = 0
DDL_HASH = 0
VERSION_STRING = "2.0.4"


class PacketType:
	ACCEPTED = 0
	LOGIN_REQUEST = 1
	LOGIN_RESULT = 2
	CLIENT_READY = 3
	PING = 4
	PONG = 5
	NODE_NOTICE = 8
	DISCONNECTED = 9
	
	RPC = 16
	
	
class State:
	LOGIN_PHASE0 = 0
	LOGIN_PHASE1 = 1
	WAIT_READY = 2
	READY = 3
	DISCONNECTED = 4


def parse_token(token, server_id):
	token = json.loads(base64.b64decode(token).decode())
	if token["version"] != 1:
		raise ValueError("Token version is invalid")
	
	payload = token["payload"]
	signature = hmac.digest(
		SIGNATURE_KEY, json.dumps(payload).encode(),
		hashlib.sha256
	)
	
	if token["signature"] != base64.b64encode(signature).decode():
		raise ValueError("Token signature is invalid")
	
	if time.time() > int(payload["expires_at"]):
		raise ValueError("Token is expired")
	if payload["server_env"] != "lp1":
		raise ValueError("Token is for wrong environment")
	if payload["server_id"] != str(server_id):
		raise ValueError("Token is for different eagle server")
	return payload["user_id"]


class EagleClient:
	def __init__(self, server, client, node_id):
		self.server = server
		self.client = client
		self.node_id = node_id
		
		self.state = State.LOGIN_PHASE0
		self.token = ""
	
	async def process(self):
		await self.send_accepted()
		
		while self.state != State.DISCONNECTED:
			data = await self.client.recv()
			await self.process_packet(data)
	
	async def process_packet(self, data):
		stream = streams.BitStreamIn(data, ">")
		
		relay_type = stream.bits(2)
		payload_id = stream.bits(8)
		source_id = stream.bits(N)
		
		if relay_type > 2:
			raise ValueError("Invalid relay type: %i" %relay_type)
		
		relay = []
		if relay_type == 1:
			relay.append(stream.bits(N))
		elif relay_type == 2:
			for i in range(M):
				if stream.bit():
					relay.append(i)
		
		stream.bytealign()
		
		if payload_id not in NOISY_RPCS: logger.debug(
			"Received packet: source=%i type=%i size=%i relay=%i%s raw=%s",
			source_id, payload_id, stream.available(), relay_type,
			(" to=%s" %relay[:8]) if relay else "", data[:64].hex()
		)
		
		if payload_id == PacketType.LOGIN_REQUEST:
			await self.process_login_request(stream)
		elif payload_id == PacketType.CLIENT_READY:
			await self.process_client_ready(stream)
		elif payload_id == PacketType.PING:
			await self.process_ping(stream)
		elif payload_id == PacketType.DISCONNECTED:
			await self.process_disconnected(stream)
		elif payload_id >= PacketType.RPC:
			await self.process_rpc(stream, relay, payload_id)
		else:
			raise ValueError("Invalid payload id: %i" %payload_id)
	
	async def process_login_request(self, stream):
		phase = stream.bits(7)
		last_fragment = stream.bit()
		if phase == 0:
			await self.process_login_handshake(stream)
		elif phase == 1:
			await self.process_login_auth(stream, last_fragment)
		else:
			raise ValueError("Invalid login request phase: %i" %phase)
	
	async def process_login_handshake(self, stream):
		if self.state != State.LOGIN_PHASE0:
			raise RuntimeError("Received unexpected login request packet")
		
		connection_check = stream.bits(8)
		eagle_version = stream.bits(32)
		app_version = stream.bits(64)
		ddl_hash = stream.bits(32)
		version = stream.ascii(stream.bits(8))
		
		if connection_check != 0:
			raise ValueError("Login request has unexpected connection check")
		# F-Zero 99: the SMB35 values don't apply; log what the game sends instead of rejecting.
		logger.info(
			"Eagle login: eagle_version=%i app_version=%i ddl_hash=%#x version=%r",
			eagle_version, app_version, ddl_hash, version
		)
		
		self.state = State.LOGIN_PHASE1
	
	async def process_login_auth(self, stream, last_fragment):
		if self.state != State.LOGIN_PHASE1:
			raise RuntimeError("Received unexpected login request packet")
		
		self.token += stream.ascii(stream.bits(8))
		if last_fragment:
			user_id = parse_token(self.token, self.server.session_id)
			await self.send_login_result(user_id + "\0")
			
			self.state = State.WAIT_READY
			
	async def process_client_ready(self, stream):
		if self.state != State.WAIT_READY:
			raise RuntimeError("Received unexpected client ready packet")
		
		self.state = State.READY
		await self.server.mark_ready(self)
		# The race itself is driven by the client's own RPCs once its queue opens (see EagleServer.rpcs).

	async def send_tracks(self, tracks=((1, 0, 0), (2, 0, 0))):
		# The two tracks are the vote options; TrackId 0 in the first slot means "no vote" (see
		# FUN_0005375c), so use ids from 1.
		# Wire id 0x15 + 16 = 37 -> client ctx vtable 0xeb6908 slot 0xa0 (FUN_001970ac): sets the
		# "go" flag (client +0x916c) that moves the connecting screen on and stores the tracks (+0x903c).
		# Args: six uint8 = two tracks [TrackId 0..24, VariationId, TrackType].
		stream = streams.BitStreamOut(">")
		for t in tracks:
			for b in t:
				stream.bits(b, 8)
		logger.info("Sending tracks %s to node %i", tracks, self.node_id)
		await self.send_rpc(0, 0x15 + PacketType.RPC, stream.get())
	
		
	async def process_ping(self, stream):
		timer = stream.bits(64)
		await self.send_pong(timer)
		
	async def process_disconnected(self, stream):
		self.state = State.DISCONNECTED
	
	async def process_rpc(self, stream, target, rpc_id):
		if self.state != State.READY:
			raise RuntimeError("Received RPC request before client ready")
		
		if rpc_id not in NOISY_RPCS: logger.debug("RPC=%i Targets=%i Size=%i" %(rpc_id, len(target), stream.available()))
		
		time = stream.bits(64)
		payload = stream.readall()
		await self.server.relay_rpc(self, target, rpc_id, payload)
	
	async def send_accepted(self):
		stream = streams.BitStreamOut(">")
		stream.bits(self.node_id, 16)
		stream.bits(int(time.monotonic() * 1000), 64)
		await self.send(PacketType.ACCEPTED, stream.get())
		
	async def send_login_result(self, user_id):
		stream = streams.BitStreamOut(">")
		stream.bits(1, 32)
		# F-Zero 99 copies this byte into the login status struct (FUN_002399d4) and only marks the
		# race connection ready (FUN_000e9ee0 -> loading screen done) when it is 1. SMB35 sent 0.
		stream.bits(1, 8)
		stream.bits(len(user_id), 16)
		stream.ascii(user_id)
		await self.send(PacketType.LOGIN_RESULT, stream.get())
		
	async def send_pong(self, client_time):
		server_time = int(time.monotonic() * 1000)
		
		stream = streams.BitStreamOut(">")
		stream.bits(server_time, 64)
		stream.bits(client_time, 64)
		await self.send(PacketType.PONG, stream.get())
	
	async def send_node_added(self, node_id):
		stream = streams.BitStreamOut(">")
		stream.bits(0, 8)
		stream.bits(node_id, 16)
		stream.bits(int(time.monotonic() * 1000), 64)
		await self.send(PacketType.NODE_NOTICE, stream.get())
	
	async def send_node_removed(self, node_id):
		stream = streams.BitStreamOut(">")
		stream.bits(3, 8)
		stream.bits(node_id, 16)
		stream.bits(int(time.monotonic() * 1000), 64)
		await self.send(PacketType.NODE_NOTICE, stream.get())
		
	async def send_all_nodes(self, node_ids):
		stream = streams.BitStreamOut(">")
		stream.bits(4, 8)
		for i in range(M):
			# F-Zero 99 (libeagle 2.5.5) rejects this notice unless node 0, the server, is listed too;
			# it then marks the server node as connected so server RPCs are accepted.
			stream.bit(i == 0 or i in node_ids)
		stream.bits(int(time.monotonic() * 1000), 64)
		await self.send(PacketType.NODE_NOTICE, stream.get())
	
	async def send_rpc(self, source_id, rpc_id, payload):
		stream = streams.BitStreamOut(">")
		stream.bits(int(time.monotonic() * 1000), 64)
		stream.write(payload)
		await self.send(rpc_id, stream.get(), source_id)
	
	async def send(self, type, payload, source=0):
		if type not in NOISY_RPCS: logger.debug(
			"Sending packet: source=%i type=%i size=%i payload=%s",
			source, type, len(payload), bytes(payload)[:64].hex()
		)
		
		stream = streams.BitStreamOut(">")
		stream.bits(0, 2)
		stream.bits(type, 8)
		stream.bits(source, N)
		stream.bytealign()
		stream.write(payload)
		
		try:
			await self.client.send(stream.get())
		except util.StreamError:
			await self.server.remove_node(self)


class EagleServer:
	def __init__(self, router, session_id, group=None, ai_players=0):
		self.ai_players = ai_players  # AI fake players added to every roster (--ai)
		self.fake_indexes = []
		self.race_size = pick_race_size()
		self.fake_names = {}  # racer slot -> AI player name
		self.fake_looks = {}  # racer slot -> machine/cosmetic roster fields
		self.real_looks = {}  # node id -> machine fields from the player's wire 26
		self.final_votes = {}  # node id -> final vote (wire 34)
		self.state_log_second = {}  # node id -> last second a wire-88 sample was logged
		self.schedule_pairs = {}  # node id -> the vote pair the player's schedule expects (wire 26)
		self.router = router
		self.session_id = session_id
		self.group = group  # task group for timed sequences (vote countdown)
		self.votes = {}  # node id -> vote option index (wire 56)
		self.countdown_running = False
		self.race_name = b""  # name from the client's race request (wire 71): a layout or an event
		self.race_mode = 0
		self.race_settings = b""  # its 26-byte race settings
		self.vote_options = pick_vote_options()
		self.loaded = set()  # nodes that reported the course loaded (wire 40)
		self.race_start_time = 0
		self.finished = {}  # node id -> finish time in ms (from wire 88 progress)
		self.race_ended = False
		self.race_stats = {}  # node id -> (a, b) from wire 47
		self.race_started = False
		self.clients = {}
		self.node_id = 0
		
		self.close_request = anyio.Event()  # anyio 4 API
		
		self.names = {}  # node id -> 32-byte player name (from wire 26)

		# F-Zero 99 client -> server RPCs (wire id = decoder index + 16; see FZ99-ONLINE.md 11.4/11.5).
		self.rpcs = {
			26: self.on_player_info,
			27: self.on_ready,
			70: self.on_race_value,
			56: self.on_vote,
			88: self.on_player_state,
			61: self.on_crash_out,
			31: self.on_logged,
			47: self.on_race_stats,
			34: self.on_race_state,
			40: self.on_race_loaded,
			71: self.on_request_start_new_race,
		}
	
	async def start(self):
		path = "/%i" %self.session_id
		async with websocket.route(self.handle, self.router, path):
			await self.close_request.wait()
	
	async def stop(self):
		self.close_request.set()  # anyio 4: set() is not awaitable
		
	async def handle(self, client):
		self.node_id += 1
		if self.node_id < M:
			client = EagleClient(self, client, self.node_id)
			try:
				await client.process()
			except Exception:
				logger.exception("Eagle client %i failed", client.node_id)  # full trace while debugging F-Zero 99
			await self.remove_node(client)
	
	async def mark_ready(self, client):
		self.clients[client.node_id] = client
		
		await client.send_all_nodes(self.clients)
		
		for other in list(self.clients.values()):
			if other != client:
				await other.send_node_added(client.node_id)
	
	async def remove_node(self, client):
		if client.node_id in self.clients:
			del self.clients[client.node_id]
			
			for other in list(self.clients.values()):
				await other.send_node_removed(client.node_id)
	
	async def relay_rpc(self, source, targets, rpc_id, payload):
		if targets == [M]:
			targets = [c.node_id for c in self.clients.values() if c.state == State.READY and c != source]
		elif targets == [M + 1]:
			targets = [c.node_id for c in self.clients.values() if c.state == State.READY]
		
		for target in targets:
			if target == 0:
				await self.process_rpc(source, rpc_id, payload)
			elif target in self.clients:
				await self.clients[target].send_rpc(source.node_id, rpc_id, payload)
	
	async def process_rpc(self, client, rpc_id, payload):
		if rpc_id not in NOISY_RPCS: logger.info("Received RPC: %i", rpc_id)
		if rpc_id in self.rpcs:
			stream = streams.BitStreamIn(payload, ">")
			await self.rpcs[rpc_id](client, stream, payload)
		else:
			logger.warning("Unknown RPC: %i payload=%s", rpc_id, bytes(payload)[:64].hex())

	def ready_clients(self):
		return [c for c in self.clients.values() if c.state == State.READY]

	# Roster entry (decoder cases 0x0c/0x0d): name[32] then these field widths. Field 11 (the first
	# s16) lands at struct +0x2c, which the queue's roster callback reads as the node id.
	ENTRY_BITS = (4, 4, 4, 1, 5, 5, 5, 3, 1, 8, 8, 16, 16, 16, 16, 5, 7, 4, 7, 8, 8, 8, 5, 5, 5)
	ENTRY_NODE_FIELD = 11

	# Roster entry fields used by the game (FUN_000e8298 -> FUN_000e7020): field 8 (+0x28) = fake
	# player (AI) flag, field 9 (+0x29) = index into FakePlayerInfoList, field 10 (+0x2a) = racer
	# slot (must be unique per racer), field 11 (+0x2c) = node id (0x402 = none).
	ENTRY_FAKE_FIELD, ENTRY_FAKE_INDEX_FIELD, ENTRY_SLOT_FIELD = 8, 9, 10

	def write_entry(self, stream, node_id, slot=0, fake_index=None):
		if fake_index is not None:  # AI racer: a name from the game's own fake player list
			name = self.fake_names.get(slot, b"")
		else:
			name = self.names.get(node_id, b"Player %i" %node_id)
		for b in name[:32].ljust(32, b"\0"):
			stream.bits(b, 8)
		values = {self.ENTRY_NODE_FIELD: node_id, self.ENTRY_SLOT_FIELD: slot}
		if fake_index is not None:
			values[self.ENTRY_FAKE_FIELD] = 1
			values[self.ENTRY_FAKE_INDEX_FIELD] = fake_index
			values.update(self.fake_looks.get(slot, {}))
		else:
			values.update(self.real_looks.get(node_id, {}))
		for i, width in enumerate(self.ENTRY_BITS):
			# f17 (-> slot+0x3a) is the team number (counted per team by FUN_0010a470), 0 outside
			# Team mode. shortcut: f12 (-> slot+0x10) stays 0, meaning unknown (the local player's
			# own slot leaves it 0 too). AI cosmetic fields beyond random_look are 0.
			stream.bits(values.get(i, 0), width)

	def race_ai_count(self, real_players):
		"""AI racers for this race: --ai N is fixed; --ai random (-1) fills up to the race size."""
		if self.ai_players >= 0:
			return self.ai_players
		return max(0, self.race_size - real_players)
	
	def roster_entries(self):
		"""(node, slot, fake_index) for every racer: real players first, then AI fake players."""
		entries = [(c.node_id, slot, None) for slot, c in enumerate(self.ready_clients())]
		count = min(self.race_ai_count(len(entries)), 99 - len(entries), 128)
		if count > 0:
			if len(self.fake_indexes) != count:
				self.fake_indexes = random.sample(range(128), count)
				self.fake_names = {len(entries) + i: n.encode("utf-8")[:31] for i, n in
					enumerate(random.sample(fz99_data.FAKE_PLAYER_NAMES, count))}
				self.fake_looks = {len(entries) + i: random_look() for i in range(count)}
			entries += [(0x402, len(entries) + i, idx) for i, idx in enumerate(self.fake_indexes)]
		return entries

	async def on_player_info(self, client, stream, payload):
		# Wire 26: name[32] + player fields. Answer with the roster:
		#   wire 28 (count s8 + entries) to the joining player, wire 29 (one entry) to everyone else.
		self.names[client.node_id] = bytes(stream.bits(8) for _ in range(32)).rstrip(b"\0")
		# Then u32, u4 u4 u4 u5 u5 ...: the player's machine selection, the same widths as roster
		# fields 0, 1, 2, 4, 5 (machine + its choices). Copy them so the roster keeps the player's pick.
		value_b4 = stream.bits(32)  # FUN_000f6a94 -> FUN_000f7da4 (0 when absent)
		# Wire 26 order (FUN_0019550c -> FUN_00192cbc): machine, save+0x8548[m], save+0x8558[m],
		# +0x8568[m], +0x8578[m]. Roster field -> slot byte (FUN_000e8298): f0->+4, f1->+6, f2->+5,
		# f4->+7, f5->+0xc, and the queue fills +5 from 0x8548 and +6 from 0x8558 (FUN_00175ea8),
		# so 0x8548 goes to f2 and 0x8558 to f1.
		machine, c8548, c8558 = stream.bits(4), stream.bits(4), stream.bits(4)
		looks = {0: machine, 2: c8548, 1: c8558, 4: stream.bits(5), 5: stream.bits(5)}
		# Rest of wire 26 -> roster fields, per the local-player slot fill FUN_0018eae0 -> FUN_000e7020:
		# u1 f3, u16 f13 (SkillRating, save+0x8418), u16 f14 (level from XP save+0x8428,
		# FUN_001b2608), 6xu8 + u3 + u4 + u4 (not roster fields), u7 f16 (sum of 4 counters at
		# save+0x84e0, capped 100, FUN_001bc314), u1 (0), 3xu5 f22-24 = auto-emotes on KO / crash / finish
		# (save+0x93f0.., FUN_001bf098; 0 when the EmotesOn option, save+0x8594 bit 3, is off).
		looks[3], looks[13], looks[14] = stream.bits(1), stream.bits(16), stream.bits(16)
		# 6xu8 = the schedule's current vote pair, 2 x (TrackId, VariationId, TrackType) like wire 37
		# (FUN_000f2fc0, GameScheduleV1); u3 = feature bitmask (FUN_000f35a0); u4 u4 (FUN_000f39e0).
		pair = [stream.bits(8) for _ in range(6)]
		extra = (stream.bits(3), stream.bits(4), stream.bits(4))
		self.schedule_pairs[client.node_id] = pair
		logger.info("Node %i u32 %#x, schedule pair %s, extra %s", client.node_id, value_b4, pair, extra)
		looks[16] = stream.bits(7)
		stream.bits(1)
		looks[22], looks[23], looks[24] = stream.bits(5), stream.bits(5), stream.bits(5)
		looks[self.ENTRY_FAKE_INDEX_FIELD] = 0xFF  # real players: no FakePlayerInfoList entry
		self.real_looks.setdefault(client.node_id, {}).update(looks)
		logger.info("Node %i machine fields %s", client.node_id, self.real_looks[client.node_id])
		logger.info("Player info from node %i: name=%r", client.node_id, self.names[client.node_id])

		# Wire 28 (decoder case 0x0c) is s8 count + a FIXED array of 4 entries, so send chunks of 4 and
		# pad with node 0x402 ("no node"). A short payload fails to decode and is silently dropped.
		roster = self.roster_entries()
		for i in range(0, len(roster), 4):
			chunk = roster[i:i + 4]
			out = streams.BitStreamOut(">")
			out.bits(len(chunk), 8)
			for node_id, slot, fake in chunk + [(0x402, 0, None)] * (4 - len(chunk)):
				self.write_entry(out, node_id, slot, fake)
			await client.send_rpc(0, 0x0c + PacketType.RPC, out.get())

		slot = next(sl for node, sl, _ in roster if node == client.node_id)
		for other in self.ready_clients():
			if other != client:
				out = streams.BitStreamOut(">")
				self.write_entry(out, client.node_id, slot)
				await other.send_rpc(0, 0x0d + PacketType.RPC, out.get())

	async def on_ready(self, client, stream, payload):
		logger.info("Node %i sent wire 27 (no args)", client.node_id)

	async def on_race_value(self, client, stream, payload):
		# Wire 70: one s64; the client handler (FUN_000f1d44) stores it at client +0x9118. Echo to all.
		for c in self.ready_clients():
			await c.send_rpc(0, 70, payload)

	async def on_request_start_new_race(self, client, stream, payload):
		# Wire 71 from a client = its race proposal (course name + 26-byte settings). Act as Nintendo's
		# server: send the tracks (wire 37) and relay the request back to every player as server-sourced.
		# shortcut: first request wins and no player-count wait; add a lobby timer for real matches.
		# Order matters: the StartNewRace handler clears the vote tracks (ctx+0x9014, FUN_000fc944), and
		# the queue's "go" (FUN_0005375c) only opens voting when the first track id is non-zero.
		# Mode 1 (events such as Classic Mini Prix) fills ctx+0x9014 itself, so no tracks then.
		mode = payload[0] >> 7
		# int8:1 mode + int8:7 index (1 byte), bytes name, bytes settings, uint8:3, uint8:1.
		# Mode 0: name = a layout; mode 1: name = an event (e.g. MiniPrix031, ClassicMiniPrix031).
		n = payload[1]
		self.race_mode = mode
		self.race_name = bytes(payload[2:2 + n])
		self.race_settings = bytes(payload[3 + n:3 + n + payload[2 + n]])
		logger.info("Node %i requests a race (mode %i): %s", client.node_id, mode, bytes(payload).hex())
		if not self.countdown_running:  # a new race in the same session: reset per-race state
			self.votes, self.loaded, self.race_started = {}, set(), False
			self.finished, self.race_ended = {}, False
			self.race_stats = {}
			self.race_size = pick_race_size()  # with --ai random: total racers for this race
		self.vote_options = pick_vote_options()
		logger.info("Vote options: %s", [n for _, _, n in self.vote_options])
		for c in self.ready_clients():
			await c.send_rpc(0, 71, payload)
			if mode == 0:
				await c.send_tracks(tuple((t, v, 0) for t, v, _ in self.vote_options))
			# Wire 55 (no args, FUN_00197190): client +0x9170 = 1, which the queue copies to its
			# +0x6ed "countdown running" flag. The game then expects race-start bits (+0x91d7) within
			# 2400 frames, else error 0x22.
			await c.send_rpc(0, 0x27 + PacketType.RPC, b"")
		if not self.countdown_running and self.group is not None:
			self.countdown_running = True
			self.group.start_soon(self.vote_countdown)
	
	async def on_logged(self, client, stream, payload):
		# Wire 31 (idx 0x0f): sent twice before the start; the client handler for the same index
		# (FUN_00196fc8 -> FUN_000f2378) updates a player's settings, so relay it to the others.
		# s16, s8, then the machine's 6-byte pilot-card record (save+0x83f0 + machine*6, same order
		# as the rival cards: CarRotation, Background, Border, Badges[3]) sent as Background (f18),
		# Border (f6), Badges (f19-21), CarRotation (f15); keep them for rosters sent later.
		stream.bits(16); stream.bits(8)
		looks = self.real_looks.setdefault(client.node_id, {})
		looks[18], looks[6] = stream.bits(7), stream.bits(5)
		looks[19], looks[20], looks[21] = stream.bits(8), stream.bits(8), stream.bits(8)
		looks[15] = stream.bits(5)
		logger.info("Node %i sent wire 31: %s (relayed)", client.node_id, bytes(payload).hex())
		for other in self.ready_clients():
			if other != client:
				await other.send_rpc(client.node_id, 31, payload)
	
	def race_laps(self):
		# Byte 0 of the 26-byte race settings is lapCount (field names from FUN_001dd210: lapCount,
		# rankCap, rankOutMode, snailCPUMode, gameType, gameSubType, maxNumAIPlayers, maxNumClients,
		# teamCount, ...). It is 4 in every capture.
		laps = self.race_settings[0] if self.race_settings else 4
		return laps if 1 <= laps <= 9 else 4
	
	async def on_player_state(self, client, stream, payload):
		# Relay to the other players as wire 87 (same fields minus progress and the last s16), sourced
		# from the sending node so their games know whose machine it is.
		if len(payload) * 8 >= STATE87_BITS:
			value = int.from_bytes(payload, "big") >> (len(payload) * 8 - STATE87_BITS)
			pad = (-STATE87_BITS) % 8
			relay = (value << pad).to_bytes((STATE87_BITS + pad) // 8, "big")
			for other in self.ready_clients():
				if other != client:
					await other.send_rpc(client.node_id, 0x47 + PacketType.RPC, relay)
		if not self.race_started or self.race_ended or client.node_id in self.finished:
			return
		state = parse_player_state(payload)
		race_time, progress = state[0], state[9]
		# shortcut: research log, one decoded state per second, to find which field is the race place.
		second = int(time.monotonic())
		if self.state_log_second.get(client.node_id) != second:
			self.state_log_second[client.node_id] = second
			logger.info("Node %i state sample %s", client.node_id,
				[round(v, 3) if isinstance(v, float) else v for v in state])
		if progress < self.race_laps():
			return
		# Finished: tell everyone with wire 81 (idx 0x41 -> race scene FUN_0017347c): u8 racer slot
		# (position in the roster), s64 finish time in ms.
		self.finished[client.node_id] = race_time
		slots = [c.node_id for c in self.ready_clients()]
		slot = slots.index(client.node_id) if client.node_id in slots else 0
		logger.info("Node %i finished: slot %i time %i ms (progress %.3f)", client.node_id, slot, race_time, progress)
		for c in self.ready_clients():
			await c.send_rpc(0, 0x41 + PacketType.RPC, bytes([slot]) + race_time.to_bytes(8, "big"))
		await self.check_race_over()
	
	def race_stage_name(self, winner):
		"""StageName to race: the vote winner (mode 0), or the event's first track (mode 1)."""
		if self.race_mode == 0:
			return self.vote_options[winner][2]
		kind, tracks = fz99_data.EVENTS.get(self.race_name.decode(errors="replace"), ("MiniPrix", []))
		if not tracks:
			logger.warning("Unknown event %r; racing a vote option instead", self.race_name)
			return self.vote_options[winner][2]
		track, variation = tracks[0]  # shortcut: race 1 of the event only; the between-races flow is unmapped
		layouts = fz99_data.TRACK_STAGES[track]
		if variation == 0:  # events without a VariationId: Classic events use the *_Classic layout
			classic = [v for v, name in layouts.items() if name.endswith("_Classic")]
			variation = classic[0] if kind == "ClassicMiniPrix" and classic else min(layouts)
		return layouts[variation].encode()
	
	async def on_race_stats(self, client, stream, payload):
		# Wire 47 (FUN_00170574 <- FUN_00171e70, every few seconds): two u32 from the player's car:
		# +0x520 = Super Sparks collected (FUN_0015e52c -> FUN_00124800), +0x524 = brawler points
		# (FUN_00124894: LevelUpPoints BrawlerPoints, Collide 1 / SpinAttack 3 / KO 25).
		a, b = stream.bits(32), stream.bits(32)
		self.race_stats[client.node_id] = (a, b)
		logger.info("Node %i race stats: a=%i b=%i", client.node_id, a, b)
	
	async def on_crash_out(self, client, stream, payload):
		# Wire 61 (FUN_0016fd14 from 0x16fcfc): s8 racer slot that crashed out, s8 slot of the car
		# that last hit it (FUN_001324ec) or -1 (0xff) for none. Count the player as done.
		logger.info("Node %i crashed out (wire 61: %s)", client.node_id, bytes(payload).hex())
		if not self.race_started or self.race_ended or client.node_id in self.finished:
			return
		self.finished[client.node_id] = None  # retired, no finish time
		await self.check_race_over()
	
	async def check_race_over(self):
		real = {c.node_id for c in self.ready_clients()}
		if real <= set(self.finished) and not self.race_ended and self.group is not None:
			self.race_ended = True
			self.group.start_soon(self.end_race)
	
	async def end_race(self, delay=3):
		# Wire 45 (idx 0x1d, no args -> race scene FUN_001741cc): ends the race (state eb3fa0, results).
		await anyio.sleep(delay)
		# The results list only holds racers announced with wire 81 (race scene FUN_0017347c calls
		# FUN_000b2de4 for every slot; the time is only used for the receiving player's own slot).
		# The AI racers are simulated by the games, not here, so announce them all now.
		# (No score messages: wires 78/79/82/83 are the game-type-1 (team) scoring system; the client
		# only runs it when FUN_000e641c(gameType) == 1. Normal 99 races are game type 0.)
		# (Announcing the AI racers with wire 81 here only produced "finished" pop-ups and coincided
		# with an empty results screen, so it was removed.)
		logger.info("All players finished: ending the race")
		for c in self.ready_clients():
			await c.send_rpc(0, 0x1d + PacketType.RPC, b"")
	
	async def on_race_state(self, client, stream, payload):
		# Wire 34 (FUN_001775c4 <- FUN_001773f0): s8 = the player's final vote, sent when wire 38 locks
		# the vote (the selected option, or the schedule's default when none was picked).
		vote = stream.bits(8)
		self.final_votes[client.node_id] = vote - 256 if vote > 127 else vote
		logger.info("Node %i final vote: %i", client.node_id, self.final_votes[client.node_id])
	
	async def on_race_loaded(self, client, stream, payload):
		# Wire 40 (one s64): sent when the course has finished loading. Once every player has sent it,
		# start the race with wire 60 (idx 0x2c -> race scene FUN_00172868): s64 delay in ms, measured
		# from the packet timestamp; the scene computes its local start time and enters the countdown.
		self.loaded.add(client.node_id)
		logger.info("Node %i loaded the course (wire 40: %s); loaded %s", client.node_id, bytes(payload).hex(), sorted(self.loaded))
		if self.race_started or not {c.node_id for c in self.ready_clients()} <= self.loaded:
			return
		self.race_started = True
		# Count down to the start time announced in wire 57; at least 3 s if loading ran long.
		delay = max(3000, self.race_start_time - int(time.monotonic() * 1000))
		logger.info("All players loaded: race starts in %i ms", delay)
		for c in self.ready_clients():
			await c.send_rpc(0, 0x2c + PacketType.RPC, delay.to_bytes(8, "big"))
	
	async def on_vote(self, client, stream, payload):
		# Wire 56 (one u8): the option the player highlighted on the track-vote screen.
		self.votes[client.node_id] = stream.bits(8)
		logger.info("Node %i votes for option %i", client.node_id, self.votes[client.node_id])
	
	async def vote_countdown(self, start=5):
		# Wire 59 (one s16 -> ctx slot 0xb0 -> queue +0x6e4): the number shown on the vote countdown.
		# The game does not count down by itself; the server drives it.
		try:
			for n in range(start, -1, -1):
				for c in self.ready_clients():
					await c.send_rpc(0, 0x2b + PacketType.RPC, n.to_bytes(2, "big"))
				logger.info("Vote countdown %i (votes so far: %s)", n, self.votes)
				await anyio.sleep(1)
			await self.start_race()
		finally:
			self.countdown_running = False
	
	async def start_race(self):
		# After the vote the server announces the result and starts the race. Each message sets a bit in
		# client +0x91d7; all of 1|2|4 -> FUN_001783c8 (race start). Missing bit 4 for 2400 frames -> 0x22.
		# Wire 38 (idx 0x16, FUN_00197138, no args) first: it clears +0x916c, so the queue locks the vote
		# (FUN_001773f0(queue, 0)) and sends the player's final choice as wire 34; wait for those.
		self.final_votes = {}
		for c in self.ready_clients():
			await c.send_rpc(0, 0x16 + PacketType.RPC, b"")
		for _ in range(20):
			if all(c.node_id in self.final_votes for c in self.ready_clients()):
				break
			await anyio.sleep(0.05)
		self.votes.update(self.final_votes)
		votes = [v for v in self.votes.values() if v in (0, 1)]
		counts = [votes.count(i) for i in range(2)]
		best = max(counts)
		winner = random.choice([i for i in range(2) if counts[i] == best])  # most votes; ties at random
		name, settings = self.race_stage_name(winner), self.race_settings
		# One race start time for everything: wire 57 carries it, and the AI cars start on it; wire 60
		# (sent once all players loaded the course) must count down to the same moment, or the AI races
		# while the players are still loading. 30 s covers the course load (about 20 s in Eden).
		start_time = int(time.monotonic() * 1000) + 30000  # same clock as ping/pong (server time)
		self.race_start_time = start_time
		tally = bytes(counts)  # one count per vote option (two tracks)
		seed = secrets.randbits(32)
		logger.info("Starting race: vote=%i tally=%s name=%r start_time=%i seed=%#x", winner, list(tally), name, start_time, seed)
		for c in self.ready_clients():
			# Wire 39 (idx 0x17 -> ctx slot 0xa8 -> queue -> FUN_000539b0): bytes = vote count per option.
			# Sets match +0x51f9, which plays the tally and then reaches the "Finish" state.
			out = streams.BitStreamOut(">")
			out.bits(len(tally), 8); out.write(tally)
			await c.send_rpc(0, 0x17 + PacketType.RPC, out.get())
			# Wire 69 (idx 0x35, FUN_000f2084): s8 vote result, bytes course name, bytes settings. -> bit 1
			out = streams.BitStreamOut(">")
			out.bits(winner, 8)
			out.bits(len(name), 8); out.write(name)
			out.bits(len(settings), 8); out.write(settings)
			await c.send_rpc(0, 0x35 + PacketType.RPC, out.get())
			# Wire 51 (idx 0x23, FUN_000f0278): bytes = the game's RaceSettings table (30 bytes). -> bit 2
			out = streams.BitStreamOut(">")
			# shortcut: zeros again - sending the real RACE_SETTINGS_51 coincided with the AI cars
			# driving before GO (snail takeover/control modes?); re-test it alone before re-enabling.
			out.bits(30, 8); out.write(bytes(30))
			await c.send_rpc(0, 0x23 + PacketType.RPC, out.get())
			# Wire 57 (idx 0x29, FUN_00196a64 -> FUN_000f2644): bytes course name, u32 course random
			# seed (ctx+0x9010 -> scene vt+0x480 -> FUN_001405d8/FUN_00140864, seeds the course
			# variant picks; the same for every player), s64 start time. -> bits 1|4
			out = streams.BitStreamOut(">")
			out.bits(len(name), 8); out.write(name)
			out.bits(seed, 32)
			out.bits(start_time, 64)
			await c.send_rpc(0, 0x29 + PacketType.RPC, out.get())


class EagleMgr:
	def __init__(self, router, group, ai_players=0):
		self.ai_players = ai_players
		self.router = router
		self.group = group
		
		self.servers = {}
		
	async def start(self, session_id):
		server = EagleServer(self.router, session_id, self.group, self.ai_players)
		self.servers[session_id] = server
		
		self.group.start_soon(server.start)
		
	async def stop(self, session_id):
		server = self.servers.pop(session_id)
		await server.stop()


@contextlib.asynccontextmanager
async def serve(host, port, context, ai_players=0):
	async with http.serve_router(host, port, context) as router:
		async with util.create_task_group() as group:
			yield EagleMgr(router, group, ai_players)
