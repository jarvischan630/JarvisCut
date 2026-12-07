"""同款定剪。模型选原句，本地核对来源、结构和时长。"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, library
from .store import now, read, write

MODELS = {"deepseek": "deepseek-v4.1-flash", "luna": "gpt-6-luna"}
STYLES = {"classic": ("Jarvis 原版", 60, 80, 30, 95),
          "official": ("秦磊官方样片风格", 45, 58, 42, 70)}
ROLES = ("hook", "proof", "detail", "fit", "close")
COMMERCE = re.compile(r"(库存|现货|七百单|六百条|售完|抢完|活动仅|只有直播间|[0-9一二两三四五六七八九十百千幺零]+\s*(折|元|块钱)|[¥￥])")


class ReviewError(RuntimeError):
    pass


def snapshot(sku: str, session_id: str | None = None) -> tuple[dict, dict]:
    records = []
    for row in library.records(kind="take", sku=sku, limit=200):
        if row["id"].endswith("-h"):
            continue
        item = library.record(row["id"])
        if (not item.get("superseded_by") and Path(item["source"]).is_file()
                and (session_id is None or item["session_id"] == session_id)):
            records.append(item)
    if not records:
        raise ReviewError("这款还没有可读的原声素材")
    if session_id is None:
        latest = max(item["session_id"] for item in records)
        records = [item for item in records if item["session_id"] == latest]
    candidates, sources = {}, {}
    seen = set()
    for item in sorted(records, key=lambda x: (x["in_s"], x["id"])):
        for sentence in item["sentences"]:
            key = (item["source"], sentence["start"], sentence["end"])
            if key in seen or not sentence["text"].strip():
                continue
            seen.add(key)
            sid = str(len(candidates) + 1)
            candidates[sid] = {"record": item["id"], "n": sentence["n"], "at": round(
                item["in_s"] - item["local_in"] + sentence["start"], 2),
                "seconds": round((sentence["end"] - sentence["start"]) / config.SPEED, 2),
                "text": sentence["text"]}
            if sources:
                previous, last = next(reversed(sources.values()))
                if (previous["source"] == item["source"] and sentence["n"] == last["n"] + 1
                        and 0 <= sentence["start"] - last["end"] <= 1.2):
                    candidates[sid]["continues"] = str(int(sid) - 1)
            if 1 <= candidates[sid]["seconds"] <= 5.2 and not COMMERCE.search(sentence["text"]):
                candidates[sid]["hook_ok"] = True
            sources[sid] = (item, sentence)
    return candidates, sources


def digest(candidates: dict) -> str:
    return hashlib.sha256(json.dumps(candidates, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate(plan: dict, sources: dict, style: str) -> list[dict]:
    if not isinstance(plan, dict) or plan.get("decision") not in {"approve", "hold"}:
        raise ReviewError("模型没有给出有效定剪结论")
    if plan["decision"] == "hold":
        raise ReviewError(str(plan.get("missing") or "本款需要补录原声")[:300])
    selections = plan.get("shots")
    if not isinstance(selections, list) or not 3 <= len(selections) <= 26:
        raise ReviewError("必须交付有效的开头、实证与结尾编排")
    takes, marked = [], {}
    for shot in selections:
        if not isinstance(shot, dict):
            raise ReviewError("镜头格式无效")
        role, ids, reason = shot.get("role"), shot.get("ids"), shot.get("why")
        if (role not in ROLES or not isinstance(reason, str) or not reason.strip()
                or not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in sources for i in ids)):
            raise ReviewError("镜头必须引用实际原句编号并说明理由")
        pairs = [sources[i] for i in ids]
        source = pairs[0][0]
        sentences = [pair[1] for pair in pairs]
        for j, (record, sentence) in enumerate(pairs):
            if (record["source"] != source["source"] or (j and
                (sentence["n"] != sentences[j - 1]["n"] + 1
                 or not 0 <= sentence["start"] - sentences[j - 1]["end"] <= 1.2))):
                raise ReviewError("一句话内的连续选段跨源或有过长静音")
        start, end = sentences[0]["start"], sentences[-1]["end"]
        if end <= start or any(start < right and end > left for left, right in marked.get(source["source"], [])):
            raise ReviewError("模型选段包含重叠或时间倒序")
        marked.setdefault(source["source"], []).append((start, end))
        spoken = "".join(s["text"] for s in sentences)
        if COMMERCE.search(spoken):
            raise ReviewError("包含待核的价格、库存、销量或活动说法")
        if role == "hook" and (len(ids) != 1 or not 1 <= (end - start) / config.SPEED <= 5.2 or len(spoken.strip("，。！？ ")) < 4):
            raise ReviewError("首句应是 5 秒左右内能说完整的原声钩子")
        takes.append({**source, "local_in": start, "local_out": end, "sentences": sentences,
                      "text": spoken, "edit_role": role, "edit_reason": reason[:220]})
    roles = [take["edit_role"] for take in takes]
    if (roles[0] != "hook" or roles.count("hook") != 1 or "proof" not in roles[1:4]
            or roles[-1] != "close" or any(role != "close" for role in roles[roles.index("close") :])):
        raise ReviewError("钩子后要尽快给同款证据，最后给出完整收束")
    _, _, _, minimum, maximum = STYLES[style]
    duration = sum(round((t["local_out"] - t["local_in"]) / config.SPEED * config.FPS)
                   for t in takes) / config.FPS
    if not minimum <= duration <= maximum:
        raise ReviewError(f"有效原声 {duration:.1f} 秒，商用范围 {minimum}–{maximum} 秒")
    return takes


def _standard_cost(model: str, usage: dict, started: str) -> float | None:
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    detail = usage.get("prompt_tokens_details") or {}
    cached = detail.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))
    if any(not isinstance(value, int) for value in (prompt, output, cached)) or not 0 <= cached <= prompt:
        return None
    written = detail.get("cache_write_tokens") or usage.get("cache_creation_input_tokens") or 0
    if not isinstance(written, int) or not 0 <= written <= prompt - cached:
        return None
    if model == MODELS["luna"]:
        if prompt > 272000:
            return None
        # B.AI published standard 30-minute cache-write rate.
        return round(((prompt - cached - written) * .10 + cached * .01 + written * .125 + output * .50) / 1_000_000, 9)
    stamp = datetime.fromisoformat(started).astimezone(timezone(timedelta(hours=8)))
    peak = stamp.weekday() < 5 and (9 <= stamp.hour < 12 or 14 <= stamp.hour < 18)
    rates = (.30, .006, 1.20) if peak else (.15, .003, .60)
    return round(((prompt - cached) * rates[0] + cached * rates[1] + output * rates[2]) / 1_000_000, 9)


def _request(model_key: str, candidates: dict, style: str, attempt: dict) -> dict:
    key = config.model_key()
    if not key:
        raise ReviewError("B.AI 凭据未配置")
    model = MODELS[model_key]
    _, low, high, minimum, maximum = STYLES[style]
    prompt = f"""你是直播服装切片定剪师。以下同款归档是候选，不保证每句仍在讲目标款；剔除换品、场控、寒暄、废话和断句，完整问答保留。
剪成 {low}–{high} 秒，完整内容实际可接受 {minimum}–{maximum} 秒；表中 seconds 已按 1.2 倍计算。开头一条完整原声在 5 秒左右内提出让人想看下去的痛点、感受、结果、反差或上身展示。紧接可支持开头承诺的同款证据（面料、做工、穿搭或版型），中段讲清真实细节，结尾用完整尺码、搭配或真诚推荐收束。可以重新编排镜头。同一个镜头内选相邻连续原句，避免裸接短语或碎句。hook 只能选一条 hook_ok 为 true 的原句。全片每条原句仅用一次，确实算够总时长再返回 approve。
每个镜头建议只引用一句。多句同镜头时，后一条的 continues 字段必须指向刚选的前一句编号。没有 continues 就分成两镜，即使原句编号相邻。收尾允许由连续多个 close 镜头组成，例如尺码回答接一句真实推荐。close 之后不要回到中段。禁用未核实的价格、库存、销量、链接编号、促销、品牌比较和绝对化宣传。素材确实不足就 hold 并给出缺项。钩子要像主播在开场，完整、有具体看点。只交 JSON，不加 Markdown 或思考文本。格式：
{{"decision":"approve","shots":[{{"role":"hook|proof|detail|fit|close","ids":["原句编号"],"why":"具体作用"}}]}}
或 {{"decision":"hold","missing":"最缺的素材"}}。"""
    limit = 32768
    payload = {"model": model, "messages": [{"role": "system", "content": prompt},
                {"role": "user", "content": "候选原句 JSON。请返回 JSON。\n" + json.dumps(candidates, ensure_ascii=False, separators=(",", ":"))}],
               "reasoning_effort": "high"}
    if model_key == "deepseek":
        payload.update(max_tokens=limit, thinking={"type": "enabled"})
        endpoint = "chat/completions"
    else:
        endpoint = "responses"
        payload = {"model": model, "instructions": prompt, "input": "Review the following candidate JSON. Return JSON.\\n" + payload["messages"][1]["content"],
                   "reasoning": {"effort": "high"}, "max_output_tokens": limit,
                   "text": {"format": {"type": "json_object"}}}
    attempt["max_output_tokens"] = limit
    req = urllib.request.Request("https://api.b.ai/v1/" + endpoint,
                                 data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=max(300, config.MODEL_TIMEOUT)) as response:
            attempt["http_status"] = response.status
            attempt["request_id"] = response.headers.get("x-request-id")
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        attempt["http_status"] = exc.code
        error = json.loads(exc.read()).get("error", {}) if exc.headers.get_content_type() == "application/json" else {}
        info = error.get("code") or error.get("type") or "请求失败"
        message = str(error.get("message") or "").replace(key, "[redacted]")[:180]
        raise ReviewError(f"B.AI HTTP {exc.code} · {info} · {message}") from exc
    attempt["provider_id"] = body.get("id")
    attempt["usage"] = body.get("usage")
    usage = attempt["usage"]
    if model_key == "luna":
        if isinstance(usage, dict):
            usage = {**usage, "prompt_tokens": usage.get("input_tokens"),
                     "completion_tokens": usage.get("output_tokens"),
                     "prompt_tokens_details": usage.get("input_tokens_details"),
                     "completion_tokens_details": usage.get("output_tokens_details")}
            attempt["usage"] = usage
        if isinstance(usage, dict):
            attempt["standard_usd"] = _standard_cost(model, usage, attempt["started_at"])
        attempt["finish_reason"] = body.get("status")
        missing = (body.get("incomplete_details") or {}).get("reason")
        if attempt["finish_reason"] != "completed":
            attempt["finish_reason"] = missing or attempt["finish_reason"]
            raise ReviewError(f"B.AI 输出未完整结束（{attempt['finish_reason']}）")
        content = "".join(item.get("text", "") for block in body.get("output", [])
                          if block.get("type") == "message"
                          for item in block.get("content", []) if item.get("type") == "output_text")
    else:
        if isinstance(usage, dict):
            attempt["standard_usd"] = _standard_cost(model, usage, attempt["started_at"])
        choices = body.get("choices") or []
        if not choices:
            raise ReviewError("B.AI 没有返回选段")
        choice = choices[0]
        attempt["finish_reason"] = choice.get("finish_reason")
        if attempt["finish_reason"] != "stop":
            raise ReviewError(f"B.AI 输出未完整结束（{attempt['finish_reason']}）")
        content = (choice.get("message") or {}).get("content")
    try:
        return json.loads(content)
    except (ValueError, KeyError, TypeError) as exc:
        raise ReviewError("B.AI 返回的定剪 JSON 无法读取") from exc


def review_path(review_id: str) -> Path:
    if not re.fullmatch(r"r-[0-9a-f]{12}-[AB]", review_id):
        raise ReviewError("定剪编号无效")
    return config.LIBRARY / "reviews" / f"{review_id}.json"


def decide(review_id: str, sku: str, style: str, model: str, candidates: dict, sources: dict) -> dict:
    session_id = next(iter(sources.values()))[0]["session_id"]
    row = {"id": review_id, "sku": sku, "session_id": session_id, "style": style,
           "fingerprint": digest(candidates), "input_sentences": len(candidates),
           "model": MODELS[model], "provider": "B.AI", "status": "reviewing", "started_at": now(),
           "usage": None, "standard_usd": None}
    path = review_path(review_id)
    write(path, row)
    started = time.monotonic()
    try:
        row["plan"] = _request(model, candidates, style, row)
        if isinstance(row["plan"], dict) and row["plan"].get("decision") == "hold":
            row.update(status="hold", reason=str(row["plan"].get("missing") or "本款素材待补")[:300])
        else:
            row["selections"] = selections(row["plan"], sources, style)
            row["status"] = "approved"
    except (OSError, ValueError, ReviewError) as exc:
        row.update(status="blocked", reason=str(exc)[:300])
    finally:
        row.update(seconds=round(time.monotonic() - started, 2), ended_at=now())
        write(path, row)
    return row


def selections(plan: dict, sources: dict, style: str) -> list[dict]:
    takes = validate(plan, sources, style)
    return [
        {"at": round(t["in_s"] - sources[shot["ids"][0]][0]["local_in"] + t["local_in"], 2),
         "text": t["text"], "role": t["edit_role"], "why": t["edit_reason"]}
        for t, shot in zip(takes, plan["shots"])
    ]


def approved(review_id: str | None, sku: str, style: str) -> tuple[dict, list[dict]]:
    row = read(review_path(review_id), {}) if review_id else {}
    if row.get("status") != "approved" or row.get("sku") != sku or row.get("style") != style:
        raise ReviewError("商业导出需要该款、该风格的有效同款定剪结果")
    candidates, sources = snapshot(sku, row["session_id"])
    if digest(candidates) != row["fingerprint"]:
        raise ReviewError("素材已变化，请重新定剪")
    return row, validate(row["plan"], sources, style)
