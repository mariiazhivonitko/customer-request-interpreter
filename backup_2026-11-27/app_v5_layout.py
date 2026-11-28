"""Streamlit demo: compare (before/after) -> interpret & verify -> rules -> catch-up.

Run:  streamlit run app.py

Both tabs share one stored result per request and condition (with / without rules),
so the Compare tab and the Interpret tab always show the same reading.
"Run again" makes a new model call on purpose.
"""
import json
import re
from pathlib import Path

import streamlit as st

import config
import interpreter
import llm
import rules as rules_store
import scoring

st.set_page_config(page_title="Customer Request Interpreter", layout="wide", initial_sidebar_state="collapsed")

SAVED_FILE = Path(__file__).parent / "data" / "saved_results.json"
STATE_LABEL = {"active": "🟢 active", "fading": "🟡 fading", "flagged": "🟠 flagged", "inactive": "⚪ inactive"}

SS = st.session_state
for key, default in [("cache", {}), ("result", None), ("result_from_cache", False), ("request", None),
                     ("proposal", None), ("note", None), ("cmp_id", None),
                     ("opt_model", config.DEFAULT_MODEL), ("opt_use_saved", False), ("opt_use_rules", True)]:
    SS.setdefault(key, default)

ADMIN = False  # "Presenter tools" switch in the sidebar; set below


# ---- shared results ---------------------------------------------------------
def load_saved() -> dict:
    if SAVED_FILE.exists() and SAVED_FILE.read_text(encoding="utf-8").strip():
        return json.loads(SAVED_FILE.read_text(encoding="utf-8"))
    return {}


def save_saved(data: dict) -> None:
    SAVED_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cache_key(req: dict, use_rules: bool) -> str:
    return f"{config.MODEL}|{req['id']}|{req['text']}|{'rules' if use_rules else 'no_rules'}"


def get_result(req: dict, use_rules: bool, fresh: bool = False):
    """Returns (result, came_from_store). Calls the model only when needed."""
    key = cache_key(req, use_rules)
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


def rule_card(rule: dict, removable: bool = False) -> None:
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
        if removable:
            c1, c2 = st.columns(2)
            if state == "flagged":
                if c1.button("Mark reviewed", key=f"rev_{rule['rule_id']}"):
                    rules_store.set_status(rule["rule_id"], "approved")
                    st.rerun()
            elif c1.button("Flag for review", key=f"flag_{rule['rule_id']}"):
                rules_store.set_status(rule["rule_id"], "flagged")
                st.rerun()
            if c2.button("Remove", key=f"del_{rule['rule_id']}"):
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
            f"{r.get('taught_by', 'a specialist')}: “{r['text']}”" for r in used))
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
        with st.expander(f"Other possible readings ({len(interps) - 1})"):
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
    user = st.text_input("Specialist on duty", "Mikko", help="Shown as the person who added new knowledge.")
    st.caption(f"Learned rules: {len(rules_store.load_rules())}")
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
        SS.opt_use_rules = st.toggle("Use learned knowledge (tab 2)", value=SS.opt_use_rules,
                                     help="Only affects tab 2. The Compare tab always shows both.")
        st.divider()
        sure = st.checkbox("I want to delete the knowledge added in the demo and the log (Anna's starting knowledge stays)")
        if st.button("Reset knowledge and log", disabled=not sure):
            rules_store.reset_all()
            reset_flow()
            clear_results()
            st.rerun()
    config.MODEL = SS.opt_model
    use_saved = SS.opt_use_saved
    use_rules = SS.opt_use_rules

# saved runs go into the shared store, so both tabs show them
if use_saved:
    by_id = {r["id"]: r for r in interpreter.load_requests()}
    for rid, pair in load_saved().items():
        r = by_id.get(int(rid))
        if r:
            SS.cache.setdefault(cache_key(r, False), pair["before"])
            SS.cache.setdefault(cache_key(r, True), pair["after"])

st.title("Customer Request Interpreter")
st.caption("Anna is on holiday and Mikko covers her customers. A customer sends a vague request. "
           "Anna's knowledge, captured as learned knowledge, tells Mikko what the customer actually means.")

tab_compare, tab_interpret, tab_rules, tab_catchup = st.tabs(
    ["1. Compare: before / after", "2. Interpret & verify", "3. Knowledge learned", "4. Anna's catch-up"]
)

# ---- tab 1: compare ------------------------------------------------------------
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
            st.caption("Tab 2 shows exactly these readings for the same request. Use 'Run again' for a new model call.")
        if ADMIN and st.button("Save these readings as the backup for the event table"):
            saved = load_saved()
            saved[str(req["id"])] = {"model": config.MODEL, "before": before, "after": after}
            save_saved(saved)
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
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))

    result = SS.result
    if result:
        req = SS.request
        st.subheader("How the assistant reads this request")
        n_known = len(rules_store.rules_for_customer(req["customer_id"]))
        if use_rules:
            st.markdown(f":green-background[**✅ With Anna's knowledge**] "
                        f"The assistant used the {n_known} knowledge item(s) the team has taught it about this customer.")
        else:
            st.markdown(":red-background[**❌ Without Anna's knowledge**] "
                        "The assistant only sees the customer data, like a newcomer would.")
        if ADMIN:
            st.caption("Stored reading" if SS.result_from_cache else "New model call")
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
                if c1.button("Approve and save knowledge", type="primary"):
                    rule = rules_store.add_rule(
                        customer_id, rule_text, rule_line,
                        learned_from=f"{prop['action']} on request #{req['id']} ({req['sender']}: \"{req['text']}\")",
                        taught_by=user or "Specialist",
                    )
                    rules_store.log_event(
                        request_id=req["id"], sender=req["sender"], message=req["text"],
                        reading=top["summary"], action=prop["action"],
                        correction=prop["correction"], rule_id=rule["rule_id"],
                    )
                    clear_results()
                    SS.proposal = None
                    SS.note = f"Knowledge {rule['rule_id']} saved. Run a similar request again to see the effect."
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
    if not all_rules:
        st.info("No knowledge yet. Correct an interpretation in tab 2 and approve the proposed knowledge.")
    for r in all_rules:
        rule_card(r, removable=True)

# ---- tab 4: catch-up ----------------------------------------------------------
with tab_catchup:
    st.subheader("Welcome back, Anna")
    log = rules_store.load_log()
    all_rules = rules_store.load_rules()
    to_check = [r for r in all_rules if scoring.rule_state(r) in ("flagged", "fading")]
    if not log:
        st.info("Nothing happened while you were away yet. Handle a request in tab 2.")
    else:
        corrections = [e for e in log if e["action"] != "confirmed"]
        st.markdown(
            f"While you were away, **{len(log)}** request(s) were handled, "
            f"**{len(corrections)}** needed a correction, and **{len(all_rules)}** knowledge item(s) are saved."
        )
        st.markdown("**What happened**")
        for e in log:
            st.markdown(f"- `{e['time']}`  **{e['sender']}**: \"{e['message']}\"  \n  Assistant read it as: {e['reading']}  \n  Outcome: **{e['action']}**"
                        + (f"  \n  Correction: {e['correction']}" if e["correction"] else "")
                        + (f"  \n  New knowledge: `{e['rule_id']}`" if e["rule_id"] else ""))
    if to_check:
        st.markdown(f"**{len(to_check)} knowledge item(s) to check** (manage them in tab 3)")
        for r in to_check:
            st.markdown(f"- `{r['rule_id']}` ({scoring.rule_state(r)}): {r['text']}")
