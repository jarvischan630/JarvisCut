"""归款与取舍：优先模型（b.ai DeepSeek），未配置时走规则；两者都必须给出可核对的理由。"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import cards, config, windows

SKU_TEXT_RE = re.compile(r"[A-Za-z]{1,8}[- ]?[A-Za-z0-9]{2,4}[- ]?\d{3,}|[A-Za-z]{2,8}\d{3,}")
PRODUCT_WORDS = ("尺码", "码数", "版型", "材质", "面料", "克重", "颜色", "色号", "到手", "券", "链接", "库存",
                 "款", "上身", "试穿", "厚", "薄", "版", "面料", "羽绒", "羊毛", "貂", "针织", "裤", "裙", "外套")
IDLE_RULES = {
    "开场": ("欢迎", "开播", "家人们", "都来了", "晚上好", "下午好", "新来的"),
    "福利": ("福利", "抽奖", "红包", "福袋", "点赞", "截屏", "关注"),
    "催单": ("下单", "拍下", "库存", "倒计时", "上车", "抢", "最后", "手速"),
    "下播": ("下播", "拜拜", "明天见", "最后一件", "收工"),
}
BRIEF = """你是直播带货素材的归款编辑。输入是一个 10 分钟窗口里的话题块（blocks）和当时页面上的商品卡事件（cards）。
对每个块给出唯一结论，四选一：
- take：这一段能独立成为某个款的可剪素材（讲这个款、有可用描述）
- drop：讲了某款但信息量低/重复/与已选重复，不值得剪
- idle：与所有款无关的场控话术（开场/福利/催单/闲聊/下播）
- pending：卡片与口播冲突、或缺证据无法判断（宁可不判，不要猜）
字段：{"blocks":[{"id":"b001","verdict":"take|drop|idle|pending","sku":"货号或空","subtype":"开场|福利|催单|闲聊|下播|其他","reason":"一句可核对依据","selling_points":["最多3条"],"confidence":0.0}]}
规则：
1. sku 只能用 cards 里出现过的货号；口播读法（如"七零三六"）不算新货号。
2. 卡片和口播明显指不同款时给 pending，并在 reason 写清冲突。
3. 只使用块里真实出现的内容，不补词、不推断没说的卖点。
4. 每块都必须出现且只出现一次。不输出推理过程。"""


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _json_from_text(text: str) -> dict:
    """模型偶尔会包代码围栏或前后带解释；只认第一个 { 到最后一个 }。"""
    body = (text or "").strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1]
        body = body.rsplit("```", 1)[0]
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回 JSON")
    return json.loads(body[start:end + 1])


def _similar(a: str, b: str) -> float:
    a, b = _clean(a), _clean(b)
    if not a or not b:
        return 0.0
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    hits = sum(1 for ch in set(short) if ch in long)
    return hits / max(1, len(set(short)))


def _idle_subtype(text: str) -> str:
    for subtype, words in IDLE_RULES.items():
        if any(word in text for word in words):
            return subtype
    return "闲聊"


def rule_blocks(blocks: list[dict], events: list[dict], known_skus: set[str]) -> list[dict]:
    """没有模型时的保守规则：卡片时间窗为主，文本为辅。"""
    out: list[dict] = []
    taken_texts: list[str] = []
    for block in blocks:
        span = (block["start"], block["end"])
        inside = [e for e in events
                  if cards.event_end(e) >= span[0] - 2 and cards.event_start(e) <= span[1] + 2]
        sku, ratio = cards.dominant_sku(inside, span[0], span[1])
        text = block["text"]
        words = [word for word in PRODUCT_WORDS if word in text]
        token = SKU_TEXT_RE.search(text)
        reason = ""
        selling = [w for w in words][:3]
        idle_hit = any(word in text for group in IDLE_RULES.values() for word in group)
        if idle_hit and not words and not token:
            # 卡片同窗不等于在讲这款：纯场控话术优先归废话。
            out.append({
                "id": block["id"], "verdict": "idle", "sku": None,
                "subtype": _idle_subtype(text),
                "reason": "场控话术（卡片同窗但没有产品描述）",
                "selling_points": [], "confidence": 0.2,
            })
            continue
        if token and token.group(0).upper().replace(" ", "-") in known_skus:
            sku, ratio = token.group(0).upper().replace(" ", "-"), 0.0
            reason = f"口播提到已知货号 {sku}"
        if sku and ratio >= 0.35:
            if any(_similar(text, prev) >= 0.75 for prev in taken_texts):
                verdict, reason = "drop", f"与已选内容高度重复（{ratio:.0%} 卡片覆盖）"
            elif block["end"] - block["start"] < 4.0:
                verdict, reason = "drop", "时长短且无可核对卖点"
            else:
                verdict, reason = "take", f"卡片覆盖 {ratio:.0%}，块内讲该款"
                taken_texts.append(text)
        elif words and not sku:
            verdict, reason = "pending", "有产品描述词但缺卡片证据"
        elif words and sku:
            verdict, reason = "pending", f"卡片指向 {sku} 但只覆盖 {ratio:.0%}，需人工核款"
        else:
            verdict, reason = "idle", "与款无关的场控话术"
        out.append({
            "id": block["id"],
            "verdict": verdict,
            "sku": sku if verdict in ("take", "drop", "pending") else None,
            "subtype": _idle_subtype(text) if verdict == "idle" else None,
            "reason": reason,
            "selling_points": selling,
            "confidence": round(ratio, 2) if verdict == "take" else 0.3,
        })
    return out


def ask_model(blocks: list[dict], events: list[dict], known_skus: set[str]) -> list[dict]:
    key = config.model_key()
    if not key:
        raise RuntimeError("未配置 b.ai 凭据")
    payload = {
        "cards": events,
        "known_skus": sorted(known_skus)[:200],
        "blocks": [{"id": b["id"], "start": b["start"], "end": b["end"], "text": b["text"]} for b in blocks],
    }
    body = {
        "model": config.MODEL,
        "thinking": {"type": "enabled"},
        "reasoning_effort": "high",
        "max_tokens": config.MODEL_MAX_TOKENS,
        "messages": [
            {"role": "system", "content": BRIEF},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    # 该模型不接受 response_format=json_object（会 400，code 400006），
    # 所以只靠 system prompt 约束 + 下面这段容错解析。
    request = urllib.request.Request(
        config.MODEL_SCOPE,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=config.MODEL_TIMEOUT) as response:
        reply = json.load(response)
    choice = reply["choices"][0]
    if choice.get("finish_reason") not in ("stop", None):
        raise ValueError(f"模型输出不完整（{choice.get('finish_reason')}）")
    data = _json_from_text(choice["message"].get("content") or "")
    rows = data.get("blocks")
    if not isinstance(rows, list) or len(rows) != len(blocks):
        raise ValueError("模型回执块数不匹配")
    allowed = {b["id"] for b in blocks}
    out = []
    for row in rows:
        if row.get("id") not in allowed:
            raise ValueError("模型回执引用了不存在的块")
        verdict = row.get("verdict")
        if verdict not in ("take", "drop", "idle", "pending"):
            raise ValueError(f"未知结论 {verdict}")
        sku = (row.get("sku") or "").strip().upper() or None
        if verdict in ("take", "drop") and sku and sku not in known_skus:
            verdict, sku = "pending", sku
        reason = (row.get("reason") or "")[:200]
        if verdict == "take" and not sku:
            # 没有货号的 take 不能进款库：宁可待核，也不要"不知道是谁"的选入。
            verdict, reason = "pending", (reason + "（未归到货号）")[:200]
        out.append({
            "id": row["id"],
            "verdict": verdict,
            "sku": sku,
            "subtype": row.get("subtype") if verdict == "idle" else None,
            "reason": reason,
            "selling_points": [str(s)[:40] for s in (row.get("selling_points") or [])][:3],
            "confidence": float(row.get("confidence") or 0),
        })
    return out


def split_on_card_change(blocks: list[dict], events: list[dict]) -> list[dict]:
    """在换款点切块：一块不跨两个款，避免"一半讲 A、一半讲 B"被合并判定。"""
    points = set()
    for event in events:
        points.add(round(cards.event_start(event), 2))
        points.add(round(cards.event_end(event), 2))
    points = sorted(p for p in points if p > 0)
    out: list[dict] = []
    for block in blocks:
        cuts = [p for p in points if block["start"] + 0.5 < p < block["end"] - 0.5]
        if not cuts:
            out.append(block)
            continue
        groups, current, index = [], [], 0
        for sentence in block["sentences"]:
            sentence_start = sentence.get("abs_start", sentence["start"])
            while index < len(cuts) and sentence_start >= cuts[index]:
                if current:
                    groups.append(current)
                    current = []
                index += 1
            current.append(sentence)
        if current:
            groups.append(current)
        for group in groups:
            if not group:
                continue
            out.append({"id": "", "start": group[0].get("abs_start", group[0]["start"]),
                        "end": group[-1].get("abs_end", group[-1]["end"]),
                        "text": "".join(row["text"] for row in group), "sentences": group})
    for number, block in enumerate(out, 1):
        block["id"] = f"b{number:03d}"
    return out


def analyze(session_id: str, window: dict, known_skus: set[str]) -> dict:
    line = windows.timeline(session_id)
    segment = next(s for s in line["segments"] if s["id"] == window["segment_id"])
    rows = cards.load(session_id)
    start_ts = line.get("session_start_ts") or 0
    import datetime as dt
    session_start = dt.datetime.fromtimestamp(start_ts).astimezone()
    events = cards.projection(rows, session_start, segment["t0"], window["start"], window["end"])
    blocks = windows.blocks_for(window)
    if events:
        blocks = split_on_card_change(blocks, events)
    if not blocks:
        return {"blocks": [], "events": events, "verdicts": [], "coverage": {"blocks": 0, "coverage": 1.0}, "by": "none"}
    by = "rule"
    verdicts = None
    if config.model_key():
        try:
            verdicts = ask_model(blocks, events, known_skus)
            by = "model"
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, KeyError, TimeoutError) as exc:
            verdicts = None
            by = f"rule(模型失败: {str(exc)[:80]})"
    if verdicts is None:
        verdicts = rule_blocks(blocks, events, known_skus)
    merged = []
    for block, verdict in zip(blocks, verdicts):
        merged.append({**block, **verdict})
    counts = windows.coverage(blocks, {v["id"]: v["verdict"] for v in verdicts})
    return {"blocks": merged, "events": events, "coverage": counts, "by": by}
