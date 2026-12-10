import base64
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from app import create_app
from studio import continuity, image_tool, staging, vision, wan_tool
from studio.store import new_project, new_shot


COLORS = [(30 + i * 18, 60 + (i % 3) * 55, 180 - i * 14) for i in range(9)]


def grid_photo():
    out = io.BytesIO()
    with Image.new("RGB", (77, 50)) as img:
        for i, color in enumerate(COLORS):
            y, x = divmod(i, 3)
            img.paste(color, (x*77//3, y*50//3, (x+1)*77//3, (y+1)*50//3))
        img.save(out, "PNG")
    return out.getvalue()


def photo(color):
    buffer = io.BytesIO()
    Image.new("RGB", (72,48), color).save(buffer, "PNG")
    return buffer.getvalue()


def write_blocking_draft(folder, spec):
    rows = [{"id":row["id"], "prompt":"、".join(row["characters"])+"从标记的脚下落点开始动作。"}
            for row in spec["blockingTimeline"] if row["guides"]]
    wan_tool.atomic_json(folder/"blocking-prompt.json", dict(contextId=spec["contextId"], shots=rows))


class StagingTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.app = create_app(area.name)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        self.headers = {"X-Studio-Token":re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]}
        self.pid = self.store.list_projects()[0]["id"]
        self.path = "/api/projects/" + self.pid
        def asset(name, category, color):
            return self.client.post("/api/assets", headers=self.headers, data=dict(name=name, category=category,
                file=(io.BytesIO(photo(color)), "ref.png"))).json
        self.scene = asset("A1 机库", "scene", "brown")
        self.person = asset("小林", "character", "blue")
        a = new_shot(dict(title="吊钩下降", camera="从库内面朝大门", visual="小林站在黄线内", duration=3))
        b = new_shot(dict(title="走出机库", camera="跟随人物穿过大门转身回望", visual="小林在门外回头", duration=2))
        a["assetIds"], b["assetIds"] = [self.scene["id"],self.person["id"]], [self.person["id"]]
        self.store.update(self.pid, lambda p:p.update(shots=[a,b], script="小林从吊机旁走到门外，回望机库。"))
        self.a, self.b = a["id"], b["id"]
        for method in ("require_ready","launch"):
            mock = patch.object(self.agent, method); mock.start(); self.addCleanup(mock.stop)

    def job(self, kind, sid=None, **extra):
        target = None if kind == "rough" else sid or self.a
        return self.client.post(self.path+"/jobs", headers=self.headers, json=dict(kind=kind,shot=target,**extra))

    def folder(self,jid):
        return self.store.root/"runs"/jid

    def mark(self, sid, scope, marks, **options):
        body = {"scene":self.scene["id"], "scope":scope, "marks":marks, "revision":self.store.read(self.pid)["revision"]}
        return self.client.put(self.path+f"/shots/{sid}/blocking", headers=self.headers, json={**body, **options})

    def grid(self, mode="sheet", images=(), ids=(), **override):
        project = self.store.read(self.pid)
        scene = project["shotAssets"][self.scene["id"]]
        data = dict(scene=scene["id"], grid=scene.get("grid", {}).get("id", ""), revision=str(project["revision"]), mode=mode)
        data.update(override)
        if images:
            data["images"] = [(io.BytesIO(raw), f"camera-{n}.png") for n, raw in enumerate(images)]
        if ids:
            data["assetIds"] = ids
        return self.client.put(self.path+f"/shots/{self.a}/scene-grid", headers=self.headers, data=data)

    def test_generation_is_direct_and_keeps_staging(self):
        mark = dict(character=self.person["id"], x=.28, y=.72, facing="向右", anchor="黄线内侧", end={"x":.6,"y":.8})
        self.assertEqual(self.mark(self.a, "segment", [mark]).status_code, 200)
        self.mark(self.b, "shot", [dict(mark, x=.6)])
        self.assertEqual(self.store.read(self.pid)["stageState"][self.b]["marks"][0]["x"], .6)
        self.assertEqual(self.mark(self.b,"inherit",[]).json["stageState"][self.b]["marks"][0]["x"], .28)
        self.assertEqual(self.mark(self.b,"shot",[dict(mark,y=1.5)]).status_code,400)
        for kind in ("video", "segment", "rough"):
            job = self.job(kind, self.b, checkCamera=True)
            self.assertEqual((job.status_code, job.json["kind"]), (201,kind))
            folder = self.folder(job.json["id"])
            spec = json.loads((folder/"input.json").read_text("utf8"))
            self.assertNotIn("checkCamera", spec)
            write_blocking_draft(folder,spec)
            src = wan_tool.payload(folder, spec)["input"]
            for phrase in ("黄线内侧","28%、72%","60%、80%","小林"):
                self.assertIn(phrase, src["prompt"])
            refs = [base64.b64decode(m["url"].split(",")[1]) for m in src["media"]]
            self.assertCountEqual(refs[:-1], [self.store.asset(a["file"]).read_bytes() for a in (self.scene, self.person)])
            self.assertEqual(len(spec["blockingGuides"]),1)
            self.assertEqual(refs[-1],(folder/spec["refs"][-1]).read_bytes())
        self.assertEqual(self.job("scene_check").status_code, 410)
        self.assertFalse(any(j["kind"]=="scene_check" for j in self.store.jobs(self.pid)))

    def test_blocking_uses_scene_original_with_a_different_shooting_angle(self):
        aid = self.scene["id"]
        grid = self.grid(images=[grid_photo()]).json["shotAssets"][aid]["grid"]
        cell = grid["cells"][3]
        self.client.put(self.path+f"/shots/{self.b}/scene-angle", headers=self.headers,
                        json={"scene":aid,"grid":grid["id"],"cell":cell["id"]})
        mark = {"character":self.person["id"], "x":.23, "y":.66}
        old_key = aid + "/" + cell["id"]
        self.store.update(self.pid, lambda p:p["shots"][1].update(
            shotBlocking={old_key:[dict(mark,x=.95,anchor="旧机位坐标",facing="向左")]}))
        self.assertEqual(self.mark(self.b,"shot",[mark],view=cell["id"]).status_code,409)
        p = self.mark(self.a,"segment",[mark],view="base").json
        signature = continuity.shot_signature([], p, p["shots"][1], None)
        p = self.mark(self.b,"shot",[dict(mark,x=.34)]).json
        self.assertNotEqual(signature,continuity.shot_signature([], p, p["shots"][1], None))
        self.assertEqual(p["shots"][1]["shotBlocking"][old_key][0]["x"],.95)
        for kind in ("video","segment","prompt","optimize_segment"):
            result = self.job(kind,self.b)
            self.assertEqual(result.status_code,201,result.json)
            folder = self.folder(result.json["id"])
            spec = json.loads((folder/"input.json").read_text("utf8"))
            guide = spec["sceneDirection"]
            self.assertIn("第4格",guide)
            self.assertIn("34%、66%",guide)
            self.assertNotIn("旧机位坐标",guide)
            self.assertNotIn("面向镜头",guide)
            if kind in ("video","segment"):
                write_blocking_draft(folder,spec)
                sent = wan_tool.payload(folder,spec)["input"]
                self.assertIn(guide,sent["prompt"])
                self.assertIn(self.store.asset(self.scene["file"]).read_bytes(),
                              [base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]])
        self.grid("remove")
        reopened = create_app(self.store.root).extensions["studio"][0].read(self.pid)
        self.assertEqual([(m["view"],m["x"]) for m in reopened["stageState"][self.b]["marks"]],[("base",.34)])

    def test_uploaded_shot_reference_binds_placement_to_that_image(self):
        self.store.update(self.pid,lambda p:p["shots"][0].update(assetIds=[self.person["id"]]))
        def upload(color):
            res = self.client.post(self.path+"/upload",headers=self.headers,data={
                "kind":"reference","shot":self.a,"file":(io.BytesIO(photo(color)),"room.png")})
            self.assertEqual(res.status_code,200,res.json)
            return res.json["shots"][0]["reference"]
        first = upload("teal")
        mark = {"character":self.person["id"],"x":.46,"y":.8}
        self.assertEqual(self.mark(self.a,"segment",[mark],scene=first).status_code,400)
        result = self.mark(self.a,"shot",[mark],scene=first)
        self.assertEqual(result.status_code,200,result.json)
        self.assertNotIn(self.b,result.json["stageState"])
        for kind in ("video","segment"):
            job = self.job(kind)
            self.assertEqual(job.status_code,201,job.json)
            folder = self.folder(job.json["id"])
            spec = json.loads((folder/"input.json").read_text("utf8"))
            write_blocking_draft(folder,spec)
            sent = wan_tool.payload(folder,spec)["input"]
            self.assertIn("吊钩下降 · 站位原图",sent["prompt"])
            self.assertIn("46%、80%",sent["prompt"])
            self.assertCountEqual([base64.b64decode(m["url"].split(",")[1]) for m in sent["media"][:-1]],
                                  [self.store.asset(f).read_bytes() for f in (first,self.person["file"])])
        second = upload("ivory")
        self.assertEqual(self.mark(self.a,"shot",[mark],scene=first).status_code,409)
        p = self.store.read(self.pid)
        self.assertFalse(staging.directions(p,p["shots"]))
        self.assertEqual(self.mark(self.a,"shot",[mark],scene=second).status_code,200)

    def test_marked_segment_replaces_stale_blocking_and_supplies_numbered_pixels(self):
        other = self.client.post("/api/assets",headers=self.headers,data=dict(name="女主 柳如烟",category="character",
            file=(io.BytesIO(photo("purple")), "woman.png"))).json
        def place(p):
            p["shots"][0]["assetIds"].append(other["id"])
            p["shots"][0].update(visual="A1 机库[图3]前，小林[图1]和柳如烟[图2]向两侧分开。",
                                 prompt="画面左前方，小林站定。画面右侧，女主 柳如烟走入。", line="小林：过来。")
            p["shots"][1].update(assetIds=[other["id"],self.person["id"]],prompt="柳如烟先走，小林挥手。")
        self.store.update(self.pid,place)
        points = [dict(character=self.person["id"],x=.58,y=.60),dict(character=other["id"],x=.65,y=.79)]
        self.mark(self.a,"segment",points)
        self.mark(self.b,"shot",[])
        result = self.job("segment")
        self.assertEqual(result.status_code,201,result.json)
        folder = self.folder(result.json["id"])
        spec = json.loads((folder/"input.json").read_text("utf8"))
        with self.assertRaisesRegex(ValueError,"blocking-prompt"):
            wan_tool.submit_attempt(folder,"local",spec)
        wan_tool.atomic_json(folder/"blocking-prompt.json",dict(contextId="previous",shots=[]))
        with patch.object(wan_tool,"remote") as remote:
            with self.assertRaisesRegex(ValueError,"contextId"):
                wan_tool.submit_attempt(folder,"local",spec)
            remote.assert_not_called()
        wan_tool.atomic_json(folder/"blocking-prompt.json",dict(contextId=spec["contextId"],shots=[
            {"id":self.a,"prompt":"小林[图1]和女主 柳如烟[图2]在机库通道沿纵深站定。"}]))
        with patch.object(wan_tool,"remote",return_value={"output":{"task_id":"local-shot"}}) as remote:
            self.assertEqual(wan_tool.submit_attempt(folder,"local",spec),"local-shot")
            self.assertEqual(wan_tool.submit_attempt(folder,"local",spec),"local-shot")
            self.assertEqual(remote.call_count,1)
        src = remote.call_args.args[2]["input"]
        draft = json.loads((folder/"submitted-prompt.json").read_text("utf8"))
        self.assertEqual(set(draft["shotPrompts"]),{self.a})
        self.assertEqual(draft["prompt"],src["prompt"])
        for phrase in ("1号圆点对应图2的小林","2号圆点对应图3的女主 柳如烟","两人沿纵向错开","小林：过来。",
                       "图1为场景「A1 机库」","柳如烟先走，小林挥手。"):
            self.assertIn(phrase,src["prompt"])
        for phrase in ("画面左前方","画面右侧","向两侧分开","[图3]","[图1]"):
            self.assertNotIn(phrase,src["prompt"])
        guide, = spec["blockingGuides"]
        self.assertEqual(guide["shots"],[self.a])
        self.assertEqual(spec["blockingTimeline"][1]["guides"],[])
        parts=vision.prompt_attachments(folder,True)
        context=json.loads(parts[0]["resource"]["text"])
        self.assertNotIn("plannedShots",context)
        self.assertNotIn("[图3]",context["blockingTimeline"][0]["visual"])
        self.assertEqual(len(src["media"]),4)
        self.assertEqual(src["media"][-1]["url"].split(",")[1],parts[-1]["data"])
        with Image.open(io.BytesIO(base64.b64decode(parts[-1]["data"]))) as marked:
            for m,expected in zip(points,[(239,109,41),(20,123,186)]):
                pixel = marked.getpixel((round((marked.width-1)*m["x"]),round((marked.height-1)*m["y"])))
                self.assertLess(max(abs(a-b) for a,b in zip(pixel,expected)),10)
        self.assertIn("画面左前方",self.store.read(self.pid)["shots"][0]["prompt"])

    def test_guides_reserve_image_space_for_cut_frames_and_keep_voice_image_bindings(self):
        props = [self.client.post("/api/assets",headers=self.headers,data=dict(name=f"道具{i}",category="prop",
            file=(io.BytesIO(photo(c)),"prop.png"))).json for i,c in enumerate(COLORS[:7])]
        def bind(p):
            p["shots"][0]["assetIds"].extend(a["id"] for a in props)
            p["shots"][1].update(takes=[{"id":self.b,"file":"media/"+self.b+".mp4","source":"本地导入"}],selected=self.b)
        self.store.update(self.pid,bind)
        self.mark(self.a,"shot",[dict(character=self.person["id"],x=.4,y=.7)])
        frame=self.store.asset(self.scene["file"])
        with patch.object(continuity,"cut_frame",return_value=frame):
            result = self.job("video",matchFrames=dict(previous=None,next={"shot":self.b,"take":self.b}))
        self.assertEqual(result.status_code,201,result.json)
        folder=self.folder(result.json["id"])
        spec=json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual(len(spec["refs"]),10)
        self.assertEqual([n for group in spec["assetSheets"] for n in group],list(range(1,11)))
        self.assertEqual(spec["blockingGuides"][0]["image"],10)
        parts=vision.prompt_attachments(folder,True)
        write_blocking_draft(folder,spec)
        spec["voiceCast"]=[dict(voice="local-voice",speaker=self.person["name"],image=2)]
        src=wan_tool.payload(folder,spec,links=["https://example.test/voice.wav"])["input"]
        self.assertIn("素材 #2",src["prompt"])
        self.assertIn("#10 A1 机库 · 人物站位图",src["prompt"])
        pictures=[m for m in src["media"] if m["type"]=="reference_image"]
        self.assertLessEqual(len(pictures),10)
        self.assertEqual([m["url"].split(",")[1] for m in pictures],[p["data"] for p in parts[1:]])
        self.assertEqual(base64.b64decode(pictures[-1]["url"].split(",")[1]),frame.read_bytes())
        self.assertEqual(src["media"][-1]["type"],"reference_audio")

    def test_uploaded_sheet_is_cut_in_order_and_used_by_planning_and_wan(self):
        result = self.grid(images=[grid_photo()])
        self.assertEqual(result.status_code, 200, result.json)
        grid = result.json["shotAssets"][self.scene["id"]]["grid"]
        self.assertEqual([c["number"] for c in grid["cells"]], list(range(1,10)))
        for cell, color in zip(grid["cells"], COLORS):
            with Image.open(self.store.asset(cell["file"])) as tile:
                actual = tile.getpixel((tile.width//2, tile.height//2))
                self.assertTrue(all(abs(a-b)<5 for a,b in zip(actual,color)), (actual,color))
        cell = grid["cells"][6]
        chosen = dict(scene=self.scene["id"], grid=grid["id"], cell=cell["id"], revision=result.json["revision"])
        angle = self.client.put(self.path+f"/shots/{self.b}/scene-angle", headers=self.headers, json=chosen)
        self.assertEqual(angle.status_code,200,angle.json)
        fresh = create_app(self.store.root).extensions["studio"][0].read(self.pid)
        self.assertEqual(fresh["shots"][1]["sceneAngles"][self.scene["id"]], cell["id"])
        self.assertEqual(next(a for a in self.client.get("/api/assets").json if a["id"]==self.scene["id"])["grid"],grid)
        for kind in ("prompt", "optimize", "optimize_segment", "video", "segment"):
            with self.subTest(kind=kind):
                job = self.job(kind,self.b)
                self.assertEqual(job.status_code,201,job.json)
                folder = self.folder(job.json["id"])
                spec = json.loads((folder/"input.json").read_text("utf8"))
                self.assertIn("第7格",spec["sceneDirection"])
                if kind in ("video","segment"):
                    sent = wan_tool.payload(folder, spec)["input"]
                    refs = [base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]]
                    self.assertIn("单幅全屏",sent["prompt"])
                    if kind=="segment":
                        self.assertRegex(sent["prompt"],r"\[0–3秒\][^\n]+选用相符的格子")
                        self.assertRegex(sent["prompt"],r"\[3–5秒\][^\n]+第7格")
                else:
                    parts = vision.prompt_attachments(folder,True)
                    refs = [base64.b64decode(block["data"]) for block in parts if block["type"]=="image"]
                    self.assertIn("第7格",parts[0]["resource"]["text"])
                self.assertCountEqual(refs,[self.store.asset(file).read_bytes() for file in (
                    self.scene["file"],self.person["file"],grid["file"],cell["file"])])

    def test_nine_photos_library_order_and_failure_recovery(self):
        raw = [photo(c) for c in COLORS]
        def scene_from(result):
            self.assertEqual(result.status_code,200,result.json)
            return result.json["shotAssets"][self.scene["id"]]
        first = scene_from(self.grid("photos",raw))["grid"]
        before = self.store.read(self.pid)["revision"]
        reclassify = self.client.patch("/api/assets/"+self.scene["id"],headers=self.headers,json={"category":"prop"})
        self.assertEqual(reclassify.status_code,409)
        for invalid in [self.grid("photos",raw[:-1]), self.grid("photos",[*raw[:-1],b"bad"]), self.grid("asset-photos",ids=[self.scene["id"]]*9)]:
            self.assertEqual(invalid.status_code,400,invalid.json)
        self.assertEqual(self.store.read(self.pid)["revision"],before)
        assets = [self.client.post("/api/assets",headers=self.headers,data=dict(name=str(i),category="scene",
                    file=(io.BytesIO(rgb),"angle.png"))).json for i,rgb in enumerate(raw)]
        ids = [a["id"] for a in reversed(assets)]
        second = scene_from(self.grid("asset-photos",ids=ids))["grid"]
        with Image.open(self.store.asset(second["file"])) as sheet:
            for i, color in enumerate(reversed(COLORS)):
                y,x = divmod(i,3)
                actual = sheet.getpixel(((x*2+1)*sheet.width//6,(y*2+1)*sheet.height//6))
                self.assertTrue(all(abs(a-b)<6 for a,b in zip(actual,color)),(actual,color))
        self.assertFalse(self.store.asset(first["file"]).exists())
        self.assertTrue(all(not self.store.asset(c["file"]).exists() for c in first["cells"]))
        self.assertEqual(self.grid("remove", grid=first["id"]).status_code,409)
        chosen = dict(scene=self.scene["id"],grid=second["id"],cell=first["cells"][0]["id"])
        self.assertEqual(self.client.put(self.path+f"/shots/{self.a}/scene-angle",headers=self.headers,json=chosen).status_code,409)
        linked = scene_from(self.grid("asset-sheet",ids=[self.scene["id"]]))["grid"]
        self.assertEqual(linked["file"],self.scene["file"])
        self.assertEqual(staging.references(self.store.read(self.pid), self.store.read(self.pid)["shots"][0]),[])
        copied = scene_from(self.grid("asset-sheet",ids=ids[:1]))["grid"]
        self.assertNotEqual(copied["file"],assets[-1]["file"])
        self.assertNotIn("grid",scene_from(self.grid("remove")))
        self.assertTrue(self.store.asset(self.scene["file"]).is_file())
        self.assertTrue(all(self.store.asset(a["file"]).is_file() for a in assets))

    def test_grid_is_scoped_to_its_scene_and_survives_the_video_image_limit(self):
        refs = [self.client.post("/api/assets",headers=self.headers,data=dict(name="道具"+str(i),category="prop",
                file=(io.BytesIO(photo(c)), "prop.png"))).json for i,c in enumerate(COLORS[:8])]
        exterior = self.client.post("/api/assets",headers=self.headers,data=dict(name="库外",category="scene",
                file=(io.BytesIO(photo("green")), "exterior.png"))).json
        def bind(p):
            p["shots"][0]["assetIds"].extend(a["id"] for a in refs)
            p["shots"][1]["assetIds"] = [exterior["id"]]
        self.store.update(self.pid,bind)
        grid = self.grid(images=[grid_photo()]).json["shotAssets"][self.scene["id"]]["grid"]
        result = self.job("video",self.a)
        self.assertEqual(result.status_code,201,result.json)
        folder = self.folder(result.json["id"])
        spec = json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual(len(spec["refs"]),11)
        sent = wan_tool.payload(folder,spec)["input"]
        self.assertLessEqual(len(sent["media"]),10)
        self.assertIn("多机位九宫格",sent["prompt"])
        self.assertTrue(any((folder/ref).read_bytes()==self.store.asset(grid["file"]).read_bytes() for ref in spec["refs"]))
        result = self.job("video",self.b)
        spec = json.loads((self.folder(result.json["id"])/"input.json").read_text("utf8"))
        self.assertNotIn("sceneDirection",spec)
        self.assertEqual(spec["referenceLabels"],["场景「库外」"])

    def test_ai_preview_matching_digest_and_shared_scene_conflict(self):
        def draft(expected=""):
            job = self.job("scene_grid",self.b,sceneGrid=dict(scene=self.scene["id"],grid=expected,notes="保留门外黄线"))
            self.assertEqual(job.status_code,201,job.json)
            folder = self.folder(job.json["id"])
            spec = json.loads((folder/"input.json").read_text("utf8"))
            sent = image_tool.payload(spec,folder)["input"]["messages"][0]["content"]
            self.assertIn("保留门外黄线",sent[-1]["text"])
            self.assertIn("三行三列",sent[-1]["text"])
            self.assertEqual(base64.b64decode(sent[0]["image"].split(",")[1]),self.store.asset(self.scene["file"]).read_bytes())
            self.assertNotIn("COMMAND",(folder/".qwen/commands/studio-task.md").read_text("utf8"))
            picture = grid_photo()
            (folder/"asset.png").write_bytes(picture)
            wan_tool.atomic_json(folder/"result.json",{"model":image_tool.MODEL})
            self.agent.sync(self.store.job(job.json["id"]))
            row = self.store.job(job.json["id"])
            self.assertEqual(row["status"],"ready",row["message"])
            url = "/api/jobs/"+row["id"]
            with self.client.get(url+"/scene-preview") as response:
                self.assertEqual(response.data,picture)
            return url+"/adopt", {"sourceDigest":json.loads(row["result"])["sourceDigest"]}

        adopt, digest = draft()
        self.assertNotIn("grid",self.store.read(self.pid)["shotAssets"][self.scene["id"]])
        self.assertEqual(self.client.post(adopt,headers=self.headers,json={"sourceDigest":"old"}).status_code,409)
        result = self.client.post(adopt,headers=self.headers,json=digest)
        self.assertEqual(result.status_code,200,result.json)
        grid = result.json["shotAssets"][self.scene["id"]]["grid"]
        self.assertEqual(len(grid["cells"]),9)
        self.assertEqual(self.client.post(adopt,headers=self.headers,json=digest).json["revision"],result.json["revision"])
        stale, digest = draft(grid["id"])
        replacement = self.grid(images=[photo("purple")]).json["shotAssets"][self.scene["id"]]["grid"]
        self.assertEqual(self.client.post(stale,headers=self.headers,json=digest).status_code,409)
        self.assertEqual(self.store.read(self.pid)["shotAssets"][self.scene["id"]]["grid"],replacement)

    def test_upload_and_source_scene_binding(self):
        def upload(scene, revision):
            return self.client.post(self.path+"/shots/"+self.a+"/scene-views",headers=self.headers,data={
                "scene":scene,"revision":str(revision),"name":"侧面","file":(io.BytesIO(photo("green")),"view.png")})
        rev=self.store.read(self.pid)["revision"]
        self.assertEqual(upload(self.person["id"],rev).status_code,409)
        result=upload(self.scene["id"],rev)
        self.assertEqual(result.status_code,201,result.json)
        self.assertEqual(upload(self.scene["id"],rev).status_code,409)
        view=result.json["shotAssets"][self.scene["id"]]["views"][0]
        spec,refs=staging.image_plan(result.json,self.a,dict(scene=self.scene["id"],source=view["id"],name="吊车上方"))
        self.assertEqual(refs,[self.scene["file"],view["file"]])
        self.store.update(self.pid,lambda p:p.update(shots=[]))
        target=self.store.asset(view["file"])
        unlink=Path.unlink
        def while_open(path, *args, **kwargs):
            if path==target:
                raise PermissionError("preview still open")
            return unlink(path,*args,**kwargs)
        with patch.object(Path,"unlink",while_open):
            self.assertEqual(self.client.delete("/api/assets/"+self.scene["id"],headers=self.headers).status_code,200)
        self.assertTrue(target.exists())
        create_app(self.store.root)
        self.assertFalse(target.exists())

    def test_shared_grid_change_during_video_preparation_invalidates_approval(self):
        other = new_project({"name":"第二部影片"})
        shot = new_shot({"title":"机库"})
        shot["assetIds"] = [self.scene["id"]]
        other["shots"] = [shot]
        with self.store.db(write=True) as db:
            self.store.put(db,other)
        revision=self.store.read(self.pid)["revision"]
        write_run=self.agent.write_run

        def add_grid(*args):
            write_run(*args)
            path=f"/api/projects/{other['id']}/shots/{shot['id']}/scene-grid"
            with self.app.test_client() as second_window:
                response=second_window.put(path,headers=self.headers,data={"scene":self.scene["id"],"grid":"",
                    "revision":str(other["revision"]),"mode":"sheet","images":(io.BytesIO(grid_photo()),"grid.png")})
                self.assertEqual(response.status_code,200,response.json)

        with patch.object(self.agent,"write_run",side_effect=add_grid):
            self.assertEqual(self.job("video",self.a).status_code,409)
        self.assertEqual(self.store.read(self.pid)["revision"],revision)
        self.assertFalse(any(j["kind"]=="video" for j in self.store.jobs(self.pid)))
        current=self.store.read(self.pid)
        shared=self.store.read(other["id"])["shotAssets"][self.scene["id"]]["grid"]
        self.assertEqual(current["shotAssets"][self.scene["id"]]["grid"],shared)
        self.assertEqual(self.job("video",gridVersions={}).status_code,409)
        self.assertEqual(self.job("segment",gridVersions={self.scene["id"]:shared["id"]}).json["kind"],"segment")
