import base64
import io
import re
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from app import create_app
from studio import audio_tool, voice_profiles, wan_tool
from studio.store import new_shot, uid
from test_soundtrack import tone


class VoiceProfileTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]}
        key = patch.object(self.agent, "upload_key", return_value="sk-ordinary-fixture")
        key.start()
        self.addCleanup(key.stop)
        self.sample = tone(360, 6)
        self.voice_id = audio_tool.SPEECH_MODEL + "-myvoice-example"

    def add(self, data=None, client=None):
        return (client or self.client).post("/api/voice-profiles", headers=self.headers, data={
            "name": "我的音色", "file": (io.BytesIO(self.sample if data is None else data), "sample.wav")})

    def refresh(self, pid):
        return self.client.post("/api/voice-profiles/" + pid + "/refresh", headers=self.headers, json={})

    def generate(self, project, sid, choice):
        return self.client.post("/api/projects/" + project + "/jobs", headers=self.headers, json={
            "kind": "speech", "audio": choice, "shot": sid, "revision": self.store.read(project)["revision"]})

    def test_rename_delete_and_reenroll_the_same_sample(self):
        replies = [{"output": {"voice_id": self.voice_id}}, {"output": {"status": "OK"}}]
        with patch.object(voice_profiles, "remote", side_effect=replies):
            profile = self.add().json
        url = "/api/voice-profiles/" + profile["id"]
        sample = self.client.get(url + "/sample").data
        self.assertTrue(sample)
        with patch.object(voice_profiles, "remote", side_effect=AssertionError):
            self.assertEqual(self.client.delete(url).status_code, 403)
            self.assertEqual(self.client.patch(url, json={"name": "新名"}).status_code, 403)
            for name in ("  ", "字" * 61, None):
                reply = self.client.patch(url, headers=self.headers, json={"name": name})
                self.assertEqual(reply.status_code, 400)
            renamed = {**profile, "name": "片头旁白"}
            reply = self.client.patch(url, headers=self.headers, json={"name": "  片头旁白  "})
            self.assertEqual(reply.json, renamed)
            self.assertEqual(self.client.get(url + "/sample").data, sample)
            self.assertEqual(voice_profiles.lookup(self.store, profile["id"])["voice_id"], self.voice_id)
            self.assertEqual(create_app(self.root).test_client().get("/api/voice-profiles").json, [renamed])
            self.assertEqual(self.add().json, renamed)
            self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 200)
            self.assertEqual(self.client.get(url + "/sample").status_code, 404)
            self.assertEqual(self.refresh(profile["id"]).status_code, 404)
            self.assertEqual(self.client.patch(url, headers=self.headers, json={"name": "旧音色"}).status_code, 404)
            self.assertEqual(create_app(self.root).test_client().get("/api/voice-profiles").json, [])
        with patch.object(voice_profiles, "remote", side_effect=replies):
            added = self.add().json
        self.assertNotEqual(added["id"], profile["id"])
        self.assertEqual(added["status"], "ready")

    def test_one_enrollment_reads_different_lines_across_projects_and_restart(self):
        def enroll(url, key, body, **kwargs):
            self.assertEqual((url, key, body["model"]), (voice_profiles.ENDPOINT, "sk-ordinary-fixture", "voice-enrollment"))
            inputs = body["input"]
            if inputs["action"] == "query_voice":
                self.assertEqual(inputs["voice_id"], self.voice_id)
                return {"output": {"status": "OK"}}
            self.assertEqual(inputs["action"], "create_voice")
            self.assertEqual(inputs["target_model"], audio_tool.SPEECH_MODEL)
            self.assertNotIn("text", inputs)
            header, data = inputs["audio"].split(",", 1)
            self.assertEqual(header, "data:audio/wav;base64")
            with wave.open(io.BytesIO(base64.b64decode(data))) as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (24000, 1, 2))
                self.assertAlmostEqual(wav.getnframes() / wav.getframerate(), 6, places=2)
            return {"output": {"voice_id": self.voice_id}}

        with patch.object(voice_profiles, "remote", side_effect=enroll) as remote:
            response = self.add()
            self.assertEqual(response.status_code, 200, response.json)
            profile = response.json
            self.assertEqual(profile["status"], "ready")
            self.assertEqual(self.add().json, profile)
            self.assertEqual(remote.call_count, 2)
        self.assertEqual(create_app(self.root).test_client().get("/api/voice-profiles").json, [profile])
        self.assertNotIn(self.voice_id, response.text)
        self.assertFalse(any((self.root / "media").iterdir()))
        p1 = self.store.list_projects()[0]["id"]
        p2 = self.client.post("/api/projects", headers=self.headers, json={"name": "第二个项目"}).json["id"]
        lines = ("今天早点回家。", "我们明天换个地方见。")
        def download(url, dest, validate):
            dest.write_bytes(tone(720, 1))
            validate(dest)
        reply = {"output": {"audio": {"url": "https://audio.invalid/tts"}}}
        with patch.object(self.agent, "require_ready"), patch.object(self.agent, "launch"), \
                patch.object(audio_tool, "remote", return_value=reply) as remote, patch.object(audio_tool, "download", download):
            for pid, line in zip((p1, p2), lines):
                shot = new_shot({"title": "对白", "line": line})
                self.store.update(pid, lambda p: p.update(shots=[shot]))
                response = self.generate(pid, shot["id"], {"profileId": profile["id"]})
                self.assertEqual(response.status_code, 201, response.json)
                jid = response.json["id"]
                folder = self.root / "runs" / jid
                manifest = (folder / "input.json").read_text("utf-8")
                self.assertNotIn("base64", manifest)
                self.assertNotIn("reference_audio", manifest)
                for _ in range(2):
                    audio_tool.run(folder, "speech", "sk-sp-plan-fixture")
                endpoint, key, body = remote.call_args.args
                self.assertEqual((endpoint, key), (audio_tool.SPEECH_URL, "sk-sp-plan-fixture"))
                self.assertEqual(body, {"model": audio_tool.SPEECH_MODEL,
                                        "input": {"text": line, "voice": self.voice_id, "format": "wav", "sample_rate": 24000}})
                self.agent.sync(self.store.job(jid))
                project = self.store.read(pid)
                dubbed = project["shots"][0]["dubbing"]
                self.assertEqual((dubbed["text"], dubbed["profileId"], dubbed["voiceName"]), (line, profile["id"], profile["name"]))
                self.assertEqual(project["narrationSource"], "shots")
                self.assertTrue(self.store.asset(dubbed["file"]).is_file())
            self.assertEqual(remote.call_count, 2)

    def test_pending_profile_is_not_used_and_uncertain_create_can_be_recovered(self):
        started, release = threading.Event(), threading.Event()
        prefix = []
        def uncertain(url, key, body, **kwargs):
            inputs = body["input"]
            if inputs["action"] == "create_voice":
                prefix.append(inputs["prefix"])
                started.set()
                if not release.wait(5):
                    raise AssertionError("test timed out")
                raise TimeoutError
            self.assertEqual((inputs["action"], inputs["prefix"]), ("list_voice", prefix[0]))
            return {"output": {"voice_list": [{"voice_id": audio_tool.SPEECH_MODEL + "-" + prefix[0] + "-recovered",
                             "target_model": audio_tool.SPEECH_MODEL, "status": "OK"}]}}
        with patch.object(voice_profiles, "remote", side_effect=uncertain):
            replies = []
            thread = threading.Thread(target=lambda: replies.append(self.add(client=self.app.test_client()).json))
            thread.start()
            try:
                self.assertTrue(started.wait(5))
                profile = self.add().json
                self.assertEqual(profile["status"], "pending")
                pid = self.store.list_projects()[0]["id"]
                shot = new_shot({"line": "稍等。"})
                self.store.update(pid, lambda p: p.update(shots=[shot]))
                with patch.object(self.agent, "launch", side_effect=AssertionError):
                    self.assertEqual(self.generate(pid, shot["id"], {"profileId": profile["id"]}).status_code, 422)
                    self.assertEqual(self.generate(pid, shot["id"], {"profileId": uid()}).status_code, 404)
                    self.assertEqual(self.generate(pid, shot["id"], {"voice": self.voice_id}).status_code, 400)
            finally:
                release.set()
                thread.join(5)
            self.assertEqual(replies, [profile])
            self.assertEqual(self.refresh(profile["id"]).json["status"], "ready")
            self.assertEqual(len(prefix), 1)

    def test_invalid_sample_and_key_never_reach_provider_and_definite_rejection_can_retry(self):
        with patch.object(voice_profiles, "remote", side_effect=AssertionError):
            for data in (b"invalid", tone(350, 1)):
                self.assertEqual(self.add(data).status_code, 400)
            with patch.object(self.agent, "upload_key", return_value="sk-sp-wrong"):
                self.assertEqual(self.add().status_code, 422)
        failure = wan_tool.ApiError(400, "bad sample data:audio/wav;base64,private-sample")
        with patch.object(voice_profiles, "remote", side_effect=[failure, {"output": {"voice_id": self.voice_id}},
                                                                 {"output": {"status": "DEPLOYING"}}, {"output": {"status": "OK"}}]):
            rejected = self.add()
            self.assertEqual(rejected.status_code, 422)
            self.assertNotIn("private-sample", rejected.text)
            self.assertEqual(self.client.get("/api/voice-profiles").json, [])
            pending = self.add().json
            self.assertEqual(pending["status"], "pending")
            self.assertEqual(self.refresh(pending["id"]).json["status"], "ready")

    def test_existing_recording_can_be_an_explicit_sample_longer_than_its_shot(self):
        pid = self.store.list_projects()[0]["id"]
        shot = new_shot({"duration": 2, "line": "台词和录音无关。"})
        file, ref = "media/" + uid() + ".wav", uid()
        self.store.asset(file).write_bytes(self.sample)
        shot["voiceReference"] = {"id": ref, "source": "file", "file": file}
        before = self.store.update(pid, lambda p: p.update(shots=[shot]))
        data = {"name": "旧录音中的我", "project": pid, "shot": shot["id"], "referenceId": ref}
        with patch.object(voice_profiles, "remote", side_effect=[
                {"output": {"voice_id": self.voice_id}}, {"output": {"status": "OK"}}]) as remote:
            invalid = self.client.post("/api/voice-profiles", headers=self.headers, json={**data, "referenceId": uid()})
            self.assertEqual(invalid.status_code, 409)
            remote.assert_not_called()
            profile = self.client.post("/api/voice-profiles", headers=self.headers, json=data).json
            self.assertEqual(profile["status"], "ready")
        self.assertEqual(self.store.read(pid), before)
        self.assertEqual(self.store.asset(file).read_bytes(), self.sample)
