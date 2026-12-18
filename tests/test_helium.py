"""18.12.2026: Gemini Helium i testtilstanden - Googles egen API (--native), kompakt svar og prisen."""

import json

from oversaetter.config import MODEL_PRICES, model_price
from oversaetter.oversaet import GEMINI_SAFETY_OFF, GeminiNative, chat_params, gemini_request, run_translate_test
from tests.helpers import cfg
from tests.test_trin_b5 import write_long


def payload_lines(body: dict) -> list:
    user = body["contents"][0]["parts"][0]["text"]
    return json.loads(user.split("\n\n", 1)[1])["lines"]


class FakeGoogle:
    """Svarer som Googles generateContent: kompakt "nr|tekst" eller JSON, med tænke-dele og usageMetadata."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        config = body["generationConfig"]
        if "ordliste" in body["systemInstruction"]["parts"][0]["text"].lower() and config.get("responseMimeType"):
            text = json.dumps({"terms": [], "addressing": []})
        elif config.get("responseMimeType"):
            text = json.dumps({"lines": [{"i": x["i"], "da": f"Dansk {x['i']}"} for x in payload_lines(body)]})
        else:
            text = "\n".join(f"{x['i']}|Dansk {x['i']}" for x in payload_lines(body))
        return {
            "candidates": [
                {"content": {"parts": [{"text": "tænker...", "thought": True}, {"text": text}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100, "thoughtsTokenCount": 50},
        }


def test_helium_price_is_known():
    assert MODEL_PRICES["gemini-helium"] == (1.50, 7.50)
    assert model_price("gemini-helium", 1_000_000, 1_000_000) == 9.0


def test_request_for_helium_compact_minimal_and_safety_off():
    params = chat_params("gemini", "gemini-helium", "minimal", "SYS", "USER", compact=True)
    body = gemini_request(params)
    config = body["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert "responseMimeType" not in config and "temperature" not in config  # Helium ignorerer temperatur
    assert body["safetySettings"] == GEMINI_SAFETY_OFF and config["maxOutputTokens"] >= 32768
    hydrogen = gemini_request(chat_params("gemini", "gemini-4-hydrogen", "low", "S", "U"))
    assert hydrogen["generationConfig"]["responseMimeType"] == "application/json"
    assert "temperature" in hydrogen["generationConfig"]


def test_native_run_with_compact(tmp_path):
    google = FakeGoogle()
    client = GeminiNative("nøgle", http=google)
    en = write_long(tmp_path, 10)
    out = tmp_path / "u.da.srt"
    code = run_translate_test(
        cfg(), en, str(out), "gemini", "gemini-helium", "minimal", client=client, extras=("kompakt",), native=True
    )
    assert code == 0
    assert google.calls and google.calls[0][1] == "models/gemini-helium:generateContent"
    text = out.read_text(encoding="utf-8")
    assert "Dansk 1" in text and "tænker" not in text


def test_native_needs_gemini(tmp_path):
    en = write_long(tmp_path, 3)
    code = run_translate_test(cfg(), en, str(tmp_path / "u.srt"), "anthropic", "m", client=object(), native=True)
    assert code == 2


def test_blocked_reply_is_an_error():
    client = GeminiNative("n", http=lambda m, p, b=None: {"promptFeedback": {"blockReason": "SAFETY"}})
    try:
        client.generate(chat_params("gemini", "gemini-helium", "low", "S", "U"))
    except RuntimeError as e:
        assert "intet svar" in str(e)
    else:
        raise AssertionError("ingen fejl")
