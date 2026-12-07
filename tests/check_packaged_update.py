"""Exercise a Windows desktop release change while a real quick-film worker is running."""
import argparse
import filecmp
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import export
from studio.store import Store, uid
from studio.wan_tool import atomic_json


def check(executable, replacement):
    if filecmp.cmp(executable, replacement, shallow=False):
        raise ValueError("The replacement must be a different build.")
    ffmpeg = export.ffmpeg()
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required for the packaged export check.")
    with tempfile.TemporaryDirectory(prefix="studio-update-") as directory:
        area = Path(directory).resolve()
        active = area / "studio.exe"
        incoming = area / "incoming.exe"
        shutil.copyfile(executable, active)
        shutil.copyfile(replacement, incoming)
        store = Store(area / "data", ROOT)
        jid = store.add_job(store.list_projects()[0]["id"], None, "quick", "本地导出测试")
        folder = store.root / "runs" / jid
        part = folder / "part-01"
        part.mkdir(parents=True)
        aid = uid()
        atomic_json(folder / "input.json", {
            "kind": "quick", "name": "回归测试", "style": "", "target": 7, "quality": "480P",
            "ratio": "16:9", "captions": True, "segments": [[7]], "refs": ["ref-1.jpg"],
            "assets": [{"number": 1, "id": aid, "name": "角色", "category": "人物"}],
        })
        subtitle = "程序更新时继续导出"
        atomic_json(folder / "locked-board.json", {"script": subtitle, "shots": [
            {"title": "镜头一", "prompt": "镜头缓缓推进。", "line": subtitle, "images": [1]},
        ]})
        export.command([ffmpeg, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=black:s=160x90:r=24:d=7", "-c:v", "libx264", str(part / "video.mp4")])
        atomic_json(part / "result.json", {"task_id": "downloaded-fixture"})
        env = os.environ.copy()
        env["PATH"] = str(Path(ffmpeg).resolve().parent) + os.pathsep + env["PATH"]
        env.pop("BAILIAN_TOKEN_PLAN_API_KEY", None)
        env.pop("OPENAI_API_KEY", None)

        with closing(sqlite3.connect(store.root / "studio.sqlite3")) as gate:
            # The worker opens its own lock before checking the job in SQLite. Hold that
            # check until the executable has changed, independently of FFmpeg/CPU speed.
            gate.execute("BEGIN EXCLUSIVE")
            worker = subprocess.Popen([str(active), "--quick-worker", "1"], cwd=folder, env=env,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                deadline = time.monotonic() + 40
                while not (folder / "worker.lock").exists():
                    if worker.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("The packaged worker did not reach the export checkpoint.")
                    time.sleep(.025)
                active.rename(area / "started.exe")
                incoming.rename(active)
            finally:
                gate.rollback()
                try:
                    worker.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(worker.pid)],
                                   check=False, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
                    worker.wait(timeout=10)
        if worker.returncode:
            error = folder / "error.json"
            detail = json.loads(error.read_text("utf-8"))["message"] if error.is_file() else f"exit {worker.returncode}"
            raise RuntimeError(detail)
        assert json.loads((folder / "result.json").read_text("utf-8"))["completed"]
        assert subtitle in (folder / "subtitles.srt").read_text("utf-8-sig")
        assert not (part / "submission.sqlite3").exists()
        film = str(folder / "film.mp4")
        export.command([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", film, "-map", "0:v", "-map", "0:a", "-f", "null", "-"])
        # A white caption is the only bright content in the bottom quarter of this black clip.
        pixels = subprocess.check_output([ffmpeg, "-nostdin", "-v", "error", "-ss", "3", "-i", film,
                                          "-vf", "crop=iw:ih/4:0:3*ih/4", "-frames:v", "1",
                                          "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"],
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        assert max(pixels) > 150, "Burned-in subtitles are missing from the video."
        print("Verified MP4 and subtitles from the running worker after its EXE was replaced.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="packaged Windows desktop release to test")
    parser.add_argument("replacement", nargs="?", type=Path, default=Path(sys.executable),
                        help="different executable installed over the test copy")
    args = parser.parse_args()
    check(args.executable.resolve(strict=True), args.replacement.resolve(strict=True))
