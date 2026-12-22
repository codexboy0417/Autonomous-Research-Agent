import asyncio
import io
import json
import unittest
from unittest.mock import patch

from backend.llm_manager import SmartLLMManager, mask_api_key


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class SmartLLMManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_thinking_model_scales_output_tokens_and_retries(self):
        mgr = SmartLLMManager()
        mgr.ollama_enabled = False
        mgr.providers["google"].authenticated = True
        mgr.providers["google"].enabled = True
        mgr.providers["google"].selected_model = "gemini-3-flash-preview"

        recorded_max_tokens = []
        responses = [
            (200, {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"thought": True, "text": "internal thought"}]}}]}, ""),
            (200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"thought": True, "text": "thinking"}, {"text": "{\"ok\": true}"}]}}]}, ""),
        ]

        async def fake_http_request(method, url, headers=None, json_body=None, timeout=35.0):
            recorded_max_tokens.append(json_body["generationConfig"]["maxOutputTokens"])
            return responses.pop(0)

        with patch.dict("os.environ", {"GEMINI_API_KEY": "AIzaSyTESTKEY"}), patch(
            "backend.llm_manager._http_request", side_effect=fake_http_request
        ):
            ok, text, err = await mgr._invoke_single(
                pid="google",
                model="gemini-3-flash-preview",
                prompt="Return json",
                system_prompt="Be concise",
                max_tokens=320,
                temperature=0.2,
                json_mode=True,
            )

        self.assertTrue(ok, f"Unexpected failure: {err}")
        self.assertEqual(text, '{"ok": true}')
        self.assertEqual(len(recorded_max_tokens), 2)
        self.assertGreaterEqual(recorded_max_tokens[0], 1280)
        self.assertGreaterEqual(recorded_max_tokens[1], 2560)

    async def test_gemini_429_auto_fails_over_to_sibling_model(self):
        mgr = SmartLLMManager()
        mgr.ollama_enabled = False
        mgr.providers["google"].api_key = "AIzaSyTESTKEY"
        mgr.providers["google"].authenticated = True
        mgr.providers["google"].enabled = True
        mgr.providers["google"].selected_model = "gemini-3-flash-preview"

        called_urls = []

        async def fake_http_request(method, url, headers=None, json_body=None, timeout=45.0):
            called_urls.append(url)
            if "gemini-3-flash-preview:" in url:
                return 429, {"error": {"message": "Quota exceeded"}}, "Quota exceeded"
            return 200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Recovered on sibling"}]}}]}, ""

        with patch.dict("os.environ", {"GEMINI_API_KEY": "AIzaSyTESTKEY"}), patch(
            "backend.llm_manager._http_request", side_effect=fake_http_request
        ):
            ok, text, err = await mgr._invoke_single(
                pid="google",
                model="gemini-3-flash-preview",
                prompt="Synthesize topic",
                system_prompt="Concise",
                max_tokens=400,
                temperature=0.2,
                json_mode=False,
            )

        self.assertTrue(ok, f"Unexpected failure: {err}")
        self.assertEqual(text, "Recovered on sibling")
        self.assertGreaterEqual(len(called_urls), 2)
        self.assertIn("gemini-3.1-flash-lite-preview", called_urls[1])

    async def test_ollama_efficiency_ranking_and_companion_filtering(self):
        mgr = SmartLLMManager()
        mgr.sys_ram_gb = 16.0

        sample_models = [
            {"name": "nomic-embed-text:latest", "size": 274_000_000, "details": {"parameter_size": "137M"}},
            {"name": "llama3.1:70b", "size": 42_000_000_000, "details": {"parameter_size": "70B", "quantization_level": "Q4_K_M"}},
            {"name": "llama3.2:3b", "size": 2_000_000_000, "details": {"parameter_size": "3B", "quantization_level": "Q4_K_M"}},
            {"name": "qwen2.5:7b", "size": 4_700_000_000, "details": {"parameter_size": "7.6B", "quantization_level": "Q4_K_M"}},
            {"name": "tinyllama:1.1b", "size": 637_000_000, "details": {"parameter_size": "1.1B", "quantization_level": "Q4_0"}},
        ]
        ranked = mgr.rank_ollama_models(sample_models, warm_names={"qwen2.5:7b"})

        self.assertEqual(ranked["embedding_models"], ["nomic-embed-text:latest"])
        self.assertEqual(ranked["primary_model"], "qwen2.5:7b")
        # Companion worker must satisfy quality threshold (>=2.0B, efficiency>=70) instead of downgrading to 1.1B
        self.assertEqual(ranked["fast_model"], "llama3.2:3b")

    async def test_concurrent_load_balancing_and_429_failover(self):
        mgr = SmartLLMManager()
        mgr.ollama_enabled = True
        mgr.providers["ollama"].authenticated = True
        mgr.providers["ollama"].enabled = True
        mgr.providers["ollama"].selected_model = "qwen2.5:7b"
        mgr.ollama_state["primary_model"] = "qwen2.5:7b"
        mgr.ollama_state["fast_model"] = "llama3.2:3b"

        for pid, model in [("google", "gemini-2.5-flash"), ("groq", "llama-3.3-70b-versatile")]:
            mgr.providers[pid].authenticated = True
            mgr.providers[pid].enabled = True
            mgr.providers[pid].selected_model = model

        async def mock_invoke(pid, model, prompt, system_prompt, max_tokens, temperature, json_mode):
            await asyncio.sleep(0.03)
            if pid == "groq" and "TRIGGER_429" in prompt:
                return False, "", "HTTP 429: Rate limit exceeded"
            return True, f"Handled by {pid}:{model}", ""

        mgr._invoke_single = mock_invoke
        mgr.set_strategy("balanced")

        tasks = [
            mgr.generate("Task A", agent_id="Dr_Arxiv", task_type="fast_analysis"),
            mgr.generate("Task B", agent_id="Data_Dex", task_type="reasoning"),
            mgr.generate("Task C", agent_id="Vera_Audit", task_type="fast_analysis"),
            mgr.generate("Task D", agent_id="Pam_Reproduce", task_type="fast_analysis"),
            mgr.generate("Task E", agent_id="Ryan_Consensus", task_type="reasoning"),
            mgr.generate("Task F", agent_id="The_Boss_BatchA", task_type="long_synthesis"),
        ]
        results = await asyncio.gather(*tasks)
        used_providers = {r["provider"] for r in results}
        self.assertTrue(all(r["ok"] for r in results))
        self.assertGreaterEqual(len(used_providers), 2)

        # Force groq selection via zero request count, verify 429 puts groq in cooldown and fails over cleanly
        mgr.providers["groq"].total_requests = 0
        mgr.providers["google"].total_requests = 10
        mgr.providers["ollama"].total_requests = 10
        fail_res = await mgr.generate("TRIGGER_429 test", agent_id="Data_Dex", task_type="fast_analysis")
        self.assertTrue(fail_res["ok"])
        self.assertNotEqual(fail_res["provider"], "groq")
        self.assertGreater(mgr.providers["groq"].cooldown_until, 0.0)

    def test_mask_api_key_redacts_secrets(self):
        masked = mask_api_key("AIzaSyDUMMY1234567890SECRET9f2Q")
        self.assertTrue(masked.startswith("AIza"))
        self.assertTrue(masked.endswith("9f2Q"))
        self.assertNotIn("DUMMY1234567890SECRET", masked)


if __name__ == "__main__":
    unittest.main()
