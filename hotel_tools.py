"""Hotel-specific Agent Lib tools. Every tool returns validated suggestions."""

from typing import Literal, get_args

MessageTopic = Literal[
    "room_problem", "noise", "late_arrival", "early_checkin",
    "refund", "lost_property", "safety", "question",
]
MESSAGE_TOPICS = set(get_args(MessageTopic))


def report_guest_message(topics: list[MessageTopic], needs_repair: bool) -> dict:
    """Classify a simulated guest message. Include every applicable topic.

    Valid topics: room_problem, noise, late_arrival, early_checkin, refund,
    lost_property, safety, question. Set needs_repair only for a broken room
    fixture or equipment that calls for a repair. Classify repairs as
    room_problem. For example, a broken shower and a refund request use
    topics ["room_problem", "refund"] with needs_repair set to true.
    """
    if type(needs_repair) is not bool:
        raise ValueError("needs_repair must be a boolean.")
    if not isinstance(topics, list) or not topics or any(not isinstance(topic, str) for topic in topics):
        raise ValueError("Use one or more of the allowed topics.")
    aliases = {"repair": "room_problem", "maintenance": "room_problem", "room_issue": "room_problem"}
    normalized = [topic.strip().lower().replace(" ", "_").replace("-", "_") for topic in topics]
    topics = [aliases.get(topic, topic) for topic in normalized]
    if any(topic not in MESSAGE_TOPICS for topic in topics):
        raise ValueError("Use one or more of the allowed topics.")
    return {
        "topics": list(dict.fromkeys(topics)),
        "needs_repair": needs_repair and bool({"room_problem", "safety"} & set(topics)),
    }


def report_booking_comment(
    step_free: bool = False,
    preferred_floors: list[int] | None = None,
    preferred_room: int | None = None,
    near_room: bool = False,
    quiet: bool = False,
    lower_floor: bool = False,
    minimum_room_type: str | None = None,
) -> dict:
    """Extract explicit room requirements and preferences from one comment.

    Use step_free for explicit mobility/accessibility needs. Floors are 1–4.
    For proximity to a specified room, use preferred_room and near_room.
    minimum_room_type is single, double, family, or null. Avoid guessing
    room amenities or location when no floor or room number is given.
    """
    floors = [] if preferred_floors is None else preferred_floors
    if not isinstance(floors, list) or any(type(x) is not int or x not in range(1, 5) for x in floors):
        raise ValueError("Use floor numbers 1 through 4.")
    if preferred_room is not None and (
        type(preferred_room) is not int or preferred_room // 100 not in range(1, 5)
        or preferred_room % 100 not in range(1, 6)
    ):
        raise ValueError("Use a valid hotel room number.")
    if minimum_room_type not in (None, "single", "double", "family"):
        raise ValueError("Use a valid room type.")
    if any(type(value) is not bool for value in (step_free, near_room, quiet, lower_floor)):
        raise ValueError("Boolean preferences must be true or false.")
    return {
        "step_free": step_free, "preferred_floors": list(dict.fromkeys(floors)),
        "preferred_room": preferred_room, "near_room": near_room,
        "quiet": quiet, "lower_floor": lower_floor, "minimum_room_type": minimum_room_type,
    }
