import re
import tempfile
import unittest
from pathlib import Path

from app import create_app
from studio.store import Problem, uid


class ShotDeletionTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        app = create_app(self.root)
        self.store, _ = app.extensions["studio"]
        self.client = app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.url = "/api/projects/" + self.pid + "/shots"
        self.project = self.store.read(self.pid)
        self.ids = [s["id"] for s in self.project["shots"]]
        self.rev = self.project["revision"]

    def delete(self, ids, revision):
        return self.client.delete(self.url, headers=self.headers, json={"ids": ids, "revision": revision})

    def test_selected_shots_removed_once_and_media_and_exports_still_playable(self):
        first, second, third, fourth = self.ids
        take = {"id": uid(), "file": "media/" + uid() + ".mp4", "source": "本地导入"}
        self.store.asset(take["file"]).write_bytes(b"clip")
        for s in self.project["shots"][:2]:
            s.update(takes=[take], selected=take["id"])
        with self.store.db(write=True) as db:
            p = self.store.put(db, self.project)
        job = self.store.add_job(self.pid, None, "export", "")
        self.store.set_job(job, "done", "")
        film = self.root / "exports" / job / "film.mp4"
        film.parent.mkdir()
        film.write_bytes(b"film")

        rev = p["revision"]
        response = self.delete([fourth, second], rev)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["revision"], rev + 1)
        self.assertEqual([s["id"] for s in response.json["shots"]], [first, third])
        self.assertEqual(response.json["shots"], [p["shots"][0], p["shots"][2]])
        self.assertEqual(self.store.read(self.pid)["shots"], response.json["shots"])
        self.assertEqual(self.store.list_projects()[0]["duration"], sum(s["duration"] for s in response.json["shots"]))
        for url, content in (("/media/" + take["file"], b"clip"), (f"/api/exports/{job}/film.mp4", b"film")):
            with self.client.get(url) as media:
                self.assertEqual(media.status_code, 200)
                self.assertEqual(media.data, content)

    def test_revision_invalid_selection_and_active_jobs_leave_whole_selection_intact(self):
        a, b, c, _ = self.ids
        self.assertEqual(self.client.delete(self.url, json={"ids": [a]}).status_code, 403)
        for ids, revision, status in (([a, b], self.rev - 1, 409), ([a, uid()], self.rev, 404),
                                      ([], self.rev, 400), ([a, a], self.rev, 400), ([a, {}], self.rev, 400)):
            self.assertEqual(self.delete(ids, revision).status_code, status)
        blocker = self.store.add_job(self.pid, b, "prompt", "")
        for status in ("running", "ready", "paused"):
            self.store.set_job(blocker, status, "")
            rejected = self.delete([a, b], self.rev)
            self.assertEqual(rejected.status_code, 409)
            self.assertIn(self.project["shots"][1]["title"], rejected.json["error"])
        self.assertEqual(self.store.read(self.pid), self.project)
        self.store.set_job(blocker, "closed", "")
        self.store.add_job(self.pid, c, "video", "")
        self.assertEqual(self.delete([a, b], self.rev).status_code, 200)
        with self.assertRaises(Problem) as missing:
            self.store.add_job(self.pid, b, "video", "")
        self.assertEqual(missing.exception.status, 404)

    def test_single_delete_then_delete_all_survives_reopen(self):
        response = self.client.delete(self.url + "/" + self.ids[-1], headers=self.headers, json={"revision": self.rev})
        self.assertEqual(response.status_code, 200)
        rev = response.json["revision"]
        self.assertEqual(self.delete(self.ids[:-1], rev).json["shots"], [])
        reopened = create_app(self.root).test_client()
        self.assertEqual(reopened.get("/api/projects/" + self.pid).json["shots"], [])
        summary = reopened.get("/api/projects").json[0]
        self.assertEqual((summary["count"], summary["duration"]), (0, 0))
