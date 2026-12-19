"""Browser regressions for permission changes, input races and room actions."""

from contextlib import ExitStack
from io import BytesIO
import unittest

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server


class ReviewAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.base = stack.enter_context(local_server())
        cls.browser = launch_browser(stack.enter_context(sync_playwright()))
        stack.callback(cls.browser.close)

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={"width": 1200, "height": 900})
        self.addCleanup(self.ctx.close)
        self.page = self.ctx.new_page()
        self.page.route("**/fixture", lambda route: route.fulfill(
            content_type="text/html",
            body='<link rel="stylesheet" href="/v3/css/panels.css"><main style="width:500px"></main>',
        ))
        self.page.goto(self.base + "fixture")

    def mount_timeline(self):
        self.page.evaluate("""async () => {
          const {createStageTimeline} = await import('/v3/js/timeline.js');
          const me = {id:'host', name:'Host', kind:'human', role:'kp'};
          const peer = {id:'peer', name:'Peer', kind:'human', role:'pl'};
          window.view = {me, seats:[me,peer], kind:'campaign', settings:{listen:'intervene'},
                         threads:[{id:'one',members:['peer']}], events:[], drafts:[]};
          window.actions = [];
          window.stage = createStageTimeline({act: (op,data) => {
            actions.push(data);
            return new Promise(resolve => {window.finish = resolve});
          }});
          document.querySelector('main').append(stage.el);
          stage.update(view);
        }""")

    def test_private_draft_on_revoke(self):
        self.mount_timeline()
        composer = self.page.get_by_test_id("composer-input")
        composer.fill("public draft")
        self.page.evaluate("stage.setChannel('dm/one')")
        composer.fill("private draft")
        self.page.evaluate("stage.addMention('peer'); stage.update({...view, threads:[]})")
        self.assertEqual(self.page.evaluate("stage.getChannel()"), "ic")
        expect(composer).to_have_value("public draft")
        self.page.get_by_test_id("composer-send").click()
        self.assertEqual(self.page.evaluate("actions"), [{"channel":"ic", "text":"public draft"}])

    def test_failed_logout_can_retry(self):
        registered = self.ctx.request.post(self.base + "api/register", data={
            "name": "logout-case", "password": "browser-fixture-password",
        })
        self.assertTrue(registered.ok)
        self.page.goto(self.base + "v3/")
        self.page.get_by_role("button", name="我的账号", exact=True).click()
        logout = self.page.get_by_role("button", name="退出登录", exact=True)
        self.page.route("**/api/logout", lambda r: r.fulfill(
            status=503, content_type="application/json", body='{"error":"temporary failure"}',
        ), times=1)
        logout.click()
        expect(self.page.locator(".toast.error")).to_be_visible(timeout=2000)
        expect(logout).to_be_enabled()
        logout.click()
        expect(self.page.get_by_role("button", name="登录 / 注册")).to_be_visible()
        self.page.reload()
        expect(self.page.get_by_role("button", name="登录 / 注册")).to_be_visible()
        self.assertIsNone(self.ctx.request.get(self.base + "api/me").json()["user"])

    def test_inactive_private_draft_is_forgotten_when_access_is_lost(self):
        self.mount_timeline()
        composer = self.page.get_by_test_id("composer-input")
        self.page.evaluate("stage.setChannel('dm/one')")
        composer.fill("private note")
        self.page.evaluate("""() => {
          stage.setChannel('ic');
          stage.update({...view, threads: []});
          stage.update(view);
          stage.setChannel('dm/one');
        }""")
        expect(composer).to_have_value("")

    def test_late_reply_preserves_other_channel_draft(self):
        self.mount_timeline()
        composer = self.page.get_by_test_id("composer-input")
        self.page.evaluate("stage.setChannel('ooc')")
        composer.fill("next OOC message")
        self.page.evaluate("stage.setChannel('ic')")
        composer.fill("first IC message")
        self.page.get_by_test_id("composer-send").click()
        self.page.evaluate("stage.setChannel('ooc'); finish({})")
        expect(composer).to_have_value("next OOC message")
        self.page.evaluate("stage.setChannel('ic')")
        expect(composer).to_have_value("")

    def mount_map(self):
        png = BytesIO()
        Image.new("RGB", (400, 400), "white").save(png, "PNG")
        self.page.route("**/api/rooms/fixture/maps/**", lambda r: r.fulfill(
            content_type="image/png", body=png.getvalue(),
        ))
        self.page.evaluate("""async () => {
          const {createScenesPanel} = await import('/v3/js/scenes-panel.js');
          const me = {id:'p', role:'kp', kind:'human'};
          const tokens = [{id:'a',name:'A',x:200,y:300,seat:'p'}, {id:'b',name:'B',x:700,y:600,seat:'p'}];
          const map = {id:'m',name:'map',kind:'map',grid:'none',tokens,marks:[]};
          window.actions = [];
          window.panel = createScenesPanel({roomId:'fixture',act:async(op,data)=>{actions.push({op,...data});return {}}});
          window.view = {me,kind:'campaign',seats:[me],scenes:{active:'m',items:[map]}};
          document.querySelector('main').append(panel.el);
          panel.update(view);
        }""")
        self.page.locator(".map-image").evaluate("img => img.decode()")

    def test_selecting_second_token_only_moves_on_ground_click(self):
        self.mount_map()
        tokens = self.page.locator(".map-token")
        tokens.nth(0).click()
        tokens.nth(1).click()
        self.assertEqual(self.page.evaluate("actions"), [])
        box = tokens.nth(1).bounding_box()
        self.page.mouse.move(box["x"] + 10, box["y"] + 10)
        self.page.mouse.down()
        self.page.mouse.move(box["x"] - 8, box["y"] - 8)
        self.page.mouse.up()
        self.assertEqual(self.page.evaluate("actions"), [])
        self.page.locator(".map-viewport").click(position={"x":150,"y":200})
        self.assertEqual(self.page.evaluate("actions.map(a => [a.op, a.id])"), [["scene.move", "b"]])


if __name__ == "__main__":
    unittest.main()
