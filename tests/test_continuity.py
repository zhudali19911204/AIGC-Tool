import base64
import json
import tempfile
import unittest
from io import BytesIO, StringIO
from unittest.mock import Mock, patch

from PIL import Image

from app import create_app
from studio import continuity, export, wan_tool
from studio.chat import Conversation
from studio.store import Problem, quick_shot_id, uid
from studio.vision import prompt_attachments


@unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
class ContinuityTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.store, self.agent = create_app(area.name).extensions["studio"]
        self.pid = self.store.list_projects()[0]["id"]
        self.p = self.store.read(self.pid)
        self.a, self.b, self.c, self.d = self.p["shots"]
        self.a.update(prompt="后来改写的动作", duration=3)
        self.b.update(prompt="前镜文字分镜", reference=None)
        self.c.update(prompt="接过杯子", reference=None)
        self.take = {"id":uid(), "source":"万相", "file":"media/"+uid()+".mp4"}
        older = {"id":uid(), "source":"本地导入", "file":"media/"+uid()+".mp4", "importPrompt":"旧版红色背景"}
        self.a.update(takes=[older, self.take], selected=self.take["id"])
        clip = self.store.asset(self.take["file"])
        args = [export.ffmpeg(), "-nostdin", "-loglevel", "error"]
        for color in ("red", "lime", "blue", "white"):
            args += ["-f", "lavfi", "-i", f"color=c={color}:s=96x64:r=10:d=1"]
        export.command([*args, "-filter_complex", "concat=n=4:v=1:a=0", "-c:v", "libx264", str(clip)])
        self.store.asset(older["file"]).write_bytes(clip.read_bytes())
        old_run = self.store.root / "runs" / self.take["id"]
        old_run.mkdir()
        wan_tool.atomic_json(old_run / "input.json", {"prompt":"原版向右伸手，蓝衣"})
        with self.store.db(write=True) as db:
            self.store.put(db, self.p)

    def job(self, kind="prompt", shot=None):
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch") as launch:
            jid = self.agent.create(self.pid, kind, (shot or self.c)["id"])
            launch.assert_called_once()
        return jid, self.store.root / "runs" / jid

    def test_selected_version_text_and_actual_first_middle_cut_end_sent_and_frozen(self):
        _, folder = self.job()
        blocks = prompt_attachments(folder, True)
        context = json.loads(blocks[0]["resource"]["text"])
        self.assertEqual(len(blocks), 2)
        a, b = context["previousShots"]
        self.assertEqual((a["version"], a["takeId"], a["prompt"], a["currentPrompt"]),
                         (2, self.take["id"], "原版向右伸手，蓝衣", "后来改写的动作"))
        self.assertEqual((a["sheet"], a["row"], b["prompt"]), (1, 1, "前镜文字分镜"))
        self.assertNotIn("sheet", b)
        self.assertNotIn(self.d["id"], blocks[0]["resource"]["text"])
        with Image.open(BytesIO(base64.b64decode(blocks[1]["data"]))) as sheet:
            colors = [sheet.getpixel((x*continuity.CELL[0]+192, 160)) for x in range(3)]
        for index, rgb in enumerate(colors):
            self.assertGreater(rgb[index], 220, colors)
            self.assertLess(max(v for i,v in enumerate(rgb) if i!=index), 30, colors)
        self.store.update(self.pid, lambda p:p["shots"][0].update(selected=self.a["takes"][0]["id"]))
        self.assertEqual(prompt_attachments(folder, True), blocks)
        _, later = self.job()
        current = json.loads(prompt_attachments(later, True)[0]["resource"]["text"])["previousShots"][0]
        self.assertEqual((current["version"], current["prompt"]), (1,"旧版红色背景"))
        with self.assertRaisesRegex(Problem, "图片输入"):
            prompt_attachments(folder, False)
        self.store.asset(self.a["takes"][0]["file"]).write_bytes(b"bad video")
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch") as launch:
            with self.assertRaisesRegex(Problem, "前镜 01"):
                self.agent.create(self.pid, "prompt", self.c["id"])
            launch.assert_not_called()
        _, first = self.job(shot=self.a)
        self.assertEqual(json.loads((first/"input.json").read_text("utf8"))["previousShots"], [])

    def test_wan_requires_matching_refinement_and_reuses_submission_and_adopted_text(self):
        _, folder = self.job("video")
        req = json.loads((folder/"input.json").read_text("utf8"))
        self.assertTrue(req["requireContinuityPrompt"])
        with patch.object(wan_tool, "remote", return_value={"output":{"task_id":"local-fixture"}}) as remote:
            with self.assertRaisesRegex(ValueError, "前镜"):
                wan_tool.submit_once(folder, "local-test", req)
            wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":"old","prompt":"错误版本"})
            with self.assertRaisesRegex(ValueError, "不匹配"):
                wan_tool.submit_once(folder, "local-test", req)
            remote.assert_not_called()
            wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":req["contextId"],"prompt":"承接向右伸手，接过杯子。"})
            self.assertEqual(wan_tool.submit_once(folder, "local-test", req), "local-fixture")
            text = remote.call_args.args[2]["input"]["prompt"]
            self.assertIn("承接向右伸手", text)
            self.assertEqual(json.loads((folder/"submitted-prompt.json").read_text("utf8"))["prompt"], text)
            (folder/"continuity-prompt.json").unlink()
            self.assertEqual(wan_tool.submit_once(folder, "local-test", req), "local-fixture")
            remote.assert_called_once()
        jid, folder = self.job()
        context_id = json.loads((folder/"input.json").read_text("utf8"))["contextId"]
        wan_tool.atomic_json(folder/"result.json", {"contextId":context_id,"prompt":"承接上一镜的动作。"})
        self.agent.sync(self.store.job(jid))
        p = self.agent.adopt(jid)
        self.assertFalse(self.agent.prepare(p, "video", self.c["id"])[0]["requireContinuityPrompt"])
        p["shots"][0]["selected"] = self.a["takes"][0]["id"]
        self.assertTrue(self.agent.prepare(p, "video", self.c["id"])[0]["requireContinuityPrompt"])
        jid, folder = self.job()
        wan_tool.atomic_json(folder/"result.json", {"contextId":context_id,"prompt":"旧顺序"})
        self.agent.sync(self.store.job(jid))
        self.store.update(self.pid, lambda p:p["shots"].reverse())
        with self.assertRaisesRegex(Problem, "前镜的顺序"):
            self.agent.adopt(jid)

    def test_full_reference_capacity_sends_history_before_final_prompt(self):
        _, folder = self.job()
        data = json.loads((folder/"input.json").read_text("utf8"))
        img = (folder/"history-1.jpg").read_bytes()
        data.update(refs=[f"ref-{n}.jpg" for n in range(1,11)], referenceLabels=["人物"]*10, has_reference=True)
        for name in data["refs"]:
            (folder/name).write_bytes(img)
        wan_tool.atomic_json(folder/"input.json", data)
        proc = Mock(stdin=StringIO())
        session = Conversation(folder, proc, "", None, False, shot_prompt=True)
        session.phase, session.can_send_images, session.session = "idle", True, "local-session"
        session.send("/studio-task")
        def packet():
            return json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"]
        self.assertEqual(sum(p["type"]=="image" for p in packet()), 1)
        self.assertIn("历史画面表", packet()[0]["text"])
        session._response("session/prompt", {"result":{"stopReason":"end_turn"}})
        self.assertEqual(sum(p["type"]=="image" for p in packet()), 10)
        self.assertEqual(packet()[0]["text"], "/studio-task")
        self.assertFalse(session.visual_queue)
        session._response("session/prompt", {"result":{"stopReason":"end_turn"}})
        session.send("/studio-task")
        session._response("session/prompt", {"result":{"stopReason":"cancelled"}})
        self.assertFalse(session.visual_queue)
        self.assertFalse(session.sent_visual_context)
        session.idle_timer.cancel()

    def test_legacy_quick_take_uses_locked_prompt_and_selected_version_fallback(self):
        jid = uid()
        folder = self.store.root / "runs" / jid
        folder.mkdir()
        wan_tool.atomic_json(folder / "locked-board.json", {"shots":[{"prompt":"拍摄时的原始提示词"}]})
        self.p["quickJob"] = jid
        self.a["takes"] = [{"id":quick_shot_id(jid, 0),"file":self.take["file"],"source":"万相 · 快速出片"}]
        self.a["selected"] = None
        row = continuity.previous_shots(self.store, self.p, self.b["id"])[0]
        self.assertEqual((row["prompt"],row["currentPrompt"],row["version"]), ("拍摄时的原始提示词","后来改写的动作",1))
