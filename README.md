# Kilo TUI

Kilo TUI is a terminal chat client for free text models on the Kilo AI Gateway. In the default team mode, up to four models draft independently and a selected lead combines their answers. Each call requests the model’s strongest advertised reasoning setting. You can run shell commands in the same window and attach their output to the chat. Setup requires no Kilo account, API key, or configuration file.

## Install

Use Python 3.11 or newer. On macOS, the system `python3` can be 3.9.6. The following command uses Python 3.12. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```sh
uv tool install --python 3.12 'https://github.com/myviscariaalc-droid/kilo-tui/releases/download/v0.2.0/kilo_tui-0.2.0-py3-none-any.whl'
kilo-tui
```

If the executable is outside your shell’s PATH, run `uv tool update-shell` and reopen your terminal. For pipx with a Python 3.12 interpreter already on PATH, use the same wheel URL.

```sh
pipx install --python python3.12 'https://github.com/myviscariaalc-droid/kilo-tui/releases/download/v0.2.0/kilo_tui-0.2.0-py3-none-any.whl'
```

Run `kilo-tui --list-models` for the currently eligible catalog, or `kilo-tui --team-size all` to invite every eligible free reasoning route. Use `--model ID` to choose the lead, `--mode single` for one-model chat, or `--data-dir PATH` for a separate local conversation. [Release downloads](https://github.com/myviscariaalc-droid/kilo-tui/releases/tag/v0.2.0)

## Keyboard controls

| Key | Action |
| --- | --- |
| Enter | Insert a newline in the prompt |
| Ctrl+J or Ctrl+Enter | Send the prompt. Ctrl+Enter requires terminal support. |
| F2 or Ctrl+M | Open the searchable model picker. Use F2 on terminals that send Ctrl+M as Enter. |
| Esc | Close the picker or stop the running reply or command |
| F3 | Expand or collapse the latest available reasoning. Each trace can also be toggled directly. |
| F4 | Copy the focused code block, or the latest code block if none is focused |
| F5 | Refresh the catalog from the main screen, or probe the highlighted model from the picker |
| F6 | Refresh the catalog from the picker |
| Ctrl+Q | Quit |

In the picker, type part of a name or ID and press Enter to select the highlighted model. Press Down to focus the results and use the arrow keys to move between them. A successful probe or reply measures time to first output. Status is shown as unmeasured until then. A probe sends a short fixed prompt and uses anonymous request quota.

Use Tab or the mouse to focus an older code block before pressing F4. Clipboard transfer uses local `pbcopy` when available, or the terminal’s OSC 52 support.

| Command | Action |
| --- | --- |
| `/mode team` or `/mode single` | Switch between team and single-model mode. Use `/mode` to show the current mode. |
| `/team 5` or `/team all` | Set the maximum team size, including the lead. Use `/team` to see the current setting. |
| `/model [id]` | Open the picker or select an exact gateway ID for the team lead or single model |
| `/run command` | Run a shell command and show its local output and exit status |
| `/run` | Load the latest shell code block into the composer for review |
| `/output` | Put the latest command result in the editable composer |
| `/effort [level]` | Show or set the session preference. Supported values are `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`. |
| `/clear` | Delete the current conversation and start with an empty context |
| `/export [path]` | Save prompts and final answers as Markdown. Quote paths that contain spaces. |

The conversation resumes on the next launch. SQLite and default exports live under the OS user-state directory or the directory specified by `--data-dir`. Only completed turns enter history and future prompts. Readable provider traces are stored locally with their turns and excluded from exports and follow-up requests.

## Run terminal commands

Start Kilo TUI in your project directory. In the composer, submit `/run git status --short` or `/run python -m pytest` with Ctrl+J. Output and exit status appear in the transcript. Each command uses a fresh noninteractive shell, so combine directory changes and commands in one line when needed.

When a model includes a shell code block, submit `/run` by itself to load that snippet. Review or edit it in the composer and submit it to run. Use `/output` to place the most recent command result into the composer. It stays local until you submit that message.

## How team mode works

1. Choose the lead in the model picker. The client selects up to four independent free reasoning contributors by default, preferring different providers where available.
2. Contributors receive the conversation in groups of up to four concurrent requests. Their roles include drafting, checking assumptions, evaluating simpler approaches, and testing suggested solutions.
3. The lead receives the original request and excerpts from the completed drafts. Its synthesized answer streams to the transcript with the contributing model IDs and a collapsible lead trace.

A full default team starts five gateway requests. Larger teams use more of the anonymous quota. If a model is unavailable, the client can try other ranked contributors before the lead synthesizes the completed drafts. History and Markdown exports include contributor IDs and the final answer.

## Free models and ranking

The picker uses the live `/models` catalog. It accepts direct text models advertised as free by Kilo or with zero input and output prices. Explicitly paid models are excluded even when individual price fields show zero. Routes with positive pricing, specialist non-chat models, and models advertised below 8B total parameters are excluded. The default and fallback order favor reasoning-capable models and direct routes featured by Kilo Auto Free, then use advertised effort and context.

These routes passed the anonymous streaming check on December 10, 2026.

| Model | Gateway ID | Requested effort | Verified cost |
| --- | --- | --- | --- |
| Muse Ember 1.1 | `meta/muse-ember-1.1:free` | `max` | $0 |
| Beam Contributor | `reflection/beam-contributor` | `max` | $0 |
| Glyph Cluster | `stealth/glyph-cluster` | `xhigh` | $0 |

Other model IDs visible in the catalog that day included `nvidia/nemotron-3-ultra-550b-a55b:free`, `nvidia/nemotron-3.5-super-vl:free`, `nvidia/nemotron-3.5-lightning:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, `google/gemma-4-31b-it:free`, and `recursive/flint-v1.1:free`. Availability and pricing can change. [Live Kilo model catalog](https://kilo.ai/models)

Muse Ember 1.1, Beam Contributor, and Nemotron 3.5 Lightning also solved the same Python execution-tracing check for $0. The picker marks Kilo’s own Auto Free selections and shows route health measured in the current session.

A public stealth entry is discovered like any other model. An alias advertised only in Kilo’s catalog routing metadata also appears in the picker. You can pass an exact ID Kilo does not list using `--model ID` or `/model ID`. Unlisted models must return a zero-cost anonymous probe before the client sends your prompt. This also verifies that a promotional alias is still available.

On December 10, 2026, Kilo returned HTTP 404 for `z-ai/glm-5:free`, `deepseek/deepseek-r1-0528:free`, `qwen/qwen3-coder:free`, and `minimax/minimax-m2.5:free`.

Kilo applies shared anonymous quotas, and some free providers retain prompts or use them to improve their services. [Kilo Gateway model and provider terms](https://kilo.ai/docs/gateway/models-and-providers)

## Reasoning and context

- `max` requests the highest effort a model advertises. This can be `max`, `xhigh`, `high`, or a supported thinking toggle. The client uses `reasoning_effort` for models that advertise the flat parameter alone. When Kilo advertises a token budget, the request reserves room for a final answer.
- The output cap is 65,536 tokens, subject to the provider limit and available context. Older complete turns are dropped from the request as needed. The original conversation remains in SQLite.
- Reasoning packets and leading `<think>` blocks render in the collapsible trace. A provider can return encrypted reasoning, in which case the TUI shows the trace status and any reported reasoning token count.
- The footer shows context used, output tokens, and tokens per second. A tilde marks estimates until exact usage arrives from Kilo.
- Temporary failures before any answer text can rotate to another free reasoning model. The client honors `Retry-After`, caps retries, and pauses on shared anonymous limits. If a reply breaks after text has appeared, the TUI leaves the partial answer visible and restores the prompt when the composer is empty.

## Architecture

```text
Textual + Rich
  ├─ Model picker and transcript
  ├─ Team coordinator → independent drafts → lead synthesis
  │   └─ Chat service → request planner → HTTPX → Kilo Gateway
  ├─ Local terminal commands → captured output
  └─ SQLite history → Markdown exports
```

`gateway.py` sends HTTPS requests to `https://api.kilo.ai/api/gateway` and decodes OpenAI-compatible server-sent events. `models.py` and `inference.py` interpret pricing, context limits, and reasoning controls. `team.py` coordinates independent drafts and lead synthesis. `chat.py` manages route health and retries. `ui.py` renders live output and delegates durable turns to `history.py`.

## Develop and verify

```sh
git clone https://github.com/myviscariaalc-droid/kilo-tui.git
cd kilo-tui
uv sync --locked
uv run --locked pytest
uv run --locked ruff check
uv build
```

The offline tests cover anonymous transport, catalog filtering, reasoning payloads, team orchestration, fallback, persistence, and keyboard and rendering behavior. The live check uses real anonymous requests and a temporary SQLite directory. It exits nonzero unless three distinct models report zero-cost responses and the live Textual session synthesizes at least one independent draft, renders and copies a code block, and persists the reply.

```sh
uv run --locked python scripts/live_check.py
```

Pass `--model ID` multiple times to limit the live check to particular catalog entries.

## License

MIT. Kilo TUI is an independent client for the Kilo AI Gateway.
