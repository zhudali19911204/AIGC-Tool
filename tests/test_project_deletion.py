import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import create_app
from studio.assets import add_asset
from studio.store import new_shot, uid


class ProjectDeletionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token": token}
        self.first = self.store.list_projects()[0]["id"]

    def create(self, name):
        return self.client.post("/api/projects", headers=self.headers, json={"name": name}).json

    def delete(self, *projects):
        return self.client.delete("/api/projects", headers=self.headers, json={"projects": list(projects)})

    def test_selected_id_removes_only_its_project_and_tasks(self):
        p = self.create("新分镜")
        other = self.create("新分镜")
        asset = uid()
        key = f"media/{asset}.jpg"
        self.store.asset(key).write_bytes(b"shared image")
        with self.store.db(write=True) as db:
            add_asset(db, asset, {"name":"街道","category":"scene","prompt":""}, key, "本地导入")
            for record in (p, other):
                shot = new_shot({})
                shot["assetIds"] = [asset]
                record["shots"] = [shot]
                self.store.put(db, record)
        job = self.store.add_job(p["id"], None, "export", "导出完成")
        self.store.set_job(job, "done", "导出完成")
        exported = self.root / "exports" / job / "film.mp4"
        exported.parent.mkdir()
        exported.write_bytes(b"export")
        self.assertEqual(self.client.delete("/api/projects/"+p["id"]).status_code,403)
        response = self.client.delete("/api/projects/"+p["id"], headers=self.headers, json={"revision":p["revision"]})
        self.assertEqual(response.status_code,200)
        self.assertEqual({row["id"] for row in response.json}, {self.first,other["id"]})
        self.assertEqual(self.client.get("/api/projects/"+p["id"]).status_code,404)
        self.assertEqual(self.client.get("/api/projects/"+p["id"]+"/jobs").status_code,404)
        self.assertEqual(self.client.get("/api/jobs/"+job+"/chat").status_code,404)
        self.assertEqual(self.store.read(other["id"])["shotAssets"][asset]["file"],key)
        self.assertEqual(self.store.asset(key).read_bytes(),b"shared image")
        self.assertEqual(exported.read_bytes(),b"export")
        self.assertEqual(self.delete({"id":p["id"]}).status_code,200)

    def test_atomic_selection_revision_activity_and_empty_restart(self):
        extra = self.create("测试项目")
        selected = [{"id":self.first},{"id":extra["id"],"revision":extra["revision"]}]
        stale = {**selected[1], "revision":0}
        self.assertEqual(self.delete(selected[0], stale).status_code,409)
        job = self.store.add_job(extra["id"],None,"export","正在导出")
        self.assertEqual(self.delete(*selected).status_code,409)
        self.assertEqual(len(self.store.list_projects()),2)
        self.store.set_job(job, "done", "已完成")
        conversation = self.store.add_job(extra["id"],None,"prompt","草案就绪")
        self.store.set_job(conversation,"ready","草案就绪")
        session = Mock(phase="responding")
        self.agent.sessions[conversation] = session
        self.assertEqual(self.delete(*selected).status_code,409)
        session.phase = "idle"
        self.assertEqual(self.delete(*selected).json,[])
        session.stop.assert_called_once()
        self.assertNotIn(conversation,self.agent.sessions)
        reopened = create_app(self.root)
        self.assertEqual(reopened.test_client().get("/api/projects").json,[])
        self.assertEqual(self.create("从空列表开始")["name"],"从空列表开始")

    def test_late_results_or_duplicate_clicks_cannot_recreate_deleted_project(self):
        p = self.create("待删除")
        job = self.store.add_job(p["id"], None, "rough", "")
        self.store.set_job(job, "paused", "")
        previous = self.store.job(job)
        folder = self.root/"runs"/job
        folder.mkdir()
        (folder/"result.json").write_text('{"task_id":"late"}', encoding="utf-8")
        (folder/"video.mp4").write_bytes(b"late download")
        other_job = self.store.add_job(self.first, None, "quick", "")
        self.store.set_job(other_job,"done","已导出",json.dumps({"project":p["id"],"shots":2}))
        request_id=uid()
        with self.store.db(write=True) as db:
            db.execute("INSERT INTO quick_requests VALUES(?,?,?)",(request_id, "fixture", job))
        self.assertEqual(self.delete({"id":p["id"]}).status_code,200)
        self.agent.sync(previous)
        self.assertEqual(self.store.list_projects()[0]["id"],self.first)
        self.assertIsNone(json.loads(self.store.job(other_job)["result"])["project"])
        with patch.object(self.agent,"launch") as launch:
            res=self.client.post("/api/quick-films",headers=self.headers,json={"requestId":request_id,"assetIds":[uid()]})
            self.assertEqual(res.status_code,410)
            launch.assert_not_called()
        self.assertFalse(self.store.asset("media/"+job+".mp4").exists())
