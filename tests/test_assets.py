import base64
import json
import os
import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export, image_tool, wan_tool
from studio.store import Problem, preview_image


def png():
    data = BytesIO()
    Image.new("RGB", (40, 60), (105, 55, 32)).save(data, "PNG")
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

    def upload(self, name="雨巷", category="scene"):
        result = self.client.post("/api/assets", headers=self.headers,
            data={"name": name, "category": category, "prompt": "暖色", "file": (BytesIO(png()), "输入.png")})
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

    def test_shared_library_edit_archive_restore_delete_and_legacy_shots(self):
        with self.store.db(write=True) as con:
            row = con.execute("SELECT body FROM projects WHERE id=?", (self.pid,)).fetchone()
            legacy = json.loads(row[0])
            for shot in legacy["shots"]:
                shot.pop("assetIds")
            con.execute("UPDATE projects SET body=? WHERE id=?", (json.dumps(legacy), self.pid))
        self.assertEqual(self.store.read(self.pid)["shots"][0]["assetIds"], [])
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
