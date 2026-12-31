#!/usr/bin/env python3
"""Discover explicitly supplied Ollama/LM Studio hosts and sync both clients."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import re
import urllib.request
from datetime import datetime
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "opencode"
PI_CONFIG = Path.home() / ".pi" / "agent" / "models.json"
CODEX_CONFIG = Path.home() / ".codex" / "config.toml"
CODEX_MODEL_CATALOG = Path.home() / ".codex" / "local-model-catalog.json"
DEFAULT_LM_STUDIO_URL = "http://localhost:1234"
OLLAMA_PORT = 11434
LM_STUDIO_PORT = 1234
LLAMA_CPP_PORT = 18080
SPLASH_PORT = 4321
LOCAL_SERVICES_BY_PORT = {
    LM_STUDIO_PORT: ("lmstudio", "Lmstudio"),
    OLLAMA_PORT: ("ollama", "Ollama"),
    LLAMA_CPP_PORT: ("llamacpp", "Llamacpp"),
    SPLASH_PORT: ("splash", "Splash"),
}
# LM Studio can collapse an imported GGUF model's reasoning settings to a
# boolean off/on toggle even when the model card defines effort levels. These
# overrides restore documented levels for matching LM Studio artifacts only.
LM_STUDIO_REASONING_OVERRIDES = (
    {
        "name": "Qwen4 model card",
        "pattern": re.compile(r"qwen4-35b-a3b", re.IGNORECASE),
        "exclude": re.compile(r"\bmtp\b", re.IGNORECASE),
        "allowed_options": ["off", "low", "high", "xhigh"],
        "default": "high",
    },
)


def parse_host(value: str) -> str:
    host = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise argparse.ArgumentTypeError("host must be a LAN/Tailscale IP or hostname without scheme or port")
    return host


def default_endpoints(
    mac_host: str | None = None,
    games_host: str | None = None,
    llamacpp_host: str | None = None,
) -> dict[str, str]:
    endpoints = {}
    for label, host in (("mac", mac_host), ("games", games_host)):
        if host:
            endpoints[f"{label}-ollama"] = f"http://{host}:{OLLAMA_PORT}"
            endpoints[f"{label}-lmstudio"] = f"http://{host}:{LM_STUDIO_PORT}"
            endpoints[f"{label}-splash"] = f"http://{host}:{SPLASH_PORT}"
    if llamacpp_host:
        endpoints["llamacpp"] = f"http://{llamacpp_host}:{LLAMA_CPP_PORT}"
    return endpoints


def find_config() -> Path | None:
    for name in ("opencode.json", "opencode.jsonc"):
        p = CONFIG_DIR / name
        if p.exists():
            return p
    return None


def strip_jsonc_comments(text: str) -> str:
    out = []
    i = 0
    n = len(text)
    in_string = False
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_string:
            out.append(c)
            if c == "\\":
                out.append(nxt)
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
            continue
        if c == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and nxt == "*":
            i += 2
            while i < n and not (text[i] == "*" and text[i + 1 : i + 2] == "/"):
                i += 1
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def get_ollama_models() -> list[dict]:
    try:
        out = subprocess.run(
            ["ollama", "list"], capture_output=True, text=True, check=True
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        raise RuntimeError(f"could not run `ollama list`: {e}") from e
    models = []
    seen = set()
    for line in out.splitlines()[1:]:
        if line.strip():
            model = line.split()[0]
            if model not in seen:
                seen.add(model)
                metadata = {"id": model}
                context = get_model_context(model)
                if context is not None:
                    metadata["context"] = context
                models.append(metadata)
    return models


def get_model_context(model: str) -> int | None:
    """Return the model's maximum context length from `ollama show`.

    Parses the `context length` line, e.g. `context length      262144`.
    Returns None if it cannot be determined.
    """
    try:
        out = subprocess.run(
            ["ollama", "show", model], capture_output=True, text=True, check=True
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    m = re.search(r"context\s+length\s+(\d+)", out)
    if not m:
        return None
    return int(m.group(1))


def fetch_json(url: str, api_key: str | None = None) -> dict:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=3) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("response was not a JSON object")
    return payload


def post_json(url: str, payload: dict, api_key: str | None = None) -> dict:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("response was not a JSON object")
    return result


def lm_studio_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    return root[:-3] if root.endswith("/v1") else root


def lm_studio_v1_url(base_url: str) -> str:
    return lm_studio_root(base_url) + "/v1"


def get_lm_studio_models(base_url: str, api_key: str | None) -> list[dict]:
    """Return downloaded LM Studio LLMs and best-effort metadata."""
    root = lm_studio_root(base_url)
    urls = [f"{root}/api/v1/models", f"{root}/v1/models"]
    last_error: Exception | None = None
    payload = None
    for url in urls:
        try:
            payload = fetch_json(url, api_key)
            break
        except (OSError, ValueError, urllib.error.HTTPError) as exc:
            last_error = exc
    if payload is None:
        raise RuntimeError(f"could not query LM Studio at {root}: {last_error}")

    raw_models = payload.get("models", payload.get("data", []))
    if not isinstance(raw_models, list):
        raise ValueError("LM Studio model response did not contain a list")

    models = []
    seen = set()
    for raw in raw_models:
        if not isinstance(raw, dict):
            continue
        if raw.get("type") == "embedding":
            continue
        model_id = raw.get("key") or raw.get("id") or raw.get("model")
        if not isinstance(model_id, str) or not model_id or model_id in seen:
            continue
        seen.add(model_id)
        model = {"id": model_id}
        for field in ("max_context_length", "context_length", "max_context"):
            if isinstance(raw.get(field), int) and raw[field] > 0:
                model["context"] = raw[field]
                break
        capabilities = raw.get("capabilities")
        if isinstance(capabilities, dict):
            model["vision"] = bool(
                capabilities.get("vision")
                or capabilities.get("image_input")
            )
            model["reasoning"] = bool(capabilities.get("reasoning"))
        models.append(model)
    return models


def sync_pi_config(
    config_path: Path,
    provider_name: str,
    models: list[dict],
    base_url: str | None = None,
    api_key: str | None = None,
    override_url: bool = False,
) -> bool:
    """Sync one provider's models into pi-agent's optional models.json."""
    if not config_path.exists():
        return False

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"warning: could not parse pi-agent config {config_path}: {e}", file=sys.stderr)
        return False

    providers = config.setdefault("providers", {})
    provider = providers.setdefault(provider_name, {})
    if provider_name == "lmstudio":
        provider.setdefault("api", "openai-completions")
        provider.setdefault("apiKey", api_key or "lm-studio")
        if override_url and base_url:
            provider["baseUrl"] = lm_studio_v1_url(base_url)
        else:
            provider.setdefault(
                "baseUrl", lm_studio_v1_url(base_url or DEFAULT_LM_STUDIO_URL)
            )
    existing = provider.get("models", [])
    if not isinstance(existing, list):
        existing = []
    existing_by_id = {
        item.get("id"): item
        for item in existing
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }

    synced = []
    for model in models:
        model_id = model["id"]
        entry = existing_by_id.get(model_id)
        if not isinstance(entry, dict):
            entry = {
                "id": model_id,
                "name": model_id,
                "reasoning": False,
                "input": ["text"],
            }
        if model.get("vision") and "image" not in entry.get("input", []):
            entry["input"] = ["text", "image"]
        if model.get("reasoning"):
            entry["reasoning"] = True
        synced.append(entry)
    provider["models"] = synced
    config_path.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return True


def _opencode_variants(model: dict) -> dict | None:
    if model.get("reasoning") is False or model.get("reasoning_fallback"):
        return None
    efforts = model.get("reasoning_efforts")
    if not isinstance(efforts, list):
        efforts = []
    if not efforts and not model.get("reasoning_off") and not model.get("reasoning_on"):
        return None
    variants = {}
    if model.get("reasoning_off"):
        off_value = model.get("reasoning_off_value", "none")
        variants[off_value] = {"reasoningEffort": off_value}
    for effort in efforts:
        if isinstance(effort, str) and effort:
            variants[effort] = {"reasoningEffort": effort}
    if model.get("reasoning_on") and not efforts:
        # Ollama's boolean-only thinking models accept the documented
        # compatibility effort "low" as an on switch.
        variants["on"] = {"reasoningEffort": "low"}
    return variants or None


def _apply_opencode_model_metadata(entry: dict, model: dict) -> None:
    inputs = model.get("input_modalities")
    if not isinstance(inputs, list) or not inputs:
        vision = model.get("vision")
        if isinstance(vision, bool):
            inputs = ["text", "image"] if vision else ["text"]
    if isinstance(inputs, list) and inputs:
        entry["attachment"] = "image" in inputs
        entry["modalities"] = {"input": list(inputs), "output": ["text"]}
    if model.get("reasoning_fallback"):
        reasoning = model.get("reasoning")
        if isinstance(reasoning, bool):
            entry["reasoning"] = reasoning
        else:
            entry.pop("reasoning", None)
        entry.pop("variants", None)
    else:
        reasoning = model.get("reasoning")
        if isinstance(reasoning, bool):
            entry["reasoning"] = reasoning
            if not reasoning:
                entry.pop("variants", None)
        variants = _opencode_variants(model)
        if variants:
            entry["variants"] = variants
        elif "reasoning_efforts" in model:
            entry.pop("variants", None)
    # Local models must not carry OpenCode `limit` metadata; each client
    # derives/uses its own defaults instead.
    entry.pop("limit", None)


def update_opencode_provider(
    config: dict,
    provider_name: str,
    models: list[dict],
    base_url: str | None = None,
    override_url: bool = False,
) -> None:
    providers = config.setdefault("provider", {})
    provider = providers.setdefault(provider_name, {})
    if provider_name == "ollama":
        provider.setdefault("npm", "@ai-sdk/openai-compatible")
        provider.setdefault("name", "Ollama (local)")
        provider.setdefault("options", {"baseURL": "http://localhost:11434/v1"})
    else:
        provider.setdefault("npm", "@ai-sdk/openai-compatible")
        provider.setdefault("name", "LM Studio (local)")
        provider.setdefault("options", {})
        if override_url and base_url:
            provider["options"]["baseURL"] = lm_studio_v1_url(base_url)
        else:
            provider["options"].setdefault(
                "baseURL", lm_studio_v1_url(base_url or DEFAULT_LM_STUDIO_URL)
            )

    existing = provider.get("models", {})
    if not isinstance(existing, dict):
        existing = {}
    new_models = {}
    for model in models:
        model_id = model["id"]
        entry = existing.get(model_id, {})
        if not isinstance(entry, dict):
            entry = {}
        entry.pop("limit", None)
        entry.setdefault("name", model_id)
        _apply_opencode_model_metadata(entry, model)
        new_models[model_id] = entry
    provider["models"] = new_models
    # Never keep a whitelist: it would hide models the endpoint reports.
    provider.pop("whitelist", None)


def legacy_main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync local Ollama and LM Studio models into OpenCode and pi-agent."
    )
    parser.add_argument(
        "--source",
        choices=("ollama", "lmstudio", "both"),
        default="both",
        help="provider to sync (default: both; unavailable servers are skipped)",
    )
    parser.add_argument(
        "--lmstudio-url",
        default=None,
        help="LM Studio server root URL (default: LM_STUDIO_BASE_URL or http://localhost:1234)",
    )
    args = parser.parse_args()

    config_path = find_config()
    if config_path is None:
        print(
            "error: no opencode config found in "
            f"{CONFIG_DIR} (expected opencode.json or opencode.jsonc)",
            file=sys.stderr,
        )
        sys.exit(1)

    raw = config_path.read_text(encoding="utf-8")
    try:
        config = json.loads(strip_jsonc_comments(raw))
    except json.JSONDecodeError as e:
        print(f"error: could not parse {config_path}: {e}", file=sys.stderr)
        sys.exit(1)

    sources = ("ollama", "lmstudio") if args.source == "both" else (args.source,)
    synced_sources = []
    errors = []
    for source in sources:
        if source == "ollama":
            try:
                models = get_ollama_models()
                if not models:
                    raise RuntimeError("`ollama list` returned no models")
                update_opencode_provider(config, "ollama", models)
                if sync_pi_config(PI_CONFIG, "ollama", models):
                    print(f"updated {PI_CONFIG} (ollama)")
                synced_sources.append((source, models))
            except (RuntimeError, OSError) as exc:
                errors.append(f"ollama: {exc}")
        else:
            explicit_url = args.lmstudio_url or os.environ.get("LM_STUDIO_BASE_URL")
            base_url = explicit_url or DEFAULT_LM_STUDIO_URL
            api_key = os.environ.get("LM_STUDIO_API_KEY")
            try:
                models = get_lm_studio_models(base_url, api_key)
                if not models:
                    raise RuntimeError("LM Studio returned no LLM models")
                update_opencode_provider(
                    config, "lmstudio", models, base_url, override_url=bool(explicit_url)
                )
                if sync_pi_config(
                    PI_CONFIG,
                    "lmstudio",
                    models,
                    base_url,
                    api_key,
                    override_url=bool(explicit_url),
                ):
                    print(f"updated {PI_CONFIG} (lmstudio)")
                synced_sources.append((source, models))
            except (RuntimeError, OSError, ValueError) as exc:
                errors.append(f"lmstudio: {exc}")

    if not synced_sources:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        sys.exit(1)

    if config_path.suffix == ".jsonc":
        body = json.dumps(config, indent=2, ensure_ascii=False)
        body = body.replace("\n  \"$schema\"", "\n  \"$schema\"", 1)
        lines = body.splitlines()
        for i, line in enumerate(lines):
            if '"$schema"' in line:
                lines.insert(i + 1, "  // Updated by locall-llm-installer")
                break
        body = "\n".join(lines)
    else:
        body = json.dumps(config, indent=2, ensure_ascii=False)

    config_path.write_text(body + "\n", encoding="utf-8")
    print(f"updated {config_path}")
    for source, models in synced_sources:
        print(f"synced {source} {len(models)} model(s): {', '.join(m['id'] for m in models)}")
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)


# The endpoint-aware entrypoint intentionally replaces the earlier single-host
# sync behavior while retaining its JSON/JSONC parsing helpers above.
def _endpoint_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    return root[:-3] if root.endswith("/v1") else root


def canonical_provider_identity(base_url: str) -> tuple[str, str] | None:
    """Return the strict OpenCode identity for a supported local host:port."""
    if not isinstance(base_url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(base_url.strip())
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not host:
        return None
    service = LOCAL_SERVICES_BY_PORT.get(port)
    if service is None:
        return None
    service_key, display_name = service
    host = host.lower()
    return f"{host}-{service_key}", f"{host} {display_name}"


def canonicalize_opencode_providers(providers: dict) -> list[str]:
    """Remove supported local provider entries whose key or name is noncanonical."""
    if not isinstance(providers, dict):
        return []
    removed = []
    for provider_key, provider in list(providers.items()):
        if not isinstance(provider, dict):
            continue
        options = provider.get("options")
        base_url = options.get("baseURL") if isinstance(options, dict) else None
        canonical = canonical_provider_identity(base_url)
        if canonical is None:
            continue
        expected_key, expected_name = canonical
        if provider_key != expected_key or provider.get("name") != expected_name:
            del providers[provider_key]
            removed.append(provider_key)
    return removed


def _endpoint_identity(base_url: str) -> tuple[str, int] | None:
    """Return the host and explicit/default port for duplicate detection."""
    if not isinstance(base_url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(base_url.strip())
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not host:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return host.lower(), port


def canonical_pi_provider_name(name: str, base_url: str) -> str:
    """Use the strict host-service key when the endpoint is a supported service."""
    canonical = canonical_provider_identity(base_url)
    return canonical[0] if canonical is not None else name


def _codex_provider_id(name: str, base_url: str) -> str:
    """Build a stable, TOML-safe Codex provider id for a local endpoint."""
    canonical = canonical_provider_identity(base_url)
    if canonical is not None:
        identity = canonical[0]
    else:
        identity = name
    slug = re.sub(r"[^A-Za-z0-9_]+", "_", identity).strip("_").lower()
    return f"local_{slug or 'endpoint'}"


def _toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def get_codex_bundled_model_catalog() -> dict:
    """Load Codex's bundled model catalog without refreshing network data."""
    try:
        result = subprocess.run(
            ["codex", "debug", "models", "--bundled"],
            capture_output=True,
            text=True,
            check=True,
        )
        catalog = json.loads(result.stdout)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"could not read Codex's bundled model catalog: {exc}") from exc
    if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
        raise ValueError("Codex bundled model catalog did not contain a models list")
    return catalog


def _codex_effort_presets(model: dict) -> tuple[list[dict], str | None]:
    """Convert discovered model reasoning metadata to Codex's model-catalog shape."""
    efforts = model.get("reasoning_efforts")
    names = []
    if isinstance(efforts, list):
        names.extend(
            item.strip()
            for item in efforts
            if isinstance(item, str) and item.strip()
        )
    if model.get("reasoning_off") and names:
        off_value = model.get("reasoning_off_value", "none")
        if isinstance(off_value, str) and off_value.strip():
            names.insert(0, off_value.strip())
    if not names and model.get("reasoning_on"):
        if model.get("reasoning_off"):
            names.append("none")
        names.append("low")
    if model.get("reasoning") is False:
        names = []
    names = list(dict.fromkeys(names))
    descriptions = {
        "none": "Reasoning disabled",
        "off": "Reasoning disabled",
        "minimal": "Minimal reasoning effort",
        "low": "Low reasoning effort",
        "medium": "Medium reasoning effort",
        "high": "High reasoning effort",
        "xhigh": "Extra-high reasoning effort",
        "max": "Maximum reasoning effort",
        "ultra": "Ultra reasoning effort",
        "persistent": "Persistent reasoning effort",
    }
    presets = [
        {
            "effort": effort,
            "description": descriptions.get(
                effort.lower(), "Reported by the local model"
            ),
        }
        for effort in names
    ]
    default = model.get("reasoning_default")
    if isinstance(default, bool):
        default = "low" if default else "none"
    if not isinstance(default, str) or default not in names:
        default = names[0] if names else None
    return presets, default


def merge_codex_model_catalog(
    base_catalog: dict,
    discovered: dict[str, tuple[str, list[dict]]],
) -> dict:
    """Merge discovered local models into a Codex catalog with model-specific efforts."""
    catalog = json.loads(json.dumps(base_catalog))
    rows = catalog.get("models")
    if not isinstance(rows, list):
        raise ValueError("Codex model catalog did not contain a models list")
    template = next((row for row in rows if isinstance(row, dict)), None)
    if template is None and any(models for _, models in discovered.values()):
        raise ValueError("Codex model catalog has no model template for local entries")

    by_slug = {
        row.get("slug"): index
        for index, row in enumerate(rows)
        if isinstance(row, dict) and isinstance(row.get("slug"), str)
    }
    next_priority = max(
        (
            row.get("priority", 0)
            for row in rows
            if isinstance(row, dict)
            and isinstance(row.get("priority", 0), int)
        ),
        default=0,
    ) + 1
    for provider_name, (_base_url, models) in discovered.items():
        for model in models:
            model_id = model["id"]
            entry = dict(template)
            entry["slug"] = model_id
            entry["display_name"] = model.get("display_name") or model_id
            entry["description"] = f"Local model from {provider_name}"
            entry["visibility"] = "list"
            entry["supported_in_api"] = True
            entry["priority"] = next_priority
            next_priority += 1
            presets, default = _codex_effort_presets(model)
            entry["supported_reasoning_levels"] = presets
            entry["default_reasoning_level"] = default
            context = model.get("context")
            if isinstance(context, int) and not isinstance(context, bool) and context > 0:
                entry["context_window"] = context
                entry["max_context_window"] = context
            inputs = model.get("input_modalities")
            if isinstance(inputs, list) and inputs:
                entry["input_modalities"] = inputs
            if model_id in by_slug:
                rows[by_slug[model_id]] = entry
            else:
                by_slug[model_id] = len(rows)
                rows.append(entry)
    return catalog


def _upsert_codex_catalog_setting(text: str, catalog_path: Path) -> str:
    """Set Codex's top-level model catalog path without rewriting other TOML."""
    setting = f"model_catalog_json = {_toml_quote(str(catalog_path))}"
    first_table = re.search(r"(?m)^[ \t]*\[", text)
    root_end = first_table.start() if first_table else len(text)
    root = text[:root_end]
    suffix = text[root_end:]
    assignment = re.compile(r"(?m)^[ \t]*model_catalog_json[ \t]*=.*$")
    if assignment.search(root):
        root = assignment.sub(setting, root, count=1)
    else:
        root = setting + ("\n" if not root or root.startswith("\n") else "\n" + root)
    return root + suffix


def _upsert_codex_provider(text: str, provider_id: str, display_name: str, base_url: str) -> str:
    """Add or update one Codex provider table without rewriting other TOML."""
    section = f"[model_providers.{provider_id}]"
    start_match = re.search(rf"(?m)^[ \t]*{re.escape(section)}[ \t]*(?:#.*)?$", text)
    values = {
        "name": _toml_quote(display_name),
        "base_url": _toml_quote(base_url),
        "wire_api": '"responses"',
    }
    if start_match:
        start = start_match.end()
        next_table = re.search(r"(?m)^[ \t]*\[", text[start:])
        end = start + next_table.start() if next_table else len(text)
        block = text[start:end]
        for key, value in values.items():
            assignment = re.compile(rf"(?m)^[ \t]*{key}[ \t]*=.*$")
            if assignment.search(block):
                if key != "name":
                    block = assignment.sub(f"{key} = {value}", block, count=1)
            else:
                block = block.rstrip() + f"\n{key} = {value}\n"
        return text[:start] + block + text[end:]

    addition = "\n" if text.endswith("\n\n") or not text else ("\n\n" if text.endswith("\n") else "\n\n")
    addition += section + "\n"
    addition += f"name = {values['name']}\n"
    addition += f"base_url = {values['base_url']}\n"
    addition += f"wire_api = {values['wire_api']}\n"
    return text + addition


def sync_codex_config(config_path: Path, discovered: dict[str, tuple[str, list[dict]]]) -> bool:
    """Register local providers and their per-model effort choices in Codex."""
    if not discovered:
        return False
    try:
        text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    except OSError as exc:
        print(f"warning: could not read Codex config {config_path}: {exc}", file=sys.stderr)
        return False

    catalog_path = CODEX_MODEL_CATALOG
    configured_catalog = re.search(
        r'(?m)^[ \t]*model_catalog_json[ \t]*=[ \t]*("([^"\\]*(?:\\.[^"\\]*)*)")',
        text,
    )
    if configured_catalog:
        try:
            catalog_path = Path(json.loads(configured_catalog.group(1))).expanduser()
        except json.JSONDecodeError:
            pass
    use_bundled_catalog = catalog_path == CODEX_MODEL_CATALOG
    if catalog_path.exists() and not use_bundled_catalog:
        try:
            base_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"warning: could not read Codex model catalog {catalog_path}: {exc}", file=sys.stderr)
            return False
    else:
        try:
            base_catalog = get_codex_bundled_model_catalog()
        except (RuntimeError, ValueError) as exc:
            print(f"warning: {exc}", file=sys.stderr)
            if catalog_path.exists():
                try:
                    base_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    base_catalog = None
            else:
                base_catalog = None

    updated = text
    for name, (base_url, _models) in discovered.items():
        canonical = canonical_provider_identity(base_url)
        display_name = canonical[1] if canonical else name.replace("-", " ").title()
        provider_id = _codex_provider_id(name, base_url)
        root = base_url.rstrip("/")
        codex_url = root if root.endswith("/v1") else root + "/v1"
        updated = _upsert_codex_provider(updated, provider_id, display_name, codex_url)

    if base_catalog is not None:
        try:
            state_path = config_path.parent / "local-model-catalog-state.json"
            try:
                previous_state = json.loads(state_path.read_text(encoding="utf-8"))
                if not isinstance(previous_state, dict):
                    previous_state = {}
            except FileNotFoundError:
                previous_state = {}
            except (OSError, json.JSONDecodeError) as exc:
                print(
                    f"warning: could not read Codex local catalog state {state_path}: {exc}",
                    file=sys.stderr,
                )
                previous_state = {}

            refreshed_provider_ids = {
                _codex_provider_id(name, base_url)
                for name, (base_url, _models) in discovered.items()
            }
            preserved_slugs = {
                model_id
                for provider_id, model_ids in previous_state.items()
                if provider_id not in refreshed_provider_ids
                and isinstance(model_ids, list)
                for model_id in model_ids
                if isinstance(model_id, str)
            }
            replaced_slugs = {
                model_id
                for provider_id, model_ids in previous_state.items()
                if provider_id in refreshed_provider_ids
                and isinstance(model_ids, list)
                for model_id in model_ids
                if isinstance(model_id, str) and model_id not in preserved_slugs
            }
            if replaced_slugs:
                base_catalog = dict(base_catalog)
                base_catalog["models"] = [
                    row
                    for row in base_catalog.get("models", [])
                    if not isinstance(row, dict)
                    or row.get("slug") not in replaced_slugs
                ]

            catalog = merge_codex_model_catalog(base_catalog, discovered)
            catalog_path.parent.mkdir(parents=True, exist_ok=True)
            catalog_path.write_text(
                json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            next_state = {
                provider_id: model_ids
                for provider_id, model_ids in previous_state.items()
                if provider_id not in refreshed_provider_ids
            }
            next_state.update({
                _codex_provider_id(name, base_url): [model["id"] for model in models]
                for name, (base_url, models) in discovered.items()
            })
            state_path.write_text(
                json.dumps(next_state, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            updated = _upsert_codex_catalog_setting(updated, catalog_path)
        except (OSError, ValueError, TypeError) as exc:
            print(f"warning: could not update Codex model catalog {catalog_path}: {exc}", file=sys.stderr)

    if updated == text:
        return True
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(updated if updated.endswith("\n") else updated + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"warning: could not update Codex config {config_path}: {exc}", file=sys.stderr)
        return False
    print(f"updated {config_path}")
    return True


def remove_pi_provider_aliases(
    providers: dict, base_url: str, provider_name: str
) -> list[str]:
    """Drop stale aliases in pi-agent that point to the same local endpoint."""
    if not isinstance(providers, dict):
        return []
    if canonical_provider_identity(base_url) is None:
        return []
    target = _endpoint_identity(base_url)
    if target is None:
        return []
    removed = []
    for key, provider in list(providers.items()):
        if key == provider_name or not isinstance(provider, dict):
            continue
        if _endpoint_identity(provider.get("baseUrl")) == target:
            del providers[key]
            removed.append(key)
    return removed


def canonicalize_config_file(config_path: Path, dry_run: bool = False) -> list[str]:
    """Remove noncanonical supported local providers, optionally without writing."""
    config = json.loads(strip_jsonc_comments(config_path.read_text(encoding="utf-8")))
    providers = config.get("provider")
    if not isinstance(providers, dict):
        return []
    removed = canonicalize_opencode_providers(providers)
    if not removed or dry_run:
        return removed

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    backup_path = config_path.with_name(
        f"{config_path.name}.bak.local-model-cleanup.{timestamp}"
    )
    suffix = 1
    while backup_path.exists():
        backup_path = config_path.with_name(
            f"{config_path.name}.bak.local-model-cleanup.{timestamp}.{suffix}"
        )
        suffix += 1
    shutil.copy2(config_path, backup_path)
    config_path.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"backup: {backup_path}")
    return removed


def _rows_from_payload(payload) -> list | None:
    """Return API rows, or None when the payload has no recognized model list.

    An explicit empty list (or null list) is an authoritative empty snapshot;
    it must not be confused with an unrecognized response or a failed query.
    """
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return None
    for key in ("data", "models"):
        if key in payload:
            rows = payload[key]
            if rows is None:
                return []
            if isinstance(rows, list):
                return rows
    return None


def _normalize_reasoning_options(options: list, default=None) -> dict:
    """Normalize an engine's exact reasoning options without inventing levels."""
    if not options:
        return {}
    efforts = []
    off_value = None
    reasoning_on = False
    for option in options:
        if isinstance(option, bool):
            if option:
                reasoning_on = True
            else:
                off_value = "none"
            continue
        if not isinstance(option, str) or not option.strip():
            continue
        value = option.strip()
        if value.lower() in {"off", "none"}:
            off_value = value
        else:
            efforts.append(value)
            if value.lower() in {"on", "true"}:
                reasoning_on = True

    if not efforts and off_value is None and not reasoning_on:
        return {}
    result = {
        "reasoning": bool(efforts or reasoning_on),
        "reasoning_efforts": efforts,
        "reasoning_off": off_value is not None,
        "reasoning_on": reasoning_on,
    }
    if off_value is not None:
        result["reasoning_off_value"] = off_value
    if isinstance(default, (str, bool)):
        result["reasoning_default"] = default
    return result


def _normalize_model(row) -> dict | None:
    if not isinstance(row, dict) or (row.get("type") or row.get("model_type")) == "embedding":
        return None
    model_id = row.get("key") or row.get("id") or row.get("model") or row.get("name")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    model_id = model_id.strip()
    if "embed" in model_id.lower():
        return None
    entry = {"id": model_id}
    display = row.get("display_name")
    if isinstance(display, str) and display.strip() and display.strip() != model_id:
        entry["display_name"] = display.strip()
    mtype = row.get("type") or row.get("model_type")
    if isinstance(mtype, str) and mtype:
        entry["type"] = mtype
    # llama.cpp router mode reports a load state per registered model; keep it
    # for display only. Never infer a context window or tool support from it.
    status = row.get("status") or row.get("state")
    if isinstance(status, str) and status.strip():
        entry["status"] = status.strip()
    for field in ("max_model_len", "context_length", "max_context_length", "max_context"):
        value = row.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            entry["context"] = value
            break
    capabilities = row.get("capabilities")
    if not isinstance(capabilities, dict):
        capabilities = {}
    inputs = row.get("input_modalities")
    if not (
        isinstance(inputs, list)
        and inputs
        and all(isinstance(item, str) for item in inputs)
    ):
        inputs = capabilities.get("input_modalities")
    if isinstance(inputs, list) and inputs and all(isinstance(item, str) for item in inputs):
        entry["input_modalities"] = list(dict.fromkeys(inputs))
    vision = row.get("vision")
    if not isinstance(vision, bool):
        capability_vision = capabilities.get("vision")
        if isinstance(capability_vision, bool):
            vision = capability_vision
        else:
            image_input = capabilities.get("image_input")
            if isinstance(image_input, bool):
                vision = image_input
    if isinstance(vision, bool):
        entry["vision"] = vision
        entry.setdefault(
            "input_modalities", ["text", "image"] if vision else ["text"]
        )
    reasoning = row.get("reasoning")
    if not isinstance(reasoning, (bool, dict)):
        reasoning = capabilities.get("reasoning")
    if isinstance(reasoning, bool):
        entry["reasoning"] = reasoning
    elif isinstance(reasoning, dict):
        allowed_options = reasoning.get("allowed_options")
        if isinstance(allowed_options, list):
            entry.update(
                _normalize_reasoning_options(
                    allowed_options,
                    reasoning.get("default"),
                )
            )
        else:
            thinks = reasoning.get("thinks")
            efforts = reasoning.get("efforts")
            if isinstance(thinks, bool):
                entry["reasoning"] = thinks
            elif isinstance(efforts, list) and efforts:
                entry["reasoning"] = True
            if isinstance(efforts, list) and all(isinstance(item, str) for item in efforts):
                entry["reasoning_efforts"] = list(efforts)
            if isinstance(reasoning.get("off"), bool):
                entry["reasoning_off"] = reasoning["off"]
            if isinstance(reasoning.get("default"), (str, bool)):
                entry["reasoning_default"] = reasoning["default"]

    thinking = row.get("thinking")
    if isinstance(thinking, dict) and isinstance(thinking.get("values"), list):
        entry.update(
            _normalize_reasoning_options(
                thinking["values"],
                thinking.get("default"),
            )
        )
    _apply_lm_studio_reasoning_override(row, entry)
    return entry


def _apply_lm_studio_reasoning_override(row: dict, entry: dict) -> None:
    if row.get("format") not in {"gguf", "mlx"}:
        return
    text = " ".join(
        str(row.get(field) or "")
        for field in ("key", "id", "display_name", "architecture")
    )
    for override in LM_STUDIO_REASONING_OVERRIDES:
        if not override["pattern"].search(text):
            continue
        exclude = override.get("exclude")
        if exclude is not None and exclude.search(text):
            continue
        normalized = _normalize_reasoning_options(
            override["allowed_options"], override.get("default")
        )
        if not normalized:
            continue
        entry.update(normalized)
        entry["reasoning_source"] = f"{override['name']} override"
        return


def _copy_reasoning_metadata(target: dict, source: dict, source_name: str) -> bool:
    fields = (
        "reasoning",
        "reasoning_efforts",
        "reasoning_off",
        "reasoning_off_value",
        "reasoning_on",
        "reasoning_default",
    )
    found = False
    for field in fields:
        if field in source:
            target[field] = source[field]
            found = True
    if found:
        target["reasoning_source"] = source_name
    return found


def _mark_reasoning_fallback(model: dict, reason: str) -> None:
    if model.get("reasoning") is False:
        return
    if model.get("reasoning_efforts") or model.get("reasoning_on"):
        return
    model["reasoning_efforts"] = []
    model["reasoning_fallback"] = reason


def discover_models(
    base_url: str,
    api_key: str | None = None,
    provider_hint: str = "",
) -> tuple[list[dict], str | None]:
    """Query an endpoint the way its own API exposes models.

    Tries the native paths first (LM Studio ``/api/v1/models``, Ollama
    ``/api/tags``, llama.cpp router ``/models``) and falls back to the
    OpenAI-compatible ``/v1/models`` (also used by Splash). The llama.cpp router ``/models`` path is
    preferred over ``/v1/models`` because it lists every registered model,
    including ones not currently loaded in memory.
    Returns ``(models, source_url_or_error)``.
    """
    root = _endpoint_root(base_url)
    candidates = (
        f"{root}/api/v1/models",
        f"{root}/api/tags",
        f"{root}/models",
        f"{root}/v1/models",
    )
    errors = []
    for url in candidates:
        try:
            payload = fetch_json(url, api_key)
        except (OSError, ValueError, urllib.error.HTTPError, urllib.error.URLError) as exc:
            errors.append(f"{url} ({exc})")
            continue
        rows = _rows_from_payload(payload)
        if rows is None:
            errors.append(f"{url} (response has no recognized model list)")
            continue
        models = []
        seen = set()
        for row in rows:
            entry = _normalize_model(row)
            if entry and entry["id"] not in seen:
                seen.add(entry["id"])
                models.append(entry)
        source_path = urllib.parse.urlsplit(url).path
        if source_path.endswith("/api/tags") and _looks_like_ollama(
            provider_hint, base_url
        ):
            for model in models:
                try:
                    details = post_json(
                        f"{root}/api/show",
                        {"model": model["id"]},
                        api_key,
                    )
                except (OSError, ValueError, urllib.error.HTTPError, urllib.error.URLError):
                    _mark_reasoning_fallback(
                        model, "Ollama /api/show unavailable for this model"
                    )
                    continue

                capabilities = details.get("capabilities")
                if isinstance(capabilities, list) and "thinking" not in capabilities:
                    model["reasoning"] = False
                    model["reasoning_source"] = "Ollama /api/show"
                    continue
                if isinstance(capabilities, list) and "thinking" in capabilities:
                    model["reasoning"] = True
                normalized = _normalize_model({"id": model["id"], **details})
                if not _copy_reasoning_metadata(
                    model, normalized or {}, "Ollama /api/show"
                ):
                    _mark_reasoning_fallback(
                        model, "Ollama /api/show did not report thinking levels"
                    )
        elif (
            source_path.endswith("/models")
            and not source_path.endswith("/v1/models")
            and _looks_like_llamacpp(provider_hint, base_url)
        ):
            for model in models:
                props_query = urllib.parse.urlencode({
                    "model": model["id"],
                    "autoload": "false",
                })
                try:
                    props = fetch_json(f"{root}/props?{props_query}", api_key)
                except (OSError, ValueError, urllib.error.HTTPError, urllib.error.URLError):
                    _mark_reasoning_fallback(
                        model,
                        "llama.cpp /props unavailable with autoload disabled",
                    )
                    continue
                caps = props.get("chat_template_caps")
                if isinstance(caps, dict) and isinstance(
                    caps.get("supports_reasoning_effort"), bool
                ):
                    model["reasoning"] = caps["supports_reasoning_effort"]
                    model["reasoning_source"] = "llama.cpp /props"
                levels = caps.get("reasoning_effort_levels") if isinstance(caps, dict) else None
                if isinstance(levels, list) and levels:
                    normalized = _normalize_model({
                        "id": model["id"],
                        "reasoning": {"allowed_options": levels},
                    })
                    _copy_reasoning_metadata(
                        model, normalized or {}, "llama.cpp /props"
                    )
                else:
                    _mark_reasoning_fallback(
                        model,
                        "llama.cpp /props did not report reasoning levels",
                    )

        for model in models:
            if "reasoning_source" not in model and "reasoning_fallback" not in model:
                efforts = model.get("reasoning_efforts")
                has_reasoning_metadata = (
                    isinstance(model.get("reasoning"), bool)
                    or (isinstance(efforts, list) and bool(efforts))
                    or model.get("reasoning_off") is True
                )
                if has_reasoning_metadata:
                    model["reasoning_source"] = url
                else:
                    _mark_reasoning_fallback(
                        model, f"{source_path} did not report reasoning options"
                    )
        # The first successfully parsed API response is the authoritative
        # snapshot, including a valid empty list. Do not fall through to another
        # endpoint shape and accidentally preserve stale models.
        return models, url
    return [], None


def check_health(base_url: str, api_key: str | None = None) -> str | None:
    """Best-effort ``GET /health`` probe (llama.cpp). Returns status or None."""
    root = _endpoint_root(base_url)
    try:
        payload = fetch_json(f"{root}/health", api_key)
    except (OSError, ValueError, urllib.error.HTTPError, urllib.error.URLError):
        return None
    status = payload.get("status")
    return status if isinstance(status, str) and status.strip() else "ok"


def _looks_like_llamacpp(name: str, url: str) -> bool:
    """True when an endpoint is (or is named like) a llama.cpp server."""
    lowered = name.lower()
    if any(marker in lowered for marker in ("llamacpp", "llama-cpp", "llama.cpp")):
        return True
    try:
        return urllib.parse.urlsplit(url).port == LLAMA_CPP_PORT
    except ValueError:
        return False


def _looks_like_ollama(name: str, url: str) -> bool:
    if "ollama" in name.lower():
        return True
    try:
        return urllib.parse.urlsplit(url).port == OLLAMA_PORT
    except ValueError:
        return False


def _host_endpoints(host: str) -> dict[str, str]:
    """Expand a bare host (or host:port) into named endpoints."""
    value = host.strip()
    if not value:
        return {}
    if "://" in value:
        value = value.split("://", 1)[1]
    if ":" in value:
        name, port = value.rsplit(":", 1)
        return {f"{name}-{port}": f"http://{value}"}
    return {
        f"{value}-ollama": f"http://{value}:{OLLAMA_PORT}",
        f"{value}-lmstudio": f"http://{value}:{LM_STUDIO_PORT}",
        f"{value}-llamacpp": f"http://{value}:{LLAMA_CPP_PORT}",
        f"{value}-splash": f"http://{value}:{SPLASH_PORT}",
    }


def _reasoning_summary(model: dict) -> str:
    fallback = model.get("reasoning_fallback")
    if isinstance(fallback, str) and fallback:
        return (
            "  [WARNING: reasoning fallback: OpenCode defaults; "
            f"Pi agent defaults when configured ({fallback})]"
        )
    if model.get("reasoning") is False:
        return "  [reasoning: not supported]"
    options = []
    if model.get("reasoning_off"):
        options.append(model.get("reasoning_off_value", "none"))
    efforts = model.get("reasoning_efforts")
    if isinstance(efforts, list):
        options.extend(item for item in efforts if isinstance(item, str) and item)
    if model.get("reasoning_on") and not efforts:
        options.append("on")
    source = model.get("reasoning_source")
    if options:
        suffix = f"  [reasoning options: {', '.join(options)}"
        if isinstance(source, str) and source:
            suffix += f"; source: {source}"
        return suffix + "]"
    return ""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Discover models on any Ollama/LM Studio/llama.cpp/Splash endpoint and sync them into OpenCode and pi-agent."
    )
    parser.add_argument(
        "--host", action="append", metavar="HOST[:PORT]",
        help=f"host or host:port to probe (Ollama :11434, LM Studio :1234, llama.cpp :{LLAMA_CPP_PORT}, Splash :{SPLASH_PORT}); repeatable",
    )
    parser.add_argument(
        "--mac-host", type=parse_host,
        help="alias for --host, named mac-ollama/mac-lmstudio",
    )
    parser.add_argument(
        "--games-host", type=parse_host,
        help="alias for --host, named games-ollama/games-lmstudio",
    )
    parser.add_argument(
        "--llamacpp-host", type=parse_host,
        help=f"llama.cpp server host (OpenAI-compatible, port {LLAMA_CPP_PORT})",
    )
    parser.add_argument(
        "--endpoint", action="append", metavar="NAME=URL",
        help="explicit endpoint; repeat as NAME=http://host:port",
    )
    parser.add_argument(
        "--list", action="store_true",
        help="only list the models each endpoint reports; write no config",
    )
    parser.add_argument(
        "--canonicalize", action="store_true",
        help="offline: remove noncanonical providers for supported local service ports",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="with --canonicalize, report removals without writing or creating a backup",
    )
    args = parser.parse_args()
    if args.dry_run and not args.canonicalize:
        parser.error("--dry-run requires --canonicalize")
    if args.canonicalize:
        if args.list or args.endpoint or args.host or args.mac_host or args.games_host or args.llamacpp_host:
            parser.error("--canonicalize is an offline mode and cannot be combined with discovery options")
        config_path = find_config()
        if config_path is None:
            print(f"error: no opencode config found in {CONFIG_DIR}", file=sys.stderr)
            sys.exit(1)
        try:
            removed = canonicalize_config_file(config_path, dry_run=args.dry_run)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: could not canonicalize {config_path}: {exc}", file=sys.stderr)
            sys.exit(1)
        if removed:
            action = "would remove" if args.dry_run else "removed"
            print(f"{action} noncanonical local provider(s): {', '.join(removed)}")
        else:
            print("No noncanonical supported local providers found.")
        return
    if args.endpoint and (args.host or args.mac_host or args.games_host or args.llamacpp_host):
        parser.error("use --endpoint or --host/--mac-host/--games-host/--llamacpp-host, not both")

    endpoints: dict[str, str] = {}
    if args.endpoint:
        for item in args.endpoint:
            name, separator, url = item.partition("=")
            if not separator or not name.strip() or not url.startswith(("http://", "https://")):
                parser.error("--endpoint must be NAME=http(s)://HOST:PORT")
            endpoints[name.strip()] = url.rstrip("/")
    else:
        endpoints.update(default_endpoints(args.mac_host, args.games_host, args.llamacpp_host))
        for host in args.host or []:
            endpoints.update(_host_endpoints(host))
    if not endpoints:
        print(
            "No endpoints configured. Pass --host, --mac-host/--games-host/--llamacpp-host or --endpoint.",
            file=sys.stderr,
        )
        sys.exit(1)

    api_key = os.environ.get("LOCAL_LLM_API_KEY")
    discovered: dict[str, tuple[str, list[dict]]] = {}
    for name, base_url in endpoints.items():
        if _looks_like_llamacpp(name, base_url):
            health = check_health(base_url, api_key)
            print(f"health {name}: {health or 'unreachable'}")
        models, source = discover_models(base_url, api_key, name)
        if source is None:
            print(f"skip {name}: no valid model-list response ({base_url})", file=sys.stderr)
            continue
        discovered[name] = (base_url, models)
        print(f"found {len(models)} model(s) on {name} via {source}:")
        for model in models:
            label = model.get("display_name")
            status = model.get("status")
            suffix = ""
            if label:
                suffix += f"  ({label})"
            if status:
                suffix += f"  [{status}]"
            suffix += _reasoning_summary(model)
            print(f"  - {model['id']}{suffix}")

    if args.list:
        print("\n--list: discovery only; no config written.")
        return

    config_path = find_config()
    if config_path is None:
        print(f"error: no opencode config found in {CONFIG_DIR}", file=sys.stderr)
        sys.exit(1)
    try:
        removed = canonicalize_config_file(config_path)
        if removed:
            print(f"removed noncanonical local provider(s): {', '.join(removed)}")
        config = json.loads(strip_jsonc_comments(config_path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: could not canonicalize or parse {config_path}: {exc}", file=sys.stderr)
        sys.exit(1)

    if not discovered:
        print(
            "No endpoints returned a valid model list; existing canonical model lists were preserved.",
            file=sys.stderr,
        )
        sys.exit(1)

    providers = config.setdefault("provider", {})
    for name, (base_url, models) in discovered.items():
        canonical = canonical_provider_identity(base_url)
        if canonical is None:
            provider_name = name
            display_name = name.replace("-", " ").title()
        else:
            provider_name, display_name = canonical
        provider = providers.setdefault(provider_name, {})
        # A stale whitelist hides installed models from the picker; drop it so
        # every model the endpoint reports stays visible.
        provider.pop("whitelist", None)
        if canonical is None:
            provider.setdefault("name", display_name)
        else:
            provider["name"] = display_name
        provider.setdefault("npm", "@ai-sdk/openai-compatible")
        options = provider.setdefault("options", {})
        root = base_url.rstrip("/")
        options["baseURL"] = root if root.endswith("/v1") else root + "/v1"
        existing = provider.get("models", {})
        if not isinstance(existing, dict):
            existing = {}
        updated = {}
        for model in models:
            prior = existing.get(model["id"])
            entry = dict(prior) if isinstance(prior, dict) else {}
            entry.setdefault("name", model["id"])
            _apply_opencode_model_metadata(entry, model)
            updated[model["id"]] = entry
        provider["models"] = updated

    config_path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"updated {config_path}")

    sync_codex_config(CODEX_CONFIG, discovered)

    if PI_CONFIG.exists():
        try:
            pi_config = json.loads(PI_CONFIG.read_text(encoding="utf-8"))
            pi_providers = pi_config.setdefault("providers", {})
            for name, (base_url, models) in discovered.items():
                provider_name = canonical_pi_provider_name(name, base_url)
                removed_aliases = remove_pi_provider_aliases(
                    pi_providers, base_url, provider_name
                )
                if removed_aliases:
                    print(
                        "removed noncanonical pi-agent provider(s): "
                        + ", ".join(removed_aliases)
                    )
                provider = pi_providers.setdefault(provider_name, {})
                provider.setdefault("api", "openai-completions")
                provider.setdefault("apiKey", os.environ.get("LOCAL_LLM_API_KEY", "local"))
                root = base_url.rstrip("/")
                provider["baseUrl"] = root if root.endswith("/v1") else root + "/v1"
                old_models = provider.get("models", [])
                old_by_id = {
                    row.get("id"): row for row in old_models
                    if isinstance(row, dict) and isinstance(row.get("id"), str)
                } if isinstance(old_models, list) else {}
                synced_models = []
                for model in models:
                    old = old_by_id.get(model["id"])
                    entry = dict(old) if isinstance(old, dict) else {
                        "id": model["id"],
                        "name": model["id"],
                        "reasoning": False,
                        "input": ["text"],
                    }
                    inputs = model.get("input_modalities")
                    if not isinstance(inputs, list) or not inputs:
                        vision = model.get("vision")
                        if isinstance(vision, bool):
                            inputs = ["text", "image"] if vision else ["text"]
                    if isinstance(inputs, list) and inputs:
                        entry["input"] = [item for item in inputs if item in ("text", "image")] or ["text"]
                    reasoning = model.get("reasoning")
                    if model.get("reasoning_fallback"):
                        if isinstance(reasoning, bool):
                            entry["reasoning"] = reasoning
                        else:
                            entry.pop("reasoning", None)
                        entry.pop("thinkingLevelMap", None)
                    elif isinstance(reasoning, bool):
                        entry["reasoning"] = reasoning
                        if reasoning:
                            efforts = model.get("reasoning_efforts")
                            if isinstance(efforts, list):
                                thinking_map = {}
                                if model.get("reasoning_off"):
                                    off_value = model.get("reasoning_off_value", "none")
                                    thinking_map[off_value] = off_value
                                for effort in efforts:
                                    if isinstance(effort, str) and effort:
                                        thinking_map[effort] = effort
                                if model.get("reasoning_on") and not efforts:
                                    thinking_map["on"] = "low"
                                if thinking_map:
                                    entry["thinkingLevelMap"] = thinking_map
                                else:
                                    entry.pop("thinkingLevelMap", None)
                        else:
                            entry.pop("thinkingLevelMap", None)
                    ctx = model.get("context")
                    if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
                        entry["contextWindow"] = ctx
                        entry["maxTokens"] = min(32768, max(1, ctx // 4))
                    synced_models.append(entry)
                provider["models"] = synced_models
            PI_CONFIG.write_text(json.dumps(pi_config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"updated {PI_CONFIG}")
        except (OSError, json.JSONDecodeError) as exc:
            print(f"warning: could not update pi-agent config {PI_CONFIG}: {exc}", file=sys.stderr)
    else:
        print(f"pi-agent config not found; skipped ({PI_CONFIG})")


if __name__ == "__main__":
    main()
