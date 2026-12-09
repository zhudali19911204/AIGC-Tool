import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .store import Problem, active_take, preview_image


def ffmpeg():
    app_root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    local = app_root / ".runtime/bin/ffmpeg.exe"
    if local.is_file():
        return str(local)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return None


def command(args, cwd=None, check=True, timeout=1200):
    return subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", errors="replace", check=check, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def dimensions(ratio, quality):
    x, y = map(int, ratio.split(":"))
    side = int(quality.rstrip("P"))
    scale = side / min(x, y)
    return tuple(round(v * scale / 2) * 2 for v in (x, y))


def timestamp(seconds):
    seconds, millis = divmod(round(seconds * 1000), 1000)
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02},{millis:03}"


def srt(shots):
    entries, time = [], 0
    for s in shots:
        end = time + s["duration"]
        caption = s.get("cutCaption", s["line"])
        if caption:
            entries.append(f"{len(entries)+1}\n{timestamp(time)} --> {timestamp(end)}\n{caption}\n")
        time = end
    return "\n".join(entries)


def overlay_text(path, size, text, slate=False):
    w, h = size
    im = Image.new("RGBA", size, (30, 32, 35, 255) if slate else (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    fontsize = max(18, round(min(w, h) * .045))
    fonts = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc",
             Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
             Path("/System/Library/Fonts/PingFang.ttc")]
    face = next((f for f in fonts if f.is_file()), None)
    font = ImageFont.truetype(str(face), fontsize) if face else ImageFont.load_default()
    lines, current = [], ""
    for ch in text:
        if ch == "\n" or (current and draw.textlength(current + ch, font=font) > w * .86):
            lines.append(current)
            current = ""
        if ch != "\n":
            current += ch
    if current:
        lines.append(current)
    height = fontsize * 1.4
    y = (h * .5 if slate else h * .92) - height * (len(lines) - .5)
    for line in lines:
        draw.text((w / 2, y), line, font=font, anchor="mm", fill="white",
                  stroke_width=max(1, fontsize // 12), stroke_fill="#191919")
        y += height
    im.save(path)


def validate(project, mode):
    if mode not in ("preview", "film"):
        raise Problem("请选择导出模式。")
    if not project["shots"]:
        raise Problem("请先添加分镜。")
    if mode == "film":
        missing = [s["title"] for s in project["shots"] if not active_take(s)]
        if missing:
            raise Problem("这些镜头还需要选定视频版本：" + "、".join(missing[:5]))
    if not ffmpeg():
        raise Problem("未找到 FFmpeg，请运行 setup.cmd 安装导出组件。")


def check_audio_file(path):
    exe = ffmpeg()
    if exe:
        probe = command([exe, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", str(path),
                         "-map", "0:a:0", "-frames:a", "1", "-f", "framecrc", "-"], check=False)
        if probe.returncode or not any(line.startswith("0,") for line in probe.stdout.splitlines()):
            raise Problem("无法读取音频，请选择含有音轨的 WAV、MP3 或 M4A 文件。")


def current_dubbing(shot):
    dubbing = shot.get("dubbing")
    if dubbing and dubbing.get("text") == shot["line"] and dubbing.get("file"):
        return dubbing
    return None


def shot_voice(shot):
    take = active_take(shot)
    dub = current_dubbing(shot)
    if take and take.get("voiceCast") and dub and dub["file"] == take.get("baseDubbing"):
        return None  # The newer native take supersedes this earlier standalone reading.
    if take and take.get("lipSync") and not (dub and dub.get("useForExport")):
        return take
    return dub


def audio_levels(project, options, path_for):
    if "audioMix" in options:
        levels = options["audioMix"]
        if not isinstance(levels, dict) or set(levels) != {"original", "music", "narration"}:
            raise Problem("请分别设置原声、配乐和旁白的音量。")
        if any(type(n) is not int or not 0 <= n <= 100 for n in levels.values()):
            raise Problem("音量须为 0 到 100 之间的整数。")
    else:
        # Older clients mixed narration at full volume and reduced original sound to 40%.
        voice = options.get("narration") and project.get("narration")
        levels = {"original": 40 if voice else 100, "music": 0, "narration": 100 if voice else 0}
    for track, label in (("music", "配乐"), ("narration", "旁白")):
        if track == "narration" and project.get("narrationSource") == "shots" and "audioMix" in options:
            voices = [voice for shot in project["shots"] if (voice := shot_voice(shot))]
            if levels[track] and (not voices or any(not path_for(d["file"]).is_file() for d in voices)):
                raise Problem("找不到当前台词对应的分镜配音，请生成配音或将旁白音量调到 0%。")
            continue
        key = project.get(track)
        if levels[track] and (not key or not path_for(key).is_file()):
            raise Problem(f"找不到{label}文件，请重新导入或将该轨音量调到 0%。")
    return levels


def soundtrack_args(project, levels, path_for):
    if levels == {"original": 100, "music": 0, "narration": 0}:
        return ["-c", "copy"]
    args = []
    labels = ["[original]"]
    filters = [f"[0:a:0]volume={levels['original'] / 100}[original]"]
    for track in ("music", "narration"):
        if not levels[track]:
            continue
        if track == "music":
            args += ["-stream_loop", "-1"]
        args += ["-protocol_whitelist", "file,pipe", "-i", str(path_for(project[track]))]
        filters.append(f"[{len(labels)}:a:0]aresample=48000,volume={levels[track] / 100}[{track}]")
        labels.append(f"[{track}]")
    if len(labels) > 1:
        filters.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0[mixed]")
        source = "[mixed]"
    else:
        source = labels[0]
    filters.append(source + "alimiter=limit=0.98:level=0:latency=1[out]")
    return args + ["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[out]",
                   "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]


def select_versions(project, versions, path_for):
    """Apply the requested cut to this export's private project snapshot."""
    if not isinstance(versions, dict) or set(versions) != {shot["id"] for shot in project["shots"]}:
        raise Problem("请为当前分镜序列中的每个镜头选择一个视频版本。")
    selection = []
    for shot in project["shots"]:
        shot["selected"] = versions[shot["id"]]
        take = active_take(shot)
        if not take:
            raise Problem(f"「{shot['title']}」中找不到所选视频版本，请重新选择。")
        number = shot["takes"].index(take) + 1
        if not path_for(take["file"]).is_file():
            raise Problem(f"「{shot['title']}」版本 {number} 的视频文件缺失，请重新导入或选择其他版本。")
        selection.append({"shot": shot["id"], "title": shot["title"], "take": take["id"], "version": number})
    return selection


def pin_preview_assets(store, project):
    files = {preview_image(project, s) for s in project["shots"]
             if s.get("assetIds") and not s["reference"] and not active_take(s)}
    if not files:
        return None
    scratch = tempfile.TemporaryDirectory(dir=store.root / "exports")
    try:
        for key in files:
            src = store.asset(key)
            dest = Path(scratch.name) / src.name
            try:
                os.link(src, dest)
            except OSError:
                shutil.copyfile(src, dest)
    except Exception:
        scratch.cleanup()
        raise
    return scratch


def compose(project, dest, path_for, report, captions, narration=None, scratch=None, *, levels=None):
    if levels is None:
        project = {**project, "narration": narration, "narrationSource": "file"}
        levels = audio_levels(project, {"narration": bool(narration)}, path_for)
    dest.mkdir(parents=True, exist_ok=True)
    exe = ffmpeg()
    size = dimensions(project["ratio"], project["quality"])
    w, h = size
    total = sum(s["duration"] for s in project["shots"])
    base = [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    shot_voices = project.get("narrationSource") == "shots"
    with (scratch or tempfile.TemporaryDirectory(dir=dest)) as workdir:
        tmp = Path(workdir)
        parts = []
        for i, shot in enumerate(project["shots"]):
            report(f"正在导出镜头 {i+1} / {len(project['shots'])}")
            take = active_take(shot)
            ref = preview_image(project, shot)
            args = list(base)
            if take:
                src = path_for(take["file"])
                probe = command([exe, "-hide_banner", "-i", str(src)], check=False)
                audio = "Audio:" in probe.stderr
                if shot.get("cutStart"):
                    args += ["-ss", str(shot["cutStart"])]
                args += ["-i", str(src)]
            else:
                src = path_for(ref) if ref else tmp / "slate.png"
                if ref and (tmp / src.name).is_file():
                    src = tmp / src.name
                elif not ref:
                    overlay_text(src, size, shot["title"], slate=True)
                args += ["-loop", "1", "-framerate", "24", "-i", str(src)]
                audio = False
            if not audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            vf = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                  f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,"
                  f"tpad=stop_mode=clone:stop_duration={shot['duration']}")
            caption = shot.get("cutCaption", shot["line"])
            if captions and caption:
                overlay_text(tmp / "line.png", size, caption)
                args += ["-i", str(tmp / "line.png")]
                vf += f"[bg];[bg][{1 if audio else 2}:v]overlay=0:0"
            graph = vf + "[v]"
            original = "0:a:0" if audio else "1:a:0"
            audio_output = ["-map", original, "-af", "apad"]
            if shot_voices:
                voice = shot_voice(shot) if audio else current_dubbing(shot)
                base_level = levels["original"]
                if audio and take and take.get("lipSync"):
                    base_level = levels["narration"] if voice is take else 0
                elif audio and take and take.get("voiceCast") and voice and levels["narration"]:
                    base_level = 0  # A newer standalone dub replaces the native dialogue and ambience together.
                graph += f";[{original}]aresample=48000,apad,volume={base_level / 100}[base]"
                audio_output = ["-map", "[base]"]
                dubbing = voice if levels["narration"] and voice is not take else None
                if dubbing:
                    voice_index = args.count("-i")
                    args += ["-protocol_whitelist", "file,pipe", "-i", str(path_for(dubbing["file"]))]
                    # Preserve the last words when a shot is shortened. Short lines leave natural silence.
                    speed = max(1.0, dubbing["duration"] / shot.get("originalDuration", shot["duration"]))
                    tempo = []
                    while speed > 2:
                        tempo.append("atempo=2")
                        speed /= 2
                    if speed > 1:
                        tempo.append(f"atempo={speed:.6f}")
                    if shot.get("cutStart"):
                        tempo.extend(["apad", f"atrim=start={shot['cutStart']}", "asetpts=PTS-STARTPTS"])
                    effects = ",".join(["aresample=48000", *tempo, f"volume={levels['narration'] / 100}"])
                    graph += (f";[{voice_index}:a:0]{effects}[voice];[base][voice]"
                              "amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.98:level=0:latency=1[dubbed]")
                    audio_output = ["-map", "[dubbed]"]
            args += ["-filter_complex_threads", "1", "-filter_complex", graph, "-map", "[v]",
                     *audio_output, "-t", str(shot["duration"]),
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "2", "-preset", "veryfast",
                     "-crf", "20", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "160k"]
            name = f"shot{i:04}.mp4"
            command(args + [str(tmp / name)])
            parts.append("file '" + name + "'")
            if "cutStart" in shot:
                parts.append(f"duration {shot['duration']:.9f}")
        report("正在拼接成片")
        (tmp / "list.txt").write_text("\n".join(parts), encoding="ascii")
        args = base + ["-f", "concat", "-safe", "1", "-i", "list.txt"]
        final_levels = {**levels, "original": 100, "narration": 0} if shot_voices else levels
        args += soundtrack_args(project, final_levels, path_for)
        command(args + ["-t", str(total), "-movflags", "+faststart", "finish.mp4"], cwd=tmp)
        report("正在保存成片和字幕")
        (tmp / "finish.mp4").replace(dest / "film.mp4")
    (dest / "subtitles.srt").write_text(srt(project["shots"]), encoding="utf-8-sig")


def render(store, project, jid, mode, captions, narration=None, scratch=None, versions=None, *, levels=None):
    result = json.dumps({"versions": versions}, ensure_ascii=False) if versions is not None else None

    def report(message):
        if not store.set_job(jid, "running", message, result):
            raise InterruptedError("导出任务已删除。")

    try:
        compose(project, store.root / "exports" / jid, store.asset, report, captions, narration, scratch, levels=levels)
        store.set_job(jid, "done", "分镜预演已导出" if mode == "preview" else "成片已导出", result)
    except Exception as exc:
        error = (getattr(exc, "stderr", "") or str(exc)).strip()[-500:]
        store.set_job(jid, "error", "导出失败：" + error, result)
