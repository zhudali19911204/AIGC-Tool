import json
import os
import re
import subprocess
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app
from studio.agent import BASE
from studio.chat import Conversation
from studio.store import Problem
from studio.wan_tool import ApiError, SUBMIT, download, submit_once


class WorkstationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.project = self.store.list_projects()[0]["id"]
        self.client = self.app.test_client()
        html = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)"', html)[1]}

    def test_provider_configuration_round_trip(self):
        key = "sk-sp-" + "local-test-only"
        self.assertEqual(self.client.post("/api/settings", json={"key": key}).status_code, 403)
        result = self.client.post("/api/settings", headers=self.headers, json={
            "key": key, "textBase": BASE.replace(":", "\\:") + "\\",
            "textModel": "deepseek-v4.1-flash-1017", "videoSubmit": SUBMIT})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json["hasKey"])
        self.assertEqual(result.json["textBase"], BASE)
        self.assertNotIn(key, result.get_data(as_text=True))
        self.assertNotIn(key, (self.root/"providers.json").read_text("utf-8"))
        if os.name == "nt":
            self.assertNotIn(key.encode(), (self.root/"token.dpapi").read_bytes())
            reopened = create_app(self.root).extensions["studio"][1]
            self.assertEqual(reopened.key(), key)
        bad = self.client.post("/api/settings", headers=self.headers, json={"textBase": "https://invalid.example"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.agent.providers()["textModel"], "deepseek-v4.1-flash-1017")

    def test_storyboard_handoff_and_non_destructive_adoption(self):
        with patch.object(self.agent, "key", return_value="sk-sp-example"), \
             patch.object(self.agent, "cli", return_value=["qwen"]), \
             patch("studio.agent.subprocess.Popen") as launch, \
             patch("studio.agent.Conversation.start"), patch.dict(os.environ):
            os.environ.pop("NODE_USE_SYSTEM_CA", None)
            launch.return_value.poll.return_value = None
            launch.return_value.pid = os.getpid()
            jid = self.agent.create(self.project, "board", None)
            args = launch.call_args.args[0]
            self.assertIn("--acp", args)
            self.assertEqual(self.agent.sessions[jid].initial, "/studio-task")
            self.assertNotIn("sk-sp-example", args)
            if os.name == "nt":
                self.assertEqual(launch.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
                self.assertEqual(launch.call_args.kwargs["env"]["NODE_USE_SYSTEM_CA"], "1")
                self.assertNotIn("NODE_USE_SYSTEM_CA", os.environ)
        run = self.root/"runs"/jid
        self.assertTrue((run/".qwen/commands/studio-task.md").is_file())
        provider = json.loads((run/".qwen/settings.json").read_text("utf-8"))
        self.assertEqual(provider["modelProviders"]["openai"][0]["baseUrl"], BASE)
        out = {"script": "咖啡店开门。", "shots": [{"title": "开门", "prompt": "固定机位，推门。", "duration":20}]}
        (run/"result.json").write_text(json.dumps(out), "utf-8")
        self.agent.sync(self.store.job(jid))
        self.assertEqual(self.store.job(jid)["status"], "ready")
        project = self.agent.adopt(jid)
        self.assertNotEqual(project["id"], self.project)
        self.assertEqual(len(self.store.read(self.project)["shots"]), 4)
        self.assertEqual(project["script"], out["script"])
        with self.assertRaises(Problem):
            self.agent.adopt(jid)

    def test_wan_task_is_only_submitted_once(self):
        request, _, _ = self.agent.prepare(self.store.read(self.project), "rough", None)
        with patch("studio.wan_tool.remote", return_value={"output":{"task_id":"task-1"}}) as remote:
            self.assertEqual(submit_once(self.root, "test", request), "task-1")
            self.assertEqual(submit_once(self.root, "test", request), "task-1")
            self.assertEqual(remote.call_count, 1)
            self.assertEqual(remote.call_args.args[2]["parameters"]["duration"],20)
            self.assertEqual(remote.call_args.args[2]["model"],"wan3.0-video")

    def test_embedded_chat_permissions_cancel_and_history(self):
        sid = self.store.read(self.project)["shots"][0]["id"]
        jid = self.store.add_job(self.project, sid, "prompt", "")
        folder = self.root / "runs" / jid
        folder.mkdir()
        proc = Mock(stdin=StringIO())
        chat = Conversation(folder, proc, "sk-sp-local-test", None, False)
        self.agent.sessions[jid] = chat
        chat.session, chat.phase = "recorded-session", "idle"
        path = f"/api/jobs/{jid}/chat"
        self.assertEqual(self.client.post(path+"/messages",json={"text":"暖色"}).status_code,403)
        sent = self.client.post(path+"/messages",headers=self.headers,json={"text":"暖色"})
        self.assertEqual(sent.json["phase"],"responding")
        tool = {"title":"写入草案","rawInput":{"file_path":"result.json"}}
        choices = [{"optionId":"once","kind":"allow_once","name":"允许一次"}]
        request = {"method":"session/request_permission","id":7,"params":{"toolCall":tool,"options":choices}}
        chat._receive(request)
        state = self.client.get(path).json
        self.assertEqual(state["permissions"][0]["id"],7)
        self.assertEqual(len(proc.stdin.getvalue().splitlines()),1)
        self.assertEqual(self.client.post(path+"/decision",headers=self.headers,json={"id":7,"option":"invalid"}).status_code,409)
        answer = self.client.post(path+"/decision",headers=self.headers,json={"id":7,"option":"once"})
        self.assertFalse(answer.json["permissions"])
        self.assertEqual(json.loads(proc.stdin.getvalue().splitlines()[-1])["result"]["outcome"]["optionId"],"once")
        request["id"] = 8
        chat._receive(request)
        self.client.post(path+"/cancel",headers=self.headers,json={})
        sent = [json.loads(line) for line in proc.stdin.getvalue().splitlines()]
        self.assertEqual(sent[-2]["method"],"session/cancel")
        self.assertEqual(sent[-1]["result"]["outcome"]["outcome"],"cancelled")
        chat._receive({"id":1,"result":{"stopReason":"cancelled"}})
        chat.stop()
        self.agent.sessions.clear()
        saved = self.client.get(path).json
        self.assertEqual(saved["phase"],"offline")
        self.assertEqual(saved["messages"][0],{"role":"user","text":"暖色"})
        self.assertTrue(any(m["role"]=="action" for m in saved["messages"]))

    def test_unknown_submission_is_not_replayed(self):
        request, _, _ = self.agent.prepare(self.store.read(self.project), "rough", None)
        with patch("studio.wan_tool.remote", side_effect=TimeoutError) as remote:
            with self.assertRaises(TimeoutError):
                submit_once(self.root, "test", request)
            with self.assertRaisesRegex(RuntimeError, "任务编号"):
                submit_once(self.root, "test", request)
            self.assertEqual(remote.call_count, 1)

    def test_explicit_rejection_can_retry_after_key_change(self):
        request, _, _ = self.agent.prepare(self.store.read(self.project), "rough", None)
        with patch("studio.wan_tool.remote", side_effect=[ApiError(401,"rejected"),{"output":{"task_id":"new-task"}}]):
            with self.assertRaises(ApiError):
                submit_once(self.root, "old", request)
            self.assertEqual(submit_once(self.root, "new", request), "new-task")

    def test_rough_versions_and_clip_versions_import_once(self):
        p = self.store.read(self.project)
        shot = p["shots"][0]["id"]
        for kind, sid in [("rough", None), ("video", shot)]:
            jid = self.store.add_job(self.project, sid, kind, "fixture")
            folder = self.root/"runs"/jid
            folder.mkdir()
            (folder/"result.json").write_text('{"task_id":"test-id"}', "utf-8")
            (folder/"video.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom")
            self.agent.sync(self.store.job(jid))
            self.agent.sync(self.store.job(jid))
            self.assertEqual(self.store.job(jid)["status"],"done")
        new = self.store.read(self.project)
        self.assertEqual(len(new["roughs"]),1)
        self.assertEqual(len(new["shots"][0]["takes"]),1)
        self.assertEqual(new["shots"][0]["selected"],new["shots"][0]["takes"][0]["id"])

    def test_late_video_results_are_available_to_download_after_timeout(self):
        sid = self.store.read(self.project)["shots"][0]["id"]
        jobs = [self.store.add_job(self.project, sid, "video", "") for _ in range(3)]
        mp4 = b"\x00\x00\x00\x18ftypisom"
        for jid in jobs:
            folder = self.root / "runs" / jid
            folder.mkdir()
            (folder / "error.json").write_text('{"message":"The read operation timed out"}', "utf-8")
            (folder / "video.part").write_bytes(mp4[:6])
        path = f"/api/projects/{self.project}/jobs"
        self.assertTrue(all(j["status"] == "error" for j in self.client.get(path).json))
        self.assertEqual(self.store.read(self.project)["shots"][0]["takes"], [])
        self.client.post(f"/api/jobs/{jobs[-1]}/close", headers=self.headers)
        for jid in jobs:
            folder = self.root / "runs" / jid
            (folder / "video.mp4").write_bytes(mp4)
            (folder / "result.json").write_text(json.dumps({"task_id":jid}), "utf-8")
        for _ in range(2):
            self.assertEqual([j["status"] for j in self.client.get(path).json], ["closed","done","done"])
        shot = self.store.read(self.project)["shots"][0]
        self.assertEqual([t["id"] for t in shot["takes"]], jobs[:2])
        self.assertEqual(shot["selected"], jobs[1])
        for take in shot["takes"]:
            url = "/media/" + take["file"]
            with self.client.get(url) as preview, self.client.get(url + "?download=1") as saved:
                self.assertTrue(preview.headers["Content-Disposition"].startswith("inline"))
                self.assertTrue(saved.headers["Content-Disposition"].startswith("attachment"))
                self.assertEqual(saved.data, mp4)

    def test_interrupted_download_resumes_or_restarts_if_range_is_ignored(self):
        data = b"\x00\x00\x00\x18ftypisom" + bytes(range(128))
        for status in (206, 200):
            with self.subTest(status=status):
                first = BytesIO(data[:32])
                first.status, first.headers = 200, {"Content-Length": str(len(data))}
                second = BytesIO(data[32:] if status == 206 else data)
                second.status = status
                second.headers = ({"Content-Range": f"bytes 32-{len(data)-1}/{len(data)}"} if status == 206
                                  else {"Content-Length": str(len(data))})
                with patch("studio.wan_tool.urllib.request.urlopen", side_effect=[first, second]) as get, \
                     patch("studio.wan_tool.time.sleep"):
                    dest = self.root / "video.mp4"
                    download("https://example.test/video.mp4", dest)
                self.assertEqual(get.call_args.args[0].get_header("Range"), "bytes=32-")
                self.assertEqual(dest.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
