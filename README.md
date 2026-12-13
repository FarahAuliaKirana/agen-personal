# agen-personal

**A personal Telegram agent that asks before it acts.** It manages my tasks and my money: it turns chats and assignment PDFs into tasks with reminders, and turns chat messages, screenshots and bank statements into a clean ledger in PostgreSQL. Every write waits for a tap, every AI step is measured by an eval, and my personal data is censored on my laptop before any of it reaches a model.

Python · LangGraph · LangChain · Gemini · Groq · PostgreSQL (Supabase) · aiogram · pdfplumber · Langfuse

> The bot talks in Indonesian, because it is built for my own day as a student.

---

## Why I built it

Deadlines and money reach me from everywhere: group chats, lecture announcements, QRIS receipts, bank apps, e-wallets. Most apps need me to type everything by hand, and most "AI assistants" write to my data without asking. I wanted an agent that does the typing for me but **never changes anything until I confirm**, and whose accuracy I can **prove with numbers** instead of a demo.

## Design principle: the model reads, the code decides

The LLM only reads (a chat message, a screenshot, a statement) and fills a strict schema. Everything that has to be right every time is plain code: transaction type, duplicate detection, transfer matching, balance checks, and saving. The database enforces the rules a third time with `CHECK` and foreign key constraints.

## What it does

### Money (K-1 to K-5)

| Feature | How it works |
|---|---|
| **Record by chatting** | "makan nasgor 15rb pake seabank" becomes an expense, confirmed with ✅/❌ before it is saved. Slang amounts work ("gocap", "cepek", "1,5jt"). |
| **Never guesses the account** | If I don't name the account, a deterministic guard rejects the tool call and makes the model ask. It does not rely on the prompt. |
| **Import screenshots and bank statements** | Send one or more screenshots, or an e-statement PDF. Gemini reads every row into a typed schema. Code then decides the type, skips rows already recorded, matches transfers between my own accounts within ±1 day, and compares the resulting balance with the balance on screen. |
| **Privacy: censor before sending** | A PDF statement is never sent to the model. On my laptop, `sensor.py` extracts the text (no OCR), keeps **only transaction rows** (an allowlist, not a blocklist), drops repeated page headers, masks my name, account numbers, ID numbers, emails and phone numbers, then runs a final check. If anything suspicious is left, nothing is sent. The original PDF is deleted from the chat afterwards, and only the censored text is kept for evals. |
| **Direction proven from the balance** | Statement text loses its debit/credit columns, so the code labels each row `[KELUAR]`/`[MASUK]` from how the running balance changed, and overrides the model if it disagrees. A break in the balance chain is reported as a possibly missing transaction. |
| **Quick review** | Unclear rows are asked one at a time with the most used categories as buttons. A note is asked right after the category. After one choice, the bot offers to apply it to every other row from the same shop or person. |
| **Correction memory** | Each category I pick is remembered per shop ("access by kai" → Transport). Next import, it is filled in automatically and marked 🧠. It is only used when all my past choices agree, and multipurpose shops (marketplaces, minimarkets, e-wallets) need 3 consistent choices first. Transfers to people are never remembered. |
| **Fix mistakes by chatting** | "the teras21 one on the 28th should be Makan": the agent searches, shows the transaction, asks to confirm, updates it, and the memory learns from the correction. |
| **Balance and monthly summary** | Read-only tools, sent to the chat as-is so the model cannot rewrite the numbers. |

### Tasks

| Feature | How it works |
|---|---|
| **Add tasks by chatting** | "kuis CV kamis jam 10" becomes a task with an ISO deadline (WIB) and a 2-minute first step. |
| **Read assignment PDFs and announcements** | Structured extraction: title, course, deadline, deliverable, grading criteria, 3–7 concrete steps, questions to ask the lecturer. |
| **Reminders that don't give up** | The day before and 1 hour before, asked again every 15 minutes up to 3 times, with quiet hours from 23:00 to 05:00. |
| **Focus check-in** | 25 minutes after I tap Start, the bot checks in and saves a progress note. |
| **Explain X posts** | Summary, key points, an analogy and a glossary, saved to a browsable history. |

## Evaluation

Run from the project folder. Every eval separates **infrastructure errors** (timeouts, quota) from **wrong answers**, so a model is not punished for a rate limit.

### Chat agent: `uv run python -m eval.eval_chat [model ...]`

30 hand-written Indonesian messages (`eval/kasus_chat.jsonl`), including slang amounts, missing accounts, transfers and debts. The whole system is tested (prompt + tools + account guard). Write tools stop at the confirmation, so nothing is saved.

| Model | All fields right | Category | Errors | Median latency |
|---|---|---|---|---|
| Gemini 3.1 Flash-Lite | **30/30** | 19/19 | 0 | 1.1 s |
| Qwen3-27B on Groq | 18/30 | 11/15 | 2 | 0.8 s |

Groq is 3× faster but often asks for information it already has, leaves required fields empty, or flips the direction of a debt. This is why it is only the fallback. (Single runs. Flash-Lite scored 28/30 on its first run because of 2 server timeouts.)

### Statement import: `uv run python -m eval.eval_mutasi [--memori] [model ...]`

Every import I save becomes a test case automatically: the censored input, the model's reading, and my corrected rows as the answer key. These stay in `eval_data/` (git-ignored). Only the numbers below are committed.

| One real bank statement, 102 rows | Result |
|---|---|
| Rows read | 102/102, 0 invented |
| Transaction type right | 69/69 |
| Category questions, no memory | 38 asked, 0 wrong |
| Category questions, **with memory** | **32 asked, 0 wrong** |

The memory eval replays imports in time order: a row dated *d* may only use choices made for rows before *d*, so the answer never leaks into the memory.

## How the agent works

```mermaid
graph TD
    START([start]) --> LLM[panggil_llm]
    LLM -->|no tool call| END([end])
    LLM -->|tool call| K{konfirmasi}
    K -->|read-only tool| T[jalankan_tool]
    K -->|account not named| LLM
    K -->|write tool: interrupt| U((user taps a button))
    U -->|yes| T
    U -->|no| END
    T --> LLM
```

- **Memory survives restarts.** State is stored by `AsyncPostgresSaver`, one thread per chat. An unfinished run resumes from its checkpoint, and a pending confirmation is sent again.
- **One message at a time.** An `asyncio.Lock` prevents duplicate writes.
- **History is capped** at the last 30 messages.
- **Prompt injection.** Posts, documents and statements are wrapped and treated as data.

### Model fallback with a circuit breaker

The agent tries `gemini-3.1-flash-lite`, then a Groq model (optional), then `gemini-3.8-flash`. A failing model is rested before it is tried again: 1 hour for a used-up daily quota, 1 minute for a per-minute quota (429), 5 minutes for 503. If every model fails, the user gets a short apology instead of a crash. With `LANGFUSE_SECRET_KEY` set, every run is traced in Langfuse.

## Project structure

| Path | Responsibility |
|---|---|
| `main.py` | Telegram handlers, import review flow, PDF and announcement intake, reminder worker |
| `asisten.py` | LangGraph agent: tools, confirmation node, account guard, model fallback |
| `keuangan.py` | Ledger queries: record, balance, monthly summary, search, category correction |
| `mutasi.py` | Statement reading schema, type rules, duplicate and transfer matching, correction memory |
| `sensor.py` | Local PDF censoring and balance-based direction labels |
| `dokumen.py` | Structured extraction of assignment details |
| `db.py` | Task and reminder queries |
| `eval/` | Chat and import evals, test cases, committed result summaries |
| `sql/` | Database schema |

## Running it

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and PostgreSQL (I use Supabase).

```bash
uv sync
cp .env.example .env          # then fill in the values
psql "$DATABASE_URL" -f sql/001_tugas.sql -f sql/002_keuangan.sql \
     -f sql/003_memori_kategori.sql -f sql/004_contoh_akun_kategori.sql
uv run main.py
```

`004_contoh_akun_kategori.sql` is an example: edit the accounts and categories to match your own. The LangGraph checkpoint tables are created on start.

To check what would be sent to the model for a statement, without sending anything:

```bash
uv run python -m sensor path/to/statement.pdf --buangan
```

| Variable | Required | Purpose |
|---|---|---|
| `BOT_TOKEN` | yes | Telegram bot token from @BotFather |
| `OWNER_CHAT_ID` | yes | The only chat the bot will answer |
| `GEMINI_API_KEY` | yes | Gemini API key |
| `DATABASE_URL` | yes | PostgreSQL connection string |
| `NAMA_PEMILIK` | yes, for imports | Account holder's full name, used to recognise own transfers and to censor statements |
| `GEMINI_MODEL`, `DOKUMEN_MODEL`, `MUTASI_MODEL` | no | Models for the X explainer, documents, and statements |
| `GROQ_API_KEY`, `GROQ_MODEL` | no | Adds Groq as a fallback model |
| `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_BASE_URL` | no | Tracing |

## Limits and what's next

- **Single user by design.** Every handler is filtered to `OWNER_CHAT_ID`. A multi-user version would need a user column on every table, row-level security and onboarding.
- **Small eval sets.** 30 chat cases and one month of statements, each model run once. The import eval grows with every month I import.
- **The model never guessed a category on statements.** The prompt tells it not to guess, so every shop it hadn't seen became a question. Letting it guess with a confidence score, measured with the same eval, is the next experiment.
- **Screenshots are not censored automatically.** Only PDFs are. For screenshots I crop to the transaction list.
- **Next:** an analysis agent with read-only SQL tools (K-6), then a one-way sync to Google Sheets and deployment (K-7).
