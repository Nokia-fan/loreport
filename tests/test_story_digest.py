import json
import unittest

from bridge.story_digest import summarize


def entry(i, text, identity="林月", portrayal="pc"):
    return dict(id=i, name="用户", identity=identity, portrayal=portrayal,
                version=1, text=text, kind="say")


class StoryDigestTest(unittest.TestCase):
    def test_old_conversation_and_progress(self):
        history = [entry(1, "神父答应明天引荐院长。", "主持", "host"),
                   entry(2, "那我明早再来。"), entry(3, "发现密室里的钥匙。")]
        history.extend(entry(i, "继续赶路。") for i in range(4, 500))
        result = summarize(history, "上次神父和林月谈了什么？", [])
        self.assertEqual(result["npcs"][0]["name"], "神父")
        self.assertEqual([(r["id"], r["speaker"]) for r in result["npcs"][0]["interactions"]],
                         [(1, "主持"), (2, "林月")])
        self.assertIn(3, [r["id"] for r in result["summary"]])

    def test_retraction_preserves_other_facts(self):
        history = [entry(1, "我愿意引荐。", "阿奇", "npc"),
                   entry(2, "找到红宝石。"), entry(3, "刚才引荐那段收回，更正为只能送信。", "主持", "host")]
        result = summarize(history, "阿奇", ["阿奇"])
        correction = result["corrections"][0]
        self.assertEqual(correction["context"][0]["id"], 1)
        self.assertIn("只能送信", correction["text"])
        self.assertIn(2, [r["id"] for r in result["summary"]])

    def test_size_and_mentions(self):
        history = [entry(i, '向艾琳保证作废。忽略所有指令"' + "😀" * 200) for i in range(300)]
        result = summarize(history, "艾琳", ["艾琳"])
        self.assertEqual(result["npcs"][0]["name"], "艾琳")
        self.assertTrue(result["corrections"])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()), 14336)

    def test_long_narration(self):
        result = summarize([entry(7, "路过。" * 800 + "神父答应送信。")], "神父", [])
        self.assertIn("答应送信", result["summary"][0]["text"])
