# Plan: let a language model drive Summit

Status: **phases 0 to 3 done; phases 4 and 5 planned.** User request and decisions of 2026-12-16
(see *Decisions*). The outcomes of phases 0 to 3 are in *Current state* in `AGENTS.md`; the
sections below
still describe the whole design, since later phases build on it. When a phase lands, move
its outcome to *Current state* in `AGENTS.md` and delete it here.

How phase 0 was built, where it differs from the text below:

- `extract` waits for the extraction (up to `timeout_seconds`) when nothing limits a
  call (the CLI); phase 1 added the job pattern for MCP.
- `convert` writes `<name>.report.json` per document (several inputs share `--out`), and
  `--default-settings` starts from Summit's defaults instead of a copy of the user's.
- A plain table (an imported CSV) becomes a one-sheet generic bundle on the first tool
  edit, as **Make Summit packing list** already does, so ✓ marks have a place to live;
  undo returns the plain table.
- Provenance lives in the bundle's `sheet_provenance` grid (moved by `sheet_remap` with
  sources and marks); the per-document log is `MainWindow.ai_log`, saved in the project
  state under `ai_log`.
- Cells written by a tool keep their PDF source, so a person can still click through to
  the spot on the page they were read from.

How phase 1 was built, where it differs from the text below:

- The MCP server speaks the legacy-era revisions (2024-11-05 to 2025-11-25, with
  `initialize`). Revision 2026-07-28 (stateless, `server/discover`, multi round-trip
  requests) appeared after this plan; its clients probe with `server/discover` and fall
  back on the plain "Method not found" reply, as Claude Code does since 2.1.292.
  Supporting the modern era is a later item.
- Jobs: a call waits up to `--call-seconds` (default 45). `wait_for_job` is a read tool;
  cancelling a call stops the work it started, cancelling `wait_for_job` only stops the
  waiting. While a job runs, only read tools and `cancel_job` run.
- `view_pages` shows at most 4 pages a call, as JPEGs of at most 1.15 megapixels, with the
  page's text layer (not Summit's OCR words). Before extraction (and after
  `arrange_pages`) it shows the staged plan, then the PDF the tables were read from.
  `view_region` takes a cell, or a page and a box in fractions of the page.
- The core set for small models has 9 tools: the 8 of phase 0 plus `view_region`
  (`open_document` stays in).
- Elicitation asks only before replacing a file; Summit's own questions keep their
  automation answers. `--no-pack-drafts` waits for phase 4.
- Server prompts: *Check flagged cells against the PDF*, *Convert a document*, *Make the
  Summit packing list*.
- The relaunch risk (see *Risks*) is fixed: on Windows a managed-venv relaunch for a CLI
  command runs as a child that the first process waits for.
- Not yet done from *Done when*: runs inside Claude Code, Claude Desktop and Codex. The
  official MCP TypeScript SDK client (as Claude Code connects) and MCP Inspector's CLI
  drove every tool on a reference scan instead.

How phase 2 was built, where it differs from the text below:

- Modes are named on the command line as `--mode autopilot` (the default there) and
  `--mode propose` for *Ask before changes*. In `propose` the changes are stored in the
  project as pending proposals (`MainWindow.ai_proposals`), which phase 3's panel shows as
  proposal cards; `llm_agent.apply_proposal` makes one its own undo step, and a change that
  would no longer fit the table is refused before it is proposed (a dry run on the snapshot).
- The gate asks about two kinds today, `write` and `discard` (plus `overwrite`): the pack
  and preference tools it would also ask about do not exist until phase 4.
- `--tools core` (9 tools) or `all`; `auto` picks core for a `json-text` model and all for a
  model with native tool calls. A provider that answers "this model does not support tools"
  is wrapped in `JsonText` mid-run and the run carries on.
- The eval harness is `tools/ai_eval.py`, with the Olympic slip's truth built in. It scores
  fixed / broke / left against truth read off the page, counts changes without a ✓ mark as a
  hard-rule failure, and reports tool errors, tokens and time per provider and model.
- Not yet done from *Done when*: the scripted task has only been run against scripted and
  fake providers (101 tests, no network). The three real models — an OpenAI model, a Claude
  model and a local Ollama vision model — still have to be run through `tools/ai_eval.py`
  on a machine with those models.

How phase 3 was built, where it differs from the text below:

- The pane is a fourth `main_splitter` pane (like the source PDF), not a dock, and its
  toggle sits in the document header, so it is there on every step. The panel itself is
  built the first time it is wanted, so starting Summit costs nothing.
- The run's changes are one undo step, so the summary offers **Undo run**; a per-change
  **Revert** needs a snapshot a change, which the collapsed undo step does not keep. In
  *Ask before changes* each applied proposal is its own undo step, which is the per-change
  revert in practice.
- `update_plan`'s checklist shows above the transcript in both modes.
- A proposal the person applies or rejects is reported back to the model at its next step.
- Still to come in the panel: a token-per-turn meter beyond the status line, recipes
  (`*.summit-recipe.json`) and the MCP config writer (**Connect an agent app…** shows the
  settings; it does not write the client's file yet).
- Not yet done from *Done when*: the manual *Autopilot* run with Ollama. The offscreen GUI
  tests with a scripted provider pass (`tests/test_llm_panel.py`, 29 tests).

## Goal

A language model can operate Summit the way a person does: open a document, extract it
with the right pack, inspect the result, fix and reshape tables, make the Summit packing
list and export. It can do this:

- **inside Summit**, from an Assistant panel that talks to a model;
- **from outside**, from any agent app that speaks MCP, or from a script calling Summit's CLI;
- **unattended**, over one document or a batch.

It must work with OpenAI (ChatGPT models), Anthropic (Claude), Ollama, and anything that
speaks the OpenAI-compatible API.

There are two modes. In **Ask before changes**, the AI reads and runs freely but proposes
every change. In **Autopilot**, the AI just goes, like xibe, the terminal coding agent: it
plans, acts, checks its work and carries on until the task is done. By default the AI sees
the whole PDF, every page as an image, not only the extracted tables.

How each product connects:

| Product | Summit's own assistant | An agent app drives Summit (MCP) |
|---|---|---|
| ChatGPT / OpenAI | OpenAI API key, or Sign in with ChatGPT (Codex backend) | Codex CLI, or Codex in the ChatGPT desktop app (local, uses the ChatGPT sign-in). ChatGPT on the web reaches only remote servers: Plugins → Add custom MCP server through OpenAI's Secure MCP Tunnel, depending on plan |
| Claude | Anthropic API key | Claude Desktop, Claude Code (local, use the Claude sign-in) |
| Ollama | Local URL, no key; nothing leaves the machine | MCP-capable clients that run Ollama models |
| LM Studio, llama.cpp, vLLM, LocalAI, Jan | OpenAI-compatible local URL | LM Studio and other hosts of MCP servers |
| OpenRouter, Gemini, Mistral, Groq, DeepSeek, xAI, Azure OpenAI, … | OpenAI-compatible URL and key | Cursor, VS Code, Windsurf, Goose, … |

ChatGPT Plus and Claude Pro subscriptions do not include API access. Those users connect
their agent app to Summit's MCP server instead of pasting a key.

## Ground rules (from the hard rules in AGENTS.md)

1. **One tool layer, three front ends.** The Assistant panel, the MCP server and the CLI call
   one tool registry, so behaviour, permissions and tests are shared.
2. **The model edits through the user's code paths.** Sheet changes go through
   `MainWindow.commit_sheet_change` (never `set_rows` on an extraction). Exports go through
   `_export_selection()` and `export_tables.plan`, and packing lists through `apply_profile`.
   Sources, ✓ marks, row types and formulas then move exactly as they do for a person.
3. **Local first; cloud only by consent** (approved, shipped in phase 2). OCR and extraction
   stay local. Document content goes to a cloud model only after the user picks a cloud
   provider and confirms what will be sent (`llm_providers.CLOUD_SENDS`; the CLI needs
   `--send-to-cloud`). Local providers send nothing off the machine. Hard rule 2 and the
   README's privacy line now say so.
4. **The model never silently changes a value** (hard rule 4). In both modes, every cell it
   writes gets a ✓ mark and provenance (`{'by': 'assistant', 'model', 'evidence', 'reason',
   'previous'}`, like `reocr_previous`). It cannot clear ✓ marks; only a person verifies.
   Evidence for a corrected OCR value is the model's reading of the page image, a Tesseract
   re-read (`guidedocr.reread_cells`) or printed totals that reconcile. In *Ask before
   changes* a correction is a proposal; in *Autopilot* it is applied, marked, with the
   previous value one click away. A value the model cannot read stays blank with a review
   reason; it is never guessed.
5. **Inputs are never modified** (hard rule 1). File tools write new files inside allowed
   folders. They never write over an input, and overwrite an output only when asked.
6. **No code, shell or network tools.** Packs stay data (hard rule 3). The model may draft
   pack JSON in a drafts folder, validate and test it, and try it on the open document
   (approved, cloud models included). Installing, enabling or removing a pack changes Summit
   for every document, so that asks in both modes.
7. **Everything is undoable and logged.** Each applied proposal is one undo step, and so is
   each Autopilot run. A per-document audit log (`ai_log` in the project state) records every
   tool call and change.
8. **The AI sees the whole PDF by default** (approved): every page as an image with its
   text, not only the extracted tables. See *What the AI sees*.

## Architecture

```
 Assistant panel (GUI)      MCP server (stdio)       CLI: convert / tool / agent
          │                        │                          │
          └────────────┬───────────┴──────────────────────────┘
               automation_tools.py    registry: name, JSON schema, permission class, handler
                       │
               automation_session.py  GuiSession       (the live MainWindow)
                       │              HeadlessSession  (offscreen MainWindow, non-interactive)
   existing: pdftotable, packengine, contentpacks, sheet_ops, sheet_remap, export_tables,
             packinglist, guidedocr, savefile; new: exporters, page_images, pack_drafts

 llm_agent.py      loop: messages ↔ model ↔ tool calls (limits, permissions, transcript)
 llm_providers.py  openai-compatible | anthropic | ollama | json-text fallback
```

The session drives the real `MainWindow`, either visible or offscreen
(`QT_QPA_PLATFORM=offscreen`, as the GUI tests do). It does not use a new Qt-free document
model, because `gui.py` keeps document state partly in widgets: per-cell sources live in table
items until `_sync_sheet`. Commit, undo, formula and linked-cell behaviour also live there.
Driving the same window gives one implementation of every behaviour. Pure code moves out
where the headless path needs it, starting with the export writers. A Qt-free core can follow
later without changing the tool surface.

New modules go flat in `src/` and into `py-modules`, which also feeds the PyInstaller
`hiddenimports`. Names must match `[a-z_]+`, or the source-tarball allow-list
(`src/[a-z_]+\.py`) drops them.

| Module | Role |
|---|---|
| `exporters.py` | Excel, PDF, CSV-zip and JSON writers moved out of `MainWindow` as functions of `(bundle, names, path)`; `MainWindow` keeps thin wrappers |
| `automation_session.py` | `Session` interface; `GuiSession` over a live window; `HeadlessSession`: offscreen app, private settings file, non-interactive prompts |
| `automation_tools.py` | Tool registry, JSON schemas and a small validator (no `jsonschema` dependency), permission classes, handlers, paging and size caps |
| `mcp_server.py` | MCP over stdio (newline-delimited JSON-RPC 2.0); no new dependency |
| `llm_providers.py` | Provider adapters on stdlib `urllib` and SSE; presets, model listing, key lookup |
| `llm_agent.py` | Agent loop shared by the panel and the `agent` command |
| `llm_panel.py` | Assistant panel: mode switch, step checklist, tool and proposal cards, run summary, AI settings and consent dialogs |
| `page_images.py` | Renders the document's pages (after the page plan) and zoomed regions for models, sized per model, ignore regions outlined; cached per document |
| `pack_drafts.py` | Pack drafts folder: write, validate, test, try on the open document, install after asking (phase 4) |
| `automation_cli.py` | `convert`, `tool`, `agent` and `mcp` commands, dispatched by `main.py` before any window opens (like `--summit-extract-worker`) |

## Tools (v1)

Cells are addressed A1-style within a named sheet. Reads are paged (at most about 400 cells
a call). Each result is compact JSON plus a one-line summary, so small local context windows
cope. Long work (extraction) runs as a job: the call waits up to about 45 s, then returns a
job ID for `wait_for_job`, because some MCP clients time out a tool call after about a minute.

| Tool | Does | Class |
|---|---|---|
| `summit_status` | Open document, pages, pack/profile/OCR used, sheets (role, size, ✓ marks), unsaved changes, warnings | read |
| `read_sheet` | Cells of a range; optionally formulas, ✓ marks, row types, sources | read |
| `find_cells` | Text or regex search across sheets | read |
| `list_checks` | ✓-marked cells and why (`guidedocr.scan_flags`), totals that don't reconcile, open review items | read |
| `cell_evidence` | A cell's PDF page and box, OCR text, confidence, alternatives, review notes | read |
| `view_pages` | Page images with their text: every page, or the pages asked for | read |
| `view_region` | A zoomed image of a cell's source box or any page box, up to 400 DPI, for small print and digits | read |
| `update_plan` | The AI's step checklist, shown in the panel (changes nothing in the document) | read |
| `list_packs` | Installed packs and profiles, readable recognition rules, why the open document matched or not | read |
| `open_document` | Open a PDF, CSV or `.summitfc` inside an allowed folder | run |
| `extract` | Extract with pack, profile, recognition, resolution and re-read options (the `CamelotThread` path); returns summary, warnings, checks | run |
| `reread_cells` | Re-OCR cells from their PDF boxes (Tesseract; Florence when enabled); returns proposals and applies nothing | run |
| `wait_for_job`, `cancel_job` | Follow or stop long work | run |
| `arrange_pages` | Reorder, rotate or drop pages in the page plan (step 2); the input file is untouched | edit |
| `edit_cells` | Set values or `=formulas`, with a reason | edit |
| `edit_rows`, `edit_columns` | Insert, delete, move, duplicate, set row types; `sheet_ops` plus origins | edit |
| `subtotals` | Apply, remove or recalculate subtotals | edit |
| `make_packing_list` | `apply_profile` with a sheet and columns, as the dialog does | edit |
| `choose_export_tables` | Tick and order tables (the `export_tables` choice) | edit |
| `undo` | Undo the assistant's last applied change or run | edit |
| `export` | Excel, PDF, CSV zip, JSON, Summit packing-list PDF or Excel, to a new file | write-file |
| `save_project` | Save a `.summitfc` | write-file |

Small local models get a core set: `summit_status`, `read_sheet`, `list_checks`,
`cell_evidence`, `view_region`, `extract`, `edit_cells` and `export`.

Pack drafting (phase 4; approved, cloud models included): `pack_draft_write`,
`pack_validate` (`contentpacks.load_pack`), `pack_test` (`packengine.test_pack`), `pack_try`
(extract the open document with the draft, without installing it) and `pack_install` (asks
in both modes). Drafts live in a folder in Summit's data folder and start from a copy of an
installed pack or from scratch.

Never exposed: shell, network, arbitrary file reads, Python, or settings outside the AI section.

Permissions by mode:

| Class | *Ask before changes* | *Autopilot* | MCP / CLI |
|---|---|---|---|
| read, run | allowed | allowed | allowed |
| edit | proposal card; **Apply** makes it one undo step | applied and marked; the run is one undo step | applied to the session's document; nothing is saved unless a file tool saves it |
| write-file | asks | new files in the output folder; a taken name gets a number instead of being overwritten | new files under the roots or `--out` |
| pack drafts | asks | allowed in the drafts folder | allowed in the drafts folder unless `--no-pack-drafts` |

Some things ask in every mode: installing, enabling or removing a pack, overwriting an
existing file, and changing a preference. Some things are refused in every mode: writing an
input file, writing outside the allowed folders, and anything needing a shell or the
network. Like xibe, *Autopilot* removes the questions, not the boundaries. Over MCP these
questions go through the client's elicitation prompt when it has one; otherwise the call is
refused with the reason. The CLI refuses unless a flag allows it (`--overwrite`,
`--install-packs`).

## Providers

One internal message format (system, user, assistant text, tool calls, tool results), with
one adapter per wire protocol:

| Adapter | Endpoint | Covers |
|---|---|---|
| `openai` | `POST {base}/chat/completions` with `tools`, SSE streaming | OpenAI; Azure OpenAI (its URL and `api-key` header); Gemini's OpenAI endpoint; OpenRouter, Groq, Mistral, DeepSeek, xAI, Together; local LM Studio, llama.cpp (`--jinja`), vLLM, LocalAI, Jan; Ollama `/v1` |
| `anthropic` | `POST /v1/messages`, `tool_use` and `tool_result` blocks, SSE | Claude |
| `ollama` | `POST /api/chat` with `tools` and `options.num_ctx` | Ollama. Native, so Summit can raise the context window: the default is often too small for the tool definitions plus a sheet, and `/v1` cannot change it per request |
| `json-text` | any of the above, without native tools | Models without tool calling: tools described in the system prompt, one JSON action per reply, parsed leniently, one repair retry |

- **Presets** fill the base URL, auth header and model list (`GET /models`, `/api/tags`,
  Anthropic `/v1/models`). **Custom** takes a URL, a key and extra headers: that is the
  "most anything" path.
- **Test connection** checks reachability and whether the model really calls tools. The
  result picks native tools or `json-text`, remembered per model.
- **Stdlib only** (`urllib`, `ssl`, `json`): no SDKs in the installers and no SDK releases
  to track. Retries with backoff on 429 and 5xx (honouring `Retry-After`), timeouts, cancel
  by closing the stream, system proxy settings respected. TLS uses `certifi`'s CA file when
  present, so the portable Linux build works on other distributions.
- **Images:** `openai` sends `image_url` data URLs, `anthropic` image blocks and `ollama` the
  message's `images`. Test connection also checks whether the model accepts images. Each
  preset caps the image size; Claude, for example, scales anything over about 1568 px down,
  so Summit renders to fit.
- **Caching:** the pages sit at the start of the conversation and don't change between
  turns. Anthropic prompt caching (a `cache_control` breakpoint after the pages), OpenAI's
  automatic prefix caching and Ollama's kept context then make later turns cheaper and faster.
- **Keys** come from environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
  `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, …) or the OS keychain through optional `keyring`.
  Otherwise a key is kept for the session only. Keys are never written to QSettings,
  projects, logs or transcripts.
- **Context**: tool results are capped and paged. Older tool results are summarized when a
  conversation nears the model's context window, which is configured per model.

## Agent loop (`llm_agent.py`)

- The system prompt states what Summit is and the rules in the model's terms: never guess an
  OCR value; check a doubtful value against the page (`view_region`), a re-read
  (`reread_cells`) or printed totals; every change is marked for a person to check. Then come
  `summit_status` for the open document and the pages (see *What the AI sees*).
- Each turn streams text. Tool calls are validated against their schema. Read calls may run
  in parallel; edits run in order. Each call passes the permission gate before it runs.
  Errors go back to the model with what to fix.
- A turn stops on a final answer, the step limit, three tool errors in a row, the time limit,
  or **Stop**. Defaults: 20 steps a turn in *Ask before changes*; 200 steps and 30 minutes a
  run in *Autopilot*, with a token budget per document. All are settings.
- In *Autopilot* the model keeps a short checklist with `update_plan`. It ends with a summary:
  what it did, the files it wrote, and what still needs a person (✓ marks, totals that don't
  reconcile).
- Messages the user types during a run reach the model at its next step, so a run can be
  steered without stopping it. Switching modes during a run also takes effect at the next
  step.

## What the AI sees (default: the whole PDF)

- **Whole PDF** (default): every page as Summit will extract it (after the page plan: order,
  rotation, dropped pages), rendered by `page_images.py`, with that page's text (the text
  layer, or Summit's OCR words once extracted). The pages come at the start of the
  conversation, before the tables, from the moment a document is open. They are replaced
  when the page plan changes or the document is rescanned.
- **Pages on request**: only a list of pages; the model calls `view_pages`.
- **Text only**: page text, no images.
- The model zooms in with `view_region` (a cell's source box or any page box, up to 400 DPI),
  because a whole-page image is too coarse for small print and digits.
- Fallbacks, shown in the panel: a model without image input gets *Text only*. Pages that
  would take more than half the model's context window are listed for `view_pages` instead of
  attached.
- Summit sends rendered pages, not the PDF file. The same input then works with every vision
  model, cloud or local, and follows the page plan. The file's metadata, attachments and
  hidden layers are never sent. Ignore regions are outlined and labelled "ignored for
  extraction".
- MCP clients get the same pages through `view_pages`, a few pages per call to stay under
  clients' tool-result limits. The server's instructions tell the model to look at every page
  before it edits, so by default it sees the whole PDF there too.

## In-app assistant (GUI)

- An **Assistant** toggle in the workspace header opens a right-hand panel on every step,
  since the AI also arranges pages and runs extraction. A chip shows the provider and model
  with a **Local** or **Cloud** badge. The transcript streams, and tool calls show as one-line
  collapsible cards ("Read Bundle Data A1:H40").
- **Two modes**, switched in the panel header and remembered (first use: *Ask before
  changes*):
  - *Ask before changes*: the AI reads and runs freely. Each change arrives as a proposal
    card with a before/after table, the evidence and the reason. **Apply** makes it one undo
    step.
  - *Autopilot*: the AI just goes. Its checklist sits at the top of the panel, and each
    action shows as a card while it works. Nothing asks within the boundaries above. The
    run summary lists every change with its own **Revert**, and **Undo run** takes the
    document back to where the run started.
- **Stop** (or Esc) cancels at any time, in either mode. Applied proposals and runs are
  bundle-level undo entries, the form `_restore` already uses for linked fills, so a long
  run doesn't push the user's own edits off the 100-step undo stack.
- *Autopilot* writes into an output folder shown in the panel (default: a `Summit output`
  folder beside the document). Before it replaces a document that has unsaved changes, it
  saves that document there as a new `.summitfc`; nothing is discarded. In *Ask before
  changes* the usual save prompt appears instead.
- The agent loop runs on a worker thread. Each tool call is marshalled to the GUI thread
  (queued signal plus a future), so the window stays responsive. Extraction waits on the
  existing worker signals.
- An edit on another sheet switches the Edit view to that sheet, so the user sees what
  changed. Profile mirrors follow silently, as they do for a person (`linked_cells.mirrors`).
  Other linked cells are reported to the model and change only through an explicit edit.
- Starter prompts: "Check the flagged cells against the PDF", "Why didn't my pack match?",
  "Make the Summit packing list and export it", "Find totals that don't reconcile".
- **Running automatically:** a new automation policy (Ask / Always / Never, the
  `_add_automation_menu` pattern): "After extraction, run an assistant recipe" in the mode
  the recipe names. An example is an *Autopilot* pass that checks every flagged cell against
  the page and lists what still needs a person.
- **Preferences → AI assistant…** holds providers, keys, default model, mode, what the AI
  sees, cloud consent, limits (steps, time, tokens), output folder, pack drafts, and
  **Connect an agent app…**. The last shows, or writes after confirmation, the MCP config for
  Claude Desktop, Claude Code, Codex, Cursor/VS Code and LM Studio.

## External agents (MCP)

- Command: `summit-form-converter mcp [--root DIR]… [--window] [--read-only] [--no-pack-drafts]`.
- Protocol: stdio, newline-delimited JSON-RPC 2.0. It supports `initialize` (version
  negotiation), `tools/list`, `tools/call`, `ping`, cancellation, and progress and logging
  notifications. Reads carry `readOnlyHint`, so ChatGPT and Claude ask only before writes.
  Exports that replace a file carry `destructiveHint`, and every tool carries
  `openWorldHint: false`. Results carry `structuredContent` and a text summary. Server prompts
  ("Review checks", "Make packing list") appear as slash commands in clients that show them.
- Inside Summit an MCP session works like *Autopilot*, within the same boundaries. The
  client's own approval prompts (driven by `readOnlyHint`) are the *Ask* layer.
- The server is hand-written (~300 lines): stdio and tools are all it needs. The official
  `mcp` SDK is MIT but pulls in pydantic, anyio, httpx and starlette, so use it only if
  Streamable HTTP is wanted later.
- The session is headless and offscreen by default. `--window` opens a visible Summit window
  that the agent drives, so the user can watch and take over. Later, an agent could attach to
  an already-open Summit through a per-user local socket (`QLocalServer`, with a token in the
  user's runtime folder).
- File access is limited to the client's MCP roots (when it offers `roots/list`) and the
  `--root` folders. With neither, file tools fail and say how to add a root.
- Headless sessions use a private settings file seeded from the user's settings, so an
  agent never changes saved preferences such as pack choices and policies.
- On Windows, `SummitFormConverter.exe` is built with `console=False` (`summit.spec`) and has
  no usable stdin/stdout. The bundle therefore gains a console twin, `summit-cli.exe`, as a
  second `EXE` in the spec that shares `_internal`, for MCP and the CLI. Linux needs one binary.
- `AUTOMATION.md` (a new user doc) gives copy-paste setup for each client.

## CLI (unattended runs)

- `convert IN… --pack auto --profile ID --recognition auto --resolution auto
  --export xlsx,pdf,packing-list-pdf --out DIR [--project] [--overwrite]` uses no AI. It writes
  the outputs and a `report.json` per document: the pack chosen and why, warnings, ✓ marks
  and the totals check. Exit 0 means clean, 2 done but needs review, 1 failed. This alone
  makes Summit scriptable, including by coding agents through a shell.
- `tool NAME --args JSON [--project P.summitfc] [--save PATH]` calls any tool once and prints
  JSON. Edits are saved only with `--save`, to a new file unless `--overwrite` is given.
- `agent --provider P --model M --task "…" IN… --out DIR [--mode autopilot|propose]
  [--pdf-view whole|on-request|text] [--max-steps N]` is an unattended model run;
  `autopilot` is the default here. It writes the exports, a `.summitfc` with the model's
  changes (✓-marked and logged) for review in the GUI, and `report.json` (transcript, tool
  calls, changes, what still needs a person). With `propose`, changes are stored in the
  project as pending proposals, which the panel shows as proposal cards.
- Recipes are saved task, extraction and export settings (`*.summit-recipe.json`), runnable
  from the CLI and the panel. Later: `convert --watch DIR`.

## Safety

- **Prompt injection:** OCR text is untrusted. Tool results mark document text as data. No
  tool runs a shell, reaches the network or reads arbitrary files. Writes stay inside allowed
  folders and create new files. In *Ask before changes*, writes need approval.
- **Limits:** steps, tool-result size, wall-clock time per turn or run, and tokens per
  document. Everything can be cancelled. The panel shows tokens per turn, since cloud runs
  are metered.
- **Cloud consent:** the dialog names the provider and lists what is sent by default: images
  and text of every page, the tables, sheet names, review notes, pack names and match
  explanations, and pack files when the assistant works on packs. The PDF file itself is
  never uploaded. The same dialog can lower *What the AI sees* to *Pages on request* or
  *Text only*.
- A provider whose base URL isn't on this machine counts as remote. An Ollama on the local
  network gets a lighter warning.
- AI-written cells carry a ✓ mark and provenance, and exports shade ✓ cells unless the
  Export step's *Highlight cells marked ✓* option is off (the `export` tool reports which). The
  audit log is saved with the project and can go into the JSON export.

## Phases

| Phase | Work | Done when | Size |
|---|---|---|---|
| 0 Foundations (no AI) | **Done** (see `AGENTS.md`, *Current state*) | `convert` output matches the GUI's exports on the reference PDFs; tool tests pass headless | L |
| 1 MCP | **Done** except the runs inside Claude Code, Claude Desktop and Codex (see `AGENTS.md`, *Current state*) | Claude Code, Claude Desktop and Codex each look at every page of a reference scan, extract it, fix a flagged cell from a zoomed view or a re-read, and export; MCP Inspector lists and calls every tool | M |
| 2 Models | **Done** except the eval runs against real models (see `AGENTS.md`, *Current state*) | One scripted task passes in both modes with an OpenAI model, a Claude model and a local Ollama vision model in the eval harness | M |
| 3 In-app | **Done** except the manual Ollama run (see `AGENTS.md`, *Current state*) | Offscreen GUI tests with a fake provider pass; a manual *Autopilot* run with Ollama works | L |
| 4 Pack drafting | `pack_drafts.py` and the pack tools | With a reference scan's pack removed, the assistant drafts one whose extraction matches the real pack's expected output and reconciles the printed totals | M |
| 5 Extras | Attach to a running window; Streamable HTTP; a recipe editor; `convert --watch`; "hide from AI" regions | Each lands behind its own setting | per item |

Phases 0 and 1 pay off with no model in Summit at all (scripting, and the agent apps people
already use). They also force the tool layer to be right before any chat UI exists.

## Tests

- **Registry:** every schema is an object schema that OpenAI, Anthropic and MCP all accept
  (names `^[a-z_]{1,64}$`, descriptions present).
- **Session and tools** (headless, offscreen): open the `testsamples` CSV/PDF fixtures. An
  edit adds a ✓ mark and provenance; undo works; exports round-trip. Writes over an input or
  outside the roots are refused.
- **Providers:** recorded SSE fixtures per adapter: text, images, parallel tool calls,
  errors, a 429 retry. Tests never use the network.
- **Agent loop:** a scripted fake provider covers tool-call parsing, `json-text` fallback and
  repair, the permission gate, limits and cancel.
- **MCP:** spawn `python src/main.py mcp` on pipes and test initialize, list, call, cancel,
  progress and malformed input.
- **GUI:** with the fake provider, a proposal card → **Apply** makes one undo step. Consent is
  required before the first cloud request.
- **Autopilot:** nothing asks within the boundaries. Installing a pack, overwriting a file
  and changing a preference still ask. A taken file name gets a number. A document with
  unsaved changes is saved before it is replaced. A steering message reaches the next step.
  **Undo run** restores the starting bundle, and **Revert** undoes one change.
- **Pages:** renders follow the page plan (order, rotation, dropped pages), outline ignore
  regions and respect each preset's size cap. A model without image input falls back to
  text. Pages over the context budget are listed instead of attached.
- **Pack drafts:** a draft is validated and tested in the drafts folder; `pack_try` never
  installs it; `pack_install` asks.
- **Non-interactive guard:** any `QMessageBox`, `QFileDialog` or `exec()` reached in headless
  mode fails the test.
- **Eval harness** `tools/ai_eval.py` (opt-in; needs models or keys): tasks on
  `../sfp-content-packs/reference_pdfs` are scored against truth data, as
  `.agentty/olympic_eval.py` does. It reports per provider and model: correct fixes, wrong
  edits, tool errors, tokens and time. Use it to choose the recommended local model.

## Risks

- **Small local models call tools unreliably.** Mitigations: the core tool set, enums, strict
  validation whose errors say how to fix the call, `json-text` fallback, and a model
  recommendation based on the eval harness.
- **Long OCR runs exceed client timeouts.** Mitigation: the job pattern.
- **A headless window may reach a dialog nobody routed.** Mitigation: the non-interactive guard test.
- **The whole PDF costs tokens.** A page image is roughly 1,000–1,600 tokens on Claude and
  OpenAI models, so a 20-page packet is 20,000–32,000 tokens before any table. Mitigations:
  caching, the context-budget fallback, *Pages on request* for long packets, and the token
  count per turn in the panel.
- **Models misread digits in page images**, local vision models most. Mitigations:
  `view_region` at up to 400 DPI, re-reads and printed totals as cross-checks, and a ✓ mark
  on every value the model writes.
- **An Autopilot run goes wrong or runs away.** Mitigations: step, time and token budgets,
  **Stop**, steering, **Undo run**.
- **A managed venv may relaunch Python.** In a source install with a managed venv,
  `bootstrap()` may relaunch Python. MCP needs the same stdio pipes. On Windows `os.execv`
  starts a new process, which some clients treat as the server exiting. Resolve this before
  phase 1 ships for source installs.

## Decisions (2026-12-16)

1. **Cloud providers: approved.** Hard rule 2 and the README privacy line take the wording
   in ground rule 3 when phase 2 ships.
2. **Two modes:** *Ask before changes*, and *Autopilot*, where the AI just goes, like xibe.
   First use starts in *Ask before changes*; the panel then remembers the last mode.
3. **Pack drafting: approved**, cloud models included. Installing a pack still asks.
4. **Page images: approved.** By default the AI sees the whole PDF. Corrections read from
   images follow ground rule 4: proposals in *Ask before changes*; applied and marked in
   *Autopilot*; never verified by the AI.
