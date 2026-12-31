---
name: locall-llm-installer
description: >-
  Use when the user asks to sync, install, remove, audit, clean, or standardize
  local model providers in OpenCode, pi-agent, or the Codex CLI; when providers
  are duplicated under machine aliases; or when an API is unavailable and the
  existing local provider names need to be checked by host and port.
---

# locall-llm-installer

Manage local Ollama, LM Studio, llama.cpp, and Splash providers in OpenCode,
pi-agent, and the Codex CLI. Use the configured `host:port` as the source of
truth for local service identity; do not guess from provider labels or model IDs.

## Strict local endpoint naming

Classify an existing OpenCode provider from `provider.<key>.options.baseURL`.
Ignore a trailing slash and the `/v1` path when identifying the endpoint. The
explicit port determines the service:

| Port | Service | Canonical provider key | Canonical display name |
| --- | --- | --- | --- |
| `1234` | LM Studio | `<host>-lmstudio` | `<host> Lmstudio` |
| `11434` | Ollama | `<host>-ollama` | `<host> Ollama` |
| `18080` | llama.cpp | `<host>-llamacpp` | `<host> Llamacpp` |
| `4321` | Splash | `<host>-splash` | `<host> Splash` |

For example, `http://192.0.2.10:1234/v1` must be represented by key
`192.0.2.10-lmstudio` and display name `192.0.2.10 Lmstudio`.

Apply these rules rigidly:

1. Inspect all configured OpenCode providers whose base URL uses one of the
   supported ports, even if the user did not pass that host to model discovery.
2. Keep an entry only when both its provider key and display name exactly match
   the host-and-service pattern above. Remove duplicate aliases and entries
   whose key or display name is wrong.
3. **Do not rename, promote, or merge a noncanonical provider.** Removing the
   entry is the cleanup; do not guess which alias or model metadata is correct.
4. Do not change the model IDs or model list of a canonical provider during
   offline cleanup. An unavailable or invalid API response does not clear
   models for a canonical provider.
5. A valid API model-list response is authoritative for the canonical provider,
   including a valid empty list. Only then replace or clear its model list.
6. Unknown ports and unrelated providers are untouched. Leave providers without
   a usable base URL and their settings alone. These rules do not classify every
   arbitrary `host:port` URL as a supported local service.
7. Never start a server, load a model, or pull a model to make an API respond.
8. Never write OpenCode `limit` blocks on local models during sync; remove any
   existing `limit` from synced model entries.

## Offline cleanup

Use the offline path when the user asks only to standardize/clean providers or
when the APIs cannot be reached. It makes no HTTP requests and does not refresh
models:

```bash
python scripts/sync_ollama_models.py --canonicalize --dry-run
python scripts/sync_ollama_models.py --canonicalize
```

The dry run only reports entries that would be removed. The write pass creates a
timestamped backup before deleting noncanonical providers and prints the removed
keys. If no entries are outside the pattern, it does not rewrite the config.
`--dry-run` is valid only with `--canonicalize`.

Normal write syncs also apply the same cleanup, even when all requested model
APIs are unavailable. A canonical provider's existing model list remains intact
on an API outage or invalid response. `--list` is discovery-only and never
canonicalizes or writes either client config.

## Model discovery and sync

The bundled script `scripts/sync_ollama_models.py` discovers model IDs from:

- Ollama `GET /api/tags` on port `11434`
- LM Studio `GET /api/v1/models` on port `1234`
- llama.cpp router `GET /models` on port `18080`
- Splash OpenAI-compatible `GET /v1/models` on port `4321`
- OpenAI-compatible `GET /v1/models` as a fallback

Reasoning options are discovered through each engine's native model metadata:

- LM Studio `capabilities.reasoning.allowed_options` (or legacy top-level
  `reasoning.allowed_options`) from `GET /api/v1/models`.
- Ollama `thinking.values` from a read-only `POST /api/show` for each model.
- llama.cpp `chat_template_caps.reasoning_effort_levels` from
  `GET /props?model=<url-encoded-id>&autoload=false`.
- Splash `reasoning.efforts` and `reasoning.off` from `GET /v1/models`.

The llama.cpp request must use `autoload=false`; never load a model to inspect
its template. Ollama `/api/show` is also metadata-only and does not generate a
response or load a model. Boolean-only Ollama thinking controls are represented
as on/off choices, using Ollama's documented compatibility mapping for `low`.

When the user invokes `@locall-llm-installer` (or asks to sync, update, list, or
clean local providers), run the bundled script yourself in the terminal from
this skill's base directory (`python3 scripts/sync_ollama_models.py ...`); do
not ask the user to type the command manually.

Use `--list` first when a live inventory is requested. It makes API requests but
does not write config:

```bash
python scripts/sync_ollama_models.py --host <host> --list
```

After confirming the inventory, run the same host arguments without `--list` to
sync. For every supported endpoint, derive the canonical provider key and
display name from its host and port, regardless of an alias supplied through
`--endpoint`. A valid model response replaces only that canonical provider's
model map and preserves existing per-model settings for IDs that remain. A
valid empty response clears that map. An unavailable endpoint leaves canonical
model IDs and metadata untouched.

```bash
python scripts/sync_ollama_models.py --host <host>
python scripts/sync_ollama_models.py --endpoint <label>=http://<host>:1234
```

Repeat `--host` or `--endpoint` for multiple endpoints. Known default ports are
expanded to all supported services. `--mac-host`, `--games-host`, and
`--llamacpp-host` are compatibility aliases. Use `LOCAL_LLM_API_KEY` for
optional bearer authentication. The script never starts servers.

### Splash generic model alias

Splash on port `4321` serves one loaded model at a time, so its reported model ID
changes when you switch models in the app (for example
`local/Inkling-2-Mini-GGUF`). To call it through one stable generic model ID while
the server is running, add an alias in Splash with `--served-model-name` (for
example `splash_model`) and enable `--announce-served-name` so `/v1/models` lists
`splash_model` first. In the app, open Launch Options → API Settings → Aliases,
add `splash_model`, then turn on Return first alias. Requests naming
`splash_model` are accepted for whichever model is loaded. The canonical OpenCode
provider key remains `<host>-splash`; the sync writes the model IDs that
`/v1/models` reports.

On each sync, reported reasoning options are written to OpenCode variants and
Pi's `thinkingLevelMap` using the engine's actual values. For Qwen4 35B A3B full
LM Studio models, imported GGUFs that only report a boolean `off`/`on` toggle
are normalized to the model card's `off`, `low`, `high`, `xhigh` levels with
default `high`; MTP/draft artifacts are excluded. If a valid model
snapshot contains no reasoning levels for a model, the sync removes explicit
per-effort maps (`variants` and `thinkingLevelMap`) so each client can use its
own defaults; an explicit reasoning-support boolean from the engine is
preserved. The sync prints a visible fallback warning in both `--list` and
write mode. If the model list endpoint itself is unavailable or invalid,
existing provider models and metadata remain untouched. Input modalities
(`input_modalities` / `vision`) continue to update when reported, while model
names and unrelated custom settings are preserved. The sync never writes
OpenCode `limit` on local models and removes any existing `limit` from synced
model entries; context data may still be written to pi-agent as
`contextWindow` / `maxTokens`.
Splash reports the real efforts of the model it currently serves, so switching
the loaded model and syncing again updates the variants (for example `none`,
`low`, `high`, `xhigh` for Qwen4). A text-only Splash model is written as
`attachment: false` with `input: ["text"]`; never infer vision support for it.

The sync command also updates matching providers in `~/.pi/agent/models.json`
when that file exists. For supported local services, normal sync writes the
canonical `<host>-<service>` provider key in pi-agent and removes stale pi
aliases that point to the same host:port. Offline canonicalization is scoped to
OpenCode and never modifies pi-agent.

For each successfully discovered endpoint, normal sync also registers or updates
a Codex CLI provider in `~/.codex/config.toml` using the endpoint's OpenAI
Responses-compatible `/v1` URL. It uses a stable `local_<host>_<service>` ID,
keeps existing Codex model/default settings and unrelated TOML, and updates only
the provider's endpoint and `wire_api = "responses"` fields. Existing custom
provider names and authentication settings are preserved. Unavailable endpoints
are left untouched; no provider is added from a failed discovery. The sync does
not change Codex's active `model` or `model_provider`.

Codex reads per-model reasoning options from its model catalog rather than from
provider tables. The sync merges discovered local model entries and their exact
reported reasoning levels into the catalog configured by `model_catalog_json`.
If Codex has no custom catalog configured, it starts from
`codex debug models --bundled` and writes `~/.codex/local-model-catalog.json`.
It updates the `model_catalog_json` path in `~/.codex/config.toml` and tracks
local model IDs in `~/.codex/local-model-catalog-state.json`, so a successful
empty model snapshot removes stale entries for that endpoint while an
unavailable endpoint leaves its prior catalog entries alone. Reasoning defaults
come from each model's reported default when available; this does not set
Codex's global `model_reasoning_effort`. Boolean Ollama thinking toggles map to
`none` and the documented compatible `low` on-level.

## Configuration and install

The script is cross-platform and resolves config paths from `Path.home()`:

- OpenCode: `~/.config/opencode/opencode.json` or `opencode.jsonc`
- Optional pi-agent sync: `~/.pi/agent/models.json`
- Codex CLI provider sync: `~/.codex/config.toml`
- Codex local model catalog: `~/.codex/local-model-catalog.json` (unless
  `model_catalog_json` already points to a custom catalog)
- Codex local catalog state: `~/.codex/local-model-catalog-state.json`

The config keeps its `.json`/`.jsonc` filename and is written as valid JSON.
JSONC comments are not preserved by the current serializer.

Install globally from the repository:

```bash
npx skills add armel-felipe/locall-llm-installer --skill locall-llm-installer --global --yes --agent opencode
```

After syncing models, restart OpenCode or run `/models` to reload its picker.
In Codex CLI, reopen the session and use `/model` to choose from the configured
local provider's available models and each model's reported reasoning efforts.
Codex must be able to use the provider's Responses API; model-list discovery
alone does not guarantee chat compatibility.
