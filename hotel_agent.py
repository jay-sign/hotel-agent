"""Run locally after starting a practice day or final run on the interview site."""
import argparse
from collections import deque
from datetime import datetime
from getpass import getpass
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import shlex
import sys
from threading import Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from hotel_ai import GeminiAdvisor, check_ai, is_urgent_message, redact
from hotel_config import load_settings
from hotel_tools import MESSAGE_TOPICS
from policy import (
    available,
    choose_assignments,
    enforce_no_refund_promise,
    extract_target_room,
    flag,
    is_critical_safety,
    message_policy,
    preference_details,
    room_cost,
)


BASE_URL = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
LOG = logging.getLogger("hotel")
CLEAN_MINUTES = 30
REPAIR_MINUTES = 45
DEFAULT_CHECKPOINT = Path(__file__).with_name(".hotel_state.json")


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
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})\s*(am|pm)?\b", str(value), re.I)
    if match:
        hour, minute = int(match[1]), int(match[2])
        meridiem = (match[3] or "").lower()
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        return hour * 60 + minute
    return default


def fmt_minutes(value: int) -> str:
    return f"{(value // 60) % 24:02d}:{value % 60:02d}"


def rows(payload, key):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        data = payload.get(key, payload.get("data"))
        if isinstance(data, dict):
            data = data.get(key)
        if isinstance(data, list):
            return data
    raise ValueError(
        f"Expected a list of {key}. Response fields: "
        f"{list(payload) if isinstance(payload, dict) else type(payload).__name__}"
    )


def finished(payload):
    states = {"finished", "complete", "completed", "ended", "closed", "done"}
    return any(flag(payload.get(field)) for field in ("finished", "day_finished", "is_finished", "completed", "done")) or any(
        str(payload.get(field, "")).lower() in states for field in ("status", "state", "phase")
    )


def format_notice_suggestions(analysis: dict) -> list[str]:
    suggestions: list[str] = []
    actions = set(analysis.get("action_types") or [])
    floors = analysis.get("affected_floors") or []
    rooms = analysis.get("affected_rooms") or []
    requires_clean = bool(analysis.get("requires_clean"))
    until_str = analysis.get("release_at")
    if not until_str and analysis.get("deadline") and analysis.get("duration_minutes"):
        d_min = minutes(analysis["deadline"], None)
        if d_min is not None:
            until_str = fmt_minutes(d_min + int(analysis["duration_minutes"]))
    until_flag = f" --until {until_str}" if until_str else ""

    if rooms and (
        "prep_rooms" in actions
        or "move_guest" in actions
        or (requires_clean and ({"hold_room", "clean_room"} & actions))
    ):
        rooms_str = " ".join(str(r) for r in rooms)
        no_clean_flag = "" if (requires_clean or "prep_rooms" in actions) else " --no-clean"
        suggestions.append(f"prep-rooms {rooms_str}{no_clean_flag}{until_flag}")
    else:
        if "hold_room" in actions or "reserve_room" in actions:
            for r in rooms:
                suggestions.append(f"hold-until {r} {until_str}" if until_str else f"hold {r}")
        if "clean_room" in actions:
            for r in rooms:
                suggestions.append(f"clean {r}")

    if "evacuate_floor" in actions:
        for f in floors:
            c_flag = " --clean" if requires_clean else ""
            suggestions.append(f"evacuate-floor {f}{c_flag}{until_flag}")
    elif "hold_floor" in actions:
        for f in floors:
            suggestions.append(f"hold-floor-until {f} {until_str}" if until_str else f"hold-floor {f}")
    elif "hold_assign_floor" in actions:
        for f in floors:
            suggestions.append(f"hold-assign-floor {f}{until_flag}")
    if "clean_floor_hold" in actions:
        if set(floors) >= {1, 2, 3, 4} and "cap_cleaners" not in actions:
            suggestions.append(f"max-cleaners 0{until_flag}")
        else:
            for f in floors:
                suggestions.append(f"hold-clean-floor {f}{until_flag}")
    if "cap_cleaners" in actions and analysis.get("max_cleaners") is not None:
        suggestions.append(f"max-cleaners {analysis['max_cleaners']}{until_flag}")
    if "pause_repairs" in actions or analysis.get("repair_paused"):
        suggestions.append(f"pause-repairs{until_flag}")
    if "repair_room" in actions:
        for r in rooms:
            suggestions.append(f"repair {r}")
    return list(dict.fromkeys(suggestions))


def _parse_until_and_flags(values: list[str]) -> tuple[list[str], int | None, bool, bool]:
    """Extract positional args, --until HH:MM, --clean, and --no-clean flags."""
    positional: list[str] = []
    until_min: int | None = None
    want_clean = False
    no_clean = False
    i = 0
    while i < len(values):
        tok = values[i]
        if tok == "--until" and i + 1 < len(values):
            parsed = minutes(values[i + 1], None)
            if parsed is None:
                raise ValueError(f"Invalid time for --until: {values[i + 1]}")
            until_min = parsed
            i += 2
        elif tok == "--clean":
            want_clean = True
            i += 1
        elif tok == "--no-clean":
            no_clean = True
            i += 1
        else:
            positional.append(tok)
            i += 1
    return positional, until_min, want_clean, no_clean


class HotelAgent:
    def __init__(self, api, advisor=None, checkpoint_path: Path | None = None):
        self.api = api
        self.advisor = advisor
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None
        self.day_signature = None
        self.booking_analysis = {}
        self.message_analysis = {}
        self.notice_analysis = None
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
        self.clean_pending_verify = set()
        self.priority_clean_rooms = set()
        self.pending_evacuate_rooms = set()
        self.repairs = {}
        self.repair_active = None
        self.repair_retries = {}
        self.repair_paused = False
        self.max_cleaners = 2
        self.messages = {}
        self.replied = set()
        self.uncertain_replies = set()
        self.reply_retries = {}
        self.notice = None
        self.hold_rooms = set()
        self.hold_floors = set()
        self.assign_hold_rooms = set()
        self.assign_hold_floors = set()
        self.clean_hold_rooms = set()
        self.clean_hold_floors = set()
        self.timed_holds = {
            "room": {},
            "floor": {},
            "clean_floor": {},
            "max_cleaners": None,
            "repair_paused": None,
        }
        self.commands = SimpleQueue()
        self.cooldown = {}
        self.now = 360
        self.rooms_due = True
        self.bookings_due = True
        self.booking_hour = None
        self._pending_booking_pages: list[int] = []
        self.next_rooms = 0.0
        self.next_bookings = 0.0
        self.next_status = 0.0
        self._evac_retry_after = 0.0
        self.last_status = {}
        self.read_failures = {}
        self.waiting_for_day = False
        self._waiting_logged = False
        self._dirty_checkpoint = False

    def clock(self):
        self.now = max(self.now, minutes(self.api.hotel_time, self.now))

    def _mark_state_changed(self):
        self._dirty_checkpoint = True

    def save_checkpoint(self, force: bool = False):
        if not self.checkpoint_path or (not force and not self._dirty_checkpoint):
            return
        payload = {
            "day_signature": self.day_signature,
            "cursor": self.cursor,
            "seen_events": sorted(self.seen_events),
            "replied": sorted(self.replied),
            "uncertain_replies": sorted(self.uncertain_replies),
            "pending_messages": [
                {
                    "key": k,
                    "data": v[0],
                    "occurred": int(v[1]),
                    "topics": list(v[2]),
                    "escalate": bool(v[3]),
                    "repair": bool(v[4]),
                    "reply": v[5],
                }
                for k, v in self.messages.items()
                if k not in self.replied and k not in self.uncertain_replies
            ],
            "cancelled": sorted(self.cancelled),
            "bookings": self.bookings,
            "waiting": {str(k): int(v) for k, v in self.waiting.items()},
            "staying": {str(k): int(v) for k, v in self.staying.items()},
            "dirty_since": {str(k): int(v) for k, v in self.dirty_since.items()},
            "priority_clean_rooms": sorted(self.priority_clean_rooms),
            "pending_evacuate_rooms": sorted(self.pending_evacuate_rooms),
            "repairs": {str(k): [int(v[0]), bool(v[1])] for k, v in self.repairs.items()},
            "hold_rooms": sorted(self.hold_rooms),
            "hold_floors": sorted(self.hold_floors),
            "assign_hold_rooms": sorted(self.assign_hold_rooms),
            "assign_hold_floors": sorted(self.assign_hold_floors),
            "clean_hold_rooms": sorted(self.clean_hold_rooms),
            "clean_hold_floors": sorted(self.clean_hold_floors),
            "timed_holds": {
                "room": {str(k): int(v) for k, v in self.timed_holds["room"].items()},
                "floor": {str(k): int(v) for k, v in self.timed_holds["floor"].items()},
                "clean_floor": {str(k): int(v) for k, v in self.timed_holds["clean_floor"].items()},
                "max_cleaners": int(self.timed_holds["max_cleaners"]) if self.timed_holds["max_cleaners"] is not None else None,
                "repair_paused": int(self.timed_holds["repair_paused"]) if self.timed_holds["repair_paused"] is not None else None,
            },
            "max_cleaners": int(self.max_cleaners),
            "repair_paused": bool(self.repair_paused),
            "notice": self.notice,
            "now": int(self.now),
        }
        tmp = self.checkpoint_path.with_suffix(self.checkpoint_path.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, self.checkpoint_path)
            self._dirty_checkpoint = False
        except OSError as error:
            LOG.warning("Failed to write checkpoint: %s", error)

    def load_checkpoint(self) -> bool:
        """Resume state only if the server's first event matches our saved day signature."""
        if not self.checkpoint_path or not self.checkpoint_path.exists():
            return False
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            saved_sig = data.get("day_signature")
            if not saved_sig:
                return False
            peek = self.api.get("/events?after=0")
            events = rows(peek, "events")
            if not events:
                return False
            first = events[0]
            live_sig = [str(first["event_id"]), str(first["type"]), str(first.get("occurred_at", ""))]
            if live_sig != saved_sig:
                LOG.info("New hotel day detected; ignoring previous checkpoint.")
                return False
        except Exception as error:
            LOG.warning("Could not verify checkpoint (%s); starting fresh.", error)
            return False

        self.day_signature = saved_sig
        self.cursor = data.get("cursor", 0)
        self.seen_events = set(data.get("seen_events", []))
        self.replied = set(data.get("replied", []))
        self.uncertain_replies = set(data.get("uncertain_replies", []))
        for item in data.get("pending_messages") or []:
            mk = str(item["key"])
            if mk not in self.replied and mk not in self.uncertain_replies:
                self.messages[mk] = (
                    item["data"],
                    int(item["occurred"]),
                    list(item["topics"]),
                    bool(item["escalate"]),
                    bool(item["repair"]),
                    item["reply"],
                )
        self.cancelled = set(data.get("cancelled", []))
        self.bookings = {str(k): dict(v) for k, v in (data.get("bookings") or {}).items() if isinstance(v, dict)}
        self.waiting = {str(k): int(v) for k, v in (data.get("waiting") or {}).items()}
        for k in self.waiting:
            self.arrival_real_time.setdefault(k, time.monotonic())
        self.staying = {str(k): int(v) for k, v in (data.get("staying") or {}).items()}
        self.dirty_since = {int(k): int(v) for k, v in (data.get("dirty_since") or {}).items()}
        self.priority_clean_rooms = {int(x) for x in data.get("priority_clean_rooms", [])}
        self.pending_evacuate_rooms = {int(x) for x in data.get("pending_evacuate_rooms", [])}
        self.repairs = {int(k): (int(v[0]), bool(v[1])) for k, v in (data.get("repairs") or {}).items()}
        self.hold_rooms = {int(x) for x in data.get("hold_rooms", [])}
        self.hold_floors = {int(x) for x in data.get("hold_floors", [])}
        self.assign_hold_rooms = {int(x) for x in data.get("assign_hold_rooms", [])}
        self.assign_hold_floors = {int(x) for x in data.get("assign_hold_floors", [])}
        self.clean_hold_rooms = {int(x) for x in data.get("clean_hold_rooms", [])}
        self.clean_hold_floors = {int(x) for x in data.get("clean_hold_floors", [])}
        th = data.get("timed_holds") or {}
        self.timed_holds = {
            "room": {int(k): int(v) for k, v in (th.get("room") or {}).items()},
            "floor": {int(k): int(v) for k, v in (th.get("floor") or {}).items()},
            "clean_floor": {int(k): int(v) for k, v in (th.get("clean_floor") or {}).items()},
            "max_cleaners": int(th["max_cleaners"]) if th.get("max_cleaners") is not None else None,
            "repair_paused": int(th["repair_paused"]) if th.get("repair_paused") is not None else None,
        }
        self.max_cleaners = max(0, min(2, int(data.get("max_cleaners", 2))))
        self.repair_paused = bool(data.get("repair_paused", False))
        self.notice = data.get("notice")
        self.now = max(self.now, int(data.get("now", self.now)))
        self.bookings_due = True
        self.rooms_due = True
        LOG.info(
            "Resumed checkpoint: cursor=%s replied=%d waiting=%d staying=%d repairs=%d held_rooms=%s held_floors=%s",
            self.cursor, len(self.replied), len(self.waiting), len(self.staying), len(self.repairs),
            sorted(self.hold_rooms), sorted(self.hold_floors),
        )
        return True

    def _submit_ai(self, kind: str, text: str, guest: str | None = None, *, urgent: bool = False, context: dict | None = None):
        if not self.advisor:
            return None
        try:
            if isinstance(self.advisor, GeminiAdvisor):
                return self.advisor.submit(kind, text, guest, urgent=urgent, context=context)
            return self.advisor.submit(kind, text, guest)
        except TypeError:
            return self.advisor.submit(kind, text, guest)

    def _ai_elapsed(self, job) -> str:
        if self.advisor and hasattr(self.advisor, "elapsed_ms"):
            ms = self.advisor.elapsed_ms(job)
            if ms is not None:
                return f"{ms}ms"
        return "?"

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
            ctx = {
                "room_type": booking.get("room_type"),
                "children": booking.get("children"),
            }
            job = self._submit_ai("booking", booking.get("comment"), booking.get("guest"), context=ctx)
            if job != previous:
                booking.pop("_ai_preferences", None)
                self.booking_analysis[str(key)] = job

    def refresh_bookings(self):
        # Retry only remaining failed pages when a multi-page report hits 503 mid-fetch.
        if not self._pending_booking_pages:
            first = self.api.get("/bookings")
            for booking in rows(first, "bookings"):
                self.merge_booking(booking.get("booking_id"), booking, overwrite=False)
            pages = 1
            if isinstance(first, dict):
                raw_pages = first.get("pages", first.get("total_pages", 1))
                if isinstance(raw_pages, int) and raw_pages > 1:
                    pages = min(raw_pages, 50)
            self._pending_booking_pages = list(range(2, pages + 1))

        while self._pending_booking_pages:
            page = self._pending_booking_pages[0]
            try:
                batch = self.api.get(f"/bookings?page={page}")
            except ApiError as error:
                if error.status == 404:
                    self._pending_booking_pages.clear()
                    break
                raise
            batch_rows = rows(batch, "bookings")
            if not batch_rows:
                self._pending_booking_pages.clear()
                break
            for booking in batch_rows:
                self.merge_booking(booking.get("booking_id"), booking, overwrite=False)
            self._pending_booking_pages.pop(0)

        self.clock()
        self.booking_hour = self.now // 60
        self.bookings_due = False
        self.next_bookings = time.monotonic() + 2

    def refresh_rooms(self):
        self.rooms = {int(room["room"]): dict(room) for room in rows(self.api.get("/rooms"), "rooms")}
        self.clean_pending_verify.clear()
        self.clock()
        for number, room in self.rooms.items():
            occupant = room.get("occupied_by")
            empty = occupant in (None, "", 0, False)
            if not empty:
                key = str(occupant)
                if key in self.bookings:
                    self.staying[key] = number
                elif isinstance(occupant, str):
                    matches = [k for k in self.waiting if self.bookings.get(k, {}).get("guest") == occupant]
                    if not matches:
                        matches = [
                            k for k, b in self.bookings.items()
                            if k not in self.cancelled and b.get("guest") == occupant
                        ]
                    if len(matches) == 1:
                        self.staying[matches[0]] = number
            if flag(room.get("clean")):
                self.dirty_since.pop(number, None)
                self.cleaning.pop(number, None)
                if empty:
                    self.priority_clean_rooms.discard(number)
            elif empty:
                if number not in self.dirty_since:
                    self.dirty_since[number] = self.now
                    self._mark_state_changed()
                if flag(room.get("cleaner_inside")):
                    self.cleaning.setdefault(number, self.now + CLEAN_MINUTES)
                elif self.cleaning.get(number, self.now + 1) <= self.now:
                    self.cleaning.pop(number, None)
        for key, number in tuple(self.staying.items()):
            room = self.rooms.get(number)
            if room and room.get("occupied_by") in (None, "", 0, False):
                self.staying.pop(key, None)
                self._mark_state_changed()
        self.rooms_due = False
        self.next_rooms = time.monotonic() + 4

    def _log_event(self, event: dict):
        etype = event["type"]
        eid = event.get("event_id")
        occ = event.get("occurred_at")
        data = event.get("data") or {}
        if etype == "message.received":
            booking = self.bookings.get(str(data.get("booking_id")), {})
            safe = redact(data.get("text", ""), booking.get("guest"))
            LOG.info("EVENT %s %s @%s msg=%s booking=%s text=%r", eid, etype, occ, data.get("message_id"), data.get("booking_id"), safe)
        elif etype != "notice":
            LOG.info("EVENT %s %s @%s %s", eid, etype, occ, {k: v for k, v in data.items() if k != "comment"})

    def event(self, event):
        if self.day_signature is None:
            self.day_signature = [str(event["event_id"]), str(event["type"]), str(event.get("occurred_at", ""))]
        self._log_event(event)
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
                raw_changes = nested.get("to") if isinstance(nested.get("to"), dict) else nested
                changes = {
                    k: (v["to"] if isinstance(v, dict) and "to" in v else v)
                    for k, v in raw_changes.items()
                }
                self.merge_booking(raw_key, changes)
            if isinstance(data.get("field"), str) and ("value" in data or "new_value" in data):
                self.merge_booking(raw_key, {data["field"]: data.get("new_value", data.get("value"))})
            if key is None or not self.bookings.get(key, {}).get("room_type"):
                self.bookings_due = True
        elif kind == "booking.cancelled" and key is not None:
            self.cancelled.add(key)
            self.waiting.pop(key, None)
            self._mark_state_changed()
        elif kind == "guest.arrived" and key is not None:
            self.merge_booking(raw_key, data)
            if key not in self.cancelled:
                self.waiting.setdefault(key, occurred)
                self.arrival_real_time.setdefault(key, time.monotonic())
                self._mark_state_changed()
            self.rooms_due = True
            if not self.bookings.get(key, {}).get("room_type"):
                self.bookings_due = True
        elif kind == "guest.checked_out":
            popped_room = None
            if key is not None:
                popped_room = self.staying.pop(key, None)
                self.waiting.pop(key, None)
            room_num = data.get("room") if data.get("room") is not None else popped_room
            if room_num is not None:
                self.dirty_since[int(room_num)] = occurred
            self.rooms_due = True
            self._mark_state_changed()
        elif kind == "cleaning.finished":
            number = int(data["room"])
            self.cleaning.pop(number, None)
            self.dirty_since.pop(number, None)
            self.priority_clean_rooms.discard(number)
            self.rooms_due = True
            self._mark_state_changed()
        elif kind == "repair.finished":
            number = int(data["room"])
            self.repairs.pop(number, None)
            self.repair_retries.pop(number, None)
            self.rooms_due = True
            if self.repair_active and self.repair_active[0] == number:
                self.repair_active = None
            self._mark_state_changed()
        elif kind == "message.received":
            message_id = data.get("message_id")
            if message_id is not None and str(message_id) not in self.replied:
                topics, escalate, repair, reply = message_policy(data.get("text", ""))
                message_key = str(message_id)
                self.messages.setdefault(message_key, (data, occurred, topics, escalate, repair, reply))
                if self.advisor and message_key not in self.message_analysis:
                    booking = self.bookings.get(str(data.get("booking_id")), {})
                    urgent = is_critical_safety(data.get("text")) or is_urgent_message(data.get("text"))
                    ctx = {
                        "room_type": booking.get("room_type"),
                        "assigned_room": self.room_for(data.get("booking_id")),
                    }
                    job = self._submit_ai("message", data.get("text"), booking.get("guest"), urgent=urgent, context=ctx)
                    wait = 0 if is_critical_safety(data.get("text")) else 12
                    self.message_analysis[message_key] = (job, time.monotonic() + wait)
        elif kind == "notice":
            self.notice = str(data.get("text") or data.get("message") or event.get("text") or data)
            self._mark_state_changed()
            LOG.warning(
                "\a\n===== HOTEL NOTICE at %s =====\n%s\nType help for intervention commands.\n==============================",
                self.api.hotel_time, self.notice,
            )
            if self.advisor:
                job = self._submit_ai("notice", self.notice, None, urgent=True)
                self.notice_analysis = (job, time.monotonic() + 25)

    def poll_events(self):
        payload = self.api.get("/events?" + urlencode({"after": self.cursor}))
        self.clock()
        events = rows(payload, "events")
        for event in events:
            event_id = str(event["event_id"])
            if event_id not in self.seen_events:
                self.event(event)
                self.seen_events.add(event_id)
                self._mark_state_changed()
        envelope = payload if isinstance(payload, dict) else {}
        inner = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        next_cursor = envelope.get("next", inner.get("next"))
        if next_cursor is None and events:
            next_cursor = events[-1]["event_id"]
        advance = next_cursor is not None and str(next_cursor) != str(self.cursor)
        if advance:
            self.cursor = next_cursor
            self._mark_state_changed()
        return advance and len(events) >= 50

    def _check_notice_analysis(self):
        if not self.notice_analysis or not self.advisor:
            return
        job, deadline = self.notice_analysis
        ready, result = self.advisor.result(job)
        if not ready and time.monotonic() < deadline:
            return
        elapsed = self._ai_elapsed(job)
        self.notice_analysis = None
        if result:
            suggestions = format_notice_suggestions(result)
            LOG.warning(
                "NOTICE ANALYSIS (%s): %s | deadline=%s | duration=%s | release=%s | clean=%s | "
                "floors=%s | rooms=%s | suggested: %s",
                elapsed,
                result.get("summary"),
                result.get("deadline"),
                result.get("duration_minutes"),
                result.get("release_at"),
                result.get("requires_clean"),
                result.get("affected_floors"),
                result.get("affected_rooms"),
                "; ".join(suggestions) if suggestions else "(review manually)",
            )

    def check_timed_holds(self):
        for r, until_min in tuple(self.timed_holds["room"].items()):
            if self.now >= until_min:
                self.timed_holds["room"].pop(r, None)
                self.hold_rooms.discard(r)
                self.assign_hold_rooms.discard(r)
                self._mark_state_changed()
                LOG.info("%s Auto-released timed hold on room %s.", self.api.hotel_time, r)
        for f, until_min in tuple(self.timed_holds["floor"].items()):
            if self.now >= until_min:
                self.timed_holds["floor"].pop(f, None)
                self.hold_floors.discard(f)
                self.assign_hold_floors.discard(f)
                self._mark_state_changed()
                LOG.info("%s Auto-released timed hold on floor %s.", self.api.hotel_time, f)
        for f, until_min in tuple(self.timed_holds["clean_floor"].items()):
            if self.now >= until_min:
                self.timed_holds["clean_floor"].pop(f, None)
                self.clean_hold_floors.discard(f)
                self._mark_state_changed()
                LOG.info("%s Auto-released clean hold on floor %s.", self.api.hotel_time, f)
        mc_until = self.timed_holds.get("max_cleaners")
        if mc_until is not None and self.now >= mc_until:
            self.timed_holds["max_cleaners"] = None
            self.max_cleaners = 2
            self._mark_state_changed()
            LOG.info("%s Auto-restored max-cleaners to 2.", self.api.hotel_time)
        rp_until = self.timed_holds.get("repair_paused")
        if rp_until is not None and self.now >= rp_until:
            self.timed_holds["repair_paused"] = None
            self.repair_paused = False
            self._mark_state_changed()
            LOG.info("%s Auto-resumed automatic repairs.", self.api.hotel_time)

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
            if error.status == 429:
                return "rate_limited"
            return "uncertain" if error.ambiguous else "rejected"
        LOG.info("%s %s for %s -> %s", self.api.hotel_time, endpoint, target, payload)
        return "ok"

    def booking_ready(self, key):
        job = self.booking_analysis.get(key)
        if not self.advisor or job is None:
            return True
        ready, result = self.advisor.result(job)
        if ready:
            elapsed = self._ai_elapsed(job)
            self.booking_analysis.pop(key, None)
            if result is not None:
                self.bookings[key]["_ai_preferences"] = result
                self.ai_answers += 1
                LOG.info("AI booking %s (%s): %s", key, elapsed, result)
            else:
                self.rule_fallbacks += 1
                LOG.info("AI booking %s fell back to rules (%s)", key, elapsed)
            return True
        if key not in self.waiting:
            return False
        if self.now - self.waiting[key] >= 12 or time.monotonic() - self.arrival_real_time.get(key, 0) >= 6:
            self.booking_analysis.pop(key, None)
            self.rule_fallbacks += 1
            LOG.info("AI booking %s timed out waiting -> rules fallback", key)
            return True
        return False

    def _enrich_near_guest(self, booking: dict) -> dict:
        target_name = preference_details(booking).get("near_guest_name")
        if not target_name or booking.get("comment") and re.search(r"\broom\s*#?\s*[1-4]0[1-5]\b", str(booking["comment"]), re.I):
            return booking
        matches = [
            self.staying[k] for k, b in self.bookings.items()
            if k in self.staying and str(b.get("guest", "")).lower() == target_name.lower()
        ]
        if len(matches) == 1:
            copy = dict(booking)
            ai_prefs = dict(booking.get("_ai_preferences") or {})
            ai_prefs["preferred_room"] = matches[0]
            ai_prefs["near_room"] = True
            copy["_ai_preferences"] = ai_prefs
            return copy
        return booking

    def _room_assign_blocked(self, number: int, floor: int) -> bool:
        return (
            number in self.hold_rooms
            or floor in self.hold_floors
            or number in self.assign_hold_rooms
            or floor in self.assign_hold_floors
        )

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
            (key, self._enrich_near_guest(self.bookings[key]))
            for key in sorted(self.waiting, key=self.waiting.get)
            if key in self.bookings and self.bookings[key].get("room_type")
            and self.booking_ready(key)
            and self.cooldown.get(("/assign", key), 0) <= time.monotonic()
        ]
        free = [
            room for number, room in sorted(self.rooms.items())
            if available(room)
            and number not in self.cleaning
            and number not in self.repairs
            and not self._room_assign_blocked(number, int(room["floor"]))
            and (not self.repair_active or self.repair_active[0] != number)
        ]

        preserve_access = False
        step_free_needed = 0
        preserve_family = 0
        preserve_double = 0
        for key, booking in self.bookings.items():
            if key in self.cancelled or key in self.staying or key in self.waiting:
                continue
            arr = minutes(booking.get("arrival_time"), None)
            if arr is not None and arr < self.now - 30:
                continue
            d = preference_details(booking)
            if d["step_free"]:
                preserve_access = True
                step_free_needed += 1
            min_rank = d["preferred_min_rank"]
            if min_rank >= 2:
                preserve_family += 1
            elif min_rank == 1:
                preserve_double += 1

        assignments = choose_assignments(
            candidates, free,
            preserve_access=preserve_access,
            preserve_family=preserve_family,
            preserve_double=preserve_double,
            step_free_needed=step_free_needed,
        )
        for key, room in assignments:
            result = self.apply("/assign", {"booking_id": self.bookings[key]["booking_id"], "room": room}, key)
            if result == "ok":
                self.staying[key] = room
                self.waiting.pop(key, None)
                self.rooms[room]["occupied_by"] = self.bookings[key]["booking_id"]
                self._mark_state_changed()
            elif result == "uncertain":
                self.rooms_due = True
                break

    def room_for(self, raw_key):
        if raw_key is None:
            return None
        key = str(raw_key)
        if key in self.staying:
            return self.staying[key]
        return next(
            (number for number, room in self.rooms.items() if str(room.get("occupied_by")) == key),
            None,
        )

    def reply(self, limit=4):
        ordered = sorted(
            self.messages,
            key=lambda key: self.messages[key][1] + (30 if "safety" in self.messages[key][2] else 120),
        )
        attempts = 0
        for key in ordered:
            data, occurred, topics, escalate, repair, reply = self.messages[key]
            target_room = extract_target_room(data.get("text"))
            if key in self.message_analysis:
                job, deadline = self.message_analysis[key]
                ready, result = self.advisor.result(job)
                if not ready and time.monotonic() < deadline and self.now - occurred < 18:
                    continue
                elapsed = self._ai_elapsed(job)
                self.message_analysis.pop(key)
                if result is not None:
                    topics, escalate, repair, reply = message_policy(data.get("text", ""), result)
                    if result.get("target_room") is not None:
                        target_room = int(result["target_room"])
                    self.messages[key] = (data, occurred, topics, escalate, repair, reply)
                    self.ai_answers += 1
                    LOG.info("AI msg %s (%s): %s -> escalate=%s repair=%s", key, elapsed, result, escalate, repair)
                else:
                    self.rule_fallbacks += 1
                    LOG.info("AI msg %s fell back to rules (%s) -> topics=%s escalate=%s repair=%s", key, elapsed, topics, escalate, repair)
            room = target_room if target_room in self.rooms else self.room_for(data.get("booking_id"))
            if repair and room is not None and not (
                self.repair_active and self.repair_active[0] == room
            ):
                previous = self.repairs.get(room)
                self.repairs[room] = (
                    min(previous[0], occurred) if previous else occurred,
                    "safety" in topics or bool(previous and previous[1]),
                )
                self._mark_state_changed()
            if key in self.replied or key in self.uncertain_replies:
                if not repair or room is not None or self.now >= occurred + 120:
                    self.messages.pop(key, None)
                continue
            if attempts >= limit:
                break
            safe_reply = enforce_no_refund_promise(reply)
            payload = {"message_id": data["message_id"], "topics": topics, "escalate": escalate, "text": safe_reply}
            result = self.apply("/reply", payload, key)
            if result != "cooldown":
                attempts += 1
            if result == "ok":
                self.replied.add(key)
                self.reply_retries.pop(key, None)
                self._mark_state_changed()
            elif result == "uncertain":
                retries = self.reply_retries.get(key, 0) + 1
                self.reply_retries[key] = retries
                # Retry transient 5xx/connection faults safely on /reply (if already applied, 409/400 closes it).
                if retries < 3:
                    self.cooldown[("/reply", key)] = time.monotonic() + 3
                    LOG.warning("Reply %s had uncertain outcome (attempt %d/3). Will retry.", key, retries)
                else:
                    self.uncertain_replies.add(key)
                    self._mark_state_changed()
                    LOG.warning("Reply %s outcome remained unknown after 3 attempts.", key)
            elif result == "rejected" and self.reply_retries.get(key, 0) > 0:
                self.replied.add(key)
                self.reply_retries.pop(key, None)
                self._mark_state_changed()
            if (key in self.replied or key in self.uncertain_replies) and (not repair or room is not None):
                self.messages.pop(key, None)

    def schedule_repairs(self):
        if self.repair_paused:
            return
        if self.repair_active:
            if self.repair_active[1] > self.now:
                return
            self.repair_active = None
        for room in sorted(self.repairs, key=lambda number: (not self.repairs[number][1], self.repairs[number][0])):
            if room in self.cleaning or flag(self.rooms.get(room, {}).get("cleaner_inside")):
                continue
            result = self.apply("/repair", {"room": room}, room)
            if result == "ok":
                self.repair_active = (room, self.now + REPAIR_MINUTES)
                self.repairs.pop(room)
                self.repair_retries.pop(room, None)
                self._mark_state_changed()
                return
            if result == "uncertain":
                retries = self.repair_retries.get(room, 0) + 1
                self.repair_retries[room] = retries
                if retries < 3:
                    # Retry 5xx/timeout safely like /reply; if it actually started, retry gets 409.
                    self.cooldown[("/repair", str(room))] = time.monotonic() + 3
                    LOG.warning("Repair %s had uncertain outcome (attempt %d/3). Will retry.", room, retries)
                else:
                    self.repair_active = (room, self.now + REPAIR_MINUTES)
                    self.repairs.pop(room)
                    self.repair_retries.pop(room, None)
                    self._mark_state_changed()
                return
            if result == "rejected" and self.repair_retries.get(room, 0) > 0:
                # 409 after a prior uncertain attempt means the repair person is already on it.
                self.repair_active = (room, self.now + REPAIR_MINUTES)
                self.repairs.pop(room)
                self.repair_retries.pop(room, None)
                self._mark_state_changed()
                return

    def schedule_cleaning(self):
        active_cleaners = set(self.cleaning) | self.clean_pending_verify
        if len(active_cleaners) >= self.max_cleaners:
            return
        waiting = [self.bookings[key] for key in self.waiting if key in self.bookings]

        def priority(number):
            room = self.rooms[number]
            dirty_at = self.dirty_since[number]
            is_priority = number in self.priority_clean_rooms
            overdue_soon = self.now >= dirty_at + 240 - 2 * CLEAN_MINUTES
            costs = [room_cost(booking, room, False) for booking in waiting]
            fits = [cost for cost in costs if cost is not None]
            return (not is_priority, not overdue_soon, not fits, dirty_at, min(fits, default=0))

        candidates = sorted(self.dirty_since.keys() & self.rooms.keys(), key=priority)
        for number in candidates:
            if len(active_cleaners) >= self.max_cleaners:
                break
            room = self.rooms[number]
            floor = int(room["floor"])
            is_priority = number in self.priority_clean_rooms
            if (
                number in active_cleaners
                or number in self.clean_hold_rooms
                or floor in self.clean_hold_floors
                or (not is_priority and (number in self.hold_rooms or floor in self.hold_floors))
                or (self.repair_active and self.repair_active[0] == number)
            ):
                continue
            if flag(room.get("clean")) or flag(room.get("cleaner_inside")) or room.get("occupied_by") not in (None, "", 0, False):
                continue
            result = self.apply("/clean", {"room": number}, number)
            if result == "ok":
                self.cleaning[number] = self.now + CLEAN_MINUTES
                active_cleaners.add(number)
            elif result == "uncertain":
                # Reserve slot briefly until /rooms refreshes cleaner_inside; retry right away if it didn't start.
                self.clean_pending_verify.add(number)
                active_cleaners.add(number)
                LOG.warning("Clean %s had uncertain outcome; verifying via /rooms before retrying.", number)

    def _safe_refresh_rooms(self):
        try:
            self.refresh_rooms()
        except ApiError as error:
            LOG.warning("rooms refresh during crisis command got %s; using cached snapshot.", error)

    def _prep_rooms(
        self,
        target_rooms: list[int],
        *,
        clean: bool = True,
        until_min: int | None = None,
        hold_individually: bool = True,
    ):
        target_set = set(target_rooms)
        for r in target_rooms:
            if hold_individually:
                self.hold_rooms.add(r)
                if until_min is not None:
                    self.timed_holds["room"][r] = until_min
            if clean:
                self.priority_clean_rooms.add(r)
        self._mark_state_changed()

        self._safe_refresh_rooms()
        occupants = []
        missing_booking = False
        for number in sorted(target_set):
            room = self.rooms.get(number)
            if not room:
                LOG.warning("Unknown room %s skipped.", number)
                continue
            occ = room.get("occupied_by")
            if occ not in (None, "", 0, False):
                key = str(occ)
                if key not in self.bookings:
                    missing_booking = True
                occupants.append((key, number))
        if missing_booking:
            try:
                self.refresh_bookings()
            except ApiError:
                pass

        known_occupants = []
        for key, old_room in occupants:
            if key in self.bookings:
                known_occupants.append((key, self.bookings[key], old_room))
            else:
                LOG.warning("Cannot auto-move unknown occupant %r in room %s", key, old_room)

        moved_any = False
        if known_occupants:
            targets = [
                room for number, room in sorted(self.rooms.items())
                if available(room)
                and number not in target_set
                and number not in self.cleaning
                and number not in self.repairs
                and not self._room_assign_blocked(number, int(room["floor"]))
                and (not self.repair_active or self.repair_active[0] != number)
            ]
            matched = dict(choose_assignments([(k, b) for k, b, _ in known_occupants], targets, False))
            for key, booking, old_room in known_occupants:
                new_room = matched.get(key)
                if new_room is None:
                    self.pending_evacuate_rooms.add(old_room)
                    self._mark_state_changed()
                    LOG.warning("No valid replacement room found for %s (currently in %s)! Queued for retry.", key, old_room)
                    continue
                if self.apply("/assign", {"booking_id": booking["booking_id"], "room": new_room}, key) == "ok":
                    moved_any = True
                    self.staying[key] = new_room
                    self.rooms[old_room]["occupied_by"] = None
                    self.rooms[new_room]["occupied_by"] = booking["booking_id"]
                    self.dirty_since[old_room] = self.now
                    self.pending_evacuate_rooms.discard(old_room)
                    self.rooms_due = True
                    self._mark_state_changed()
                    LOG.warning("Moved %s from %s -> %s", key, old_room, new_room)
                else:
                    self.pending_evacuate_rooms.add(old_room)
                    self._mark_state_changed()

        for r in sorted(target_set):
            room = self.rooms.get(r)
            if room and room.get("occupied_by") in (None, "", 0, False):
                self.pending_evacuate_rooms.discard(r)
            if self.repair_active and self.repair_active[0] == r:
                LOG.warning(
                    "Room %s has an active repair until ~%s; priority-clean will auto-fire right after.",
                    r, fmt_minutes(self.repair_active[1]),
                )
        if clean:
            if moved_any:
                self._safe_refresh_rooms()
            self.schedule_cleaning()

    def retry_pending_evacuations(self):
        if not self.pending_evacuate_rooms or time.monotonic() < self._evac_retry_after:
            return
        pending = sorted(self.pending_evacuate_rooms)
        still_occupied = [
            r for r in pending
            if r in self.rooms and self.rooms[r].get("occupied_by") not in (None, "", 0, False)
        ]
        for r in pending:
            if r not in still_occupied:
                self.pending_evacuate_rooms.discard(r)
        if still_occupied:
            ready_to_retry = [
                r for r in still_occupied
                if self.cooldown.get(("/assign", str(self.rooms[r]["occupied_by"])), 0) <= time.monotonic()
            ]
            if ready_to_retry:
                self._evac_retry_after = time.monotonic() + 2.5
                self._prep_rooms(
                    ready_to_retry,
                    clean=any(r in self.priority_clean_rooms for r in ready_to_retry),
                    hold_individually=False,
                )

    def _evacuate_floor(self, floor: int, *, clean: bool = False, until_min: int | None = None):
        self.hold_floors.add(floor)
        if until_min is not None:
            self.timed_holds["floor"][floor] = until_min
        self._mark_state_changed()
        self._safe_refresh_rooms()
        floor_rooms = [number for number, room in sorted(self.rooms.items()) if int(room["floor"]) == floor]
        if clean:
            for r in floor_rooms:
                self.priority_clean_rooms.add(r)
        occupants = []
        for number in floor_rooms:
            occ = self.rooms[number].get("occupied_by")
            if occ not in (None, "", 0, False):
                occupants.append((str(occ), number))
        if not occupants:
            LOG.info("Floor %s held. No staying guests to evacuate.", floor)
            if clean:
                self.schedule_cleaning()
            return
        self._prep_rooms([r for _, r in occupants], clean=clean, until_min=None, hold_individually=False)

    def _manual_reply(self, args: list[str]):
        if len(args) == 1:
            key = args[0]
            if key not in self.messages or key in self.uncertain_replies:
                raise ValueError("No pending reply with that ID.")
            self.reply()
            return
        msg_id = args[0]
        topics = None
        escalate = None
        text_parts = []
        i = 1
        while i < len(args):
            if args[i] == "--topics" and i + 1 < len(args):
                topics = [t.strip() for t in args[i + 1].split(",") if t.strip()]
                i += 2
            elif args[i] == "--escalate" and i + 1 < len(args):
                escalate = flag(args[i + 1])
                i += 2
            else:
                text_parts.append(args[i])
                i += 1
        if not topics or any(t not in MESSAGE_TOPICS for t in topics) or escalate is None or not text_parts:
            raise ValueError('Usage: reply MSG_ID --topics t1,t2 --escalate true|false "reply text"')
        safe_text = enforce_no_refund_promise(" ".join(text_parts))
        raw_mid = int(msg_id) if msg_id.isdigit() else msg_id
        payload = {"message_id": raw_mid, "topics": topics, "escalate": escalate, "text": safe_text}
        if self.apply("/reply", payload, msg_id) == "ok":
            self.replied.add(msg_id)
            self.messages.pop(msg_id, None)
            self._mark_state_changed()

    def command(self, command):
        args = shlex.split(command)
        if not args:
            return
        kind, *values = args
        if kind == "help":
            LOG.info(
                "Commands: notice | status | rooms | bookings | "
                "prep-rooms R1 [R2...] [--no-clean] [--until HH:MM] | "
                "evacuate-floor F [--clean] [--until HH:MM] | "
                "hold R | hold-until R HH:MM | hold-floor F | hold-floor-until F HH:MM | "
                "hold-assign R | hold-assign-floor F | release-assign R | release-assign-floor F | "
                "hold-clean R | hold-clean-floor F | release-clean R | release-clean-floor F | "
                "release R | release-floor F | max-cleaners 0..2 | pause-repairs | resume-repairs | "
                "assign BOOKING ROOM | clean ROOM | repair ROOM | "
                "reply MSG_ID [--topics a,b --escalate true|false \"text\"] | quit"
            )
        elif kind == "notice":
            LOG.info("%s", self.notice or "No notice received.")
        elif kind == "status":
            LOG.info(
                "Hotel time %s | waiting %s | cleaning %s (max %d, priority=%s) | "
                "repair %s (paused=%s, queued=%s) | held rooms %s | held floors %s | "
                "assign-held rooms %s floors %s | clean-held rooms %s floors %s | timed=%s",
                self.api.hotel_time, list(self.waiting), list(self.cleaning), self.max_cleaners,
                sorted(self.priority_clean_rooms), self.repair_active, self.repair_paused, list(self.repairs),
                sorted(self.hold_rooms), sorted(self.hold_floors),
                sorted(self.assign_hold_rooms), sorted(self.assign_hold_floors),
                sorted(self.clean_hold_rooms), sorted(self.clean_hold_floors),
                {
                    "room": {r: fmt_minutes(t) for r, t in sorted(self.timed_holds["room"].items())},
                    "floor": {f: fmt_minutes(t) for f, t in sorted(self.timed_holds["floor"].items())},
                    "clean_floor": {f: fmt_minutes(t) for f, t in sorted(self.timed_holds["clean_floor"].items())},
                    "max_cleaners": fmt_minutes(self.timed_holds["max_cleaners"]) if self.timed_holds["max_cleaners"] is not None else None,
                    "repair_paused": fmt_minutes(self.timed_holds["repair_paused"]) if self.timed_holds["repair_paused"] is not None else None,
                },
            )
            if self.advisor:
                stats = self.advisor.stats() if hasattr(self.advisor, "stats") else {}
                LOG.info("Gemini results %s | rules fallbacks %s | advisor=%s", self.ai_answers, self.rule_fallbacks, stats)
        elif kind == "rooms":
            for number, room in sorted(self.rooms.items()):
                state = (
                    f"occupied({room['occupied_by']})" if room.get("occupied_by") not in (None, "", 0, False)
                    else "cleaning" if number in self.cleaning
                    else "repair_queued" if number in self.repairs
                    else "clean" if flag(room.get("clean"))
                    else "dirty"
                )
                tags = []
                if number in self.hold_rooms or int(room["floor"]) in self.hold_floors:
                    tags.append("HELD")
                if number in self.priority_clean_rooms:
                    tags.append("PRIO-CLEAN")
                if number in self.assign_hold_rooms or int(room["floor"]) in self.assign_hold_floors:
                    tags.append("NO-ASSIGN")
                if number in self.clean_hold_rooms or int(room["floor"]) in self.clean_hold_floors:
                    tags.append("NO-CLEAN")
                suffix = f" [{', '.join(tags)}]" if tags else ""
                LOG.info("Room %s | %s | %s%s", number, room.get("type"), state, suffix)
        elif kind == "bookings":
            for key, b in sorted(self.bookings.items()):
                if key in self.cancelled:
                    st = "cancelled"
                elif key in self.staying:
                    st = f"staying@{self.staying[key]}"
                elif key in self.waiting:
                    st = f"waiting(since {fmt_minutes(self.waiting[key])})"
                else:
                    st = b.get("status", "booked")
                LOG.info("%s | %s | %s | sf=%s | ch=%s | %s",
                         key, b.get("guest"), b.get("room_type"), b.get("step_free"), b.get("children"), st)
        elif kind in {"hold", "hold-floor", "release", "release-floor"} and len(values) == 1:
            target = self.hold_floors if kind.endswith("-floor") else self.hold_rooms
            num = int(values[0])
            if kind.startswith("hold"):
                target.add(num)
            else:
                target.discard(num)
                self.timed_holds["floor" if kind.endswith("-floor") else "room"].pop(num, None)
            self._mark_state_changed()
            LOG.info("%s %s", kind, values[0])
        elif kind == "hold-until" and len(values) == 2:
            r, until_min = int(values[0]), minutes(values[1], None)
            if until_min is None:
                raise ValueError("Usage: hold-until ROOM HH:MM")
            self.hold_rooms.add(r)
            self.timed_holds["room"][r] = until_min
            self._mark_state_changed()
            LOG.info("Held room %s until %s", r, fmt_minutes(until_min))
        elif kind == "hold-floor-until" and len(values) == 2:
            f, until_min = int(values[0]), minutes(values[1], None)
            if until_min is None:
                raise ValueError("Usage: hold-floor-until FLOOR HH:MM")
            self.hold_floors.add(f)
            self.timed_holds["floor"][f] = until_min
            self._mark_state_changed()
            LOG.info("Held floor %s until %s", f, fmt_minutes(until_min))
        elif kind in {"hold-assign", "hold-assign-floor", "release-assign", "release-assign-floor"} and values:
            pos, until_min, _, _ = _parse_until_and_flags(values)
            if len(pos) != 1:
                raise ValueError(f"Usage: {kind} NUMBER [--until HH:MM]")
            num = int(pos[0])
            is_floor = kind.endswith("-floor")
            target = self.assign_hold_floors if is_floor else self.assign_hold_rooms
            if kind.startswith("hold"):
                target.add(num)
                if until_min is not None:
                    self.timed_holds["floor" if is_floor else "room"][num] = until_min
            else:
                target.discard(num)
                self.timed_holds["floor" if is_floor else "room"].pop(num, None)
            self._mark_state_changed()
            LOG.info("%s %s%s", kind, num, f" until {fmt_minutes(until_min)}" if until_min is not None else "")
        elif kind in {"hold-clean", "hold-clean-floor", "release-clean", "release-clean-floor"} and values:
            pos, until_min, _, _ = _parse_until_and_flags(values)
            if len(pos) != 1:
                raise ValueError(f"Usage: {kind} NUMBER [--until HH:MM]")
            num = int(pos[0])
            is_floor = kind.endswith("-floor")
            target = self.clean_hold_floors if is_floor else self.clean_hold_rooms
            if kind.startswith("hold"):
                target.add(num)
                if is_floor and until_min is not None:
                    self.timed_holds["clean_floor"][num] = until_min
            else:
                target.discard(num)
                if is_floor:
                    self.timed_holds["clean_floor"].pop(num, None)
            self._mark_state_changed()
            LOG.info("%s %s%s", kind, num, f" until {fmt_minutes(until_min)}" if until_min is not None else "")
        elif kind == "max-cleaners" and values:
            pos, until_min, _, _ = _parse_until_and_flags(values)
            if len(pos) != 1:
                raise ValueError("Usage: max-cleaners 0..2 [--until HH:MM]")
            n = int(pos[0])
            if n not in range(0, 3):
                raise ValueError("max-cleaners must be 0, 1, or 2.")
            self.max_cleaners = n
            self.timed_holds["max_cleaners"] = until_min
            self._mark_state_changed()
            LOG.info("max-cleaners set to %d%s", n, f" until {fmt_minutes(until_min)}" if until_min is not None else "")
        elif kind == "pause-repairs":
            _, until_min, _, _ = _parse_until_and_flags(values)
            self.repair_paused = True
            self.timed_holds["repair_paused"] = until_min
            self._mark_state_changed()
            LOG.info("Automatic repairs paused%s.", f" until {fmt_minutes(until_min)}" if until_min is not None else "")
        elif kind == "resume-repairs":
            self.repair_paused = False
            self.timed_holds["repair_paused"] = None
            self._mark_state_changed()
            LOG.info("Automatic repairs resumed.")
        elif kind == "prep-rooms" and values:
            pos, until_min, _, no_clean = _parse_until_and_flags(values)
            if not pos:
                raise ValueError("Usage: prep-rooms R1 [R2...] [--no-clean] [--until HH:MM]")
            self._prep_rooms([int(r) for r in pos], clean=not no_clean, until_min=until_min)
        elif kind == "evacuate-floor" and values:
            pos, until_min, want_clean, _ = _parse_until_and_flags(values)
            if len(pos) != 1:
                raise ValueError("Usage: evacuate-floor FLOOR [--clean] [--until HH:MM]")
            self._evacuate_floor(int(pos[0]), clean=want_clean, until_min=until_min)
        elif kind == "assign" and len(values) == 2:
            key, number = values[0], int(values[1])
            self._safe_refresh_rooms()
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
                self._mark_state_changed()
        elif kind == "clean" and len(values) == 1:
            number = int(values[0])
            self._safe_refresh_rooms()
            room = self.rooms.get(number)
            if (
                not room or flag(room.get("clean")) or flag(room.get("cleaner_inside"))
                or room.get("occupied_by") not in (None, "", 0, False)
                or len(self.cleaning) >= self.max_cleaners or number in self.cleaning
                or (self.repair_active and self.repair_active[0] == number)
            ):
                raise ValueError("Cleaning needs a vacant dirty room and an available cleaner.")
            result = self.apply("/clean", {"room": number}, number)
            if result == "ok":
                self.cleaning[number] = self.now + CLEAN_MINUTES
            elif result == "uncertain":
                self.clean_pending_verify.add(number)
                LOG.warning("Clean %s had uncertain outcome; verifying via /rooms before retrying.", number)
        elif kind == "repair" and len(values) == 1:
            number = int(values[0])
            if number not in self.rooms:
                raise ValueError("Unknown room.")
            self.repairs[number] = (self.now, True)
            self._mark_state_changed()
            self.schedule_repairs()
        elif kind == "reply" and values:
            self._manual_reply(values)
        elif kind == "quit":
            raise KeyboardInterrupt
        else:
            raise ValueError("Unknown command. Type help.")

    def refresh_status(self):
        result = self.api.get("/status")
        if not isinstance(result, dict):
            raise ValueError("GET /status should return a JSON object.")
        if self.waiting_for_day:
            LOG.info("Hotel day is now LIVE at %s!", self.api.hotel_time)
            self.waiting_for_day = False
        inner = result.get("data")
        self.last_status = {**result, **inner} if isinstance(inner, dict) else result
        self.clock()
        self.next_status = time.monotonic() + 5

    def read(self, name, callback):
        try:
            result = callback()
            self.read_failures.pop(name, None)
            return result
        except ApiError as error:
            if error.status == 410:
                self.last_status = {**self.last_status, "finished": True}
                return None
            if error.status == 409 and name == "status" and self.day_signature is None and not self.cursor:
                self.waiting_for_day = True
                if not self._waiting_logged:
                    LOG.info("Waiting for the hotel day to start on the assessment page...")
                    self._waiting_logged = True
                self.next_status = time.monotonic() + 2
                return None
            if error.status in {401, 403, 404}:
                raise
            now = time.monotonic()
            urgent_poll = (name in {"events", "rooms"}) and bool(self.waiting or self.priority_clean_rooms)
            retry_gap = 1.0 if (name in {"events", "rooms"} and self.waiting) else (1.5 if urgent_poll else 2.5)
            if self.read_failures.get(name, 0) <= now:
                LOG.warning("%s received %s. Will retry.", name, error)
                self.read_failures[name] = now + retry_gap
            return None

    def run(self):
        LOG.info("Connecting to the hotel. Type help for controls.")
        while True:
            current = time.monotonic()
            if current >= self.next_status:
                self.read("status", self.refresh_status)
                if finished(self.last_status) or self.now >= 22 * 60:
                    self.save_checkpoint()
                    LOG.info("The hotel day finished at %s.", self.api.hotel_time)
                    if self.advisor:
                        stats = self.advisor.stats() if hasattr(self.advisor, "stats") else {}
                        LOG.info("Gemini results %s | rules fallbacks %s | advisor=%s", self.ai_answers, self.rule_fallbacks, stats)
                    return
            if self.waiting_for_day:
                time.sleep(0.5)
                continue
            self.check_timed_holds()
            missing_waiting_type = any(not self.bookings.get(k, {}).get("room_type") for k in self.waiting)
            if (self.bookings_due or (self.booking_hour != self.now // 60 and not self.waiting) or missing_waiting_type) and current >= self.next_bookings:
                self.next_bookings = current + 2
                self.read("bookings", self.refresh_bookings)
            for _ in range(4):
                if not self.read("events", self.poll_events):
                    break
            if self.rooms_due or current >= self.next_rooms:
                self.read("rooms", self.refresh_rooms)
            self._check_notice_analysis()
            while True:
                try:
                    command = self.commands.get_nowait()
                except Empty:
                    break
                try:
                    self.command(command)
                except ValueError as error:
                    LOG.warning("%s", error)
            self.retry_pending_evacuations()
            self.reply()
            self.allocate()
            self.schedule_repairs()
            self.schedule_cleaning()
            self.save_checkpoint()
            time.sleep(0.2 if self.waiting else 0.45)


def read_commands(queue):
    for line in sys.stdin:
        queue.put(line.strip())


def configure_logging() -> Path:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    log_path = Path(__file__).with_name(f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    return log_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rules-only", action="store_true", help="Use the local rules without calling Gemini.")
    mode.add_argument("--check-ai", action="store_true", help="Test Gemini with fictional inputs before starting a hotel run.")
    parser.add_argument("--gemini-model", help="Override HOTEL_GEMINI_MODEL for this run.")
    parser.add_argument("--fresh", action="store_true", help="Ignore any saved mid-day checkpoint.")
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
                LOG.info("Gemini returned valid calls to all hotel tools.")
                return 0
        except Exception as error:
            LOG.error("Gemini preflight failed (%s). Check dependencies and Gemini Web access.", type(error).__name__)
            return 1
        LOG.error("Gemini preflight did not return the expected tool results.")
        return 1
    log_path = configure_logging()
    LOG.info("Session log: %s", log_path.name)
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
            LOG.info("Gemini Web (%s) is the primary interpreter for guest text and notices.", model)
        except ImportError:
            LOG.warning("Gemini dependencies are unavailable. Install requirements.txt to use Gemini. Running local rules.")
    agent = HotelAgent(HotelApi(key), advisor, checkpoint_path=DEFAULT_CHECKPOINT)
    if not args.fresh:
        agent.load_checkpoint()
    Thread(target=read_commands, args=(agent.commands,), daemon=True).start()
    try:
        agent.run()
    except KeyboardInterrupt:
        agent.save_checkpoint(force=True)
        LOG.info("Stopped at %s.", agent.api.hotel_time or "an unknown hotel time")
    except ApiError as error:
        agent.save_checkpoint(force=True)
        LOG.error("Hotel API access failed (%s). Check your key and run status.", error)
        return 1
    except (ValueError, TypeError, KeyError) as error:
        agent.save_checkpoint(force=True)
        LOG.error("Unexpected API response: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
