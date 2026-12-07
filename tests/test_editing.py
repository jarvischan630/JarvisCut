import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import api, editing, subtitles


class CommercialGateTest(unittest.TestCase):
    def test_commercial_captions_keep_words_together_and_format_price_digits(self):
        text = "你最后算完乱七八糟全部扣点啊税啊但是这个二幺九零"
        words = [{"text": c, "display": c + ("，" if c == "啊" else ""),
                  "start": i / 8, "end": (i + 1) / 8} for i, c in enumerate(text)]
        captions = subtitles.make_captions(words, 0, 4, {})
        lines = [line[2] for line in captions]
        self.assertTrue(any("扣点" in line for line in lines), lines)
        self.assertTrue(any("2190" in line for line in lines), lines)

    def test_no_approved_review_means_no_commercial_render(self):
        with patch.object(api, "_compose_takes", return_value=[{"date": "2026-12-07"}]), patch.object(api, "_job") as job:
            with self.assertRaises(HTTPException) as result:
                api.export_plan(api.ExportIn(sku="LL-SKZ2212"))
            self.assertEqual(result.exception.status_code, 409)
            job.assert_not_called()

    def test_consecutive_closing_shots_are_valid_but_cannot_resume_middle(self):
        texts = ["腿型不好看试试这个。", "这条裤子是直筒版型。", "上身这个黑色比较百搭。",
                 "尺码参照主播上身。", "想要好搭配可以选黑色。"]
        roles = ["hook", "proof", "detail", "close", "close"]
        sources = {
            str(i): ({"source": "same.mp4"}, {"n": i, "start": i * 20,
                     "end": i * 20 + (4 if i == 0 else 13), "text": text})
            for i, text in enumerate(texts)
        }
        plan = {"decision": "approve", "shots": [
            {"role": role, "ids": [str(i)], "why": role} for i, role in enumerate(roles)
        ]}
        self.assertEqual(len(editing.validate(plan, sources, "official")), len(roles))
        plan["shots"][2]["role"], plan["shots"][3]["role"] = "close", "detail"
        with self.assertRaisesRegex(editing.ReviewError, "完整收束"):
            editing.validate(plan, sources, "official")


class ModelReceiptTest(unittest.TestCase):
    def test_length_failure_retains_provider_usage(self):
        import io
        import json

        class Response(io.BytesIO):
            status = 200
            headers = {}

        payload = {"id": "provider-id", "usage": {"prompt_tokens": 500, "completion_tokens": 99},
                   "choices": [{"finish_reason": "length"}]}
        receipt = {"started_at": "2026-12-07T13:00:00+08:00"}
        with patch.object(editing.config, "model_key", return_value="mock"), patch.object(
                editing.urllib.request, "urlopen", return_value=Response(json.dumps(payload).encode())):
            with self.assertRaisesRegex(editing.ReviewError, "length"):
                editing._request("deepseek", {}, "official", receipt)
        self.assertEqual(receipt["usage"], payload["usage"])
        self.assertEqual(receipt["provider_id"], "provider-id")
