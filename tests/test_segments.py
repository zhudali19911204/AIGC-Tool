import json
import re
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export, segments, wan_tool
from studio.assets import add_asset
from studio.store import Problem, new_shot, uid


class SegmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = create_app(temp.name)
        self.store, self.agent = app.extensions["studio"]
        self.client = app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.api = "/api/projects/" + self.pid
        self.a, self.b = [new_shot(dict(title=name, duration=n, visual=visual, camera="固定", line=line))
                          for name,n,visual,line in (("门内",2,"小林挥手","小林：早。"), ("门外",3,"阿晴回头","阿晴：早。"))]
        self.store.update(self.pid, lambda p:p.update(shots=[self.a,self.b], brief="", script="原剧本中的对白。", target=5))

    def start(self, kind, sid=None, **extra):
        payload = {"kind":kind, "shot":sid, "revision":self.store.read(self.pid)["revision"], **extra}
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"):
            return self.client.post(self.api+"/jobs", json=payload, headers=self.headers)

    def select_version(self, shot, take_id, revision):
        return self.client.put(f"{self.api}/shots/{shot['id']}/segment-version",
                               json={"takeId": take_id, "revision": revision}, headers=self.headers)

    def test_select_shared_generation_by_id_across_only_current_matching_shots(self):
        def cut(tid, job):
            return dict(id=tid, source="万相 · 片段 1", file=f"media/{tid}.mp4", segmentJob=job)

        local = dict(id="local", source="本地导入", file="media/local.mp4")
        self.a.update(segment=1, takes=[cut("a1", "first"), cut("a2", "second")], selected="a2")
        self.b.update(segment=1, takes=[local, cut("b2", "second"), cut("b1", "first")], selected="local")
        added, moved = new_shot({"duration":2}), new_shot({"duration":2})
        added.update(segment=1, takes=[local], selected="local")
        moved.update(segment=2, takes=[cut("d1", "first"), cut("d2", "second")], selected="d1")
        p = self.store.update(self.pid, lambda p:p.update(shots=[self.a, self.b, added, moved]))
        self.assertIn({self.a["id"]:"a2", self.b["id"]:"b2"}, p["segmentVersions"]["1"])
        self.assertEqual(p["segmentVersions"]["2"], [])

        result = self.select_version(self.a, "a2", p["revision"])
        self.assertEqual(result.status_code, 200, result.json)
        saved = self.client.get(self.api).json
        self.assertEqual(saved, result.json)
        self.assertEqual(saved["shots"], [self.a, {**self.b, "selected":"b2"}, added, moved])
        self.assertEqual(saved["revision"], p["revision"] + 1)
        again = self.select_version(self.b, "b2", saved["revision"])
        self.assertEqual(again.json, saved)
        self.assertEqual(self.select_version(self.b, "local", saved["revision"]).status_code, 400)
        self.assertEqual(self.store.read(self.pid), saved)

    def test_legacy_quick_parts_and_original_segment_files_can_be_selected(self):
        def takes(prefix):
            return [dict(id=prefix+"1", file="media/1.mp4", source="万相 · 快速出片", task="part-one"),
                    dict(id=prefix+"2", file="media/2.mp4", source="万相", segmentFile="media/whole.mp4")]
        self.a.update(takes=takes("a"), selected="a2")
        self.b.update(takes=takes("b"), selected="b2")
        self.b["takes"][0]["segmentFile"] = "media/part-one.mp4"
        p = self.store.update(self.pid, lambda p:p.update(shots=[self.a, self.b]))
        for choice in ("1", "2"):
            result = self.select_version(self.a, "a"+choice, p["revision"])
            self.assertEqual(result.status_code, 200, result.json)
            p = result.json
            self.assertEqual([s["selected"] for s in p["shots"]], ["a"+choice, "b"+choice])

    def test_stale_segment_and_ineligible_versions_leave_selections_alone(self):
        for shot in (self.a, self.b):
            shot.update(takes=[dict(id=shot["id"], source="HappyWan", segmentJob="old")])
        old = self.store.update(self.pid, lambda p:p.update(shots=[self.a, self.b]))
        changed = self.store.update(self.pid, lambda p:p["shots"][1].update(segment=2))
        for take_id, revision, expected in ((self.a["id"], old["revision"], 409),
                                            (self.a["id"], changed["revision"], 400),
                                            (self.b["id"], changed["revision"], 404),
                                            (self.a["id"], None, 400)):
            with self.subTest(take_id=take_id, revision=revision):
                self.assertEqual(self.select_version(self.a, take_id, revision).status_code, expected)
        self.assertEqual(self.store.read(self.pid), changed)

    def test_limit_assets_and_natural_boundaries(self):
        for n in range(2, 601):
            durations = segments.budgets(n)
            self.assertEqual(len(durations), (n+29)//30)
            self.assertEqual(sum(durations), n)
            self.assertTrue(all(2 <= d <= 30 for d in durations))
        shots = [new_shot({"duration":n}) for n in (10,15,6)]
        segments.assign(shots, [{"segment":1},{"segment":2},{"segment":2}], [16,15])
        self.assertEqual([g["duration"] for g in segments.layout({"shots":shots})], [10,21])
        with self.assertRaises(Problem):
            segments.assign(shots, [{"segment":1}]*3, [16,15])
        with self.assertRaises(Problem):
            segments.assign(shots, [{"segment":1},{"segment":3},{"segment":2}], [16,15])
        fast = [new_shot({"duration":n}) for n in (1,1,29)]
        segments.assign(fast, [{"segment":1},{"segment":1},{"segment":2}], [16,15])
        self.assertEqual([g["duration"] for g in segments.layout({"shots":fast})], [2,29])
        with self.assertRaisesRegex(Problem, "至少需要2秒"):
            segments.assign(fast, [{"segment":1},{"segment":2},{"segment":2}], [16,15])
        self.assertEqual(segments.budgets(15, 11), [8,7])
        self.a.update(assetIds=[str(i) for i in range(10)], segment=1)
        self.b.update(assetIds=["11"], segment=1)
        with self.assertRaises(Problem):
            segments.check_images([self.a,self.b])
        self.assertEqual([g["duration"] for g in segments.layout({"shots":[self.a,self.b]})], [2,3])

    def test_existing_script_plans_multiple_shots_and_keeps_original(self):
        response = self.start("board", boardBrief={"target":31, "useProjectScript":True})
        self.assertEqual(response.status_code, 201, response.json)
        jid = response.json["id"]
        folder = self.store.root/"runs"/jid
        meta = json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual(meta["segmentDurations"], [16,15])
        self.assertEqual(meta["sourceScript"], "原剧本中的对白。")
        raw = [{"segment":n, "duration":d, "title":str(i), "prompt":"镜头缓推"} for i,(n,d) in
               enumerate(((1,7),(1,5),(2,10),(2,9)))]
        wan_tool.atomic_json(folder/"result.json", {"script":"带有导演标注的草案", "shots":raw})
        self.assertEqual(self.client.get(self.api+"/jobs").json[0]["status"], "ready")
        project = self.client.post(f"/api/jobs/{jid}/adopt", json={}, headers=self.headers).json
        self.assertEqual(project["script"], meta["sourceScript"])
        self.assertEqual([(g["duration"],len(g["shotIds"])) for g in project["segments"]], [(12,2),(19,2)])
        self.assertEqual(len(self.store.read(self.pid)["shots"]), 2)

    def test_happywan_plan_keeps_45_second_segment_when_default_changes(self):
        res = self.start("board", videoModel="happywan", boardBrief={"target":45, "useProjectScript":True})
        self.assertEqual(res.status_code, 201, res.json)
        jid = res.json["id"]
        folder = self.store.root/"runs"/jid
        self.assertEqual(json.loads((folder/"input.json").read_text("utf8"))["segmentDurations"], [45])
        wan_tool.atomic_json(folder/"result.json", {"script":"两人会面", "shots":[
            {"segment":1, "duration":n, "title":str(n), "prompt":"会面"} for n in (33,12)]})
        self.assertEqual(self.client.get(self.api+"/jobs").json[0]["status"], "ready")
        project = self.client.post(f"/api/jobs/{jid}/adopt", json={}, headers=self.headers).json
        self.assertEqual([s["duration"] for s in project["segments"]], [45])
        self.pid,self.api = project["id"], "/api/projects/"+project["id"]
        sid = project["shots"][0]["id"]
        self.assertEqual(self.start("segment", sid).status_code, 400)
        self.assertEqual(self.start("segment", sid, videoModel="happywan").status_code, 201)
        self.assertEqual(segments.budgets(45,50,model="happywan"),[45])
        self.assertEqual(len(segments.budgets(45,51,model="happywan")),2)

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_one_wan_submission_for_the_whole_segment_and_atomic_clip_import(self):
        ids = []
        with self.store.db(write=True) as con:
            for name in ("小林","阿晴"):
                aid = uid()
                key = "media/" + aid + ".jpg"
                Image.new("RGB",(96,96),"white").save(self.store.asset(key))
                add_asset(con, aid, dict(name=name,category="character",prompt=name), key, "本地")
                ids.append(aid)
        self.a.update(assetIds=ids, prompt="图1的小林向图2的阿晴点头。")
        self.b.update(assetIds=ids[::-1], prompt="图1的阿晴走向图2的小林。")
        self.store.update(self.pid, lambda p:p.update(shots=[self.a,self.b]))
        response = self.start("segment", self.b["id"])
        self.assertEqual(response.status_code, 201, response.json)
        jid = response.json["id"]
        folder = self.store.root/"runs"/jid
        spec = json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual(self.start("segment", self.a["id"]).status_code, 409)
        self.assertEqual(self.client.delete(self.api+"/shots/"+self.a["id"], json={}, headers=self.headers).status_code,409)
        with patch.object(wan_tool,"remote",return_value={"output":{"task_id":"cloud-123"}}) as remote:
            for _ in range(2):
                self.assertEqual(wan_tool.submit_once(folder, "local-test", spec), "cloud-123")
            remote.assert_called_once()
            payload = remote.call_args.args[2]
        self.assertEqual(payload["parameters"]["duration"], 5)
        self.assertEqual(len(payload["input"]["media"]), 2)
        for phrase in ("[0–2秒]", "[2–5秒]", "图2的阿晴走向图1的小林", "阿晴：早。"):
            self.assertIn(phrase,payload["input"]["prompt"])
        export.command([export.ffmpeg(), "-loglevel","error","-f","lavfi","-i","color=red:s=64x64:r=12:d=2",
                        "-f","lavfi","-i","color=blue:s=64x64:r=12:d=3","-filter_complex","concat=n=2:v=1:a=0",
                        "-c:v","libx264", str(folder/"video.mp4")])
        wan_tool.atomic_json(folder/"result.json", {"task_id":"cloud-123"})
        for _ in range(2):
            job = self.client.get(self.api+"/jobs").json[0]
            self.assertEqual(job["status"],"done",job["message"])
        self.assertTrue(self.store.asset(json.loads(job["result"])["file"]).is_file())
        shots = self.store.read(self.pid)["shots"]
        for shot, channel in zip(shots,(0,2)):
            self.assertEqual(len(shot["takes"]),1)
            take = shot["takes"][0]
            self.assertEqual((shot["selected"],take["task"],take["segmentJob"]), (take["id"],"cloud-123",jid))
            thumb = folder/(shot["id"]+".png")
            export.command([export.ffmpeg(),"-loglevel","error","-i",str(self.store.asset(take["file"])),
                            "-frames:v","1","-vf","scale=1:1",str(thumb)])
            with Image.open(thumb) as image:
                self.assertGreater(image.convert("RGB").getpixel((0,0))[channel], 220)
        self.assertEqual(self.client.get("/api/history").json[0]["file"], json.loads(job["result"])["file"])

    def test_inflight_changes_do_not_replace_user_selected_version(self):
        self.store.update(self.pid, lambda p:p.update(shots=[self.a]))
        response = self.start("segment", self.a["id"])
        folder = self.store.root/"runs"/response.json["id"]
        self.store.update(self.pid, lambda p:p["shots"][0].update(prompt="用户刚采用的新提示词"))
        (folder/"video.mp4").write_bytes(b"fixture")
        wan_tool.atomic_json(folder/"result.json", {"task_id":"existing"})
        self.assertEqual(self.client.get(self.api+"/jobs").json[0]["status"], "done")
        shot = self.store.read(self.pid)["shots"][0]
        self.assertIsNone(shot["selected"])
        self.assertEqual(len(shot["takes"]), 1)
