"""Freeze the visual and written history that precedes a shot in the edit."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from io import BytesIO

from PIL import Image, ImageDraw, ImageOps

from . import export
from .store import Problem, active_take, quick_shot_id, uid


CELL = (384, 288)
ROWS = 4


def archived_input(path):
    try:
        record = json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def saved_quick_prompts(store, project):
    jid = project.get("quickJob")
    if not jid:
        with store.db() as con:
            row = con.execute("""SELECT id FROM jobs WHERE kind='quick' AND status='done' AND json_valid(result)
                               AND json_extract(result,'$.project')=? LIMIT 1""", (project["id"],)).fetchone()
            jid = row["id"] if row else None
    if not isinstance(jid, str) or not re.fullmatch(r"[a-f0-9]{32}", jid):
        return {}
    board = store.root / "runs" / jid / "locked-board.json"
    shots = archived_input(board).get("shots")
    if not isinstance(shots, list):
        return {}
    return {quick_shot_id(jid, i): shot.get("prompt") for i, shot in enumerate(shots) if isinstance(shot, dict)}


def previous_shots(store, project, sid):
    history = []
    quick_prompts = None
    for number, shot in enumerate(project["shots"], 1):
        if shot["id"] == sid:
            break
        takes = shot["takes"]
        take = active_take(shot) or (takes[-1] if takes else None)
        row = dict(id=shot["id"], number=number, title=shot["title"], duration=shot["duration"],
                   prompt=shot["prompt"], promptSource="镜头文字", visual=shot["visual"], camera=shot["camera"], line=shot["line"])
        if take:
            original = take.get("prompt")
            if not original and take.get("source") == "万相" and re.fullmatch(r"[a-f0-9]{32}", take["id"]):
                manifest = store.root / "runs" / take["id"] / "input.json"
                original = archived_input(manifest).get("prompt")
            if not original and take.get("source") == "万相 · 快速出片":
                if quick_prompts is None:
                    quick_prompts = saved_quick_prompts(store, project)
                original = quick_prompts.get(take["id"])
            row.update(takeId=take["id"], version=takes.index(take)+1, file=take["file"])
            if isinstance(original, str) and original.strip():
                row.update(prompt=original, promptSource="该视频版本的生成提示词")
            elif take.get("importPrompt"):
                row.update(prompt=take["importPrompt"], promptSource="导入该版本时的镜头提示词")
            else:
                row["promptSource"] = "镜头当前提示词，版本未记录原词"
            if shot["prompt"] and shot["prompt"] != row["prompt"]:
                row["currentPrompt"] = shot["prompt"]
        history.append(row)
    return history


def signature(rows):
    # Frame layout belongs to the task snapshot, not to the underlying edit.
    ordered = [{k: v for k, v in row.items() if k not in ("sheet", "row")} for row in rows]
    return hashlib.sha256(json.dumps(ordered, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def frame_strip(source, start, duration, cache):
    """Keep actual decoded frames, including the last frame before the storyboard cut."""
    cache.mkdir(parents=True, exist_ok=True)
    stat = source.stat()
    key = hashlib.sha256(f"v1|{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{start}|{duration}".encode()).hexdigest()
    target = cache / (key + ".jpg")
    if target.is_file():
        return target
    exe = export.ffmpeg()
    if not exe:
        raise Problem("提取前镜画面需要 FFmpeg，请运行 setup.cmd 安装视频剪辑组件。", 422)
    args = [exe, "-nostdin", "-loglevel", "error", "-ss", str(start), "-i", str(source), "-t", str(duration),
            "-map", "0:V:0", "-an", "-vf", "scale=384:288:force_original_aspect_ratio=decrease,setsar=1",
            "-fps_mode", "passthrough", "-threads", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "mpjpeg", "pipe:1"]
    # Multipart JPEG has explicit frame lengths. Spool to disk so even high-frame-rate clips
    # need only three decoded images in memory and short clips naturally use their actual end.
    with tempfile.TemporaryFile(dir=cache) as stream:
        subprocess.run(args, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.PIPE, check=True,
                       timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        stream.seek(0)
        frames = []
        while line := stream.readline(128):
            if line.lower().startswith(b"content-length:"):
                size = int(line.split(b":", 1)[1])
                if size <= 0 or stream.readline(8).strip():
                    raise ValueError("invalid frame")
                frames.append((stream.tell(), size))
                stream.seek(size, os.SEEK_CUR)
        if not frames:
            raise ValueError("no video frames")
        strip = Image.new("RGB", (CELL[0]*3, CELL[1]), "#181818")
        for column, index in enumerate((0, (len(frames)-1)//2, len(frames)-1)):
            offset, length = frames[index]
            stream.seek(offset)
            with Image.open(BytesIO(stream.read(length))) as im:
                tile = ImageOps.contain(im.convert("RGB"), CELL)
                strip.paste(tile, (column*CELL[0]+(CELL[0]-tile.width)//2, (CELL[1]-tile.height)//2))
        temp = cache / (uid() + ".tmp")
        try:
            strip.save(temp, "JPEG", quality=90)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
    return target


def write_sheets(folder, history, source_for, cache, shared=False):
    videos = [row for row in history if row.get("file")]
    shared_files = {}
    for offset in range(0, len(videos), ROWS):
        batch = videos[offset:offset+ROWS]
        number = offset//ROWS+1
        strips = []
        for i, row in enumerate(batch):
            try:
                strips.append(frame_strip(source_for(row["file"]), row.get("start", 0), row["duration"], cache))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise Problem(f"无法读取前镜 {row['number']:02d}「{row['title']}」版本 {row['version']} 的视频画面，请更换版本或重新导入 MP4。", 422) from exc
            row.update(sheet=number, row=i+1)
        dest = folder / f"history-{number}.jpg"
        if shared:
            layout = [(strip.name,row["number"],row["version"]) for strip,row in zip(strips,batch)]
            dest = cache / ("sheet-" + hashlib.sha256(json.dumps(layout).encode()).hexdigest() + ".jpg")
            shared_files[str(number)] = dest.name
            if dest.is_file():
                continue
        sheet = Image.new("RGB", (CELL[0]*3, (CELL[1]+24)*len(batch)), "#181818")
        draw = ImageDraw.Draw(sheet)
        for i, (row, strip) in enumerate(zip(batch, strips)):
            with Image.open(strip) as image:
                sheet.paste(image, (0, i*(CELL[1]+24)+24))
            draw.text((6, i*(CELL[1]+24)+4), f"SHOT {row['number']:02d}   V{row['version']}     START / MIDDLE / END", fill="white")
        temp = dest.with_suffix("." + uid() + ".tmp")
        try:
            sheet.save(temp, "JPEG", quality=91)
            os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
    return shared_files


GUIDANCE = """previousShots 按剪辑顺序列出此前各镜的提示词和版本。历史画面表按 sheet 编号和 row 行对应实际视频，
每行从左到右为开头、中段、收尾。逐镜对照提示词与实际画面，以可见内容为准，重点承接最近一镜结尾的动作阶段、
视线、运动方向、机位轴线、服化道、道具位置和光色。在本镜提示词写出具体的承接起点、动作和落点。
剧本明确转场时交代变化，仅延续仍相关的细节。没有视频的前镜只作为文字参考；看不到已列出的画面表就停止生成。"""
