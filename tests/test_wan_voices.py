import hashlib
import io
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from studio import audio_tool, export, quickfilm, recordings, reference_files, voice_profiles, wan_cast, wan_tool
from studio.store import Problem, new_shot, uid
from studio.vision import prompt_attachments
from test_assets import png
from test_soundtrack import amplitudes, tone


class WanVoiceTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        app = create_app(self.root)
        self.store, self.agent = app.extensions["studio"]
        self.client = app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.shot = new_shot({"title": "见面", "prompt": "两人在门口打招呼。", "line": "旧台词"})
        self.store.update(self.pid, lambda p: p.update(shots=[self.shot]))
        for attr, value in (("require_ready", None), ("launch", None), ("key", "sk-sp-test"), ("upload_key", "sk-test")):
            mocked = patch.object(self.agent, attr, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def voice(self, name, data=None, state="ready"):
        vid = uid()
        with self.store.db(write=True) as con:
            con.execute("""INSERT INTO voice_profiles(id,name,model,digest,voice_id,status,submitted,sample)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (vid, name, audio_tool.SPEECH_MODEL, vid, "provider-" + vid, state, time.time(), data))
        return "profile:" + vid

    def asset(self, name, voice="", category="character"):
        result = self.client.post("/api/assets", headers=self.headers, data={
            "name": name, "category": category, "voice": voice, "file": (io.BytesIO(png()), "pic.png")})
        self.assertEqual(result.status_code, 201, result.json)
        return result.json

    def job(self, roles=None, line=None, **options):
        data = {"kind": "video", "shot": self.shot["id"], "revision": self.store.read(self.pid)["revision"], **options}
        if roles is not None:
            data["cast"] = roles
        if line is not None:
            data["voiceLines"] = {self.shot["id"]: line}
        return self.client.post("/api/projects/" + self.pid + "/jobs", headers=self.headers, json=data)

    def test_delete_releases_character_defaults_and_preserves_rendered_dubbing(self):
        voice = self.voice("旁白", tone(330, 6))
        other = self.voice("旁白", tone(440, 6))
        hero, guest = self.asset("主角", voice), self.asset("客人", other)
        path = "media/" + uid() + ".wav"
        audio = tone(550, 2)
        self.store.asset(path).write_bytes(audio)
        dubbing = {"profileId": voice[8:], "voiceName": "旁白", "file": path, "text": "已录好的台词"}
        self.store.update(self.pid, lambda p: p["shots"][0].update(assetIds=[hero["id"], guest["id"]], dubbing=dubbing))
        url = "/api/voice-profiles/" + voice[8:]
        self.client.patch(url, headers=self.headers, json={"name": "新版主角音色"})
        role = {"assetId": hero["id"], "voice": voice}
        job = self.job([role])
        self.assertEqual(job.status_code, 201, job.json)
        jid = job.json["id"]
        self.assertEqual(quickfilm.read(self.root / "runs" / jid / "input.json")["voiceCast"][0]["name"], "新版主角音色")
        for state in ("running", "paused", "error"):
            self.store.set_job(jid, state, "")
            self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 409)
            self.assertEqual(self.store.read(self.pid)["shotAssets"][hero["id"]]["voice"], voice)
        self.store.set_job(jid, "done", "")
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 200)
        project = self.store.read(self.pid)
        self.assertEqual(project["shotAssets"][hero["id"]]["voice"], "")
        self.assertEqual(project["shotAssets"][guest["id"]]["voice"], other)
        self.assertEqual(project["shots"][0]["dubbing"], dubbing)
        self.assertEqual(self.store.asset(path).read_bytes(), audio)
        with self.assertRaises(Problem):
            self.store.add_job(self.pid, self.shot["id"], "video", "", voice_cast=[role])

    def test_image_finishing_after_voice_deletion_uses_automatic_casting(self):
        voice = self.voice("旧音色")
        image = {"name": "新人物", "category": "character", "prompt": "微笑的人物", "voice": voice}
        jid = self.agent.create(self.pid, "image", None, image=image)
        self.assertEqual(self.client.delete("/api/voice-profiles/" + voice[8:], headers=self.headers).status_code, 200)
        folder = self.root / "runs" / jid
        (folder / "asset.png").write_bytes(png())
        wan_tool.atomic_json(folder / "result.json", {"request_id": "test"})
        asset = next(a for a in self.client.get("/api/assets").json if a["id"] == jid)
        self.assertEqual((asset["name"], asset["voice"]), ("新人物", ""))

    def test_library_defaults_persist_and_wan_receives_each_selected_voice_and_new_lines(self):
        first_data, second_data = tone(260, 9), tone(490, 9)
        first, second = self.voice("低音", first_data), self.voice("高音", second_data)
        scene, a, b = self.asset("门厅", first, "scene"), self.asset("阿晴", first), self.asset("小林", second)
        self.assertEqual(scene["voice"], "")
        self.store.update(self.pid, lambda p: p["shots"][0].update(assetIds=[b["id"], scene["id"], a["id"]]))
        again = create_app(self.root).test_client()
        self.assertEqual(again.get("/api/projects/" + self.pid).json["shotAssets"][a["id"]]["voice"], first)
        self.assertEqual(again.get("/api/voice-profiles/" + second[8:] + "/sample").data, second_data)
        roles = [{"assetId": a["id"], "voice": second}, {"assetId": b["id"], "voice": first},
                 {"speaker": "画外音", "voice": second}]
        lines = "阿晴：到了。\n小林：欢迎！"
        result = self.job(roles, lines)
        self.assertEqual(result.status_code, 201, result.json)
        jid = result.json["id"]
        folder = self.root / "runs" / jid
        meta = quickfilm.read(folder / "input.json")
        self.assertEqual([r["image"] for r in meta["voiceCast"]], [3, 1, None])
        p = self.store.read(self.pid)
        self.assertEqual((p["shots"][0]["line"], p["shotAssets"][a["id"]]["voice"]), (lines, first))
        self.client.patch("/api/assets/" + a["id"], headers=self.headers, json={"voice": ""})
        endpoint = "/api/jobs/" + jid + "/voice-references"
        auth = {"X-Studio-Voice": self.agent.voice_token(jid)}
        self.assertEqual(self.client.post(endpoint, headers=self.headers, json={"voices": [first]}).status_code, 403)
        self.assertEqual(self.client.post(endpoint, headers=auth, json={"voices": ["longanlingxin"]}).status_code, 403)
        uploaded = []
        def upload(path, key):
            self.assertEqual(key, "sk-test")
            data = path.read_bytes()
            uploaded.append(data)
            return {"file_id": "file-" + str(len(uploaded)), "size": len(data), "head": hashlib.sha256(data[:32]).hexdigest()}
        def verified(key, record, digest):
            data = uploaded[int(record["file_id"].split("-")[1]) - 1]
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
            return {"url": "https://fixture.invalid/" + record["file_id"]}
        def resolve(part, voices):
            rejected = part / "voice-rejected.json"
            res = self.client.post(endpoint, headers=auth, json={
                "voices": voices, "rejected": quickfilm.read(rejected) if rejected.exists() else []})
            self.assertEqual(res.status_code, 200, res.json)
            return res.json["links"]
        with patch.object(reference_files, "upload", side_effect=upload), patch.object(reference_files, "verify_link", side_effect=verified), \
                patch.object(wan_tool, "voice_links", side_effect=resolve) as broker, \
                patch.object(audio_tool, "remote", side_effect=AssertionError), patch.object(wan_tool, "remote", side_effect=[
                    wan_tool.ApiError(400, "resource not found or inaccessible"), {"output": {"task_id": "wan-1"}}]) as remote:
            for _ in range(2):
                self.assertEqual(wan_tool.submit_once(folder, "sk-sp-test", meta), "wan-1")
            self.assertEqual((broker.call_count, remote.call_count), (2, 2))
            payload = remote.call_args.args[2]
        media = payload["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["reference_image"]*3 + ["reference_audio"]*2)
        self.assertEqual([m["url"] for m in media[-2:]], ["https://fixture.invalid/file-3","https://fixture.invalid/file-4"])
        self.assertEqual(uploaded, [recordings.wav_excerpt(second_data, 7.5), recordings.wav_excerpt(first_data, 7.5)]*2)
        prompt = payload["input"]["prompt"]
        for part in ["「阿晴」（图3中的人物）说话时，音色参考音频1", "「小林」（图1中的人物）说话时，音色参考音频2", "「画外音」说话时，音色参考音频1", lines]:
            self.assertIn(part, prompt)
        self.assertNotIn("口型", prompt)
        self.assertNotIn("profile:", json.dumps(payload))
        self.assertNotIn("https://", (folder / "input.json").read_text("utf-8"))
        with self.store.db() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM reference_uploads WHERE retired=1").fetchone()[0], 2)

    def test_invalid_assignments_are_atomic_and_automatic_uses_no_audio_reference(self):
        pending = self.voice("未就绪", state="pending")
        a = self.asset("小林")
        scene = self.asset("广场", category="scene")
        self.store.update(self.pid, lambda p: p["shots"][0].update(assetIds=[scene["id"]]))
        for roles in ([{"assetId": a["id"], "voice": "longanlufeng"}], [{"assetId": scene["id"], "voice": "longanlufeng"}],
                      [{"speaker": "小林", "voice": pending}], [{"speaker": "", "voice": "longanlingxin"}],
                      [{"speaker": str(i), "voice": self.voice(str(i))} for i in range(6)]):
            self.assertIn(self.job(roles, "不能被误保存").status_code, (400,422))
        self.assertEqual(self.store.read(self.pid)["shots"][0]["line"], "旧台词")
        self.assertEqual(self.store.jobs(self.pid), [])
        self.assertEqual(self.client.patch("/api/assets/" + a["id"], headers=self.headers, json={"voice": pending}).status_code, 422)
        result = self.job([])
        folder = self.root / "runs" / result.json["id"]
        with patch.object(wan_tool, "voice_links", side_effect=AssertionError), \
                patch.object(wan_tool, "remote", return_value={"output":{"task_id":"automatic"}}) as remote:
            wan_tool.submit_once(folder, "sk-sp-test", quickfilm.read(folder / "input.json"))
        self.assertEqual([m["type"] for m in remote.call_args.args[2]["input"]["media"]], ["reference_image"])

    def test_quick_film_cast_follows_each_shots_own_image_order(self):
        a, b = self.asset("阿晴"), self.asset("小林")
        roles = [{"assetId": a["id"], "voice": "longanlingxin"}, {"assetId": b["id"], "voice": "longanlufeng"}]
        args = {"assetIds": [a["id"], b["id"]], "target": 10, "requestId": uid(), "cast": roles}
        result = self.client.post("/api/quick-films", headers=self.headers, json=args)
        self.assertEqual(result.status_code, 201, result.json)
        self.assertEqual(self.client.post("/api/quick-films", headers=self.headers, json=args).json, result.json)
        jid = result.json["id"]
        folder = self.root / "runs" / jid
        meta = quickfilm.read(folder / "input.json")
        context = json.loads(prompt_attachments(folder, True)[0]["resource"]["text"])
        self.assertEqual([r["speaker"] for r in context["voiceCast"]], ["阿晴", "小林"])
        self.assertNotIn("voice", context["voiceCast"][0])
        board = {"script":"两人相遇", "shots":[{"duration":4,"prompt":"小林挥手","images":[2],"line":"小林：来了。"},
                                             {"duration":6,"prompt":"小林停步，阿晴点头","images":[2,1],"line":"阿晴：好。"}]}
        project = quickfilm.storyboard(meta, board, jid)
        parts = quickfilm.requests_for(meta, project)
        self.assertEqual([[(r["speaker"], r["image"]) for r in part["voiceCast"]] for part in parts],
                         [[("阿晴",2),("小林",1)]])
        self.assertIn("小林：来了。", parts[0]["prompt"])
        self.assertEqual([len(wan_tool.voice_prompt(part)[1]) for part in parts], [2])

    def test_quick_film_plans_enough_segments_for_distinct_voices(self):
        people = [self.asset("角色" + str(i)) for i in range(6)]
        roles = [{"assetId":a["id"], "voice":self.voice(a["name"])} for a in people]
        args = {"assetIds":[a["id"] for a in people], "target":15, "requestId":uid(), "cast":roles}
        response = self.client.post("/api/quick-films", headers=self.headers, json=args)
        self.assertEqual(response.status_code,201,response.json)
        folder = self.root/"runs"/response.json["id"]
        meta = quickfilm.read(folder/"input.json")
        self.assertEqual(meta["segmentDurations"],[8,7])
        context = json.loads(prompt_attachments(folder,True)[0]["resource"]["text"])
        self.assertEqual([r["voiceGroup"] for r in context["voiceCast"]], list(range(1,7)))

    def test_existing_voice_can_supply_a_shareable_sample_once_and_native_dub_can_be_replaced(self):
        key = self.voice("旧音色")
        role = [{"speaker":"旁白","voice":key}]
        jid = self.job(role).json["id"]
        datum = tone(660, 2)
        link = "https://example.invalid/tts.wav"
        def download(url, dest, validate):
            self.assertEqual(url, link)
            dest.write_bytes(datum)
            validate(dest)
        with patch.object(audio_tool, "remote", return_value={"output":{"audio":{"url":link}}}) as tts, \
                patch.object(audio_tool, "download", side_effect=download) as transfer, \
                patch.object(reference_files, "verify_bytes") as verify:
            for _ in range(2):
                self.assertEqual(wan_cast.references(self.store, jid, [key], [], "sk-sp-test", ""), [link])
            self.assertEqual((tts.call_count, transfer.call_count), (1,1))
            verify.assert_called_with(link, hashlib.sha256(datum).hexdigest(), len(datum))
            self.assertEqual(tts.call_args.args[2]["input"]["voice"], "provider-" + key[8:])
        self.assertTrue(voice_profiles.profiles(self.store)[0]["hasSample"])
        with self.assertRaises(Problem):
            wan_cast.references(self.store, jid, [key], [hashlib.sha256(link.encode()).hexdigest()], "sk-sp-test", "")
        take = {"id":"v", "file":"movie", "voiceCast":role, "baseDubbing":"old"}
        shot = {**self.shot, "selected":"v","takes":[take],"dubbing":{"file":"old","text":"旧台词"}}
        self.assertIsNone(export.shot_voice(shot))
        shot["dubbing"]["file"] = "new"
        self.assertIs(export.shot_voice(shot), shot["dubbing"])

    @unittest.skipUnless(export.ffmpeg(), "requires FFmpeg")
    def test_selected_native_take_keeps_its_dialogue_and_new_dub_replaces_it_once(self):
        project = self.store.read(self.pid)
        project.update(quality="480P", narrationSource="shots")
        shot = project["shots"][0]
        take = {"id":"native", "file":"movie.mp4", "voiceCast":[{"speaker":"小林"}], "baseDubbing":"earlier.wav"}
        shot.update(takes=[take], selected="native", duration=2, dubbing={"file":"earlier.wav","text":shot["line"],"duration":2})
        export.command([export.ffmpeg(), "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=128x96:r=12",
                        "-f", "lavfi", "-i", "sine=frequency=310", "-t", "2", "-c:v", "libx264", "-c:a", "aac",
                        str(self.root / "movie.mp4")])
        (self.root / "earlier.wav").write_bytes(tone(610, 2))
        (self.root / "later.wav").write_bytes(tone(830, 2))
        for dub, gain, expected in (("earlier.wav", 0, 0), ("later.wav", 100, 2)):
            shot["dubbing"]["file"] = dub
            dest = self.root / ("cut-" + dub)
            export.compose(project, dest, lambda key: self.root / key, lambda _: None, False,
                           levels={"original":100, "music":0, "narration":gain})
            measured = amplitudes(dest / "film.mp4", .5, (310,610,830))
            self.assertGreater(measured[expected], 1000)
            self.assertTrue(all(gain < 100 for i,gain in enumerate(measured) if i != expected), measured)

    def test_uncertain_wan_submission_does_not_repeat_or_reissue_samples(self):
        role = [{"speaker":"旁白", "voice":"longanlingxin"}]
        jid = self.job(role).json["id"]
        folder = self.root / "runs" / jid
        meta = quickfilm.read(folder / "input.json")
        with patch.object(wan_tool, "voice_links", return_value=["https://fixture.invalid/sample"]) as broker, \
                patch.object(wan_tool, "remote", side_effect=TimeoutError) as remote:
            with self.assertRaises(TimeoutError):
                wan_tool.submit_once(folder, "sk-sp-test", meta)
            with self.assertRaisesRegex(RuntimeError, "核对"):
                wan_tool.submit_once(folder, "sk-sp-test", meta)
        self.assertEqual((remote.call_count,broker.call_count), (1,1))

    def test_rough_cut_preserves_shot_order_and_manual_speaker(self):
        other = new_shot({"title":"回望","visual":"小林回头","line":"旧的第二句"})
        self.store.update(self.pid, lambda p: p["shots"].append(other))
        lines = {self.shot["id"]:"旁白：清晨。", other["id"]:"旁白：他走远了。"}
        role = [{"speaker":"旁白","voice":"longanlufeng"}]
        result = self.job(role, kind="rough", shot=None, voiceLines=lines)
        self.assertEqual(result.status_code, 201, result.json)
        folder = self.root / "runs" / result.json["id"]
        meta = quickfilm.read(folder / "input.json")
        payload = wan_tool.payload(folder, meta, ["https://fixture.invalid/narrator.wav"])
        self.assertIn("第1镜：旁白：清晨。\n第2镜：旁白：他走远了。", payload["input"]["prompt"])
        self.assertEqual([s["line"] for s in self.store.read(self.pid)["shots"]], list(lines.values()))
