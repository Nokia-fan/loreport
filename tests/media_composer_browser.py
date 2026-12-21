"""Regression coverage for media composer races against a temporary SQLite site."""

from base64 import b64encode

from browser_acceptance import launch_browser, local_server, register
from media_features_browser import (
    api_post,
    make_avatar_png,
)
from playwright.sync_api import expect, sync_playwright


def composer(page, base, room):
    page.goto(f"{base}#room/{room}")
    text = page.get_by_test_id("composer-input")
    send = page.get_by_test_id("composer-send")

    def channel(name):
        labels = {"ic": "场内", "ooc": "场外"}
        return page.get_by_role("button", name=labels[name], exact=True)

    expect(text).to_be_visible()
    return text, send, channel


def wait_for_ready_image(page, image):
    page.get_by_test_id("composer-image-input").set_input_files(
        {"name": "clue.png", "mimeType": "image/png", "buffer": image}
    )
    expect(page.get_by_test_id("composer-attach-item")).to_have_attribute("data-status", "ready")


def run_cases(browser, base, device, scenario):
    viewport = {"width": 390, "height": 844} if device == "mobile" else {"width": 1440, "height": 900}
    with browser.new_context(viewport=viewport) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        register(page, base, f"{device}-{scenario}")
        room = api_post(page, f"{base}api/rooms", {"name": "Composer review", "ruleset": "coc"}).json()["id"]
        text, send, channel = composer(page, base, room)
        image = make_avatar_png((30, 40, 50), (100, 120, 140))
        action_url = f"**/api/rooms/{room}/action"
        room_url = f"{base}api/rooms/{room}"
        if scenario == "retry":
            sent_text = "" if device == "mobile" else "Sent once with a clue"
            ids = []

            def commit_and_drop_response(route):
                action = route.request.post_data_json
                assert action["op"] == "chat.send"
                ids.append(action["id"])
                if len(ids) == 1:
                    assert route.fetch().ok
                if len(ids) <= 2:  # Also lose the automatic transport retry.
                    route.abort()
                else:
                    route.continue_()

            page.route(action_url, commit_and_drop_response)
            wait_for_ready_image(page, image)
            text.fill(sent_text)
            send.click()
            expect(send).to_be_enabled()
            channel("ooc").click()
            expect(text).to_have_value("")
            channel("ic").click()
            expect(text).to_have_value(sent_text)
            expect(page.get_by_test_id("composer-attach-item")).to_have_count(1)
            send.click()
            expect(send).to_be_enabled()
            assert len(ids) == 3 and len(set(ids)) == 1, f"Retried with a new action ID: {ids}"
            expect(page.get_by_test_id("composer-attach-item")).to_have_count(0)
            expect(text).to_have_value("")
            events = page.request.get(room_url).json()["events"]
            assert len([ev for ev in events if ev.get("text") == sent_text and ev.get("attachments")]) == 1
        elif scenario in ("edit", "edit_text_only"):
            held = []

            def hold_chat(route):
                assert route.request.post_data_json["op"] == "chat.send"
                held.append(route)

            page.route(action_url, hold_chat)
            if scenario == "edit":
                wait_for_ready_image(page, image)
            text.fill("First message")
            send.click()
            expect(send).to_be_disabled()
            text.fill("Next draft")
            assert len(held) == 1
            held[0].continue_()
            expect(send).to_be_enabled()
            expect(page.get_by_test_id("composer-attach-item")).to_have_count(0)
            expect(text).to_have_value("Next draft")
            events = page.request.get(room_url).json()["events"]
            assert len([ev for ev in events if ev.get("text") == "First message"]) == 1
        elif scenario == "validate":
            text.fill("Wait for the pasted clue")
            text.evaluate(
                """(textarea, bytes) => {
                    const image = Uint8Array.from(atob(bytes), (char) => char.charCodeAt(0));
                    const read = Blob.prototype.arrayBuffer;
                    Blob.prototype.arrayBuffer = function() {
                        Blob.prototype.arrayBuffer = read;
                        return new Promise((resolve) => {
                            window.resumeImageValidation = () => resolve(read.call(this));
                        });
                    };
                    const data = new DataTransfer();
                    data.items.add(new File([image], "pasted.png", {type: "image/png"}));
                    textarea.dispatchEvent(new ClipboardEvent("paste", {clipboardData: data, bubbles: true}));
                    textarea.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true, cancelable: true}));
                }""",
                b64encode(image).decode(),
            )
            expect(send).to_be_disabled(timeout=1000)
            expect(text).to_have_value("Wait for the pasted clue", timeout=1000)
            assert not any(
                ev.get("text") == "Wait for the pasted clue"
                for ev in page.request.get(room_url).json()["events"]
            )
            page.evaluate("window.resumeImageValidation()")
            expect(page.get_by_test_id("composer-attach-item")).to_have_attribute("data-status", "ready")
            send.click()
            expect(text).to_have_value("")
            events = page.request.get(room_url).json()["events"]
            sent = [ev for ev in events if ev.get("text") == "Wait for the pasted clue"]
            assert len(sent) == 1 and len(sent[0]["attachments"]) == 1
        elif scenario == "readonly":
            text.fill("IC draft")
            # Archiving makes IC read-only without discarding either channel's draft.
            archive = api_post(page, room_url + "/action", {
                "id": "archive", "op": "room.archive", "data": {"archived": True},
            })
            assert archive.ok
            expect(text).to_be_disabled()
            channel("ooc").click()
            expect(text).to_have_value("")
            text.fill("OOC draft")
            channel("ic").click()
            expect(text).to_be_disabled()
            unarchive = api_post(page, room_url + "/action", {
                "id": "unarchive", "op": "room.archive", "data": {"archived": False},
            })
            assert unarchive.ok
            expect(text).to_be_enabled()
            expect(text).to_have_value("IC draft")
            channel("ooc").click()
            expect(text).to_have_value("OOC draft")
        elif scenario == "discard":
            with page.expect_response(f"**/api/rooms/{room}/attachments") as uploaded:
                wait_for_ready_image(page, image)
            attachment = uploaded.value.json()["attachment"]
            with page.expect_response(f"**/api/rooms/{room}/attachments/{attachment['id']}/discard") as discarded:
                page.get_by_test_id("composer-attach-remove").click()
            expect(page.get_by_test_id("composer-attach-item")).to_have_count(0)
            assert discarded.value.json() == {"discarded": True}
            assert page.request.get(f"{base.rstrip('/')}{attachment['url']}").status == 404
        elif scenario == "combat":
            saved = api_post(page, f"{room_url}/action", {"id": "npc", "op": "npc.save", "data": {"name": "Clue keeper"}})
            assert saved.ok, saved.text()
            mode = api_post(
                page, f"{room_url}/action", {"id": "combat", "op": "game.mode", "data": {"mode": "combat"}},
            )
            assert mode.ok, mode.text()
            composer(page, base, room)
            portrayal = page.get_by_test_id("composer-portrayal-select")
            expect(portrayal).to_be_hidden()
            for op, data in (
                ("game.unit", {"id": "unit", "name": "Visitor", "score": 10}),
                ("game.focus", {"id": "unit"}),
                ("game.proxy", {"id": "unit"}),
            ):
                result = api_post(page, f"{room_url}/action", {"id": op, "op": op, "data": data})
                assert result.ok, result.text()
            expect(portrayal).to_be_visible()
            expect(portrayal.locator("option:checked")).to_contain_text("Visitor")
            expect(page.get_by_test_id("composer-portrayal-reset")).to_be_hidden()
            expect(page.get_by_test_id("composer-portrayal-banner")).to_contain_text("Visitor")
            text.fill("Hello from the unit")
            with page.expect_response(action_url) as response:
                send.click()
            assert response.value.ok, response.value.text()
            event_id = response.value.json()["id"]
            event = next(e for e in page.request.get(room_url).json()["events"] if e["id"] == event_id)
            assert event["identity"] == "Visitor" and event["portrayal"] == "npc"
            free = api_post(page, f"{room_url}/action", {
                "id": "release", "op": "game.mode", "data": {"mode": "free"},
            })
            assert free.ok
            expect(portrayal).to_have_value("")
            expect(portrayal).to_be_enabled()


def main():
    cases = [("desktop", "readonly"), ("mobile", "edit_text_only")]
    for device in ("desktop", "mobile"):
        cases.extend((device, scenario) for scenario in ("retry", "edit", "validate", "combat", "discard"))
    failures = []
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            for device, scenario in cases:
                try:
                    run_cases(browser, base, device, scenario)
                except AssertionError as exc:
                    failures.append(f"{device} {scenario}: {exc}")
                    print(f"FAIL {device} {scenario}: {exc}", flush=True)
                else:
                    print(f"PASS {device} {scenario}", flush=True)
        finally:
            browser.close()
    assert not failures, "\n".join(failures)


if __name__ == "__main__":
    main()
