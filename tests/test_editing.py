import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import api, editing


class CommercialGateTest(unittest.TestCase):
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
