"""Exercise host wake preferences in Chrome against a temporary local site."""
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server, register


def run(base, browser, version):
    page = browser.new_page(viewport={"width": 1500, "height": 950})
    page.set_default_timeout(5000)
    register(page, base, "主持验收" + version)
    rid = page.request.post(base + "api/rooms", data={"name": "主持验收"}).json()["id"]
    url = base + "api/rooms/" + rid
    result = page.request.post(url + "/action", data={
        "op": "seat.add", "id": str(uuid4()), "data": {"name": "向导", "role": "pl"},
    })
    assert result.ok, result.status
    seat = result.json()["seat"]
    page.goto(base + (version + "/" if version != "classic" else "") + "?ui=" + version + "#room/" + rid)
    if version == "v2":
        page.get_by_test_id("right-tab-studio").click()
    if version == "v3":
        page.get_by_role("navigation", name="桌上工具").get_by_role("button", name="团务").click()

    def edit():
        if version == "classic":
            page.locator("[data-members]").get_by_role("button", name="向导").click()
            return page.locator('[data-form="seat"] select[name=role]'), page.locator('[data-form="seat"] select[name=wake]')
        page.locator(".archive-item").filter(has_text="向导").get_by_role("button", name="设置", exact=True).click()
        return page.get_by_label("角色身份"), page.get_by_label("AI 唤醒模式")

    def save(expected, explicit=False):
        with page.expect_response(lambda r: r.url == url + "/action" and r.request.method == "POST") as pending:
            page.get_by_role("button", name="保存席位" if version == "classic" else "保存", exact=True).last.click()
        response = pending.value
        assert response.ok, response.status
        assert ("wake" in response.request.post_data_json["data"]) == explicit
        state = next(s for s in page.request.get(url).json()["seats"] if s["id"] == seat)
        assert state["wake"] == expected
        expect(wake).not_to_be_visible()

    role, wake = edit()
    expect(wake.locator("option[value=host]")).to_have_count(0)
    role.select_option("kp")
    expect(wake).to_have_value("host")
    save("host")
    role, wake = edit()
    expect(wake).to_have_value("host")
    wake.select_option("mention")
    save("mention", True)
    role, wake = edit()
    expect(wake).to_have_value("mention")
    wake.select_option("host")
    save("host", True)
    role, wake = edit()
    role.select_option("pl")
    expect(wake).to_have_value("mention")
    save("mention")
    role, wake = edit()
    role.select_option("kp")
    expect(wake).to_have_value("host")
    wake.select_option("mention")
    save("mention", True)
    page.close()
    print(version, "passed")


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        for version in ("classic", "v2", "v3"):
            run(base, browser, version)
        browser.close()
