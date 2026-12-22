"""Fixed-frame checks for the real V3 roll prompt. Only synthetic, seat-specific views."""

import argparse
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server


PREPARE = """
async () => {
  const { createRollPrompt } = await import("/v3/js/encounter-rolls.js");
  const { diceDisplay } = await import("/v3/js/dice-display.js");
  window.inspectDice = diceDisplay;
  window.calls = [];
  window.promptUI = createRollPrompt(async (op, body, key) => {
    window.calls.push({op, body, key});
    if (window.fail) throw Error('未能提交，请重试');
    return {status:"waiting"};
  });
  window.present = (req, rows = [], flags = {}) => promptUI.update({
    id: 'demo', me:{id:'human'}, game:{ rolls:rows, encounters:{autoRoll:false,
    rollRequests: req ? [req] : []} }, ...flags,
  });
  window.press = () => document.querySelector('[data-testid="encounter-roll"]').click();
}
"""


def sample(name, expression, detail, total, *, kind="damage", verdict=None, **props):
    req = dict(
        name=name,
        expression=expression,
        kind=kind,
        id="req-" + kind,
        rollId="roll-" + kind,
        **props,
    )
    record = dict(
        id=req["rollId"],
        seat="human",
        autoSettled=True,
        expression=expression,
        detail=detail,
        total=total,
        result=verdict,
    )
    return req, record


def verify_faces(page):
    # For every real die, rest flat on the felt with the readout facing up.
    # The d4 has a labelled apex. The other dice are read from the top face.
    checks = page.evaluate("""async () => {
      const {solid, restingPose, rotate} = await import('/v3/js/dice-geometry.js');
      const failures = [];
      let poses = 0;
      for (const n of [4,6,8,10,12,20]) {
        const model = solid(n);
        for (let value=1; value<=n; value++) {
          const face = model.faces.find(f => f.number === value);
          const up = n === 4 ? model.points[value-1] : face.normal;
          const q = restingPose(model, value, .17);
          const heights = model.points.map(p=>rotate(q,p)[2]);
          const flat = heights.filter(z=>z-Math.min(...heights)<1e-6).length;
          if (rotate(q, up)[2] < .999999 || flat < 3) failures.push([n,value,flat]);
          poses++;
        }
      }
      return {poses, failures};
    }""")
    assert checks == {"poses": 60, "failures": []}, checks
    print("PASS all 60 standard die outcomes land on a supporting face")


def exercise(browser, base, out):
    errors = []
    page = browser.new_page(
        viewport={"width": 880, "height": 640}, device_scale_factor=1.5
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    now = datetime.now(timezone.utc)
    page.clock.install(time=now)
    page.goto(base)
    page.clock.pause_at(now + timedelta(seconds=10))
    page.evaluate(PREPARE)
    verify_faces(page)
    prompt = page.get_by_test_id("encounter-roll-prompt")
    total = page.get_by_test_id("encounter-roll-total")
    draw = page.get_by_test_id("dice-tray").locator("canvas")

    def shot(name):
        if out:
            clip = prompt.bounding_box()
            assert clip
            page.screenshot(path=out / (name + ".png"), clip=clip)

    def show(req, rows=None):
        page.evaluate("([req, rows])=>present(req, rows)", [req, rows or []])

    def dismiss():
        page.evaluate(
            "document.querySelector('[data-testid=encounter-roll-done]').click()"
        )

    def pixels():
        return draw.evaluate("""c=>{const ctx=c.getContext('2d'),d=ctx.getImageData(0,0,c.width,c.height).data;
            let h=0;for(let i=0;i<d.length;i+=64)h=(h*31+d[i]+d[i+3])|0;return h}""")

    def inside():
        assert prompt.evaluate("""e=>{const r=e.getBoundingClientRect();
            return r.left>=0 && r.top>=0 && r.right<=innerWidth+1 && r.bottom<=innerHeight+1 &&
            e.scrollWidth<=e.clientWidth+1}""")

    initiative, init_record = sample(
        "河谷法师 · 先攻",
        "优势 2d20+1d8",
        [
            dict(values=[5, 17], chosen=17, modifier=12, dice="2d20"),
            dict(dice="1d8", values=[6], sign=1),
        ],
        35,
        kind="initiative",
        advantage="advantage",
        extra="+1d8",
        modifier=12,
    )
    damage, hit = sample(
        "焰团",
        "8d6",
        [dict(values=[6, 3, 4, 2, 1, 3, 6, 2], dice="8d6", sign=1)],
        27,
        roller="河谷法师",
    )
    show(initiative)
    page.clock.run_for(32)
    shot("ready")
    phases = [pixels()]
    page.evaluate("press();press()")
    page.clock.run_for(144)
    phases.append(pixels())
    shot("lift")
    show(initiative, [dict(init_record, id="unrelated", total=999)])
    page.clock.run_for(400)
    expect(total).to_have_count(0)
    assert len(page.evaluate("window.calls")) == 1
    # A newer request can be in the same projection as the prior roll. Only this
    # roll ID may land, regardless of other players and the order of receipt rows.
    rows = [init_record, dict(init_record, id="other", seat="somebody", total=999)]
    show(damage, rows)
    for delta, label in (
        (160, "roll"),
        (170, "bounce"),
        (310, "tumble"),
        (480, "landed"),
    ):
        page.clock.run_for(delta)
        phases.append(pixels())
        show(damage, rows)
        shot(label)
    assert len(set(phases)) == len(phases)
    expect(total).to_have_text("35")
    expect(prompt).to_contain_text("取 17")
    expect(prompt).not_to_contain_text("999")
    page.clock.run_for(320)
    assert pixels() == phases[-1]
    dismiss()
    expect(prompt).to_contain_text("焰团")
    page.evaluate("press()")
    show(None, [init_record, hit])
    page.clock.run_for(1400)
    expect(total).to_have_text("27")
    inside()
    shot("fire")
    page.clock.run_for(1600)
    expect(prompt).to_have_count(0)
    print(
        "PASS moving frames, one click, concurrent request, exact result and automatic dismissal"
    )

    two, pair = sample("双骰", "2d6", [dict(dice="2d6", values=[4, 2], sign=1)], 6)
    show(two)
    page.evaluate("press()")
    show(None, [pair])
    for _ in range(24):
        page.clock.run_for(16)
        # Shadows may reach the brass rim, opaque die faces must stay on the felt.
        assert draw.evaluate("""c=>{
          const ctx=c.getContext("2d");
          const edge=ctx.getImageData(0,0,c.width,4).data;
          for(let i=3;i<edge.length;i+=4) if(edge[i]>245)return false;
          return true;
        }""")
    page.clock.run_for(1000)
    expect(total).to_have_text("6")
    dismiss()
    print("PASS two airborne dice stay inside the tray")

    page.emulate_media(reduced_motion="reduce")
    dis, penalty = sample(
        "闪避",
        "劣势 2d20-1d4",
        [
            dict(dice="2d20", values=[12, 7], chosen=7, modifier=-2),
            dict(dice="1d4", values=[3], sign=-1),
        ],
        2,
        kind="save",
        advantage="disadvantage",
        extra="-1d4",
        modifier=-2,
    )
    show(dis)
    expect(prompt).to_contain_text("1d20劣势-1d4-2")
    page.evaluate("press()")
    show(None, [penalty])
    expect(total).to_have_text("2")
    expect(prompt).to_contain_text("取 7 -3 -2")
    dice = page.evaluate("([req,rec])=>inspectDice(req,rec).dice", [dis, penalty])
    assert [d["face"] for d in dice] == [12, 7, 3]
    assert dice[0]["discard"] and dice[1]["keep"] and dice[2]["color"] == "garnet"
    shot("penalty")
    dismiss()
    for size in (2, 3, 4, 5, 6, 8, 10, 12, 20, 37, 100):
        req, record = sample(
            "试投",
            "1d" + str(size),
            [dict(dice="1d" + str(size), values=[size - 1], sign=1)],
            size - 1,
        )
        show(req)
        page.evaluate("press()")
        show(None, [record])
        expect(total).to_have_text(str(size - 1))
        expect(draw).to_be_visible()
        shot("d" + str(size))
        inside()
        dismiss()
    for bonus, values, verdict in ((-1, [0, 5], 100), (1, [0, 5], 50), (0, [0], 100)):
        req, record = sample(
            "短枪",
            "CoC 百分骰",
            [
                dict(
                    ones=0,
                    tens=values,
                    candidates=[10 * n or 100 for n in values],
                    bonus=bonus,
                )
            ],
            verdict,
            kind="check",
            attribute="射击",
            roller="调查员",
            bonus=bonus,
            verdict="失败" if verdict == 100 else "成功",
        )
        show(req)
        page.evaluate("press()")
        show(None, [record])
        expect(total).to_have_text(str(verdict))
        expect(prompt).to_contain_text("个位 0")
        dice = page.evaluate("([req, rec])=>inspectDice(req,rec).dice", [req, record])
        assert [d["face"] for d in dice] == [v or 10 for v in values] + [10]
        assert [d["face"] for d in dice if d.get("keep")] == (
            [(verdict // 10) % 10 or 10] if bonus else []
        )
        shot("coc" + str(bonus))
        dismiss()
    print("PASS reduced motion, polyhedra, homebrew die, percentile and CoC 00")
    for w, h in ((320, 568), (390, 844), (760, 360), (844, 390)):
        page.set_viewport_size(dict(width=w, height=h))
        show(initiative)
        inside()
        page.evaluate("press()")
        show(None, [init_record])
        inside()
        shot("screen" + str(w))
        dismiss()
    big, roll = sample(
        "群星", "100d6", [dict(values=[4] * 100, dice="100d6", sign=1)], 400
    )
    show(big)
    page.evaluate("press()")
    show(None, [roll])
    expect(total).to_have_text("400")
    assert total.evaluate("e=>e.offsetHeight<e.offsetWidth")
    expect(prompt).to_contain_text("另有 88 颗")
    shot("many")
    inside()
    dismiss()
    flat, roll = sample("固定恢复", "8", [dict(modifier=8)], 8, kind="heal")
    show(flat)
    page.evaluate("press()")
    show(None, [roll])
    expect(total).to_have_text("8")
    expect(draw).to_be_hidden()
    dismiss()
    print("PASS 320/390 portrait, 760/844 landscape, 100 dice and fixed effect")

    page.emulate_media(reduced_motion="no-preference")
    page.evaluate(
        "() => { window.getContext=HTMLCanvasElement.prototype.getContext; HTMLCanvasElement.prototype.getContext=()=>null; }"
    )
    show(initiative)
    expect(draw).to_be_hidden()
    page.evaluate(
        "() => { press(); HTMLCanvasElement.prototype.getContext=window.getContext; }"
    )
    show(None, [init_record])
    expect(total).to_have_text("35")
    dismiss()
    show(damage)
    page.evaluate("press()")
    page.clock.run_for(2400)
    expect(total).to_have_count(0)
    show(None, [hit])
    draw.evaluate("c=>c.dispatchEvent(new Event('contextlost'))")
    expect(draw).to_be_hidden()
    expect(total).to_have_text("27")
    dismiss()
    print("PASS missing canvas, delayed response and context loss during landing")

    show(damage)
    page.evaluate("window.fail=true;press()")
    expect(prompt).to_have_attribute("data-phase", "ready")
    page.evaluate("window.fail=false;press()")
    assert page.evaluate("calls.at(-1).key === calls.at(-2).key")
    page.evaluate("present(null,[],{siteArchived:true})")
    page.clock.run_for(2400)
    expect(prompt).to_have_count(0)
    show(damage)
    page.evaluate("press()")
    show(None, [dict(hit, seat="someone-else")])
    expect(prompt).to_have_count(0)
    show(damage)
    page.evaluate("press()")
    show(None, [hit])
    page.evaluate("promptUI.destroy()")
    page.clock.run_for(2600)
    expect(prompt).to_have_count(0)
    assert not errors, errors
    page.close()
    print("PASS retry, cancellation, unrelated record and room teardown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
    with local_server() as base, sync_playwright() as pw:
        chrome = (
            pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
            if os.environ.get("CHROMIUM")
            else launch_browser(pw)
        )
        try:
            exercise(chrome, base, args.out)
        finally:
            chrome.close()
