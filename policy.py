"""Room matching and guest-message rules for the hotel simulation."""
import re
from functools import lru_cache


ROOM_TYPES = {"single": 0, "double": 1, "family": 2}
FLOORS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
RULES = {
    "room_problem": r"\b(broken|not working|doesn.t work|won.t (?:open|close|flush|lock|turn on)|leak\w*|flood\w*|clog\w*|block\w*|dirty|mou?ld|smell\w*|stain\w*|no hot water|no (?:air conditioning|heat|power|water)|too (?:hot|cold)|out of order|drip\w*|not (?:cooling|heating|flush\w*|clean\w*)|aircon|a/c|faulty|missing (?:towels?|pillows?))\b",
    "noise": r"\b(nois\w*|loud\w*|shouting|banging|music|partying|so loud|keep\w* (?:me|us) awake)\b",
    "late_arrival": r"\b(late arrival|arriv\w* late|late check[ -]?in|after midnight|running late|delayed|arriv\w*.{0,28}(?:late|tonight|after\s+\d{1,2}))\b",
    "early_checkin": r"\b(early check[ -]?in|check in early|arriv\w* early|early arrival|check[ -]?in.{0,24}(?:before|earlier)|room ready.{0,26}(?:early|before))\b",
    "refund": r"\b(refund\w*|money back|reimburse\w*|compensat\w*|chargeback|reverse the charge|return my payment)\b",
    "lost_property": r"\b(lost|left.{0,35}(?:behind|in (?:the |my |our )?room|at (?:the )?hotel)|forgot|missing (?:bag|phone|wallet|passport|charger)|have you found)\b",
    "safety": r"\b(safety|danger\w*|hazard\w*|hurt|injur\w*|smoke|fire|sparks?|electric shock|exposed (?:wire\w*|wiring)|gas (?:leak|smell)|smell gas|slip\w*|trapped|locked (?:inside|in)|can.t (?:get|go) out|cannot (?:get|go) out|glass.{0,20}(?:broken|sharp)|broken glass|ceiling.{0,25}(?:leak\w*|water|sag\w*)|water.{0,35}(?:ceiling|electri\w*|socket|outlet)|flood\w*|threat\w*|violent|bleed\w*|door.{0,30}(?:won.t lock|doesn.t lock|will not lock)|lock.{0,25}broken)\b",
}
REPAIR = re.compile(r"\b(broken|not working|doesn.t work|won.t (?:open|close|flush|lock|turn on)|leak\w*|flood\w*|clog\w*|blocked (?:drain|toilet)|no (?:hot water|heat|power|water)|not (?:cooling|heating|flushing)|faulty|drip\w*|out of order|sparks?|exposed wires?|repair|cracked)\b", re.I)


def flag(value):
    return value is True or value == 1 or str(value).lower() in {"true", "yes", "1"}


def preference(booking):
    comment = str(booking.get("comment") or "").lower()
    step_free = flag(booking.get("step_free")) or bool(re.search(
        r"\b(wheelchair|step[ -]?free|no stairs|avoid stairs|cannot (?:use|climb) stairs|can.t (?:use|climb) stairs|difficulty.{0,20}(?:stairs|walking)|limited mobility|mobility issues|walking frame|no steps|can.t manage stairs)\b", comment
    ))
    floors = set()
    for word, number in FLOORS.items():
        if re.search(rf"\b(?:{word}[ -]floor|floor\s*{number}|{number}(?:st|nd|rd|th)[ -]floor)\b", comment):
            floors.add(number)
    if re.search(r"\b(ground[ -]floor|lowest floor|low floor)\b", comment):
        floors.add(1)
    if re.search(r"\b(top[ -]floor|highest floor)\b", comment):
        floors.add(4)
    desired_room = re.search(r"\broom\s*#?\s*([1-4]0[1-5])\b", comment)
    near = bool(re.search(r"\b(near|next to|adjacent to|close to|same floor as)\b", comment))
    quiet = bool(re.search(r"\b(quiet|away from (?:the )?(?:street|noise)|upper floor|higher floor|high floor)\b", comment))
    low = bool(re.search(r"\b(low floor|lower floor|near (?:the )?(?:entrance|reception))\b", comment))
    required_floor = bool(re.search(r"\b(only|must|need|require\w*|cannot|can.t)\b", comment))
    minimum = ROOM_TYPES.get(str(booking.get("room_type", "")).lower().strip())
    for label, rank in ROOM_TYPES.items():
        if re.search(rf"\b(?:need|require|must have|at least) (?:a |an )?{label}\b", comment):
            minimum = max(minimum, rank) if minimum is not None else rank
    preferences = booking.get("_ai_preferences") or {}
    step_free = step_free or preferences.get("step_free", False)
    desired = int(desired_room[1]) if desired_room else preferences.get("preferred_room")
    if not desired_room:
        near = preferences.get("near_room", False)
    if not floors and not step_free:
        floors = set(preferences.get("preferred_floors", []))
        # Inferred floor preferences are soft. Keep explicit rule matches hard.
        required_floor = False
    ai_minimum = ROOM_TYPES.get(preferences.get("minimum_room_type"))
    if ai_minimum is not None and minimum is not None:
        minimum = max(minimum, ai_minimum)
    return step_free, floors, desired, near, quiet or preferences.get("quiet", False), low or preferences.get("lower_floor", False), required_floor, minimum


def available(room):
    empty = room.get("occupied_by") in (None, "", False, 0)
    return empty and flag(room.get("clean")) and not flag(room.get("cleaner_inside"))


def room_cost(booking, room, preserve_access):
    step_free, floors, desired, near, quiet, low, required_floor, minimum = preference(booking)
    number, floor = int(room["room"]), int(room["floor"])
    rank = ROOM_TYPES.get(str(room["type"]).lower().strip())
    if minimum is None or rank is None or rank < minimum or (step_free and floor != 1):
        return None
    if not step_free and required_floor and len(floors) == 1 and floor not in floors:
        return None
    cost = 12 * (rank - minimum)
    if not step_free and floor == 1:
        cost += 30 if preserve_access else 16
    if floors and floor not in floors:
        cost += 60
    if desired is not None:
        if near:
            cost += 14 * abs(floor - desired // 100) + abs(number % 100 - desired % 100)
        elif number != desired:
            cost += 65
    if quiet:
        cost += 4 * (4 - floor)
    if low:
        cost += 4 * (floor - 1)
    return cost


def choose_assignments(waiting, rooms, preserve_access):
    """Match a short batch. Prioritize serving guests, then minimize room cost."""
    candidates = []
    for booking_id, booking in waiting:
        options = []
        for index, room in enumerate(rooms):
            cost = room_cost(booking, room, preserve_access)
            if cost is not None:
                options.append((cost, index))
        candidates.append((booking_id, sorted(options)))
    candidates.sort(key=lambda item: len(item[1]))

    # Limit the exponential search to small batches. In larger bursts, place
    # the most constrained guests first, using the cheapest acceptable room.
    if len(candidates) > 6 or sum(len(o) for _, o in candidates) > 58:
        used = set()
        pairs = []
        for booking_id, options in candidates:
            room_index = next((i for _, i in options if i not in used), None)
            if room_index is not None:
                used.add(room_index)
                pairs.append((booking_id, int(rooms[room_index]["room"])))
        return pairs

    @lru_cache(None)
    def solve(position, taken):
        if position == len(candidates):
            return 0, 0, ()
        _, options = candidates[position]
        count, score, pairs = solve(position + 1, taken)
        best = (count, score, ((position, -1),) + pairs)
        for cost, index in options:
            if taken & (1 << index):
                continue
            count, score, pairs = solve(position + 1, taken | (1 << index))
            candidate = (count + 1, score - cost, ((position, index),) + pairs)
            if candidate[:2] >= best[:2]:
                best = candidate
        return best

    return [(candidates[pos][0], int(rooms[idx]["room"])) for pos, idx in solve(0, 0)[2] if idx >= 0]


def message_policy(text, interpretation=None):
    text = str(text).lower().replace("’", "'")
    topics = [topic for topic, pattern in RULES.items() if re.search(pattern, text)]
    if not topics or "?" in text and re.search(r"\b(what time|where|how much|wifi password|wi-fi password|do you offer|is breakfast)\b", text):
        topics.append("question")
    repair = bool(REPAIR.search(text)) and bool({"room_problem", "safety"} & set(topics))
    if interpretation is not None:
        model_topics = interpretation["topics"]
        # Preserve critical detections even if the model omits them.
        critical = [topic for topic in topics if topic in {"safety", "refund"}]
        topics = list(dict.fromkeys([*model_topics, *critical]))
        if repair or interpretation["needs_repair"]:
            repair = True
            if not ({"room_problem", "safety"} & set(topics)):
                topics.append("room_problem")
    parts = []
    if "safety" in topics:
        parts.append("I'm sorry about this. I've flagged it for urgent staff attention. Please keep away from the hazard if you can and contact reception immediately if you need help.")
    if "refund" in topics:
        parts.append("I've escalated your refund request to the manager, who can review it.")
    if "room_problem" in topics:
        parts.append("Thanks for reporting the room issue. We'll review it and coordinate with the appropriate team.")
    if "noise" in topics:
        parts.append("I'm sorry about the noise. We'll check what's happening.")
    if "late_arrival" in topics:
        parts.append("Thanks for letting us know about your arrival. Please share your expected arrival time if you haven't already.")
    if "early_checkin" in topics:
        parts.append("Early check-in depends on a suitable clean room being ready. Reception can confirm availability.")
    if "lost_property" in topics:
        parts.append("We'll check for the item. Please share a description and where you last saw it if you haven't already.")
    if "question" in topics:
        parts.append("Thanks for your message. Reception can confirm the details for you.")
    return topics, bool({"safety", "refund"} & set(topics)), repair, " ".join(parts)
