# Customer Request Interpreter

A prototype assistant that helps B2B account teams understand vague customer requests.

In long customer relationships, customers often write less than they mean ("same as before but a bit
bigger", "the bakery line drive is acting up again"). Only a specialist who knows the customer can decode
such a message. This prototype reads the request together with the customer's context, proposes what the
customer most likely means, and shows the evidence so a person can verify it. When a specialist corrects
a reading, the correction becomes reusable customer knowledge for the next request.

This project was made as part of [Demola](https://www.demola.net) (Demola Oulu, autumn 2026).
All companies, people and data in this repository are fictional.

## How it works

1. **Interpret.** A local language model reads the message with the customer's installed base, order
   history (each entry tagged with its source: ERP, email or call note) and learned knowledge. It decides
   which machine the customer means and whether they want the same, a higher or a lower power rating.
   Plain code then resolves the exact part from the catalogue.
2. **Verify.** The app shows the reading, its evidence, what is uncertain and one question to ask the
   customer. A confidence score is calculated in code from checkable evidence, not by the model
   (see [docs/confidence.md](docs/confidence.md)). The specialist confirms, picks an alternative or
   corrects the reading.
3. **Learn.** Customer knowledge is captured at two moments:
   - **Before a holiday**, the account manager hands the customer over: first her own notes in free form,
     then answers to the covering colleague's questions, then answers to questions the assistant asks
     about gaps in the data. This becomes confirmed knowledge.
   - **During the holiday**, a correction by the covering colleague becomes a **draft**. Drafts are used
     straight away but marked as not confirmed, and score lower, so they can never lead to "Proceed" on
     their own. The account manager confirms, edits or rejects them when she returns. If she does not
     return, a new account manager takes over the customer (in the catch-up tab) and reviews the open
     drafts instead.

   Each knowledge item records who taught it, where it came from and when it was last confirmed.

The language model never makes the final decision; a person always does.

## Requirements

- Python 3.9 or newer
- [LM Studio](https://lmstudio.ai) (or another OpenAI-compatible server) with a downloaded model.
  The default is `google/gemma-4-e4b` (small and fast); larger models such as `qwen3.8-27b-mlx` also work.

## Quick start

1. In LM Studio, load a model, open the **Developer** tab and start the server
   (default `http://localhost:1234`).
2. In a terminal, in this folder:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python3 try_one.py 7               # one request in the terminal, to check the model answers
streamlit run app.py               # the app, at http://localhost:8501
```

The app has five tabs:

- **Compare**: the same request read without and with learned knowledge.
- **Interpret & verify**: the full confirm or correct workflow.
- **Knowledge learned**: all knowledge items, with their origin and status.
- **Anna's catch-up**: what happened while the account manager was away, and the drafts she reviews.
- **Handover before holiday**: the three-step handover.

Choose who is using the app (Mikko, covering, or Anna, the account manager) at the top of the sidebar.
**Presenter tools** in the sidebar hold the model choice, the knowledge switch for the Interpret tab
and the tabs to show: Compare, catch-up and handover are hidden at start and can be switched on there. For a demo without a live model,
save readings while the model runs (**Save this reading as the backup**) and switch on
**Use saved results**: a saved reading is then shown for the same request and the same knowledge.

## Configuration

Settings live in `config.py` and can be overridden with environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `LLM_MODEL` | `google/gemma-4-e4b` | Model name exactly as LM Studio shows it |
| `LLM_BASE_URL` | `http://localhost:1234/v1` | OpenAI-compatible server address |
| `LLM_TEMPERATURE` | `0` | Sampling temperature |
| `LLM_MAX_TOKENS` | `4000` | Maximum length of one model answer |
| `LLM_TIMEOUT` | `300` | Seconds to wait for one model call |

Example: `LLM_MODEL="qwen3.8-27b-mlx" streamlit run app.py`

## Evaluation

`evaluate.py` runs the test requests in `data/test_requests.json` without and with learned knowledge,
compares the chosen part and add-on options with the reference answers, and saves a CSV and a Markdown
table in `results/`.

```bash
python3 evaluate.py                 # all requests, one run each
python3 evaluate.py --repeat 3      # three runs per request, to see how stable the model is
python3 evaluate.py --split heldout # only requests not used to create knowledge items
```

The "with knowledge" condition uses the items currently saved in `data/rules.json`; the results file
lists which ones.

Latest result (29 Nov 2026, `google/gemma-4-e4b`, 3 runs per request, knowledge r001–r007, file
`results/eval_20261129_142536.md`): the right part for 4 of 7 requests without customer knowledge and
6 of 7 with it, identical in all three runs. Every wrong answer was marked Questionable.

## Project structure

| Path | Purpose |
|---|---|
| `app.py` | Streamlit interface |
| `interpreter.py` | Builds the prompt, calls the model, resolves the part in code |
| `scoring.py` | Evidence-based confidence score and bands |
| `rules.py` | Knowledge items (propose, draft, confirm, remove, restore), handover helpers and the interaction log |
| `llm.py` | Client for the OpenAI-compatible server, with JSON handling |
| `config.py` | Model and server settings |
| `evaluate.py`, `try_one.py` | Batch evaluation and a single-request terminal test |
| `data/customers/` | Fictional customer: contacts, installed base, history with sources |
| `data/products.json` | Fictional product catalogue |
| `data/test_requests.json` | Test requests with reference answers (`split`: train or heldout) |
| `data/rules.json` | Learned knowledge items |
| `data/knowledge_seed.json` | Anna's starting knowledge (a copy, used by `rules.reset_all()`) |
| `docs/confidence.md` | How the confidence score is calculated |
| `results/` | Saved evaluation runs |

## Limitations

- Tested on one fictional customer and a small set of requests, so results are indicative only.
- "Like the mixer one but smaller" (request 2) still fails: the model does not start from the
  reference machine. Not yet compared with experienced account specialists.
- Confidence weights are hand-set starting values, not calibrated on real data.
- Relevance is checked with simple rules: a knowledge item counts when its quoted wording (for example
  'the bakery line') appears in the message, and counts against a reading that names a different line.
  Items without quoted wording count when the model cites them.

## About the project

This prototype was developed as part of **Demola**, an innovation programme in which student teams work
on real challenges from partner organisations. Our challenge was *"AI That Understands What a Customer
Actually Means"*: how an AI assistant can use customer context to interpret ambiguous B2B requests,
communicate its interpretation so a person can verify it, and keep the knowledge of experienced account
specialists when they are away or move on.

### Team

- **Mariia Zhivonitko**
- **Shaila Sharmin**
