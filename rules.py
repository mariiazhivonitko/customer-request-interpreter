"""Learned rules and the interaction log (both plain JSON files)."""
import json
from datetime import date, datetime
from pathlib import Path

import llm

DATA = Path(__file__).parent / "data"
RULES_FILE = DATA / "rules.json"
LOG_FILE = DATA / "log.json"
SEED_FILE = DATA / "knowledge_seed.json"  # Anna's starting knowledge, restored on reset
OWNERS_FILE = DATA / "account_owners.json"  # account manager changes (e.g. Anna does not come back)

RULE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rule_text", "scope_line"],
    "properties": {
        "rule_text": {"type": "string"},
        "scope_line": {"type": "string"},
    },
}

RULE_PROMPT = """A specialist corrected an AI assistant's reading of a customer message.
Turn the correction into ONE short, reusable rule for future requests from this customer.

Write the rule as an instruction starting with "When" or "For". Be specific about the
customer, contact person or production line it applies to. Do not generalise beyond what
the correction says. scope_line: the line number as a string (for example "1") if the rule
only applies to one production line, otherwise "all".

Customer: {customer}
Customer message: "{message}"
AI's reading: {summary} (part: {part}, options: {options})
Specialist's correction: {correction}

Return JSON only."""


def _read(path: Path, default):
    if not path.exists():
        return default
    text = path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else default


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---- rules -----------------------------------------------------------------

def load_rules() -> list[dict]:
    return _read(RULES_FILE, [])


def rules_for_customer(customer_id: str) -> list[dict]:
    return [
        r
        for r in load_rules()
        if r.get("status") in ("approved", "draft")  # drafts are used, but marked as not confirmed
        and r["scope"].get("customer_id") in (customer_id, None)
    ]


def propose_rule(customer_name: str, message: str, interpretation: dict, correction: str) -> dict:
    """Ask the model for a rule candidate. Falls back to the raw correction text."""
    prompt = RULE_PROMPT.format(
        customer=customer_name,
        message=message,
        summary=interpretation.get("summary", ""),
        part=interpretation.get("part", ""),
        options=", ".join(interpretation.get("options", [])) or "none",
        correction=correction,
    )
    try:
        out = llm.chat_json(prompt, schema=RULE_SCHEMA, name="rule")
        text = str(out.get("rule_text", "")).strip()
        line = str(out.get("scope_line", "all")).strip() or "all"
        if text:
            return {"text": text, "line": line}
    except Exception:  # noqa: BLE001
        pass
    return {"text": f"For {customer_name}: {correction}", "line": "all"}


def _id_number(rule_id) -> int:
    try:
        return int(str(rule_id).lstrip("r"))
    except ValueError:
        return 0


def next_rule_id(rules=None) -> str:
    """Knowledge ids are never reused. Removed items keep their record, and numbers
    used by Anna's starting knowledge or mentioned in the log stay taken, so r005
    always means the same item. Only 'Reset knowledge and log' starts numbering again
    (after Anna's starting knowledge, so the first new item is r005)."""
    rules = load_rules() if rules is None else rules
    used = [r.get("rule_id", "") for r in rules]
    used += [r.get("rule_id", "") for r in _read(SEED_FILE, [])]
    used += [e.get("rule_id", "") for e in load_log()]
    highest = max([_id_number(i) for i in used if i] + [0])
    return f"r{highest + 1:03d}"


def add_rule(customer_id: str, text: str, line: str, learned_from: str, taught_by: str = "Specialist",
             status: str = "approved") -> dict:
    """status 'approved' = confirmed by the account manager; 'draft' = added by a covering
    colleague and waiting for the account manager's review."""
    rules = load_rules()
    today = date.today().isoformat()
    rule = {
        "rule_id": next_rule_id(rules),
        "scope": {"customer_id": customer_id, "line": line},
        "text": text.strip(),
        "taught_by": taught_by,
        "learned_from": learned_from,
        "created": today,
        "status": status,
        "times_confirmed": 0,
        "last_confirmed": today,
        "version": 1,
    }
    rules.append(rule)
    _write(RULES_FILE, rules)
    return rule


def record_confirmation(rule_ids: list) -> None:
    """A specialist confirmed a reading that used these rules: add evidence."""
    if not rule_ids:
        return
    rules = load_rules()
    for r in rules:
        if r["rule_id"] in rule_ids:
            r["times_confirmed"] = int(r.get("times_confirmed", 0)) + 1
            r["last_confirmed"] = date.today().isoformat()
    _write(RULES_FILE, rules)


def set_status(rule_id: str, status: str) -> None:
    """approved (active) or flagged. Marking a flagged rule reviewed also refreshes it."""
    rules = load_rules()
    for r in rules:
        if r["rule_id"] == rule_id:
            r["status"] = status
            if status == "approved":
                r["last_confirmed"] = date.today().isoformat()
    _write(RULES_FILE, rules)


def delete_rule(rule_id: str) -> None:
    """Remove = mark as removed (not used any more, but kept so it can be restored
    and its id is never given to another item)."""
    rules = load_rules()
    for r in rules:
        if r["rule_id"] == rule_id:
            r["status"] = "removed"
            r["removed_on"] = date.today().isoformat()
    _write(RULES_FILE, rules)


def confirm_draft(rule_id: str, confirmed_by: str, new_text: str = "") -> None:
    """The account manager agrees with a draft (optionally after editing it)."""
    rules = load_rules()
    for r in rules:
        if r["rule_id"] == rule_id:
            if new_text.strip() and new_text.strip() != r["text"]:
                r["text"] = new_text.strip()
                r["version"] = int(r.get("version", 1)) + 1
            r["status"] = "approved"
            r["confirmed_by"] = confirmed_by
            r["last_confirmed"] = date.today().isoformat()
    _write(RULES_FILE, rules)


def restore_rule(rule_id: str) -> None:
    rules = load_rules()
    for r in rules:
        if r["rule_id"] == rule_id:
            r["status"] = "approved"
            r.pop("removed_on", None)
    _write(RULES_FILE, rules)


# ---- handover before a holiday ----------------------------------------------

EXTRACT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "scope_line"],
                "properties": {"text": {"type": "string"}, "scope_line": {"type": "string"}},
            },
        }
    },
}

EXTRACT_PROMPT = """An account manager is handing over her customer to a colleague before her holiday.
Split her handover text into separate, short knowledge items that will help interpret future
requests from this customer.

Rules:
- One fact or instruction per item, written as an instruction starting with "When" or "For".
- Name the contact person or production line it applies to.
- Use ONLY what the text says. Do not invent facts and do not repeat existing knowledge.
- scope_line: the line number as a string (for example "4") if the item is about one production
  line only, otherwise "all".

Customer: {customer}
Production lines: {lines}
Existing knowledge (do not repeat):
{existing}

Handover text:
{text}

Return JSON only."""

QUESTIONS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["questions"],
    "properties": {"questions": {"type": "array", "items": {"type": "string"}}},
}

QUESTIONS_PROMPT = """You help a colleague who will cover an account manager's customer during her holiday.
Read the customer data and the knowledge already captured. Ask the account manager the {n} most
useful questions whose answers are NOT in the data yet: nicknames or unclear wording the contacts
use, habits, exceptions, requirements that must never be broken, and open issues.
Each question is one short sentence that refers to a concrete contact, line or order.

Customer data:
{customer_text}

Knowledge already captured:
{existing}

Return JSON only."""

FALLBACK_QUESTIONS = [
    "Do any contacts use their own names or nicknames for production lines or machines?",
    "Is there anything this customer must never be offered, even if it is cheaper?",
    "Are there open orders, complaints or promises the covering colleague should know about?",
]


def _knowledge_list(customer_id: str) -> str:
    items = [r for r in rules_for_customer(customer_id)]
    return "\n".join(f"- {r['text']}" for r in items) or "- none"


def extract_knowledge(customer: dict, text: str) -> list[dict]:
    """Turn free-form handover text into proposed knowledge items: [{text, line}]."""
    lines = ", ".join(f"Line {i['line']} {i['equipment']}" for i in customer["installed_base"])
    prompt = EXTRACT_PROMPT.format(customer=customer["name"], lines=lines,
                                   existing=_knowledge_list(customer["customer_id"]), text=text)
    try:
        out = llm.chat_json(prompt, schema=EXTRACT_SCHEMA, name="handover")
        items = [{"text": str(i.get("text", "")).strip(), "line": str(i.get("scope_line", "all")).strip() or "all"}
                 for i in out.get("items", [])]
        items = [i for i in items if i["text"]]
        if items:
            return items
    except Exception:  # noqa: BLE001 - fall back to one item per paragraph
        pass
    return [{"text": part.strip(), "line": "all"} for part in text.split("\n\n") if part.strip()]


def suggest_questions(customer: dict, customer_text: str, n: int = 3) -> list[str]:
    """Questions the assistant asks the account manager about gaps in the customer data."""
    prompt = QUESTIONS_PROMPT.format(n=n, customer_text=customer_text,
                                     existing=_knowledge_list(customer["customer_id"]))
    try:
        out = llm.chat_json(prompt, schema=QUESTIONS_SCHEMA, name="questions")
        qs = [str(q).strip() for q in out.get("questions", []) if str(q).strip()]
        if qs:
            return qs[:n]
    except Exception:  # noqa: BLE001
        pass
    return FALLBACK_QUESTIONS[:n]


# ---- log (used for Anna's catch-up view) -------------------------------------

def load_log() -> list[dict]:
    return _read(LOG_FILE, [])


def log_event(**fields) -> None:
    log = load_log()
    log.append({"time": datetime.now().isoformat(timespec="seconds"), **fields})
    _write(LOG_FILE, log)


def reset_all() -> None:
    """Back to the start of the demo: only Anna's starting knowledge, empty log, Anna as account manager."""
    _write(RULES_FILE, _read(SEED_FILE, []))
    _write(LOG_FILE, [])
    _write(OWNERS_FILE, {})


# ---- account manager changes --------------------------------------------------

def account_owner_change(customer_id: str):
    """{account_manager, since, previous: [names]} if the account was handed over, else None."""
    return _read(OWNERS_FILE, {}).get(customer_id)


def transfer_account(customer_id: str, new_manager: str, current_manager: str) -> None:
    """A new account manager takes over the customer, for example when Anna does not come back.
    From now on the new manager reviews and confirms the open drafts."""
    owners = _read(OWNERS_FILE, {})
    entry = owners.get(customer_id, {"previous": []})
    if current_manager and current_manager not in entry["previous"]:
        entry["previous"].append(current_manager)
    entry["account_manager"] = new_manager.strip()
    entry["since"] = date.today().isoformat()
    owners[customer_id] = entry
    _write(OWNERS_FILE, owners)
