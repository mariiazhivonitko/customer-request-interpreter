"""Builds the prompt from customer context + approved rules and interprets a request.

Division of work:
- the language model reads the message and decides (a) which drive is installed on the
  machine the customer means and (b) whether the customer wants the same, one step up
  or one step down (this is where the approved rules help);
- plain code then looks up the actual part in the catalogue.
Small models are good at the first and unreliable at the second.
"""
import copy
import json
import re
from pathlib import Path

import config
import llm
import rules as rules_store
import scoring

DATA = Path(__file__).parent / "data"

CHANGES = ["same", "next_higher", "next_lower", "other"]

INSTRUCTIONS = """You help an account specialist who does not know this customer well.
A customer sent a vague message. Work out what the customer most likely means,
using ONLY the facts given below. Never invent facts, part numbers or stock.

How to think:
1. Find which production line / equipment the message refers to.
   For "like the X one but ..." the reference machine is X.
2. Read the LEARNED KNOWLEDGE first. It comes from experienced specialists and
   overrides everything else, including how a contact usually writes.
3. current_part = the drive installed on the machine used as the reference. For
   "like the X one but ..." the reference is machine X, not the machine the new
   drive is for. Otherwise it is the machine the message is about (see INSTALLED BASE).
4. change = how the wanted drive relates to current_part, using the wording of the
   message and the learned knowledge:
   - "same": same power rating (same as before, spare, replacement, fault report)
   - "next_higher": one step up in power rating (for example bigger, stronger)
   - "next_lower": one step down in power rating (for example smaller, weaker)
   - "other": none of these fits; then choose 'part' yourself
5. 'part' = your choice of part number from the catalogue (it is checked against
   current_part and change afterwards).
6. options = add-on options (such as a module) that the history or installed base
   shows for the same machine.
7. Give 1 to 3 interpretations, best first. If the message does not clearly name
   the machine, add the other machines it could be as alternatives. If learned
   knowledge settles the question, give only one interpretation.
8. In 'evidence' list the ids you relied on (for example h4, L1, r001), each with a
   short reason. Always include the id of every knowledge item (r...) you applied.
9. Suggest ONE question the specialist can ask the customer by phone to confirm.
10. If the message reports a problem and does not order anything, use change "same"
    and suggest diagnosing first in the next steps.
11. missing_specs = facts needed to choose the part that are NOT given below (for
    example the power of a new motor). Empty list if the part follows from the facts.
    Questions about urgency or fault codes go to 'uncertainties', not here.
    uncertainties = what you are not sure about (for example which machine is meant,
    or whether the line is down). Leave it empty only if nothing is unclear.
12. In 'reasoning', first write one or two sentences: which machine, which drive is
    installed now, and what the sender's wording means. Then fill the other fields.

Return JSON only."""

EXAMPLE = """EXAMPLE (a different customer, for format only)
Customer: Example Plastics Oy. INSTALLED BASE: L1: Line 1 press, drive PD-FC-075 (upgraded 2022).
History: e1 [2022-02, call_note]: Customer asked for a 'stronger' drive for the press; motor was upsized, shipped PD-FC-075 with EMC filter.
Message from Ville: "Need another drive for the press, same as last time."
Answer:
{"interpretations":[{"reasoning":"The press is Line 1. Its installed drive is PD-FC-075 from the 2022 upgrade, and 'same as last time' means that drive again with the EMC filter from that order.","current_part":"PD-FC-075","change":"same","part":"PD-FC-075","summary":"Same drive as the 2022 upgrade for the Line 1 press","options":["EMC filter"],"evidence":["e1: last order for the press was PD-FC-075 with EMC filter","L1: installed drive"]},{"reasoning":"The customer might want more power than last time.","current_part":"PD-FC-075","change":"next_higher","part":"PD-FC-110","summary":"One power class above the current press drive","options":["EMC filter"],"evidence":["L1: installed drive PD-FC-075"]}],"missing_specs":[],"uncertainties":["Unclear whether the press motor is unchanged since 2022"],"question_to_ask":"Is this a spare for the current 2022 setup?","next_steps":["Check stock","Draft a quote with the EMC filter"]}
"""

BASE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["interpretations", "missing_specs", "uncertainties", "question_to_ask", "next_steps"],
    "properties": {
        "interpretations": {"type": "array", "items": {"type": "object"}},
        "missing_specs": {"type": "array", "items": {"type": "string"}},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
        "question_to_ask": {"type": "string"},
        "next_steps": {"type": "array", "items": {"type": "string"}},
    },
}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def list_customers() -> list[str]:
    return sorted(p.stem for p in (DATA / "customers").glob("*.json"))


def load_customer(customer_id: str) -> dict:
    customer = load_json(DATA / "customers" / f"{customer_id}.json")
    change = rules_store.account_owner_change(customer_id)  # a new account manager may have taken over
    if change:
        customer["account_manager"] = change["account_manager"]
        customer["previous_account_managers"] = change.get("previous", [])
        customer["account_manager_since"] = change.get("since", "")
    return customer


def load_products() -> dict:
    return load_json(DATA / "products.json")


def load_requests() -> list[dict]:
    return load_json(DATA / "test_requests.json")


def power_steps(products: dict) -> list[str]:
    """Main range of drives, smallest to largest (accepted substitutes are left out)."""
    main = [p for p in products["parts"] if "substitute for" not in p.get("note", "")]
    return [p["part"] for p in sorted(main, key=lambda p: p["rating_kw"])]


def make_schema(products: dict) -> dict:
    """JSON schema for the model output, with part numbers restricted to the catalogue."""
    parts = [p["part"] for p in products["parts"]]
    schema = copy.deepcopy(BASE_SCHEMA)
    schema["properties"]["interpretations"]["items"] = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "reasoning", "current_part", "change", "part",
            "summary", "options", "evidence",
        ],
        "properties": {  # order matters: the model reasons first
            "reasoning": {"type": "string"},
            "current_part": {"type": "string", "enum": parts},
            "change": {"type": "string", "enum": CHANGES},
            "part": {"type": "string", "enum": parts},
            "summary": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "evidence": {"type": "array", "items": {"type": "string"}},
        },
    }
    return schema


def _catalogue_text(products: dict) -> str:
    lines = [f"Company: {products['company']}. {products['notes']}"]
    for p in products["parts"]:
        extra = f" ({p['note']})" if p.get("note") else ""
        lines.append(f"- {p['part']}: {p['rating_kw']} kW, {p['stock']}{extra}")
    opts = ", ".join(f"{o['option']} ({o['stock']})" for o in products["options"])
    lines.append(f"Options: {opts}")
    lines.append("Power steps, smallest to largest: " + " < ".join(power_steps(products)))
    return "\n".join(lines)


def _customer_text(customer: dict, sender: str) -> str:
    lines = [
        f"{customer['name']}, {customer['location']}, customer since {customer['customer_since']}.",
        f"Business: {customer['business']}",
        "INSTALLED BASE",
    ]
    for item in customer["installed_base"]:
        lines.append(
            f"- {item['id']}: Line {item['line']} {item['equipment']}, drive {item['drive']}, "
            f"installed {item['installed']}. {item['notes']}"
        )
    lines.append("HISTORY (oldest first)")
    for h in customer["history"]:
        lines.append(f"- {h['id']} [{h['date']}, {h['source']}]: {h['text']}")
    contact = next((c for c in customer["contacts"] if c["name"] == sender), None)
    if contact:
        lines.append(f"SENDER: {contact['name']} ({contact['role']})")
    else:
        lines.append(f"SENDER: {sender} (no profile known)")
    return "\n".join(lines)


def _rules_text(rule_list: list[dict]) -> str:
    if not rule_list:
        return "LEARNED KNOWLEDGE: none yet."
    lines = ["LEARNED KNOWLEDGE from specialists (follow this first)"]
    for r in rule_list:
        line = r["scope"].get("line", "all")
        scope = "all lines" if line in (None, "all") else f"line {line}"
        draft = ", DRAFT: not yet confirmed by the account manager" if r.get("status") == "draft" else ""
        lines.append(f"- {r['rule_id']} ({scope}{draft}): {r['text']}")
    return "\n".join(lines)


def build_prompt(customer: dict, request: dict, rule_list: list[dict], products: dict) -> str:
    return (
        f"{INSTRUCTIONS}\n\n{EXAMPLE}\n"
        f"NOW THE REAL TASK\n\n"
        f"PRODUCT CATALOGUE\n{_catalogue_text(products)}\n\n"
        f"CUSTOMER\n{_customer_text(customer, request['sender'])}\n\n"
        f"{_rules_text(rule_list)}\n\n"
        f"{_matched_text(rule_list, request['text'])}"
        f'MESSAGE from {request["sender"]}:\n"{request["text"]}"\n\n'
        f"Answer (JSON only):"
    )


def _matched_text(rule_list: list, message: str) -> str:
    """Point the model at knowledge whose wording appears in the message, so it is not overlooked."""
    hits = scoring.matching_rules(rule_list, message)
    if not hits:
        return ""
    ids = ", ".join(r["rule_id"] for r in hits)
    return (f"IMPORTANT: this message uses wording covered by learned knowledge {ids}. "
            f"Apply it and cite {ids} in 'evidence'.\n\n")


def evidence_lookup(customer: dict, rule_list: list[dict]) -> dict[str, str]:
    """Map evidence ids (h4, L1, r001) to readable text with their source."""
    lookup = {}
    for h in customer["history"]:
        lookup[h["id"]] = f"{h['text']}  (source: {h['source']}, {h['date']})"
    for item in customer["installed_base"]:
        lookup[item["id"]] = (
            f"Line {item['line']} {item['equipment']}: {item['drive']}, {item['notes']}  (source: installed base)"
        )
    for r in rule_list:
        lookup[r["rule_id"]] = f"{r['text']}  (source: {r.get('learned_from', 'specialist rule')})"
    return lookup


def evidence_ids(evidence_items: list[str]) -> list[str]:
    ids = []
    for item in evidence_items:
        ids += re.findall(r"\b([hLr]\d+)\b", item)
    return list(dict.fromkeys(ids))


def resolve_part(current_part: str, change: str, steps: list[str]):
    """Catalogue lookup done in code. Returns None if it cannot be resolved."""
    if current_part not in steps:
        return None
    i = steps.index(current_part)
    if change == "same":
        return current_part
    if change == "next_higher":
        return steps[min(i + 1, len(steps) - 1)]
    if change == "next_lower":
        return steps[max(i - 1, 0)]
    return None


STEP_TEXT = {
    "same": "same rating as the current",
    "next_higher": "next power class up from the current",
    "next_lower": "next power class down from the current",
}


def normalize(result: dict, products: dict) -> dict:
    """Clean up model output and resolve the part in code."""
    known = {p["part"] for p in products["parts"]}
    steps = power_steps(products)
    cleaned = []
    warnings = []
    for it in (result.get("interpretations") or [])[:3]:
        part = str(it.get("part", "none"))
        summary = str(it.get("summary", ""))
        current = str(it.get("current_part", ""))
        change = str(it.get("change", "other"))
        options = [str(o) for o in (it.get("options") or [])]

        resolved = resolve_part(current, change, steps)
        if resolved:
            part = resolved
            summary = f"{part}: {STEP_TEXT[change]} {current}"
            if options:
                summary += f", with {', '.join(options)}"
        elif part not in known and part.lower() != "none":
            warnings.append(f"The model mentioned '{part}', which is not in the catalogue.")

        evidence = [str(e) for e in (it.get("evidence") or [])]
        if it.get("reasoning"):
            evidence.insert(0, f"Model reasoning: {it['reasoning']}")
        cleaned.append(
            {
                "summary": summary,
                "part": part,
                "options": options,
                "evidence": evidence,
                "current_part": current,
                "change": change,
            }
        )
    # keep the model's order (best first); drop duplicate readings
    seen, unique = set(), []
    for it in cleaned:
        key = (it["part"], tuple(sorted(it["options"])))
        if key not in seen:
            seen.add(key)
            unique.append(it)
    cleaned = unique
    return {
        "interpretations": cleaned,
        "missing_specs": [str(m) for m in (result.get("missing_specs") or [])],
        "uncertainties": [str(u) for u in (result.get("uncertainties") or [])],
        "question_to_ask": str(result.get("question_to_ask", "")),
        "next_steps": [str(s) for s in (result.get("next_steps") or [])],
        "warnings": warnings,
    }


def _message_of(result: dict) -> str:
    """The customer message; older saved results only have it inside the prompt."""
    if result.get("message"):
        return result["message"]
    m = re.search(r'MESSAGE from [^\n]*:\n"(.*)"\n', result.get("prompt", ""))
    return m.group(1) if m else ""


def _used_knowledge(result: dict) -> bool:
    """Was learned knowledge in the prompt? Older saved results only show it inside the prompt."""
    if "used_knowledge" in result:
        return result["used_knowledge"]
    prompt = result.get("prompt", "")
    return not ("LEARNED KNOWLEDGE: none yet." in prompt or "APPROVED RULES: none yet." in prompt)


def substitutes(products: dict) -> dict:
    """part -> set of accepted substitutes, read from the catalogue notes (both directions)."""
    subs = {}
    for p in products["parts"]:
        note = p.get("note", "")
        if "substitute" in note:
            for other in re.findall(r"PD-FC-\d+", note):
                if other != p["part"]:
                    subs.setdefault(p["part"], set()).add(other)
                    subs.setdefault(other, set()).add(p["part"])
    return subs


def mark_substitutes(result: dict, products: dict) -> None:
    """An accepted substitute for the top part is the same reading, not a different one."""
    interps = result.get("interpretations") or []
    if not interps:
        return
    subs = substitutes(products).get(interps[0]["part"], set())
    for alt in interps[1:]:
        if alt["part"] in subs:
            alt["substitute_of"] = interps[0]["part"]


def add_scores(result: dict, customer: dict) -> None:
    """Evidence-based confidence for every interpretation (see scoring.py).
    Only knowledge that was in the prompt can count, so the 'without knowledge' reading
    is never scored with knowledge the model did not have."""
    all_rules = rules_store.load_rules() if _used_knowledge(result) else []
    mark_substitutes(result, load_products())
    interps = result["interpretations"]
    for k, it in enumerate(interps):
        others = interps[:k] + interps[k + 1:]
        it["score"] = scoring.score(it, others, result["missing_specs"], customer, all_rules,
                                    message=_message_of(result))
        it["confidence"] = it["score"]["value"] / 100  # kept for evaluate.py


def interpret(request: dict, use_rules: bool = True) -> dict:
    """request = {customer_id, sender, text}. Returns the normalized interpretation."""
    customer = load_customer(request["customer_id"])
    products = load_products()
    rule_list = (
        rules_store.rules_for_customer(request["customer_id"]) if use_rules else []
    )
    prompt = build_prompt(customer, request, rule_list, products)
    raw = llm.chat_json(prompt, schema=make_schema(products), name="interpretation")
    result = normalize(raw, products)
    result["model"] = config.MODEL
    result["prompt"] = prompt  # handy for debugging in the UI
    result["message"] = request["text"]
    result["used_knowledge"] = bool(use_rules)
    add_machine_doubt(result, customer, rule_list)
    add_scores(result, customer)
    return result


def add_machine_doubt(result: dict, customer: dict, rule_list: list) -> None:
    """If nothing in the message points to the machine of the top reading, say so and list the
    other machines as possible readings, so the specialist sees the doubt even when the model
    did not mention it."""
    interps = result["interpretations"]
    if not interps:
        return
    linked, where = scoring.machine_link(interps[0], customer, result.get("message", ""), rule_list)
    if linked:
        return
    note = f"The message does not say which machine is meant: {where} is a guess."
    if note not in result["uncertainties"]:
        result["uncertainties"].insert(0, note)
    have = {it["current_part"] for it in interps} | {it["part"] for it in interps}
    for item in customer["installed_base"]:
        if len(interps) >= 4 or item["drive"] in have:
            continue
        interps.append({
            "summary": f"Line {item['line']} ({item['equipment'].lower()}): same drive {item['drive']}",
            "part": item["drive"], "options": [], "current_part": item["drive"], "change": "same",
            "added_by_code": True,
            "evidence": [f"{item['id']}: installed drive {item['drive']} (added by code: the message "
                         f"does not rule out this machine)"],
        })
        have.add(item["drive"])