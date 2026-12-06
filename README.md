# agen-personal

**A personal Telegram agent that asks before it acts.** It turns chats, forwarded announcements and assignment PDFs into tasks, keeps reminding until I respond, and explains AI posts from X so I can save and revisit them.

Python · LangGraph · LangChain · Gemini · Groq · PostgreSQL (Supabase) · aiogram · Langfuse

> The bot talks in Indonesian, because it is built for my own day as a student.

---

## Why I built it

Deadlines reach me from everywhere: group chats, lecture announcements, PDFs on the course site. Most to-do apps need me to type everything in by hand, and most "AI assistants" write to my data without asking. I wanted an agent that does the typing for me but **never changes anything until I tap a button**.

## What it does

| Feature | How it works |
|---|---|
| **Add tasks by chatting** | "kuis CV kamis jam 10" becomes a task with an ISO deadline (WIB) and a 2-minute first step. |
| **Confirm before every write** | Tools that change data (`tambah_tugas`, `selesaikan_tugas`) stop at a LangGraph `interrupt()` and wait for ✅ or ❌. Read-only tools run straight away. |
| **Read assignment PDFs and announcements** | A PDF, a forwarded message or any text over 400 characters is read by Gemini with a structured output schema: title, course, deadline, deliverable, grading criteria, 3–7 concrete steps, and questions to ask the lecturer. |
| **Reminders that don't give up** | Reminders go out the day before and 1 hour before. If I don't answer, the bot asks again every 15 minutes, up to 3 times. Buttons: Start, Snooze 15m, Done. |
| **Quiet hours** | A day-before reminder that falls between 23:00 and 05:00 moves to 22:00. During quiet hours the bot only sends reminders for deadlines less than 24 hours away. |
| **Focus check-in** | After I tap Start, the bot checks in 25 minutes later and saves a short progress note for the next reminder. |
| **Explain X posts** | Send a link to a post on X: the bot fetches the text and images (FxTwitter), explains them with a summary, key points, an analogy and a glossary, and saves the result to a browsable history (`/riwayat`) grouped by category and topic. |

## How the agent works

```mermaid
graph TD
    START([start]) --> LLM[panggil_llm]
    LLM -->|no tool call| END([end])
    LLM -->|tool call| K{konfirmasi}
    K -->|read-only tool| T[jalankan_tool]
    K -->|write tool: interrupt| U((user taps a button))
    U -->|yes| T
    U -->|no| END
    T --> LLM
```

- **Memory survives restarts.** Conversation state is stored by `AsyncPostgresSaver`, one thread per chat. If the bot restarts mid-run, the next message first resumes the unfinished run from its checkpoint. If a confirmation was still waiting, the bot sends it again.
- **One message at a time.** An `asyncio.Lock` makes sure the agent never processes two messages in parallel and creates duplicate tasks.
- **History is capped.** Only the last 30 messages go to the model (`trim_messages`).
- **Prompt injection.** Post and document content is wrapped in tags and treated as data. The prompt tells the model to ignore any instruction inside it.

### Model fallback with a circuit breaker

Free API quotas run out, so the agent tries three models in order:

1. `gemini-3.1-flash-lite`
2. a Groq model (set by `GROQ_MODEL`, optional)
3. `gemini-3.8-flash`

When a model fails, it is **rested** before it is tried again, so the next message doesn't waste time on a model whose quota is gone:

| Error | Rest time |
|---|---|
| Daily quota used up | 1 hour |
| 429 / `RESOURCE_EXHAUSTED` (per-minute quota) | 1 minute |
| 503 / `UNAVAILABLE` | 5 minutes |
| Anything else | 1 minute |

If every model is resting, it tries the one that recovers first. If all fail, the user gets a short apology instead of a crash.

### Observability

When `LANGFUSE_SECRET_KEY` is set, every agent run is traced in Langfuse, with the chat ID as the session.

## Project structure

| File | Responsibility |
|---|---|
| `main.py` | Telegram handlers, X post explainer, PDF and announcement intake, reminder worker (runs every 60 s) |
| `asisten.py` | LangGraph agent: tools, confirmation node, model fallback, reminder schedule and quiet hours |
| `dokumen.py` | Structured extraction of assignment details from a PDF or text |
| `db.py` | PostgreSQL queries (asyncpg) |

## Running it

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and a PostgreSQL database (I use Supabase).

```bash
uv sync
cp .env.example .env   # then fill in the values
uv run main.py
```

| Variable | Required | Purpose |
|---|---|---|
| `BOT_TOKEN` | yes | Telegram bot token from @BotFather |
| `OWNER_CHAT_ID` | yes | The only chat the bot will answer |
| `GEMINI_API_KEY` | yes | Gemini API key |
| `DATABASE_URL` | yes | PostgreSQL connection string |
| `GEMINI_MODEL` | no | Model for the X explainer (default `gemini-3.8-flash`) |
| `DOKUMEN_MODEL` | no | Model for reading documents (default `gemini-3.1-flash-lite`) |
| `GROQ_API_KEY`, `GROQ_MODEL` | no | Adds Groq as the second fallback model |
| `LANGFUSE_SECRET_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_BASE_URL` | no | Tracing |

The LangGraph checkpoint tables are created automatically on start (`checkpointer.setup()`). The app tables (`tasks`, `reminders`, `langkah_tugas`, `inbox`) must already exist; their columns follow the queries in `db.py`.

## Limits and what's next

- **No automated tests or evaluation yet.** The next step is a fixed set of chat messages and PDFs with the expected task, deadline and tool call, scored on every change: tool-call accuracy, deadline accuracy, latency and cost per message.
- **Single user by design.** Every handler is filtered to `OWNER_CHAT_ID`, and the agent lock is global.
- **Relative dates depend on the model.** "Kamis jam 10" is turned into an ISO date by the LLM, which is why every write is confirmed with the parsed date shown first.
- **The `ide:` command** only acknowledges the message for now.
