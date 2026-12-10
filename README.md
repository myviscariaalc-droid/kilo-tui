# Kilo TUI

Kilo TUI is a terminal chat client for free text models on the Kilo AI Gateway. In the default team mode, two models draft independently and a selected lead combines their answers. Each call requests the model’s strongest advertised reasoning setting. The final Markdown reply, its provider-supplied reasoning, and the contributor IDs are stored in a local SQLite conversation. Setup requires no account, API key, or configuration file.

## Install

Use Python 3.11 or newer and [pipx](https://pipx.pypa.io/stable/installation/).

```sh
pipx install 'git+https://github.com/myviscariaalc-droid/kilo-tui.git@v0.1.0'
kilo-tui
```

Use `--model ID` to choose the starting lead, `--mode single` to send requests to one model, or `--data-dir PATH` to keep a separate local conversation. The wheel and source archive are on the [release page](https://github.com/myviscariaalc-droid/kilo-tui/releases/tag/v0.1.0).

## Keyboard controls

| Key | Action |
| --- | --- |
| Enter | Insert a newline in the prompt |
| Ctrl+J or Ctrl+Enter | Send the prompt. Ctrl+Enter requires terminal support. |
| F2 or Ctrl+M | Open the searchable model picker. Use F2 on terminals that send Ctrl+M as Enter. |
| Esc | Close the picker or stop a reply |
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
| `/model [id]` | Open the picker or select an exact gateway ID for the team lead or single model |
| `/effort [level]` | Show or set the session preference. Supported values are `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`. |
| `/clear` | Delete the current conversation and start with an empty context |
| `/export [path]` | Save prompts and final answers as Markdown. Quote paths that contain spaces. |

The conversation resumes on the next launch. SQLite and default exports live under the OS user-state directory or the directory specified by `--data-dir`. Only completed turns enter history and future prompts. Readable provider traces are stored locally with their turns and excluded from exports and follow-up requests.

## How team mode works

1. Choose the lead in the model picker. The client selects two independent free reasoning models from the live catalog, preferring different providers where available.
2. Both contributors receive the conversation in parallel. One drafts a solution and the other independently checks assumptions and edge cases.
3. The lead receives the original request and excerpts from the completed drafts. Its synthesized answer streams to the transcript with the contributing model IDs and a collapsible lead trace.

The usual team turn makes three gateway requests. When a contributor is unavailable, the lead can synthesize one draft. If both drafts fail, the client tries another pair when available and can still send the request directly. History and Markdown exports include contributor IDs and the final answer. Drafts are passed to the lead during the turn and discarded afterward.

## Free models and ranking

The picker uses the live `/models` catalog. It accepts direct text models advertised as free by Kilo or with zero input and output prices. Explicitly paid models are excluded even when individual price fields show zero. Routes with positive pricing, specialist non-chat models, and models advertised below 8B total parameters are excluded. The default and fallback order favor reasoning-capable models and direct routes featured by Kilo Auto Free, then use advertised effort and context.

These routes passed the anonymous streaming check on December 10, 2026.

| Model | Gateway ID | Requested effort | Verified cost |
| --- | --- | --- | --- |
| Muse Ember 1.1 | `meta/muse-ember-1.1:free` | `max` | $0 |
| Beam Contributor | `reflection/beam-contributor` | `max` | $0 |
| Glyph Cluster | `stealth/glyph-cluster` | `xhigh` | $0 |

Other model IDs visible in the catalog that day included `nvidia/nemotron-3-ultra-550b-a55b:free`, `nvidia/nemotron-3.5-super-vl:free`, `nvidia/nemotron-3.5-lightning:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, `google/gemma-4-31b-it:free`, and `recursive/flint-v1.1:free`. Availability and pricing can change. [Live Kilo model catalog](https://kilo.ai/models)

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
  ├─ Team coordinator → two independent drafts → lead synthesis
  │   └─ Chat service → request planner → HTTPX → Kilo Gateway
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
