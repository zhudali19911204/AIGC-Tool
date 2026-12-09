import base64
import json
import re
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export, wan_tool
from studio.assets import add_asset
from studio.store import new_shot, uid
from studio.vision import prompt_attachments, visual_turns


class InsertSegmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = create_app(temp.name)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.api = f"/api/projects/{self.pid}/jobs"
        # A legacy timeline, implicitly grouped at the 30-second limit.
        self.old = [new_shot(dict(title=name, duration=n, visual=name, camera="中景", line="原台词", prompt="原提示词"+name))
                    for name,n in (("门内",16),("门外",13),("街角",8),("车站",24))]
        self.store.update(self.pid, lambda p:p.update(shots=self.old, script="原剧本", brief="回家"))

    def start(self, anchor, side, **values):
        plan = {"anchor":anchor, "side":side, "duration":6, "notes":"补一个转场", **values}
        with patch.object(self.agent,"require_ready"), patch.object(self.agent,"launch"):
            result = self.client.post(self.api, headers=self.headers,
                                      json={"kind":"insert_segment","revision":self.store.read(self.pid)["revision"],"insertion":plan})
        return result

    def job(self, anchor, side, **values):
        r = self.start(anchor, side, **values)
        self.assertEqual(r.status_code,201,r.json)
        jid = r.json["id"]
        folder = self.store.root / "runs" / jid
        meta = json.loads((folder/"input.json").read_text("utf8"))
        raw = {"contextId":meta["contextId"], "script":"铜怀表轻轻摆动。", "shots":[
            {"title":name,"visual":"怀表微动","camera":"特写","line":line,"duration":duration,"prompt":"铜怀表缓慢摇动。",
             "images":[1] if meta["assets"] else []} for name,line,duration in (("表盘","",2),("抬头","出发。",4))]}
        return jid,folder,meta,raw

    def ready(self, jid, folder, raw):
        wan_tool.atomic_json(folder/"result.json",raw)
        row = next(j for j in self.client.get(self.api).json if j["id"]==jid)
        self.assertEqual(row["status"],"ready",row["message"])
        return json.loads(row["result"])

    def adopt(self,jid,draft):
        return self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers,json={"sourceDigest":draft["sourceDigest"]})

    def catalog(self, count):
        ids = []
        with self.store.db(write=True) as db:
            for i in range(count):
                category, prefix = (("character", "同事"), ("scene", "厅堂"), ("prop", "花灯"))[i % 3]
                aid = uid()
                file = f"media/{aid}.png"
                Image.new("RGB", (72, 72), (15+10*i, 220-8*i, 30+9*i)).save(self.store.asset(file))
                add_asset(db, aid, dict(name=f"{prefix}{i+1:02}", category=category, prompt=f"{prefix}的外观"), file, "测试")
                ids.append(aid)
        return ids

    def test_many_images_are_seen_assigned_and_rendered_in_one_segment(self):
        ids = self.catalog(20)
        jid, folder, meta, raw = self.job(self.old[0]["id"], "before", duration=2, assetIds=ids)
        message, = visual_turns("/studio-task", prompt_attachments(folder, True))
        context = json.loads(message[1]["resource"]["text"])
        self.assertEqual([a["id"] for a in context["assets"]], ids)
        self.assertEqual(context["assetSheets"], [[i, i+1] for i in range(1,21,2)])
        self.assertEqual(len(message[2:]), 10)
        for numbers, part in zip(context["assetSheets"], message[2:]):
            with Image.open(BytesIO(base64.b64decode(part["data"]))) as sheet:
                for col, n in enumerate(numbers):
                    pixel = sheet.getpixel((sheet.width*(2*col+1)//4, sheet.height//2))
                    color = (15+10*(n-1), 220-8*(n-1), 30+9*(n-1))
                    self.assertLess(max(abs(a-b) for a,b in zip(pixel,color)), 8)

        names = [a["name"] for a in meta["assets"]]
        raw["script"] = "、".join(names) + "依次进入画面。"
        # A two-second insertion with a crowded group shot, followed by a one-second cut.
        first = [20, *range(1,12)]
        second = [*range(12,20), 1]
        for shot, numbers in zip(raw["shots"], (first, second)):
            shot.update(duration=1, images=numbers, prompt="、".join(names[n-1] for n in numbers) + "同框。")
        raw["shots"][1]["visual"] = "拉近[图12]。"
        raw["shots"][1]["images"].remove(19)
        wan_tool.atomic_json(folder/"result.json", raw)
        self.agent.sync(self.store.job(jid))
        self.assertIn("分镜尚未引用图19", self.store.job(jid)["message"])
        raw["shots"][1]["images"].insert(-1,19)
        raw["script"] = raw["script"].replace(names[-1],"")
        wan_tool.atomic_json(folder/"result.json", raw)
        self.agent.sync(self.store.job(jid))
        self.assertIn("剧本尚未写入图20", self.store.job(jid)["message"])
        raw["script"] += names[-1]+"入场。"
        draft = self.ready(jid, folder, raw)
        self.assertEqual(draft["shots"][1]["visual"], "拉近[图1]。")
        self.assertEqual(len(draft["assetLabels"]), 20)
        project = self.adopt(jid,draft).json
        shots = project["shots"][:2]
        self.assertEqual(project["segments"][0], dict(number=1,duration=2,shotIds=[s["id"] for s in shots]))
        for shot, numbers in zip(shots, (first, second)):
            self.assertEqual(shot["assetIds"], [ids[n-1] for n in numbers])
        project = self.store.read(self.pid)
        spec, refs, _ = self.agent.prepare(project,"segment",shots[1]["id"])
        video = self.store.root/"video-test"
        video.mkdir()
        self.agent.write_inputs(video,spec,refs)
        with patch.object(wan_tool, "remote", return_value={"output":{"task_id":"local-test"}}) as remote:
            for _ in range(2):
                self.assertEqual(wan_tool.submit_once(video, "test", spec), "local-test")
            remote.assert_called_once()
            payload = remote.call_args.args[2]
        data = payload["input"]
        self.assertEqual(payload["parameters"]["duration"], 2)
        self.assertEqual(len(data["media"]),10)
        self.assertIn("拉近[图13]", data["prompt"])
        for i, label in enumerate(spec["referenceLabels"], 1):
            self.assertIn(f"#{i} {label}",data["prompt"])
        for i, image in enumerate(data["media"], 1):
            self.assertEqual(base64.b64decode(image["url"].split(",")[1]), (video/f"board-assets-{i}.jpg").read_bytes())
        # Editing the crowded shot still sends every picture with its current local number.
        edit, refs, _ = self.agent.prepare(project, "prompt", shots[0]["id"])
        prompt = self.store.root/"prompt-test"
        prompt.mkdir()
        self.agent.write_inputs(prompt,edit,refs)
        info = json.loads(prompt_attachments(prompt,True)[0]["resource"]["text"])
        self.assertEqual([n for page in info["assetSheets"] for n in page], list(range(1,13)))

    def test_import_between_legacy_segments_preserves_versions_and_repeated_import_is_idempotent(self):
        version = {"id":uid(),"file":"media/"+uid()+".mp4","source":"本地导入"}
        self.store.update(self.pid,lambda p:p["shots"][0].update(takes=[version],selected=version["id"]))
        original = self.store.read(self.pid)
        jid,folder,meta,raw = self.job(self.old[1]["id"],"after")
        self.assertEqual([r["title"] for r in meta["adjacent"]["previous"]], ["门内","门外"])
        self.assertEqual([r["title"] for r in meta["adjacent"]["next"]], ["街角"])
        self.assertEqual(meta["insertNumber"],2)
        self.assertFalse((folder/"wan_tool.py").exists())
        draft = self.ready(jid,folder,raw)
        self.assertEqual(self.store.read(self.pid),original)
        # Work elsewhere in the project remains editable while this proposal is pending.
        self.store.update(self.pid,lambda p:p["shots"][-1].update(prompt="其他片段的新提示词"))
        response = self.adopt(jid,draft)
        self.assertEqual(response.status_code,200,response.json)
        project = response.json
        self.assertEqual(project["id"],self.pid)
        self.assertEqual(project["script"],original["script"])
        self.assertEqual(len(self.store.list_projects()),1)
        self.assertEqual([s["title"] for s in project["shots"]],["门内","门外","表盘","抬头","街角","车站"])
        self.assertEqual([g["duration"] for g in project["segments"]],[29,6,8,24])
        self.assertEqual(project["shots"][0]["selected"],version["id"])
        self.assertEqual(project["shots"][0]["takes"],[version])
        self.assertEqual(project["shots"][-1]["prompt"],"其他片段的新提示词")
        new_ids=[s["id"] for s in draft["shots"]]
        self.assertEqual(project["segments"][1]["shotIds"],new_ids)
        self.assertEqual(self.agent.prepare(self.store.read(self.pid),"segment",new_ids[1])[0]["duration"],6)
        again=self.adopt(jid,draft)
        self.assertEqual(again.status_code,200)
        self.assertEqual(again.json["revision"],project["revision"])
        self.assertEqual([s["id"] for s in again.json["shots"]],[s["id"] for s in project["shots"]])

    def test_ends_empty_board_and_overlapping_drafts(self):
        self.store.update(self.pid,lambda p:p.update(shots=[]))
        j,f,m,r=self.job(None,"after")
        j2,f2,_,r2=self.job(None,"after")
        self.assertEqual(m["adjacent"],{"previous":[],"next":[]})
        draft=self.ready(j,f,r)
        other=self.ready(j2,f2,r2)
        first=self.adopt(j,draft).json["segments"][0]["shotIds"]
        self.assertEqual(self.adopt(j2,other).status_code,409)
        for side in ("before","after"):
            j,f,m,r=self.job(first[0],side)
            self.assertEqual(bool(m["adjacent"]["next"]),side=="before")
            draft=self.ready(j,f,r)
            project=self.adopt(j,draft).json
            edge=project["segments"][0 if side=="before" else -1]
            self.assertEqual(edge["shotIds"],[s["id"] for s in draft["shots"]])
        self.assertEqual([g["duration"] for g in project["segments"]],[6,6,6])

    def test_invalid_or_stale_proposals_never_change_project(self):
        sid=self.old[2]["id"]
        for duration in (1,31,3.5,True):
            self.assertEqual(self.start(sid,"before",duration=duration).status_code,400)
        self.assertEqual(self.start(uid(),"after").status_code,409)
        jid,folder,meta,raw=self.job(sid,"before")
        first=self.ready(jid,folder,raw)
        raw["shots"][1]["prompt"]=""
        wan_tool.atomic_json(folder/"result.json",raw)
        self.assertEqual(self.adopt(jid,first).status_code,409)
        self.assertEqual(self.store.job(jid)["status"],"paused")
        raw["shots"][1]["prompt"]="修订后的表针细节"
        raw["shots"][1]["duration"]=5
        wan_tool.atomic_json(folder/"result.json",raw)
        self.assertEqual(self.adopt(jid,first).status_code,409)
        raw["shots"][1]["duration"]=4
        updated=self.ready(jid,folder,raw)
        self.assertEqual(self.adopt(jid,first).status_code,409)
        self.store.update(self.pid,lambda p:p["shots"][2].update(line="相邻动作的台词已改"))
        self.assertEqual(self.adopt(jid,updated).status_code,409)
        self.client.delete(f"/api/projects/{self.pid}/shots/{sid}",headers=self.headers,json={})
        self.assertEqual(self.adopt(jid,updated).status_code,409)
        self.assertEqual(len(self.store.read(self.pid)["shots"]),3)

    def add_neighbor_videos(self):
        for i,color in ((1,"red"),(2,"blue")):
            take_id=uid()
            key="media/"+take_id+".mp4"
            export.command([export.ffmpeg(),"-loglevel","error","-f","lavfi","-i",f"color={color}:s=64x64:r=12:d=1",
                            "-c:v","libx264",str(self.store.asset(key))])
            self.old[i].update(selected=take_id,takes=[{"id":take_id,"file":key,"prompt":color+"版原词"}])
        self.store.update(self.pid,lambda p:p.update(shots=self.old))

    @unittest.skipUnless(export.ffmpeg(),"需要 FFmpeg")
    def test_assets_and_both_actual_cut_frames_reach_ai_and_assets_survive_import(self):
        aid=uid()
        image="media/"+aid+".png"
        Image.new("RGB",(48,48),"green").save(self.store.asset(image))
        with self.store.db(write=True) as db:
            add_asset(db,aid,dict(name="铜怀表",category="prop",prompt="铜质表盘"),image,"测试")
        self.add_neighbor_videos()
        jid,folder,meta,raw=self.job(self.old[2]["id"],"before",assetIds=[aid])
        context,asset,tail,head=prompt_attachments(folder,True)
        view=json.loads(context["resource"]["text"])
        self.assertEqual(view["referenceLabels"],["道具「铜怀表」"])
        self.assertEqual(view["adjacent"]["previous"][-1]["prompt"],"red版原词")
        self.assertEqual(view["adjacent"]["next"][0]["prompt"],"blue版原词")
        self.assertEqual(base64.b64decode(asset["data"]),self.store.asset(image).read_bytes())
        for part,channel in ((tail,0),(head,2)):
            with Image.open(BytesIO(base64.b64decode(part["data"]))) as frame:
                rgb=frame.convert("RGB").resize((1,1)).getpixel((0,0))
                self.assertGreater(rgb[channel],max(rgb[(channel+1)%3],rgb[(channel+2)%3])+100)
        self.assertEqual(self.client.delete("/api/assets/"+aid,headers=self.headers).status_code,409)
        self.client.patch("/api/assets/"+aid,headers=self.headers,json={"archived":True})
        draft=self.ready(jid,folder,raw)
        project=self.adopt(jid,draft).json
        self.assertEqual(project["segments"][1]["shotIds"],[s["id"] for s in draft["shots"]])
        self.assertTrue(all(s["assetIds"]==[aid] for s in project["shots"][2:4]))

    @unittest.skipUnless(export.ffmpeg(),"需要 FFmpeg")
    def test_many_images_keep_both_cut_frames_in_planning_and_matched_generation(self):
        self.add_neighbor_videos()
        ids = self.catalog(20)
        jid, folder, meta, raw = self.job(self.old[2]["id"], "before", assetIds=ids)
        turns = visual_turns("/studio-task", prompt_attachments(folder,True))
        self.assertEqual([sum(b["type"]=="image" for b in t) for t in turns], [2,10])
        frames = [(folder/f"{side}-frame.jpg").read_bytes() for side in ("previous","next")]
        self.assertEqual([base64.b64decode(b["data"]) for b in turns[0][1:]], frames)
        self.assertIn("前镜尾帧、后镜首帧",turns[0][0]["text"])
        self.assertEqual([base64.b64decode(b["data"]) for b in turns[1][2:]],
                         [(folder/f"board-assets-{n}.jpg").read_bytes() for n in range(1,11)])
        raw["script"] = "、".join(a["name"] for a in meta["assets"]) + "出场。"
        for i, shot in enumerate(raw["shots"]):
            shot.update(prompt=raw["script"], images=list(range(1+i*10, 11+i*10)))
        project = self.adopt(jid,self.ready(jid,folder,raw)).json
        choice = {side:{k:f[k] for k in ("shot","take")} for side,f in meta["frameNeighbors"].items()}
        spec, refs, _ = self.agent.prepare(project,"segment",project["segments"][1]["shotIds"][0],match_frames=choice)
        video = self.store.root/"matched-test"
        video.mkdir()
        self.agent.write_inputs(video,spec,refs)
        data = wan_tool.payload(video,spec)["input"]
        self.assertLessEqual(len(data["media"]),10)
        self.assertEqual(len(data["media"]),len(spec["assetSheets"])+2)
        self.assertEqual([n for page in spec["assetSheets"] for n in page],list(range(1,21)))
        self.assertEqual([base64.b64decode(b["url"].split(",")[1]) for b in data["media"][-2:]],frames)
        self.assertIn("#20 "+spec["referenceLabels"][-1],data["prompt"])
