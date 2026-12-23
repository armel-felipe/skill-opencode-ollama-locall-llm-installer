import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "sync_ollama_models.py"
spec = importlib.util.spec_from_file_location("sync_models", SCRIPT)
sync_models = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_models)


class GlobalSyncModelsTests(unittest.TestCase):
    def serve(self, routes, expected_auth=None):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if expected_auth and self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.end_headers()
                    return
                status, payload = routes.get(self.path, (404, {"error": "not found"}))
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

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
        self.assertEqual(endpoints["games-ollama"], "http://games.tailnet:11434")
        self.assertEqual(endpoints["games-lmstudio"], "http://games.tailnet:1234")
        self.assertEqual(endpoints["llamacpp"], "http://100.64.0.8:18080")

    def test_host_expansion_includes_llamacpp_and_explicit_port(self):
        endpoints = sync_models._host_endpoints("100.64.0.8")
        self.assertEqual(endpoints["100.64.0.8-llamacpp"], "http://100.64.0.8:18080")
        self.assertEqual(sync_models._host_endpoints("server:8188"), {"server-8188": "http://server:8188"})

    def test_canonical_provider_identity_uses_supported_ports_and_names(self):
        identity = getattr(sync_models, "canonical_provider_identity", None)
        self.assertTrue(callable(identity), "canonical_provider_identity is not implemented")
        expected = {
            "http://100.87.71.48:1234/v1": (
                "100.87.71.48-lmstudio", "100.87.71.48 Lmstudio"
            ),
            "http://mac.tailnet:11434/v1": (
                "mac.tailnet-ollama", "mac.tailnet Ollama"
            ),
            "http://games.tailnet:18080/v1": (
                "games.tailnet-llamacpp", "games.tailnet Llamacpp"
            ),
        }
        for url, canonical in expected.items():
            with self.subTest(url=url):
                self.assertEqual(identity(url), canonical)

    def test_canonical_provider_identity_handles_v1_and_trailing_slashes(self):
        identity = getattr(sync_models, "canonical_provider_identity", None)
        self.assertTrue(callable(identity), "canonical_provider_identity is not implemented")
        expected = ("100.87.71.48-lmstudio", "100.87.71.48 Lmstudio")
        self.assertEqual(identity("http://100.87.71.48:1234"), expected)
        self.assertEqual(identity("http://100.87.71.48:1234/v1/"), expected)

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
            "100.87.71.48-lmstudio": {
                "name": "100.87.71.48 Lmstudio",
                "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                "models": models,
            },
            "mac-lmstudio": {
                "name": "Mac Lmstudio",
                "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                "models": {"stale-alias-model": {"name": "Stale"}},
            },
        }

        removed = canonicalize(providers)

        self.assertEqual(removed, ["mac-lmstudio"])
        self.assertEqual(set(providers), {"100.87.71.48-lmstudio"})
        self.assertEqual(providers["100.87.71.48-lmstudio"]["models"], models)

    def test_canonicalization_removes_known_endpoint_with_wrong_key_or_display_name(self):
        canonicalize = getattr(sync_models, "canonicalize_opencode_providers", None)
        self.assertTrue(callable(canonicalize), "canonicalize_opencode_providers is not implemented")
        providers = {
            "100.87.71.48-lmstudio": {
                "name": "Wrong display",
                "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                "models": {"model": {"name": "Model"}},
            },
            "old-alias": {
                "name": "100.71.145.119 Lmstudio",
                "options": {"baseURL": "http://100.71.145.119:1234/v1"},
                "models": {"model": {"name": "Model"}},
            },
        }

        removed = canonicalize(providers)

        self.assertEqual(set(removed), {"100.87.71.48-lmstudio", "old-alias"})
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
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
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
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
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
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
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
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                        "models": {"old/model": {"name": "Old"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=([{"id": "new/model"}], "http://100.87.71.48:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "custom-alias=http://100.87.71.48:1234"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(set(updated["provider"]), {"100.87.71.48-lmstudio"})
            provider = updated["provider"]["100.87.71.48-lmstudio"]
            self.assertEqual(provider["name"], "100.87.71.48 Lmstudio")
            self.assertEqual(set(provider["models"]), {"new/model"})

    def test_failed_sync_cleans_alias_but_preserves_canonical_models(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            existing_models = {"qwen/model": {"name": "Qwen", "limit": {"context": 32768}}}
            config_path.write_text(json.dumps({
                "provider": {
                    "100.87.71.48-lmstudio": {
                        "name": "100.87.71.48 Lmstudio",
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                        "models": existing_models,
                    },
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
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
                    ["sync_ollama_models.py", "--endpoint", "100.87.71.48-lmstudio=http://100.87.71.48:1234"],
                ),
            ):
                with self.assertRaises(SystemExit) as exit_info:
                    sync_models.main()
                self.assertEqual(exit_info.exception.code, 1)

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(set(updated["provider"]), {"100.87.71.48-lmstudio"})
            self.assertEqual(updated["provider"]["100.87.71.48-lmstudio"]["models"], existing_models)
            backups = list(Path(directory).glob("opencode.json.bak.local-model-cleanup.*"))
            self.assertEqual(len(backups), 1)

    def test_valid_empty_sync_snapshot_clears_canonical_provider_models(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            config_path.write_text(json.dumps({
                "provider": {
                    "100.87.71.48-lmstudio": {
                        "name": "100.87.71.48 Lmstudio",
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
                        "models": {"deleted/model": {"name": "Deleted"}},
                    },
                },
            }), encoding="utf-8")
            with (
                patch.object(sync_models, "find_config", return_value=config_path),
                patch.object(
                    sync_models,
                    "discover_models",
                    return_value=([], "http://100.87.71.48:1234/api/v1/models"),
                ),
                patch.object(sync_models, "PI_CONFIG", Path(directory) / "missing-pi-models.json"),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "alias=http://100.87.71.48:1234"],
                ),
            ):
                sync_models.main()

            updated = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(
                updated["provider"]["100.87.71.48-lmstudio"]["models"],
                {},
            )

    def test_list_mode_does_not_canonicalize_or_write_config(self):
        with TemporaryDirectory() as directory:
            config_path = Path(directory) / "opencode.json"
            original_text = json.dumps({
                "provider": {
                    "old-alias": {
                        "name": "Mac Lmstudio",
                        "options": {"baseURL": "http://100.87.71.48:1234/v1"},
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
                    return_value=([{"id": "model"}], "http://100.87.71.48:1234/api/v1/models"),
                ),
                patch.object(
                    sync_models.sys,
                    "argv",
                    ["sync_ollama_models.py", "--endpoint", "alias=http://100.87.71.48:1234", "--list"],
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
        self.assertEqual(models["new-model"]["name"], "new-model")

    def test_empty_snapshot_clears_only_queried_provider_models(self):
        config = {"provider": {
            "queried": {"models": {"deleted": {"name": "Deleted"}}},
            "unqueried": {"models": {"keep": {"name": "Keep"}}},
        }}
        sync_models.update_opencode_provider(config, "queried", [])
        self.assertEqual(config["provider"]["queried"]["models"], {})
        self.assertEqual(set(config["provider"]["unqueried"]["models"]), {"keep"})

    def test_omlx_supported_port_identity_and_host_expansion(self):
        self.assertEqual(
            sync_models.canonical_provider_identity("http://100.87.71.48:4321/v1"),
            ("100.87.71.48-omlx", "100.87.71.48 Omlx"),
        )
        self.assertEqual(
            sync_models.canonical_provider_identity("http://100.71.145.119:4321/v1/"),
            ("100.71.145.119-omlx", "100.71.145.119 Omlx"),
        )
        endpoints = sync_models._host_endpoints("100.87.71.48")
        self.assertEqual(endpoints["100.87.71.48-omlx"], "http://100.87.71.48:4321")
        self.assertIn("100.87.71.48-omlx", endpoints)

    def test_discovers_omlx_v1_models_with_model_type(self):
        base_url = self.serve({"/v1/models": (200, {"object": "list", "data": [
            {"id": "Qwen4-35B-A3B-MLX-4bit", "object": "model", "owned_by": "omlx",
             "model_type": "vlm", "max_model_len": 200000},
            {"id": "Inkling-2-Mini-DFlash2", "object": "model", "owned_by": "omlx",
             "model_type": "llm", "max_model_len": 1048576},
            {"id": "embed-model", "object": "model", "owned_by": "omlx",
             "model_type": "embedding"},
        ]})})
        models, source = sync_models.discover_models(base_url)
        self.assertEqual([row["id"] for row in models], ["Qwen4-35B-A3B-MLX-4bit", "Inkling-2-Mini-DFlash2"])
        self.assertEqual(models[0]["type"], "vlm")
        self.assertTrue(source.endswith("/v1/models"))

    def test_skill_docs_include_omlx(self):
        repository_root = SCRIPT.parents[1]
        skill_lower = " ".join((repository_root / "SKILL.md").read_text(encoding="utf-8").lower().split())
        readme_lower = " ".join((repository_root / "README.md").read_text(encoding="utf-8").lower().split())
        self.assertIn("| `4321` | omlx | `<host>-omlx` | `<host> omlx` |", skill_lower)
        self.assertIn("| `4321` | omlx | `<host>-omlx` | `<host> omlx` |", readme_lower)


if __name__ == "__main__":
    unittest.main()
