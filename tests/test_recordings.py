import io
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export, recordings, reference_files, wan_tool
from studio.store import new_shot, uid
from test_soundtrack import amplitudes, tone


class RecordingTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        app = create_app(self.root)
        self.store, self.agent = app.extensions["studio"]
        self.client = app.test_client()
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]}
        self.pid = self.store.list_projects()[0]["id"]
        self.path = "/api/projects/" + self.pid
        shot = new_shot({"title": "台词", "line": "欢迎回家。", "duration": 2})
        self.sid = shot["id"]
        self.store.update(self.pid, lambda p: p.update(shots=[shot], quality="480P", ratio="1:1"))
        environment = patch.dict(os.environ, {recordings.UPLOAD_ENV: ""})
        environment.start()
        self.addCleanup(environment.stop)

    def add_video(self):
        tid = uid()
        key = "media/" + tid + ".mp4"
        export.command([export.ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=24:d=2",
                        "-f", "lavfi", "-i", "sine=frequency=480:duration=2", "-c:v", "libx264",
                        "-c:a", "aac", str(self.store.asset(key))])
        self.store.update(self.pid, lambda p: p["shots"][0].update(selected=tid, takes=[{"id": tid, "file": key, "source": "本地导入"}]))
        return tid, self.store.asset(key)

    def test_upload_and_signed_download_use_separate_credentials(self):
        save = lambda body: self.client.post("/api/settings", headers=self.headers, json=body)
        self.assertEqual(save({"uploadKey": "sk-sp-fixture"}).status_code, 400)
        result = save({"uploadKey": "sk-media-only-fixture"})
        self.assertTrue(result.json["hasUploadKey"])
        self.assertNotIn("sk-media-only-fixture", result.text + self.agent.config_file.read_text())
        self.assertFalse(save({"uploadKey": ""}).json["hasUploadKey"])
        wav = self.root / "recording.wav"
        wav.write_bytes(tone(300, 1))
        calls = []
        signed = "http://fixture.oss-cn-beijing.aliyuncs.com/private.wav?Expires=" + str(int(time.time()+1800)) + "&Signature=fixture"
        def respond(req, timeout=None):
            calls.append(dict((k.lower(), v) for k,v in req.header_items()))
            if req.full_url == reference_files.FILES:
                body = b"".join(req.data)
                self.assertEqual(len(body), int(calls[-1]["content-length"]))
                self.assertIn(wav.read_bytes(), body)
                self.assertIn(b'inference\r\n', body)
                return io.BytesIO(b'{"data":{"uploaded_files":[{"file_id":"fixture"}]}}')
            if req.full_url == reference_files.FILES + "/fixture":
                return io.BytesIO(json.dumps({"data":{"size":wav.stat().st_size, "url":signed}}).encode())
            if req.full_url == wan_tool.SUBMIT:
                return io.BytesIO(b"{}")
            self.assertEqual(req.full_url, signed.replace("http:", "https:"))
            self.assertEqual(calls[-1]["range"], "bytes=0-31")
            sample = io.BytesIO(wav.read_bytes()[:32])
            sample.status = 206
            return sample
        with patch.object(reference_files, "open_request", side_effect=respond), patch("urllib.request.urlopen", side_effect=respond):
            record = reference_files.upload(wav, "upload-only")
            address = reference_files.verify_link("upload-only", record)["url"]
            wan_tool.remote(wan_tool.SUBMIT, "plan-only", {"input": {"media": [{"url": address}]}})
        self.assertEqual([h.get("authorization") for h in calls], ["Bearer upload-only", "Bearer upload-only", None, "Bearer plan-only"])
        self.assertNotIn("x-dashscope-ossresourceresolve", calls[-1])

    def test_old_recording_job_is_read_only_and_completed_video_can_still_be_imported(self):
        tid, clip = self.add_video()
        revision = self.store.read(self.pid)["revision"]
        with patch.object(wan_tool, "remote", side_effect=AssertionError("unexpected network call")):
            new = self.client.post(self.path + "/jobs", headers=self.headers,
                                   json={"kind": "lipsync", "shot": self.sid, "revision": revision})
            self.assertEqual(new.status_code, 410)
            jid = self.store.add_job(self.pid, self.sid, "lipsync", "历史任务")
            run = self.root / "runs" / jid
            run.mkdir(exist_ok=True)
            meta = {"prompt": "旧对白", "recording": {"id": uid(), "baseTake": tid, "baseSelected": tid}}
            wan_tool.atomic_json(run / "input.json", meta)
            for path in ("/resume", "/chat/connect"):
                response = self.client.post("/api/jobs/" + jid + path, headers=self.headers, json={})
                self.assertEqual(response.status_code, 410)
            with self.assertRaisesRegex(ValueError, "已停用"):
                wan_tool.submit_once(run, "sk-sp-fixture", meta)
            self.assertEqual(self.client.get("/api/jobs/" + jid + "/chat").status_code, 200)
            shutil.copyfile(clip, run / "video.mp4")
            wan_tool.atomic_json(run / "result.json", {"task_id": "already-finished"})
            self.agent.sync(self.store.job(jid))
            entry = next(j for j in self.client.get("/api/history").json if j["id"] == jid)
            self.assertEqual(entry["status"], "done")
            self.assertTrue(self.store.asset(entry["file"]).is_file())

    def test_old_local_recording_is_ignored_when_generating_an_ordinary_video(self):
        self.store.update(self.pid, lambda p: p["shots"][0].update(
            visual="办公室全景", voiceReference={"id": uid(), "source": "file", "file": "media/old.wav"}))
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"):
            response = self.client.post(self.path + "/jobs", headers=self.headers,
                                        json={"kind": "video", "shot": self.sid})
        self.assertEqual(response.status_code, 201, response.json)
        run = self.root / "runs" / response.json["id"]
        spec = json.loads((run / "input.json").read_text("utf-8"))
        self.assertNotIn("recording", spec)
        self.assertFalse((run / "reference-sources.json").exists())
        self.assertNotIn("media", wan_tool.payload(run, spec)["input"])

    def test_cut_uses_embedded_dialogue_once_at_narration_level(self):
        tid, _ = self.add_video()
        voice = "media/" + uid() + ".wav"
        self.store.asset(voice).write_bytes(tone(900, 2))
        p = self.store.read(self.pid)
        p["narrationSource"] = "shots"
        shot = p["shots"][0]
        shot.update(dubbing={"file": voice, "duration": 2, "text": shot["line"]})
        shot["takes"].append({"id": "edited", "file": shot["takes"][0]["file"], "lipSync": {"baseTake": tid}})
        for version, narration, freqs in (("edited", 60, (True, False)), (tid, 60, (False, True)), ("edited", 0, (False, False))):
            shot["selected"] = version
            levels = {"original": 0, "music": 0, "narration": narration}
            dest = self.root / (version + str(narration))
            export.compose(p, dest, self.store.asset, lambda _: None, False, levels=levels)
            amp = amplitudes(dest / "film.mp4", .5, (480, 900))
            self.assertEqual(tuple(a > 150 for a in amp), freqs, amp)
        # A newly generated line deliberately replaces even dialogue baked into an old take.
        shot["dubbing"]["useForExport"] = True
        shot["selected"] = "edited"
        dest = self.root / "replacement"
        export.compose(p, dest, self.store.asset, lambda _: None, False,
                       levels={"original": 100, "music": 0, "narration": 80})
        original, replacement = amplitudes(dest / "film.mp4", .5, (480, 900))
        self.assertLess(original, 100)
        self.assertGreater(replacement, 2000)
