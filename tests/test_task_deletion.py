import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app
from studio import export, image_tool, quickfilm, wan_tool
from studio.store import uid


class TaskDeletionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.list_url = f"/api/projects/{self.pid}/jobs"

    def delete(self, jid):
        return self.client.delete(f"/api/jobs/{jid}", headers=self.headers)

    def test_deleting_one_of_two_waiting_tasks_stops_only_its_session(self):
        before = self.store.read(self.pid)
        waiting = self.store.add_job(self.pid, None, "board", "等待 Qwen Code 交互会话")
        replying = self.store.add_job(self.pid, None, "board", "等待你的回复")
        first = Mock(phase="starting", failure="")
        second = Mock(phase="idle", failure="")
        self.agent.sessions.update({waiting: first, replying: second})
        self.assertEqual(self.client.delete("/api/jobs/"+waiting).status_code, 403)
        first.stop.assert_not_called()
        self.assertEqual(self.delete(waiting).status_code, 200)
        self.assertEqual(self.delete(waiting).status_code, 200)
        self.assertEqual([j["id"] for j in self.client.get(self.list_url).json], [replying])
        first.stop.assert_called_once()
        second.stop.assert_not_called()
        self.assertEqual(self.client.get("/api/jobs/"+waiting+"/chat").status_code, 404)
        self.assertEqual(self.client.post("/api/jobs/"+waiting+"/resume", headers=self.headers).status_code, 404)
        self.assertEqual(self.delete(replying).status_code, 200)
        second.stop.assert_called_once()
        self.assertEqual(self.store.read(self.pid), before)
        self.assertEqual(create_app(self.root).test_client().get(self.list_url).json, [])

    def test_other_window_session_and_late_video(self):
        jid = self.store.add_job(self.pid, None, "rough", "")
        job = self.store.job(jid)
        folder = self.root / "runs" / jid
        folder.mkdir()
        (folder / "result.json").write_text('{"task_id":"already-submitted"}', encoding="utf-8")
        (folder / "video.mp4").write_bytes(b"late download")
        other = create_app(self.root)
        other_agent = other.extensions["studio"][1]
        session = Mock(phase="responding")
        other_agent.sessions[jid] = session
        self.assertEqual(self.delete(jid).status_code, 200)
        other_agent.sync(job)
        self.assertEqual(other.test_client().get(self.list_url).json, [])
        session.stop.assert_called_once()
        self.assertNotIn(jid, other_agent.sessions)
        self.assertEqual(self.store.read(self.pid)["roughs"], [])
        self.assertFalse(self.store.asset("media/"+jid+".mp4").exists())

    def test_completed_outputs_remain_available_and_quick_request_is_not_replayed(self):
        request_id = uid()
        for kind in ("export", "quick"):
            jid = self.store.add_job(self.pid, None, kind, "")
            self.store.set_job(jid, "done", "")
            if kind == "quick":
                with self.store.db(write=True) as db:
                    db.execute("INSERT INTO quick_requests VALUES(?,?,?)", (request_id, "fixture", jid))
            dest = self.root / "exports" / jid
            dest.mkdir()
            files = {"film.mp4": b"finished video", "subtitles.srt": b"captions"}
            for name, data in files.items():
                (dest / name).write_bytes(data)
            self.assertEqual(self.delete(jid).status_code, 200)
            for name, data in files.items():
                with self.client.get(f"/api/exports/{jid}/{name}") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.get_data(), data)
            self.assertFalse(self.store.jobs(self.pid))
        with patch.object(self.agent, "launch") as launch:
            response = self.client.post("/api/quick-films", headers=self.headers,
                                        json={"requestId": request_id, "assetIds": [uid()]})
            self.assertEqual(response.status_code, 410)
            launch.assert_not_called()
        self.assertEqual(self.client.delete("/api/projects/"+self.pid, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(f"/api/exports/{jid}/film.mp4").status_code, 404)
        self.assertEqual((dest / "film.mp4").read_bytes(), files["film.mp4"])

    def test_deleted_workers_do_not_start_another_request_or_export(self):
        jid = self.store.add_job(self.pid, None, "quick", "")
        folder = self.root / "runs" / jid
        part = folder / "part-02"
        part.mkdir(parents=True)
        self.assertEqual(self.delete(jid).status_code, 200)
        with patch.object(wan_tool, "remote") as remote, patch.object(image_tool, "remote") as image_remote:
            with self.assertRaises(InterruptedError):
                wan_tool.submit_once(part, "fixture", dict(prompt="测试", quality="720P", ratio="9:16", duration=5))
            with self.assertRaises(InterruptedError):
                wan_tool.retrieve_result(part, "fixture", "already-submitted")
            with self.assertRaises(InterruptedError):
                quickfilm.process_part(folder, 2)
            with self.assertRaises(InterruptedError):
                image_tool.receipt(folder, "fixture", dict(category="scene", name="街道", prompt="黄昏", size="1024*1024"))
            remote.assert_not_called()
            image_remote.assert_not_called()
        local = self.store.add_job(self.pid, None, "export", "")
        self.assertEqual(self.delete(local).status_code, 200)
        with patch.object(export, "command") as ffmpeg:
            export.render(self.store, self.store.read(self.pid), local, "preview", True, None)
            ffmpeg.assert_not_called()
        self.assertEqual(self.store.jobs(self.pid), [])
