"""Readable terminal views. JSON consumers receive the unmodified objects."""
import json
from datetime import datetime, timezone


def safe(value):
    text = str(value)
    return "".join(ch if ch in "\n\t" or ch.isprintable() else "�" for ch in text)


def event_line(event):
    when = datetime.fromtimestamp(event["at"] / 1000, timezone.utc).astimezone().isoformat(timespec="seconds")
    if event.get("hidden"):
        body = "〔已隐藏〕"
    else:
        text = event.get("text") or ""
        atts = event.get("attachments")
        if isinstance(atts, list) and atts:
            names = [
                str(a.get("name") or a.get("id") or "image")
                for a in atts
                if isinstance(a, dict)
            ]
            tag = f"[图片×{len(names)}: {', '.join(names)}]" if names else ""
            body = f"{text} {tag}".strip() if tag else text
        else:
            body = text
    return f'#{event["id"]}  {when}  [{event["channel"]}] {event["identity"]}　{body}'


def show(command, result):
    if command == "room watch":
        state = result.get("state", {})
        names = [s["name"] for s in state.get("seats", []) if s.get("status") == "thinking"]
        header = f'[{result["type"]}] 版本 {result["revision"]}'
        if state:
            header += f' · {state["name"]} · {"AI 已冻结" if state["settings"].get("frozen") else "AI 可响应"}'
            header += f' · {len(state.get("drafts", []))} 份待审草稿'
            if names:
                header += " · 思考中 " + "、".join(names)
        print(safe(header), flush=True)
        for event in result["events"]:
            print(safe(event_line(event)), flush=True)
        return
    if command == "chat history":
        for event in result:
            print(safe(event_line(event)))
        return
    if command in ("room list", "seat list", "draft list"):
        for row in result:
            fields = (row.get("id"), row.get("name"), row.get("role"), row.get("status"), row.get("channel"), row.get("text"))
            print(safe("  ".join(str(value) for value in fields if value is not None)))
        if not result:
            print("没有可见记录")
        return
    if command == "room show":
        settings = result["settings"]
        summary = result["summary"]
        ruleset = result.get("ruleset") or "custom"
        rule = settings.get("rule") or ruleset
        print(safe(f'{result["name"]}  {result["id"]}  ·  {rule} ({ruleset})'))
        if result.get("invite"):
            print(safe("邀请码  " + result["invite"]))
        active = next((s["name"] for s in result["scenes"]["items"] if s["id"] == summary["activeScene"]), "无")
        print(safe(f'AI 冻结 {settings.get("frozen")}  ·  待审草稿 {summary["pendingDrafts"]}'
                   f'  ·  场景 {active}  ·  战斗 {summary["combat"]["mode"]} / 第 {summary["combat"]["round"]} 轮'))
        for seat in result["seats"]:
            print(safe(f'  {seat["id"]}  {seat["name"]}  {seat["role"]}  {seat["status"]}'
                       + ("  草稿审批" if seat.get("draft") else "")))
        return
    if command == "ops":
        print("命令\n" + "\n".join("  " + item for item in result["commands"]))
        print("房间动作\n" + "\n".join("  " + item for item in result["ops"]))
        return
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), flush=True)
