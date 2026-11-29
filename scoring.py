"""Evidence-based confidence.

The language model does NOT rate its own confidence (a small model stays confident
even when it is wrong). Instead it names the evidence it used, this module checks
that evidence against the data (and looks for some evidence itself), and a simple
formula turns it into a score. Full explanation: docs/confidence.md

    learned knowledge backs it       +40 confirmed, +20 draft / habit / fading, 0 flagged
    a past order backs the part      +30
    nothing needed is missing        +20
    each missing spec                -15
    each other reading from the model  -15
    knowledge points to another line -15
    nothing in the message points to the machine  -15

The score is shown between 10% and 100%. Without confirmed knowledge it can never
reach 80, so a reading the account manager has not confirmed is never marked "Proceed".
"""
import re
from datetime import date

W_RULE = {"active": 40, "draft": 20, "fading": 20, "flagged": 0}  # draft = not yet confirmed by the account manager
W_HABIT = 20   # a general habit of a contact backs a reading less than a specific fact
W_HISTORY = 30
W_COMPLETE = 20
W_GAP = -15
FADE_DAYS = 365  # a rule not confirmed for this long starts to fade
MIN_SCORE = 10   # never show 0%: a reading with weak evidence still shows "Questionable"

# (lowest score, label, streamlit colour)
BANDS = [(80, "Proceed", "green"), (50, "Check with customer", "orange"), (0, "Questionable", "red")]
LEGEND = "10–50 questionable · 50–80 check with the customer · 80–100 proceed"


def rule_state(rule: dict, today=None) -> str:
    """active, draft, fading, flagged or inactive."""
    status = rule.get("status")
    if status == "flagged":
        return "flagged"
    if status == "draft":
        return "draft"
    if status not in ("approved", "active"):
        return "inactive"
    today = today or date.today()
    last = rule.get("last_confirmed") or rule.get("created") or today.isoformat()
    try:
        age = (today - date.fromisoformat(last)).days
    except ValueError:
        age = 0
    return "fading" if age > FADE_DAYS else "active"


def band(value: int):
    for low, label, colour in BANDS:
        if value >= low:
            return label, colour
    return BANDS[-1][1], BANDS[-1][2]


def cited_ids(evidence: list) -> list:
    ids = re.findall(r"\b([hLr]\d+)\b", " ".join(str(e) for e in evidence))
    return list(dict.fromkeys(ids))


# A quoted phrase in a knowledge item ('the bakery line', 'urgent') is the customer's own wording.
# Not preceded or followed by a letter, so apostrophes in "Teemu's" or "it's" are not quotes.
_QUOTED = re.compile(r"(?<![A-Za-z])['‘\"“]([^'’\"”]{2,40})['’\"”](?![A-Za-z])")


def triggers(rule: dict) -> list:
    """The customer wording a knowledge item is about, e.g. ['the bakery line']."""
    return [q.strip().lower() for q in _QUOTED.findall(rule.get("text", "")) if q.strip()]


def matching_rules(rule_list: list, message: str) -> list:
    """Knowledge items whose quoted wording appears in the message."""
    msg = (message or "").lower()
    return [r for r in rule_list if msg and any(t in msg for t in triggers(r))]


def _reading_line(interp: dict, customer: dict):
    part = interp.get("current_part") or interp.get("part")
    return next((str(i["line"]) for i in customer["installed_base"] if i["drive"] == part), None)


def machine_link(interp: dict, customer: dict, message: str, knowledge: list):
    """Does anything connect the message to the machine this reading is about?
    Returns (True, how) or (False, 'Line 1 (mixer)'). Unknown message -> (True, '')."""
    msg = (message or "").lower()
    part = interp.get("current_part") or interp.get("part")
    item = next((i for i in customer["installed_base"] if i["drive"] == part), None)
    if not msg or item is None:
        return True, ""
    line, equip = str(item["line"]), item["equipment"].lower()
    if equip in msg or f"line {line}" in msg:
        return True, "the message names the machine"
    for h in customer["history"]:  # a PO or order number from the message that belongs to this machine
        if part in h["text"] and any(tok in h["text"] for tok in re.findall(r"\b\d{3,}\b", msg)):
            return True, f"the message refers to {h['id']}"
    for r in matching_rules(knowledge, message):  # learned knowledge links the wording to this line
        if line in re.findall(r"\bLine (\d+)", r.get("text", "")):
            return True, f"{r['rule_id']} links the wording to Line {line}"
    return False, f"Line {line} ({equip})"


def score(interp: dict, alternatives: list, missing: list, customer: dict, all_rules: list,
          message: str = "") -> dict:
    """Returns {value, band, colour, reasons: [(points, text)], rules_used, ignored}.

    Knowledge items count when the model cites them OR when their quoted wording is in the
    message (the model sometimes uses an item but forgets to cite it). An item with quoted
    wording that is not in the message does not count, and an item that names a different
    production line than the reading counts against it.
    """
    ids = cited_ids(interp.get("evidence", []))
    own = [r for r in all_rules if r.get("scope", {}).get("customer_id") in (customer.get("customer_id"), None)
           and rule_state(r) != "inactive"]
    matched = [r["rule_id"] for r in matching_rules(own, message)]
    ids += [i for i in matched if i not in ids]
    rules_by_id = {r["rule_id"]: r for r in all_rules}
    history = {h["id"]: h for h in customer["history"]}
    base_ids = {i["id"] for i in customer["installed_base"]}

    reasons, ignored, rules_used = [], [], []
    total = 0

    # 1. learned knowledge (the best item counts)
    best = None
    reading_line = _reading_line(interp, customer)
    for i in ids:
        if not i.startswith("r"):
            continue
        rule = rules_by_id.get(i)
        if rule is None:
            ignored.append(i)
            continue
        state = rule_state(rule)
        if state == "inactive":
            continue
        trig = triggers(rule)
        if message and trig and i not in matched:
            continue  # cited, but the customer did not use that wording: not relevant here
        lines = re.findall(r"\bLine (\d+)", rule.get("text", ""))
        if lines and reading_line and reading_line not in lines:
            total += W_GAP
            reasons.append((W_GAP, f"{i} points to Line {' or '.join(lines)}, but this reading is Line {reading_line}"))
            continue
        rules_used.append(i)
        pts = W_RULE.get(state, 0)
        if rule.get("type") == "habit":
            pts = min(pts, W_HABIT)
        if best is None or pts > best[0]:
            best = (pts, i, state)
    if best:
        total += best[0]
        note = {"active": "", "draft": " (draft: not yet confirmed by the account manager)",
                "fading": " (fading: not confirmed for over a year)",
                "flagged": " (flagged: check with the customer)"}[best[2]]
        how = " (its wording is in the message)" if best[1] in matched else ""
        reasons.append((best[0], f"{best[1]} supports this reading{how}{note}"))
    else:
        reasons.append((0, "No learned knowledge supports this reading"))

    # 2. past orders that mention the part
    parts = {p for p in (interp.get("part"), interp.get("current_part")) if p}
    matches = []
    for i in ids:
        if i.startswith("h"):
            h = history.get(i)
            if h is None:
                ignored.append(i)
            elif any(p in h["text"] for p in parts):
                matches.append(i)
        elif i.startswith("L") and i not in base_ids:
            ignored.append(i)
    # The code also finds a past order for this drive on this machine itself, so a model that
    # forgot to cite it does not lose the points.
    machine = next((m for m in customer["installed_base"] if m["drive"] == interp.get("current_part")), None)
    if not matches and machine:
        words = (machine["equipment"].lower(), f"line {machine['line']}")
        matches = [h["id"] for h in customer["history"]
                   if any(p in h["text"] for p in parts) and any(w in h["text"].lower() for w in words)][-1:]
    if matches:
        total += W_HISTORY
        reasons.append((W_HISTORY, f"Customer history mentions this drive ({', '.join(matches)})"))
    else:
        reasons.append((0, "No past order backs this drive"))

    # 3. is the machine itself backed by the message?
    linked, how = machine_link(interp, customer, message, own)
    if not linked:
        total += W_GAP
        reasons.append((W_GAP, f"Nothing in the message points to {how}"))

    # 4. missing information and other possible readings
    missing = [m for m in missing if str(m).strip()][:2]
    if not missing:
        total += W_COMPLETE
        reasons.append((W_COMPLETE, "Nothing needed to pick the part is missing"))
    for m in missing:
        total += W_GAP
        reasons.append((W_GAP, f"Missing: {m}"))
    # Machines the code added because the message names none are the same doubt as the
    # "nothing points to" line above, so they are shown but not counted again.
    # An accepted substitute for the chosen part (PD-FC-045 for PD-FC-040) is the same reading.
    for alt in [a for a in alternatives if not a.get("added_by_code") and not a.get("substitute_of")][:2]:
        total += W_GAP
        reasons.append((W_GAP, f"Other possible reading: {alt.get('part', '')}"))

    value = max(MIN_SCORE, min(100, total))
    label, colour = band(value)
    return {
        "value": value,
        "raw": total,  # before the 10% floor and the 100% cap
        "band": label,
        "colour": colour,
        "reasons": reasons,
        "rules_used": rules_used,
        "ignored": list(dict.fromkeys(ignored)),
    }
