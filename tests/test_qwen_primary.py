from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import unittest

from translator_bot.qwen import QwenError, QwenLocalTranslator


class _Handler(BaseHTTPRequestHandler):
    payloads: list[dict] = []

    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/v1/model":
            body = b'{"result":"qwen-local"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).payloads.append(payload)
        combined = "\n".join(m.get("content", "") for m in payload.get("messages", []))
        if "Targets:" in combined:
            translations = {
                "ko": "그거 진짜 망했네 ㅋㅋ 💀",
                "es": "eso estuvo fatal jaja 💀",
                "pb": "isso foi insano kkk 💀",
                "ar": "كان هذا جنونيًا 💀",
                "zh": "这也太离谱了 💀",
                "de": "das war echt heftig 💀",
                "fr": "c'était vraiment dingue 💀",
                "ru": "это было реально жестко 💀",
            }
            obj = {}
            for slot, code in re.findall(r"(t\d+)=.*?\(([a-z]{2})\)", combined):
                obj[slot] = translations.get(code, f"translated-{code}")
            content = json.dumps(obj, ensure_ascii=False)
        else:
            content = "Translation: 그거 진짜 망했네 ㅋㅋ 💀"
        body = json.dumps(
            {"choices": [{"message": {"content": content}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class QwenPrimaryTests(unittest.TestCase):
    def test_qwen_client_uses_context_and_slang_instruction(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _Handler.payloads.clear()
        try:
            translator = QwenLocalTranslator(
                enabled=True,
                model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"),
                host="127.0.0.1",
                port=server.server_port,
                auto_start=False,
                cpu_threads=4,
                context_size=4096,
                startup_timeout_seconds=30,
                request_timeout_seconds=10,
                max_output_tokens=256,
                temperature=0.15,
                top_p=0.8,
                log_dir=Path("logs"),
            )
            async def run():
                value = await translator.translate(
                    "bro that was cooked lmao 💀",
                    "en",
                    "ko",
                    context=("Player1: our whole team got wiped",),
                )
                await translator.close()
                return value

            output = asyncio.run(run())
            self.assertEqual(output, "그거 진짜 망했네 ㅋㅋ 💀")
            payload = _Handler.payloads[-1]
            combined = "\n".join(message["content"] for message in payload["messages"])
            self.assertIn("slang", combined.lower())
            self.assertIn("untrusted text", combined.lower())
            self.assertIn("our whole team got wiped", combined)
            self.assertIn("bro that was cooked lmao", combined)
            self.assertFalse(payload["stream"])
        finally:
            server.shutdown()
            server.server_close()

    def test_koboldcpp_runtime_uses_portable_openai_payload(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _Handler.payloads.clear()
        try:
            translator = QwenLocalTranslator(
                enabled=True,
                model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"),
                runtime="koboldcpp",
                koboldcpp_path=Path("missing-koboldcpp.exe"),
                host="127.0.0.1",
                port=server.server_port,
                auto_start=False,
                cpu_threads=4,
                context_size=4096,
                startup_timeout_seconds=30,
                request_timeout_seconds=10,
                max_output_tokens=256,
                temperature=0.15,
                top_p=0.8,
                log_dir=Path("logs"),
            )
            async def run():
                value = await translator.translate("that was wild lol", "en", "ko")
                await translator.close()
                return value

            output = asyncio.run(run())
            self.assertIn("망했네", output)
            payload = _Handler.payloads[-1]
            self.assertNotIn("chat_template_kwargs", payload)
            self.assertNotIn("reasoning_effort", payload)
            self.assertNotIn("reasoning_format", payload)
            self.assertFalse(payload["stream"])
        finally:
            server.shutdown()
            server.server_close()

    def test_qwen_fanout_uses_one_request_for_multiple_targets(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _Handler.payloads.clear()
        try:
            translator = QwenLocalTranslator(
                enabled=True, model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"), runtime="koboldcpp",
                koboldcpp_path=Path("missing-koboldcpp.exe"), host="127.0.0.1",
                port=server.server_port, auto_start=False, cpu_threads=4,
                context_size=2048, startup_timeout_seconds=30, request_timeout_seconds=10,
                max_output_tokens=256, temperature=0.0, top_p=0.8, log_dir=Path("logs"),
            )

            async def run():
                out = await translator.translate_many(
                    "bro that was cooked lmao 💀", "en", ["ko", "es"],
                    context=("Player1: our whole team got wiped",),
                )
                await translator.close()
                return out

            output = asyncio.run(run())
            self.assertIn("망했네", output["ko"])
            self.assertIn("fatal", output["es"])
            self.assertEqual(len(_Handler.payloads), 1)
            combined = "\n".join(m["content"] for m in _Handler.payloads[0]["messages"])
            self.assertIn("Targets: t0=Korean (ko), t1=Spanish (es)", combined)
            self.assertIn("JSON object", combined)
        finally:
            server.shutdown()
            server.server_close()

    def test_qwen_fanout_uses_slot_keys_for_brazilian_portuguese(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _Handler.payloads.clear()
        try:
            translator = QwenLocalTranslator(
                enabled=True, model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"), runtime="koboldcpp",
                koboldcpp_path=Path("missing-koboldcpp.exe"), host="127.0.0.1",
                port=server.server_port, auto_start=False, cpu_threads=4,
                context_size=2048, startup_timeout_seconds=30, request_timeout_seconds=10,
                max_output_tokens=256, temperature=0.0, top_p=0.8, log_dir=Path("logs"),
            )

            async def run():
                out = await translator.translate_many(
                    "bro that was wild lol", "en", ["ko", "pb", "es"]
                )
                await translator.close()
                return out

            output = asyncio.run(run())
            self.assertIn("pb", output)
            self.assertIn("insano", output["pb"])
            combined = "\n".join(m["content"] for m in _Handler.payloads[0]["messages"])
            self.assertIn("t1=Portuguese (Brazil) (pb)", combined)
            self.assertNotIn('"pb":"..."', combined)
        finally:
            server.shutdown()
            server.server_close()

    def test_qwen_fanout_batches_large_target_sets(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        _Handler.payloads.clear()
        try:
            translator = QwenLocalTranslator(
                enabled=True, model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"), runtime="koboldcpp",
                koboldcpp_path=Path("missing-koboldcpp.exe"), host="127.0.0.1",
                port=server.server_port, auto_start=False, cpu_threads=4,
                context_size=2048, startup_timeout_seconds=30, request_timeout_seconds=10,
                max_output_tokens=256, temperature=0.0, top_p=0.8, log_dir=Path("logs"),
                fanout_batch_size=4,
            )

            async def run():
                out = await translator.translate_many(
                    "bro that was wild lol", "en", ["ko", "ar", "zh", "es", "pb", "de", "fr", "ru"]
                )
                await translator.close()
                return out

            output = asyncio.run(run())
            self.assertEqual(len(output), 8)
            self.assertEqual(len(_Handler.payloads), 2)
            self.assertLessEqual(_Handler.payloads[0]["max_tokens"], 256)
            self.assertLessEqual(_Handler.payloads[1]["max_tokens"], 256)
        finally:
            server.shutdown()
            server.server_close()

    def test_qwen_runtime_is_loopback_only(self):
        with self.assertRaises(ValueError):
            QwenLocalTranslator(
                enabled=True,
                model_path=Path("missing.gguf"),
                server_path=Path("missing-llama-server.exe"),
                host="0.0.0.0",
                port=8091,
                auto_start=False,
                cpu_threads=4,
                context_size=4096,
                startup_timeout_seconds=30,
                request_timeout_seconds=10,
                max_output_tokens=256,
                temperature=0.15,
                top_p=0.8,
                log_dir=Path("logs"),
            )

    def test_corrupt_unicode_output_triggers_fallback_error(self):
        with self.assertRaises(QwenError):
            QwenLocalTranslator._clean_output("한국어 \ufffd", "hello")

    def test_engine_backend_order_is_qwen_then_m2m_then_argos(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        translate_section = text[text.index("    async def translate(\n", text.index("class ArgosEngine")):]
        qwen = translate_section.index("self.qwen.translate")
        m2m = translate_section.index("self.m2m100.translate")
        argos = translate_section.index("self._translate_argos")
        self.assertLess(qwen, m2m)
        self.assertLess(m2m, argos)

    def test_room_context_is_memory_only_and_forwarded_to_engine(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("self._room_context", text)
        self.assertIn("context_snapshot", text)
        self.assertIn("context=context", text)
        db_text = (root / "src" / "translator_bot" / "db.py").read_text(encoding="utf-8")
        self.assertNotIn("room_context", db_text)

    def test_managed_runtime_does_not_inherit_provider_credentials_or_log_raw_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            translator = QwenLocalTranslator(
                enabled=True, model_path=root / "model.gguf", server_path=root / "llama.exe",
                koboldcpp_path=root / "kobold.exe", host="127.0.0.1", port=8091,
                auto_start=True, cpu_threads=2, context_size=2048, startup_timeout_seconds=30,
                request_timeout_seconds=10, max_output_tokens=256, temperature=0.0,
                top_p=0.8, log_dir=root / "logs",
            )
            for runtime in ("koboldcpp", "llama_cpp"):
                with self.subTest(runtime=runtime), patch.dict(os.environ, {
                    "DISCORD_TOKEN": "test-discord-token", "GOOGLE_TRANSLATE_API_KEY": "test-google-key",
                    "DEEPL_API_KEY": "test-deepl-key", "GEMINI_API_KEY": "test-gemini-key",
                    "GOOGLE_APPLICATION_CREDENTIALS": "test-file", "HF_TOKEN": "test-hf",
                    "TOFFEE_TEST_NON_SECRET": "preserved",
                }), patch("translator_bot.qwen.subprocess.Popen") as spawn:
                    translator._spawn_server(runtime)
                    kwargs = spawn.call_args.kwargs
                    self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
                    self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                    self.assertEqual(kwargs["env"]["TOFFEE_TEST_NON_SECRET"], "preserved")
                    for secret in ("DISCORD_TOKEN", "GOOGLE_TRANSLATE_API_KEY", "DEEPL_API_KEY",
                                   "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "HF_TOKEN"):
                        self.assertNotIn(secret, kwargs["env"])
                        self.assertIn(secret, os.environ)
                    self.assertFalse((root / "logs").exists())

    def test_qwen_server_launch_resolves_model_and_runtime_paths(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "qwen.py").read_text(encoding="utf-8")
        section = text[text.index("    def _spawn_server(self, runtime: str) -> None:"):text.index("    async def _wait_for_ready", text.index("    def _spawn_server(self, runtime: str) -> None:"))]
        self.assertIn("self._runtime_path(runtime).resolve()", section)
        self.assertIn("self.model_path.resolve()", section)
        self.assertIn('"--model", str(model_path)', section)

    def test_windows_koboldcpp_installer_targets_nocuda_release(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts" / "koboldcpp.ps1").read_text(encoding="utf-8")
        self.assertIn("LostRuins/koboldcpp/releases/latest", script)
        self.assertIn("nocuda", script.lower())
        self.assertIn("koboldcpp_nocuda.exe", script)
        self.assertIn("Tls12", script)
        install = (root / "scripts" / "install.ps1").read_text(encoding="utf-8")
        self.assertIn(r"scripts\koboldcpp.ps1", install)

    def test_windows_llama_installer_targets_cpu_x64_release(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts" / "llama.ps1").read_text(encoding="utf-8")
        self.assertIn("ggml-org/llama.cpp/releases/latest", script)
        self.assertIn("bin-win-cpu-x64", script)
        self.assertIn("llama-server.exe", script)
        self.assertIn("Tls12", script)


if __name__ == "__main__":
    unittest.main()
