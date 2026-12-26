"""Hotel-specific Agent Lib tools. Every tool returns validated suggestions."""

from typing import Literal, get_args

MessageTopic = Literal[
    "room_problem", "noise", "late_arrival", "early_checkin",
    "refund", "lost_property", "safety", "question",
]
MESSAGE_TOPICS = set(get_args(MessageTopic))

NoticeAction = Literal[
    "prep_rooms", "hold_floor", "hold_room", "hold_assign_floor", "evacuate_floor",
    "move_guest", "clean_floor_hold", "cap_cleaners", "pause_repairs",
    "repair_room", "clean_room", "reserve_room", "other",
]
NOTICE_ACTIONS = set(get_args(NoticeAction))

_TOPIC_ALIASES = {
    "repair": "room_problem",
    "maintenance": "room_problem",
    "room_issue": "room_problem",
    "room_fault": "room_problem",
    "housekeeping": "room_problem",
    "billing": "refund",
    "charge": "refund",
    "compensation": "refund",
    "discount": "refund",
    "hazard": "safety",
    "emergency": "safety",
    "injury": "safety",
    "security": "safety",
    "lost": "lost_property",
    "missing_item": "lost_property",
    "found_item": "lost_property",
    "early_arrival": "early_checkin",
    "late_checkin": "late_arrival",
}


def _validate_room(room: int | None, field_name: str = "room") -> int | None:
    if room is None:
        return None
    if (
        type(room) is not int
        or room // 100 not in range(1, 5)
        or room % 100 not in range(1, 6)
    ):
        raise ValueError(f"{field_name} must be a valid hotel room number (101-405).")
    return room


def _validate_floors(floors: list[int] | None, field_name: str) -> list[int]:
    if floors is None:
        return []
    if not isinstance(floors, list) or any(type(x) is not int or x not in range(1, 5) for x in floors):
        raise ValueError(f"{field_name} must use floor numbers 1 through 4.")
    return list(dict.fromkeys(floors))


def _validate_rooms(rooms: list[int] | None, field_name: str) -> list[int]:
    if rooms is None:
        return []
    if not isinstance(rooms, list):
        raise ValueError(f"{field_name} must be a list of valid hotel room numbers.")
    return list(dict.fromkeys(_validate_room(r, field_name) for r in rooms if r is not None))


def report_guest_message(
    topics: list[MessageTopic],
    needs_repair: bool,
    escalate: bool | None = None,
    target_room: int | None = None,
    already_resolved: bool = False,
) -> dict:
    """Classify a simulated guest message. Include every applicable topic.

    Valid topics: room_problem, noise, late_arrival, early_checkin, refund,
    lost_property, safety, question.
    - safety: ONLY when someone could be hurt, trapped, attacked, or exposed to
      fire/smoke/gas/fumes/bare wiring/water on electricity/broken glass/injury/
      unsecured exterior lock/medical emergency. Routine broken plumbing or
      fixtures (snapped shower head, leaking tap, AC, TV, lamp, clogged drain)
      are room_problem, NOT safety. Do NOT flag slippers, smoke-free floors,
      fire exit mentions, outdoor weather, or negated safety.
    - refund: wants money back, refund, discount, comp, credit, waived charge,
      or deposit back. Do NOT flag negations like 'no refund needed'.
    - question: ONLY for genuine hotel info questions (hours, wifi, breakfast,
      parking, checkout time, whether someone is at reception). Do NOT add
      question merely because a complaint or request is phrased politely as a
      question (e.g. 'Can someone fix the shower?', 'Could they keep it down?',
      'Can I check in early?', 'Have you found my wallet?').
    - escalate: true ONLY when refund or safety applies; false otherwise.
    - needs_repair: true ONLY for broken or malfunctioning room fixtures or
      equipment NOT already fixed (not towels, stains, or repair-ETA questions).
    - target_room: explicit room number (101-405) mentioned with the problem, else null.
    - already_resolved: true if the message says an issue is already fixed.
    """
    if type(needs_repair) is not bool:
        raise ValueError("needs_repair must be a boolean.")
    if escalate is not None and type(escalate) is not bool:
        raise ValueError("escalate must be a boolean or null.")
    if type(already_resolved) is not bool:
        raise ValueError("already_resolved must be a boolean.")
    if not isinstance(topics, list) or not topics or any(not isinstance(topic, str) for topic in topics):
        raise ValueError("Use one or more of the allowed topics.")
    normalized = [topic.strip().lower().replace(" ", "_").replace("-", "_") for topic in topics]
    resolved_topics = list(dict.fromkeys(_TOPIC_ALIASES.get(topic, topic) for topic in normalized))
    if any(topic not in MESSAGE_TOPICS for topic in resolved_topics):
        raise ValueError("Use one or more of the allowed topics.")
    validated_room = _validate_room(target_room, "target_room")
    final_repair = (not already_resolved) and needs_repair and bool({"room_problem", "safety"} & set(resolved_topics))
    if final_repair and "room_problem" not in resolved_topics:
        resolved_topics.append("room_problem")
    final_escalate = bool({"safety", "refund"} & set(resolved_topics))
    return {
        "topics": resolved_topics,
        "needs_repair": final_repair,
        "escalate": final_escalate,
        "target_room": validated_room,
        "already_resolved": already_resolved,
    }


def report_booking_comment(
    step_free: bool = False,
    preferred_floors: list[int] | None = None,
    avoid_floors: list[int] | None = None,
    preferred_room: int | None = None,
    avoid_rooms: list[int] | None = None,
    near_room: bool = False,
    near_guest_name: str | None = None,
    quiet: bool = False,
    lower_floor: bool = False,
    higher_floor: bool = False,
    minimum_room_type: str | None = None,
    hard_floor_requirement: bool = False,
) -> dict:
    """Extract explicit room requirements and preferences from one booking comment.

    - step_free: true only for genuine mobility/accessibility needs (wheelchair,
      crutches, walker, bad knees, stroller, cannot climb stairs). False if negated.
    - preferred_floors / avoid_floors: floor numbers 1 through 4 (1 = ground floor).
      Use avoid_floors for negations like 'don't put me on the ground floor' or
      caps like 'nothing above the second floor' (avoid_floors=[3, 4]).
    - preferred_room / avoid_rooms: room numbers 101-405. Use avoid_rooms for
      negations like 'room 201 not needed'.
    - near_room: true if guest wants to be close/adjacent to preferred_room.
    - near_guest_name: name of another guest they asked to be near, or null.
    - quiet / lower_floor / higher_floor: soft preferences only.
    - minimum_room_type: single, double, family, or null. Set double/family if
      the comment states they need a bigger bed/room, extra beds, crib, partner,
      or additional guest/kids joining.
    - hard_floor_requirement: true ONLY if the guest insists strictly on
      preferred_floors (e.g. 'must be on floor 3' / 'only floor 2').
    """
    if any(
        type(value) is not bool
        for value in (step_free, near_room, quiet, lower_floor, higher_floor, hard_floor_requirement)
    ):
        raise ValueError("Boolean preferences must be true or false.")
    pref_floors = _validate_floors(preferred_floors, "preferred_floors")
    av_floors = _validate_floors(avoid_floors, "avoid_floors")
    pref_floors = [f for f in pref_floors if f not in av_floors]
    pref_room = _validate_room(preferred_room, "preferred_room")
    av_rooms = _validate_rooms(avoid_rooms, "avoid_rooms")
    if pref_room in av_rooms:
        pref_room = None
    if minimum_room_type not in (None, "single", "double", "family"):
        raise ValueError("Use a valid room type: single, double, family, or null.")
    clean_guest = near_guest_name.strip() if isinstance(near_guest_name, str) and near_guest_name.strip() else None
    return {
        "step_free": step_free,
        "preferred_floors": pref_floors,
        "avoid_floors": av_floors,
        "preferred_room": pref_room,
        "avoid_rooms": av_rooms,
        "near_room": near_room,
        "near_guest_name": clean_guest,
        "quiet": quiet,
        "lower_floor": lower_floor,
        "higher_floor": higher_floor,
        "minimum_room_type": minimum_room_type,
        "hard_floor_requirement": hard_floor_requirement,
    }


def report_hotel_notice(
    summary: str,
    action_types: list[NoticeAction],
    affected_floors: list[int] | None = None,
    affected_rooms: list[int] | None = None,
    deadline: str | None = None,
    duration_minutes: int | None = None,
    release_at: str | None = None,
    requires_clean: bool = False,
    max_cleaners: int | None = None,
    repair_paused: bool = False,
    booking_id: str | None = None,
) -> dict:
    """Summarize a mid-day hotel operational notice into structured suggested actions.

    Valid action_types: prep_rooms, hold_floor, hold_room, hold_assign_floor,
    evacuate_floor, move_guest, clean_floor_hold, cap_cleaners, pause_repairs,
    repair_room, clean_room, reserve_room, other. Use prep_rooms when specific
    rooms must be vacated, cleaned, and held for inspection/maintenance.
    Set requires_clean=true if rooms/floors must be clean by the deadline,
    duration_minutes if held for a stated duration (e.g. 60 for one hour),
    and release_at (HH:MM) if an explicit end time is given.
    """
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary must be a non-empty string.")
    if not isinstance(action_types, list) or not action_types or any(not isinstance(a, str) for a in action_types):
        raise ValueError("action_types must be a non-empty list.")
    normalized_actions = list(dict.fromkeys(a.strip().lower().replace(" ", "_").replace("-", "_") for a in action_types))
    if any(a not in NOTICE_ACTIONS for a in normalized_actions):
        raise ValueError("Invalid action_type.")
    floors = _validate_floors(affected_floors, "affected_floors")
    rooms = _validate_rooms(affected_rooms, "affected_rooms")
    if duration_minutes is not None and (type(duration_minutes) is not int or duration_minutes < 0 or duration_minutes > 1440):
        raise ValueError("duration_minutes must be 0..1440 or null.")
    if type(requires_clean) is not bool:
        raise ValueError("requires_clean must be a boolean.")
    if max_cleaners is not None and (type(max_cleaners) is not int or max_cleaners not in range(0, 3)):
        raise ValueError("max_cleaners must be 0, 1, 2, or null.")
    if type(repair_paused) is not bool:
        raise ValueError("repair_paused must be a boolean.")
    clean_deadline = deadline.strip() if isinstance(deadline, str) and deadline.strip() else None
    clean_release = release_at.strip() if isinstance(release_at, str) and release_at.strip() else None
    clean_booking = booking_id.strip() if isinstance(booking_id, str) and booking_id.strip() else None
    return {
        "summary": summary.strip()[:400],
        "action_types": normalized_actions,
        "affected_floors": floors,
        "affected_rooms": rooms,
        "deadline": clean_deadline,
        "duration_minutes": duration_minutes,
        "release_at": clean_release,
        "requires_clean": requires_clean,
        "max_cleaners": max_cleaners,
        "repair_paused": repair_paused,
        "booking_id": clean_booking,
    }
