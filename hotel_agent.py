"""Run locally after starting a practice day or final run on the interview site."""
import argparse
from collections import deque
from getpass import getpass
from http.client import HTTPException
import json
import logging
from queue import Empty, SimpleQueue
import re
import shlex
import sys
from threading import Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from hotel_ai import GeminiAdvisor, check_ai
from hotel_config import load_settings
from policy import available, choose_assignments, flag, message_policy, preference, room_cost


BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
LOG = logging.getLogger("hotel")
CLEAN_MINUTES = 30
REPAIR_MINUTES = 45


class ApiError(Exception):
    def __init__(self, status=None):
        self.status = status
        super().__init__(f"HTTP {status}" if status else "connection or response error")

    @property
    def ambiguous(self):
        return self.status is None or self.status >= 500


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, new_url):
        return None


class HotelApi:
    def __init__(self, key, base_url=BASE_URL):
        self.key = key
        self.base_url = base_url
        self.opener = build_opener(RejectRedirects())
        self.sent = deque()
        self.hotel_time = None

    def request(self, method, endpoint, payload=None):
        while len(self.sent) >= 4:
            delay = 1.03 - (time.monotonic() - self.sent[0])
            if delay > 0:
                time.sleep(delay)
            self.sent.popleft()
        self.sent.append(time.monotonic())

        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        request = Request(self.base_url + endpoint, data=body, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=2.5) as response:
                raw = response.read()
            result = json.loads(raw) if raw else {}
        except HTTPError as error:
            if error.code == 429:
                retry = error.headers.get("Retry-After", "")
                time.sleep(min(float(retry), 5) if retry.isdigit() else 1)
            error.close()
            raise ApiError(error.code) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ApiError() from None
        if isinstance(result, dict):
            self.hotel_time = result.get("hotel_time", self.hotel_time)
            if result.get("ok") is False or result.get("success") is False or result.get("error"):
                raise ApiError(400)
        return result

    def get(self, endpoint):
        return self.request("GET", endpoint)

    def post(self, endpoint, payload):
        return self.request("POST", endpoint, payload)


def minutes(value, default=None):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})", str(value))
    if match:
        return int(match[1]) * 60 + int(match[2])
    return default


def rows(payload, key):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        data = payload.get(key, payload.get("data"))
        if isinstance(data, dict):
            data = data.get(key)
        if isinstance(data, list):
            return data
    raise ValueError(f"Expected a list of {key}. Response fields: {list(payload) if isinstance(payload, dict) else type(payload).__name__}")


def finished(payload):
    states = {"finished", "complete", "completed", "ended", "closed", "done"}
    return any(flag(payload.get(field)) for field in ("finished", "day_finished", "is_finished", "completed", "done")) or any(
        str(payload.get(field, "")).lower() in states for field in ("status", "state", "phase")
    )


class HotelAgent:
    def __init__(self, api, advisor=None):
        self.api = api
        self.advisor = advisor
        self.booking_analysis = {}
        self.message_analysis = {}
        self.arrival_real_time = {}
        self.ai_answers = 0
        self.rule_fallbacks = 0
        self.cursor = 0
        self.seen_events = set()
        self.rooms = {}
        self.bookings = {}
        self.waiting = {}
        self.staying = {}
        self.cancelled = set()
        self.dirty_since = {}
        self.cleaning = {}
        self.repairs = {}
        self.repair_active = None
        self.messages = {}
        self.replied = set()
        self.uncertain_replies = set()
        self.notice = None
        self.hold_rooms = set()
        self.hold_floors = set()
        self.commands = SimpleQueue()
        self.cooldown = {}
        self.now = 360
        self.rooms_due = True
        self.bookings_due = True
        self.booking_hour = None
        self.next_rooms = 0.0
        self.next_bookings = 0.0
        self.next_status = 0.0
        self.last_status = {}
        self.read_failures = {}

    def clock(self):
        self.now = max(self.now, minutes(self.api.hotel_time, self.now))

    def merge_booking(self, key, updates, overwrite=True):
        if key is None:
            return
        booking = self.bookings.setdefault(str(key), {"booking_id": key})
        prior_comment = booking.get("comment")
        for field, value in updates.items():
            if overwrite or field not in booking:
                booking[field] = value
        if self.advisor and booking.get("comment") != prior_comment:
            previous = self.booking_analysis.get(str(key))
            job = self.advisor.submit("booking", booking.get("comment"), booking.get("guest"))
            if job != previous:
                booking.pop("_ai_preferences", None)
                self.booking_analysis[str(key)] = job

    def refresh_bookings(self):
        for booking in rows(self.api.get("/bookings"), "bookings"):
            self.merge_booking(booking.get("booking_id"), booking, overwrite=False)
        self.clock()
        self.booking_hour = self.now // 60
        self.bookings_due = False
        self.next_bookings = time.monotonic() + 2

    def refresh_rooms(self):
        self.rooms = {int(room["room"]): dict(room) for room in rows(self.api.get("/rooms"), "rooms")}
        self.clock()
        for number, room in self.rooms.items():
            occupant = room.get("occupied_by")
            if occupant not in (None, "", 0, False):
                key = str(occupant)
                if key in self.bookings:
                    self.staying[key] = number
                elif isinstance(occupant, str):
                    matches = [key for key in self.waiting if self.bookings.get(key, {}).get("guest") == occupant]
                    if len(matches) == 1:
                        self.staying[matches[0]] = number
            if flag(room.get("clean")):
                self.dirty_since.pop(number, None)
                self.cleaning.pop(number, None)
            elif occupant in (None, "", 0, False):
                self.dirty_since.setdefault(number, self.now)
                if flag(room.get("cleaner_inside")):
                    self.cleaning.setdefault(number, self.now + CLEAN_MINUTES)
                elif self.cleaning.get(number, self.now + 1) <= self.now:
                    self.cleaning.pop(number, None)
        for key, number in tuple(self.staying.items()):
            room = self.rooms.get(number)
            if room and room.get("occupied_by") in (None, "", 0, False):
                self.staying.pop(key, None)
        self.rooms_due = False
        self.next_rooms = time.monotonic() + 4

    def event(self, event):
        data = event.get("data") or {}
        kind = event["type"]
        occurred = minutes(event.get("occurred_at"), self.now)
        raw_key = data.get("booking_id")
        key = str(raw_key) if raw_key is not None else None
        if kind in {"booking.created", "booking.changed"}:
            nested = data.get("booking") or data.get("changes") or data.get("changed")
            if key is None and isinstance(nested, dict):
                raw_key = nested.get("booking_id")
                key = str(raw_key) if raw_key is not None else None
            self.merge_booking(raw_key, data)
            if isinstance(nested, dict):
                changes = nested.get("to") if isinstance(nested.get("to"), dict) else nested
                self.merge_booking(raw_key, changes)
            if isinstance(data.get("field"), str) and ("value" in data or "new_value" in data):
                self.merge_booking(raw_key, {data["field"]: data.get("new_value", data.get("value"))})
            if key is None or not self.bookings.get(key, {}).get("room_type"):
                self.bookings_due = True
        elif kind == "booking.cancelled" and key is not None:
            self.cancelled.add(key)
            self.waiting.pop(key, None)
        elif kind == "guest.arrived" and key is not None:
            self.merge_booking(raw_key, data)
            if key not in self.cancelled:
                self.waiting.setdefault(key, occurred)
                self.arrival_real_time.setdefault(key, time.monotonic())
            self.rooms_due = True
            if not self.bookings.get(key, {}).get("room_type"):
                self.bookings_due = True
        elif kind == "guest.checked_out":
            if key is not None:
                self.staying.pop(key, None)
                self.waiting.pop(key, None)
            if data.get("room") is not None:
                self.dirty_since[int(data["room"])] = occurred
            self.rooms_due = True
        elif kind == "cleaning.finished":
            number = int(data["room"])
            self.cleaning.pop(number, None)
            self.dirty_since.pop(number, None)
            self.rooms_due = True
        elif kind == "repair.finished":
            number = int(data["room"])
            self.repairs.pop(number, None)
            self.rooms_due = True
            if self.repair_active and self.repair_active[0] == number:
                self.repair_active = None
        elif kind == "message.received":
            message_id = data.get("message_id")
            if message_id is not None and str(message_id) not in self.replied:
                topics, escalate, repair, reply = message_policy(data.get("text", ""))
                message_key = str(message_id)
                self.messages.setdefault(message_key, (data, occurred, topics, escalate, repair, reply))
                if self.advisor and message_key not in self.message_analysis:
                    booking = self.bookings.get(str(data.get("booking_id")), {})
                    job = self.advisor.submit("message", data.get("text"), booking.get("guest"))
                    wait = 0 if "safety" in topics else 12
                    self.message_analysis[message_key] = (job, time.monotonic() + wait)
        elif kind == "notice":
            self.notice = str(data.get("text") or event.get("text") or data)
            LOG.warning("\n===== HOTEL NOTICE at %s =====\n%s\nType help for intervention commands.\n==============================", self.api.hotel_time, self.notice)

    def poll_events(self):
        payload = self.api.get("/events?" + urlencode({"after": self.cursor}))
        self.clock()
        events = rows(payload, "events")
        for event in events:
            event_id = str(event["event_id"])
            if event_id not in self.seen_events:
                self.event(event)
                self.seen_events.add(event_id)
        envelope = payload if isinstance(payload, dict) else {}
        inner = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        next_cursor = envelope.get("next", inner.get("next"))
        if next_cursor is None and events:
            next_cursor = events[-1]["event_id"]
        advance = next_cursor is not None and str(next_cursor) != str(self.cursor)
        if advance:
            self.cursor = next_cursor
        return advance and len(events) >= 50

    def apply(self, endpoint, payload, target):
        key = (endpoint, str(target))
        if self.cooldown.get(key, 0) > time.monotonic():
            return "cooldown"
        try:
            self.api.post(endpoint, payload)
            self.clock()
        except ApiError as error:
            self.cooldown[key] = time.monotonic() + 2
            if endpoint in {"/assign", "/clean", "/repair"}:
                self.rooms_due = True
            LOG.warning("%s for %s received %s%s", endpoint, target, error,
                        " with an unknown outcome" if error.ambiguous else "")
            if error.status in {401, 403, 404}:
                raise
            return "uncertain" if error.ambiguous else "rejected"
        LOG.info("%s %s for %s", self.api.hotel_time, endpoint, target)
        return "ok"

    def booking_ready(self, key):
        job = self.booking_analysis.get(key)
        if not self.advisor or job is None:
            return True
        ready, result = self.advisor.result(job)
        if ready:
            self.booking_analysis.pop(key, None)
            if result is not None:
                self.bookings[key]["_ai_preferences"] = result
                self.ai_answers += 1
            else:
                self.rule_fallbacks += 1
            return True
        if key not in self.waiting:
            return False
        # Keep an arriving guest within the 30-minute hotel-time limit.
        if self.now - self.waiting[key] >= 15 or time.monotonic() - self.arrival_real_time.get(key, 0) >= 6:
            self.booking_analysis.pop(key, None)
            self.rule_fallbacks += 1
            return True
        return False

    def allocate(self):
        for key in tuple(self.booking_analysis):
            if key in self.cancelled or key in self.staying:
                self.booking_analysis.pop(key, None)
            else:
                self.booking_ready(key)
        for key, arrived in tuple(self.waiting.items()):
            if key in self.staying:
                self.waiting.pop(key, None)
            elif self.now - arrived >= 30:
                LOG.warning("Arrival %s waited 30 hotel minutes", key)
                self.waiting.pop(key, None)
        candidates = [
            (key, self.bookings[key]) for key in sorted(self.waiting, key=self.waiting.get)
            if key in self.bookings and self.bookings[key].get("room_type")
            and self.booking_ready(key)
            and self.cooldown.get(("/assign", key), 0) <= time.monotonic()
        ]
        free = [
            room for number, room in sorted(self.rooms.items())
            if available(room) and number not in self.cleaning and number not in self.hold_rooms
            and int(room["floor"]) not in self.hold_floors
            and (not self.repair_active or self.repair_active[0] != number)
        ]
        preserve_access = any(
            key not in self.cancelled and key not in self.staying and preference(booking)[0]
            and minutes(booking.get("arrival_time"), -1) >= self.now
            for key, booking in self.bookings.items()
        )
        for key, room in choose_assignments(candidates, free, preserve_access):
            result = self.apply("/assign", {"booking_id": self.bookings[key]["booking_id"], "room": room}, key)
            if result == "ok":
                self.staying[key] = room
                self.waiting.pop(key, None)
                self.rooms[room]["occupied_by"] = self.bookings[key]["booking_id"]
            elif result == "uncertain":
                self.rooms_due = True
                break

    def room_for(self, raw_key):
        key = str(raw_key)
        if key in self.staying:
            return self.staying[key]
        return next(
            (number for number, room in self.rooms.items() if str(room.get("occupied_by")) == key),
            None,
        )

    def reply(self, limit=4):
        ordered = sorted(self.messages, key=lambda key: self.messages[key][1] + (30 if "safety" in self.messages[key][2] else 120))
        attempts = 0
        for key in ordered:
            data, occurred, topics, escalate, repair, reply = self.messages[key]
            if key in self.message_analysis:
                job, deadline = self.message_analysis[key]
                ready, result = self.advisor.result(job)
                if not ready and time.monotonic() < deadline and self.now - occurred < 18:
                    continue
                self.message_analysis.pop(key)
                if result is not None:
                    topics, escalate, repair, reply = message_policy(data.get("text", ""), result)
                    self.messages[key] = (data, occurred, topics, escalate, repair, reply)
                    self.ai_answers += 1
                else:
                    self.rule_fallbacks += 1
            room = self.room_for(data.get("booking_id"))
            if repair and room is not None and not (
                self.repair_active and self.repair_active[0] == room
            ):
                previous = self.repairs.get(room)
                self.repairs[room] = (
                    min(previous[0], occurred) if previous else occurred,
                    "safety" in topics or bool(previous and previous[1]),
                )
            if key in self.replied or key in self.uncertain_replies:
                if not repair or room is not None or self.now >= occurred + 120:
                    self.messages.pop(key, None)
                continue
            if attempts >= limit:
                break
            payload = {"message_id": data["message_id"], "topics": topics, "escalate": escalate, "text": reply}
            result = self.apply("/reply", payload, key)
            if result != "cooldown":
                attempts += 1
            if result == "ok":
                self.replied.add(key)
            elif result == "uncertain":
                self.uncertain_replies.add(key)
                LOG.warning("Reply %s outcome is unknown. Check the run before any manual retry.", key)
            if (key in self.replied or key in self.uncertain_replies) and (not repair or room is not None):
                self.messages.pop(key, None)

    def schedule_repairs(self):
        if self.repair_active:
            if self.repair_active[1] > self.now:
                return
            self.repair_active = None
        for room in sorted(self.repairs, key=lambda number: (not self.repairs[number][1], self.repairs[number][0])):
            if room in self.cleaning or flag(self.rooms.get(room, {}).get("cleaner_inside")):
                continue
            result = self.apply("/repair", {"room": room}, room)
            if result in {"ok", "uncertain"}:
                self.repair_active = (room, self.now + REPAIR_MINUTES)
                self.repairs.pop(room)
                return

    def schedule_cleaning(self):
        waiting = [self.bookings[key] for key in self.waiting if key in self.bookings]

        def priority(number):
            room = self.rooms[number]
            dirty_at = self.dirty_since[number]
            overdue_soon = self.now >= dirty_at + 240 - CLEAN_MINUTES
            costs = [room_cost(booking, room, False) for booking in waiting]
            fits = [cost for cost in costs if cost is not None]
            return (not overdue_soon, not fits, dirty_at, min(fits, default=0))

        candidates = sorted(self.dirty_since.keys() & self.rooms.keys(), key=priority)
        for number in candidates:
            if len(self.cleaning) >= 2:
                break
            room = self.rooms[number]
            if number in self.cleaning or (self.repair_active and self.repair_active[0] == number):
                continue
            if flag(room.get("clean")) or flag(room.get("cleaner_inside")) or room.get("occupied_by") not in (None, "", 0, False):
                continue
            result = self.apply("/clean", {"room": number}, number)
            if result in {"ok", "uncertain"}:
                self.cleaning[number] = self.now + CLEAN_MINUTES

    def command(self, command):
        args = shlex.split(command)
        if not args:
            return
        kind, *values = args
        if kind == "help":
            LOG.info("Commands: notice | status | rooms | hold ROOM | hold-floor FLOOR | release ROOM | release-floor FLOOR | assign BOOKING ROOM | clean ROOM | repair ROOM | reply MESSAGE | quit")
        elif kind == "notice":
            LOG.info("%s", self.notice or "No notice received.")
        elif kind == "status":
            LOG.info("Hotel time %s | waiting %s | cleaning %s | repair %s | held rooms %s | held floors %s",
                     self.api.hotel_time, list(self.waiting), list(self.cleaning), self.repair_active,
                     sorted(self.hold_rooms), sorted(self.hold_floors))
            if self.advisor:
                LOG.info("Gemini tool results %s | rules fallbacks %s", self.ai_answers, self.rule_fallbacks)
        elif kind == "rooms":
            for number, room in sorted(self.rooms.items()):
                state = ("occupied" if room.get("occupied_by") not in (None, "", 0, False)
                         else "cleaning" if number in self.cleaning else "clean" if flag(room.get("clean")) else "dirty")
                LOG.info("Room %s | %s | %s", number, room.get("type"), state)
        elif kind in {"hold", "hold-floor", "release", "release-floor"} and len(values) == 1:
            target = self.hold_floors if kind.endswith("-floor") else self.hold_rooms
            (target.add if kind.startswith("hold") else target.discard)(int(values[0]))
            LOG.info("%s %s", kind, values[0])
        elif kind == "assign" and len(values) == 2:
            key, number = values[0], int(values[1])
            self.refresh_rooms()
            if number not in self.rooms or not available(self.rooms[number]) or number in self.cleaning or (
                self.repair_active and self.repair_active[0] == number
            ):
                raise ValueError("Select a free, clean room with no active work.")
            booking = self.bookings.get(key)
            if booking is not None and room_cost(booking, self.rooms[number], False) is None:
                raise ValueError("That room does not meet the booking requirements.")
            raw_key = booking["booking_id"] if booking else key
            if self.apply("/assign", {"booking_id": raw_key, "room": number}, key) == "ok":
                self.waiting.pop(key, None)
                self.staying[key] = number
                self.rooms_due = True
        elif kind == "clean" and len(values) == 1:
            number = int(values[0])
            self.refresh_rooms()
            room = self.rooms.get(number)
            if (not room or flag(room.get("clean")) or flag(room.get("cleaner_inside"))
                    or room.get("occupied_by") not in (None, "", 0, False)
                    or len(self.cleaning) >= 2 or number in self.cleaning
                    or (self.repair_active and self.repair_active[0] == number)):
                raise ValueError("Cleaning needs a vacant dirty room and an available cleaner.")
            result = self.apply("/clean", {"room": number}, number)
            if result in {"ok", "uncertain"}:
                self.cleaning[number] = self.now + CLEAN_MINUTES
        elif kind == "repair" and len(values) == 1:
            number = int(values[0])
            if number not in self.rooms:
                raise ValueError("Unknown room.")
            self.repairs[number] = (self.now, True)
            self.schedule_repairs()
        elif kind == "reply" and len(values) == 1:
            key = values[0]
            if key not in self.messages or key in self.uncertain_replies:
                raise ValueError("No pending reply with that ID.")
            self.reply()
        elif kind == "quit":
            raise KeyboardInterrupt
        else:
            raise ValueError("Unknown command. Type help.")

    def refresh_status(self):
        result = self.api.get("/status")
        if not isinstance(result, dict):
            raise ValueError("GET /status should return a JSON object.")
        inner = result.get("data")
        self.last_status = {**result, **inner} if isinstance(inner, dict) else result
        self.clock()
        self.next_status = time.monotonic() + 3

    def read(self, name, callback):
        try:
            result = callback()
            self.read_failures.pop(name, None)
            return result
        except ApiError as error:
            if error.status in {401, 403, 404}:
                raise
            now = time.monotonic()
            if self.read_failures.get(name, 0) <= now:
                LOG.warning("%s received %s. Will retry.", name, error)
                self.read_failures[name] = now + 4
            return None

    def run(self):
        LOG.info("Connecting to the hotel. Type help for controls.")
        while True:
            current = time.monotonic()
            if current >= self.next_status:
                self.read("status", self.refresh_status)
                if finished(self.last_status) or self.now >= 22 * 60:
                    LOG.info("The hotel day finished at %s.", self.api.hotel_time)
                    if self.advisor:
                        LOG.info("Gemini tool results %s | rules fallbacks %s", self.ai_answers, self.rule_fallbacks)
                    return
            if (self.bookings_due or self.booking_hour != self.now // 60) and current >= self.next_bookings:
                self.next_bookings = current + 2
                self.read("bookings", self.refresh_bookings)
            for _ in range(4):
                if not self.read("events", self.poll_events):
                    break
            if self.rooms_due or current >= self.next_rooms:
                self.read("rooms", self.refresh_rooms)
            while True:
                try:
                    command = self.commands.get_nowait()
                except Empty:
                    break
                try:
                    self.command(command)
                except ValueError as error:
                    LOG.warning("%s", error)
            self.reply()
            self.allocate()
            self.schedule_repairs()
            self.schedule_cleaning()
            time.sleep(0.45)

def read_commands(queue):
    for line in sys.stdin:
        queue.put(line.strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rules-only", action="store_true", help="Use the local rules without calling Gemini.")
    mode.add_argument("--check-ai", action="store_true", help="Test Gemini with fictional inputs before starting a hotel run.")
    parser.add_argument("--gemini-model", help="Override HOTEL_GEMINI_MODEL for this run.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        settings = load_settings()
    except (OSError, UnicodeError):
        LOG.error("Could not read .env. Save it as a UTF-8 text file in the project folder.")
        return 2
    model = args.gemini_model or settings.gemini_model
    if args.check_ai:
        try:
            if check_ai(model):
                LOG.info("Gemini returned valid calls to both hotel tools.")
                return 0
        except Exception as error:
            LOG.error("Gemini preflight failed (%s). Check dependencies and Gemini Web access.", type(error).__name__)
            return 1
        LOG.error("Gemini preflight did not return the expected tool results.")
        return 1
    try:
        key = settings.hotel_api_key or getpass("Hotel API key (hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        parser.exit(2, "Set HOTEL_API_KEY in .env or enter it at the prompt.\n")
    if not key or any(character.isspace() for character in key):
        parser.exit(2, "Set a valid HOTEL_API_KEY in .env or enter it at the prompt.\n")
    advisor = None
    if not args.rules_only:
        try:
            advisor = GeminiAdvisor(model)
            LOG.info("Gemini Web (%s) is the primary interpreter for guest text.", model)
        except ImportError:
            LOG.warning("Gemini dependencies are unavailable. Install requirements.txt to use Gemini. Running local rules.")
    agent = HotelAgent(HotelApi(key), advisor)
    Thread(target=read_commands, args=(agent.commands,), daemon=True).start()
    try:
        agent.run()
    except KeyboardInterrupt:
        LOG.info("Stopped at %s.", agent.api.hotel_time or "an unknown hotel time")
    except ApiError as error:
        LOG.error("Hotel API access failed (%s). Check your key and run status.", error)
        return 1
    except (ValueError, TypeError, KeyError) as error:
        LOG.error("Unexpected API response: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
