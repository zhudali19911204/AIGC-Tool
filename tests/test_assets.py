import base64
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
from studio import export, image_tool, wan_tool
from studio.chat import Conversation
from studio.store import Problem, preview_image
from studio.vision import board_sheet_groups, prompt_attachments, visual_turns


def png(color=(105, 55, 32)):
    data = BytesIO()
    Image.new("RGB", (40, 60), color).save(data, "PNG")
    return data.getvalue()


class AssetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        html = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)"', html)[1]}
        self.pid = self.store.list_projects()[0]["id"]
        self.project_url = "/api/projects/" + self.pid
        self.shots = self.store.read(self.pid)["shots"]
        self.image = {"name": "阿晴", "category": "character", "prompt": "短发，穿蓝色外套。", "size": "1024*1536"}
        self.download_url = "https://img.example/portrait.png?signature=fixture"
        self.response = {"request_id": "req-image", "output": {"choices": [{"message": {"content": [{"image": self.download_url}]}}]}}

    def upload(self, name="雨巷", category="scene", color=(105, 55, 32)):
        result = self.client.post("/api/assets", headers=self.headers,
            data={"name": name, "category": category, "prompt": "暖色", "file": (BytesIO(png(color)), "输入.png")})
        self.assertEqual(result.status_code, 201, result.json)
        return result.json

    def assign(self, sid, ids, **kw):
        return self.client.patch(f"{self.project_url}/shots/{sid}", headers=self.headers, json={"assetIds": ids, **kw})

    def start(self, kind, **kw):
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch") as launch:
            result = self.client.post(self.project_url + "/jobs", headers=self.headers, json={"kind": kind, **kw})
        self.assertEqual(result.status_code, 201, result.json)
        jid = result.json["id"]
        launch.assert_called_once_with(jid, new=True)
        return jid, self.root / "runs" / jid

    def test_board_sends_ordered_asset_pixels_and_adopts_per_shot_references(self):
        hero = self.upload("女主", "character", "blue")
        scene = self.upload("大厅", "scene", "red")
        prop = self.upload("铜怀表", "prop", "green")
        unused = self.upload("无关素材")
        ids = [scene["id"], hero["id"], prop["id"]]
        source = self.store.read(self.pid)
        jid, folder = self.start("board", boardBrief={"name":"另一部片","brief":"","target":6,"briefAssetIds":ids})
        self.assertEqual(self.store.read(self.pid), source)
        cfg = json.loads((folder/".qwen/settings.json").read_text("utf8"))
        self.assertTrue(cfg["modelProviders"]["openai"][0]["generationConfig"]["modalities"]["image"])
        with self.assertRaisesRegex(Problem, "图片输入"):
            prompt_attachments(folder, False)
        content, *pictures = prompt_attachments(folder, True)
        context = json.loads(content["resource"]["text"])
        self.assertEqual((context["kind"], context["target"], context["brief"]), ("board", 6, ""))
        self.assertEqual(context["referenceLabels"], ["场景「大厅」", "人物「女主」", "道具「铜怀表」"])
        self.assertEqual([a["id"] for a in context["assets"]], ids)
        self.assertNotIn(unused["id"], content["resource"]["text"])
        self.assertEqual([base64.b64decode(b["data"]) for b in pictures],
                         [self.store.asset(a["file"]).read_bytes() for a in (scene, hero, prop)])
        self.assertIn("images", context["taskInstructions"])
        for aid in ids:
            path = "/api/assets/"+aid
            self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 409)
            self.client.patch(path, headers=self.headers, json={"archived":True})
        shots = [{"title":t, "duration":2, "prompt":t, "images":images} for t,images in
                 (("门厅",[1]),("女主进门看铜怀表",[2,1,3]),("片尾",[]))]
        (folder/"result.json").write_text(json.dumps({"script":"女主走入大厅，低头看铜怀表。","shots":shots}), "utf8")
        self.agent.sync(self.store.job(jid))
        job = self.store.job(jid)
        self.assertEqual(job["status"], "ready", job["message"])
        self.assertEqual(json.loads(job["result"])["assetLabels"][hero["id"]], "人物「女主」")
        adopted = self.client.post(f"/api/jobs/{jid}/adopt", headers=self.headers, json={}).json
        self.assertNotEqual(adopted["id"], self.pid)
        self.assertEqual(adopted["briefAssetIds"], ids)
        self.assertEqual([s["assetIds"] for s in adopted["shots"]], [[scene["id"]], [hero["id"],scene["id"],prop["id"]], []])
        self.assertEqual(self.store.read(self.pid), source)
        for s in adopted["shots"]:
            _, refs, _ = self.agent.prepare(adopted, "video", s["id"])
            self.assertEqual(refs, [adopted["shotAssets"][i]["file"] for i in s["assetIds"]])
        segment, refs, _ = self.agent.prepare(adopted, "segment", adopted["shots"][1]["id"])
        self.assertEqual(refs, [a["file"] for a in (scene, hero, prop)])
        self.assertIn("道具「铜怀表」参照图3", segment["prompt"])

    def test_props_can_be_generated_and_existing_assets_reclassified(self):
        image = {"category":"prop", "name":"提灯", "prompt":"黄铜外壳，红色玻璃。", "useStyle":False}
        jid, folder = self.start("image", image=image)
        spec = json.loads((folder/"input.json").read_text("utf8"))
        request = image_tool.payload(spec)
        self.assertEqual(request["parameters"]["size"], "1024*1024")
        self.assertIn("道具资产图《提灯》", request["input"]["messages"][0]["content"][0]["text"])
        (folder/"asset.png").write_bytes(png())
        wan_tool.atomic_json(folder/"result.json", {"request_id":"local-test"})
        generated = next(a for a in self.client.get("/api/assets").json if a["id"] == jid)
        self.assertEqual((generated["category"], generated["voice"]), ("prop", ""))
        imported = self.upload("银钥匙", "scene")
        sid = self.shots[0]["id"]
        self.assertEqual(self.assign(sid, [imported["id"]]).status_code, 200)
        edited = self.client.patch("/api/assets/"+imported["id"], headers=self.headers,
                                   json={"category":"prop","voice":"inapplicable"})
        self.assertEqual(edited.status_code, 200, edited.json)
        self.assertEqual((edited.json["file"], edited.json["voice"]), (imported["file"], ""))
        project = create_app(self.root).extensions["studio"][0].read(self.pid)
        prompt = self.agent.prepare(project,"prompt",sid)[0]
        self.assertIn("道具「银钥匙」", prompt["referenceLabels"])
        self.assertEqual(prompt["promptCharacters"], {})

    def test_saved_brief_assets_archive_copy_clear_and_reopen(self):
        hero = self.upload("主角", "character")["id"]
        url = "/api/assets/"+hero
        saved = self.client.patch(self.project_url, headers=self.headers, json={"briefAssetIds":[hero]}).json
        reopened = create_app(self.root).extensions["studio"][0].read(self.pid)
        self.assertEqual(reopened["briefAssetIds"], [hero])
        self.assertEqual(reopened["shotAssets"][hero]["name"], "主角")
        _, plain = self.start("board", boardBrief={"briefAssetIds":[]})
        manifest = json.loads((plain/"input.json").read_text("utf8"))
        self.assertEqual(manifest["refs"], [])
        self.assertNotIn("assets", manifest)
        self.assertEqual(self.store.read(self.pid)["briefAssetIds"], [hero])
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 409)
        self.client.patch(url, headers=self.headers, json={"archived":True})
        fields = {"name":"副本","briefAssetIds":[hero]}
        self.assertEqual(self.client.post("/api/projects", headers=self.headers, json=fields).status_code, 409)
        copied = self.client.post("/api/projects", headers=self.headers, json={
            **fields,"sourceProject":self.pid,"sourceRevision":saved["revision"]})
        self.assertEqual(copied.status_code, 201)
        self.client.patch(self.project_url, headers=self.headers, json={"briefAssetIds":[]})
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 409)
        self.client.patch("/api/projects/"+copied.json["id"], headers=self.headers, json={"briefAssetIds":[]})
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 200)

    def test_board_rejects_bad_selections_and_can_correct_invalid_shot_numbers(self):
        aid = self.upload()["id"]
        for ids, status in (([aid,aid],400),([aid,None],400),(None,400),([str(i) for i in range(11)],409),(["gone"],409)):
            with self.subTest(ids=ids):
                result = self.client.post(self.project_url+"/jobs", headers=self.headers,
                                          json={"kind":"board","boardBrief":{"briefAssetIds":ids}})
                self.assertEqual(result.status_code,status)
        self.assertFalse(self.store.jobs(self.pid))
        jid, folder = self.start("board", boardBrief={"briefAssetIds":[aid],"target":3})
        for numbers, valid in ((None,False), ([True],False), ([2],False), ([1,1],False), ([1],True)):
            shot = {"prompt":"俯视","duration":3,"images":numbers}
            (folder/"result.json").write_text(json.dumps({"script":"雨巷里的水面映出屋檐。","shots":[shot]}), "utf8")
            self.agent.sync(self.store.job(jid))
            job = self.store.job(jid)
            if valid:
                self.assertEqual(job["status"], "ready", job["message"])
            else:
                self.assertEqual(job["status"], "paused")
                self.assertIn("images", job["message"])
        self.assertEqual(self.client.post(f"/api/jobs/{jid}/close", headers=self.headers, json={}).status_code, 200)
        self.assertEqual(self.client.delete("/api/assets/"+aid, headers=self.headers).status_code, 200)

    def test_brief_with_fifteen_characters_keeps_every_image_and_checks_script_and_shots(self):
        names = ["公司停车场"] + [f"同事{i}" for i in range(1,16)]
        colors = [(20+i*13, 30+i*9, 215-i*11) for i in range(len(names))]
        ids = [self.upload(name, "character" if i else "scene", colors[i])["id"] for i,name in enumerate(names)]
        response = self.client.patch(self.project_url, headers=self.headers, json={"briefAssetIds":ids})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(create_app(self.root).extensions["studio"][0].read(self.pid)["briefAssetIds"], ids)
        too_short = self.client.post(self.project_url+"/jobs", headers=self.headers, json={"kind":"board","boardBrief":{"target":2}})
        self.assertEqual(too_short.status_code, 400)
        self.assertIn("至少 4 秒", too_short.json["error"])
        jid, folder = self.start("board",boardBrief={"target":6})
        turns = visual_turns("/studio-task", prompt_attachments(folder,True))
        self.assertEqual(len(turns),1)
        _, manifest, *blocks = turns[0]
        context = json.loads(manifest["resource"]["text"])
        self.assertEqual([a["id"] for a in context["assets"]],ids)
        groups = context["assetSheets"]
        self.assertEqual([n for group in groups for n in group],list(range(1,17)))
        self.assertEqual(len(groups),len(blocks))
        self.assertLessEqual(len(blocks),10)
        for numbers, block in zip(groups,blocks):
            with Image.open(BytesIO(base64.b64decode(block["data"]))) as sheet:
                # This 16-image brief has two numbered portraits per page.
                for col,n in enumerate(numbers):
                    pixel=sheet.getpixel(((col*2+1)*sheet.width//4,sheet.height//2))
                    self.assertLess(max(abs(a-b) for a,b in zip(pixel,colors[n-1])),8)
        first=list(range(1,10))
        second=[1]+list(range(10,17))
        script="公司停车场的门缓缓打开。"+"".join(name+"举起红包。" for name in names[1:-1])+"最后，小李[图16]展开春联。"
        def finish(text, last):
            wan_tool.atomic_json(folder/"result.json",{"script":text,"shots":[
                {"duration":3,"prompt":"、".join(names[1:9])+"举起红包","images":first},
                {"duration":3,"prompt":"、".join(names[9:])+"展开春联","images":last}]})
            self.agent.sync(self.store.job(jid))
            return self.store.job(jid)
        missing=finish(script,second[:-1])
        self.assertEqual(missing["status"],"paused")
        self.assertIn("图16「同事15」",missing["message"])
        self.assertEqual(self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers).status_code,409)
        missing=finish(script.replace("同事1举起红包。",""),second)
        self.assertIn("剧本尚未写入图2「同事1」",missing["message"])
        crowded=finish(script,list(range(1,17)))
        self.assertIn("每镜最多 10 张",crowded["message"])
        self.assertEqual(finish(script,second)["status"],"ready")
        project=self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers).json
        self.assertEqual(project["script"],script)
        self.assertEqual(project["briefAssetIds"],ids)
        for shot, numbers in zip(project["shots"], (first,second)):
            self.assertEqual(shot["assetIds"],[ids[n-1] for n in numbers])
            _, refs, _=self.agent.prepare(project,"video",shot["id"])
            self.assertEqual(refs,[project["shotAssets"][ids[n-1]]["file"] for n in numbers])

    def test_one_missing_asset_correction_in_the_same_generation(self):
        hero=self.upload("财务小陈","character")
        _,folder=self.start("board",boardBrief={"briefAssetIds":[hero["id"]],"target":3})
        proc=Mock(stdin=StringIO())
        session=Conversation(folder,proc,"",None,False,shot_prompt=True)
        session.phase,session.can_send_images="idle",True
        session.send("/studio-task")
        wan_tool.atomic_json(folder/"result.json",{"script":"众人集合。","shots":[{"duration":3,"prompt":"全景","images":[]}]})
        reply={"result":{"stopReason":"end_turn"}}
        session._response("session/prompt",reply)
        packets=proc.stdin.getvalue().splitlines()
        self.assertEqual(len(packets),2)
        correction=json.loads(packets[-1])["params"]["prompt"]
        self.assertEqual(len(correction),1)
        self.assertIn("图1「财务小陈」",correction[0]["text"])
        session._response("session/prompt",reply)
        self.assertEqual(len(proc.stdin.getvalue().splitlines()),2)
        session.send("/studio-task")
        session.cancel()
        sent_after_cancel=proc.stdin.getvalue()
        session._response("session/prompt",reply)
        self.addCleanup(session.idle_timer.cancel)
        self.assertEqual(proc.stdin.getvalue(),sent_after_cancel)

    def test_same_named_assets_and_older_board_snapshots(self):
        ids=[self.upload("小陈","character")["id"] for _ in range(2)]
        jid,folder=self.start("board",boardBrief={"briefAssetIds":ids,"target":3})
        draft={"script":"小陈[图1]拉起同事的手。","shots":[{"duration":3,"prompt":"蓝衣小陈和灰衣小陈握手","images":[1,2]}]}
        def finish():
            wan_tool.atomic_json(folder/"result.json",draft)
            self.agent.sync(self.store.job(jid))
            return self.store.job(jid)
        self.assertIn("图2「小陈」",finish()["message"])
        draft["script"]="小陈[图1]和搭档[图2]握手。"
        self.assertEqual(finish()["status"],"ready")
        # A saved job from before the coverage contract keeps its original input format.
        jid,folder=self.start("board",boardBrief={"briefAssetIds":ids,"target":3})
        manifest=json.loads((folder/"input.json").read_text("utf8"))
        manifest.pop("requireAllAssets")
        manifest.pop("promptCharacters")
        wan_tool.atomic_json(folder/"input.json",manifest)
        draft["script"]="两人握手。"
        draft["shots"][0]["prompt"]="两人握手。"
        self.assertEqual(finish()["status"],"ready")

    def test_board_sheet_numbers_across_partial_rows_and_large_briefs(self):
        for count in (11,20,21,29,101,3000):
            with self.subTest(count=count):
                pages=board_sheet_groups(count)
                self.assertLessEqual(len(pages),10)
                self.assertEqual([n for page in pages for n in page],list(range(1,count+1)))

    def test_board_requires_each_bound_character_in_the_shots_actual_prompt(self):
        office = self.upload("办公室")["id"]
        dali = self.upload("大力","character")["id"]
        other = self.upload("大力哥","character")["id"]
        jid,folder = self.start("board",boardBrief={"briefAssetIds":[office,dali,other],"target":6})
        draft = {"script":"大力摘下耳机，大力哥向办公室门口招手。","shots":[
            {"duration":2,"images":[1,2,3],"visual":"大力和大力哥对视。","prompt":"一名年轻男子摘下耳机，大力哥招手。"},
            {"duration":2,"images":[3],"prompt":"大力哥走向门口。"},
            {"duration":2,"images":[1],"prompt":"阳光穿过玻璃门。"}]}
        def finish():
            wan_tool.atomic_json(folder/"result.json",draft)
            self.client.get(self.project_url+"/jobs")
            return self.store.job(jid)
        job = finish()
        self.assertEqual(job["status"],"paused")
        self.assertIn("第 1 镜提示词正文缺少人物资产名「大力」",job["message"])
        self.assertEqual(self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers).status_code,409)
        draft["shots"][0]["prompt"] = "大力摘下耳机，大力哥向门口招手。"
        self.assertEqual(finish()["status"],"ready")
        adopted = self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers).json
        self.assertEqual(adopted["shots"][0]["prompt"],draft["shots"][0]["prompt"])
        self.assertEqual(adopted["shots"][0]["assetIds"],[office,dali,other])
        self.assertEqual(adopted["shots"][-1]["prompt"],"阳光穿过玻璃门。")

    def test_single_prompt_requests_missing_name_once_and_rejects_stale_cast(self):
        dali = self.upload("大力","character")["id"]
        sid = self.shots[0]["id"]
        self.assign(sid,[dali])
        jid,folder = self.start("prompt",shot=sid)
        proc = Mock(stdin=StringIO())
        session = Conversation(folder,proc,"",None,False,shot_prompt=True)
        session.phase,session.can_send_images = "idle",True
        session.send("/studio-task")
        blocks = json.loads(proc.stdin.getvalue().splitlines()[0])["params"]["prompt"]
        self.assertEqual(json.loads(blocks[1]["resource"]["text"])["shot"]["characterNames"],["大力"])
        reply = {"result":{"stopReason":"end_turn"}}
        def finish(text):
            wan_tool.atomic_json(folder/"result.json",{"prompt":text})
            self.agent.sync(self.store.job(jid))
            return self.store.job(jid)
        named = "大力穿黑色短袖，抬头望向玻璃门。"
        anonymous = named.replace("大力","一名年轻男子")
        self.assertEqual(finish(anonymous)["status"],"paused")
        session._response("session/prompt",reply)
        packets = proc.stdin.getvalue().splitlines()
        self.assertEqual(len(packets),2)
        self.assertIn("缺少人物资产名「大力」",json.loads(packets[-1])["params"]["prompt"][0]["text"])
        self.assertEqual(finish(named)["status"],"ready")
        session._response("session/prompt",reply)
        self.addCleanup(session.idle_timer.cancel)
        self.assertEqual(len(proc.stdin.getvalue().splitlines()),2)
        self.assertEqual(finish(anonymous)["status"],"paused")
        self.assertEqual(finish(named)["status"],"ready")
        self.assign(sid,[])
        response = self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers)
        self.assertEqual(response.status_code,409)
        self.assertIn("人物资产",response.json["error"])
        self.assign(sid,[dali])
        adopted = self.client.post(f"/api/jobs/{jid}/adopt",headers=self.headers).json
        self.assertEqual(adopted["shots"][0]["prompt"],named)

    def test_wan_checks_the_refined_prose_before_appending_named_reference_labels(self):
        hero = self.upload("大力","character")
        sid = self.shots[1]["id"]
        self.assign(sid,[hero["id"]])
        _,folder = self.start("video",shot=sid)
        req = json.loads((folder/"input.json").read_text("utf8"))
        self.assertTrue(req["requireContinuityPrompt"])
        self.assertIn("大力",req["referenceText"])
        def write(prompt):
            wan_tool.atomic_json(folder/"continuity-prompt.json",{"contextId":req["contextId"],"prompt":prompt})
        with patch.object(wan_tool,"remote",return_value={"output":{"task_id":"local"}}) as remote:
            write("一名年轻男子摘下耳机。")
            with self.assertRaisesRegex(ValueError,"提示词正文缺少人物资产名「大力」"):
                wan_tool.submit_once(folder,"local-test",req)
            remote.assert_not_called()
            write("大力摘下耳机。")
            self.assertEqual(wan_tool.submit_once(folder,"local-test",req),"local")
            self.assertIn("大力摘下耳机",remote.call_args.args[2]["input"]["prompt"])

    def test_asset_archived_while_preparing_board_is_not_queued(self):
        aid = self.upload()["id"]
        prepare = self.agent.write_run
        def archive_after_snapshot(*args):
            prepare(*args)
            self.client.patch("/api/assets/"+aid, headers=self.headers, json={"archived":True})
        with patch.object(self.agent, "write_run", side_effect=archive_after_snapshot), \
                patch.object(self.agent,"require_ready"), patch.object(self.agent,"launch") as launch:
            result = self.client.post(self.project_url+"/jobs", headers=self.headers,
                                      json={"kind":"board","boardBrief":{"briefAssetIds":[aid]}})
        self.assertEqual(result.status_code, 409)
        launch.assert_not_called()
        self.assertEqual(self.store.jobs(self.pid), [])
        self.assertEqual(self.store.read(self.pid)["briefAssetIds"], [])

    def test_shared_library_edit_archive_restore_delete_and_legacy_shots(self):
        with self.store.db(write=True) as con:
            row = con.execute("SELECT body FROM projects WHERE id=?", (self.pid,)).fetchone()
            legacy = json.loads(row[0])
            legacy.pop("briefAssetIds", None)
            for shot in legacy["shots"]:
                shot.pop("assetIds")
            con.execute("UPDATE projects SET body=? WHERE id=?", (json.dumps(legacy), self.pid))
        self.assertEqual(self.store.read(self.pid)["shots"][0]["assetIds"], [])
        self.assertEqual(self.store.read(self.pid)["briefAssetIds"], [])
        a = self.upload()
        aid, sid = a["id"], self.shots[0]["id"]
        path = "/api/assets/" + aid
        self.assertEqual(self.assign(sid, [aid, aid]).status_code, 400)
        linked = self.assign(sid, [aid]).json
        self.assertEqual(linked["shotAssets"][aid]["name"], "雨巷")
        other = self.client.post("/api/projects", json={"name":"第二部"}, headers=self.headers).json["id"]
        other_shot = self.client.post(f"/api/projects/{other}/shots", json={}, headers=self.headers).json["shots"][0]["id"]
        other_url = f"/api/projects/{other}/shots/{other_shot}"
        self.assertEqual(self.client.patch(other_url, json={"assetIds":[aid]}, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.patch(path, json={"name":"雨后老街","archived":True}, headers=self.headers).status_code, 200)
        reopened = create_app(self.root).extensions["studio"][0]
        self.assertEqual(reopened.read(other)["shotAssets"][aid]["name"], "雨后老街")
        self.assertEqual(self.assign(sid, [aid]).status_code, 200)
        self.assertEqual(self.assign(self.shots[1]["id"], [aid]).status_code, 409)
        with self.client.get("/media/" + a["file"] + "?download=1") as saved:
            self.assertEqual(saved.mimetype, "image/jpeg")
            self.assertIn("attachment", saved.headers["Content-Disposition"])
            self.assertEqual(Image.open(BytesIO(saved.data)).size, (40, 60))
        self.assertEqual(self.client.patch(path, json={"archived":False}, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 409)
        self.assign(sid, [])
        self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 409)
        self.client.patch(other_url, json={"assetIds":[]}, headers=self.headers)
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.get("/api/assets").json[0]["id"], aid)
        self.assertEqual(self.client.delete(path, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/assets").json, [])
        self.assertFalse(self.store.asset(a["file"]).exists())

    def test_image_generation_download_retry_import_and_wan_reference_bytes(self):
        settings = self.client.get("/api/settings").json
        self.assertEqual(settings["imageModel"], image_tool.MODEL)
        self.assertEqual(settings["imageSubmit"], image_tool.ENDPOINT)
        jid, folder = self.start("image", image={**self.image, "useStyle":False})
        self.assertIn("qwen-image-3.0-pro", (folder/".qwen/commands/studio-task.md").read_text("utf8"))
        if os.name == "nt":
            self.assertIn("--image-worker", (folder/"run-image.cmd").read_text("utf8"))
        original = png()
        def complete(url, dest, validate):
            self.assertEqual(url, self.download_url)
            dest.write_bytes(original)
            validate(dest)
        with patch.object(image_tool, "remote", return_value=self.response) as submit:
            with patch.object(image_tool, "download", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    image_tool.run(folder, "sk-sp-fixture")
            body = submit.call_args.args[2]
            self.assertEqual(submit.call_args.args[:2], (image_tool.ENDPOINT, "sk-sp-fixture"))
            self.assertFalse(submit.call_args.kwargs["asynchronous"])
            self.assertEqual(body["model"], "qwen-image-3.0-pro")
            self.assertEqual(body["parameters"], {"size":"1024*1536", "n":1})
            self.assertIn("阿晴", body["input"]["messages"][0]["content"][0]["text"])
            self.assertNotIn("视觉风格", body["input"]["messages"][0]["content"][0]["text"])
            wan_tool.atomic_json(folder/"error.json", {"message":"下载中断"})
            self.client.get("/api/assets")
            self.assertEqual(self.store.job(jid)["status"], "error")
            with patch.object(image_tool, "download", side_effect=complete):
                image_tool.run(folder, "sk-sp-fixture")
                image_tool.run(folder, "sk-sp-fixture")
            self.assertEqual(submit.call_count, 1)
        self.assertEqual(json.loads((folder/"result.json").read_text("utf8"))["request_id"], "req-image")
        for _ in range(2):
            assets = self.client.get("/api/assets").json
            self.assertEqual([a["id"] for a in assets], [jid])
        self.assertEqual(self.store.job(jid)["status"], "done")
        self.assertNotIn("signature", json.dumps(assets))
        with self.client.get("/media/" + assets[0]["file"] + "?download=1") as saved:
            self.assertEqual(saved.data, original)
            self.assertEqual(saved.mimetype, "image/png")
        scene = self.upload()
        first, second = (s["id"] for s in self.shots[:2])
        self.assign(first, [jid, scene["id"]])
        self.assign(second, [scene["id"], jid], clearReference=True)
        p = self.store.read(self.pid)
        optimized = self.agent.prepare(p, "prompt", first)[0]
        self.assertEqual([a["category"] for a in optimized["shot"]["assets"]], ["人物","场景"])
        _, run = self.start("video", shot=first)
        request = json.loads((run/"input.json").read_text("utf8"))
        self.assertEqual(request["refs"], ["ref-1.jpg", "ref-2.png", "ref-3.jpg"])
        self.assertIn("人物「阿晴」参考图2", request["prompt"])
        self.assertIn("场景「雨巷」参考图3", request["prompt"])
        media = wan_tool.payload(run, request)["input"]["media"]
        self.assertEqual(media[1]["url"], "data:image/png;base64," + base64.b64encode(original).decode())
        self.assertEqual(media[2]["url"], "data:image/jpeg;base64," + base64.b64encode(self.store.asset(scene["file"]).read_bytes()).decode())
        meta, refs, _ = self.agent.prepare(p, "rough", None)
        self.assertEqual(refs.count(scene["file"]), 1)
        self.assertEqual(refs.count(assets[0]["file"]), 1)
        self.assertEqual(meta["prompt"].count("场景「雨巷」参考图3"), 2)
        self.assertEqual(preview_image(p, p["shots"][1]), scene["file"])
        with export.pin_preview_assets(self.store, p) as pinned:
            self.assign(first, [jid])
            self.assign(second, [jid])
            self.assertEqual(self.client.delete("/api/assets/"+scene["id"], headers=self.headers).status_code, 200)
            self.assertEqual(Image.open(BytesIO((Path(pinned)/Path(scene["file"]).name).read_bytes())).size, (40,60))

    def test_model_validation_unknown_submission_and_sync_http(self):
        p = self.store.read(self.pid)
        with self.assertRaises(Problem):
            self.agent.prepare(p, "image", None, {**self.image,"prompt":""})
        with self.assertRaises(Problem):
            self.agent.prepare(p, "image", None, {**self.image,"size":"1*4"})
        fields = self.agent.prepare(p, "image", None, self.image)[0]
        self.assertIn(p["style"], image_tool.payload(fields)["input"]["messages"][0]["content"][0]["text"])
        with patch.object(image_tool, "remote", side_effect=TimeoutError) as submit:
            with self.assertRaises(TimeoutError):
                image_tool.receipt(self.root, "sk-sp-local", fields)
            with self.assertRaisesRegex(RuntimeError, "核对"):
                image_tool.receipt(self.root, "sk-sp-local", fields)
            self.assertEqual(submit.call_count, 1)
        with patch("studio.wan_tool.urllib.request.urlopen", return_value=BytesIO(b"{}")) as sender:
            wan_tool.remote(image_tool.ENDPOINT, "sk-sp-fixture", image_tool.payload(fields), asynchronous=False)
            req = sender.call_args.args[0]
            self.assertEqual(req.full_url, image_tool.ENDPOINT)
            self.assertEqual(req.get_method(), "POST")
            self.assertNotIn("x-dashscope-async", {k.lower() for k,v in req.header_items()})

    def test_reference_limit_is_applied_to_combined_images_and_whole_rough_cut(self):
        ids = [self.upload(str(i))["id"] for i in range(11)]
        sid = self.shots[0]["id"]
        self.assertEqual(self.assign(sid, ids[:10]).status_code, 400)
        self.assertEqual(self.assign(sid, ids[:10], clearReference=True).status_code, 200)
        self.assertEqual(self.assign(sid, ids).status_code, 400)
        uploaded = self.client.post(self.project_url+"/upload", headers=self.headers,
            data={"kind":"reference","shot":sid,"file":(BytesIO(png()), "extra.png")})
        self.assertEqual(uploaded.status_code, 400)
        self.assertEqual(self.assign(self.shots[1]["id"], [ids[-1]]).status_code, 200)
        with self.assertRaisesRegex(Problem, "10"):
            self.agent.prepare(self.store.read(self.pid), "rough", None)
        project = self.store.read(self.pid)
        meta, refs, _ = self.agent.prepare(project, "rough", None, video_model="happywan")
        folder = self.store.root / "happy-references"
        folder.mkdir()
        self.agent.write_inputs(folder, meta, refs)
        self.assertIn("assetSheets", meta)
        media = wan_tool.payload(folder, meta)["input"]["media"]
        self.assertGreater(len(refs), 10)
        self.assertEqual(len(media), len(refs))
        for item, file in zip(media, refs):
            self.assertEqual(base64.b64decode(item["url"].split(",")[1]), self.store.asset(file).read_bytes())
        self.agent.save_providers({"videoModel":"happywan"})
        self.assertEqual(self.assign(sid, ids).status_code, 200)
