import json
import re
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export
from studio.store import new_project, new_shot, uid


class FilmVersionTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        app = create_app(self.root)
        self.store, _ = app.extensions["studio"]
        self.client = app.test_client()
        html = self.client.get("/").get_data(as_text=True)
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)', html)[1]}
        project = new_project({"name": "成片选版", "ratio": "1:1", "quality": "480P"})
        self.a, self.b = [new_shot({"title": name, "line": name, "duration": 2}) for name in ("开场", "收尾")]
        for shot in (self.a, self.b):
            for _ in range(2):
                take = uid()
                key = "media/" + take + ".mp4"
                self.store.asset(key).touch()
                shot["takes"].append({"id": take, "file": key, "source": "本地导入"})
            shot["selected"] = shot["takes"][0]["id"]
        self.b["selected"] = self.b["takes"][1]["id"]
        project["shots"] = [self.b, self.a]
        with self.store.db(write=True) as db:
            self.project = self.store.put(db, project)
        self.url = "/api/projects/" + project["id"] + "/assemble"
        self.versions = {self.a["id"]: self.a["takes"][1]["id"], self.b["id"]: self.b["takes"][0]["id"]}

    def post(self, **overrides):
        data = {"mode": "film", "captions": True, "revision": self.project["revision"], "versions": self.versions}
        return self.client.post(self.url, headers=self.headers, json={**data, **overrides})

    def test_incomplete_stale_or_foreign_versions_never_start_a_job(self):
        self.assertEqual(self.client.post(self.url, headers=self.headers, json={"mode": "film"}).status_code, 400)
        self.assertEqual(self.post(revision=self.project["revision"]-1).status_code, 409)
        for invalid in (None, {}, [self.a["id"]], {**self.versions, uid(): uid()},
                        {**self.versions, self.a["id"]: self.b["takes"][0]["id"]}):
            self.assertEqual(self.post(versions=invalid).status_code, 400)
        self.assertEqual(self.post(mode="preview").status_code, 400)
        self.store.asset(self.b["takes"][0]["file"]).unlink()
        response = self.post()
        self.assertEqual(response.status_code, 400)
        self.assertIn("收尾", response.json["error"])
        self.assertFalse(self.store.jobs(self.project["id"]))
        self.assertEqual(self.project["shots"], self.store.read(self.project["id"])["shots"])

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_running_film_keeps_the_chosen_versions_and_timeline(self):
        for take, color in zip(self.a["takes"], ("red", "blue")):
            export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            f"color=c={color}:s=96x96:d=1:r=24", "-c:v", "libx264", str(self.store.asset(take["file"]))])
        for a_take, b_take in zip(self.a["takes"], self.b["takes"]):
            shutil.copyfile(self.store.asset(a_take["file"]), self.store.asset(b_take["file"]))

        started, release = threading.Event(), threading.Event()
        compose = export.compose
        def delayed(*args, **kwargs):
            started.set()
            if not release.wait(10):
                raise TimeoutError("test export gate")
            return compose(*args, **kwargs)

        with patch.object(export, "compose", side_effect=delayed):
            response = self.post()
            self.assertEqual(response.status_code, 202, response.json)
            jid = response.json["id"]
            try:
                self.assertTrue(started.wait(5))
                current = self.store.read(self.project["id"])
                self.assertEqual(current["shots"], self.project["shots"])
                self.store.update(current["id"], lambda p: p["shots"].reverse())
            finally:
                release.set()
            deadline = time.monotonic() + 30
            while self.store.job(jid)["status"] == "running" and time.monotonic() < deadline:
                time.sleep(.05)
        job = self.store.job(jid)
        self.assertEqual(job["status"], "done", job["message"])
        versions = json.loads(job["result"])["versions"]
        self.assertEqual([(v["shot"], v["take"], v["version"]) for v in versions],
                         [(self.b["id"], self.versions[self.b["id"]], 1), (self.a["id"], self.versions[self.a["id"]], 2)])
        out = self.root / "exports" / jid
        subtitles = (out / "subtitles.srt").read_text("utf-8-sig")
        self.assertLess(subtitles.index("收尾"), subtitles.index("开场"))
        for second, red in ((1, True), (3, False)):
            pixel = self.root / f"{second}.png"
            export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-ss", str(second), "-i",
                            str(out / "film.mp4"), "-frames:v", "1", "-vf", "scale=1:1", str(pixel)])
            with Image.open(pixel) as image:
                r, _, b = image.convert("RGB").getpixel((0, 0))
                self.assertTrue(r > b if red else b > r)
