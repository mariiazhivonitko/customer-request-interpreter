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
3. **Learn.** A correction is turned into a proposed knowledge item. The specialist edits and approves
   it, and it is added to the prompt for later requests from the same customer. Each item records who
   taught it, where it came from and when it was last confirmed.

The language model never makes the final decision; a person always does.

## Requirements

- Python 3.9 or newer
- [LM Studio](https://lmstudio.ai) (or another OpenAI-compatible server) with a downloaded model.
  The default is `qwen3.8-27b-mlx`; smaller models such as `google/gemma-4-e4b` also work and run faster.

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

The app has three tabs:

- **Compare**: the same request read without and with learned knowledge.
- **Interpret & verify**: the full confirm or correct workflow.
- **Knowledge learned**: all knowledge items, with their origin and status.

Model choice, saved results and **Reset knowledge and log** are under **Presenter tools** in the sidebar.

## Configuration

Settings live in `config.py` and can be overridden with environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `LLM_MODEL` | `qwen3.8-27b-mlx` | Model name exactly as LM Studio shows it |
| `LLM_BASE_URL` | `http://localhost:1234/v1` | OpenAI-compatible server address |
| `LLM_TEMPERATURE` | `0` | Sampling temperature |
| `LLM_MAX_TOKENS` | `4000` | Maximum length of one model answer |
| `LLM_TIMEOUT` | `300` | Seconds to wait for one model call |

Example: `LLM_MODEL="google/gemma-4-e4b" streamlit run app.py`

## Evaluation

`evaluate.py` runs the test requests in `data/test_requests.json` without and with learned knowledge,
compares the chosen part and add-on options with the reference answers, and saves a CSV and a Markdown
table in `results/`.

```bash
python3 evaluate.py                 # all requests, one run each
python3 evaluate.py --repeat 3      # three runs per request, to see how stable the model is
python3 evaluate.py --split heldout # only requests not used to create knowledge items
```

The "with knowledge" condition uses the items currently saved in `data/rules.json`.

## Project structure

| Path | Purpose |
|---|---|
| `app.py` | Streamlit interface |
| `interpreter.py` | Builds the prompt, calls the model, resolves the part in code |
| `scoring.py` | Evidence-based confidence score and bands |
| `rules.py` | Knowledge items (propose, save, confirm, remove, restore) and the interaction log |
| `llm.py` | Client for the OpenAI-compatible server, with JSON handling |
| `config.py` | Model and server settings |
| `evaluate.py`, `try_one.py` | Batch evaluation and a single-request terminal test |
| `data/customers/` | Fictional customer: contacts, installed base, history with sources |
| `data/products.json` | Fictional product catalogue |
| `data/test_requests.json` | Test requests with reference answers (`split`: train or heldout) |
| `data/rules.json` | Learned knowledge items |
| `data/knowledge_seed.json` | Starting knowledge restored by **Reset knowledge and log** |
| `docs/confidence.md` | How the confidence score is calculated |
| `results/` | Saved evaluation runs |

## Limitations

- Tested on one fictional customer and a small set of requests, so results are indicative only.
- Confidence weights are hand-set starting values, not calibrated on real data.
- The code checks that a cited knowledge item exists, not that it applies to the request.

## About the project

This prototype was developed as part of **Demola**, an innovation programme in which student teams work
on real challenges from partner organisations. Our challenge was *"AI That Understands What a Customer
Actually Means"*: how an AI assistant can use customer context to interpret ambiguous B2B requests,
communicate its interpretation so a person can verify it, and keep the knowledge of experienced account
specialists when they are away or move on.

### Team

- **Mariia Zhivonitko**
- **Shaila Sharmin**
