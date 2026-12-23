# locall-llm-installer

OpenCode skill and Python utility for managing local Ollama, LM Studio,
llama.cpp, and OMLX model providers from configured host-and-port endpoints. It can clean
provider naming without contacting a model API, or discover and sync model IDs
when an API is reachable.

## Strict naming by host and port

The configured `provider.<key>.options.baseURL` is the identity source. The
script ignores a trailing slash and `/v1` path, then classifies the endpoint by
explicit port:

| Port | Service | Canonical provider key | Canonical display name |
| --- | --- | --- | --- |
| `1234` | LM Studio | `<host>-lmstudio` | `<host> Lmstudio` |
| `11434` | Ollama | `<host>-ollama` | `<host> Ollama` |
| `18080` | llama.cpp | `<host>-llamacpp` | `<host> Llamacpp` |
| `4321` | OMLX | `<host>-omlx` | `<host> Omlx` |

For a supported port, OpenCode keeps an entry only when both its key and
display name are canonical. Duplicate aliases and incorrectly named entries are
removed, not renamed or merged. Model IDs in a canonical entry are not edited
during offline cleanup. Providers on unknown ports and unrelated providers are
left alone.

Models are preserved when an API is unavailable or returns an invalid response.
A valid model-list response is authoritative; a valid empty response clears the
canonical provider's model map.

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

Each bare `--host` probes all supported services:

```bash
python scripts/sync_ollama_models.py --host <LAN-or-Tailscale-host> --list
python scripts/sync_ollama_models.py --host <LAN-or-Tailscale-host>
```

The first command queries model APIs but writes no config. Run it first when a
live inventory is needed, inspect the IDs, and then repeat the host without
`--list` to sync. A supported endpoint always uses the canonical host/service
provider name, even when `--endpoint` was given a different label.

For explicit endpoints, use repeatable `--endpoint NAME=URL` flags and do not
combine them with host flags:

```bash
python scripts/sync_ollama_models.py \
  --endpoint lmstudio=http://<host>:1234 \
  --endpoint llamacpp=http://<host>:18080
```

Endpoints with other ports can still be queried via `--endpoint`, but are not
classified or cleaned as one of the supported local services. Set
`LOCAL_LLM_API_KEY` if an endpoint requires bearer authentication. The script
never starts servers, loads models, or pulls models.

Discovery uses Ollama `/api/tags`, LM Studio `/api/v1/models`, and llama.cpp
router `/models`, with an OpenAI-compatible `/v1/models` fallback (also used by
OMLX on port 4321). llama.cpp also gets a best-effort `/health` probe.

## Config scope and safety

- OpenCode config: `~/.config/opencode/opencode.json` or `opencode.jsonc`.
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
npx skills add armel-felipe/locall-llm-installer \
  --skill locall-llm-installer --global --yes --agent opencode
```

For Claude:

```bash
npx skills add armel-felipe/locall-llm-installer \
  --skill locall-llm-installer --global --yes --agent claude
```

Python 3.10+ is required. Run tests with:

```bash
python -m unittest discover -s tests -v
```
