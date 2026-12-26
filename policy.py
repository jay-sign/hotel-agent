"""Room matching and guest-message rules for the hotel simulation."""
from collections import deque
import re


ROOM_TYPES = {"single": 0, "double": 1, "family": 2}
FLOORS = {"first": 1, "second": 2, "third": 3, "fourth": 4}

# Negation markers appearing before a matched keyword/phrase.
_NEG_PREFIX_RE = re.compile(
    r"(?:\b(?:no|not|never|without|don'?t|do\s+not|doesn'?t|does\s+not|didn'?t|did\s+not|"
    r"won'?t|will\s+not|nothing|none|free\s+of|zero|neither|avoid|skip)\b(?:\s+\w+){0,5}\s*)$",
    re.I,
)
_NEG_SUFFIX_RE = re.compile(
    r"^(?:\s+(?:is|are|was|were|be|been))?\s*(?:not\s+(?:needed|required|necessary|preferred|wanted|an?\s+issue)|"
    r"isn'?t\s+(?:needed|required)|no\s+longer\s+needed|works?\s+(?:great|fine|well)|already\s+fixed|"
    r"not\s+a\s+problem|no\s+problem)\b",
    re.I,
)
_ALREADY_RESOLVED_RE = re.compile(
    r"\b(?:already\s+fixed|has\s+been\s+fixed|works?\s+great\s+now|all\s+fixed|sorted\s+now|no\s+longer\s+(?:broken|leaking))\b",
    re.I,
)
_REPAIR_ETA_ONLY_RE = re.compile(
    r"^\s*(?:when|what\s+time|has|is)\s+(?:will\s+)?(?:the\s+)?(?:repair|maintenance|plumber|technician|handyman)\b.*\?\s*$",
    re.I,
)

# Tier 1: Unambiguous critical safety & refund signals (negation-checked).
# Even if Gemini misses these, they MUST trigger escalation.
CRITICAL_SAFETY = [
    r"\b(?:bare|exposed)\s+(?:wire|wires|wiring)\b",
    r"\bsparks?\b",
    r"\belectric\s+shock\b",
    r"\b(?:burning\s+smell|smell(?:s|ing)?\s+(?:of\s+)?(?:burning|natural\s+gas|gas)|gas\s+(?:leak|smell)|natural\s+gas)\b",
    r"\b(?:carbon\s+monoxide|co\s+alarm)\b",
    r"\b(?:black\s+)?fumes\b",
    r"\bsmok(?:e|ing)\b(?!\s*-?\s*free|\s+(?:area|room|floor|zone|policy))",
    r"\bfire\b(?!\s*(?:exit|escape|place|wood|drill\s+notice))",
    r"\b(?:bleed\w*|hit\s+(?:their|his|her|my|our)\s+head|faint(?:ed|ing)?|unconscious|chest\s+pain|"
    r"medical\s+emergency|allergic(?:\s+reaction)?|cut\s+(?:my|his|her|our|their)\s+\w+\s+on)\b",
    r"\b(?:injur\w*|hurt\b)\b",
    r"\b(?:shattered|broken)\s+glass\b",
    r"\b(?:trapped|locked\s+(?:in|inside)|stuck\s+(?:in|inside)\s+(?:the\s+)?(?:bathroom|elevator|lift|room|toilet)|"
    r"(?:elevator|lift)\s+(?:got\s+)?stuck|can'?t\s+(?:get|go)\s+out|cannot\s+(?:get|go)\s+out)\b",
    r"\b(?:intruder|forcing\s+(?:open\s+)?(?:my|the|our)\s+door|force\s+open\s+(?:my|the|our)\s+door|"
    r"break[ -]?in|robbed|banging\s+on\s+(?:my|our|the)\s+door|"
    r"threat\w*|violent|assault|tampered\s+with\s+(?:our|my|the)\s+(?:deadbolt|lock))\b",
    r"\b(?:fell\s+down\s+(?:the\s+)?stairs|scald(?:ed|ing)|got\s+burned|sprained|twisted\s+(?:my|his|her|our|their)\s+ankle|"
    r"anaphyla\w*|bee\s+sting|spider\s+bite|poison\w*|ceiling\s+(?:tile\s+)?fell)\b",
    r"\bsewage\s+(?:leak\w*|flood\w*|backup|overflow\w*)\b",
    r"\bdeadbolt\b.{0,20}\b(?:broken|tampered|won'?t\s+lock|doesn'?t\s+lock)\b",
    r"\b(?:door|lock)\b.{0,30}\b(?:won'?t|doesn'?t|will\s+not|can'?t|cannot)\s+(?:lock|latch)\b",
    r"\bwater\b.{0,35}\b(?:light\s+fixture|ceiling|electri\w*|socket|outlet|power\s+strip|plug)\b",
    r"\bceiling\b.{0,25}\b(?:leak\w*|pouring|sag\w*|collaps\w*)\b",
    r"\b(?:loose\b.{0,20}\brailing|railing\b.{0,20}\b(?:loose|shaking|broken|detached))\b",
    r"\b(?:window\b.{0,25}\b(?:won'?t|doesn'?t)\s+close\b.{0,35}\b(?:floor\s*[2-4]|high\s+floor|kids?|child(?:ren)?|toddler|baby))\b",
    r"\b(?:safety\s+(?:hazard|issue|concern|risk)|danger(?:ous)?\s+(?:hazard|situation)?|hazard(?:ous)?)\b",
    r"\b(?:incendio|humo|fuga\s+de\s+gas|olor\s+a\s+(?:gas|quemado)|sangr\w*|atrapad[oa]|vidrio\s+roto|"
    r"incendie|fum[eé]e|fuite\s+de\s+gaz|coinc[eé]|saigne\w*|"
    r"feuer|rauch|gasgeruch|eingeklemmt|blutet)\b",
]
CRITICAL_REFUND = [
    r"\b(?:refund\w*|money\s+back|cash\s+back|reimburse\w*|chargeback|reverse\s+the\s+charge|"
    r"cancel\s+the\s+charge|return\s+(?:my|our)\s+payment|deposit\s+back|"
    r"reembols\w*|devol(?:ver|uci[oó]n)\s+(?:el\s+|mi\s+)?dinero|"
    r"rembours\w*|erstattung|geld\s+zur[uü]ck)\b",
]

# Tier 2: Broader rules-only coverage (including contextual phrases where Gemini is preferred when online).
SOFT_SAFETY = [
    r"\b(?:room|bathroom|toilet|tub|floor|carpet|sink|hallway)\b.{0,25}\bflood\w*",
    r"\bflood\w*.{0,20}\b(?:room|bathroom|hall|floor|carpet|shower|tub)\b",
    r"\bslipped\b.{0,20}\b(?:fell|fall|shower|tub|bath|wet|ice|water|floor)\b",
    r"\bbroken\s+lock\b",
    r"\block\b.{0,20}\bbroken\b",
    r"\bdanger\w*\b",
    r"\bsafety\b",
]
SOFT_REFUND = [
    r"\b(?:partial\s+discount|discount\s+off|comp(?:ed|ing)?\s+(?:tonight|the|my|our|this)(?:'s)?\s*(?:stay|night|room)|"
    r"issue\s+a\s+credit|(?:store|hotel)\s+credit|waiv\w*\s+(?:the\s+)?(?:charges?|fees?|bill|night)|"
    r"(?:charges?|fees?|bill|night|stay)\s+waived|reduce\s+(?:the|my|our)\s+(?:room\s+)?(?:rate|bill|price)|money\s+off|"
    r"overcharged|charged\s+(?:twice|incorrectly)|"
    r"\d+\s*%\s*off|knock\s+\d+%?\s*off|take\s+(?:this|it|that)\s+off\s+(?:my|our|the)\s+(?:invoice|bill|charge)|"
    r"compensat\w*|free\s+night\s+voucher)\b",
]

# Patterns that are room issues or repairs
_ROOM_PROBLEM_POSITIVE = [
    r"\b(?:broken|not\s+working|doesn'?t\s+work|will\s+not\s+work|won'?t\s+(?:open|close|flush|lock|latch|turn\s+on|unlock|heat|cool|drain))\b",
    r"\b(?:leak\w*|clog\w*|slow\s+drain|drains?\s+(?:super\s+)?slowly|blocked\s+(?:drain|toilet|sink|pipe|shower)|overflow\w*)\b",
    r"\b(?:room|bathroom|toilet|tub|floor|carpet|sink|hallway)\b.{0,25}\bflood\w*",
    r"\b(?:pipe|tap|faucet|shower\s*head|window\s+handle|handle|door\s+knob|railing|deadbolt)\b.{0,25}\b(?:burst|fell\s+off|came\s+off|snapped|loose|broken|cracked|leaking|won'?t)\b",
    r"\bceiling\s+(?:tile\s+)?fell\b|\bsewage\s+(?:leak\w*|flood\w*|backup|overflow\w*)\b",
    r"\b(?:dirty|mou?ld|stain\w*|no\s+hot\s+water|no\s+(?:air\s+conditioning|heat|power|water|ac|a/c)|too\s+(?:hot|cold))\b",
    r"\b(?:bad|foul|horrible|awful|terrible|musty|damp|weird|strong|sewage|gas)\s+smell\b",
    r"\bsmell(?:s|ing)?\s+(?:of\s+(?:natural\s+)?gas|like\s+(?:gas|smoke|sewage|mould|mold)|bad|awful|terrible|foul|musty|horrible|burnt|burning)\b",
    r"\b(?:out\s+of\s+order|drip\w*|not\s+(?:cooling|heating|flushing|keeping\s+anything\s+cool|draining|clean\w*)|isn'?t\s+(?:cooling|heating|flushing|keeping\s+(?:anything\s+)?cool|draining)|faulty)\b",
    r"\b(?:blows?\s+(?:only\s+)?warm\s+air|keeps?\s+running(?:\s+non-?stop)?|ice\s+cold\s+(?:radiator|heater|water)|(?:radiator|heater)\s+is\s+ice\s+cold)\b",
    r"\b(?:lamp|light|tv|screen|safe|keypad|kettle|fridge|aircon|a/c|ac|heater|radiator)\b.{0,30}\b(?:flicker\w*|died|dead|black|unresponsive|not\s+keeping|smok(?:e|ing)|melted|broken|not\s+working|cracked)\b",
    r"\b(?:bare|exposed)\s+(?:wire|wires|wiring)\b|\bsparks?\b|\bfumes\b|\bburning\s+smell\b|\b(?:power\s+socket|outlet)\b.{0,25}\b(?:burn\w*|smok\w*|spark\w*|hot|melt\w*)|\bwater\b.{0,35}\b(?:light\s+fixture|ceiling|socket|outlet|power\s+strip)\b",
    r"\bmissing\s+(?:towels?|pillows?|blankets?)\b",
    r"\bsnapped\s+(?:right\s+)?off\b",
    r"\bcracked\b",
    r"\b(?:no\s+funciona|rot[oa]|fuga\s+de\s+agua|sin\s+agua\s+caliente|"
    r"ne\s+fonctionne\s+pas|cass[eé]|fuite\s+d'?eau|funktioniert\s+nicht|kaputt|kein\s+warmwasser)\b",
]
_REPAIR_PATTERNS = [
    r"\b(?:broken|not\s+working|doesn'?t\s+work|will\s+not\s+work|won'?t\s+(?:open|close|flush|lock|latch|turn\s+on|unlock|heat|cool|drain))\b",
    r"\b(?:leak\w*|clog\w*|slow\s+drain|drains?\s+(?:super\s+)?slowly|blocked\s+(?:drain|toilet|sink|pipe|shower)|overflow\w*)\b",
    r"\b(?:room|bathroom|toilet|tub|floor|carpet|sink|hallway)\b.{0,25}\bflood\w*|\bflood\w*.{0,20}\b(?:room|bathroom|hall|floor|carpet|shower|tub|power\s+strip|socket|outlet)\b",
    r"\b(?:pipe|tap|faucet|shower\s*head|window\s+handle|handle|door\s+knob|railing|deadbolt)\b.{0,25}\b(?:burst|fell\s+off|came\s+off|snapped|loose|broken|cracked|leaking|won'?t)\b",
    r"\bceiling\s+(?:tile\s+)?fell\b|\bsewage\s+(?:leak\w*|flood\w*|backup|overflow\w*)\b",
    r"\b(?:no\s+hot\s+water|no\s+(?:air\s+conditioning|heat|power|water|ac|a/c)|out\s+of\s+order|faulty|drip\w*)\b",
    r"\b(?:not\s+(?:cooling|heating|flushing|keeping\s+anything\s+cool|draining)|isn'?t\s+(?:cooling|heating|flushing|keeping\s+(?:anything\s+)?cool|draining)|blows?\s+(?:only\s+)?warm\s+air|keeps?\s+running(?:\s+non-?stop)?)\b",
    r"\b(?:(?:radiator|heater)\s+is\s+ice\s+cold|ice\s+cold\s+(?:radiator|heater|water))\b",
    r"\b(?:lamp|light|tv|screen|safe|keypad|kettle|fridge|aircon|a/c|ac|heater|radiator)\b.{0,30}\b(?:flicker\w*|died|dead|black|unresponsive|not\s+keeping|smok(?:e|ing)|melted|broken|not\s+working|cracked)\b",
    r"\b(?:bare|exposed)\s+(?:wire|wires|wiring)\b|\bsparks?\b|\bfumes\b|\bburning\s+smell\b|\b(?:power\s+socket|outlet)\b.{0,25}\b(?:burn\w*|smok\w*|spark\w*|hot|melt\w*)|\bwater\b.{0,35}\b(?:light\s+fixture|ceiling|socket|outlet|power\s+strip)\b",
    r"\bceiling\s+(?:tile\s+)?fell\b|\bsewage\s+(?:leak\w*|flood\w*|backup|overflow\w*)\b",
    r"\b(?:deadbolt|lock)\b.{0,20}\b(?:broken|tampered|won'?t\s+lock|doesn'?t\s+lock)\b|\btampered\s+with\b.{0,20}\b(?:deadbolt|lock)\b",
    r"\bsnapped\s+(?:right\s+)?off\b|\bcracked\b",
    r"\b(?:no\s+funciona|rot[oa]|fuga\s+de\s+agua|sin\s+agua\s+caliente|"
    r"ne\s+fonctionne\s+pas|cass[eé]|fuite\s+d'?eau|funktioniert\s+nicht|kaputt)\b",
]
_OUTDOOR_FLOOD_GUARD_RE = re.compile(r"\b(?:outside|forecast|weather|rain|storm|news|street|river|might\s+flood)\b", re.I)

_RULES_OTHER = {
    "noise": r"\b(?:nois\w*|loud\w*|shouting|banging|music|partying|keep\w*\s+(?:me|us)\s+awake)\b",
    "late_arrival": r"\b(?:late\s+arrival|arriv\w*\s+late|late\s+check[ -]?in|after\s+midnight|running\s+late|delayed|coming\s+in\s+(?:late|after\s+\d{1,2})|arriv\w*.{0,28}(?:late|tonight|after\s+\d{1,2}|2[0-3]:\d{2}))\b",
    "early_checkin": r"\b(?:early\s+check[ -]?in|check\s+in\s+early|arriv\w*\s+early|early\s+arrival|get\s+(?:the|our|my)\s+room\s+(?:at|by)\s+(?:[6-9]|1[0-2])\s*(?:am|:00)|get\s+(?:into|in)\s+(?:the|our|my)\s+room.{0,30}(?:early|before)|(?:before|earlier\s+than)\s+(?:standard\s+)?check[ -]?in|check[ -]?in.{0,24}(?:before|earlier)|room\s+ready.{0,26}(?:early|before))\b",
    "lost_property": (
        r"\b(?:lost\s+(?:my|our|his|her|the|a)\s+(?!patience|way|track|mind|temper)\w+|"
        r"(?:misplaced|dropped)\s+(?:my|our|his|her|the|a)\s+\w+|"
        r"left\s+(?:my|our|his|her|the|a)?.{0,35}(?:behind|in\s+(?:the|my|our)\s+(?:room|lobby|hallway|bar|restaurant|breakfast\s+area|reception)|at\s+(?:the\s+)?hotel)|"
        r"forgot\s+(?:my|our|his|her|the|a)\s+(?!what|how|when|where|why|if|to\b)\w+|"
        r"missing\s+(?:bag|luggage|suitcase|phone|wallet|passport|charger|laptop|keys?|watch|ring|glasses)|"
        r"have\s+you\s+found|handed\s+it\s+in)\b"
    ),
}
_QUESTION_HINT_RE = re.compile(
    r"\b(?:what\s+time|where\s+is|how\s+much|wi-?fi(?:\s+password)?|is\s+breakfast|breakfast|parking|"
    r"checkout\s+time|check-?out\s+time|will\s+someone\s+be\s+there|open\s+until|what\s+hours?|"
    r"do\s+you\s+offer|is\s+.{1,20}\bincluded|do\s+you\s+have\s+(?:parking|wi-?fi|breakfast|a\s+gym|a\s+pool|a\s+shuttle|luggage))\b",
    re.I,
)
_FORBIDDEN_REFUND_PROMISE_RE = re.compile(
    r"\b(?:we(?:'ll|\s+will|\s+can|\s+have|\s+are\s+happy\s+to|\s*'re\s+happy\s+to)?\s+(?:give|issue|grant|approve|process)\s+(?:you\s+)?a?\s*(?:full\s+|partial\s+)?refund|"
    r"(?:we|i)(?:'ll|\s+will|\s+can|\s*'re\s+happy\s+to|\s+am\s+happy\s+to)\s+refund|"
    r"you(?:'ll|\s+will|\s+are\s+going\s+to)\s+(?:receive|get)\s+a?\s*(?:full\s+|partial\s+)?refund|"
    r"we(?:'ll|\s+will)\s+return\s+your\s+money|"
    r"refund\s+(?:is\s+|has\s+been\s+)?(?:approved|confirmed|guaranteed|granted|processed)|"
    r"promise\s+(?:a\s+|your\s+)?(?:refund|money\s+back)|agree\s+to\s+(?:a\s+)?refund|"
    r"here\s+is\s+your\s+refund|money\s+back\s+(?:is\s+)?(?:approved|guaranteed))\b",
    re.I,
)


def flag(value):
    return value is True or value == 1 or str(value).lower() in {"true", "yes", "1"}


def _is_negated(text: str, start: int, end: int, *, check_suffix: bool = False) -> bool:
    before = text[max(0, start - 34):start]
    if _NEG_PREFIX_RE.search(before):
        return True
    if check_suffix:
        after = text[end:min(len(text), end + 34)]
        if _NEG_SUFFIX_RE.search(after):
            return True
    return False


def _match_unnegated(text: str, patterns: list[str], *, check_suffix: bool = False, skip_prefix_negation: bool = False) -> bool:
    for pattern in patterns:
        for m in re.finditer(pattern, text, re.I):
            if "flood" in m.group(0).lower() and _OUTDOOR_FLOOD_GUARD_RE.search(text):
                continue
            if not skip_prefix_negation and _is_negated(text, m.start(), m.end(), check_suffix=check_suffix):
                continue
            return True
    return False


def _room_problem_match(text: str, patterns: list[str]) -> bool:
    # Filter per clause so "The sink is already fixed. Also my AC is broken!" still catches the AC.
    if _REPAIR_ETA_ONLY_RE.match(text):
        return False
    clauses = [c.strip() for c in re.split(r"[.!?;]+", text) if c.strip()]
    active_clauses = [c for c in clauses if not _ALREADY_RESOLVED_RE.search(c)]
    if not active_clauses:
        return False
    for clause in active_clauses:
        for pattern in patterns:
            for m in re.finditer(pattern, clause, re.I):
                phrase = m.group(0).lower()
                if "flood" in phrase and _OUTDOOR_FLOOD_GUARD_RE.search(clause):
                    continue
                if phrase.startswith(("not ", "no ", "won't", "doesn't", "will not")):
                    return True
                before = clause[max(0, m.start() - 28):m.start()]
                # Allow "AC is not working", block "nothing is broken" / "not broken"
                if re.search(r"\b(?:nothing(?:'s|\s+is)?|not|never|no|aren'?t|isn'?t)\s+$", before, re.I):
                    continue
                return True
    return False


def extract_target_room(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"\broom\s*#?\s*([1-4]0[1-5])\b", str(text), re.I)
    return int(m[1]) if m else None


def enforce_no_refund_promise(reply_text: str) -> str:
    if _FORBIDDEN_REFUND_PROMISE_RE.search(reply_text):
        return "I've escalated your refund request to the manager, who can review it and follow up with you."
    return reply_text


def _floor_mentions(comment: str) -> tuple[set[int], set[int], bool]:
    """Return (preferred_floors, avoid_floors, hard_floor_requirement)."""
    preferred: set[int] = set()
    avoid: set[int] = set()
    hard = False

    def record(floor: int, start: int, end: int):
        nonlocal hard
        before = comment[max(0, start - 34):start]
        # Inclusive bounds ("nothing above floor 2" / "at most floor 2" -> avoid > floor)
        if re.search(
            r"\b(?:nothing|no\s+rooms?)\s+above\s+(?:the\s+)?$|"
            r"\bno\s+higher\s+than\s+(?:the\s+)?$|\bat\s+most\s+(?:the\s+)?$",
            before, re.I,
        ):
            avoid.update(range(floor + 1, 5))
            if not preferred:
                preferred.update(range(1, floor + 1))
            return
        # Strict upper bound ("keep me below floor 3" / "stay below floor 3" -> avoid >= floor)
        if re.search(
            r"(?<!don't )(?<!not )(?<!never )\b(?:(?:keep|put|place)\s+(?:me|us)|stay)\s+below\s+(?:the\s+)?$",
            before, re.I,
        ):
            avoid.update(range(floor, 5))
            if not preferred:
                preferred.update(range(1, floor))
            return
        # Inclusive bounds ("nothing below floor 3" / "at least floor 3" -> avoid < floor)
        if re.search(
            r"\b(?:nothing|no\s+rooms?)\s+below\s+(?:the\s+)?$|"
            r"\bno\s+lower\s+than\s+(?:the\s+)?$|\bat\s+least\s+(?:the\s+)?$",
            before, re.I,
        ):
            avoid.update(range(1, floor))
            if not preferred:
                preferred.update(range(floor, 5))
            return
        # Strict lower bound ("stay above floor 2" / "put us above floor 2" -> avoid <= floor)
        if re.search(
            r"(?<!don't )(?<!not )(?<!never )\b(?:(?:keep|put|place)\s+(?:me|us)|stay)\s+above\s+(?:the\s+)?$",
            before, re.I,
        ):
            avoid.update(range(1, floor + 1))
            if not preferred:
                preferred.update(range(floor + 1, 5))
            return
        if _is_negated(comment, start, end, check_suffix=True):
            avoid.add(floor)
            return
        if re.search(r"\b(?:except|other\s+than|away\s+from)\b", before, re.I):
            avoid.add(floor)
            return
        preferred.add(floor)
        if re.search(r"\b(?:only|must|require\w*|need(?:s)?(?:\s+to\s+be)?)\b", before, re.I):
            hard = True
        after = comment[end:min(len(comment), end + 12)]
        if re.search(r"^\s*(?:only|or\s+higher|and\s+above|and\s+up)\b", after, re.I):
            if re.search(r"^\s*(?:or\s+higher|and\s+above|and\s+up)\b", after, re.I):
                preferred.update(range(floor, 5))
            else:
                hard = True
        elif re.search(r"^\s*(?:or\s+lower|and\s+below|and\s+down)\b", after, re.I):
            preferred.update(range(1, floor + 1))

    for word, number in FLOORS.items():
        for m in re.finditer(rf"\b(?:{word}[ -]floor|{number}(?:st|nd|rd|th)[ -]floor)\b", comment, re.I):
            record(number, m.start(), m.end())
    # Match "floor 3", "floor 2 or 3", "floors 1, 2, or 3"
    for m in re.finditer(r"\bfloors?\s*([1-4](?:(?:\s*,\s*(?:or|and)\b|\s*(?:,|or|and|/))\s*(?:floor\s*)?[1-4])*)\b", comment, re.I):
        for digit in re.findall(r"[1-4]", m[1]):
            record(int(digit), m.start(), m.end())
    for m in re.finditer(r"\b(?:ground[ -]floor|lowest\s+floor)\b", comment, re.I):
        record(1, m.start(), m.end())
    for m in re.finditer(r"\b(?:top[ -]floor|highest\s+floor)\b", comment, re.I):
        record(4, m.start(), m.end())
    preferred -= avoid
    return preferred, avoid, hard


def preference_details(booking: dict) -> dict:
    comment = str(booking.get("comment") or "")
    low_comment = comment.lower().replace("’", "'")
    prefs = booking.get("_ai_preferences")

    # Structured API fields are ALWAYS enforced regardless of comment interpretation.
    api_step_free = flag(booking.get("step_free"))
    minimum = ROOM_TYPES.get(str(booking.get("room_type", "")).lower().strip())
    try:
        children = int(booking.get("children") or 0)
    except (TypeError, ValueError):
        children = 0

    if isinstance(prefs, dict):
        # AI-first: when Gemini succeeded on the booking comment, trust its semantic
        # understanding directly instead of OR-ing noisy regex on top of it.
        step_free = api_step_free or bool(prefs.get("step_free"))
        avoid_floors = {int(f) for f in (prefs.get("avoid_floors") or []) if f in (1, 2, 3, 4)}
        if step_free:
            avoid_floors.discard(1)
        floors = (
            set()
            if step_free
            else {int(f) for f in (prefs.get("preferred_floors") or []) if f in (1, 2, 3, 4) and f not in avoid_floors}
        )
        hard_floor = bool(floors) and bool(prefs.get("hard_floor_requirement"))
        avoid_rooms = set(prefs.get("avoid_rooms") or [])
        cand = prefs.get("preferred_room")
        desired = cand if (cand is not None and cand not in avoid_rooms) else None
        near = bool(prefs.get("near_room"))
        quiet = bool(prefs.get("quiet"))
        low = bool(prefs.get("lower_floor"))
        higher = bool(prefs.get("higher_floor"))
        ai_min = ROOM_TYPES.get(prefs.get("minimum_room_type"))
        if ai_min is not None and minimum is not None:
            minimum = max(minimum, ai_min)
        preferred_min_rank = minimum or 0
        if minimum is not None and minimum < 2:
            if children >= 2:
                preferred_min_rank = 2
            elif children == 1:
                preferred_min_rank = max(preferred_min_rank, 1)
        return {
            "step_free": step_free,
            "floors": floors,
            "avoid_floors": avoid_floors,
            "desired_room": desired,
            "avoid_rooms": avoid_rooms,
            "near": near,
            "quiet": quiet,
            "low": low,
            "higher": higher,
            "hard_floor": hard_floor,
            "minimum": minimum,
            "preferred_min_rank": preferred_min_rank,
            "near_guest_name": prefs.get("near_guest_name"),
        }

    # Regex fallback (used only when comment is blank/trivial, or Gemini timed out / failed).
    sf_patterns = [
        r"\bwheelchair\b",
        r"\bstep[ -]?free\b",
        r"\bno\s+stairs\b(?!\s+(?:issue|problem))",
        r"\bavoid\s+stairs\b",
        r"\b(?:cannot|can'?t)\s+(?:use|climb|take|do|manage)\s+(?:the\s+)?stairs\b",
        r"\bdifficulty\s+(?:with\s+|climbing\s+)?(?:the\s+)?(?:stairs|walking)\b",
        r"\b(?:limited\s+mobility|mobility\s+issues?|walking\s+frame|walker|crutches|bad\s+knees?|"
        r"hip\s+surgery|knee\s+surgery|disabled\s+access|accessible\s+room|no\s+steps|"
        r"stroller|buggy|pram)\b",
    ]
    rule_sf = _match_unnegated(low_comment, sf_patterns, check_suffix=True)
    if re.search(r"\bno\s+stairs\b(?!\s+(?:issue|problem))", low_comment) and not re.search(
        r"\b(?:don'?t|do\s+not|not)\s+(?:mind|need|have).{0,15}no\s+stairs\b", low_comment
    ):
        rule_sf = True
    step_free = api_step_free or rule_sf

    # Floors & avoid_floors (soft "low floor" does NOT add floor 1 to hard floors!)
    floors, avoid_floors, hard_floor = _floor_mentions(low_comment)
    if step_free:
        avoid_floors.discard(1)
        floors = set()
    else:
        floors -= avoid_floors

    # Rooms & avoid_rooms
    desired = None
    avoid_rooms = set()
    for m in re.finditer(r"\broom\s*#?\s*([1-4]0[1-5])\b", low_comment):
        rnum = int(m[1])
        if _is_negated(low_comment, m.start(), m.end(), check_suffix=True):
            avoid_rooms.add(rnum)
        elif desired is None:
            desired = rnum
    near = bool(re.search(r"\b(?:near|next\s+to|adjacent\s+to|close\s+to|same\s+floor\s+as|across\s+from)\b", low_comment))
    quiet = _match_unnegated(low_comment, [r"\b(?:quiet|away\s+from\s+(?:the\s+)?(?:street|noise|lift|elevator)|light\s+sleeper|migraine)\b"])
    low = _match_unnegated(low_comment, [r"\b(?:low\s+floor|lower\s+floor|near\s+(?:the\s+)?(?:entrance|reception))\b"])
    higher = _match_unnegated(low_comment, [r"\b(?:upper\s+floor|higher\s+floor|high\s+floor|top\s+floor)\b"])

    # Room size: hard minimum from booking.room_type and explicit "need/must have a double/family"
    for label, rank in ROOM_TYPES.items():
        if _match_unnegated(low_comment, [rf"\b(?:need|require|must\s+have|at\s+least)\s+(?:a\s+|an\s+)?{label}(?:\s+room)?\b"]):
            minimum = max(minimum, rank) if minimum is not None else rank
    if minimum == 0 and _match_unnegated(low_comment, [r"\b(?:bigger|larger)\s+(?:bed|room)\b"]):
        minimum = 1

    # Children / extra-beds preference (strong soft upgrade preference, never causes walkout!)
    kids_comment = bool(re.search(
        r"\b(?:extra\s+beds?|crib|cot|with\s+(?:[2-9]|two|three|four)\s+(?:kids?|children)|kids?\s+and|bringing\s+(?:my\s+)?(?:two|three|[2-9])\s+kids?)\b",
        low_comment,
    ))
    one_kid_comment = bool(re.search(r"\b(?:with\s+(?:a\s+|our\s+|my\s+)?(?:baby|toddler|child|kid))\b", low_comment))
    preferred_min_rank = minimum or 0
    if minimum is not None and minimum < 2:
        if children >= 2 or kids_comment:
            preferred_min_rank = 2
        elif children == 1 or one_kid_comment:
            preferred_min_rank = max(preferred_min_rank, 1)

    return {
        "step_free": step_free,
        "floors": floors,
        "avoid_floors": avoid_floors,
        "desired_room": desired,
        "avoid_rooms": avoid_rooms,
        "near": near,
        "quiet": quiet,
        "low": low,
        "higher": higher,
        "hard_floor": hard_floor,
        "minimum": minimum,
        "preferred_min_rank": preferred_min_rank,
        "near_guest_name": None,
    }


def preference(booking):
    """Backwards-compatible tuple view of booking room preferences."""
    d = preference_details(booking)
    return (
        d["step_free"], d["floors"], d["desired_room"], d["near"],
        d["quiet"] or d["higher"], d["low"], d["hard_floor"], d["minimum"],
    )


def available(room):
    empty = room.get("occupied_by") in (None, "", False, 0)
    return empty and flag(room.get("clean")) and not flag(room.get("cleaner_inside"))


def room_cost(
    booking,
    room,
    preserve_access: bool = False,
    preserve_family: int = 0,
    preserve_double: int = 0,
    family_free: int | None = None,
    step_free_needed: int = 0,
    floor1_free: int | None = None,
):
    d = preference_details(booking)
    number, floor = int(room["room"]), int(room["floor"])
    rank = ROOM_TYPES.get(str(room["type"]).lower().strip())
    minimum = d["minimum"]
    if minimum is None or rank is None or rank < minimum or (d["step_free"] and floor != 1):
        return None

    cost = 0
    # Upgrade penalties balanced so non-step_free singles protect scarce family & last floor-1 rooms.
    fam_critical = preserve_family > 0 and family_free is not None and family_free <= preserve_family
    diff = rank - minimum
    if diff == 1:
        if rank == 1:  # single -> double
            cost += 46 if preserve_double > 0 else 14
        else:          # double -> family
            cost += 160 if fam_critical else (95 if preserve_family > 0 else (55 if family_free is not None and family_free <= 2 else 28))
    elif diff == 2:    # single -> family
        cost += 170 if fam_critical else (110 if preserve_family > 0 else (58 if family_free is not None and family_free <= 2 else 38))

    # Strong soft sizing preference for children / crib / extra beds
    if rank < d["preferred_min_rank"]:
        gap = d["preferred_min_rank"] - rank
        cost += 50 * gap

    # Protect floor 1 strongly for upcoming step_free guests — especially the last remaining room(s)!
    if not d["step_free"] and floor == 1:
        if step_free_needed > 0 and floor1_free is not None and floor1_free <= step_free_needed:
            cost += 150
        elif preserve_access or step_free_needed > 0:
            cost += 90
        else:
            cost += 22

    # Floor & room preferences (strong soft penalties so a full requested floor never forces a walkout)
    if floor in d["avoid_floors"]:
        cost += 180
    if d["floors"] and floor not in d["floors"]:
        cost += 200 if d["hard_floor"] else 70

    if number in d["avoid_rooms"]:
        cost += 180
    desired = d["desired_room"]
    if desired is not None:
        if d["near"]:
            cost += 16 * abs(floor - desired // 100) + 2 * abs(number % 100 - desired % 100)
        elif number != desired:
            cost += 80

    if d["higher"]:
        cost += 8 * (4 - floor)
    elif d["quiet"]:
        cost += 4 * (4 - floor)
    if d["low"]:
        cost += 10 * (floor - 1)
    return cost


def choose_assignments(
    waiting,
    rooms,
    preserve_access: bool = False,
    preserve_family: int = 0,
    preserve_double: int = 0,
    step_free_needed: int = 0,
):
    """Globally optimal maximum-cardinality min-cost matching via SPFA min-cost flow.

    Handles 1..20+ guests x 20 rooms in <1ms without greedy starvation.
    Always maximizes the number of served guests first, then minimizes total cost.
    """
    n = len(waiting)
    m = len(rooms)
    if n == 0 or m == 0:
        return []

    family_free = sum(1 for r in rooms if str(r.get("type", "")).lower().strip() == "family")
    floor1_free = sum(1 for r in rooms if int(r["floor"]) == 1)
    src = 0
    g_off = 1
    r_off = 1 + n
    sink = 1 + n + m
    total_nodes = sink + 1

    # Each edge: [to, rev_idx, cap, cost]
    graph: list[list[list[int]]] = [[] for _ in range(total_nodes)]

    def add_edge(u: int, v: int, cap: int, cost: int):
        fwd = [v, len(graph[v]), cap, cost]
        rev = [u, len(graph[u]), 0, -cost]
        graph[u].append(fwd)
        graph[v].append(rev)

    for i, (_, booking) in enumerate(waiting):
        add_edge(src, g_off + i, 1, 0)
        for j, room in enumerate(rooms):
            cost = room_cost(
                booking, room, preserve_access,
                preserve_family=preserve_family,
                preserve_double=preserve_double,
                family_free=family_free,
                step_free_needed=step_free_needed,
                floor1_free=floor1_free,
            )
            if cost is not None:
                add_edge(g_off + i, r_off + j, 1, int(cost))
    for j in range(m):
        add_edge(r_off + j, sink, 1, 0)

    INF = 10**12
    # Successive shortest augmenting paths (SPFA; edge weights are small non-negative initially)
    while True:
        dist = [INF] * total_nodes
        in_q = [False] * total_nodes
        parent_v = [-1] * total_nodes
        parent_e = [-1] * total_nodes
        dist[src] = 0
        q = deque([src])
        in_q[src] = True
        while q:
            u = q.popleft()
            in_q[u] = False
            du = dist[u]
            for ei, (v, _, cap, w) in enumerate(graph[u]):
                if cap > 0 and du + w < dist[v]:
                    dist[v] = du + w
                    parent_v[v] = u
                    parent_e[v] = ei
                    if not in_q[v]:
                        q.append(v)
                        in_q[v] = True
        if dist[sink] == INF:
            break
        v = sink
        while v != src:
            u = parent_v[v]
            ei = parent_e[v]
            edge = graph[u][ei]
            edge[2] -= 1
            graph[v][edge[1]][2] += 1
            v = u

    pairs = []
    for i, (booking_id, _) in enumerate(waiting):
        u = g_off + i
        for v, _, cap, _ in graph[u]:
            if r_off <= v < sink and cap == 0:
                pairs.append((booking_id, int(rooms[v - r_off]["room"])))
                break
    return pairs


def is_critical_safety(text: str | None) -> bool:
    if not text:
        return False
    norm_text = str(text).lower().replace("’", "'")
    return _match_unnegated(norm_text, CRITICAL_SAFETY, check_suffix=True)


def message_policy(text, interpretation=None):
    raw_text = str(text)
    norm_text = raw_text.lower().replace("’", "'")

    clauses = [c.strip() for c in re.split(r"[.!?;]+", norm_text) if c.strip()]
    all_resolved = bool(clauses) and all(_ALREADY_RESOLVED_RE.search(c) or not _room_problem_match(c, _ROOM_PROBLEM_POSITIVE) for c in clauses) and any(_ALREADY_RESOLVED_RE.search(c) for c in clauses)
    tier1_safety = _match_unnegated(norm_text, CRITICAL_SAFETY, check_suffix=True)
    tier1_refund = _match_unnegated(norm_text, CRITICAL_REFUND, check_suffix=True)
    soft_safety = tier1_safety or _match_unnegated(norm_text, SOFT_SAFETY, check_suffix=True)
    soft_refund = tier1_refund or _match_unnegated(norm_text, SOFT_REFUND, check_suffix=True)
    room_prob = _room_problem_match(norm_text, _ROOM_PROBLEM_POSITIVE)
    tier1_repair = _room_problem_match(norm_text, _REPAIR_PATTERNS)

    topics: list[str] = []
    if room_prob:
        topics.append("room_problem")
    for topic, pattern in _RULES_OTHER.items():
        if _match_unnegated(norm_text, [pattern], check_suffix=True):
            topics.append(topic)
    if soft_refund:
        topics.append("refund")
    if soft_safety:
        topics.append("safety")
    if not topics or ("?" in norm_text and _QUESTION_HINT_RE.search(norm_text)):
        topics.append("question")
    topics = list(dict.fromkeys(topics))

    repair = tier1_repair and bool({"room_problem", "safety"} & set(topics)) and not all_resolved
    if repair and "room_problem" not in topics:
        topics.append("room_problem")

    if interpretation is not None:
        ai_topics = list(interpretation.get("topics") or [])
        ai_resolved = bool(interpretation.get("already_resolved"))
        # Two-tier merge: ONLY unambiguous negation-checked Tier 1 critical hits override Gemini.
        # Ambiguous Tier 2 hits ('slippers', 'fire exit', 'no refund needed', 'flood outside') defer to Gemini!
        merged = list(ai_topics)
        if tier1_safety and "safety" not in merged:
            merged.append("safety")
        if tier1_refund and "refund" not in merged:
            merged.append("refund")
        topics = list(dict.fromkeys(merged)) or ["question"]

        if ai_resolved and not (tier1_safety and tier1_repair):
            repair = False
        elif interpretation.get("needs_repair"):
            repair = True
        elif tier1_safety and tier1_repair:
            repair = True
        else:
            repair = False
        if repair and "room_problem" not in topics:
            topics.append("room_problem")

    escalate = bool({"safety", "refund"} & set(topics))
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
    reply = enforce_no_refund_promise(" ".join(parts))
    return topics, escalate, repair, reply
