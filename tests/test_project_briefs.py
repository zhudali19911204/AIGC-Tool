import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from studio.store import BRIEF_FIELDS


class ProjectBriefTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.data = Path(area.name)
        app = create_app(self.data)
        self.store, agent = app.extensions["studio"]
        self.client = app.test_client()
        page = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)"', page)[1]}
        for method in ("require_ready", "launch"):
            stub = patch.object(agent, method)
            stub.start()
            self.addCleanup(stub.stop)

    def post(self, url, data):
        return self.client.post(url, json=data, headers=self.headers)

    def start_board(self, source, fields):
        response = self.post(f"/api/projects/{source['id']}/jobs", {
            "kind": "board", "revision": source["revision"], "boardBrief": fields,
        })
        self.assertEqual(response.status_code, 201, response.json)
        return response.json["id"]

    def finish_board(self, source, jid, duration):
        folder = self.data / "runs" / jid
        out = {"script": "新剧本", "shots": [{"title": "新片开场", "prompt": "推近人物。", "duration": duration}]}
        (folder / "result.json").write_text(json.dumps(out), "utf-8")
        jobs = self.client.get(f"/api/projects/{source['id']}/jobs").json
        job = next(item for item in jobs if item["id"] == jid)
        self.assertEqual(job["status"], "ready", job["message"])
        return json.loads(job["result"])

    def adopt(self, jid):
        response = self.post(f"/api/jobs/{jid}/adopt", {})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def test_new_title_generates_and_adopts_separately_even_if_name_exists(self):
        source = self.store.read(self.store.list_projects()[0]["id"])
        fields = dict(name="拜年短片", brief="十二位同事拜年", style="喜庆",
                      target=12, ratio="9:16", quality="1080P")
        same_name = self.post("/api/projects", fields).json
        jid = self.start_board(source, fields)
        manifest = json.loads((self.data / "runs" / jid / "input.json").read_text("utf-8"))
        self.assertEqual({k: manifest[k] for k in BRIEF_FIELDS}, fields)
        self.assertEqual(self.store.read(source["id"]), source)
        result = self.finish_board(source, jid, 12)
        self.assertEqual(result["newProjectName"], fields["name"])
        self.assertEqual(self.store.read(source["id"]), source)
        # A ready draft and its destination survive cleanup of the run input.
        (self.data / "runs" / jid / "input.json").unlink()
        project = self.adopt(jid)
        self.assertEqual({k: project[k] for k in BRIEF_FIELDS}, fields)
        self.assertNotIn(project["id"], (source["id"], same_name["id"]))
        self.assertEqual(project["shots"][0]["title"], "新片开场")
        self.assertEqual(self.store.read(source["id"]), source)
        self.assertEqual(self.store.read(same_name["id"]), same_name)
        self.assertEqual(self.post(f"/api/jobs/{jid}/adopt", {}).status_code, 409)

    def test_same_title_empty_project_receives_brief_only_on_adoption(self):
        source = self.post("/api/projects", {"name": "空白短片", "brief": "原创意"}).json
        jid = self.start_board(source, {"brief": "新创意", "quality": "480P", "target": 7})
        self.finish_board(source, jid, 7)
        self.assertEqual(self.store.read(source["id"]), source)
        project = self.adopt(jid)
        self.assertEqual(project["id"], source["id"])
        self.assertEqual((project["brief"], project["quality"], project["target"]), ("新创意", "480P", 7))
        self.assertEqual(len(project["shots"]), 1)

    def test_parallel_drafts_and_edits_do_not_overwrite_empty_source(self):
        source = self.post("/api/projects", {"name": "同一片名", "brief": "原创意"}).json
        one = self.start_board(source, {"brief": "第一份草案", "target": 5})
        two = self.start_board(source, {"brief": "第二份草案", "target": 8})
        self.finish_board(source, one, 5)
        self.finish_board(source, two, 8)
        first = self.adopt(one)
        self.assertEqual(first["id"], source["id"])
        second = self.adopt(two)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual((second["name"], second["brief"], second["target"]), ("同一片名 · 新分镜", "第二份草案", 8))
        self.assertEqual(self.store.read(source["id"]), first)

        blank = self.post("/api/projects", {"name": "制作中", "brief": "原创意"}).json
        jid = self.start_board(blank, {"brief": "未采用的创意", "target": 3})
        edited = self.client.patch(f"/api/projects/{blank['id']}", headers=self.headers,
                                   json={"name": "另一窗口的新名称", "revision": blank["revision"]}).json
        self.finish_board(blank, jid, 3)
        fork = self.adopt(jid)
        self.assertEqual(fork["name"], "制作中")
        self.assertNotEqual(fork["id"], blank["id"])
        self.assertEqual(self.store.read(blank["id"]), edited)

    def test_refused_or_closed_drafts_leave_source_intact(self):
        source = self.post("/api/projects", {"name": "原片", "brief": "原创意"}).json
        url = f"/api/projects/{source['id']}/jobs"
        for body, status in (
            ({"kind": "board", "boardBrief": {"name": ""}}, 400),
            ({"kind": "board", "boardBrief": {"quality": "4K"}}, 400),
            ({"kind": "board", "boardBrief": []}, 400),
            ({"kind": "video", "boardBrief": {"name": "新片"}}, 400),
            ({"kind": "board", "boardBrief": {"name": "新片"}, "revision": source["revision"] - 1}, 409),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.post(url, body).status_code, status)
        self.assertEqual(self.store.jobs(source["id"]), [])
        jid = self.start_board(source, {"name": "另一部片"})
        self.finish_board(source, jid, source["target"])
        self.assertEqual(self.post(f"/api/jobs/{jid}/close", {}).status_code, 200)
        self.assertEqual(self.store.read(source["id"]), source)
        self.assertEqual(self.post(f"/api/jobs/{jid}/adopt", {}).status_code, 409)
        self.assertNotIn("另一部片", [p["name"] for p in self.store.list_projects()])

    def test_older_ready_draft_uses_original_manifest_after_source_changes(self):
        source = self.post("/api/projects", {"name": "原计划", "brief": "原创意", "target": 6}).json
        jid = self.start_board(source, {})
        ready = self.finish_board(source, jid, 6)
        path = self.data / "runs" / jid / "input.json"
        manifest = json.loads(path.read_text("utf-8"))
        del manifest["boardDraft"]
        path.write_text(json.dumps(manifest), "utf-8")
        legacy = {key: ready[key] for key in ("sourceDigest", "script", "shots")}
        with self.store.db(write=True) as db:
            db.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(legacy), jid))
        changed = self.store.update(source["id"], lambda p: p.update(name="后来的片名", brief="另一份简报"))
        destination = self.adopt(jid)
        self.assertNotEqual(source["id"], destination["id"])
        self.assertEqual((destination["name"], destination["brief"]), ("原计划", "原创意"))
        self.assertEqual(self.store.read(source["id"]), changed)
