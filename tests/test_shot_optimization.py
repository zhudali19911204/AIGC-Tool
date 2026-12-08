import base64
import json
import re
import tempfile
import unittest
from io import BytesIO, StringIO
from unittest.mock import Mock, patch

from PIL import Image

from app import create_app
from studio import export
from studio.assets import add_asset
from studio.chat import Conversation
from studio.store import new_shot, uid
from studio.vision import prompt_attachments, visual_turns
from studio.wan_tool import atomic_json


class ShotOptimizationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = create_app(temp.name)
        self.store, self.agent = app.extensions["studio"]
        self.client = app.test_client()
        html = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token":re.search(r'name="studio-session" content="([^"]+)"', html)[1]}
        self.pid = self.store.list_projects()[0]["id"]
        self.api = "/api/projects/" + self.pid
        self.s = new_shot(dict(title="咖啡店开门", visual="手握门把", camera="固定", line="早上好。", prompt="保留木门的暖色。", duration=3))
        self.store.update(self.pid, lambda p:p.update(shots=[self.s], script="清晨，门口的一声问候。"))
        self.changes = {"visual":"手握门把，转动后向前推开。", "camera":"中近景，缓推。", "prompt":"暖色木门，保持原构图，跟随推门动作。"}

    def start(self, revision=None, **options):
        req = dict(kind="optimize", shot=self.s["id"], revision=revision or self.store.read(self.pid)["revision"], optimization=options)
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"):
            return self.client.post(self.api + "/jobs", json=req, headers=self.headers)

    def task(self, **options):
        response = self.start(**options)
        self.assertEqual(response.status_code, 201, response.json)
        jid = response.json["id"]
        folder = self.store.root / "runs" / jid
        self.assertFalse((folder/"run-wan.cmd").exists())
        return jid, folder, json.loads((folder/"input.json").read_text("utf8"))

    def finish(self, jid, folder, meta, changes):
        atomic_json(folder/"result.json", dict(contextId=meta["contextId"], changes=changes))
        rows = self.client.get(self.api + "/jobs").json
        return next(j for j in rows if j["id"] == jid)

    def adopt(self, jid, draft):
        return self.client.post(f"/api/jobs/{jid}/adopt", json={"sourceDigest":draft["sourceDigest"]}, headers=self.headers)

    def test_draft_compare_and_apply_for_each_scope(self):
        for scope, fields in (("shot", ["visual", "camera"]), ("prompt", ["prompt"]), ("both", list(self.changes))):
            with self.subTest(scope=scope):
                self.store.update(self.pid, lambda p:p.update(shots=[dict(self.s)]))
                before = self.store.read(self.pid)
                jid, folder, meta = self.task(scope=scope, notes="保留木门的暖色", takeIds=[])
                context = json.loads(prompt_attachments(folder, False)[0]["resource"]["text"])
                self.assertEqual(context["shot"]["prompt"], self.s["prompt"])
                self.assertEqual(context["script"], before["script"])
                self.assertEqual(context["optimization"]["fields"], fields)
                command = (folder/".qwen/commands/studio-task.md").read_text("utf8")
                example = json.loads(command.splitlines()[-1])
                self.assertEqual(list(example["changes"]), fields)
                self.assertEqual(example["contextId"], meta["contextId"])
                self.assertEqual(context["optimization"]["notes"], "保留木门的暖色")
                changes = {k:self.changes[k] for k in fields}
                ready = self.finish(jid, folder, meta, changes)
                self.assertEqual(ready["status"], "ready", ready["message"])
                draft = json.loads(ready["result"])
                self.assertEqual(draft["before"], {k:self.s[k] for k in fields})
                self.assertEqual(self.store.read(self.pid)["shots"], before["shots"])
                response = self.adopt(jid, draft)
                self.assertEqual(response.status_code, 200, response.json)
                shot = response.json["shots"][0]
                for k,v in self.s.items():
                    self.assertEqual(shot[k], changes.get(k, v), k)
                self.assertEqual(shot["takes"], [])
                prepared, _, _ = self.agent.prepare(response.json, "video", shot["id"])
                self.assertEqual(prepared["requireContinuityPrompt"], scope == "shot")
                if scope == "shot":
                    rough, _, _ = self.agent.prepare(response.json, "rough", None)
                    self.assertIn(changes["visual"], rough["prompt"])
                    self.assertIn(changes["camera"], rough["prompt"])
                    updated = self.store.read(self.pid)
                    updated["shots"][0]["prompt"] = "手动按新运镜写好的提示词。"
                    self.assertFalse(self.agent.prepare(updated, "video", shot["id"])[0]["requireContinuityPrompt"])
                self.assertEqual(response.json["revision"], before["revision"] + 1)
                self.assertEqual(self.adopt(jid, draft).status_code, 409)

    def test_changed_draft_or_source_cannot_overwrite_edits(self):
        jid, folder, meta = self.task(scope="prompt")
        draft = json.loads(self.finish(jid, folder, meta, {"prompt":"第一版动作"})["result"])
        atomic_json(folder/"result.json", dict(contextId=meta["contextId"], changes={"prompt":"第二版动作"}))
        self.assertEqual(self.adopt(jid, draft).status_code, 409)
        latest = json.loads(self.store.job(jid)["result"])
        self.store.update(self.pid, lambda p:p["shots"][0].update(prompt="用户手动修改后的文字"))
        self.assertEqual(self.adopt(jid, latest).status_code, 409)
        self.assertEqual(self.store.read(self.pid)["shots"][0]["prompt"], "用户手动修改后的文字")
        self.assertEqual(self.start(takeIds=["other-shot-version"]).status_code, 409)
        self.assertEqual(self.start(takeIds=["dup","dup"]).status_code, 400)
        self.assertEqual(self.start(scope="unknown").status_code, 400)
        self.assertEqual(self.start(revision=-1).status_code, 409)

    def test_archived_optimization_retains_draft(self):
        jid, folder, meta = self.task(scope="prompt")
        draft = json.loads(self.finish(jid, folder, meta, {"prompt":"用中景交代推门动作。"})["result"])
        self.assertEqual(self.adopt(jid, draft).status_code, 200)
        revision = self.store.read(self.pid)["revision"]
        self.assertEqual(self.client.delete(self.api, json={"revision":revision}, headers=self.headers).status_code, 200)
        archived = self.client.get(f"/api/history/{jid}/archive")
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json["script"], "万相生成提示词\n用中景交代推门动作。")

    def test_only_requested_fields_and_bound_names_can_be_adopted(self):
        aid = uid()
        file = "media/" + aid + ".png"
        Image.new("RGB", (256,256), "grey").save(self.store.asset(file))
        with self.store.db(write=True) as con:
            add_asset(con, aid, dict(name="小满", category="character", prompt="短发"), file, "本地")
        self.store.update(self.pid, lambda p:p["shots"][0].update(assetIds=[aid]))
        jid, folder, meta = self.task(scope="prompt")
        self.assertEqual(self.finish(jid, folder, meta, {"visual":"改了范围", "prompt":"小满推开门。"})["status"], "paused")
        self.assertEqual(self.finish(jid, folder, meta, {"prompt":"年轻人推开门。"})["status"], "paused")
        proc = Mock(stdin=StringIO())
        session = Conversation(folder, proc, "", None, False, shot_prompt=True)
        session.phase,session.can_send_images = "idle",True
        session.send("/studio-task")
        session._response("session/prompt", {"result":{"stopReason":"end_turn"}})
        self.assertIn("result.json", json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"][0]["text"])
        self.assertEqual(self.finish(jid, folder, meta, {"prompt":"小满推开木门。"})["status"], "ready")

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_selected_versions_send_real_frames_with_their_prompts_and_adjacent_cuts(self):
        def version(color):
            key = uid()
            file = f"media/{key}.mp4"
            export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"color=c={color}:s=96x64:r=12:d=2", "-c:v", "libx264", str(self.store.asset(file))])
            return dict(id=key, file=file, source="万相", prompt=color + " 版本原词")
        red, green, blue = [version(c) for c in ("red", "lime", "blue")]
        previous = new_shot(dict(title="前镜", duration=2))
        following = new_shot(dict(title="后镜", duration=2))
        previous.update(takes=[green], selected=green["id"])
        following.update(takes=[red], selected=red["id"])
        self.s.update(takes=[red,green,blue], selected=blue["id"])
        self.store.update(self.pid, lambda p:p.update(shots=[previous,self.s,following], quality="480P"))
        _, _, default = self.task()
        self.assertEqual([r["version"] for r in default["versionReferences"]], [3])
        jid, folder, meta = self.task(takeIds=[red["id"], blue["id"]], notes="保留 V3 的构图")
        blocks = prompt_attachments(folder, True)
        context = json.loads(blocks[0]["resource"]["text"])
        versions = context["versionReferences"]
        self.assertEqual([(r["version"],r["prompt"]) for r in versions], [(1,red["prompt"]), (3,blue["prompt"])])
        self.assertEqual([(r["sheet"],r["row"]) for r in versions], [(1,2),(1,3)])
        self.assertEqual(set(context["frameNeighbors"]), {"previous", "next"})
        with Image.open(BytesIO(base64.b64decode(blocks[1]["data"]))) as sheet:
            for row, color in enumerate((1,0,2)):
                pixel = sheet.getpixel((192,row*312+168))
                self.assertGreater(pixel[color], 225)
        self.assertEqual(len(blocks), 4)
        self.assertTrue((folder/"previous-frame.jpg").is_file() and (folder/"next-frame.jpg").is_file())
        # The same labelled versions must survive the ten-image per-turn boundary.
        meta.update(refs=[f"ref-{i}.jpg" for i in range(1,11)], referenceLabels=["外观"]*10, has_reference=True)
        for filename in meta["refs"]:
            (folder/filename).write_bytes((folder/"previous-frame.jpg").read_bytes())
        atomic_json(folder/"input.json", meta)
        turns = visual_turns("/studio-task", prompt_attachments(folder, True))
        self.assertEqual([sum(b["type"]=="image" for b in turn) for turn in turns], [3,10])
        self.assertIn("本镜历史版本", turns[0][0]["text"])
        self.assertIn("blue 版本原词", turns[0][0]["text"])
