"""Streamlit demo: compare (before/after) -> interpret & verify -> knowledge learned.

Run:  streamlit run app.py

Both tabs share one stored result per request and condition (with / without rules),
so the Compare tab and the Interpret tab always show the same reading.
"Run again" makes a new model call on purpose.
"""
import copy
import json
import re
from datetime import datetime
from pathlib import Path

import streamlit as st

import config
import interpreter
import llm
import rules as rules_store
import scoring

st.set_page_config(page_title="Customer Request Interpreter", layout="wide", initial_sidebar_state="collapsed")

SAVED_FILE = Path(__file__).parent / "data" / "saved_results.json"
STATE_LABEL = {"active": "🟢 confirmed", "draft": "📝 draft, waiting for the account manager", "fading": "🟡 fading", "flagged": "🟠 flagged", "inactive": "⚪ inactive"}


def is_removed(rule: dict) -> bool:
    return rule.get("status") == "removed"


def is_draft(rule: dict) -> bool:
    return rule.get("status") == "draft"


def owner_of(rule_or_customer_id) -> str:
    """The account manager who confirms knowledge for this customer (Anna in the demo)."""
    cid = rule_or_customer_id if isinstance(rule_or_customer_id, str) else rule_or_customer_id["scope"].get("customer_id")
    try:
        return interpreter.load_customer(cid)["account_manager"]
    except Exception:  # noqa: BLE001
        return ""

SS = st.session_state
for key, default in [("cache", {}), ("result", None), ("result_from_cache", False), ("request", None),
                     ("proposal", None), ("note", None), ("cmp_id", None),
                     ("opt_model", config.DEFAULT_MODEL), ("opt_use_saved", False), ("opt_use_rules", True),
                     ("show_compare", False), ("show_catchup", False), ("show_handover", False)]:
    SS.setdefault(key, default)

ADMIN = False  # "Presenter tools" switch in the sidebar; set below


# ---- shared results ---------------------------------------------------------
# A reading depends on the request AND on the knowledge in the prompt. The same request can be
# read before and after a correction, so the knowledge state is part of every key.
SAVED = {}        # saved backup readings, filled below when "Use saved results" is on
use_saved = False


def knowledge_state(customer_id: str, use_rules: bool) -> str:
    """e.g. 'r001v1 r002v1 r005v1-draft', or 'no-knowledge'."""
    if not use_rules:
        return "no-knowledge"
    items = rules_store.rules_for_customer(customer_id)
    return " ".join(f"{r['rule_id']}v{r.get('version', 1)}{'-draft' if r.get('status') == 'draft' else ''}"
                    for r in sorted(items, key=lambda r: r["rule_id"])) or "none"


def reading_key(req: dict, use_rules: bool, knowledge: str = "") -> str:
    """Model-independent key, used for saved backups."""
    return f"{req['id']}|{req['text']}|{knowledge or knowledge_state(req['customer_id'], use_rules)}"


def cache_key(req: dict, use_rules: bool) -> str:
    return f"{config.MODEL}|{reading_key(req, use_rules)}"


def load_saved() -> list:
    """Saved backup readings: [{key, request, knowledge, model, saved_at, result}]."""
    if not (SAVED_FILE.exists() and SAVED_FILE.read_text(encoding="utf-8").strip()):
        return []
    data = json.loads(SAVED_FILE.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "entries" in data:
        return data["entries"]
    # older format {request id: {model, before, after}}: 'after' counts for today's knowledge
    entries = []
    by_id = {r["id"]: r for r in interpreter.load_requests()}
    for rid, pair in data.items():
        r = by_id.get(int(rid))
        if not r:
            continue
        for use, res in ((False, pair.get("before")), (True, pair.get("after"))):
            if res:
                entries.append({"key": reading_key(r, use), "request": r,
                                "knowledge": knowledge_state(r["customer_id"], use), "model": pair.get("model", ""),
                                "saved_at": "", "result": res})
    return entries


def save_reading(req: dict, use_rules: bool, result: dict, knowledge: str = "") -> None:
    """Save one reading as a backup. Replaces only a reading for the same request and knowledge.
    knowledge = the knowledge state when the reading was made (default: the current one)."""
    knowledge = knowledge or knowledge_state(req["customer_id"], use_rules)
    key = reading_key(req, use_rules, knowledge)
    entries = [e for e in load_saved() if e["key"] != key]
    entries.append({"key": key, "request": {k: req[k] for k in ("id", "customer_id", "sender", "text")},
                    "knowledge": knowledge, "model": config.MODEL,
                    "saved_at": datetime.now().isoformat(timespec="seconds"), "result": result})
    SAVED_FILE.write_text(json.dumps({"version": 2, "entries": entries}, indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")


def get_result(req: dict, use_rules: bool, fresh: bool = False):
    """Returns (result, came_from_store). With 'Use saved results' on, a saved reading for the same
    request and knowledge is always used (no model call); otherwise the model is called when needed."""
    key = cache_key(req, use_rules)
    rkey = reading_key(req, use_rules)
    if use_saved and rkey in SAVED:
        SS.cache[key] = copy.deepcopy(SAVED[rkey])
        return SS.cache[key], True
    if not fresh and key in SS.cache:
        return SS.cache[key], True
    res = interpreter.interpret(req, use_rules=use_rules)
    SS.cache[key] = res
    return res, False


def clear_results() -> None:
    """The rules changed, so stored readings are out of date."""
    SS.cache = {}
    SS.result = None
    SS.cmp_id = None


def reset_flow():
    SS.result = None
    SS.proposal = None
    SS.note = None


# ---- display helpers ----------------------------------------------------------
def source_labels(customer: dict, all_rules: list) -> dict:
    """Evidence ids (h4, L1, r001) -> words a visitor can read."""
    labels = {}
    for h in customer["history"]:
        src = {"ERP": "ERP order", "call_note": "call note"}.get(h["source"], h["source"].replace("_", " "))
        labels[h["id"]] = f"{src}, {h['date']}"
    for i in customer["installed_base"]:
        labels[i["id"]] = f"installed base, Line {i['line']} {i['equipment'].lower()}"
    for r in all_rules:
        labels[r["rule_id"]] = f"{r.get('taught_by', 'a specialist')}'s knowledge"
    return labels


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def readable(text: str, labels: dict) -> str:
    """Replace evidence ids with readable source names."""
    text = str(text)
    m = re.match(r"^\s*([hLr]\d+)\s*:\s*", text)
    if m and m.group(1) in labels:
        text = f"**{cap(labels[m.group(1)])}:** " + text[m.end():]
    text = re.sub(r"\b(?:the )?(?:approved |learned )?(?:rules?|knowledge(?: item)?) (?=r\d+\b)", "", text)
    text = re.sub(r"\b[Aa]ccording to (?:instruction |rule )?\d+,\s*", "", text)
    text = re.sub(r"\b(?:instruction|rule) \d+\b", "the instructions", text)
    return re.sub(r"\b([hLr]\d+)\b", lambda x: labels.get(x.group(1), x.group(1)), text)


def context_panel(customer: dict, sender: str = "", message: str = "") -> None:
    """What the system knows before it reads the message, so visitors see why it is ambiguous."""
    with st.container(border=True):
        if message:
            st.markdown(f"**Message from {sender}:** “{message}”")
        contact = next((c for c in customer["contacts"] if c["name"] == sender), None)
        who = f" · From: {contact['name']}, {contact['role'].lower()}" if contact else ""
        st.caption(f"Customer: **{customer['name']}**, {customer['location']} · customer since "
                   f"{customer['customer_since']} · account manager {customer['account_manager']} (on holiday){who}")
        cols = st.columns(len(customer["installed_base"]))
        for col, i in zip(cols, customer["installed_base"]):
            col.markdown(f"**Line {i['line']}** · {i['equipment']}  \n`{i['drive']}`")


def gold_box(req: dict, customer: dict) -> None:
    g = req.get("gold") or {}
    if not g:
        return
    products = {x["part"]: x for x in interpreter.load_products()["parts"]}
    gp = g.get("part", "")
    line = next((f"Line {i['line']} ({i['equipment'].lower()})"
                 for i in customer["installed_base"] if i["drive"] == gp), "")
    kw = products.get(gp, {}).get("rating_kw")
    part_text = f"**{gp}**" + (f", {kw:g} kW drive" if kw else "") + (f" · {line}" if line else "")
    st.markdown(f"**Part:** {part_text}")
    opts = g.get("options") or []
    st.markdown("**Extras:** " + (", ".join(opts) if opts else "none"))
    if g.get("ask"):
        st.markdown(f"**What Anna knows / would ask:** {g['ask']}")


def rule_card(rule: dict, removable: bool = False, key_prefix: str = "") -> None:
    state = scoring.rule_state(rule)
    with st.container(border=True):
        st.markdown(f"**Knowledge {rule['rule_id']}** · {STATE_LABEL.get(state, state)} · "
                    f"line: {rule['scope'].get('line', 'all')}")
        st.write(rule["text"])
        st.caption(
            f"Taught by {rule.get('taught_by', 'a specialist')} · confirmed {rule.get('times_confirmed', 0)}× · "
            f"last confirmed {rule.get('last_confirmed', '–')} · created {rule.get('created', '–')}  \n"
            f"Source: {rule.get('learned_from', '')}"
        )
        if is_draft(rule):
            st.caption(f"Draft by {rule.get('taught_by', 'a colleague')}. Used for readings, but marked as not "
                       f"confirmed until {owner_of(rule) or 'the account manager'} reviews it.")
        if removable:
            c1, c2 = st.columns(2)
            if is_draft(rule):
                if user == owner_of(rule):
                    if c1.button("Confirm", key=f"{key_prefix}conf_{rule['rule_id']}", type="primary"):
                        rules_store.confirm_draft(rule["rule_id"], confirmed_by=user)
                        clear_results()
                        st.rerun()
                else:
                    c1.caption(f"Only {owner_of(rule) or 'the account manager'} can confirm it.")
            elif state == "flagged":
                if c1.button("Mark reviewed", key=f"{key_prefix}rev_{rule['rule_id']}"):
                    rules_store.set_status(rule["rule_id"], "approved")
                    st.rerun()
            elif c1.button("Flag for review", key=f"{key_prefix}flag_{rule['rule_id']}"):
                rules_store.set_status(rule["rule_id"], "flagged")
                st.rerun()
            if c2.button("Remove", key=f"{key_prefix}del_{rule['rule_id']}",
                         help="Stops using this knowledge. You can restore it below; its number is never reused."):
                rules_store.delete_rule(rule["rule_id"])
                clear_results()
                st.rerun()


def score_line(sc: dict) -> str:
    return f"**{sc['value']}%** :{sc['colour']}-background[{sc['band']}]"


def why_box(sc: dict, labels: dict) -> None:
    with st.container(border=True):
        st.markdown("**Why this score?**")
        for pts, text in sc["reasons"]:
            if pts == 0:
                continue  # lines that add nothing are noise for visitors
            st.markdown(f"`{pts:+d}`  {readable(text, labels)}")
        raw = sc.get("raw", sc["value"])
        if raw < sc["value"]:
            st.markdown(f"**= {raw} → shown as {sc['value']}%** (lowest score shown)")
        else:
            st.markdown(f"**= {sc['value']}%**")
        st.caption("Calculated by code from evidence it has checked, not the model's own opinion.")
        if ADMIN and sc.get("ignored"):
            st.caption("Ignored (the model cited ids that are not in the data): " + ", ".join(sc["ignored"]))


def show_result(result: dict, customer: dict, key: str, show_rules: bool = True) -> None:
    """Visible: reading, part, confidence, what is unsure, question to ask.
    Everything else (score details, knowledge cards, evidence, next steps, alternatives) is folded away."""
    interpreter.add_scores(result, customer)  # re-score: confirmations may have changed
    interps = result["interpretations"]
    if ADMIN:
        st.caption(f"Model: `{result.get('model', 'not recorded')}`")
    if not interps:
        st.warning("The model returned no interpretation. Try again.")
        return
    top = interps[0]
    all_rules = rules_store.load_rules()
    lookup = interpreter.evidence_lookup(customer, all_rules)
    labels = source_labels(customer, all_rules)
    by_id = {r["rule_id"]: r for r in all_rules}
    used = [by_id[r] for r in top["score"]["rules_used"] if r in by_id] if show_rules else []

    # ---- always visible ----
    st.markdown(f"**{top['summary']}**")
    c1, c2 = st.columns(2)
    c1.metric("Part", top["part"])
    c2.markdown("Confidence")
    c2.markdown(score_line(top["score"]))
    if top["options"]:
        st.markdown("Extras: " + ", ".join(f"`{o}`" for o in top["options"]))
    if used:
        st.markdown("💡 **Knowledge used:** " + " · ".join(
            f"{r.get('taught_by', 'a specialist')}{' (draft, not confirmed yet)' if is_draft(r) else ''}: “{r['text']}”"
            for r in used))
    if result.get("missing_specs"):
        st.warning("**Check before acting – the assistant does not know:**  \n"
                   + "  \n".join(f"• {m}" for m in result["missing_specs"]))
    if result.get("uncertainties"):
        st.markdown("**Not sure about:**  \n" + "  \n".join(f"• {u}" for u in result["uncertainties"]))
    if result.get("question_to_ask"):
        st.info(f"**Ask the customer:** {result['question_to_ask']}")
    for w in result.get("warnings", []):
        st.warning(w)
    why_box(top["score"], labels)

    # ---- folded away, open when needed ----
    if used:
        with st.expander(f"Knowledge details ({len(used)})"):
            for r in used:
                rule_card(r)
    with st.expander("Evidence and sources"):
        for item in top["evidence"]:
            item = re.sub(r"^Model reasoning:", "**How the assistant reasoned:**", item)
            st.markdown(f"- {readable(item, labels)}")
        shown = [i for i in interpreter.evidence_ids(top["evidence"]) if i in lookup]
        if shown:
            st.markdown("**Original records**")
            for i in shown:
                st.markdown(f"- **{cap(labels.get(i, i))}**: {re.sub(r'  [(]source: .*[)]$', '', lookup[i])}")
    if result.get("next_steps"):
        with st.expander("Suggested next steps"):
            for step in result["next_steps"]:
                st.markdown(f"- {step}")
    if len(interps) > 1:
        st.markdown("**Other possible readings:**  \n" + "  \n".join(
            (f"• `{alt['part']}` · accepted substitute for `{alt['substitute_of']}`, same machine" if alt.get("substitute_of")
             else f"• `{alt['part']}` · {alt['summary']} · {alt['score']['value']}%") for alt in interps[1:]))
        with st.expander("Why these other readings?"):
            for alt in interps[1:]:
                st.markdown(f"**{alt['summary']}**  \nPart `{alt['part']}` · {score_line(alt['score'])}")
                for e in alt["evidence"]:
                    e = re.sub(r"^Model reasoning:", "**How the assistant reasoned:**", e)
                    st.markdown(f"- {readable(e, labels)}")
    if ADMIN:
        with st.expander("Debug: prompt sent to the model"):
            st.code(result.get("prompt", ""), language=None)


@st.cache_data(ttl=60, show_spinner=False)
def available_models() -> list:
    return llm.list_models()


# ---- sidebar ---------------------------------------------------------------
with st.sidebar:
    _acct = interpreter.load_customer(interpreter.list_customers()[0])
    _owner = _acct["account_manager"]
    _people = list(dict.fromkeys(["Mikko", "Anna", _owner]))
    user = st.selectbox(
        "Who is using the app", _people,
        format_func=lambda n: f"{n} (account manager)" if n == _owner else (
            f"{n} (covering for {_owner})" if n == "Mikko" else f"{n} (former account manager)"
            if n in _acct.get("previous_account_managers", []) else n),
        help="Knowledge added by anyone other than the account manager is saved as a draft. "
             "The account manager confirms it.")
    st.caption(f"Knowledge items: {sum(not is_removed(r) for r in rules_store.load_rules())}")
    st.divider()
    ADMIN = st.toggle("Presenter tools", value=False,
                      help="Model choice, saved results, the knowledge switch, reset and debug views. "
                           "Keep this off while visitors watch.")
    if ADMIN:
        models = available_models()
        if models:
            cur = SS.opt_model if SS.opt_model in models else (
                config.DEFAULT_MODEL if config.DEFAULT_MODEL in models else models[0])
            SS.opt_model = st.selectbox("Model (from LM Studio)", models, index=models.index(cur),
                                        help="All models downloaded in LM Studio. The first call to a new "
                                             "model can be slow while LM Studio loads it.")
        else:
            st.warning("Could not reach LM Studio to list models. Is the server running?")
            SS.opt_model = st.text_input("Model name", SS.opt_model)
        if st.button("Refresh model list"):
            available_models.clear()
            st.rerun()
        st.caption(f"Temperature {config.TEMPERATURE} · server `{config.BASE_URL}`")
        SS.opt_use_saved = st.toggle("Use saved results (no model call)", value=SS.opt_use_saved,
                                     help="For the event table: both tabs show the saved good run.")
        st.caption(f"Saved readings: {len(load_saved())}. Save them in the Compare or Interpret tab while the model is running.")
        SS.opt_use_rules = st.toggle("Use learned knowledge (Interpret tab)", value=SS.opt_use_rules,
                                     help="Only affects the Interpret tab. The Compare tab always shows both.")
        st.divider()
        st.caption("Tabs to show")
        SS.show_compare = st.toggle("Compare: before / after", value=SS.show_compare, key="tg_compare")
        SS.show_catchup = st.toggle("Anna's catch-up", value=SS.show_catchup, key="tg_catchup")
        SS.show_handover = st.toggle("Handover before holiday", value=SS.show_handover, key="tg_handover")
    config.MODEL = SS.opt_model
    use_saved = SS.opt_use_saved
    use_rules = SS.opt_use_rules

# saved backup readings, used instead of the model when "Use saved results" is on
SAVED = {e["key"]: e["result"] for e in load_saved()} if use_saved else {}

st.title("Customer Request Interpreter")
st.caption("Anna is on holiday and Mikko covers her customers. A customer sends a vague request. "
           "Anna's knowledge, captured as learned knowledge, tells Mikko what the customer actually means.")

TAB_DEFS = [("compare", "Compare: before / after", SS.show_compare),
            ("interpret", "Interpret & verify", True),
            ("rules", "Knowledge learned", True),
            ("catchup", "Anna's catch-up", SS.show_catchup),
            ("handover", "Handover before holiday", SS.show_handover)]
_visible = [(k, label) for k, label, shown in TAB_DEFS if shown]
_tabs = dict(zip([k for k, _ in _visible], st.tabs([f"{n}. {label}" for n, (_, label) in enumerate(_visible, 1)])))
tab_compare, tab_interpret, tab_rules, tab_catchup, tab_handover = (
    _tabs.get(k) for k in ("compare", "interpret", "rules", "catchup", "handover"))

# ---- tab 1: compare ------------------------------------------------------------
if tab_compare is not None:
    with tab_compare:
        all_requests = interpreter.load_requests()
        labels = {f"#{r['id']}  {r['sender']}: \"{r['text']}\"": r for r in all_requests}
        default_idx = next((i for i, r in enumerate(all_requests) if r["id"] == 7), 0)
        pick = st.selectbox("Incoming request", list(labels), index=default_idx, key="cmp_pick")
        req = labels[pick]
        context_panel(interpreter.load_customer(req["customer_id"]), req["sender"], req["text"])

        b1, b2, _ = st.columns([1, 1, 4])
        run = b1.button("Compare", type="primary", key="cmp_btn")
        rerun = b2.button("Run again", key="cmp_rerun", help="New model calls, replacing the stored readings.")
        if run or rerun:
            try:
                with st.spinner("Reading the request without Anna's knowledge..."):
                    get_result(req, False, fresh=rerun)
                with st.spinner("Reading it again with Anna's knowledge..."):
                    get_result(req, True, fresh=rerun)
                SS.cmp_id = req["id"]
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))

        kb, ka = cache_key(req, False), cache_key(req, True)
        if SS.cmp_id == req["id"] and kb in SS.cache and ka in SS.cache:
            before, after = SS.cache[kb], SS.cache[ka]
            customer = interpreter.load_customer(req["customer_id"])
            bi, ai = before["interpretations"], after["interpretations"]
            lines = {i["drive"]: f"Line {i['line']} ({i['equipment'].lower()})" for i in customer["installed_base"]}
            gold = (req.get("gold") or {}).get("part")

            left, right = st.columns(2, gap="large")
            with left:
                with st.container(border=True):
                    st.markdown("#### ❌ Without Anna's knowledge")
                    st.caption("No learned knowledge. This is what a newcomer, or a plain chatbot, would do.")
                    if bi:
                        b = bi[0]
                        wrong = (b["part"] != gold) if gold else (ai and b["part"] != ai[0]["part"])
                        where = lines.get(b["current_part"], "")
                        if wrong:
                            st.markdown(f"### :red[~~{b['part']}~~ {'· ~~' + where + '~~' if where else ''}]")
                            st.error("Wrong reading: acting on it means sending the wrong part.")
                        else:
                            st.markdown(f"### {b['part']} {'· ' + where if where else ''}")
                    show_result(before, customer, key="before", show_rules=False)

            with right:
                with st.container(border=True):
                    st.markdown("#### ✅ With Anna's knowledge")
                    st.caption("The same request, read with the knowledge Anna and the team taught the system.")
                    if ai:
                        a = ai[0]
                        where = lines.get(a["current_part"], "")
                        st.markdown(f"### :green[{a['part']} {'· ' + where if where else ''}]")
                    show_result(after, customer, key="after")

            if req.get("gold"):
                with st.container(border=True):
                    st.markdown("#### 🎯 What Anna would say")
                    gold_box(req, customer)
                    gp = req["gold"].get("part", "")
                    checks = []
                    for name, res in (("Without Anna's knowledge", bi), ("With Anna's knowledge", ai)):
                        if res:
                            ok = res[0]["part"] == gp
                            checks.append(f"{'✅' if ok else '❌'} {name}: {res[0]['part']}")
                    if checks:
                        st.caption("  ·  ".join(checks))

            st.caption(f"Confidence: {scoring.LEGEND}. Calculated from checked evidence, not the model's own opinion. "
                       "Without learned knowledge it can never reach Proceed.")
            if ADMIN:
                st.caption("The Interpret tab shows exactly these readings for the same request. Use 'Run again' for a new model call.")
            if ADMIN and st.button("Save these readings as the backup for the event table"):
                save_reading(req, False, before)
                save_reading(req, True, after)
                st.success("Saved. Turn on 'Use saved results' under Presenter tools to show them without calling the model.")

# ---- tab 2: interpret & verify -----------------------------------------------
with tab_interpret:
    customers = interpreter.list_customers()
    customer_id = st.selectbox("Customer", customers)
    customer = interpreter.load_customer(customer_id)
    demo_requests = [r for r in interpreter.load_requests() if r["customer_id"] == customer_id]

    options = {f"#{r['id']}  {r['sender']}: {r['text']}": r for r in demo_requests}
    choice = st.selectbox("Incoming request", ["Write my own..."] + list(options.keys()), on_change=reset_flow)

    if choice == "Write my own...":
        sender = st.selectbox("Sender", [c["name"] for c in customer["contacts"]], on_change=reset_flow)
        text = st.text_area("Message", "", on_change=reset_flow)
        request = {"id": 0, "customer_id": customer_id, "sender": sender, "text": text}
    else:
        base = options[choice]
        request = {"id": base["id"], "customer_id": customer_id, "sender": base["sender"], "text": base["text"]}
        with st.expander("🎯 What Anna would say (reference answer)"):
            gold_box(base, customer)
    if request["text"].strip():
        context_panel(customer, request["sender"], request["text"] if choice != "Write my own..." else "")

    i1, i2, _ = st.columns([1, 1, 4])
    go = i1.button("Interpret", type="primary", disabled=not request["text"].strip())
    go_fresh = i2.button("Run again", key="int_rerun", disabled=not request["text"].strip(),
                         help="New model call, replacing the stored reading.")
    if go or go_fresh:
        reset_flow()
        with st.spinner("The model is reading the customer context..."):
            try:
                SS.result, SS.result_from_cache = get_result(request, use_rules, fresh=go_fresh)
                SS.request = request
                SS.result_with = use_rules
                SS.result_knowledge = knowledge_state(request["customer_id"], use_rules)
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))

    if SS.result is not None and SS.get("result_with", use_rules) != use_rules:
        reset_flow()  # the knowledge switch changed after this reading: do not show it under the wrong label
        st.info("The knowledge switch changed. Press **Interpret** to read the request again.")
    result = SS.result
    if result:
        req = SS.request
        made_with = SS.get("result_with", use_rules)
        st.subheader("How the assistant reads this request")
        n_known = len(rules_store.rules_for_customer(req["customer_id"]))
        if made_with:
            st.markdown(f":green-background[**✅ With Anna's knowledge**] "
                        f"The assistant used the {n_known} knowledge item(s) the team has taught it about this customer.")
        else:
            st.markdown(":red-background[**❌ Without Anna's knowledge**] "
                        "The assistant only sees the customer data, like a newcomer would.")
        if ADMIN:
            st.caption("Stored reading" if SS.result_from_cache else "New model call")
            st.caption(f"Knowledge in the prompt: {SS.get('result_knowledge') or knowledge_state(req['customer_id'], made_with)}")
            if st.button("Save this reading as the backup", key="save_interp",
                         help="Saved per request and knowledge state, so a reading before and after a "
                              "correction are kept separately. Other saved readings are not changed."):
                save_reading(req, made_with, result, knowledge=SS.get("result_knowledge", ""))
                st.success("Saved. With 'Use saved results' on, this reading is shown for the same request "
                           "and the same knowledge, without calling the model.")
        show_result(result, customer, key="interpret")
        interps = result["interpretations"]
        if interps:
            top = interps[0]
            # ---- verify -------------------------------------------------
            st.divider()
            st.subheader("Verify with the customer (phone call), then decide")
            decision_options = ["Confirm: the top reading is right"]
            decision_options += [f"Pick alternative: {a['summary']}" for a in interps[1:]]
            decision_options += ["Correct: the customer meant something else"]
            decision = st.radio("Outcome of the call", decision_options, key="decision")
            reason = st.text_area(
                "What did the customer actually mean? (short reason, becomes knowledge)",
                key="reason",
                placeholder="e.g. The new drive must include the Profinet module, like the existing mixer drive.",
            )
            if st.button("Submit decision"):
                if decision.startswith("Confirm"):
                    rules_store.record_confirmation(top["score"]["rules_used"])
                    rules_store.log_event(
                        request_id=req["id"], sender=req["sender"], message=req["text"],
                        reading=top["summary"], action="confirmed", correction="", rule_id="",
                    )
                    used = ", ".join(top["score"]["rules_used"])
                    SS.note = "Confirmed. Logged for Anna." + (f" Knowledge {used} gained one more confirmation." if used else "")
                    SS.proposal = None
                else:
                    if decision.startswith("Pick alternative"):
                        picked = next(a for a in interps[1:] if decision.endswith(a["summary"]))
                        correction = f"The correct reading is: {picked['summary']}. {reason}".strip()
                        action = "picked alternative"
                    else:
                        correction = reason.strip()
                        action = "corrected"
                    if not correction:
                        st.error("Please write what the customer actually meant.")
                    else:
                        with st.spinner("Turning the correction into knowledge..."):
                            proposal = rules_store.propose_rule(customer["name"], req["text"], top, correction)
                        proposal["correction"] = correction
                        proposal["action"] = action
                        SS.proposal = proposal
                        SS.note = None

            if SS.note:
                st.success(SS.note)

            # ---- learn --------------------------------------------------
            prop = SS.proposal
            if prop:
                st.divider()
                st.subheader("Proposed knowledge (review before it is saved)")
                rule_text = st.text_area("Knowledge", prop["text"], key="rule_text")
                line_options = ["all"] + [str(i["line"]) for i in customer["installed_base"]]
                default_idx = line_options.index(prop["line"]) if prop["line"] in line_options else 0
                rule_line = st.selectbox("Applies to line", line_options, index=default_idx, key="rule_line")
                c1, c2 = st.columns(2)
                is_owner = user == customer["account_manager"]
                save_label = "Save knowledge" if is_owner else f"Save as draft for {customer['account_manager']} to review"
                if c1.button(save_label, type="primary"):
                    rule = rules_store.add_rule(
                        customer_id, rule_text, rule_line,
                        learned_from=f"{prop['action']} on request #{req['id']} ({req['sender']}: \"{req['text']}\")",
                        taught_by=user or "Specialist",
                        status="approved" if is_owner else "draft",
                    )
                    rules_store.log_event(
                        request_id=req["id"], sender=req["sender"], message=req["text"],
                        reading=top["summary"], action=prop["action"],
                        correction=prop["correction"], rule_id=rule["rule_id"],
                    )
                    clear_results()
                    SS.proposal = None
                    SS.note = (f"Knowledge {rule['rule_id']} saved. Run a similar request again to see the effect." if is_owner
                               else f"Draft {rule['rule_id']} saved. It is used from now on, marked as not confirmed, "
                                    f"until {customer['account_manager']} reviews it in her catch-up tab.")
                    st.rerun()
                if c2.button("Discard"):
                    rules_store.log_event(
                        request_id=req["id"], sender=req["sender"], message=req["text"],
                        reading=top["summary"], action=prop["action"] + " (knowledge discarded)",
                        correction=prop["correction"], rule_id="",
                    )
                    SS.proposal = None
                    st.rerun()
    elif SS.note:
        st.success(SS.note)

# ---- tab 3: rules -------------------------------------------------------------
with tab_rules:
    st.subheader("Knowledge learned from specialists")
    st.caption("Confirmations make knowledge stronger. Knowledge not confirmed for a year starts to fade. "
               "Flagged knowledge waits for its owner to review it.")
    all_rules = rules_store.load_rules()
    in_use = [r for r in all_rules if not is_removed(r)]
    removed = [r for r in all_rules if is_removed(r)]
    if not in_use:
        st.info("No knowledge in use. Correct an interpretation in the Interpret tab and approve the proposed knowledge.")
    for r in in_use:
        rule_card(r, removable=True)
    if removed:
        with st.expander(f"Removed knowledge ({len(removed)})"):
            st.caption("Not used for readings. Restore an item to use it again; it keeps its number.")
            for r in removed:
                with st.container(border=True):
                    st.markdown(f"**Knowledge {r['rule_id']}** · removed {r.get('removed_on', '')}")
                    st.write(r["text"])
                    if st.button("Restore", key=f"restore_{r['rule_id']}"):
                        rules_store.restore_rule(r["rule_id"])
                        clear_results()
                        st.rerun()


# ---- tab 4: Anna's catch-up -----------------------------------------------------
ACTION_LABEL = {
    "confirmed": "✅ Confirmed",
    "corrected": "✏️ Corrected",
    "picked alternative": "🔀 Picked another reading",
}

if tab_catchup is not None:
    with tab_catchup:
        log = rules_store.load_log()
        acct = interpreter.load_customer(interpreter.list_customers()[0])
        if acct.get("previous_account_managers"):
            st.info(f"**{acct['account_manager']}** is the account manager for {acct['name']} since "
                    f"{acct.get('account_manager_since', '')} (previously {', '.join(acct['previous_account_managers'])}). "
                    f"{acct['account_manager']} now reviews the open drafts.")
        with st.expander("Change the account manager (for example if Anna does not come back)"):
            st.caption("The new account manager becomes responsible for this customer's knowledge, "
                       "including the drafts that are not confirmed yet. Confirmed knowledge stays as it is.")
            new_mgr = st.text_input("New account manager", "Mikko" if acct["account_manager"] != "Mikko" else "",
                                    key="new_mgr")
            if st.button(f"Make {new_mgr or '…'} the account manager", key="transfer_btn",
                         disabled=not new_mgr.strip() or new_mgr.strip() == acct["account_manager"]):
                rules_store.transfer_account(acct["customer_id"], new_mgr, acct["account_manager"])
                clear_results()
                st.rerun()
        st.subheader("What happened while you were away")
        st.caption("Everything the covering specialist confirmed or corrected, and the knowledge it created. "
                   "Review the new knowledge: keep it, flag it, or remove it.")
        if not log:
            st.info("Nothing handled yet. Confirm or correct a reading in the Interpret tab and it will appear here.")
        else:
            new_ids = [e["rule_id"] for e in log if e.get("rule_id")]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Requests handled", len(log))
            m2.metric("Confirmed", sum(e.get("action") == "confirmed" for e in log))
            m3.metric("Corrected", sum(e.get("action", "") != "confirmed" for e in log))
            m4.metric("Drafts to review", sum(1 for i in dict.fromkeys(new_ids)
                                              if any(r["rule_id"] == i and is_draft(r) for r in rules_store.load_rules())))

            by_id = {r["rule_id"]: r for r in rules_store.load_rules()}
            fresh = [by_id[i] for i in dict.fromkeys(new_ids) if i in by_id and not is_removed(by_id[i])]
            drafts = [r for r in fresh if is_draft(r)]
            others = [r for r in fresh if not is_draft(r)]
            if drafts:
                st.markdown(f"#### Drafts to review ({len(drafts)})")
                if user != owner_of(drafts[0]):
                    st.info(f"Switch the sidebar to {owner_of(drafts[0])} to confirm, edit or reject these drafts.")
                for r in drafts:
                    with st.container(border=True):
                        st.markdown(f"**Draft {r['rule_id']}** by {r.get('taught_by', '')} · created {r.get('created', '')}")
                        st.caption(f"Source: {r.get('learned_from', '')}")
                        can_review = user == owner_of(r)
                        if can_review and r.get("taught_by") == user:
                            st.caption("You wrote this draft before you became the account manager. "
                                       "Confirm it only if you have checked it with the customer.")
                        text = st.text_area("Knowledge (edit if needed)", r["text"], key=f"draft_text_{r['rule_id']}",
                                            disabled=not can_review)
                        c1, c2 = st.columns(2)
                        if c1.button("Confirm", key=f"draft_ok_{r['rule_id']}", type="primary", disabled=not can_review):
                            rules_store.confirm_draft(r["rule_id"], confirmed_by=user, new_text=text)
                            clear_results()
                            st.rerun()
                        if c2.button("Reject", key=f"draft_no_{r['rule_id']}", disabled=not can_review,
                                     help="Not used any more. It can be restored in the Knowledge learned tab."):
                            rules_store.delete_rule(r["rule_id"])
                            clear_results()
                            st.rerun()
            if others:
                st.markdown("#### Knowledge already confirmed")
                for r in others:
                    rule_card(r, removable=True, key_prefix="catchup_")

            st.markdown("#### Requests handled (newest first)")
            for e in reversed(log):
                with st.container(border=True):
                    when = e.get("time", "").replace("T", " ")[:16]
                    label = ACTION_LABEL.get(e.get("action", ""), e.get("action", ""))
                    st.markdown(f"**{label}** · {when} · request #{e.get('request_id', '')} from {e.get('sender', '')}")
                    st.markdown(f"“{e.get('message', '')}”")
                    st.caption(f"Assistant's reading: {e.get('reading', '')}")
                    if e.get("correction"):
                        st.markdown(f"**What the customer meant:** {e['correction']}")
                    if e.get("rule_id"):
                        st.markdown(f"💡 New knowledge: **{e['rule_id']}**")


# ---- tab 5: handover before a holiday ---------------------------------------------
for key in ("ho_props", "ho_questions", "ho_saved"):
    SS.setdefault(key, None)


def handover_review(source: str) -> None:
    """Shows proposed knowledge items; Anna keeps, edits or drops each, then saves them."""
    props = SS.ho_props
    if not props or props["source"] != source:
        return
    st.markdown("**Proposed knowledge** (edit, untick what you do not want, then save)")
    keep = []
    for i, item in enumerate(props["items"]):
        with st.container(border=True):
            on = st.checkbox("Keep", value=True, key=f"ho_keep_{source}_{i}")
            text = st.text_area("Knowledge", item["text"], key=f"ho_text_{source}_{i}", label_visibility="collapsed")
            if on and text.strip():
                keep.append({"text": text, "line": item["line"]})
    if st.button(f"Save {len(keep)} item(s) as Anna's knowledge", type="primary", key=f"ho_save_{source}",
                 disabled=not keep):
        ids = [rules_store.add_rule(props["customer_id"], k["text"], k["line"],
                                    learned_from=f"Handover before holiday: {source}",
                                    taught_by=props["owner"], status="approved")["rule_id"] for k in keep]
        SS.ho_props = None
        SS.ho_saved = f"Saved {', '.join(ids)}. They are confirmed knowledge, used from the next request."
        clear_results()
        st.rerun()


if tab_handover is not None:
    with tab_handover:
        ho_customer = interpreter.load_customer(interpreter.list_customers()[0])
        owner = ho_customer["account_manager"]
        st.subheader(f"{owner} hands over {ho_customer['name']} before her holiday")
        st.caption("Three short steps, about 15 minutes. Everything saved here is Anna's own, confirmed knowledge. "
                   "It is what the covering colleague starts with, before any request arrives.")
        if user != owner:
            st.info(f"The handover is done by {owner}. Switch the sidebar to {owner} to save knowledge here.")
        if SS.ho_saved:
            st.success(SS.ho_saved)
        can_save = user == owner

        st.markdown("#### Step 1 · In Anna's own words")
        notes = st.text_area("The most important things to know about this customer, and how to handle them",
                             key="ho_notes", height=150,
                             placeholder="e.g. Teemu calls Line 4 'the bakery line'. Never offer IP20 drives: "
                                         "they have washdown areas. Sari needs a PO number on every quote.")
        if st.button("Turn my notes into knowledge items", key="ho_notes_btn", disabled=not (can_save and notes.strip())):
            with st.spinner("Splitting the notes into knowledge items..."):
                SS.ho_props = {"source": "Anna's notes", "customer_id": ho_customer["customer_id"], "owner": owner,
                               "items": rules_store.extract_knowledge(ho_customer, notes)}
        handover_review("Anna's notes")

        st.markdown("#### Step 2 · Mikko's questions")
        st.caption("Mikko asks what he is unsure about. Anna answers.")
        mq = st.text_input("Mikko's question", key="ho_mq",
                           placeholder="e.g. What does Teemu mean when he writes 'the usual'?")
        ma = st.text_area("Anna's answer", key="ho_ma")
        if st.button("Turn the answer into knowledge", key="ho_m_btn", disabled=not (can_save and mq.strip() and ma.strip())):
            with st.spinner("Turning the answer into knowledge..."):
                SS.ho_props = {"source": "Mikko's question", "customer_id": ho_customer["customer_id"], "owner": owner,
                               "items": rules_store.extract_knowledge(ho_customer, f"Question: {mq}\nAnswer: {ma}")}
        handover_review("Mikko's question")

        st.markdown("#### Step 3 · The assistant's questions")
        st.caption("The assistant reads the customer data and the knowledge captured so far, and asks about what is still missing.")
        if st.button("Ask me what is still missing", key="ho_q_btn"):
            with st.spinner("Looking for gaps in the customer data..."):
                ctx = interpreter._customer_text(ho_customer, "")
                SS.ho_questions = rules_store.suggest_questions(ho_customer, ctx)
        if SS.ho_questions:
            answers = []
            for i, q in enumerate(SS.ho_questions):
                a = st.text_area(q, key=f"ho_qa_{i}")
                if a.strip():
                    answers.append(f"Question: {q}\nAnswer: {a}")
            if st.button("Turn my answers into knowledge", key="ho_qa_btn", disabled=not (can_save and answers)):
                with st.spinner("Turning the answers into knowledge..."):
                    SS.ho_props = {"source": "the assistant's questions", "customer_id": ho_customer["customer_id"],
                                   "owner": owner, "items": rules_store.extract_knowledge(ho_customer, "\n\n".join(answers))}
        handover_review("the assistant's questions")

