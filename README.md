# locall-llm-installer

OpenCode skill and Python utility for managing local Ollama, LM Studio,
llama.cpp, and Splash model providers from configured host-and-port endpoints. It
can clean provider naming without contacting a model API, or discover and sync
model IDs and capabilities when an API is reachable. Successful discoveries are
also registered as Codex CLI providers in `~/.codex/config.toml`.

## Strict naming by host and port

The configured `provider.<key>.options.baseURL` is the identity source. The
script ignores a trailing slash and `/v1` path, then classifies the endpoint by
explicit port:

| Port | Service | Canonical provider key | Canonical display name |
| --- | --- | --- | --- |
| `1234` | LM Studio | `<host>-lmstudio` | `<host> Lmstudio` |
| `11434` | Ollama | `<host>-ollama` | `<host> Ollama` |
| `18080` | llama.cpp | `<host>-llamacpp` | `<host> Llamacpp` |
| `4321` | Splash | `<host>-splash` | `<host> Splash` |

For example, `http://192.0.2.10:1234/v1` must be represented by key
`192.0.2.10-lmstudio` and display name `192.0.2.10 Lmstudio`.

For a supported port, OpenCode keeps an entry only when both its key and
display name are canonical. Duplicate aliases and incorrectly named entries are
removed, not renamed or merged. Model IDs in a canonical entry are not edited
during offline cleanup. Providers on unknown ports and unrelated providers are
left alone.

Models are preserved when an API is unavailable or returns an invalid response.
A valid model-list response is authoritative; a valid empty response clears the
canonical provider's model map.

## Splash on port 4321

Splash is a local Apple-silicon inference server with an OpenAI-compatible API.
When it listens on port `4321`, this skill classifies the endpoint as Splash:
canonical provider key `<host>-splash` and display name `<host> Splash`.

Splash serves one loaded model at a time:

- `GET /v1/models` returns an OpenAI-style `data` array (plus a summary `models`
  array; the sync prefers `data`) with the served model ID and its capabilities:
  context (`context_length` / `max_model_len`), input modalities
  (`input_modalities` / `vision`), and reasoning (`reasoning.thinks`,
  `reasoning.efforts`, `reasoning.default`, `reasoning.off`).
- Switching models in the Splash app changes the served model ID (for example
  `local/<model>`), context, modalities, and reasoning efforts.
- The sync refreshes those capability fields on every run: OpenCode
  `modalities`, `attachment`, `reasoning`, and `variants`, plus Pi
  `input`, `reasoning`, `thinkingLevelMap`, `contextWindow`, and `maxTokens`.
  It never writes OpenCode `limit` on local models and removes any existing
  `limit` from synced model entries. Model names and unrelated custom settings
  are preserved.
- Reasoning variants come from the real `reasoning.efforts` reported by Splash,
  with `none` added when `reasoning.off` is true (for example `none`, `low`,
  `high`, `xhigh`).

### Generic model alias (`splash_model`)

Because the served model ID changes when you switch models, use a stable alias
so clients can always call the running model:

1. In the Splash app open Launch Options → API Settings → Model aliases, add
   `splash_model`, enable **Return first alias**, then click **Restart to
   Apply**. This maps to `--served-model-name splash_model
   --announce-served-name`. The choice is saved in Splash's launch options and
   applies to any model loaded afterwards.
2. `/v1/models` then lists `splash_model` first (followed by the real loaded ID),
   and requests with `"model": "splash_model"` are accepted for whichever model
   is loaded.
3. The OpenCode provider key remains `<host>-splash`; the model entry is
   `splash_model`.

Text-only models report `vision: false` and `input_modalities: ["text"]`; the
sync writes `attachment: false` and `modalities.input: ["text"]` so clients never
send images to them.

Without re-syncing after a model switch the alias still works, and Splash maps an
unsupported effort value to its nearest known level. Run the sync again to
refresh the exact reasoning levels, context, and modalities for the loaded model.

## What sync does and when to use it

Syncing keeps the OpenCode configuration (and optional pi-agent providers) match
the local model servers currently running. Run a sync when:

- you started or stopped a local server, or switched the loaded model in Splash;
- you want the picker to show the current model IDs with real capabilities
  (context window, text/vision modalities, and reasoning effort variants);
- you want duplicate or noncanonical entries for supported local ports cleaned
  up (offline equivalent: `--canonicalize`).

A write sync probes every requested endpoint and treats the first valid model
list as authoritative. It creates or updates the canonical provider entry,
refreshes capability metadata from the API, removes noncanonical entries for
supported ports (after a timestamped backup), and leaves canonical model lists
untouched when an API is unavailable or returns an invalid response. It never
starts servers, loads models, or pulls models. A successful sync also updates
matching providers in `~/.pi/agent/models.json` when that file exists and
registers each discovered endpoint in `~/.codex/config.toml`.

Codex entries use stable `local_<host>_<service>` provider IDs and the endpoint's
OpenAI Responses-compatible `/v1` URL. Existing default model settings, custom
provider names, authentication settings, and unrelated TOML are preserved. The
sync does not change Codex's active `model` or `model_provider`; unavailable
endpoints are not modified. Codex CLI must support the endpoint's Responses API
to use its models, so a valid model-list response by itself is not sufficient.

Per-model reasoning choices are written to Codex's model catalog. If
`model_catalog_json` already points to a catalog, the sync updates that file.
Otherwise it starts with `codex debug models --bundled`, writes
`~/.codex/local-model-catalog.json`, and points `model_catalog_json` there. Each
local entry receives the exact reasoning levels and default reported by its
endpoint. The global `model_reasoning_effort` is left unchanged. A sidecar at
`~/.codex/local-model-catalog-state.json` tracks model IDs by endpoint so valid
empty snapshots remove stale entries while unavailable endpoints preserve their
previous entries. Boolean Ollama thinking controls appear as `none` and
`low` (the documented compatible on-level).

## How to sync

### By asking the agent (skill invocation)

In OpenCode or Codex CLI (with this skill installed), mention the skill and ask
in plain language. The skill instructs the agent to run the bundled script
itself in the terminal, so you do not type commands:

```text
@locall-llm-installer sincroniza os modelos do host <host>
```

Other useful requests: "lista os modelos do host `<host>`" (discovery only),
"atualiza o Splash do host `<host>`", or "limpa os providers fora do padrão".
You can also ask "atualiza a lista de modelos locais no Codex CLI para o host
`<host>`". A write sync updates OpenCode, Codex CLI, and pi-agent when present.
When a live inventory is requested, the agent runs `--list` first and then the
same host arguments without `--list` to write the configs.

### From the terminal

```bash
# discovery only: queries APIs, writes nothing
python3 ~/.agents/skills/locall-llm-installer/scripts/sync_ollama_models.py --host <host> --list

# write sync: updates OpenCode, Codex CLI, and pi-agent if present
python3 ~/.agents/skills/locall-llm-installer/scripts/sync_ollama_models.py --host <host>
```

From a checkout of this repository, use `python3 scripts/sync_ollama_models.py`
with the same arguments. After a write sync, restart OpenCode or run `/models`
to reload its picker; reopen Codex CLI and use `/model` to choose a model from
the configured local provider and select its available reasoning effort.

## Offline cleanup

No host argument and no model API are needed:

```bash
python scripts/sync_ollama_models.py --canonicalize --dry-run
python scripts/sync_ollama_models.py --canonicalize
```

`--canonicalize --dry-run` reports entries to remove and makes no writes or
backups. `--canonicalize` creates a timestamped backup before deleting any
noncanonical supported local provider. If no invalid entries are found, the
config is not rewritten.

Normal write syncs also enforce canonical naming, including when all requested
APIs are unreachable. `--list` remains read-only and does not canonicalize.

## Discover and sync models

Each bare `--host` probes all supported services (Ollama `:11434`, LM Studio
`:1234`, llama.cpp `:18080`, and Splash `:4321`):

```bash
python scripts/sync_ollama_models.py --host <LAN-or-Tailscale-host> --list
python scripts/sync_ollama_models.py --host <LAN-or-Tailscale-host>
```

Run `--list` first when you want a live inventory: it queries model APIs but
writes no config. Inspect the reported IDs, then repeat the host without
`--list` to sync. A supported endpoint always uses the canonical host/service
provider name, even when `--endpoint` was given a different label.

For explicit endpoints, use repeatable `--endpoint NAME=URL` flags and do not
combine them with host flags:

```bash
python scripts/sync_ollama_models.py \
  --endpoint lmstudio=http://<host>:1234 \
  --endpoint splash=http://<host>:4321
```

Endpoints with other ports can still be queried via `--endpoint`, but are not
classified or cleaned as one of the supported local services. Set
`LOCAL_LLM_API_KEY` if an endpoint requires bearer authentication. The script
never starts servers, loads models, or pulls models.

Discovery uses Ollama `/api/tags`, LM Studio `/api/v1/models`, and llama.cpp
router `/models`, with an OpenAI-compatible `/v1/models` path (used by Splash on
port `4321` and as a general fallback). llama.cpp also gets a best-effort
`/health` probe. On a write sync, the first valid model-list response is the
authoritative snapshot: model IDs missing from it are removed, and a valid
empty list clears the provider's models, while an unavailable or invalid API
response leaves the canonical provider's models untouched.

### Per-model reasoning metadata

After discovering the model IDs, the script enriches each model with reasoning
options from the engine's native API:

| Engine | Metadata request | Fields used |
| --- | --- | --- |
| LM Studio | `GET /api/v1/models` | `capabilities.reasoning.allowed_options` (or legacy top-level `reasoning.allowed_options`, and `reasoning.default`, when present) |
| Ollama | `POST /api/show` once per model | `capabilities` and `thinking.values` (and `thinking.default`, when present) |
| llama.cpp | `GET /props?model=<url-encoded-id>&autoload=false` once per model | `chat_template_caps.reasoning_effort_levels` |
| Splash | `GET /v1/models` | `reasoning.efforts` and `reasoning.off` |

These requests inspect metadata only: the script does not load or generate with
models. In particular, llama.cpp requests always set `autoload=false`.

Reported values are written to OpenCode's `variants` and Pi's
`thinkingLevelMap` using the engine's actual option names. For Qwen4 35B A3B
full LM Studio models, imported GGUFs that only report a boolean `off`/`on`
toggle are normalized to the model card's `off`, `low`, `high`, `xhigh` levels
with default `high`; MTP/draft artifacts are excluded. For Ollama models
that expose only a boolean thinking switch, the `true` option is represented as
`on` and mapped to Ollama's compatible `low` effort; `false` is represented as
the off choice.

If a valid model-list snapshot has no usable reasoning options (including an
empty options list or unavailable per-model metadata), and the engine has not
explicitly reported reasoning as unsupported, both `--list` and write sync
show a warning and remove stale per-effort maps so OpenCode and Pi can use
their defaults. An explicit reasoning-support boolean is preserved; a model
explicitly marked as not supporting reasoning stays disabled without a
fallback warning. If the model-list endpoint itself is unavailable or invalid,
the sync preserves that provider's existing models and metadata.

The sync command also updates matching providers in `~/.pi/agent/models.json`
when that file exists. For supported local services, normal sync writes the
canonical `<host>-<service>` provider key in pi-agent and removes stale pi
aliases that point to the same host:port. Offline canonicalization is scoped to
OpenCode and never modifies pi-agent.

## Config scope and safety

- OpenCode config: `~/.config/opencode/opencode.json` or `opencode.jsonc`.
- Codex CLI config: `~/.codex/config.toml`.
- Codex local catalog: `~/.codex/local-model-catalog.json` when no custom
  `model_catalog_json` path is already configured.
- Codex catalog state: `~/.codex/local-model-catalog-state.json`.
- Codex provider tables use `model_providers.<provider-id>` with `name`,
  `base_url`, and `wire_api = "responses"`; existing `model` and
  `model_provider` and global `model_reasoning_effort` defaults are not changed.
- A backup is created before offline cleanup removes entries.
- Offline cleanup changes only noncanonical supported local provider entries in
  OpenCode; it does not modify `~/.pi/agent/models.json`.
- A normal successful sync updates matching pi-agent providers if that file
  exists.
- `.json` and `.jsonc` filenames remain unchanged; the serializer writes valid
  JSON, so JSONC comments are not preserved.

After syncing models, restart OpenCode or run `/models` to reload the picker.

## Install

The same `SKILL.md` is mirrored for OpenCode, agents, and Claude at:
`opencode/skills/locall-llm-installer/`, `agents/skills/locall-llm-installer/`,
and `.claude/skills/locall-llm-installer/`.

For OpenCode:

```bash
npx skills add armel-felipe/skill-opencode-ollama-locall-llm-installer \
  --skill locall-llm-installer --global --yes --agent opencode
```

For Claude:

```bash
npx skills add armel-felipe/skill-opencode-ollama-locall-llm-installer \
  --skill locall-llm-installer --global --yes --agent claude
```

Python 3.10+ is required. Run tests with:

```bash
python -m unittest discover -s tests -v
```
