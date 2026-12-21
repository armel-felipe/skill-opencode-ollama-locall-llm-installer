# Local Endpoint Canonicalization — Design

## Intent

Make local model providers in OpenCode predictable from their configured
`host:port`, so repeated syncs do not leave machine aliases and duplicate
providers behind. The offline cleanup path must work even when a model API is
unreachable.

## Approaches

1. Rename noncanonical aliases in place. This preserves entries, but violates
   the requested strict naming rule and makes guesses about which alias owns
   the right model metadata.
2. Keep one strict provider per recognized host/service endpoint and remove
   entries outside that pattern. **Selected:** it is deterministic, does not
   invent names, and directly implements the requested cleanup.
3. Keep only one local provider globally. This would also delete valid providers
   on other hosts/services, so it is too broad.

## Rules

- Identify supported local services from `provider.*.options.baseURL` and their
  explicit port: LM Studio `1234`, Ollama `11434`, and llama.cpp `18080`.
- Derive the canonical provider key and display name from the endpoint host and
  service, for example `100.87.71.48-lmstudio` and
  `100.87.71.48 Lmstudio`.
- For each recognized endpoint, keep only an entry whose key and display name
  are both canonical. Delete duplicate aliases and incorrectly named entries;
  do not rename, promote, or merge their model lists.
- Never change model IDs or the model list of a canonical provider during an
  offline cleanup. If an API query is unavailable or invalid, preserve that
  canonical provider's existing models. A valid API response remains
  authoritative, including a valid empty list.
- Leave providers on unrecognized ports and unrelated OpenCode settings alone.
  Canonical cleanup does not modify pi-agent.
- Add an offline `--canonicalize` mode and a read-only `--dry-run` option.
  Normal write syncs apply the same canonical cleanup; `--list` remains
  completely read-only.
- Before deleting providers, create a timestamped backup of the OpenCode config
  and print what was removed. No model API is needed for canonicalization.

## Non-goals

- Discovering new hosts from the network.
- Guessing which model IDs are installed without an API response.
- Touching custom ports, unrelated cloud providers, or pi-agent during offline
  cleanup.

## Validation

Add tests for the port-to-service mapping, canonical names, duplicate/misnamed
provider removal, preservation of canonical model IDs during an offline run,
protection of unknown-port providers, and dry-run/no-network behavior. Update
the skill instructions and README to state the cleanup and outage rules
consistently.
