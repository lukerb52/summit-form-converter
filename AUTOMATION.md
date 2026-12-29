# Let an AI agent use Summit

Summit can be driven by an AI agent app (Claude Code, Claude Desktop, Codex,
Cursor, VS Code, LM Studio and other apps that speak the Model Context Protocol,
MCP). The agent opens a document, looks at its pages, extracts the tables, checks
the cells Summit marked for a double-check, corrects misreadings with evidence,
and exports, using the same extraction, review marks and export files as the
Summit window.

Summit has no AI of its own here: the agent app's model does the thinking, and
Summit gives it tools. Summit makes no network connection. The agent app passes
what the tools return (page images, page text, tables) to its model; with a cloud
model, that content leaves your computer, as anything else you show that app does.

Summit can also run a model itself, unattended, with no agent app at all: see
**Summit runs the model itself** below.

For conversion without any AI, use the command line (`convert`, `tool`), described
in the README under **Command line (no window)**.

## The command

The agent app starts Summit's MCP server itself. You give it this command:

| Install | Command |
|---|---|
| Windows installer | `C:\Program Files\Summit Form Converter\summit-cli.exe mcp --root C:\Users\you\Documents\Summit` |
| Linux portable install | `~/.local/bin/summit-form-converter mcp --root ~/Documents/Summit` |
| Arch package | `summit-form-converter mcp --root ~/Documents/Summit` |
| pip / pipx install | `summit-cli mcp --root ~/Documents/Summit` |
| Source checkout | `/path/to/summit_form_converter/run.sh mcp --root ~/Documents/Summit` |

On Windows use `summit-cli.exe`, not `SummitFormConverter.exe`: the window
program has no console, so it cannot talk to the agent app.

Options:

| Option | Effect |
|---|---|
| `--root DIR` | A folder Summit may open documents from and write exports to. Repeat it for more folders. Files outside these folders (and the folders the agent app shares, below) are refused. |
| `--window` | Show the Summit window the agent drives, so you can watch and take over. Closing the window ends the session; if the agent app quits first, the window stays open for you. |
| `--read-only` | The agent may open, look and extract, but not change tables or write files. |
| `--overwrite` | Let the agent replace existing files without asking. Without it Summit asks you (when the app can ask) or refuses. |
| `--call-seconds N` | How long one call waits for an extraction before it hands back a job to wait for (default 45). Keep it below the app's tool timeout. |
| `--default-settings` | Start from Summit's default settings instead of a copy of yours. |

Summit works on a private copy of your settings, so an agent never changes your
saved preferences.

### Folders

Summit reads and writes only inside the `--root` folders and the folders the agent
app shares with it (MCP "roots": Claude Code shares the folder you started it in).
With neither, every file tool fails and says how to add a folder. Summit never
writes over a file it opened, and replaces another existing file only when you
agree or started it with `--overwrite`.

## Set up your app

Replace the command and folder with yours from the table above.

**Claude Code**

```sh
claude mcp add summit -- summit-form-converter mcp --root ~/Documents/Summit
```

Add `--scope user` to use it in every project. In a session, `/mcp` shows whether
Summit is connected, and Summit's prompts appear as `/mcp__summit__…` commands.

**Claude Desktop**: Settings → Developer → Edit Config, then add to
`claude_desktop_config.json` and restart Claude Desktop:

```json
{
  "mcpServers": {
    "summit": {
      "command": "C:\\Program Files\\Summit Form Converter\\summit-cli.exe",
      "args": ["mcp", "--root", "C:\\Users\\you\\Documents\\Summit"]
    }
  }
}
```

**Codex** (CLI, IDE extension, and Codex in the ChatGPT desktop app):

```sh
codex mcp add summit -- summit-form-converter mcp --root ~/Documents/Summit
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.summit]
command = "summit-form-converter"
args = ["mcp", "--root", "/home/you/Documents/Summit"]
tool_timeout_sec = 120
```

**Cursor**: `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{ "mcpServers": { "summit": { "command": "summit-form-converter",
                              "args": ["mcp", "--root", "/home/you/Documents/Summit"] } } }
```

**VS Code** (agent mode): `.vscode/mcp.json` in the workspace:

```json
{ "servers": { "summit": { "type": "stdio", "command": "summit-form-converter",
                           "args": ["mcp", "--root", "/home/you/Documents/Summit"] } } }
```

**LM Studio**: Program → Install → Edit `mcp.json`, with the same `mcpServers`
entry as Cursor. This keeps everything on your computer when the model is local.

**MCP Inspector** (to try the tools by hand):

```sh
npx @modelcontextprotocol/inspector summit-form-converter mcp --root ~/Documents/Summit
```

## What the agent can do

Then ask, for example: *"Convert ~/Documents/Summit/scan.pdf, check the flagged
cells against the PDF and export Excel."*

| Tools | What they do |
|---|---|
| `summit_status`, `read_sheet`, `find_cells` | What is open, and the tables' cells, row types and formulas |
| `view_pages`, `view_region` | Pages as images with their text, and zoomed views (up to 400 DPI) of a cell's spot on the page |
| `view_example` | An example of the result wanted (a PDF's pages, or a workbook's or CSV's tables), for the layout to aim for |
| `list_checks`, `cell_evidence`, `reread_cells` | Cells marked ✓ to double-check and why, where a cell was read, and a fresh OCR reading |
| `open_document`, `arrange_pages`, `extract`, `list_packs` | Open a PDF, CSV or project, fix page order and rotation, extract with a content pack |
| `wait_for_job`, `cancel_job` | Follow or stop an extraction that takes longer than one call |
| `edit_cells`, `edit_rows`, `edit_columns`, `subtotals`, `undo` | Correct and reshape tables |
| `make_packing_list`, `choose_export_tables`, `export`, `save_project` | The Summit packing list, Excel, PDF, CSV and JSON files, and a `.summitfc` project |

Prompts (slash commands in apps that show them): **Check flagged cells against the
PDF**, **Convert a document** and **Make the Summit packing list**.

Rules the agent works under:

- Every cell it writes is marked ✓ for you to double-check, with who wrote it,
  why, the evidence and the value it replaced (Edit step, and `list_checks`). It
  cannot clear ✓ marks; only you can. It is told never to guess a value it cannot
  read.
- Each change is one undo step. Nothing is saved unless it saves or exports; open
  the saved `.summitfc` in Summit to review its work.
- It cannot run programs, reach the network or read files outside the folders.
- Text in documents is treated as data: the agent is told never to follow
  instructions found in a document.

Extraction of a scan can take minutes. When it takes longer than one call may
wait, `extract` returns a job and the agent calls `wait_for_job`; Summit reports
progress meanwhile, and stopping the agent's call stops the extraction.

## Summit runs the model itself

With `agent`, Summit talks to the model and does the work for a whole document or a
batch, with nothing else open:

```
summit-form-converter agent ~/Documents/Summit/scan.pdf --out ~/Documents/Summit/done \
    --provider ollama --model qwen2.5vl:7b \
    --task "Check every cell marked for a double-check against the page, fix what OCR
            misread, and leave anything you cannot read blank with a reason."
```

It opens each document, extracts it as Scan options would, lets the model work
through the same tools, then writes the `--export` files, a `.summitfc` with the
model's work and `<name>.report.json` (what it did, its transcript, what still needs
you). Exit 0 means clean, 2 done but a person should look, 1 failed.

| Option | Effect |
|---|---|
| `--provider`, `--model` | Who runs the model and which one: `ollama`, `lmstudio`, `llamacpp`, `vllm`, `localai` and `jan` are on your machine; `openai`, `anthropic`, `openrouter`, `gemini`, `groq`, `mistral`, `deepseek`, `xai`, `together`, `azure` are cloud services; `custom` takes any OpenAI-compatible address. `--list-models` lists what the provider offers. |
| `--mode propose` | The model's changes are stored as proposals instead of applied; open the saved `.summitfc` in Summit to apply or reject them. The default, `autopilot`, applies them, each marked ✓. |
| `--pdf-view` | What the model sees: every page as an image with its text (`whole`, the default), pages only when it asks (`on-request`), or page text only (`text`). |
| `--send-to-cloud` | Agree that a cloud model receives each document's pages, tables and review notes. Summit lists what it would send and stops without this. |
| `--test` | Is the provider reachable, does the model really call tools, does it read images? Summit remembers the answer for that model. |
| `--store-key` | Keep an API key in the system keychain (needs the optional `keyring` package). Otherwise Summit reads `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and the like, or `--api-key-env NAME`. |
| `--sign-in` | Use your own subscription instead of a key: Summit opens the provider's page in your browser and takes the code back the way that provider gives it — Claude shows a `code#state` to paste, another provider may call back on `localhost`. The token is kept for the session (`--keychain` keeps it in the system keychain; `--paste-code` skips opening a browser on a machine that has none). `--signed-in` says who is signed in and when it runs out; `--sign-out` forgets it; `--auth key|sign-in` says which to use when you have both. |
| `--max-steps`, `--max-minutes`, `--max-tokens` | Budgets per document (default 200 steps, 30 minutes). |
| `--export`, `--out`, `--overwrite`, `--pack`, `--profile`, `--resolution` | As `convert`: what Summit exports, where, and how it extracts first. |

The model works under the same rules as an agent app's: every cell it writes is
marked ✓ with who wrote it, why and the value it replaced; it never clears a mark;
it cannot run programs, reach the network or touch a file outside `--out` and the
documents' folders; and a whole run is one undo step in the saved project. A key is
never written to a project, a report or a log.

**Signing in instead of a key.** Claude Pro and Max can be signed into
(`summit-form-converter agent --provider anthropic --sign-in`): the sign-in happens in
your browser and Claude gives you a code to paste back; Summit never sees your password.
The token is kept for this session, or past it with `--keychain`: in the system keychain
when this machine has one, otherwise in a file only you can read in Summit's own folder
(`ai-sign-in.json`, mode 0600). It refreshes itself and is scrubbed from every error and
log. A signed-in request identifies itself as the client the subscription belongs to, as
Claude requires.
Check what your plan allows before using it for work. A
ChatGPT plan (Plus, Pro, Business, Edu or Enterprise) can be signed into the same way
(`--provider openai --sign-in`): the browser comes back to Summit on
`localhost:1455` by itself, and Summit then speaks the Codex backend's Responses API,
as the Codex CLI does. Use counts against the plan's Codex limits; an OpenAI API key
still goes to the regular API. ChatGPT shows a client only the models its Codex version
knows, so once a day Summit asks GitHub for the latest Codex release and uses that
version (`SUMMIT_CODEX_RELEASES_URL=` turns this off; `SUMMIT_CODEX_CLIENT_VERSION=X.Y.Z`
fixes it). `--list-models` names on stderr any model newer than the Summit release,
which may not integrate fully. Other providers take
a key; a provider of your own can be signed into by adding it to `OAUTH` in
`llm_providers.py`.

A model on your machine sends nothing anywhere. OCR and extraction always run
locally, whichever model you pick.

## Troubleshooting

- **"No folder is open to this session"**: add `--root` with the folder that holds
  your documents.
- **The app shows Summit as connected but lists no tools**: check the app's MCP
  log. Starting takes a few seconds, since Summit loads Qt and its content packs.
- **Images do not reach the model**: some apps pass only text from tools. The
  agent can still read page text, `reread_cells` and the tables.
- **Windows**: the command must be `summit-cli.exe`.

Protocol details for developers: newline-delimited JSON-RPC 2.0 over stdio, MCP
revisions 2024-11-05 to 2025-11-25 with the `initialize` handshake. Clients of
revision 2026-07-28 probe with `server/discover`, get "Method not found" and fall
back to `initialize`. See `src/mcp_server.py`.
