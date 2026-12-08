import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from studio import audio_tool, export
from studio.store import new_shot, uid
from test_soundtrack import amplitudes, tone


class AudioGenerationTests(unittest.TestCase):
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
        self.a = new_shot({"title": "开头", "line": "欢迎回家。", "duration": 2})
        self.b = new_shot({"title": "收尾", "line": "新年快乐。", "duration": 2})
        self.store.update(self.pid, lambda p: p.update(shots=[self.a, self.b], ratio="1:1", quality="480P"))

    def submit(self, kind, audio, shot=None):
        p = self.store.read(self.pid)
        return self.client.post(self.path + "/jobs", headers=self.headers,
                                json={"kind": kind, "audio": audio, "shot": shot, "revision": p["revision"]})

    def wait_job(self, jid, state):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            row = self.store.job(jid)
            if row["status"] == state:
                return row
            time.sleep(.025)
        self.fail(self.store.job(jid)["message"])

    def test_keys_are_separate_and_never_returned(self):
        with patch.dict(os.environ, {"BAILIAN_TOKEN_PLAN_API_KEY":"", "TOKEN_PLAN_API_KEY":"", audio_tool.MUSIC_ENV:""}):
            update = lambda body: self.client.post("/api/settings", headers=self.headers, json=body)
            self.assertEqual(self.submit("music", {"prompt":"弦乐"}).status_code, 400)
            self.assertEqual(update({"musicKey":"sk-sp-test-bailian"}).status_code, 400)
            response = update({"key":"sk-sp-test-bailian", "musicKey":"tokenhub-test-separate"})
            self.assertEqual(response.status_code, 200, response.json)
            self.assertTrue(response.json["hasKey"] and response.json["hasMusicKey"])
            self.assertEqual(list(response.json["speechVoices"].keys()), sorted(audio_tool.VOICES))
            for value in ("sk-sp-test-bailian", "tokenhub-test-separate"):
                self.assertNotIn(value, response.text)
                self.assertNotIn(value, self.agent.config_file.read_text("utf-8"))
            response = update({"musicKey":""})
            self.assertFalse(response.json["hasMusicKey"])
            self.assertTrue(response.json["hasKey"])

    def test_speech_worker_selects_voice_and_never_applies_an_obsolete_line(self):
        voice = "longanlufeng"
        def download(url, dest, validate):
            dest.write_bytes(tone(610, .65))
            validate(dest)
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"), \
                patch.object(audio_tool, "remote", return_value={"output":{"audio":{"url":"https://audio.invalid/test"}},
                                                                 "request_id":"test-speech"}) as remote, \
                patch.object(audio_tool, "download", side_effect=download):
            self.assertEqual(self.submit("speech", {"voice":"invalid"}, self.a["id"]).status_code, 400)
            self.assertEqual(self.submit("speech", {"voice":voice}).status_code, 400)
            reply = self.submit("speech", {"voice":voice}, self.b["id"])
            self.assertEqual(reply.status_code, 201, reply.json)
            jid = reply.json["id"]
            folder = self.root / "runs" / jid
            self.assertIn("run-speech" if os.name == "nt" else "--speech-worker",
                          (folder/".qwen/commands/studio-task.md").read_text("utf-8"))
            self.assertEqual(self.submit("speech", {"voice":voice}, self.b["id"]).status_code, 409)
            audio_tool.run(folder, "speech", "sk-sp-test")
            audio_tool.run(folder, "speech", "sk-sp-test")
            remote.assert_called_once()
            endpoint, key, payload = remote.call_args.args
            self.assertEqual((endpoint, key), (audio_tool.SPEECH_URL, "sk-sp-test"))
            self.assertEqual(payload, {"model":audio_tool.SPEECH_MODEL,
                                       "input":{"text":"新年快乐。","voice":voice,"format":"wav","sample_rate":24000}})
            self.client.get(self.path + "/jobs")
            p = self.store.read(self.pid)
            self.assertNotIn("dubbing", p["shots"][0])
            dub = p["shots"][1]["dubbing"]
            self.assertEqual((dub["voice"], dub["duration"], p["narrationSource"]), (voice, .65, "shots"))
            self.assertTrue(self.store.asset(dub["file"]).is_file())
            next_job = self.submit("speech", {"voice":voice}, self.b["id"]).json["id"]
            self.store.update(self.pid, lambda doc: doc["shots"][1].update(line="改过的台词"))
            audio_tool.run(self.root/"runs"/next_job, "speech", "sk-sp-test")
            self.client.get(self.path + "/jobs")
            edited = self.store.read(self.pid)["shots"][1]
            self.assertEqual(edited["dubbing"], dub)
            self.assertIsNone(export.current_dubbing(edited))
            history = next(j for j in self.client.get("/api/history").json if j["id"] == next_job)
            self.assertEqual(history["status"], "done")
            file = json.loads(history["result"])["audioFile"]
            self.assertNotEqual(file, dub["file"])
            with self.client.get("/media/" + file) as saved:
                self.assertEqual(saved.status_code, 200)

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_music_download_retry_uses_the_receipt_and_keeps_a_new_user_selection(self):
        music = self.root / "sample.mp3"
        export.command([export.ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "sine=frequency=760:duration=1", str(music)])
        release, started = threading.Event(), threading.Event()
        reply = {"base_resp":{"status_code":0}, "data":{"status":2,"audio":"https://audio.invalid/score"},
                 "request_id":"test-music"}
        def submit(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return reply
        attempts = 0
        def download(url, target, validate):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise IOError("模拟下载中断")
            target.write_bytes(music.read_bytes())
            validate(target)
        with patch.object(self.agent, "music_key", return_value="tokenhub-test"), \
                patch.object(self.agent, "require_ready", side_effect=AssertionError("配乐不依赖百炼")), \
                patch.object(audio_tool, "remote", side_effect=submit) as remote, \
                patch.object(audio_tool, "download", side_effect=download):
            self.assertEqual(self.submit("music", {"prompt":"   "}).status_code, 400)
            response = self.submit("music", {"prompt":"轻快钢琴，片尾收束"})
            self.assertEqual(response.status_code, 201, response.json)
            jid = response.json["id"]
            self.assertTrue(started.wait(5))
            try:
                self.assertEqual(self.submit("music", {"prompt":"再次提交"}).status_code, 409)
            finally:
                release.set()
            self.wait_job(jid, "error")
            self.assertIsNone(self.store.read(self.pid).get("music"))
            retried = self.submit("music", {"prompt":"轻快钢琴，片尾收束"})
            self.assertEqual(retried.status_code, 201, retried.json)
            self.assertEqual(retried.json["id"], jid)
            self.wait_job(jid, "error")
            self.assertEqual(self.client.post("/api/jobs/"+jid+"/resume", headers=self.headers, json={}).status_code, 200)
            done = self.wait_job(jid, "done")
            remote.assert_called_once()
            endpoint, key, payload = remote.call_args.args
            self.assertEqual((endpoint, key), (audio_tool.MUSIC_URL, "tokenhub-test"))
            self.assertTrue(payload["is_instrumental"])
            self.assertEqual((payload["model"], payload["prompt"], payload["output_format"]),
                             (audio_tool.MUSIC_MODEL, "轻快钢琴，片尾收束", "url"))
            file = json.loads(done["result"])["audioFile"]
            self.assertEqual(self.store.read(self.pid)["music"], file)
            self.assertNotIn("https:", done["result"])
            self.assertEqual(self.client.get("/api/jobs/"+jid+"/chat").status_code, 404)
            release.clear(); started.clear()
            jid2 = self.submit("music", {"prompt":"换成古筝"}).json["id"]
            self.assertTrue(started.wait(5))
            try:
                with music.open("rb") as fp:
                    changed = self.client.post(self.path+"/upload", headers=self.headers,
                                               data={"kind":"music","file":(fp,"自己选择.mp3")})
                self.assertEqual(changed.status_code, 200, changed.json)
            finally:
                release.set()
            self.wait_job(jid2, "done")
            reopened = create_app(self.root).test_client().get(self.path).json
            self.assertEqual(reopened["music"], changed.json["music"])
            self.assertNotEqual(json.loads(self.store.job(jid2)["result"])["audioFile"], reopened["music"])

    def test_lost_submission_response_does_not_repeat_a_paid_request(self):
        folder = self.root/"unfinished"
        folder.mkdir()
        with patch.object(audio_tool, "remote", side_effect=TimeoutError) as remote:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "核对"):
                    audio_tool.request_audio(folder, "music", "tokenhub-test", {"prompt":"钢琴"})
            remote.assert_called_once()

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_rendered_voices_follow_cut_order_and_fit_inside_their_own_shots(self):
        def audio(hz, seconds):
            key = "media/"+uid()+".wav"
            self.store.asset(key).write_bytes(tone(hz, seconds))
            return key
        self.a["dubbing"] = {"text":self.a["line"], "duration":3, "file":audio(550, 3)}
        self.b["dubbing"] = {"text":self.b["line"], "duration":.6, "file":audio(950, .6)}
        stale = new_shot({"line":"改过的文字", "duration":2})
        stale["dubbing"] = {**self.a["dubbing"], "text":"旧文字"}
        p = self.store.update(self.pid, lambda doc: doc.update(shots=[self.b, stale, self.a], narrationSource="shots",
                                                               music=audio(1400,.3), narration=audio(1700,2)))
        mix = {"original":0, "music":20, "narration":80}
        response = self.client.post(self.path+"/export", headers=self.headers,
                                    json={"mode":"preview","captions":True,"audioMix":mix,"narrationSource":"shots"})
        self.assertEqual(response.status_code, 202, response.json)
        jid = response.json["id"]
        self.wait_job(jid, "done")
        film = self.root/"exports"/jid/"film.mp4"
        frequencies = (550, 950, 1400, 1700)
        for offset, audible in ((.1, 950), (1.2, None), (2.5, None), (4.2, 550), (5.5, 550)):
            values = dict(zip(frequencies, amplitudes(film, offset, frequencies)))
            self.assertGreater(values[1400], 350)
            if audible:
                self.assertGreater(values[audible], 2200)
            for hz in set(frequencies) - {1400, audible}:
                self.assertLess(values[hz], 90, (offset, values))
        response = self.client.post(self.path+"/export", headers=self.headers,
                                    json={"mode":"preview","audioMix":mix,"narrationSource":"file"})
        self.assertEqual(response.status_code, 202, response.json)
        jid = response.json["id"]
        self.wait_job(jid, "done")
        values = amplitudes(self.root/"exports"/jid/"film.mp4", .2, frequencies)
        self.assertGreater(values[3], 2200)
        self.assertLess(values[1], 90)
        self.assertEqual(self.store.read(self.pid)["narrationSource"], "file")
        self.assertEqual(self.store.read(self.pid)["shots"], p["shots"])
