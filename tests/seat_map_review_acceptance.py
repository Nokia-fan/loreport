"""Browser + server regressions for the P2 seat/map review items.

Covers four review items:
  1. ``seat.add`` retry after a lost response reuses the same client action id,
     so the server receipt dedupes it: one seat, one element, no double click.
  2. The add-AI-seat form asks for a public body identifier (<=120 chars,
     optional) instead of a persona blurb.
  3. In the square map viewport a non-square base image (2:1 landscape and a
     portrait) is letterboxed; clicks, tokens, marks and fog must line up with
     the real image boundary and the blank padding must never be writable.
  4. A user following the room-wide scene keeps following ``scenes.active``,
     may look at a local preview on purpose, and gets a "resume following"
     affordance that also covers the active scene disappearing.
"""

from __future__ import annotations

from io import BytesIO
import unittest

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from test_room import Player, uid

def png_bytes(width: int, height: int, color=(200, 60, 60)) -> bytes:
    """Real PNG bytes from Pillow; used as the served map bitmap."""
    image = Image.new("RGB", (width, height), color)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class ServerSeatMapContract(unittest.TestCase):
    """Server side facts the frontend has to honour."""

    def test_seat_add_receipt_replays_without_duplicating(self):
        with local_server() as base:
            player = Player(base.rstrip("/"))
            player.api(
                "/api/register",
                {"name": "p2-seat", "password": "local-test-pass"},
            )
            room = player.api(
                "/api/rooms", {"name": "P2 席位", "ruleset": "coc"}
            )["id"]
            key = uid()
            payload = {"name": "重试人", "role": "pl"}
            first = player.api(
                f"/api/rooms/{room}/action",
                {"id": key, "op": "seat.add", "data": payload},
            )
            # The retry reuses the id: the seat must not be created twice.
            replay = player.api(
                f"/api/rooms/{room}/action",
                {"id": key, "op": "seat.add", "data": payload},
            )
            seats = player.api(f"/api/rooms/{room}")
            ai = [s for s in seats["seats"] if s["name"] == "重试人"]
            self.assertEqual(first["seat"], replay.get("seat", first["seat"]))
            self.assertEqual(len(ai), 1, f"seat duplicated: {ai}")
            self.assertNotIn("credential", replay)


class SeatMapAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._playwright = sync_playwright().start()
        cls.browser = launch_browser(cls._playwright)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._playwright.stop()

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={"width": 1200, "height": 900})
        self.addCleanup(self.ctx.close)
        self.page = self.ctx.new_page()
        self.base = self.enterContext(local_server()).rstrip("/")

    def mount_fixture(self, viewport: int = 500):
        """Serve a blank page carrying the real table stylesheet."""
        self.page.route(
            "**/fixture",
            lambda route: route.fulfill(
                content_type="text/html",
                body=(
                    '<link rel="stylesheet" href="/v3/css/tokens.css">'
                    '<link rel="stylesheet" href="/v3/css/base.css">'
                    '<link rel="stylesheet" href="/v3/css/panels.css">'
                    f'<main style="width:{viewport}px"></main>'
                    '<div id="toast-layer" class="toast-layer" aria-live="polite"></div>'
                    '<div id="modal-layer" class="modal-layer" hidden></div>'
                ),
            ),
        )
        self.page.goto(self.base + "/fixture")

    # ---- 1. seat.add retry ----------------------------------------------
    def test_add_ai_retry_after_lost_response_creates_one_seat(self):
        self.mount_fixture(viewport=1000)
        self.page.evaluate(
            """async () => {
              const {createStudioPanel} = await import('/v3/js/studio-panel.js');
              const me = {id:'s-me', name:'KP', role:'kp', kind:'human'};
              window.sent = [];
              window.calls = 0;
              window.panel = createStudioPanel({
                roomId:'r1', user:{id:'u1'},
                act: (op, data, actionId) => {
                  sent.push({op, data, actionId});
                  calls += 1;
                  if (calls === 1) {           // first attempt: response lost
                    return Promise.reject(new Error('网络连接异常'));
                  }
                  return Promise.resolve({seat:'s-new', credential:'cred-1'});
                },
              });
              document.querySelector('main').append(panel.el);
              panel.update({me, owner:'u1', kind:'campaign', seats:[me], modules:[],
                            settings:{}, audio:{}, scenes:{active:null, items:[]}});
            }"""
        )
        self.page.get_by_role("button", name="+ 添加 AI").click()
        dialog = self.page.get_by_role("dialog")
        dialog.get_by_test_id("seat-add-name").fill("银钥匙")
        dialog.get_by_test_id("seat-add-submit").click()
        expect(self.page.locator(".toast.error")).to_be_visible(timeout=3000)
        # The same form stays open, with the same button still usable. Note the
        # node list is re-read: a successful submit swaps in the credential modal.
        self.page.get_by_test_id("seat-add-submit").click()
        expect(self.page.locator(".copy-box")).to_be_visible(timeout=3000)
        sent = self.page.evaluate("sent")
        # Exactly one intent was sent, and the retry reused its client action id.
        self.assertEqual([call["op"] for call in sent], ["seat.add", "seat.add"])
        self.assertEqual(len({call["actionId"] for call in sent}), 1, sent)
        self.assertTrue(sent[0]["actionId"], "retry must carry an explicit action id")
        self.assertEqual(sent[0]["data"], sent[1]["data"])

    def test_double_click_submits_once(self):
        self.mount_fixture(viewport=1000)
        self.page.evaluate(
            """async () => {
              const {createStudioPanel} = await import('/v3/js/studio-panel.js');
              const me = {id:'s-me', name:'KP', role:'kp', kind:'human'};
              window.sent = [];
              window.panel = createStudioPanel({roomId:'r1', user:{id:'u1'},
                act: (op, data, actionId) => {
                  sent.push({op, data, actionId});
                  return new Promise(resolve => {window.release = resolve});
                }});
              document.querySelector('main').append(panel.el);
              panel.update({me, owner:'u1', kind:'campaign', seats:[me], modules:[],
                            settings:{}, audio:{}, scenes:{active:null, items:[]}});
            }"""
        )
        self.page.get_by_role("button", name="+ 添加 AI").click()
        dialog = self.page.get_by_role("dialog")
        dialog.get_by_test_id("seat-add-name").fill("双跳")
        button = dialog.get_by_test_id("seat-add-submit")
        button.click()
        button.click(force=True)  # second click while the first is in flight
        self.assertEqual(self.page.evaluate("sent.length"), 1)
        self.page.evaluate("release({seat:'s-new'})")

    # ---- 2. persona form -------------------------------------------------
    def test_add_ai_form_asks_public_identity_not_persona(self):
        self.mount_fixture(viewport=1000)
        self.page.evaluate(
            """async () => {
              const {createStudioPanel} = await import('/v3/js/studio-panel.js');
              const me = {id:'s-me', name:'KP', role:'kp', kind:'human'};
              window.sent = [];
              window.panel = createStudioPanel({roomId:'r1', user:{id:'u1'},
                act: (op, data) => { sent.push({op, ...data});
                                     return Promise.resolve({seat:'s-new'}); }});
              document.querySelector('main').append(panel.el);
              panel.update({me, owner:'u1', kind:'campaign', seats:[me], modules:[],
                            settings:{}, audio:{}, scenes:{active:null, items:[]}});
            }"""
        )
        self.page.get_by_role("button", name="+ 添加 AI").click()
        dialog = self.page.get_by_role("dialog")
        # The old misleading persona form is gone: no textarea, no "人设简介"
        # field label. Copy that *warns against* writing a persona is fine.
        self.assertEqual(dialog.locator("textarea").count(), 0)
        labels = [
            (label.text_content() or "").strip()
            for label in dialog.locator(".field-label").all()
        ]
        self.assertNotIn("人设简介", labels)
        self.assertNotIn("角色设定", labels)
        self.assertTrue(
            any(label.startswith("公开本体标识") for label in labels), labels
        )
        field = dialog.get_by_test_id("seat-add-body-identity")
        expect(field).to_have_count(1)
        self.assertEqual(field.get_attribute("maxlength"), "120")
        # Blank is acceptable: submit with the identity empty.
        dialog.get_by_test_id("seat-add-name").fill("空白标识")
        dialog.get_by_test_id("seat-add-submit").click()
        expect(self.page.locator(".toast", has_text="空白标识")).to_be_visible(
            timeout=3000
        )
        self.assertNotIn("persona", self.page.evaluate("sent")[0])
        # A real identifier is trimmed, capped at 120 chars and sent as persona.
        self.page.get_by_role("button", name="+ 添加 AI").click()
        dialog = self.page.get_by_role("dialog")
        dialog.get_by_test_id("seat-add-name").fill("长标识")
        dialog.get_by_test_id("seat-add-body-identity").fill("标" * 140)
        dialog.get_by_test_id("seat-add-submit").click()
        expect(self.page.locator(".toast", has_text="长标识")).to_be_visible(
            timeout=3000
        )
        sent = self.page.evaluate("sent")
        self.assertEqual(sent[1]["persona"], "标" * 120)

    # ---- 3. non-square image alignment ----------------------------------
    def mount_map(self, width: int, height: int, tokens, marks=(), item_id="m"):
        """Mount the real panel, then feed it a real non-square Pillow PNG.

        The bitmap is installed as a *response* for the panel's own map-image
        URL, so the panel's <img> is the one that loads it — no element swapping
        and no reliance on the fixture server's placeholder.
        """
        image = png_bytes(width, height)
        self.page.route(
            "**/api/rooms/*/maps/*",
            lambda route: route.fulfill(
                status=200, content_type="image/png", body=image
            ),
        )
        self.page.evaluate(
            """async ({tokens, marks, itemId}) => {
              const {createScenesPanel} = await import('/v3/js/scenes-panel.js');
              const me = {id:'s-me', role:'kp', kind:'human'};
              const map = {id:itemId, name:'map', kind:'map', grid:'none',
                           has_image:true, tokens, marks};
              window.actions = [];
              window.panel = createScenesPanel({roomId:'r1',
                act: async (op, data) => { actions.push({op, ...data}); return {}; }});
              window.view = {me, owner:'u1', kind:'campaign', seats:[me],
                             scenes:{active:itemId, items:[map]}};
              document.querySelector('main').append(panel.el);
              panel.update(view);
            }""",
            {"tokens": tokens, "marks": list(marks), "itemId": item_id},
        )
        self.page.wait_for_function(
            "() => document.querySelector('.map-surface')?.dataset.ready === '1'",
            timeout=5000,
        )

    def test_landscape_image_bounds_and_letterbox_not_writable(self):
        self.mount_fixture()
        self.mount_map(
            800,
            400,
            [{"id": "a", "name": "A", "x": 0, "y": 0, "seat": "s-me"}],
        )
        box = self.page.evaluate(
            """() => {
              const vp = document.querySelector('.map-viewport').getBoundingClientRect();
              const s = document.querySelector('.map-surface').getBoundingClientRect();
              return {vp:{left:vp.left, top:vp.top, width:vp.width, height:vp.height},
                      surface:{left:s.left, top:s.top, width:s.width, height:s.height},
                      ready: document.querySelector('.map-surface').dataset.ready};
            }"""
        )
        # 2:1 bitmap: the surface matches the bitmap, centred in the square.
        self.assertEqual(box["ready"], "1")
        self.assertAlmostEqual(box["surface"]["width"] / box["surface"]["height"], 2.0, places=1)
        self.assertLess(box["surface"]["height"], box["vp"]["height"] - 5)
        # A click inside the top padding must not reach the map at all: the
        # padding is outside the writable surface.
        self.page.locator(".map-viewport").click(
            position={"x": int(box["vp"]["width"] / 2), "y": 6}
        )
        self.assertEqual(self.page.evaluate("actions"), [])
        # ...and the padding is not even part of the surface hit area.
        self.assertEqual(
            self.page.evaluate(
                """() => {
                  const vp = document.querySelector('.map-viewport').getBoundingClientRect();
                  const el = document.elementFromPoint(vp.left + vp.width/2, vp.top + 6);
                  return Boolean(el && el.closest('.map-surface'));
                }"""
            ),
            False,
        )

        self.page.locator("main").evaluate("main => { main.style.width = '320px'; }")
        fitted = self.page.locator(".map-surface").bounding_box()
        self.assertLess(fitted["width"], box["surface"]["width"])
        self.assertAlmostEqual(fitted["width"] / fitted["height"], 2, places=2)

    def test_portrait_fog_rect_matches_image_not_viewport(self):
        self.mount_fixture()
        self.mount_map(
            400,
            800,
            [],
        )
        self.page.get_by_role("button", name="揭示迷雾").click()
        box = self.page.evaluate(
            """() => {
              const vp = document.querySelector('.map-viewport').getBoundingClientRect();
              const s = document.querySelector('.map-surface').getBoundingClientRect();
              return {vp:{left:vp.left, top:vp.top, width:vp.width, height:vp.height},
                      surface:{left:s.left, top:s.top, width:s.width, height:s.height}};
            }"""
        )
        # The surface must be the portrait bitmap, not the square viewport.
        diag = self.page.evaluate(
            """() => {
              const s = document.querySelector('.map-surface');
              const img = document.querySelector('.map-image');
              return {style: s.getAttribute('style'), ready: s.dataset.ready,
                      natural: [img.naturalWidth, img.naturalHeight],
                      vp: document.querySelector('.map-viewport').getBoundingClientRect().width};
            }"""
        )
        self.assertAlmostEqual(
            box["surface"]["width"] / box["surface"]["height"], 0.5, places=1,
            msg=f"surface not portrait: {box} diag={diag}",
        )
        # Drag just inside the surface's top-left corner to just inside its
        # bottom-right corner. The surface box *is* the bitmap box, so the
        # resulting rect must cover the whole map, not the padded viewport.
        inset = 1.0
        self.page.mouse.move(
            box["surface"]["left"] + inset, box["surface"]["top"] + inset
        )
        self.page.mouse.down()
        self.page.mouse.move(
            box["surface"]["left"] + box["surface"]["width"] - inset,
            box["surface"]["top"] + box["surface"]["height"] - inset,
            steps=4,
        )
        self.page.mouse.up()
        actions = self.page.evaluate("actions")
        self.assertEqual(len(actions), 1, actions)
        fog = actions[0]
        self.assertEqual(fog["op"], "scene.fog")
        self.assertLessEqual(fog["x"], 5)
        self.assertLessEqual(fog["y"], 5)
        self.assertGreaterEqual(fog["w"], 985)
        self.assertGreaterEqual(fog["h"], 985)

    def test_token_and_mark_share_real_image_bounds(self):
        self.mount_fixture()
        self.mount_map(
            800,
            400,
            [{"id": "a", "name": "A", "x": 500, "y": 500, "seat": "s-me"}],
            marks=[{"id": "m1", "kind": "ping", "x": 0, "y": 0, "text": "p"}],
        )
        geometry = self.page.evaluate(
            """() => {
              const s = document.querySelector('.map-surface').getBoundingClientRect();
              const tok = document.querySelector('.map-token').getBoundingClientRect();
              const mark = document.querySelector('.map-mark').getBoundingClientRect();
              return {surface:{left:s.left, top:s.top, width:s.width, height:s.height},
                      token:{x:tok.left + tok.width/2, y:tok.top + tok.height/2},
                      mark:{x:mark.left + mark.width/2, y:mark.top + mark.height/2}};
            }"""
        )
        img = geometry["surface"]
        # Centre token must sit at the bitmap centre, not the viewport centre.
        self.assertAlmostEqual(
            geometry["token"]["x"], img["left"] + img["width"] / 2, delta=1.5
        )
        self.assertAlmostEqual(
            geometry["token"]["y"], img["top"] + img["height"] / 2, delta=1.5
        )
        # A coordinate (0,0) mark anchors to the bitmap corner.
        self.assertAlmostEqual(geometry["mark"]["x"], img["left"], delta=2.5)
        self.assertAlmostEqual(geometry["mark"]["y"], img["top"], delta=2.5)

    # ---- 4. follow room active scene ------------------------------------
    def test_follow_active_and_local_preview_with_resume(self):
        self.mount_fixture(viewport=1000)
        self.page.evaluate(
            """async () => {
              const {createScenesPanel} = await import('/v3/js/scenes-panel.js');
              const me = {id:'s-me', role:'kp', kind:'human'};
              const mk = (id, name) => ({id, name, kind:'map', grid:'none',
                                         tokens:[], marks:[]});
              window.items = [mk('one','一号'), mk('two','二号')];
              window.base = {me, owner:'u1', kind:'campaign', seats:[me]};
              window.rev = 1;
              window.push = (active, revision = ++window.rev) => panel.update(
                {...base, revision, scenes:{active, items:items}});
              window.panel = createScenesPanel({
                roomId:'r1',
                act: async (op, data) => {
                  if (op === 'scene.activate') push(data.scene);
                  return {};
                },
              });
              document.querySelector('main').append(panel.el);
              push('one', 1);
            }"""
        )
        select = self.page.get_by_test_id("scene-select")
        expect(select).to_have_value("one")
        # Room activates another scene -> a following user follows it.
        self.page.evaluate("() => push('two', 2)")
        expect(select).to_have_value("two")
        # Deliberate local preview must stick through further room updates.
        select.select_option("one")
        self.page.evaluate("() => push('two', 3)")
        expect(select).to_have_value("one")
        expect(self.page.get_by_test_id("scene-local-preview")).to_be_visible()
        # ... and offer a way back to following.
        self.page.get_by_test_id("scene-follow-active").click()
        expect(select).to_have_value("two")
        # Previewing another scene and clicking "设为当前" must clear the
        # local-preview warning and resume-follow button cleanly.
        select.select_option("one")
        expect(self.page.get_by_test_id("scene-local-preview")).to_be_visible()
        expect(self.page.get_by_test_id("scene-follow-active")).to_be_visible()
        self.page.get_by_role("button", name="设为当前", exact=True).click()
        expect(select).to_have_value("one")
        expect(self.page.get_by_test_id("scene-local-preview")).to_have_count(0)
        expect(self.page.get_by_test_id("scene-follow-active")).to_have_count(0)
        expect(self.page.get_by_test_id("scene-follow-state")).to_contain_text("正在跟随全房当前场景")
        # Subsequent room activation continues to follow after activating.
        self.page.evaluate("() => push('two', 5)")
        expect(select).to_have_value("two")
        # Active scene disappearing must not strand the user.
        self.page.evaluate("() => panel.update({...base, revision: 6, scenes:{active:null, items:[items[0]]}})")
        expect(select).to_have_value("one")
        expect(self.page.get_by_test_id("scene-follow-active")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
