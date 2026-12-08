import io
import math
import re
import tempfile
import time
import unittest
import wave
from array import array
from pathlib import Path

from app import create_app
from studio import export
from studio.store import new_shot, uid


def tone(frequency, duration):
    rate = 16000
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        samples = (int(6000 * math.sin(2 * math.pi * frequency * i / rate)) for i in range(round(rate * duration)))
        wav.writeframes(array("h", samples).tobytes())
    return data.getvalue()


def amplitudes(path, start, frequencies):
    sample = path.parent / "sample.wav"
    export.command([export.ffmpeg(), "-nostdin", "-v", "error", "-y", "-ss", str(start), "-i", str(path),
                    "-t", "0.25", "-vn", "-ac", "1", "-ar", "16000", str(sample)])
    with wave.open(str(sample), "rb") as wav:
        rate = wav.getframerate()
        samples = array("h", wav.readframes(wav.getnframes()))
    values = []
    for hz in frequencies:
        step = 2 * math.pi * hz / rate
        x = sum(v * math.cos(step * i) for i, v in enumerate(samples))
        y = sum(v * math.sin(step * i) for i, v in enumerate(samples))
        values.append(2 * math.hypot(x, y) / len(samples))
    return values


class SoundtrackTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        app = create_app(self.root)
        self.store, _ = app.extensions["studio"]
        self.client = app.test_client()
        token = re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]
        self.headers = {"X-Studio-Token": token}
        self.pid = self.store.list_projects()[0]["id"]
        self.url = "/api/projects/" + self.pid

    def upload(self, key, audio, **fields):
        return self.client.post(self.url + "/upload", headers=self.headers, data={
            "kind": key, "file": (io.BytesIO(audio), key+".wav"), **fields})

    def test_bad_levels_missing_tracks_and_stale_uploads_do_not_change_project(self):
        p = self.store.read(self.pid)
        mix = {"original": 100, "music": 0, "narration": 0}
        for invalid in (None, {}, {**mix, "music": 25}, {**mix, "original": False}, {**mix, "narration": 101}):
            res = self.client.post(self.url+"/export", headers=self.headers, json={"mode": "preview", "audioMix": invalid})
            self.assertEqual(res.status_code, 400, invalid)
        files = set((self.root / "media").iterdir())
        self.assertEqual(self.upload("music", tone(800, .1), revision=str(p["revision"]-1)).status_code, 409)
        if export.ffmpeg():
            self.assertEqual(self.upload("narration", b"invalid").status_code, 400)
            self.assertEqual(self.upload("music", tone(800, 0)).status_code, 400)
        self.assertEqual(set((self.root / "media").iterdir()), files)
        self.assertEqual(self.store.read(self.pid), p)
        self.assertEqual(self.store.jobs(self.pid), [])

    @unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
    def test_replacing_and_remixing_existing_take_produces_the_expected_audio(self):
        shot = new_shot({"title": "配音测试", "line": "新台词", "duration": 3})
        tid = uid()
        key = f"media/{tid}.mp4"
        export.command([export.ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=24:d=3",
                        "-f", "lavfi", "-i", "sine=frequency=320:duration=3", "-c:v", "libx264",
                        "-c:a", "aac", str(self.store.asset(key))])
        shot.update(takes=[{"id": tid, "file": key}], selected=tid)
        self.store.update(self.pid, lambda p: p.update(shots=[shot], quality="480P", ratio="1:1"))
        self.assertEqual(self.upload("music", tone(800, .25)).status_code, 200)
        self.assertEqual(self.upload("narration", tone(1440, .8)).status_code, 200)
        p = self.store.read(self.pid)
        self.assertEqual(export.audio_levels(p, {"narration": True}, self.store.asset),
                         {"original": 40, "music": 0, "narration": 100})

        def finish(levels):
            current = self.store.read(self.pid)
            response = self.client.post(self.url+"/assemble", headers=self.headers, json={
                "versions": {shot["id"]: tid}, "revision": current["revision"], "captions": True, "audioMix": levels})
            self.assertEqual(response.status_code, 202, response.json)
            jid = response.json["id"]
            deadline = time.monotonic() + 30
            while self.store.job(jid)["status"] == "running" and time.monotonic() < deadline:
                time.sleep(.05)
            job = self.store.job(jid)
            self.assertEqual(job["status"], "done", job["message"])
            return self.root / "exports" / jid / "film.mp4"

        replacement = {"original": 0, "music": 25, "narration": 75}
        first = finish(replacement)
        frequencies = (320, 800, 1440)
        original, music, voice = amplitudes(first, .2, frequencies)
        self.assertLess(original, 50)
        self.assertGreater(music, 350)
        self.assertGreater(voice, 2.7 * music)
        _, tail_music, tail_voice = amplitudes(first, 2.5, frequencies)
        self.assertAlmostEqual(tail_music / music, 1, delta=.15)
        self.assertLess(tail_voice, 50)
        self.assertIn("新台词", (first.parent/"subtitles.srt").read_text("utf-8-sig"))

        second = finish({"original": 50, "music": 50, "narration": 25})
        original, louder_music, quieter_voice = amplitudes(second, .2, frequencies)
        self.assertGreater(original, 400)
        self.assertAlmostEqual(louder_music / music, 2, delta=.15)
        self.assertAlmostEqual(quieter_voice / voice, 1/3, delta=.06)
        silence = {"original": 0, "music": 0, "narration": 0}
        silent = finish(silence)
        self.assertLess(max(amplitudes(silent, 1, frequencies)), 2)
        reopened = create_app(self.root).test_client().get(self.url).json
        self.assertEqual(reopened["audioMix"], silence)
        self.assertEqual(reopened["shots"], p["shots"])
        self.assertEqual(reopened["music"], p["music"])
