"""All state mutations run on the event loop; queue entries have unique identities."""
import asyncio
import json
import math
from pathlib import Path
import re
import time
import uuid
from . import songbook
from .lyrics import GUIDE_SLOTS, cantonese

DISPLAY = {"video_mode": ("show", "blur", "hide"), "lyric_mode": ("two", "scroll", "off"), "theme": ("default", "classic"),
           "video_download": ("on", "off")}
def following(options, current):
    """The option after `current`, wrapping round: what a "cycle" control switches to."""
    return options[(options.index(current) + 1) % len(options)]

GUIDES = ("off", *GUIDE_SLOTS)
REACTIONS = ("👏", "🔥", "🎉", "❤️")  # cheers a remote can float up on the TV
HISTORY = 200  # remembered plays, for the remote's "Recent" list
QUEUE_LIMIT = 100  # songs waiting at once
UNDO_SECONDS = 15  # how long a removal can be taken back
SAVE_EVERY = 10  # seconds between queue.json writes for position reports alone
BREATHER = 4  # seconds between one song ending and the next starting
SCORE_HOLD = 5  # Classic: the score shows this long when a song is sung to the end, before the 예약곡 board
ROOM_MINUTES = 30  # a Classic room starts with this much singing time
JUMP_GAP = 5.0  # matches GAP in static/tv.js: silence between lines required for an instrumental break
JUMP_LEAD = 3.5  # seconds before target lyric's start (COUNT_IN + 0.5 in static/tv.js, where counting dots begin)
JUMP_MIN_SKIP = 3.5  # minimum forward audio skip (requires >= 7.0s left before upcoming lyrics)

def first_lyric_time(item: dict | None) -> float | None:
    """Start time (in lyric clock seconds) of the first sung line, or None if unavailable."""
    for line in (item or {}).get("lyrics") or ():
        if line.get("text"):
            units = line.get("units")
            return float(line.get("start", units[0][1] if units else line["t"]))
    return None

def find_jump(current: dict | None, position: float, offset: float = 0.0, *, waiting: bool = False) -> dict:
    """Compute a karaoke intro/interlude jump target (간주점프), landing where counting dots start."""
    if not current:
        return {"ok": False, "reason": "idle"}
    if waiting:
        return {"ok": False, "reason": "soon"}
    sung = [line for line in (current.get("lyrics") or ()) if line.get("text")]
    if not sung:
        return {"ok": False, "reason": "no_lyrics"}
    starts = []
    ends = []
    for i, line in enumerate(sung):
        units = line.get("units")
        start_i = float(line.get("start", units[0][1] if units else line["t"]))
        if units:
            end_i = float(units[-1][2])
        else:
            next_t = float(sung[i + 1].get("start", sung[i + 1]["t"])) if i + 1 < len(sung) else start_i + 4.0
            end_i = min(next_t, start_i + 4.0)
        starts.append(start_i)
        ends.append(end_i)
    lyric_time = position + offset
    if lyric_time < starts[0]:
        phase = "intro"
        target_start = starts[0]
    else:
        idx = 0
        for i, start_i in enumerate(starts):
            if start_i <= lyric_time:
                idx = i
            else:
                break
        sung_end = max(ends[k] for k in range(idx + 1))
        finished = lyric_time >= sung_end - 0.2
        if idx == len(sung) - 1:
            return {"ok": False, "reason": "outro" if finished else "singing"}
        next_start = starts[idx + 1]
        if not finished or next_start - sung_end <= JUMP_GAP:
            return {"ok": False, "reason": "singing"}
        phase = "break"
        target_start = next_start
    remaining = target_start - lyric_time
    duration = float(current.get("duration") or 0)
    raw_target = max(0.0, round(target_start - JUMP_LEAD - offset, 2))
    target_pos = min(raw_target, duration) if duration > 0 else raw_target
    if remaining < JUMP_LEAD + JUMP_MIN_SKIP or target_pos - position < JUMP_MIN_SKIP:
        return {"ok": False, "reason": "soon"}
    return {"ok": True, "phase": phase, "position": target_pos}

def number(value) -> float:
    """Control values arrive as JSON; reject text and NaN/inf before clamping."""
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Expected a finite number")
    return result


class State:
    def __init__(self):
        self.current = None
        self.upcoming = []
        self.clients = {}
        self.player = None
        self.playing = True
        self.offset = 0.0
        self.vocal = 0.1
        self.music = 1.0  # instrumental (backing track) volume
        self.guide = "latin"  # one of GUIDES, shown above the lyrics
        self.lyric_scale = 1.5
        self.video_mode = "show"  # show | blur | hide: blur suits lyric videos, whose own lyrics clash
        self.video_download = "on"  # on | off: off saves a slow connection; videos already downloaded still play
        self.lyric_mode = "two"  # two (classic two-line KTV) | scroll | off
        self.theme = "default"  # default | classic (Korean noraebang look, with a room timer)
        self.room_ends = None  # unix time a Classic room's singing time runs out
        self.speed = 1.0  # playback tempo, 0.5-1.5; pitch is kept
        self.key = 0  # pitch shift in semitones, -6..+6
        self.seek_id = 0
        self.position = 0.0
        self.transition_until = 0.0
        self.wake = asyncio.Event()
        self.revision = 0
        self.broadcast_lock = asyncio.Lock()
        self.path = None  # queue.json; set by restore() so the queue survives restarts
        self.played = {}  # video id -> unix time the song last went on stage
        self.audio = False  # the TV has enabled sound, so playback can actually start
        self.undo = None  # the last removal, for the remote's Undo toast
        self.saved_at = 0.0
        self.build = ""  # fingerprint of the web app files; open pages reload when it changes
        self.lyrics_sent = {}  # TV socket -> (song key, lyrics_rev) of the lyrics it already has

    def guides(self):
        """Guide modes with something to show for the current song (all of them when idle)."""
        units = [u for line in (self.current or {}).get("lyrics", []) for u in line.get("units") or []]
        if not self.current:
            return list(GUIDES)
        return ["off"] + [mode for mode, slot in GUIDE_SLOTS.items() if any(len(u) > slot and u[slot] for u in units)]

    def time_up(self):
        return self.room_ends is not None and time.time() >= self.room_ends

    def snapshot(self, lyrics=True):
        """Lyrics are large and only the TV draws them, so broadcasts leave them out (see broadcast)."""
        brief = lambda item: item if lyrics or item is None else {k: v for k, v in item.items() if k != "lyrics"}
        current = brief(self.current)
        if current is not None:
            current = {**current, "first_lyric": first_lyric_time(self.current)}
        return {"current": current, "upcoming": [brief(i) for i in self.upcoming], "playing": self.playing,
                "offset": self.offset, "vocal": self.vocal, "music": self.music, "guide": self.guide, "guides": self.guides(), "lyric_scale": self.lyric_scale, "video_mode": self.video_mode, "video_download": self.video_download, "lyric_mode": self.lyric_mode, "theme": self.theme, "room_ends": self.room_ends, "time_up": self.time_up(), "speed": self.speed, "key": self.key, "seek_id": self.seek_id, "position": self.position,
                "transition_until": self.transition_until, "server_time": time.time(),
                "player_connected": self.player is not None, "player_audio": self.player is not None and self.audio,
                "revision": self.revision, "build": self.build}

    def restore(self, path: Path, seed=lambda: {}):
        """Reload the saved queue; songs are prepared again (fast from cache) and the current one resumes."""
        self.path = path
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        # Before play history existed, fall back to whatever seed() knows (e.g. cache timestamps).
        self.played = saved["played"] if isinstance(saved.get("played"), dict) else seed()
        self.theme = saved.get("theme") if saved.get("theme") in DISPLAY["theme"] else "default"
        self.video_download = "off" if saved.get("video_download") == "off" else "on"
        self.room_ends = float(saved["room_ends"]) if self.theme == "classic" and isinstance(saved.get("room_ends"), (int, float)) else None
        entries = saved.get("upcoming", [])
        if saved.get("current"):
            entries = [saved["current"], *entries]
        for entry in entries:
            item = self.entry(entry["id"], entry["artist"], entry["title"])
            if entry is saved.get("current"):
                item["resume"] = float(entry.get("position") or 0)
            self.upcoming.append(item)
        self.wake.set()

    def save(self):
        if self.path is None:
            return
        brief = lambda i: {"id": i["id"], "artist": i["artist"], "title": i["title"]}
        data = {"current": self.current and {**brief(self.current), "position": self.position},
                "upcoming": [brief(i) for i in self.upcoming if i["status"] != "error"], "played": self.played,
                "theme": self.theme, "room_ends": self.room_ends, "video_download": self.video_download}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)

    async def broadcast(self, persist=True):
        async with self.broadcast_lock:
            self.revision += 1
            if persist:
                try:
                    self.save()
                    self.saved_at = time.monotonic()
                except OSError:
                    pass  # a full disk should not stop the party
            message = {"type": "state", **self.snapshot(lyrics=False)}
            current, lines = self.current, self.current and self.current.get("lyrics", [])
            version = current and (current["key"], current.get("lyrics_rev", 0))
            async def deliver(ws):
                # A TV gets the current song's lyrics once per version (and again after reconnecting).
                out = message
                if self.clients.get(ws) == "tv":
                    if version and self.lyrics_sent.get(ws) != version:
                        out = {**message, "current": {**message["current"], "lyrics": lines}}
                    if ws is not self.player:
                        out = {**out, "standby": True}  # another TV has the stage; this page only watches
                if await self.send(ws, out):
                    self.lyrics_sent[ws] = version
            await asyncio.gather(*(deliver(ws) for ws in list(self.clients)))

    async def send(self, ws, message):
        """Send to one client; a socket that can't take it within 2 s is dropped."""
        try:
            await asyncio.wait_for(ws.send_json(message), timeout=2)
            return True
        except Exception:
            self.disconnect(ws)
            return False

    def disconnect(self, ws):
        self.clients.pop(ws, None)
        self.lyrics_sent.pop(ws, None)
        if self.player is ws:
            # Another TV page that was only watching (such as this one, reloaded) steps in, silent until its sound is on.
            self.player = next((c for c, role in self.clients.items() if role == "tv"), None)
            self.audio = False

    def advance(self, scored=False):
        self.current = None
        self.position = 0
        self.offset = 0
        # Tempo and key suit one singer and one song, so each song starts as recorded.
        self.speed = 1.0
        self.key = 0
        # A short breather between songs shows who's up next; a song on an empty stage starts at once.
        self.transition_until = time.time() + BREATHER + (SCORE_HOLD if scored and self.theme == "classic" else 0)
        self.promote()

    def promote(self):
        if self.time_up():
            return  # the song on stage finishes; the next waits for more time
        if self.current is None:
            candidate = next((item for item in self.upcoming if item["status"] != "error"), None)
            if candidate and candidate["status"] == "ready":
                self.upcoming.remove(candidate)
                self.current = candidate
                self.playing = True  # a paused song that was skipped must not leave the next song paused at 0:00
                self.position = candidate.pop("resume", 0)
                self.played[candidate["id"]] = time.time()
                if len(self.played) > HISTORY:
                    self.played = dict(sorted(self.played.items(), key=lambda p: p[1])[-HISTORY:])
                self.offset = candidate.get("offset", 0)
                # Cantopop reads in jyutping, Mandarin in pinyin: follow the song when on either.
                # A guide the new song has nothing for (kana on a Korean song) goes back to romanization;
                # a song with no guides at all (no lyrics) leaves the room's choice alone.
                modes = self.guides()
                if self.guide in ("latin", "jyutping") or len(modes) > 1 and self.guide not in modes:
                    self.guide = "jyutping" if cantonese(candidate.get("lyrics") or []) and "jyutping" in modes else "latin"

    @staticmethod
    def entry(video_id, artist, title):
        return {"key": uuid.uuid4().hex, "id": video_id, "artist": artist, "title": title,
                "status": "queued", "lyrics": [], "duration": 0, "error": None}

    def remember_offset(self):
        """Keep the lyric timing nudge in the song's meta.json, so it applies next time too."""
        if self.path is None or not self.current:
            return
        self.current["offset"] = self.offset
        meta_path = self.path.parent / self.current["id"] / "meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["lyric_offset"] = self.offset
            temporary = meta_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(meta_path)
        except (OSError, ValueError):
            pass

    def take_back(self):
        """Put the last removed song back where it was, while the removal is still recent."""
        undo, self.undo = self.undo, None
        if not undo or time.time() > undo["until"]:
            raise ValueError("Nothing to undo")
        if self.queued(undo["item"]["id"]):
            raise ValueError("That song is already in the queue")
        item = undo["item"]
        if item["status"] == "ready":
            # Its download may have been deleted meanwhile; preparing it again is quick when it wasn't.
            item.update(status="queued", step=None, progress=None, lyrics=[])
        self.upcoming.insert(min(undo["index"], len(self.upcoming)), item)

    def waiting(self, video_id):
        """The queued entry for this song, unless it failed."""
        return next((i for i in self.upcoming if i["id"] == video_id and i["status"] != "error"), None)

    def queued(self, video_id):
        on_stage = self.current and self.current["id"] == video_id and self.current["status"] != "error"
        return bool(on_stage or self.waiting(video_id))

    def loaded(self, video_id):
        """This song's entry on stage or ready in the queue: one already holding its lyrics."""
        if self.current and self.current["id"] == video_id:
            return self.current
        item = self.waiting(video_id)
        return item if item and item["status"] == "ready" else None

    def preparing(self, video_id):
        item = self.waiting(video_id)
        return bool(item and item["status"] not in ("queued", "ready"))

    async def add(self, video_id, artist, title, front=False, **details):
        """Queue a song at the end, or at the front to sing it next. `details` (a songbook number) go out with it."""
        if self.queued(video_id):
            raise ValueError("That song is already in the queue")
        if len(self.upcoming) >= QUEUE_LIMIT:
            raise ValueError("Queue is full")
        item = {**self.entry(video_id, artist, title), **details}
        self.upcoming.insert(0 if front else len(self.upcoming), item)
        self.wake.set()
        await self.broadcast()
        return item

    async def add_next(self, video_id, artist, title, **details):
        """우선예약: sing a song next. One already waiting moves to the front rather than being queued twice;
        the song on stage is refused, as add() refuses it."""
        waiting = self.waiting(video_id)
        if waiting is None:
            return await self.add(video_id, artist, title, front=True, **details)
        waiting.update(details)
        self.upcoming.remove(waiting)
        self.upcoming.insert(0, waiting)
        self.promote()  # a ready song moved ahead of one still downloading can start on an empty stage
        await self.broadcast()
        return waiting

    async def control(self, message, sender=None):
        action = message.get("action")
        if action in ("ended", "progress"):
            if sender is not self.player or not self.current or message.get("key") != self.current["key"]:
                return
        if action in ("skip", "jump") and "key" in message and message["key"] != (self.current and self.current["key"]):
            return  # two phones skipped the same song: the second must not skip the next one
        if action == "jump":
            if not self.current:
                return
            duration = float(self.current.get("duration") or 0)
            pos = float(self.position)
            if "position" in message:
                reported = number(message["position"])
                reported = max(0.0, min(reported, duration)) if duration > 0 else max(0.0, reported)
                if sender is self.player:
                    pos = reported
                elif self.audio and time.time() >= self.transition_until:
                    slack = (3.5 if self.playing else 2.2) * self.speed
                    if reported >= pos - 1.5:
                        pos = min(reported, pos + slack)
            result = find_jump(self.current, pos, self.offset, waiting=time.time() < self.transition_until)
            event = {"type": "jump", **{k: v for k, v in result.items() if k != "position"}}
            targets = []
            if sender is not None and sender in self.clients:
                targets.append(sender)
            if self.player is not None and self.player not in targets:
                targets.append(self.player)
            for ws, role in list(self.clients.items()):
                if role == "tv" and ws not in targets:
                    targets.append(ws)
            if not result["ok"]:
                for ws in targets:
                    await self.send(ws, event)
                return
            self.position = result["position"]
            self.seek_id += 1
            await self.broadcast()
            for ws in targets:
                await self.send(ws, event)
            return
        if action == "react":
            # A cheer goes straight to the TV and changes nothing, so there is nothing to save or broadcast.
            if message.get("value") not in REACTIONS:
                raise ValueError("Unknown reaction")
            if self.player is not None:
                await self.send(self.player, {"type": "react", "value": message["value"]})
            return
        if action == "dial":
            # Keypad digits go straight to the TV to show and read out; nothing changes.
            digits = message.get("digits")
            if not isinstance(digits, str) or not re.fullmatch(r"\d{0,5}", digits):
                raise ValueError("Expected up to 5 digits")
            if self.player is not None:
                await self.send(self.player, {"type": "dial", "digits": digits})
            return
        if action == "reserve":
            wanted = int(number(message.get("number")))
            found = self.path and songbook.find(self.path.parent, wanted)
            if not found:
                raise ValueError(f"No song {wanted}")
            video_id, meta = found
            await (self.add_next if message.get("next") else self.add)(video_id, meta["artist"], meta["title"], number=wanted)
            if self.player is not None:
                await self.send(self.player, {"type": "reserved", "number": wanted})
            return
        if action == "play":
            self.playing = True
        elif action == "pause":
            self.playing = False
        elif action == "skip" or action == "ended":
            self.advance(scored=action == "ended")
        elif action == "undo":
            self.take_back()
        elif action == "audio":
            on = message.get("value") is True
            if sender is not self.player:
                # Turning sound on is what takes the stage, so a guest opening the TV page can't stop the party.
                if not on or self.clients.get(sender) != "tv":
                    return
                previous, self.player = self.player, sender
                self.audio = True
                if previous is not None:
                    await self.send(previous, {"type": "replaced"})
            else:
                self.audio = on
        elif action == "offset":
            self.offset = max(-30, min(30, self.offset + number(message.get("delta", 0))))
            self.remember_offset()
        elif action == "seek":
            if not self.current:
                raise ValueError("Nothing is playing")
            self.position = max(0, min(number(message["position"]), self.current["duration"]))
            self.seek_id += 1
        elif action == "lyric_scale":
            self.lyric_scale = max(0.6, min(2.5, number(message["value"])))
        elif action in DISPLAY:
            options = DISPLAY[action]
            value = message.get("value")
            if value == "cycle":
                value = following(options, getattr(self, action))
            if value not in options:
                raise ValueError(f"Unknown {action.replace('_', ' ')}")
            if action == "lyric_mode" and self.theme == "classic":
                value = "two"  # Classic always shows two lines (a TV restoring its own setting must not fail)
            setattr(self, action, value)
            if action == "theme":
                if value == "classic":
                    self.lyric_mode = "two"
                # Switching to Classic opens a room; leaving it ends the room.
                self.room_ends = (self.room_ends or time.time() + ROOM_MINUTES * 60) if value == "classic" else None
        elif action == "add_time":
            if self.theme != "classic":
                raise ValueError("Room time is part of the Classic theme")
            minutes = int(number(message.get("minutes")))
            if not 1 <= minutes <= 120:
                raise ValueError("Add between 1 and 120 minutes")
            self.room_ends = max(time.time(), self.room_ends or 0) + minutes * 60
        elif action == "speed":
            self.speed = round(max(0.5, min(1.5, number(message["value"]))), 2)
        elif action == "key":
            self.key = int(max(-6, min(6, round(number(message["value"])))))
        elif action == "guide":
            modes = self.guides()
            if message.get("value") == "cycle":
                # From a mode this song lacks, jump to its first visible guide rather than "off".
                self.guide = following(modes, self.guide) if self.guide in modes else modes[min(1, len(modes) - 1)]
            elif message.get("value") in GUIDES:
                self.guide = message["value"]
            else:
                raise ValueError("Unknown guide")
        elif action == "music":
            self.music = max(0, min(1, number(message["value"])))
        elif action == "vocal":
            self.vocal = max(0, min(1, number(message["value"])))
        elif action == "remove":
            index = next((n for n, i in enumerate(self.upcoming) if i["key"] == message.get("key")), None)
            if index is not None:
                self.undo = {"item": self.upcoming.pop(index), "index": index, "until": time.time() + UNDO_SECONDS}
        elif action == "retry":
            item = next((i for i in self.upcoming if i["key"] == message.get("key") and i["status"] == "error"), None)
            if item is None:
                return
            if self.queued(item["id"]):
                raise ValueError("That song is already in the queue")
            item.update(status="queued", error=None, step=None, progress=None)
        elif action == "reorder":
            keys = message.get("keys", [])
            if len(keys) != len(self.upcoming) or set(keys) != {i["key"] for i in self.upcoming}:
                raise ValueError("Queue changed; try reordering again")
            items = {i["key"]: i for i in self.upcoming}
            self.upcoming = [items[k] for k in keys]
        elif action == "progress":
            self.position = max(0, min(number(message["position"]), self.current["duration"]))
        else:
            raise ValueError("Unknown control")
        self.promote()
        self.wake.set()
        # Position reports arrive every two seconds; saving them occasionally is enough to resume after a restart.
        await self.broadcast(persist=action != "progress" or time.monotonic() - self.saved_at >= SAVE_EVERY)
