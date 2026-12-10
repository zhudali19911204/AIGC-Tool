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
from studio import image_tool, staging, vision, wan_tool
from studio.store import new_project, new_shot


def fixture_report(spec):
    return {"contextId":spec["contextId"], "rows":[
        {"shot":s["id"], "scene":a, "views":["base"], "missing":[], "reason":"参考图能看到落点和运镜经过的地面。"}
        for s in spec["checkShots"] for a in s["scenes"]]}


def finish_camera_check(agent, jid, edit=None):
    folder = agent.store.root / "runs" / jid
    spec = json.loads((folder / "input.json").read_text("utf8"))
    assert spec["kind"] == "scene_check"
    out = fixture_report(spec)
    if edit:
        edit(out)
    wan_tool.atomic_json(folder / "result.json", out)
    agent.sync(agent.store.job(jid))
    return agent.store.job(jid)


def photo(color):
    buffer = io.BytesIO()
    Image.new("RGB", (72,48), color).save(buffer, "PNG")
    return buffer.getvalue()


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

    def mark(self, sid, scope, marks):
        return self.client.put(self.path+f"/shots/{sid}/blocking", headers=self.headers, json={
            "scene":self.scene["id"],"view":"base","scope":scope,"marks":marks,"revision":self.store.read(self.pid)["revision"]})

    def test_default_generation_keeps_images_and_blocking_without_camera_check(self):
        mark = dict(character=self.person["id"], x=.28, y=.72, facing="向右", anchor="黄线内侧")
        self.assertEqual(self.mark(self.a, "segment", [mark]).status_code, 200)
        with patch.object(staging, "first_unchecked", side_effect=AssertionError("unexpected camera check")):
            for kind in ("segment", "video", "rough"):
                with self.subTest(kind=kind):
                    options = {"shotNotes":"运镜再慢一点"} if kind == "video" else {}
                    result = self.job(kind, self.b, **options)
                    self.assertEqual(result.status_code, 201, result.json)
                    self.assertEqual(result.json["kind"], kind)
                    folder = self.folder(result.json["id"])
                    spec = json.loads((folder/"input.json").read_text("utf8"))
                    self.assertFalse(spec["checkCamera"])
                    sent = wan_tool.payload(folder, spec)["input"]
                    images = [base64.b64decode(m["url"].split(",")[1]) for m in sent["media"]]
                    self.assertCountEqual(images, [self.store.asset(a["file"]).read_bytes() for a in (self.scene, self.person)])
                    for text in ("小林", "黄线内侧", "28%、72%", "向右"):
                        self.assertIn(text, sent["prompt"])
                    if kind == "video":
                        self.assertIn(options["shotNotes"], sent["prompt"])
                    self.assertNotIn("已确认的视野", sent["prompt"])
        self.assertEqual(self.store.read(self.pid)["stageState"][self.b]["status"], "unchecked")
        self.assertFalse(any(j["kind"]=="scene_check" for j in self.store.jobs(self.pid)))
        self.assertEqual(self.job("video", checkCamera="false").status_code, 400)

    def test_marker_defaults_override_persistence_and_final_wan_input(self):
        m=dict(character=self.person["id"],x=.28,y=.72,end={"x":.6,"y":.8},facing="向右",anchor="黄线内侧")
        self.assertEqual(self.mark(self.a,"segment",[m]).status_code,200)
        override=dict(m,x=.6)
        self.assertEqual(self.mark(self.b,"shot",[override]).json["stageState"][self.b]["marks"][0]["x"],.6)
        self.mark(self.a,"segment",[dict(m,x=.31)])
        self.assertEqual(self.store.read(self.pid)["stageState"][self.b]["marks"][0]["x"],.6)
        self.assertEqual(self.mark(self.b,"inherit",[]).json["stageState"][self.b]["marks"][0]["x"],.31)
        for invalid in [dict(m,y=1.5),dict(m,character="other"),dict(m,end={"x":.5,"y":False})]:
            self.assertEqual(self.mark(self.a,"shot",[invalid]).status_code,400)
        first=self.job("segment",checkCamera=True).json
        self.assertEqual(first["kind"],"scene_check")
        self.assertEqual(self.job("segment",checkCamera=True).json["id"],first["id"])
        folder=self.folder(first["id"])
        self.assertFalse((folder/"wan_tool.py").exists())
        parts=vision.prompt_attachments(folder,True)
        self.assertEqual(base64.b64decode(parts[1]["data"]),self.store.asset(self.scene["file"]).read_bytes())
        context=json.loads(parts[0]["resource"]["text"])
        self.assertIn("回望",context["script"])
        self.assertEqual(context["checkShots"][1]["marks"][0]["anchor"],"黄线内侧")
        finish_camera_check(self.agent,first["id"])
        second=self.job("segment",checkCamera=True).json
        self.assertEqual(second["kind"],"segment")
        folder=self.folder(second["id"]); spec=json.loads((folder/"input.json").read_text("utf8"))
        sent=wan_tool.payload(folder,spec)["input"]
        self.assertEqual(len(sent["media"]),2)
        for text in ("[0–3秒]","[3–5秒]","31%、72%","60%、80%","小林","黄线内侧","原始机位","已确认的视野"):
            self.assertIn(text,sent["prompt"])
        self.mark(self.b,"shot",[override])
        self.assertEqual(self.job("video",self.b,checkCamera=True).json["kind"],"scene_check")
        reopened=create_app(self.store.root).extensions["studio"][0].read(self.pid)
        self.assertEqual(reopened["stageState"][self.b]["marks"][0]["x"],.6)

    def test_checked_generation_with_missing_view_and_reuse_after_confirmation(self):
        jid=self.job("segment",checkCamera=True).json["id"]
        def missing(doc):
            doc["rows"][1].update(views=[],missing=["库外回望"],reason="门背面及库外地面没有出现在场景原图。")
        self.assertEqual(finish_camera_check(self.agent,jid,missing)["status"],"done")
        stopped=self.job("segment",checkCamera=True)
        self.assertEqual((stopped.status_code,stopped.json["stageShot"]),(422,self.b))
        self.assertEqual(self.job("video",self.b,checkCamera=True).status_code,422)
        self.assertEqual(self.job("video",self.a,checkCamera=True).json["kind"],"video")
        for kind in ("video","segment","rough"):
            with self.subTest(direct_after_gap=kind):
                result=self.job(kind,self.b,checkCamera=False)
                self.assertEqual(result.status_code,201,result.json)
                self.assertEqual(result.json["kind"],kind)
        self.assertEqual(sum(j["kind"]=="scene_check" for j in self.store.jobs(self.pid)),1)
        image=self.job("scene_view",self.b,sceneView={"name":"库外回望","scene":self.scene["id"],"notes":"门外只有水泥地"}).json
        folder=self.folder(image["id"]); spec=json.loads((folder/"input.json").read_text("utf8"))
        content=image_tool.payload(spec,folder)["input"]["messages"][0]["content"]
        self.assertIn("水泥地",content[-1]["text"])
        self.assertEqual(base64.b64decode(content[0]["image"].split(",")[1]),self.store.asset(self.scene["file"]).read_bytes())
        picture=photo("pink"); (folder/"asset.png").write_bytes(picture)
        wan_tool.atomic_json(folder/"result.json",{"model":image_tool.MODEL})
        self.agent.sync(self.store.job(image["id"]))
        self.assertEqual(self.store.read(self.pid)["shotAssets"][self.scene["id"]]["views"],[])
        preview="/api/jobs/"+image["id"]+"/scene-preview"
        with self.client.get(preview) as response:
            self.assertEqual(response.data,picture)
        adopt=preview.replace("scene-preview","adopt")
        self.assertEqual(self.client.post(adopt,headers=self.headers,json={"sourceDigest":"old"}).status_code,409)
        sig=json.loads(self.store.job(image["id"])["result"])["sourceDigest"]
        for _ in range(2):
            response=self.client.post(adopt,headers=self.headers,json={"sourceDigest":sig})
            self.assertEqual(response.status_code,200,response.json)
            self.assertEqual(len(response.json["shotAssets"][self.scene["id"]]["views"]),1)
        review=self.job("video",self.b,checkCamera=True).json
        self.assertEqual(review["kind"],"scene_check")
        spec=json.loads((self.folder(review["id"])/"input.json").read_text("utf8"))
        self.assertEqual(len(spec["catalog"]),2)
        finish_camera_check(self.agent,review["id"],lambda d:d["rows"][1].update(views=[image["id"]]))
        vid=self.job("video",self.b).json
        folder=self.folder(vid["id"]); spec=json.loads((folder/"input.json").read_text("utf8"))
        sent=wan_tool.payload(folder,spec)["input"]
        self.assertIn("库外回望",sent["prompt"])
        self.assertEqual(base64.b64decode(sent["media"][-1]["url"].split(",")[1]),picture)
        self.assertEqual(self.client.get("/api/assets").json[-1]["views"][0]["id"],image["id"])

    def test_unreliable_report_stays_blocked_and_older_report_cannot_overwrite(self):
        jid=self.job("scene_check").json["id"]
        for edit in [lambda d:d["rows"].pop(),lambda d:d["rows"][1].update(views=["unknown"]),lambda d:d.update(contextId="stale")]:
            self.assertEqual(finish_camera_check(self.agent,jid,edit)["status"],"paused")
            self.assertEqual(self.store.read(self.pid)["stageState"][self.a]["status"],"unchecked")
        self.client.patch(self.path+"/shots/"+self.a,headers=self.headers,json={"camera":"贴着吊机环绕"})
        self.assertEqual(finish_camera_check(self.agent,jid)["status"],"closed")
        self.assertEqual(self.job("segment",checkCamera=True).json["kind"],"scene_check")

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

    def test_shared_scene_new_angle_during_video_preparation_invalidates_approval(self):
        other = new_project({"name":"第二部影片"})
        shot = new_shot({"title":"机库"})
        shot["assetIds"] = [self.scene["id"]]
        other["shots"] = [shot]
        with self.store.db(write=True) as db:
            self.store.put(db,other)
        finish_camera_check(self.agent,self.job("scene_check").json["id"])
        revision=self.store.read(self.pid)["revision"]
        write_run=self.agent.write_run

        def add_view(*args):
            write_run(*args)
            path=f"/api/projects/{other['id']}/shots/{shot['id']}/scene-views"
            with self.app.test_client() as second_window:
                response=second_window.post(path,headers=self.headers,data={"scene":self.scene["id"],
                    "revision":str(other["revision"]),"name":"门外","file":(io.BytesIO(photo("green")),"outer.png")})
                self.assertEqual(response.status_code,201,response.json)

        with patch.object(self.agent,"write_run",side_effect=add_view):
            self.assertEqual(self.job("video",self.a,checkCamera=True).status_code,409)
        self.assertEqual(self.store.read(self.pid)["revision"],revision)
        self.assertFalse(any(j["kind"]=="video" for j in self.store.jobs(self.pid)))
        self.assertEqual(self.job("segment",checkCamera=True).json["kind"],"scene_check")
