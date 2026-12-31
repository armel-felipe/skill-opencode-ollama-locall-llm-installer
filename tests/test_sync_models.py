import importlib.util
import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "sync_ollama_models.py"
spec = importlib.util.spec_from_file_location("sync_models", SCRIPT)
sync_models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_models)


class GlobalSyncModelsTests(unittest.TestCase):
    def setUp(self):
        self._codex_temp = TemporaryDirectory()
        self.addCleanup(self._codex_temp.cleanup)
        codex_path = Path(self._codex_temp.name) / "config.toml"
        catalog_path = Path(self._codex_temp.name) / "local-model-catalog.json"
        patcher = patch.object(sync_models, "CODEX_CONFIG", codex_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        catalog_patcher = patch.object(sync_models, "CODEX_MODEL_CATALOG", catalog_path)
        catalog_patcher.start()
        self.addCleanup(catalog_patcher.stop)
        bundled_patcher = patch.object(
            sync_models,
            "get_codex_bundled_model_catalog",
            return_value={
                "models": [{
                    "slug": "codex-base",
                    "display_name": "Codex Base",
                    "description": "Bundled baseline",
                    "default_reasoning_level": "medium",
                    "supported_reasoning_levels": [
                        {"effort": "low", "description": "Light"},
                        {"effort": "medium", "description": "Balanced"},
                    ],
                    "shell_type": "unified_exec",
                    "visibility": "list",
                    "supported_in_api": True,
                    "priority": 1,
                }],
            },
        )
        bundled_patcher.start()
        self.addCleanup(bundled_patcher.stop)

    def serve(self, routes, expected_auth=None, request_log=None):
        class Handler(BaseHTTPRequestHandler):
            def respond(self, method, request_body=None):
                if expected_auth and self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                if request_log is not None:
                    request_log.append((method, self.path, request_body))
                route = routes.get((method, self.path), routes.get(self.path))
                if route is None:
                    status, payload = 404, {"error": "not found"}
                elif callable(route):
                    status, payload = route(request_body)
                else:
                    status, payload = route
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.respond("GET")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                request_body = json.loads(raw.decode("utf-8")) if raw else None
                self.respond("POST", request_body)

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_router_models_include_unloaded_registered_models_and_keep_ids(self):
        base_url = self.serve({
            "/models": (200, {"data": [
                {"id": "org/model:Q4_K_M", "status": "loaded", "n_ctx": 32768},
                {"id": "second-model", "status": "unloaded"},
            ]}),
            "/v1/models": (200, {"data": []}),
        })
        models, source = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["org/model:Q4_K_M", "second-model"])
        self.assertEqual(models[0]["status"], "loaded")
        self.assertEqual(models[1]["status"], "unloaded")
        self.assertTrue(source.endswith("/models"))
        self.assertNotIn("context", models[0])

    def test_falls_back_to_openai_v1_models(self):
        base_url = self.serve({"/v1/models": (200, {"data": [{"id": "plain-server-model"}]})})
        models, source = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["plain-server-model"])
        self.assertTrue(source.endswith("/v1/models"))

    def test_skips_embeddings(self):
        base_url = self.serve({"/v1/models": (200, {"data": [
            {"id": "text-embedding-model"}, {"id": "chat-model"},
        ]})})
        models, _ = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["chat-model"])

    def test_bearer_auth_is_used_for_health_and_discovery(self):
        base_url = self.serve({
            "/health": (200, {"status": "ok"}),
            "/models": (200, {"data": [{"id": "private-model"}]}),
        }, expected_auth="Bearer test-secret")
        self.assertEqual(sync_models.check_health(base_url, "test-secret"), "ok")
        models, _ = sync_models.discover_models(base_url, "test-secret")
        self.assertEqual([row["id"] for row in models], ["private-model"])

    def test_health_returns_none_for_unreachable_or_unauthorized(self):
        base_url = self.serve({"/health": (200, {"status": "ok"})}, expected_auth="Bearer required")
        self.assertIsNone(sync_models.check_health(base_url))

    def test_default_endpoints_include_llamacpp(self):
        endpoints = sync_models.default_endpoints(
            mac_host="192.0.2.10", games_host="games.tailnet", llamacpp_host="100.64.0.8"
        )
        self.assertEqual(endpoints["mac-ollama"], "http://192.0.2.10:11434")
        self.assertEqual(endpoints["mac-lmstudio"], "http://192.0.2.10:1234")
        self.assertEqual(endpoints["mac-splash"], "http://192.0.2.10:4321")
        self.assertEqual(endpoints["games-ollama"], "http://games.tailnet:11434")
        self.assertEqual(endpoints["games-lmstudio"], "http://games.tailnet:1234")
        self.assertEqual(endpoints["games-splash"], "http://games.tailnet:4321")
        self.assertEqual(endpoints["llamacpp"], "http://100.64.0.8:18080")

    def test_host_expansion_includes_llamacpp_and_explicit_port(self):
        endpoints = sync_models._host_endpoints("100.64.0.8")
        self.assertEqual(endpoints["100.64.0.8-llamacpp"], "http://100.64.0.8:18080")
        self.assertEqual(endpoints["100.64.0.8-splash"], "http://100.64.0.8:4321")
        self.assertEqual(sync_models._host_endpoints("server:8188"), {"server-8188": "http://server:8188"})

    def test_canonical_provider_identity_uses_supported_ports_and_names(self):
        identity = getattr(sync_models, "canonical_provider_identity", None)
        self.assertTrue(callable(identity), "canonical_provider_identity is not implemented")
        expected = {
            "http://192.0.2.10:1234/v1": (
                "192.0.2.10-lmstudio", "192.0.2.10 Lmstudio"
            ),
            "http://mac.tailnet:11434/v1": (
                "mac.tailnet-ollama", "mac.tailnet Ollama"
            ),
            "http://games.tailnet:18080/v1": (
                "games.tailnet-llamacpp", "games.tailnet Llamacpp"
            ),
            "http://192.0.2.10:4321/v1": (
                "192.0.2.10-splash", "192.0.2.10 Splash"
            ),
        }
        for url, canonical in expected.items():
            with self.subTest(url=url):
                self.assertEqual(identity(url), canonical)

    def test_canonical_provider_identity_handles_v1_and_trailing_slashes(self):
        identity = getattr(sync_models, "canonical_provider_identity", None)
        self.assertTrue(callable(identity), "canonical_provider_identity is not implemented")
        expected = ("192.0.2.10-lmstudio", "192.0.2.10 Lmstudio")
        self.assertEqual(identity("http://192.0.2.10:1234"), expected)
        self.assertEqual(identity("http://192.0.2.10:1234/v1/"), expected)

    def test_canonical_provider_identity_ignores_unsupported_or_invalid_urls(self):
        identity = getattr(sync_models, "canonical_provider_identity", None)
        self.assertTrue(callable(identity), "canonical_provider_identity is not implemented")
        self.assertIsNone(identity("http://custom.example:4567/v1"))
        self.assertIsNone(identity("not a URL"))

    def test_canonicalization_removes_duplicate_alias_and_preserves_canonical_models(self):
        canonicalize = getattr(sync_models, "canonicalize_opencode_providers", None)
        self.assertTrue(callable(canonicalize), "canonicalize_opencode_providers is not implemented")
        models = {"qwen/model": {"name": "Qwen", "limit": {"context": 32768}}}
        providers = {
            "192.0.2.10-lmstudio": {
                "name": "192.0.2.10 Lmstudio",
                "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                "models": models,
            },
            "mac-lmstudio": {
                "name": "Mac Lmstudio",
                "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                "models": {"stale-alias-model": {"name": "Stale"}},
            },
        }

        removed = canonicalize(providers)

        self.assertEqual(removed, ["mac-lmstudio"])
        self.assertEqual(set(providers), {"192.0.2.10-lmstudio"})
        self.assertEqual(providers["192.0.2.10-lmstudio"]["models"], models)

    def test_canonicalization_removes_known_endpoint_with_wrong_key_or_display_name(self):
        canonicalize = getattr(sync_models, "canonicalize_opencode_providers", None)
        self.assertTrue(callable(canonicalize), "canonicalize_opencode_providers is not implemented")
        providers = {
            "192.0.2.10-lmstudio": {
                "name": "Wrong display",
                "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                "models": {"model": {"name": "Model"}},
            },
            "old-alias": {
                "name": "198.51.100.20 Lmstudio",
                "options": {"baseURL": "http://198.51.100.20:1234/v1"},
                "models": {"model": {"name": "Model"}},
            },
        }

        removed = canonicalize(providers)

        self.assertEqual(set(removed), {"192.0.2.10-lmstudio", "old-alias"})
        self.assertEqual(providers, {})

    def test_canonicalization_preserves_unknown_port_and_unrelated_providers(self):
        canonicalize = getattr(sync_models, "canonicalize_opencode_providers", None)
        self.assertTrue(callable(canonicalize), "canonicalize_opencode_providers is not implemented")
        providers = {
            "custom-api": {
                "name": "Custom API",
                "options": {"baseURL": "http://custom.example:4567/v1"},
                "models": {"keep": {"name": "Keep"}},
            },
            "provider-without-url": {
                "name": "Cloud",
                "models": {"remote": {"name": "Remote"}},
            },
        }
        snapshot = json.loads(json.dumps(providers))

        removed = canonicalize(providers)

        self.assertEqual(removed, [])
        self.assertEqual(providers, snapshot)

    def test_canonicalize_config_file_backs_up_before_removing_noncanonical_entry(self):
        canonicalize_file = getattr(sync_models, "canonicalize_config_file", None)
        self.assertTrue(callable(canonicalize_file), "canonicalize_config_file is not implemented")
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.jsonc"
            original = {
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"model/id": {"name": "Model"}},
                    },
                },
                "model": "cloud/model",
            }
            original_text = json.dumps(original, indent=2) + "\n"
            config_path.write_text(original_text, encoding="utf-8")

            removed = canonicalize_file(config_path)

            self.assertEqual(removed, ["old-alias"])
            updated = json.loads(sync_models.strip_jsonc_comments(config_path.read_text(encoding="utf-8")))
            self.assertEqual(updated, {"provider": {}, "model": "cloud/model"})
            backups = list(Path(directory).glob("opencode.jsonc.bak.local-model-cleanup.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), original_text)

    def test_canonicalize_config_file_dry_run_is_read_only_and_creates_no_backup(self):
        canonicalize_file = getattr(sync_models, "canonicalize_config_file", None)
        self.assertTrue(callable(canonicalize_file), "canonicalize_config_file is not implemented")
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            original_text = json.dumps({
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"model/id": {"name": "Model"}},
                    },
                },
            }, indent=2) + "\n"
            config_path.write_text(original_text, encoding="utf-8")

            removed = canonicalize_file(config_path, dry_run=True)

            self.assertEqual(removed, ["old-alias"])
            self.assertEqual(config_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual(list(Path(directory).glob("opencode.json.bak.local-model-cleanup.*")), [])

    def test_canonicalize_cli_does_not_query_model_apis(self):
        canonicalize_file = getattr(sync_models, "canonicalize_config_file", None)
        self.assertTrue(callable(canonicalize_file), "canonicalize_config_file is not implemented")
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"existing/model": {"name": "Existing"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(sync_models, "discover_models", side_effect=AssertionError("API queried")),
                patch.object(sync_models.sys, "argv", ["sync_ollama_models.py", "--canonicalize"]),
            ):
                try:
                    sync_models.main()
                except SystemExit as exc:
                    self.fail(f"offline canonicalize command exited with {exc.code}")

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["provider"], {})
            backups = list(Path(directory).glob("opencode.json.bak.local-model-cleanup.*"))
            self.assertEqual(len(backups), 1)

    def test_normal_sync_uses_canonical_identity_for_supported_endpoint(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"old/model": {"name": "Old"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=([{"id": "new/model"}], "http://192.0.2.10:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "custom-alias=http://192.0.2.10:1234"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(set(updated["provider"]), {"192.0.2.10-lmstudio"})
            provider = updated["provider"]["192.0.2.10-lmstudio"]
            self.assertEqual(provider["name"], "192.0.2.10 Lmstudio")
            self.assertEqual(set(provider["models"]), {"new/model"})

    def test_failed_sync_cleans_alias_but_preserves_canonical_models(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            existing_models = {"qwen/model": {"name": "Qwen", "limit": {"context": 32768}}}
            config_path.write_text(json.dumps({
                "provider": {
                    "192.0.2.10-lmstudio": {
                        "name": "192.0.2.10 Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": existing_models,
                    },
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"alias/model": {"name": "Alias"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(sync_models, "discover_models", return_value=([], None)),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "192.0.2.10-lmstudio=http://192.0.2.10:1234"],
                ),
            ):
                with self.assertRaises(SystemExit) as exit_info:
                    sync_models.main()
                self.assertEqual(exit_info.exception.code, 1)

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(set(updated["provider"]), {"192.0.2.10-lmstudio"})
            self.assertEqual(updated["provider"]["192.0.2.10-lmstudio"]["models"], existing_models)
            backups = list(Path(directory).glob("opencode.json.bak.local-model-cleanup.*"))
            self.assertEqual(len(backups), 1)

    def test_valid_empty_sync_snapshot_clears_canonical_provider_models(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({
                "provider": {
                    "192.0.2.10-lmstudio": {
                        "name": "192.0.2.10 Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"deleted/model": {"name": "Deleted"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=([], "http://192.0.2.10:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "alias=http://192.0.2.10:1234"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(
                updated["provider"]["192.0.2.10-lmstudio"]["models"],
                {},
            )

    def test_list_mode_does_not_canonicalize_or_write_config(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            original_text = json.dumps({
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {"model": {"name": "Model"}},
                    },
                },
            })
            config_path.write_text(original_text, encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=([{"id": "model"}], "http://192.0.2.10:1234/api/v1/models"),
                ),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "alias=http://192.0.2.10:1234", "--list"],
                ),
            ):
                sync_models.main()

            self.assertEqual(config_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual(list(Path(directory).glob("opencode.json.bak.local-model-cleanup.*")), [])

    def test_skill_docs_state_strict_offline_canonicalization_rules(self):
        repository_root = SCRIPT.parents[1]
        skill_text = (repository_root / "SKILL.md").read_text(encoding="utf-8")
        readme_text = (repository_root / "README.md").read_text(encoding="utf-8")
        skill_lower = " ".join(skill_text.lower().split())
        readme_lower = " ".join(readme_text.lower().split())
        for required in (
            "| `1234` | lm studio | `<host>-lmstudio` | `<host> lmstudio` |",
            "| `11434` | ollama | `<host>-ollama` | `<host> ollama` |",
            "| `18080` | llama.cpp | `<host>-llamacpp` | `<host> llamacpp` |",
            "| `4321` | splash | `<host>-splash` | `<host> splash` |",
            "do not rename, promote, or merge a noncanonical provider.",
            "an unavailable or invalid api response does not clear models",
            "--canonicalize --dry-run",
            "unknown ports",
        ):
            with self.subTest(required=required):
                self.assertIn(required, skill_lower)
        self.assertIn("--canonicalize --dry-run", readme_lower)
        self.assertIn("models are preserved when an api is unavailable", readme_lower)

    def test_skill_instruction_mirrors_match_root(self):
        repository_root = SCRIPT.parents[1]
        root_text = (repository_root / "SKILL.md").read_text(encoding="utf-8")
        for relative_path in (
            "opencode/skills/locall-llm-installer/SKILL.md",
            "agents/skills/locall-llm-installer/SKILL.md",
            ".claude/skills/locall-llm-installer/SKILL.md",
        ):
            with self.subTest(relative_path=relative_path):
                self.assertEqual(
                    (repository_root / relative_path).read_text(encoding="utf-8"),
                    root_text,
                )

    def test_llamacpp_detection_does_not_mistake_ollama(self):
        self.assertTrue(sync_models._looks_like_llamacpp("llamacpp", "http://host:9999"))
        self.assertTrue(sync_models._looks_like_llamacpp("remote", "http://host:18080"))
        self.assertFalse(sync_models._looks_like_llamacpp("mac-ollama", "http://host:11434"))

    def test_empty_api_list_is_authoritative_snapshot(self):
        base_url = self.serve({"/api/v1/models": (200, {"models": []})})
        models, source = sync_models.discover_models(base_url)
        self.assertEqual(models, [])
        self.assertEqual(source, f"{base_url}/api/v1/models")

    def test_opencode_sync_removes_models_missing_from_api_snapshot(self):
        config = {"provider": {"local": {"models": {
            "still-installed": {"name": "Custom name", "limit": {"context": 8192}},
            "physically-deleted": {"name": "Deleted model", "limit": {"context": 4096}},
        }}}}
        sync_models.update_opencode_provider(
            config, "local", [{"id": "still-installed"}, {"id": "new-model"}]
        )
        models = config["provider"]["local"]["models"]
        self.assertEqual(set(models), {"still-installed", "new-model"})
        self.assertEqual(models["still-installed"]["name"], "Custom name")
        self.assertNotIn("limit", models["still-installed"])
        self.assertEqual(models["new-model"]["name"], "new-model")

    def test_empty_snapshot_clears_only_queried_provider_models(self):
        config = {"provider": {
            "queried": {"models": {"deleted": {"name": "Deleted"}}},
            "unqueried": {"models": {"keep": {"name": "Keep"}}},
        }}
        sync_models.update_opencode_provider(config, "queried", [])
        self.assertEqual(config["provider"]["queried"]["models"], {})
        self.assertEqual(set(config["provider"]["unqueried"]["models"]), {"keep"})

    def test_splash_supported_port_identity_and_host_expansion(self):
        self.assertEqual(
            sync_models.canonical_provider_identity("http://192.0.2.10:4321/v1"),
            ("192.0.2.10-splash", "192.0.2.10 Splash"),
        )
        self.assertEqual(
            sync_models.canonical_provider_identity("http://198.51.100.20:4321/v1/"),
            ("198.51.100.20-splash", "198.51.100.20 Splash"),
        )
        endpoints = sync_models._host_endpoints("192.0.2.10")
        self.assertEqual(endpoints["192.0.2.10-splash"], "http://192.0.2.10:4321")
        self.assertIn("192.0.2.10-splash", endpoints)

    def test_discovers_splash_v1_models_with_model_type(self):
        base_url = self.serve({"/v1/models": (200, {"object": "list", "data": [
            {"id": "local/Qwen4-35B-A3B-GGUF", "object": "model", "owned_by": "splash",
             "model_type": "vlm", "max_model_len": 200000},
            {"id": "local/Inkling-2-Mini-GGUF", "object": "model", "owned_by": "splash",
             "model_type": "llm", "max_model_len": 1048576},
            {"id": "embed-model", "object": "model", "owned_by": "splash",
             "model_type": "embedding"},
        ]})})
        models, source = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["local/Qwen4-35B-A3B-GGUF", "local/Inkling-2-Mini-GGUF"])
        self.assertEqual(models[0]["type"], "vlm")
        self.assertTrue(source.endswith("/v1/models"))

    def test_discovers_generic_splash_model_alias(self):
        base_url = self.serve({"/v1/models": (200, {"object": "list", "data": [
            {"id": "splash_model", "object": "model", "owned_by": "splash"},
            {"id": "local/Inkling-2-Mini-GGUF", "object": "model", "owned_by": "splash"},
        ]})})
        models, source = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["splash_model", "local/Inkling-2-Mini-GGUF"])
        self.assertTrue(source.endswith("/v1/models"))

    def test_discover_splash_capabilities_and_context(self):
        base_url = self.serve({"/v1/models": (200, {"object": "list", "data": [
            {"id": "splash_model", "object": "model", "owned_by": "splash",
             "max_model_len": 204800, "context_length": 204800,
             "vision": False, "input_modalities": ["text"],
             "reasoning": {"thinks": True, "efforts": ["low", "high", "xhigh"],
                           "default": "high", "off": True}},
            {"id": "vision-model", "object": "model", "owned_by": "splash",
             "context_length": 131072, "vision": True,
             "input_modalities": ["text", "image"],
             "reasoning": {"thinks": False}},
        ], "models": [
            {"name": "splash_model", "description": "Splash resident model"},
            {"name": "vision-model", "description": "Splash resident model"},
        ]})})
        models, _ = sync_models.discover_models(base_url)
        self.assertEqual(models[0]["context"], 204800)
        self.assertEqual(models[0]["input_modalities"], ["text"])
        self.assertIs(models[0]["vision"], False)
        self.assertTrue(models[0]["reasoning"])
        self.assertEqual(models[0]["reasoning_efforts"], ["low", "high", "xhigh"])
        self.assertTrue(models[0]["reasoning_off"])
        self.assertEqual(models[1]["context"], 131072)
        self.assertEqual(models[1]["input_modalities"], ["text", "image"])
        self.assertIs(models[1]["vision"], True)
        self.assertFalse(models[1]["reasoning"])

    def test_discovers_lm_studio_reasoning_allowed_options(self):
        model = sync_models._normalize_model({
            "key": "openai/gpt-oss-20b",
            "type": "llm",
            "reasoning": {
                "allowed_options": ["off", "on", "low", "medium", "high"],
                "default": "medium",
            },
        })

        self.assertTrue(model["reasoning"])
        self.assertEqual(model["reasoning_efforts"], ["on", "low", "medium", "high"])
        self.assertTrue(model["reasoning_off"])
        self.assertEqual(model["reasoning_off_value"], "off")

    def test_discovers_lm_studio_capabilities_reasoning_and_vision(self):
        model = sync_models._normalize_model({
            "key": "qwen/qwen3.8-27b",
            "type": "llm",
            "max_context_length": 262144,
            "capabilities": {
                "vision": True,
                "reasoning": {
                    "allowed_options": ["off", "low", "minimal", "high"],
                    "default": "high",
                },
            },
        })

        self.assertEqual(model["context"], 262144)
        self.assertTrue(model["vision"])
        self.assertEqual(model["input_modalities"], ["text", "image"])
        self.assertTrue(model["reasoning"])
        self.assertEqual(model["reasoning_efforts"], ["low", "minimal", "high"])
        self.assertTrue(model["reasoning_off"])
        self.assertEqual(model["reasoning_off_value"], "off")
        self.assertEqual(model["reasoning_default"], "high")

    def test_qwen4_lm_studio_full_models_use_documented_reasoning_levels(self):
        gguf = sync_models._normalize_model({
            "key": "unsloth/qwen4-35b-a3b-gguf/qwen4-35b-a3b-ud-q4_k_m-00001-of-00002.gguf",
            "display_name": "Qwen4 35B A3B UD",
            "format": "gguf",
            "capabilities": {
                "vision": True,
                "reasoning": {
                    "allowed_options": ["off", "on"],
                    "default": "on",
                },
            },
        })
        mlx = sync_models._normalize_model({
            "key": "qwen/qwen4-35b-a3b",
            "display_name": "Qwen4 35B A3B",
            "format": "mlx",
            "capabilities": {
                "vision": True,
                "reasoning": {
                    "allowed_options": ["off", "low", "high", "xhigh", "on"],
                    "default": "high",
                },
            },
        })
        mtp = sync_models._normalize_model({
            "key": "qwen4-35b-a3b@q4_k",
            "display_name": "Mtp Qwen4 35B A3B",
            "format": "gguf",
            "capabilities": {
                "vision": True,
                "reasoning": {
                    "allowed_options": ["off", "on"],
                    "default": "on",
                },
            },
        })

        for model in (gguf, mlx):
            self.assertEqual(model["reasoning_efforts"], ["low", "high", "xhigh"])
            self.assertTrue(model["reasoning_off"])
            self.assertEqual(model["reasoning_off_value"], "off")
            self.assertEqual(model["reasoning_default"], "high")
            self.assertEqual(model["reasoning_source"], "Qwen4 model card override")
        self.assertEqual(mtp["reasoning_efforts"], ["on"])
        self.assertTrue(mtp["reasoning_off"])
        self.assertNotIn("reasoning_source", mtp)

    def test_empty_lm_studio_reasoning_options_use_defaults_with_warning(self):
        base_url = self.serve({
            "/api/v1/models": (200, {"models": [{
                "key": "text-model",
                "type": "llm",
                "reasoning": {"allowed_options": []},
            }]}),
        })

        models, _ = sync_models.discover_models(base_url, provider_hint="lmstudio")

        self.assertNotIn("reasoning", models[0])
        self.assertTrue(models[0]["reasoning_fallback"])

    def test_unusable_lm_studio_reasoning_options_use_defaults_with_warning(self):
        base_url = self.serve({
            "/api/v1/models": (200, {"models": [{
                "key": "model",
                "type": "llm",
                "reasoning": {"allowed_options": [""]},
            }]}),
        })

        models, _ = sync_models.discover_models(base_url, provider_hint="lmstudio")

        self.assertTrue(models[0]["reasoning_fallback"])

    def test_empty_splash_efforts_with_off_false_uses_defaults_with_warning(self):
        base_url = self.serve({
            "/v1/models": (200, {"data": [{
                "id": "model",
                "reasoning": {"efforts": [], "off": False},
            }]}),
        })

        models, _ = sync_models.discover_models(base_url, provider_hint="splash")

        self.assertTrue(models[0]["reasoning_fallback"])

    def test_discovers_ollama_thinking_controls_for_each_model(self):
        request_log = []

        def show_model(body):
            if body == {"model": "qwen3:8b"}:
                return 200, {
                    "capabilities": ["completion", "thinking"],
                    "thinking": {
                        "values": ["low", "medium", "high"],
                        "default": "high",
                    },
                }
            return 200, {"capabilities": ["completion", "thinking"]}

        base_url = self.serve({
            "/api/tags": (200, {"models": [
                {"name": "qwen3:8b"},
                {"name": "llama3.2:latest"},
            ]}),
            ("POST", "/api/show"): show_model,
        }, request_log=request_log)

        models, source = sync_models.discover_models(base_url, provider_hint="ollama")

        self.assertTrue(source.endswith("/api/tags"))
        self.assertEqual(models[0]["id"], "qwen3:8b")
        self.assertTrue(models[0]["reasoning"])
        self.assertEqual(models[0]["reasoning_efforts"], ["low", "medium", "high"])
        self.assertEqual(models[0]["reasoning_default"], "high")
        self.assertEqual(models[1]["reasoning_fallback"], "Ollama /api/show did not report thinking levels")
        show_calls = [
            body for method, path, body in request_log
            if method == "POST" and path == "/api/show"
        ]
        self.assertEqual(show_calls, [
            {"model": "qwen3:8b"},
            {"model": "llama3.2:latest"},
        ])
        self.assertFalse(any("/models/load" in path for _, path, _ in request_log))

    def test_discovers_ollama_boolean_thinking_toggle(self):
        base_url = self.serve({
            "/api/tags": (200, {"models": [{"name": "boolean-thinker"}]}),
            ("POST", "/api/show"): (200, {
                "capabilities": ["completion", "thinking"],
                "thinking": {"values": [False, True], "default": True},
            }),
        })

        models, _ = sync_models.discover_models(base_url, provider_hint="ollama")

        self.assertTrue(models[0]["reasoning"])
        self.assertTrue(models[0]["reasoning_off"])
        self.assertTrue(models[0]["reasoning_on"])
        self.assertEqual(models[0]["reasoning_efforts"], [])
        self.assertEqual(models[0]["reasoning_off_value"], "none")

    def test_discovers_llamacpp_efforts_without_autoloading_models(self):
        request_log = []
        model_id = "ggml-org/model:Q4_K_M"
        props_path = "/props?model=ggml-org%2Fmodel%3AQ4_K_M&autoload=false"
        base_url = self.serve({
            "/models": (200, {"data": [{"id": model_id, "status": "loaded"}]}),
            props_path: (200, {
                "chat_template_caps": {
                    "reasoning_effort_levels": ["minimal", "low", "medium", "high", "max"],
                    "reasoning_effort_rejected": ["xhigh"],
                },
            }),
        }, request_log=request_log)

        models, source = sync_models.discover_models(base_url, provider_hint="llamacpp")

        self.assertTrue(source.endswith("/models"))
        self.assertEqual(models[0]["reasoning_efforts"], [
            "minimal", "low", "medium", "high", "max",
        ])
        props_calls = [
            path for method, path, _ in request_log
            if method == "GET" and path.startswith("/props?")
        ]
        self.assertEqual(props_calls, [props_path])
        self.assertFalse(any("/models/load" in path for _, path, _ in request_log))

    def test_unavailable_llamacpp_props_uses_agent_default_without_autoload(self):
        request_log = []
        model_id = "unloaded/model:Q4_K_M"
        props_path = "/props?model=unloaded%2Fmodel%3AQ4_K_M&autoload=false"
        base_url = self.serve({
            "/models": (200, {"data": [{"id": model_id, "status": "unloaded"}]}),
            props_path: (404, {"error": "model is not loaded"}),
        }, request_log=request_log)

        models, _ = sync_models.discover_models(base_url, provider_hint="llamacpp")

        self.assertEqual(
            models[0]["reasoning_fallback"],
            "llama.cpp /props unavailable with autoload disabled",
        )
        props_calls = [
            path for method, path, _ in request_log
            if method == "GET" and path.startswith("/props?")
        ]
        self.assertEqual(props_calls, [props_path])
        self.assertFalse(any("/models/load" in path for _, path, _ in request_log))

    def test_custom_models_endpoint_does_not_probe_llamacpp_props(self):
        request_log = []
        base_url = self.serve({
            "/models": (200, {"data": [{"id": "custom-model"}]}),
        }, request_log=request_log)

        models, _ = sync_models.discover_models(base_url, provider_hint="custom-api")

        self.assertEqual(models[0]["id"], "custom-model")
        self.assertFalse(any(path.startswith("/props?") for _, path, _ in request_log))

    def test_reasoning_fallback_uses_agent_defaults_and_reports_in_list_and_sync(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            original = {
                "provider": {
                    "192.0.2.10-lmstudio": {
                        "name": "192.0.2.10 Lmstudio",
                        "options": {"baseURL": "http://192.0.2.10:1234/v1"},
                        "models": {
                            "model": {
                                "name": "Model",
                                "reasoning": True,
                                "variants": {"high": {"reasoningEffort": "high"}},
                            },
                        },
                    },
                },
            }
            config_path.write_text(json.dumps(original), encoding="utf-8")
            pi_path = Path(directory) / "models.json"
            pi_path.write_text(json.dumps({
                "providers": {
                    "lmstudio": {
                        "models": [{
                            "id": "model",
                            "name": "Model",
                            "reasoning": True,
                            "thinkingLevelMap": {"high": "high"},
                        }],
                    },
                },
            }), encoding="utf-8")
            discovered = [{
                "id": "model",
                "reasoning": True,
                "reasoning_fallback": "LM Studio did not report reasoning options",
            }]
            output = io.StringIO()
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(sync_models, "discover_models", return_value=(
                    discovered, "http://192.0.2.10:1234/api/v1/models",
                )),
                patch.object(sync_models, "PI_CONFIG", pi_path),
                redirect_stdout(output),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "lmstudio=http://192.0.2.10:1234", "--list"],
                ),
            ):
                sync_models.main()
                self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), original)
                sync_models.sys.argv = [
                    "sync_ollama_models.py",
                    "--endpoint",
                    "lmstudio=http://192.0.2.10:1234",
                ]
                sync_models.main()

            self.assertIn("reasoning fallback", output.getvalue().lower())
            self.assertIn("OpenCode defaults", output.getvalue())
            updated = json.loads(config_path.read_text(encoding="utf-8"))
            opencode_model = updated["provider"]["192.0.2.10-lmstudio"]["models"]["model"]
            self.assertNotIn("variants", opencode_model)
            self.assertTrue(opencode_model["reasoning"])
            pi_updated = json.loads(pi_path.read_text(encoding="utf-8"))
            pi_model = pi_updated["providers"]["192.0.2.10-lmstudio"]["models"][0]
            self.assertNotIn("thinkingLevelMap", pi_model)
            self.assertTrue(pi_model["reasoning"])

    def test_sync_writes_splash_model_capabilities(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({"provider": {}}), encoding="utf-8")
            pi_path = Path(directory) / "models.json"
            pi_path.write_text(json.dumps({"providers": {}}), encoding="utf-8")
            discovered = [{
                "id": "splash_model",
                "context": 204800,
                "vision": False,
                "input_modalities": ["text"],
                "reasoning": True,
                "reasoning_efforts": ["low", "high", "xhigh"],
                "reasoning_off": True,
            }]
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=(discovered, "http://192.0.2.10:4321/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", pi_path),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "splash=http://192.0.2.10:4321"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            model = updated["provider"]["192.0.2.10-splash"]["models"]["splash_model"]
            self.assertIs(model["attachment"], False)
            self.assertEqual(model["modalities"], {"input": ["text"], "output": ["text"]})
            self.assertNotIn("limit", model)
            self.assertTrue(model["reasoning"])
            self.assertEqual(model["variants"]["high"], {"reasoningEffort": "high"})
            self.assertEqual(model["variants"]["none"], {"reasoningEffort": "none"})
            self.assertNotIn("medium", model["variants"])

            pi_updated = json.loads(pi_path.read_text(encoding="utf-8"))
            pi_model = pi_updated["providers"]["192.0.2.10-splash"]["models"][0]
            self.assertEqual(pi_model["id"], "splash_model")
            self.assertTrue(pi_model["reasoning"])
            self.assertEqual(pi_model["input"], ["text"])
            self.assertEqual(pi_model["contextWindow"], 204800)
            self.assertEqual(pi_model["maxTokens"], 32768)

    def test_sync_writes_exact_lm_studio_reasoning_options_to_both_clients(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({"provider": {}}), encoding="utf-8")
            pi_path = Path(directory) / "models.json"
            pi_path.write_text(json.dumps({"providers": {}}), encoding="utf-8")
            discovered = [{
                "id": "openai/gpt-oss-20b",
                "reasoning": True,
                "reasoning_efforts": ["on", "low", "medium", "high"],
                "reasoning_off": True,
                "reasoning_off_value": "off",
            }]
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=(discovered, "http://192.0.2.10:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", pi_path),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "lmstudio=http://192.0.2.10:1234"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            opencode_model = updated["provider"]["192.0.2.10-lmstudio"]["models"]["openai/gpt-oss-20b"]
            self.assertEqual(
                opencode_model["variants"],
                {
                    "off": {"reasoningEffort": "off"},
                    "on": {"reasoningEffort": "on"},
                    "low": {"reasoningEffort": "low"},
                    "medium": {"reasoningEffort": "medium"},
                    "high": {"reasoningEffort": "high"},
                },
            )
            pi_updated = json.loads(pi_path.read_text(encoding="utf-8"))
            pi_model = pi_updated["providers"]["192.0.2.10-lmstudio"]["models"][0]
            self.assertEqual(
                pi_model["thinkingLevelMap"],
                {
                    "off": "off",
                    "on": "on",
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                },
            )

    def test_sync_uses_canonical_pi_key_and_removes_same_endpoint_aliases(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({"provider": {}}), encoding="utf-8")
            pi_path = Path(directory) / "models.json"
            pi_path.write_text(json.dumps({"providers": {
                "lmstudio": {
                    "baseUrl": "http://192.0.2.10:1234/v1",
                    "models": [{"id": "stale"}, {"id": "model"}],
                },
                "mac-lmstudio": {
                    "baseUrl": "http://192.0.2.10:1234",
                    "models": [{"id": "old-alias-model"}],
                },
                "other-lmstudio": {
                    "baseUrl": "http://198.51.100.20:1234/v1",
                    "models": [{"id": "other-model"}],
                },
            }}), encoding="utf-8")
            discovered = [{
                "id": "model",
                "reasoning": True,
                "reasoning_efforts": ["on"],
                "reasoning_off": True,
                "reasoning_off_value": "off",
            }]
            output = io.StringIO()
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=(discovered, "http://192.0.2.10:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", pi_path),
                redirect_stdout(output),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "lmstudio=http://192.0.2.10:1234"],
                ),
            ):
                sync_models.main()

            pi_updated = json.loads(pi_path.read_text(encoding="utf-8"))
            self.assertEqual(
                set(pi_updated["providers"]),
                {"192.0.2.10-lmstudio", "other-lmstudio"},
            )
            pi_model = pi_updated["providers"]["192.0.2.10-lmstudio"]["models"][0]
            self.assertEqual(pi_model["id"], "model")
            self.assertEqual(pi_model["thinkingLevelMap"], {"off": "off", "on": "on"})
            self.assertIn("removed noncanonical pi-agent provider", output.getvalue())

    def test_sync_updates_splash_reasoning_variants_dynamically(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({
                "provider": {
                    "192.0.2.10-splash": {
                        "name": "192.0.2.10 Splash",
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {"baseURL": "http://192.0.2.10:4321/v1"},
                        "models": {
                            "splash_model": {
                                "name": "My Splash",
                                "attachment": False,
                                "modalities": {"input": ["text"], "output": ["text"]},
                                "reasoning": True,
                                "variants": {
                                    "none": {"reasoningEffort": "none"},
                                    "low": {"reasoningEffort": "low"},
                                    "high": {"reasoningEffort": "high"},
                                    "xhigh": {"reasoningEffort": "xhigh"},
                                },
                                "limit": {"context": 204800, "input": 172032, "output": 32768},
                            }
                        },
                    }
                },
            }), encoding="utf-8")
            discovered = [{
                "id": "splash_model",
                "context": 262144,
                "vision": True,
                "input_modalities": ["text", "image"],
                "reasoning": True,
                "reasoning_efforts": ["minimal", "low", "medium", "high", "xhigh"],
                "reasoning_off": True,
            }]
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=(discovered, "http://192.0.2.10:4321/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "splash=http://192.0.2.10:4321"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            model = updated["provider"]["192.0.2.10-splash"]["models"]["splash_model"]
            self.assertEqual(model["name"], "My Splash")
            self.assertIs(model["attachment"], True)
            self.assertEqual(model["modalities"], {"input": ["text", "image"], "output": ["text"]})
            self.assertEqual(
                set(model["variants"]),
                {"none", "minimal", "low", "medium", "high", "xhigh"},
            )
            self.assertNotIn("limit", model)

    def test_docs_explain_sync_purpose_and_both_ways(self):
        repository_root = SCRIPT.parents[1]
        readme_lower = " ".join(
            (repository_root / "README.md").read_text(encoding="utf-8").lower().split()
        )
        skill_lower = " ".join(
            (repository_root / "SKILL.md").read_text(encoding="utf-8").lower().split()
        )
        for required in (
            "## what sync does and when to use it",
            "## how to sync",
            "### by asking the agent (skill invocation)",
            "### from the terminal",
            "@locall-llm-installer",
        ):
            self.assertIn(required, readme_lower)
        self.assertIn("run the bundled script yourself", skill_lower)
        self.assertIn("@locall-llm-installer", skill_lower)

    def test_skill_docs_include_splash(self):
        repository_root = SCRIPT.parents[1]
        skill_lower = " ".join((repository_root / "SKILL.md").read_text(encoding="utf-8").lower().split())
        readme_lower = " ".join((repository_root / "README.md").read_text(encoding="utf-8").lower().split())
        self.assertIn("| `4321` | splash | `<host>-splash` | `<host> splash` |", skill_lower)
        self.assertIn("| `4321` | splash | `<host>-splash` | `<host> splash` |", readme_lower)
        self.assertNotIn("omlx", skill_lower)
        self.assertNotIn("omlx", readme_lower)

    def test_skill_docs_document_splash_generic_model_alias(self):
        repository_root = SCRIPT.parents[1]
        skill_lower = " ".join((repository_root / "SKILL.md").read_text(encoding="utf-8").lower().split())
        readme_lower = " ".join((repository_root / "README.md").read_text(encoding="utf-8").lower().split())
        for text in (skill_lower, readme_lower):
            self.assertIn("served-model-name", text)
            self.assertIn("splash_model", text)

    def test_codex_sync_adds_all_discovered_local_providers_without_changing_defaults(self):
        import tomllib

        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                'model = "gpt-6.1-sol"\nmodel_provider = "openai"\n'
                'model_reasoning_effort = "medium"\n\n[features]\nfoo = true\n',
                encoding="utf-8",
            )
            discovered = {
                "lmstudio": ("http://127.0.0.1:1234", [{"id": "qwen/model"}]),
                "llamacpp": ("http://127.0.0.1:18080", [{"id": "gguf/model"}]),
                "splash": ("http://127.0.0.1:4321", [{"id": "splash_model"}]),
            }

            sync_models.sync_codex_config(config_path, discovered)

            text = config_path.read_text(encoding="utf-8")
            parsed = tomllib.loads(text)
            self.assertEqual(parsed["model"], "gpt-6.1-sol")
            self.assertEqual(parsed["model_provider"], "openai")
            self.assertEqual(parsed["model_reasoning_effort"], "medium")
            self.assertTrue(parsed["features"]["foo"])
            providers = parsed["model_providers"]
            self.assertEqual(
                Path(parsed["model_catalog_json"]),
                Path(sync_models.CODEX_MODEL_CATALOG),
            )
            self.assertEqual(
                set(providers),
                {
                    "local_127_0_0_1_lmstudio",
                    "local_127_0_0_1_llamacpp",
                    "local_127_0_0_1_splash",
                },
            )
            self.assertEqual(
                providers["local_127_0_0_1_lmstudio"]["base_url"],
                "http://127.0.0.1:1234/v1",
            )
            self.assertEqual(providers["local_127_0_0_1_llamacpp"]["wire_api"], "responses")
            self.assertEqual(providers["local_127_0_0_1_splash"]["base_url"], "http://127.0.0.1:4321/v1")
            catalog = json.loads(Path(parsed["model_catalog_json"]).read_text(encoding="utf-8"))
            self.assertEqual(
                next(row for row in catalog["models"] if row["slug"] == "qwen/model")[
                    "supported_reasoning_levels"
                ],
                [],
            )
            catalog_text = Path(parsed["model_catalog_json"]).read_text(encoding="utf-8")
            sync_models.sync_codex_config(config_path, discovered)
            self.assertEqual(
                Path(parsed["model_catalog_json"]).read_text(encoding="utf-8"),
                catalog_text,
            )

    def test_codex_sync_is_idempotent_and_preserves_existing_provider_settings(self):
        import tomllib

        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                '[model_providers.local_127_0_0_1_lmstudio]\n'
                'name = "My LM Studio"\n'
                'base_url = "http://old:1234/v1"\n'
                'wire_api = "responses"\n'
                'env_key = "LOCAL_KEY"\n',
                encoding="utf-8",
            )
            discovered = {
                "lmstudio": ("http://127.0.0.1:1234", [{"id": "qwen/model"}]),
            }

            sync_models.sync_codex_config(config_path, discovered)

            text = config_path.read_text(encoding="utf-8")
            parsed = tomllib.loads(text)
            provider = parsed["model_providers"]["local_127_0_0_1_lmstudio"]
            self.assertEqual(provider["name"], "My LM Studio")
            self.assertEqual(provider["env_key"], "LOCAL_KEY")
            self.assertEqual(provider["base_url"], "http://127.0.0.1:1234/v1")
            first_write = text
            sync_models.sync_codex_config(config_path, discovered)
            self.assertEqual(config_path.read_text(encoding="utf-8"), first_write)

    def test_codex_catalog_uses_each_local_models_reported_reasoning_efforts(self):
        base_catalog = {
            "models": [
                {
                    "slug": "gpt-base",
                    "display_name": "Bundled model",
                    "description": "Base entry",
                    "default_reasoning_level": "medium",
                    "supported_reasoning_levels": [
                        {"effort": "low", "description": "Light"},
                        {"effort": "medium", "description": "Balanced"},
                    ],
                    "priority": 1,
                },
            ],
        }
        discovered = {
            "lmstudio": (
                "http://192.0.2.10:1234",
                [{
                    "id": "qwen/local",
                    "display_name": "Qwen Local",
                    "reasoning": True,
                    "reasoning_efforts": ["minimal", "high", "xhigh"],
                    "reasoning_off": True,
                    "reasoning_off_value": "off",
                    "reasoning_default": "high",
                }],
            ),
        }

        catalog = sync_models.merge_codex_model_catalog(base_catalog, discovered)

        self.assertEqual(
            catalog["models"][0],
            base_catalog["models"][0],
        )
        local = next(row for row in catalog["models"] if row["slug"] == "qwen/local")
        self.assertEqual(local["display_name"], "Qwen Local")
        self.assertEqual(local["default_reasoning_level"], "high")
        self.assertEqual(
            local["supported_reasoning_levels"],
            [
                {"effort": "off", "description": "Reasoning disabled"},
                {"effort": "minimal", "description": "Minimal reasoning effort"},
                {"effort": "high", "description": "High reasoning effort"},
                {"effort": "xhigh", "description": "Extra-high reasoning effort"},
            ],
        )

    def test_codex_catalog_maps_boolean_thinking_controls_and_empty_reasoning(self):
        base_catalog = {"models": [{"slug": "gpt-base", "supported_reasoning_levels": []}]}
        discovered = {
            "ollama": (
                "http://192.0.2.10:11434",
                [
                    {
                        "id": "thinker",
                        "reasoning": True,
                        "reasoning_on": True,
                        "reasoning_off": True,
                        "reasoning_efforts": [],
                    },
                    {
                        "id": "plain",
                        "reasoning": False,
                    },
                ],
            ),
        }

        catalog = sync_models.merge_codex_model_catalog(base_catalog, discovered)

        thinker = next(row for row in catalog["models"] if row["slug"] == "thinker")
        self.assertEqual(
            thinker["supported_reasoning_levels"],
            [
                {"effort": "none", "description": "Reasoning disabled"},
                {"effort": "low", "description": "Low reasoning effort"},
            ],
        )
        self.assertEqual(thinker["default_reasoning_level"], "none")
        plain = next(row for row in catalog["models"] if row["slug"] == "plain")
        self.assertEqual(plain["supported_reasoning_levels"], [])
        self.assertIsNone(plain["default_reasoning_level"])

    def test_codex_sync_removes_stale_catalog_models_for_valid_empty_snapshot(self):
        import tomllib

        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            catalog_path = Path(directory) / "model-catalog.json"
            state_path = Path(directory) / "local-model-catalog-state.json"
            config_path.write_text(
                f"model_catalog_json = {json.dumps(str(catalog_path))}\n",
                encoding="utf-8",
            )
            catalog_path.write_text(json.dumps({
                "models": [
                    {"slug": "gpt-base", "display_name": "Built in"},
                    {"slug": "stale/model", "display_name": "Old local model"},
                ],
            }), encoding="utf-8")
            state_path.write_text(json.dumps({
                "local_127_0_0_1_lmstudio": ["stale/model"],
                "local_127_0_0_1_splash": ["splash_model"],
            }), encoding="utf-8")
            discovered = {
                "lmstudio": ("http://127.0.0.1:1234", []),
            }

            sync_models.sync_codex_config(config_path, discovered)

            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            self.assertEqual([row["slug"] for row in catalog["models"]], ["gpt-base"])
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state, {"local_127_0_0_1_splash": ["splash_model"], "local_127_0_0_1_lmstudio": []})
            parsed_config = tomllib.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed_config["model_catalog_json"], str(catalog_path))


if __name__ == "__main__":
    unittest.main()
