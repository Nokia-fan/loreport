"""Extract attributed excerpts from an already authorized, chronological IC view."""

import json
import re
from heapq import heappush, heappushpop

_LIMIT = 14 * 1024
_ROLES = "神父 修女 牧师 主教 酒保 酒馆老板 老板娘 店主 老板 管家 守卫 卫兵 警长 警官 医生 船长 侦探 教授 村长 镇长 旅店老板 车夫 商人 馆长 门卫".split()
_CHANGE = re.compile(r"收回|撤回|更正|作废|重来|改口|说错|口误|不算数|那段不算|改成|应为")
_PROMISE = re.compile(r"答应|约定|保证|承诺|发誓|愿意|我会|会帮|引荐|带你|交给|委托|拜托|promise", re.I)
_PROGRESS = re.compile(r"发现|找到|得知|确认|决定|取得|获得|抵达|到达|进入|离开|失踪|死亡|遇见|打开|拒绝|揭露|线索|钥匙|秘密|真相|交出|逃走|告知|交代|原来")
_WORD = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]*[”」』]?")
_LABEL = re.compile(r"^(?:【([^】]{1,20})】|([\w·]{1,20})[：:])")


def _terms(text):
    result = set()
    for word in _WORD.findall(text.casefold()):
        if word.isascii():
            result.add(word)
        else:
            result.update(word[i:i + 2] for i in range(len(word) - 1))
    return result


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _push(heap, entry, count):
    if len(heap) < count:
        heappush(heap, entry)
    else:
        heappushpop(heap, entry)


def _excerpt(text, query, anchors):
    def rank(match):
        line = match[0]
        return (bool(_CHANGE.search(line)), len(query & _terms(line)),
                any(n in line for n in anchors), bool(_PROMISE.search(line)),
                bool(_PROGRESS.search(line)))

    if len(text) <= 150:
        return text
    best = max(_SENTENCE.finditer(text), key=rank, default=None)
    start = best.start() if best else 0
    line = best[0] if best else text
    hit = _CHANGE.search(line) or _PROMISE.search(line) or _PROGRESS.search(line)
    pos = hit.start() if hit else min((line.index(n) for n in anchors if n in line), default=0)
    start = min(max(0, start + pos - 45), len(text) - 150)
    return ("…" if start else "") + text[start:start + 150] + ("…" if start + 150 < len(text) else "")


def summarize(events, focus, names):
    """Keep quotes as data. A possible retcon never silently deletes another turn."""
    focus = (focus or "")[:2048]
    query = _terms(focus)
    known = list(dict.fromkeys(n for n in names if n and len(n) <= 64))
    known.sort(key=lambda n: (n not in focus, -len(n)))
    labels = known[:96] + _ROLES
    story, conversations, changes, recent = [], [], [], []
    last = ()
    last_text = None
    for index, event in enumerate(events):
        raw = event.get("text") or ""
        text = (raw if len(raw) <= 4096 else raw[:3072] + "…" + raw[-1024:]).strip()
        if not text:
            continue
        actor = (event.get("identity") or event.get("name") or event.get("seat") or "")
        actor = str(actor)[:64]
        direct = [actor] if actor and event.get("portrayal") == "npc" else []
        label = _LABEL.match(text)
        if label and event.get("portrayal") == "host":
            direct.append(label[1] or label[2])
        for n in labels:
            if n in text and not any(n in other for other in direct):
                direct.append(n)
            if len(direct) >= 4:
                break
        terms = _terms(text)
        overlap = min(8, len(query & terms))
        promise = bool(_PROMISE.search(text))
        progress = bool(_PROGRESS.search(text))
        score = 4 * bool(actor and actor in focus) + overlap * 3 + promise * 6 + progress * 5 + bool(direct) * 2
        row = dict(id=event["id"], speaker=actor, text=_excerpt(text, query, direct))
        if "version" in event:
            row["version"] = event["version"]
        if event.get("portrayal"):
            row["portrayal"] = event["portrayal"]
        if _CHANGE.search(text) or event.get("version", 1) > 1:
            context = sorted(recent, key=lambda item: len(terms & item[0]), reverse=True)
            item = dict(row, context=[r for _, r in context[:2]])
            _push(changes, (overlap, index, item), 8)
        recent.insert(0, (terms, row))
        del recent[12:]
        # Repeated travel chatter should not evict distinct progress.
        if (actor, text) != last_text:
            _push(story, (score, index, row), 64)
        last_text = (actor, text)
        # Only attach the immediately following reply, never chain inferred links.
        for n in direct or last:
            rank = score + 30 * (n in focus) + 3 * (n in direct)
            _push(conversations, (rank, index, n, row), 128)
        last = direct

    result = dict(summary=[], npcs=[], corrections=[])
    remaining = _LIMIT - _size(result)
    for _, _, item in sorted(changes, reverse=True):
        cost = _size(item) + 1
        while remaining - cost < 9500 and item["context"]:
            item["context"].pop()
            cost = _size(item) + 1
        if remaining - cost >= 9500:
            result["corrections"].append(item)
            remaining -= cost
    groups = {}
    for _, _, n, row in sorted(conversations, reverse=True):
        group = groups.get(n)
        if group is None and len(groups) >= 8:
            continue
        if group is not None and len(group["interactions"]) >= 6:
            continue
        new = dict(name=n, interactions=[row])
        cost = _size(new if group is None else row) + 1
        if remaining - cost < 5000:
            continue
        if group is None:
            groups[n] = new
            result["npcs"].append(new)
        else:
            group["interactions"].append(row)
        remaining -= cost
    for group in groups.values():
        group["interactions"].sort(key=lambda row: row["id"])
    for _, _, row in sorted(story, reverse=True):
        cost = _size(row) + 1
        if cost <= remaining and len(result["summary"]) < 24:
            result["summary"].append(row)
            remaining -= cost
    result["summary"].sort(key=lambda row: row["id"])
    return result
