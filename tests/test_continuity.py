import base64
import json
import tempfile
import unittest
from io import BytesIO, StringIO
from unittest.mock import Mock, patch

from PIL import Image

from app import create_app
from studio import continuity, export, wan_tool
from studio.assets import add_asset
from studio.chat import Conversation
from studio.store import Problem, quick_shot_id, uid
from studio.vision import prompt_attachments, visual_turns


@unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
class ContinuityTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.app = create_app(area.name)
        self.store, self.agent = self.app.extensions["studio"]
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

    def job(self, kind="prompt", shot=None, **options):
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch") as launch:
            jid = self.agent.create(self.pid, kind, (shot or self.c)["id"], **options)
            launch.assert_called_once()
        return jid, self.store.root / "runs" / jid

    def attach(self, shot, images):
        paths = []
        with self.store.db(write=True) as db:
            for name, category, color in images:
                aid = uid()
                file = f"media/{aid}.png"
                path = self.store.asset(file)
                Image.new("RGB", (320, 320), color).save(path)
                add_asset(db, aid, dict(name=name, category=category, prompt=name), file, "本地导入")
                shot["assetIds"].append(aid)
                paths.append(path)
            self.store.put(db, self.p)
        return paths

    def test_middle_shot_freezes_both_cut_frames_for_prompt_and_wan(self):
        following = {**self.take, "id":uid()}
        self.c.update(takes=[following], selected=following["id"], duration=2)
        self.b["reference"] = "demo/door.jpg"
        assets = self.attach(self.b, [("大力","character","red"), ("女主柳如烟","character","blue"), ("公司停车场","scene","green")])
        line = "大力从女主柳如烟手中接过杯子，然后转身。"
        originals = [self.store.asset(self.b["reference"]).read_bytes(), *[path.read_bytes() for path in assets]]
        with self.store.db(write=True) as db:
            p = self.store.put(db, self.p)
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]},
                  "next":{"shot":self.c["id"], "take":following["id"]}}
        frame_bytes = {}
        client = self.app.test_client()
        for side, color in (("previous", 2), ("next", 0)):
            path = f"/api/projects/{self.pid}/shots/{self.b['id']}/cut-frame/{side}"
            with client.get(path, query_string={**choice[side], "revision":p["revision"]}) as response:
                self.assertEqual(response.status_code, 200)
                frame_bytes[side] = response.data
            with Image.open(BytesIO(frame_bytes[side])) as image:
                self.assertEqual(image.size, export.dimensions(p["ratio"], p["quality"]))
                pixel = image.getpixel((image.width//2, image.height//2))
                self.assertGreater(pixel[color], 225)
                self.assertLess(sum(pixel)-pixel[color], 40)
        prompt_id, prompt_dir = self.job(shot=self.b)
        blocks = prompt_attachments(prompt_dir, True)
        context = json.loads(blocks[0]["resource"]["text"])
        self.assertEqual(context["frameNeighbors"]["next"]["version"], 1)
        self.assertEqual([base64.b64decode(b["data"]) for b in blocks[-2:]], list(frame_bytes.values()))
        self.assertEqual([base64.b64decode(b["data"]) for b in blocks[1:5]], originals)
        wan_tool.atomic_json(prompt_dir / "result.json", {"contextId":context["contextId"], "prompt":line})
        self.agent.sync(self.store.job(prompt_id))
        adopted = self.agent.adopt(prompt_id)
        self.assertFalse(self.agent.prepare(adopted, "video", self.b["id"])[0]["requireContinuityPrompt"])
        _, normal_folder = self.job("video", self.b)
        normal_spec = json.loads((normal_folder / "input.json").read_text("utf8"))
        normal_media = wan_tool.payload(normal_folder, normal_spec)["input"]["media"]
        self.assertEqual([item["type"] for item in normal_media], ["reference_image"] * 4)
        self.assertEqual([base64.b64decode(m["url"].split(",")[1]) for m in normal_media], originals)
        adopted["shots"][2]["selected"] = None
        self.assertTrue(self.agent.prepare(adopted, "video", self.b["id"])[0]["requireContinuityPrompt"])
        adopted["shots"][2]["selected"] = following["id"]
        adopted["shots"][1]["visual"] = "修改中间镜头的动作"
        self.assertTrue(self.agent.prepare(adopted, "video", self.b["id"])[0]["requireContinuityPrompt"])
        jid, folder = self.job("video", self.b, match_frames=choice)
        req = json.loads((folder/"input.json").read_text("utf8"))
        self.store.update(self.pid, lambda p:p["shots"][2].update(selected=None))
        wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":req["contextId"], "prompt":line})
        with patch.object(wan_tool, "remote", return_value={"output":{"task_id":"local-fixture"}}) as remote:
            for _ in range(2):
                self.assertEqual(wan_tool.submit_once(folder, "local-test", req), "local-fixture")
            remote.assert_called_once()
            sent = remote.call_args.args[2]["input"]
        self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"] * 6)
        self.assertEqual([base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]], originals + list(frame_bytes.values()))
        for n, label in enumerate(req["referenceLabels"], 1):
            self.assertIn(f"图{n}对应{label}", sent["prompt"])
        self.assertIn("图5为前镜尾帧", sent["prompt"])
        self.assertIn("图6为后镜首帧", sent["prompt"])
        (folder/"video.mp4").write_bytes(self.store.asset(self.take["file"]).read_bytes())
        wan_tool.atomic_json(folder/"result.json", {"task_id":"local-fixture"})
        self.agent.sync(self.store.job(jid))
        updated = self.store.read(self.pid)["shots"][1]
        self.assertNotEqual(updated["selected"], jid)
        self.assertEqual(updated["takes"][-1]["frameMatch"]["next"]["take"], following["id"])
        self.assertEqual(updated["takes"][-1]["referenceLabels"], req["referenceLabels"])

    def test_all_ten_assets_remain_visible_with_one_or_two_cut_frames(self):
        colors = [(15*i, 180-i*8, 30+i*10) for i in range(10)]
        originals = self.attach(self.b, [(f"场景{i}", "scene", color) for i, color in enumerate(colors, 1)])
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]}, "next":None}
        for cuts in (1, 2):
            if cuts == 2:
                self.store.update(self.pid, lambda p:p["shots"][2].update(takes=[self.take], selected=self.take["id"]))
                choice["next"] = {"shot":self.c["id"], "take":self.take["id"]}
            _, folder = self.job("video", self.b, match_frames=choice)
            data = json.loads((folder/"input.json").read_text("utf8"))
            sent = wan_tool.payload(folder, data)["input"]
            self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"] * 10)
            pictures = [base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]]
            singles = 9 - cuts
            self.assertEqual(pictures[:singles], [path.read_bytes() for path in originals[:singles]])
            with Image.open(BytesIO(pictures[singles])) as sheet:
                self.assertEqual(sheet.width, sheet.height * (10 - singles))
                for i, color in enumerate(colors[singles:]):
                    pixel = sheet.getpixel(((2*i+1)*sheet.height//2, sheet.height//2))
                    self.assertLess(max(abs(x-y) for x,y in zip(color,pixel)), 5)
            self.assertEqual(pictures[singles+1], (folder/"previous-frame.jpg").read_bytes())
            if cuts == 2:
                self.assertEqual(pictures[-1], (folder/"next-frame.jpg").read_bytes())
            self.assertIn("、".join(data["referenceLabels"][singles:]), sent["prompt"])
            (folder/data["refs"][-1]).unlink()
            wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":data["contextId"], "prompt":"车辆缓缓驶过。"})
            with patch.object(wan_tool, "remote") as remote, self.assertRaises(FileNotFoundError):
                wan_tool.submit_once(folder, "local-test", data)
            remote.assert_not_called()

    def test_no_assets_locks_both_frames_and_changed_selection_keeps_old_take(self):
        self.store.update(self.pid, lambda p:p["shots"][2].update(takes=[self.take], selected=self.take["id"]))
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]}, "next":{"shot":self.c["id"], "take":self.take["id"]}}
        jid, folder = self.job("video", self.b, match_frames=choice)
        spec = json.loads((folder/"input.json").read_text("utf8"))
        media = wan_tool.payload(folder, spec)["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["first_frame", "last_frame"])
        self.store.update(self.pid, lambda p:p["shots"][1].update(reference="demo/door.jpg"))
        (folder/"video.mp4").write_bytes(self.store.asset(self.take["file"]).read_bytes())
        wan_tool.atomic_json(folder/"result.json", {"task_id":"local-test"})
        self.agent.sync(self.store.job(jid))
        s = self.store.read(self.pid)["shots"][1]
        self.assertIsNone(s["selected"])
        self.assertEqual(s["takes"][-1]["id"], jid)
        self.assertIn("参考图已变更", self.store.job(jid)["message"])

    def test_one_cut_keeps_the_selected_assets_when_resuming_an_older_run(self):
        originals = self.attach(self.b, [("大力","character","red"), ("女主柳如烟","character","blue"), ("公司停车场","scene","green")])
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]}, "next":None}
        jid, folder = self.job("video", self.b, match_frames=choice)
        spec = json.loads((folder/"input.json").read_text("utf8"))
        missing = {**spec, "refs":spec["refs"][:-1], "referenceLabels":spec["referenceLabels"][:-1]}
        with self.assertRaisesRegex(ValueError, "选定的参考图不一致"):
            wan_tool.payload(folder, missing)
        del spec["referenceSelection"]
        spec["referenceText"] = "从给定首帧开始，承接人物动作与运动方向。"
        wan_tool.atomic_json(folder/"input.json", spec)
        (folder/"wan_tool.py").write_text("# fixture for the previous worker", encoding="utf8")
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "cli", return_value=["local-fixture"]), \
             patch.object(self.agent, "key", return_value="local-test"), patch("studio.agent.process_alive", return_value=False), \
             patch("studio.agent.subprocess.Popen") as popen, patch("studio.agent.Conversation"):
            popen.return_value.pid = 1_000_000_000
            self.agent.launch(jid)
        self.assertEqual((folder/"wan_tool.py").read_bytes(), (self.store.resources/"studio/wan_tool.py").read_bytes())
        self.assertEqual(json.loads((folder/"input.json").read_text("utf8")), spec)
        wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":spec["contextId"], "prompt":"大力和女主柳如烟走过停车场。"})
        with patch.object(wan_tool, "remote", return_value={"output":{"task_id":"existing-task"}}) as remote:
            self.assertEqual(wan_tool.submit_once(folder, "local-test", spec), "existing-task")
            sent = remote.call_args.args[2]["input"]
            self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"] * 4)
            expected = [path.read_bytes() for path in originals] + [(folder/"previous-frame.jpg").read_bytes()]
            self.assertEqual([base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]], expected)
            self.assertIn("图4为前镜尾帧", sent["prompt"])
            self.assertNotIn(spec["referenceText"], sent["prompt"])
            (folder/spec["refs"][0]).unlink()
            self.assertEqual(wan_tool.submit_once(folder, "local-test", spec), "existing-task")
            remote.assert_called_once()

    def test_one_sided_continuation_and_changed_or_missing_neighbor(self):
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]}, "next":None}
        _, folder = self.job("video", self.b, match_frames=choice)
        data = json.loads((folder/"input.json").read_text("utf8"))
        media = wan_tool.payload(folder, data)["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["first_frame"])
        # A shot longer than its source holds the last decoded (white) frame at the cut.
        longer = dict(data["frameNeighbors"]["previous"], duration=6)
        with Image.open(continuity.cut_frame(self.store, longer, "previous", data["ratio"], data["quality"])) as frame:
            self.assertGreater(min(frame.getpixel((frame.width//2, frame.height//2))), 230)
        with self.assertRaisesRegex(Problem, "相邻镜头"):
            self.job("video", self.c, match_frames=choice)
        with self.assertRaisesRegex(Problem, "音色尚不可用"):
            self.job("video", self.b, match_frames=choice, cast=[{"speaker":"人物"}])
        self.store.update(self.pid, lambda p:p["shots"][0].update(selected=p["shots"][0]["takes"][0]["id"]))
        with self.assertRaisesRegex(Problem, "选用版本已变更"):
            self.job("video", self.b, match_frames=choice)

    def test_single_shot_each_frame_is_optional_and_keeps_its_assets(self):
        following = {**self.take, "id":uid()}
        self.c.update(takes=[following], selected=following["id"])
        self.b.update(visual="飞船贴近地面。", camera="低机位", prompt="轮组触地。", line="准备着陆。")
        files = self.attach(self.b, [("飞船","prop","silver"),("月球","scene","gray")])
        sources = {"previous":{"shot":self.a["id"], "take":self.take["id"]},
                   "next":{"shot":self.c["id"], "take":following["id"]}}
        note = "扬尘少一些，保持低机位。"
        for sides in ((), ("previous",), ("next",), ("previous","next")):
            with self.subTest(sides=sides):
                choices = {k:v if k in sides else None for k,v in sources.items()}
                _, folder = self.job("video", self.b, match_frames=choices, shot_notes=note)
                spec = json.loads((folder/"input.json").read_text("utf8"))
                self.assertEqual(set(spec.get("frameNeighbors",{})), set(sides))
                self.assertEqual(bool(spec.get("matchFrames")), bool(sides))
                self.assertEqual(spec["shot"]["prompt"], self.b["prompt"])
                self.assertIn(self.b["visual"], spec["prompt"])
                self.assertIn(self.b["camera"], spec["prompt"])
                context = json.loads(prompt_attachments(folder,True)[0]["resource"]["text"])
                self.assertEqual(context["shotNotes"], note)
                for side in sources:
                    self.assertEqual((folder/f"{side}-frame.jpg").exists(), side in sides)
                wan_tool.atomic_json(folder/"continuity-prompt.json", {"contextId":spec["contextId"], "prompt":"飞船在月球缓缓降落。"})
                with patch.object(wan_tool,"remote",return_value={"output":{"task_id":"local-fixture"}}) as remote:
                    wan_tool.submit_once(folder, "local-test", spec)
                    sent = remote.call_args.args[2]["input"]
                self.assertIn(note, sent["prompt"])
                self.assertIn(self.b["line"], sent["prompt"])
                self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"]*(len(files)+len(sides)))
                expected = [file.read_bytes() for file in files]+[(folder/f"{side}-frame.jpg").read_bytes() for side in sides]
                self.assertEqual([base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]], expected)
        # A first shot can use only the next shot, even without any asset image.
        self.store.update(self.pid, lambda p:p["shots"][0].update(reference=None))
        self.store.update(self.pid, lambda p:p["shots"][1].update(takes=[following],selected=following["id"]))
        next_only = {"previous":None, "next":{"shot":self.b["id"], "take":following["id"]}}
        _, folder = self.job("video", self.a, match_frames=next_only, shot_notes=note)
        spec = json.loads((folder/"input.json").read_text("utf8"))
        sent = wan_tool.payload(folder,spec)["input"]
        self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"])
        self.assertIn("图1为后镜首帧", sent["prompt"])
        session = Conversation(folder, Mock(stdin=StringIO()), "", None, False, shot_prompt=True)
        session.can_send_images, session.phase = True, "idle"
        session.send("/studio-task")
        self.assertIn("生成当前分镜", session.messages[-1]["text"])
        self.assertIn("后镜首帧（镜头 02 · V1）", session.messages[-1]["text"])
        self.assertNotIn("前镜尾帧", session.messages[-1]["text"])
        self.assertIn(note, session.messages[-1]["text"])
        # A voice sample can accompany a cut frame in reference-image mode.
        prev_only = {"previous":sources["previous"], "next":None}
        _, folder = self.job("video", self.b, match_frames=prev_only, cast=[{"speaker":"旁白","voice":"longanlufeng"}])
        spec = json.loads((folder/"input.json").read_text("utf8"))
        sent = wan_tool.payload(folder,spec,["https://fixture.invalid/sample.wav"])["input"]
        self.assertEqual([m["type"] for m in sent["media"]], ["reference_image"]*3+["reference_audio"])

    def test_one_second_retake_in_a_segment_preserves_endpoints_audio_and_other_shots(self):
        alt = {**self.take, "id":uid()}
        self.a["segment"] = self.b["segment"] = self.c["segment"] = 1
        self.b.update(duration=1, takes=[alt], selected=alt["id"], prompt="飞船落地", line="到。")
        self.c.update(takes=[self.take,alt], selected=self.take["id"])
        with self.store.db(write=True) as db:
            self.store.put(db, self.p)
        choice = {"previous":{"shot":self.a["id"], "take":self.take["id"]}, "next":None}
        jid, folder = self.job("video", self.b, match_frames=choice)
        spec = json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual((spec["duration"],spec["timelineDuration"],spec["shot"]["duration"]), (2,1,1))
        self.assertNotIn("plannedShots", spec)
        self.store.update(self.pid,lambda p:p["shots"][2].update(selected=alt["id"]))
        before = self.store.read(self.pid)
        video = ("color=black:s=96x64:r=24:d=2,drawbox=w=iw:h=ih:t=fill:c=red:enable='eq(n,0)',"
                 "drawbox=w=iw:h=ih:t=fill:c=blue:enable='eq(n,47)'")
        export.command([export.ffmpeg(), "-nostdin", "-loglevel","error","-f","lavfi","-i",video,
                        "-f","lavfi","-i","sine=frequency=440:duration=2","-c:v","libx264","-c:a","aac",str(folder/"video.mp4")])
        wan_tool.atomic_json(folder/"result.json", {"task_id":"local-fixture"})
        self.agent.sync(self.store.job(jid))
        self.agent.sync(self.store.job(jid))
        after = self.store.read(self.pid)
        self.assertEqual(self.store.job(jid)["status"], "done")
        self.assertEqual(after["segments"], before["segments"])
        self.assertEqual(after["shots"][:1]+after["shots"][2:], before["shots"][:1]+before["shots"][2:])
        shot = after["shots"][1]
        self.assertEqual(shot["duration"], 1)
        self.assertEqual(shot["selected"], jid)
        self.assertEqual(shot["takes"][:-1], [alt])
        take = shot["takes"][-1]
        self.assertEqual(set(take["frameMatch"]), {"previous"})
        path = self.store.asset(take["file"])
        export.check_audio_file(path)
        frames = export.command([export.ffmpeg(), "-loglevel","error","-i",str(path),"-map","0:v:0","-f","framemd5","-"]).stdout
        self.assertEqual(len([s for s in frames.splitlines() if s.startswith("0,")]), 24)
        source = dict(file=take["file"],duration=1,number=2)
        for side, channel in (("next",0),("previous",2)):
            with Image.open(continuity.cut_frame(self.store,source,side,"16:9","480P")) as img:
                self.assertGreater(img.getpixel((img.width//2,img.height//2))[channel], 220)

    def test_full_image_batch_identifies_the_two_anchor_images(self):
        self.c.update(takes=[self.take], selected=self.take["id"])
        with self.store.db(write=True) as db:
            self.store.put(db, self.p)
        _, folder = self.job("prompt", self.b)
        data = json.loads((folder/"input.json").read_text("utf8"))
        data.update(refs=[f"ref-{n}.jpg" for n in range(1,11)], referenceLabels=["外观"]*10, has_reference=True)
        for name in data["refs"]:
            (folder/name).write_bytes((folder/"previous-frame.jpg").read_bytes())
        wan_tool.atomic_json(folder/"input.json", data)
        turns = visual_turns("/studio-task", prompt_attachments(folder, True))
        self.assertEqual([sum(b["type"] == "image" for b in turn) for turn in turns], [3, 10])
        self.assertIn("前镜尾帧、后镜首帧", turns[0][0]["text"])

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
