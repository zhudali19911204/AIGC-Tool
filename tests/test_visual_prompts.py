import base64
import json
import os
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from app import create_app
from studio.assets import add_asset
from studio.chat import Conversation
from studio.store import Problem, uid
from studio.vision import image_block, prompt_attachments
from studio.wan_tool import atomic_json


class VisualPromptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.agent = create_app(tmp.name).extensions["studio"]
        self.pid = self.store.list_projects()[0]["id"]
        self.p = self.store.read(self.pid)
        self.sid = self.p["shots"][0]["id"]

    def start_job(self):
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"):
            jid = self.agent.create(self.pid, "prompt", self.sid)
        return jid, self.store.root / "runs" / jid

    def test_snapshot_and_multimodal_session_send_only_the_selected_shot(self):
        aid = uid()
        file = "media/" + aid + ".png"
        Image.new("RGB", (36, 52), "blue").save(self.store.asset(file))
        with self.store.db(write=True) as con:
            add_asset(con, aid, {"name":"主角","category":"character","prompt":"蓝衣"}, file, "本地导入")
            con.execute("UPDATE image_assets SET archived=1 WHERE id=?", (aid,))
            self.p["shots"][0]["assetIds"] = [aid]
            self.store.put(con, self.p)
        _, folder = self.start_job()
        cfg = json.loads((folder/".qwen/settings.json").read_text("utf8"))["modelProviders"]["openai"][0]
        self.assertTrue(cfg["generationConfig"]["modalities"]["image"])
        self.store.update(self.pid, lambda p: p["shots"][0].update(reference=None,assetIds=[]))
        proc = Mock(stdin=StringIO())
        session = Conversation(folder, proc, "test", None, False, shot_prompt=True)
        session._response("initialize", {"result":{"agentCapabilities":{"promptCapabilities":{"image":True}}}})
        session.phase, session.session = "idle", "vision-test"
        session.send("/studio-task")
        blocks = json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"]
        context = json.loads(blocks[1]["resource"]["text"])
        self.assertEqual(context["referenceLabels"], ["本镜外观","人物「主角」"])
        self.assertEqual(context["shot"]["line"], self.p["shots"][0]["line"])
        self.assertNotIn(self.p["shots"][1]["title"], blocks[1]["resource"]["text"])
        self.assertEqual([b["mimeType"] for b in blocks[2:]], ["image/jpeg","image/png"])
        expected = [self.store.asset(self.p["shots"][0]["reference"]).read_bytes(), self.store.asset(file).read_bytes()]
        for block, original in zip(blocks[2:], expected):
            self.assertEqual(base64.b64decode(block["data"],validate=True), original)
        self.assertEqual(session.messages[-1]["text"], "生成提示词 · 已附 2 张参考图")
        self.assertNotIn(blocks[-1]["data"], (folder/"conversation.json").read_text("utf8"))
        session.phase = "idle"
        session.send("运镜慢一点")
        self.assertEqual(len(json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"]), 1)
        session.phase = "idle"
        session.send("/studio-task")
        self.assertEqual(json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"], blocks)
        # On a new connection history may contain placeholders. Resend the actual snapshot.
        restored = Conversation(folder, proc, "test", None, True, shot_prompt=True)
        restored.can_send_images, restored.phase = True, "idle"
        restored.send("请再描述一下服装")
        sent = json.loads(proc.stdin.getvalue().splitlines()[-1])["params"]["prompt"]
        self.assertEqual(sent[1:], blocks[1:])

    def test_unavailable_images_never_start_a_text_only_request(self):
        _, folder = self.start_job()
        proc = Mock(stdin=StringIO())
        session = Conversation(folder, proc, "test", None, False, shot_prompt=True)
        session.phase = "idle"
        with self.assertRaisesRegex(Problem,"图片输入"):
            session.send("/studio-task")
        session.can_send_images = True
        (folder/"ref-1.jpg").write_bytes(b"not an image")
        with self.assertRaisesRegex(Problem,"无法发送图1"):
            session.send("/studio-task")
        (folder/"ref-1.jpg").unlink()
        with self.assertRaisesRegex(Problem,"无法发送图1"):
            session.send("/studio-task")
        self.assertEqual(proc.stdin.getvalue(),"")

    def test_no_images_and_large_image_conversion(self):
        self.store.update(self.pid, lambda p: p["shots"][0].update(reference=None))
        _, folder = self.start_job()
        parts = prompt_attachments(folder, False)
        self.assertEqual([b["type"] for b in parts], ["resource"])
        self.assertEqual(json.loads(parts[0]["resource"]["text"])["referenceLabels"], [])
        src = folder/"large.png"
        Image.new("RGB", (3000, 1500), (23,112,65)).save(src)
        with patch.dict(os.environ,{"QWEN_CODE_MAX_INLINE_MEDIA_BYTES":"10000"}):
            block = image_block(src, "图1")
        raw = base64.b64decode(block["data"])
        self.assertLessEqual(len(raw),10000)
        self.assertEqual(block["mimeType"], "image/jpeg")
        with Image.open(BytesIO(raw)) as reduced, Image.open(src) as original:
            self.assertAlmostEqual(reduced.width/reduced.height,2,places=2)
            self.assertEqual(original.size,(3000,1500))
            self.assertLess(max(abs(x-y) for x,y in zip(reduced.getpixel((10,10)),(23,112,65))),5)

    def test_reopening_an_older_prompt_job_adds_real_image_inputs(self):
        jid, folder = self.start_job()
        settings_file = folder/".qwen/settings.json"
        settings = json.loads(settings_file.read_text("utf8"))
        settings["modelProviders"]["openai"][0].pop("generationConfig")
        atomic_json(settings_file, settings)
        atomic_json(folder/"input.json", {"has_reference":True,"refs":[]})
        (folder/"ref-1.jpg").unlink()
        proc = Mock(pid=os.getpid(),stdin=StringIO())
        with patch.object(self.agent,"key",return_value="sk-sp-vision-test"), \
             patch.object(self.agent,"cli",return_value=["qwen"]), \
             patch("studio.agent.subprocess.Popen",return_value=proc), patch("studio.agent.Conversation.start"):
            self.agent.launch(jid, prompt=None)
        self.assertTrue(self.agent.sessions[jid].shot_prompt)
        self.assertEqual(prompt_attachments(folder,True)[1]["mimeType"],"image/jpeg")
        self.assertTrue(json.loads(settings_file.read_text("utf8"))["modelProviders"]["openai"][0]["generationConfig"]["modalities"]["image"])
