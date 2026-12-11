import json
import os
import re
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from app import create_app
from studio import export, quickfilm, wan_tool
from studio.chat import Conversation
from studio.store import Problem, uid
from studio.vision import prompt_attachments


class QuickFilmTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        html = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)', html)[1]}
        self.ids = []
        for category, name, color in [("character", "小梅", "red"), ("scene", "庭院", "blue")]:
            stream = BytesIO()
            Image.new("RGB", (72, 64), color).save(stream, "PNG")
            stream.seek(0)
            response = self.client.post("/api/assets", headers=self.headers,
                data={"category": category, "name": name, "file": (stream, "素材.png")})
            self.assertEqual(response.status_code, 201)
            self.ids.append(response.json["id"])
        self.spec = dict(requestId=uid(), assetIds=self.ids, target=31, ratio="1:1", quality="480P",
                         brief="她穿过庭院拜年", captions=True)

    def start(self):
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch") as launch:
            response = self.client.post("/api/quick-films", headers=self.headers, json=self.spec)
        self.assertEqual(response.status_code, 201, response.json)
        return response.json, launch.call_count

    def board(self, folder):
        meta = quickfilm.read(folder / "input.json")
        timings = meta.get("segments", [[6, 5, 5], [5, 5, 5]])
        schedule = [(n,d) for n, items in enumerate(timings,1) for d in items]
        return {"script": "小梅走进庭院拜年。", "shots":[
            {"title": f"镜头 {i+1}", "prompt": "小梅走入画面。", "line": f"祝福{i+1}",
             "segment":n, "duration":d, "images": [2,1] if i % 2 == 0 else [1]} for i,(n,d) in enumerate(schedule)]}

    def test_happywan_quick_film_keeps_model_on_each_part_and_retry(self):
        self.spec.update(target=82, videoModel="happywan")
        job, calls = self.start()
        self.assertEqual(calls, 1)
        meta = quickfilm.read(self.root/"runs"/job["id"]/"input.json")
        self.assertEqual(meta["segmentDurations"], [41,41])
        raw = {"script":"小梅穿过庭院。", "shots":[
            {"title":"庭院", "segment":n, "duration":41, "images":[1,2], "prompt":"小梅走进庭院。"} for n in (1,2)]}
        project = quickfilm.storyboard(meta, raw, job["id"])
        requests = quickfilm.requests_for(meta, project)
        self.assertEqual([(r["videoModel"],r["duration"]) for r in requests], [("happywan",41)]*2)
        self.agent.save_providers({"videoModel":"wan3.0-video"})
        self.assertEqual(self.start(), (job,0))
        self.spec.update(videoModel="wan3.0-video")
        conflict = self.client.post("/api/quick-films",headers=self.headers,json=self.spec)
        self.assertEqual(conflict.status_code,409)

    def test_isolated_start_upload_references_and_retries(self):
        self.assertEqual(self.client.post("/api/quick-films", json=self.spec).status_code, 403)
        original = self.store.list_projects()[0]["id"]
        result, calls = self.start()
        self.assertEqual(calls, 1)
        self.assertEqual(self.start(), (result, 0))
        self.assertNotEqual(result["project"], original)
        self.assertEqual(len(self.store.read(original)["shots"]), 4)
        folder = self.root / "runs" / result["id"]
        meta = quickfilm.read(folder / "input.json")
        self.assertEqual(meta["segmentDurations"], [16,15])
        self.assertEqual([a["name"] for a in meta["assets"]], ["小梅","庭院"])
        blocks = prompt_attachments(folder, True)
        self.assertEqual([b["type"] for b in blocks], ["resource","image","image"])
        self.assertIn("run-part-02.cmd" if os.name=="nt" else "--quick-worker 2",
                      (folder / ".qwen/commands/studio-task.md").read_text("utf8"))
        with patch.object(self.agent, "require_ready"):
            conflict = self.client.post("/api/quick-films", headers=self.headers, json={**self.spec,"target":10})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.client.delete("/api/assets/"+self.ids[0], headers=self.headers).status_code, 409)
        self.client.patch("/api/assets/"+self.ids[0], headers=self.headers, json={"archived":True})
        with patch.object(self.agent, "require_ready"):
            archived = self.client.post("/api/quick-films", headers=self.headers, json={**self.spec,"requestId":uid()})
        self.assertEqual(archived.status_code, 409)
        self.assertEqual(len(self.store.list_projects()), 2)

    def test_task_list_tracks_cloud_segment_then_local_export(self):
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        part = folder / "part-01"
        part.mkdir()
        jobs_url = f"/api/projects/{result['project']}/jobs"
        quickfilm.progress(folder, "万相视频 · 第 1 / 2 段", 1)
        self.assertEqual(self.client.get(jobs_url).json[0]["message"], "万相视频 · 第 1 / 2 段")
        for state, stage in (("PENDING", "百炼正在排队"), ("RUNNING", "万相正在生成"), ("SUCCEEDED", "正在下载视频")):
            wan_tool.atomic_json(part / "progress.json", {"status": state})
            self.assertEqual(self.client.get(jobs_url).json[0]["message"], stage + " · 第 1 / 2 段")
        quickfilm.progress(folder, "正在剪出镜头 1 / 6")
        self.assertEqual(self.client.get(jobs_url).json[0]["message"], "正在剪出镜头 1 / 6")

    def test_fifteen_seconds_three_planned_shots_one_wan_command(self):
        self.spec["target"] = 15
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        command = (folder/".qwen/commands/studio-task.md").read_text("utf8")
        self.assertNotIn("run-part-02", command)
        raw = {"script":"小梅在庭院中拜年。", "shots":[
            {"duration":d, "segment":1, "prompt":"小梅挥手。", "images":[1,2]} for d in (3,7,5)]}
        wan_tool.atomic_json(folder/"board.json", raw)
        with patch.object(wan_tool,"run") as run, patch.object(quickfilm,"finish"):
            self.assertEqual(quickfilm.main(folder,1),0)
            run.assert_called_once_with(folder/"part-01")
        req = quickfilm.read(folder/"part-01/input.json")
        self.assertEqual(req["duration"],15)
        self.assertIn("第3镜[10-15秒]",req["prompt"])

    def test_many_script_assets_are_planned_together_and_submitted_per_segment(self):
        materials = [("scene",f"场景{i}") for i in range(8)] + [("prop","红灯笼")]
        for category, name in materials:
            stream = BytesIO()
            Image.new("RGB", (72, 64), "green").save(stream, "PNG")
            stream.seek(0)
            asset = self.client.post("/api/assets", headers=self.headers,
                data={"category":category,"name":name,"file":(stream,"素材.png")})
            self.assertEqual(asset.status_code,201)
            self.ids.append(asset.json["id"])
        self.spec["target"] = 15
        job, _ = self.start()
        folder = self.root / "runs" / job["id"]
        meta = quickfilm.read(folder / "input.json")
        self.assertEqual(meta["segmentDurations"], [8,7])
        context = json.loads(prompt_attachments(folder,True)[0]["resource"]["text"])
        self.assertEqual([n for page in context["assetSheets"] for n in page], list(range(1,12)))
        self.assertEqual(context["assets"][-1]["category"], "道具")
        raw = {"script":"小梅穿过庭院和八个场景，点亮红灯笼。","shots":[
            {"segment":1,"duration":2,"prompt":"小梅进入庭院。","images":[1,2]},
            {"segment":1,"duration":6,"prompt":"视野展开。","images":list(range(3,11))},
            {"segment":2,"duration":7,"prompt":"天色变暗，红灯笼亮起。","images":[11]}]}
        project = quickfilm.storyboard(meta,raw,job["id"])
        requests = quickfilm.requests_for(meta,project)
        self.assertEqual([len(req["refs"]) for req in requests], [10,1])
        self.assertEqual(requests[1]["refs"], ["ref-11.jpg"])
        self.assertIn("道具「红灯笼」参照图1", requests[1]["prompt"])
        raw["shots"][1]["images"].append(11)
        with self.assertRaisesRegex(Problem, "片段 1"):
            quickfilm.storyboard(meta,raw,job["id"])

    def test_plan_is_validated_before_paid_video_and_pins_selection(self):
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        meta = quickfilm.read(folder / "input.json")
        raw = self.board(folder)
        raw["shots"][0]["images"] = [15]
        wan_tool.atomic_json(folder / "board.json", raw)
        with patch.object(wan_tool, "run") as remote:
            self.assertEqual(quickfilm.main(folder, 1), 1)
            self.assertFalse((folder / "locked-board.json").exists())
            remote.assert_not_called()
        raw["shots"][0]["images"] = [2,1]
        p = quickfilm.storyboard(meta, raw, result["id"])
        reqs = quickfilm.requests_for(meta, p)
        self.assertEqual([r["duration"] for r in reqs], [16,15])
        self.assertIn("第3镜[11-16秒]", reqs[0]["prompt"])
        self.assertEqual(reqs[0]["refs"], ["ref-2.jpg","ref-1.jpg"])
        self.assertIn("场景「庭院」参照图1", reqs[0]["prompt"])
        raw["shots"] = raw["shots"][:-1]
        with self.assertRaises(Problem): quickfilm.storyboard(meta, raw, result["id"])

    def test_only_confirmed_failed_segment_can_be_regenerated(self):
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        wan_tool.atomic_json(folder / "board.json", self.board(folder))
        def failed(url, key, body=None):
            return {"output":{"task_id":"refused"}} if body else {"output":{"task_status":"FAILED","message":"failed"}}
        with patch.dict(os.environ, {"BAILIAN_TOKEN_PLAN_API_KEY":"sk-sp-offline-test"}), patch.object(wan_tool,"remote",side_effect=failed):
            self.assertEqual(quickfilm.main(folder, 1), 1)
        job = self.client.get(f"/api/projects/{result['project']}/jobs").json[0]
        self.assertEqual(json.loads(job["result"]), {"failedPart":1})
        path = "/api/jobs/"+result["id"]+"/retry-part"
        with patch.object(self.agent,"launch") as launch:
            self.assertEqual(self.client.post(path, headers=self.headers,json={"part":2}).status_code,409)
            self.assertTrue((folder/"part-01/submission.sqlite3").is_file())
            self.assertEqual(self.client.post(path, headers=self.headers,json={"part":1}).status_code,200)
            self.assertEqual(self.client.post(path, headers=self.headers,json={"part":1}).status_code,409)
            launch.assert_called_once()
            self.assertFalse((folder/"part-01/submission.sqlite3").exists())

    def test_existing_multishot_request_resumes_with_its_original_plan(self):
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        meta = quickfilm.read(folder / "input.json")
        meta.pop("continuity")
        meta.pop("segmentDurations")
        meta["segments"] = [[6,5,5],[5,5,5]]
        wan_tool.atomic_json(folder / "input.json", meta)
        wan_tool.atomic_json(folder / "locked-board.json", self.board(folder))
        (folder / "part-01").mkdir()
        wan_tool.atomic_json(folder / "part-01/result.json", {"task_id":"already-submitted"})
        with patch.object(wan_tool, "run") as submit, patch.object(quickfilm, "finish"):
            self.assertEqual(quickfilm.main(folder, 2), 0)
            submit.assert_called_once_with(folder / "part-02")
            req = quickfilm.read(folder / "part-02/input.json")
            self.assertEqual(req["duration"], 15)
            self.assertEqual(len(req["shotPrompts"]), 3)

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_two_multishot_segments_resume_and_export_a_real_editable_film(self):
        result, _ = self.start()
        folder = self.root / "runs" / result["id"]
        wan_tool.atomic_json(folder / "board.json", self.board(folder))
        proc = Mock(stdin=StringIO())
        session = Conversation(folder, proc, "", None, False, shot_prompt=True)
        session.session, session.phase, session.can_send_images = "local", "idle", True
        session.send("/studio-task")
        submissions = []
        def model(url, key, body=None):
            if body is not None:
                self.assertEqual(body["model"], "wan3.0-video")
                self.assertTrue(all(m["url"].startswith("data:image/jpeg;base64,") for m in body["input"]["media"]))
                submissions.append(body["parameters"]["duration"])
                return {"output":{"task_id":"task-"+str(len(submissions))}}
            return {"output":{"task_status":"SUCCEEDED","video_url":"https://example.test/"+url.split("/")[-1]}}
        def download(url, dest):
            color = "red" if url.endswith("1") else "blue"
            duration = submissions[int(url.rsplit("-",1)[1])-1]
            export.command([export.ffmpeg(), "-nostdin", "-loglevel","error","-y","-f","lavfi","-i",
                            f"color=c={color}:s=96x96:r=12:d={duration}", "-f","lavfi","-i",
                            f"sine=frequency=300:duration={duration}", "-c:v","libx264","-c:a","aac",str(dest)])
        with patch.dict(os.environ, {"BAILIAN_TOKEN_PLAN_API_KEY":"sk-sp-offline-test"}), \
             patch.object(wan_tool, "remote", side_effect=model), patch.object(wan_tool, "download", side_effect=download):
            board = self.board(folder)
            board["shots"][0]["prompt"] = "一名年轻女子走入画面。"
            wan_tool.atomic_json(folder / "board.json", board)
            self.assertEqual(quickfilm.main(folder,1),1)
            self.assertFalse((folder/"locked-board.json").exists())
            self.assertEqual(submissions,[])
            wan_tool.atomic_json(folder/"board.json",self.board(folder))
            self.assertEqual(quickfilm.main(folder, 1), 0)
            # A resumed command and an interrupted final assembly reuse the same paid tasks.
            self.assertEqual(quickfilm.main(folder, 1), 0)
            self.assertEqual(quickfilm.main(folder, 2), 1)
            self.assertEqual(submissions, [16])
            stage = folder / "part-02"
            context = quickfilm.read(stage / "continuity.json")
            blocks = prompt_attachments(folder, True, stage / "continuity.json")
            session._response("session/prompt", {"result":{"stopReason":"end_turn"}})
            delivered = json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"]
            self.assertEqual(delivered[1:], blocks)
            self.assertEqual(json.loads(delivered[1]["resource"]["text"])["part"], 2)
            self.assertEqual(len(context["previousShots"]), 3)
            self.assertEqual(context["previousShots"][-1]["prompt"], "小梅走入画面。")
            self.assertEqual(blocks[-1]["mimeType"], "image/jpeg")
            self.assertEqual(len(context["plannedShots"]), 3)
            wan_tool.atomic_json(stage/"directions.json",{"contextId":context["contextId"],"prompts":[
                {"id":s["id"], "prompt":"她转过身来。"} for s in context["plannedShots"]]})
            self.assertEqual(quickfilm.main(folder,2),1)
            self.assertEqual(submissions,[16])
            prompts = [{"id":s["id"], "prompt":"承接庭院结尾，小梅继续动作。"} for s in context["plannedShots"]]
            wan_tool.atomic_json(stage / "directions.json", {"contextId": context["contextId"], "prompts": prompts})
            with patch.object(export, "compose", side_effect=OSError("interrupted")):
                self.assertEqual(quickfilm.main(folder, 2), 1)
            self.assertEqual(quickfilm.main(folder, 2), 0)
            self.assertEqual(submissions, [16,15])
        for _ in range(2):
            jobs = self.client.get(f"/api/projects/{result['project']}/jobs").json
            self.assertEqual(jobs[0]["status"],"done",jobs[0]["message"])
        p = self.store.read(result["project"])
        self.assertIn("承接庭院结尾", quickfilm.read(stage / "input.json")["prompt"])
        self.assertEqual(p["shots"][-1]["takes"][0]["prompt"], prompts[0]["prompt"])
        self.assertEqual(len(p["shots"]),6)
        self.assertTrue(all(len(s["takes"])==1 and s["selected"] and s["assetIds"] for s in p["shots"]))
        originals = {s["takes"][0]["segmentFile"] for s in p["shots"]}
        self.assertEqual(len(originals),2)
        self.assertTrue(all(self.store.asset(key).is_file() for key in originals))
        self.assertEqual(sum(s["duration"] for s in p["shots"]),31)
        prefix = "/api/exports/"+result["id"]+"/"
        with self.client.get(prefix+"subtitles.srt") as srt:
            self.assertIn("00:00:31,000", srt.data.decode("utf-8-sig"))
        with self.client.get(prefix+"film.mp4?preview=1") as inline, self.client.get(prefix+"film.mp4") as saved:
            self.assertTrue(inline.headers["Content-Disposition"].startswith("inline"))
            self.assertIn("attachment", saved.headers["Content-Disposition"])
            self.assertIn(b"ftyp",saved.data[:32])
        film = self.root / "exports" / result["id"] / "film.mp4"
        info = export.command([export.ffmpeg(), "-hide_banner", "-i", str(film)],check=False).stderr
        self.assertIn("Audio: aac",info)
        self.assertIn("480x480",info)
        self.assertRegex(info,r"Duration: 00:00:31\.")
        for t, expected in [(1,"red"), (22,"blue")]:
            pixel = self.root / (expected+".png")
            export.command([export.ffmpeg(),"-loglevel","error","-ss",str(t),"-i",str(film),
                            "-frames:v","1","-vf","scale=1:1",str(pixel)])
            with Image.open(pixel) as img:
                r, _, b = img.convert("RGB").getpixel((0,0))
                self.assertTrue(r>b if expected=="red" else b>r)
