"""Freeze shot history and adjacent cut frames for storyboard generation."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from io import BytesIO

from PIL import Image, ImageDraw, ImageOps

from . import export
from .store import Problem, active_take, quick_shot_id, shot_assets, uid
from .wan_tool import VIDEO_MODELS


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
    sources = []
    for number, shot in enumerate(project["shots"], 1):
        if shot["id"] == sid:
            break
        takes = shot["takes"]
        sources.append((number, shot, active_take(shot) or (takes[-1] if takes else None)))
    return version_rows(store, project, sources)


def version_rows(store, project, sources):
    history = []
    quick_prompts = None
    for number, shot, take in sources:
        row = dict(id=shot["id"], number=number, title=shot["title"], duration=shot["duration"],
                   prompt=shot["prompt"], promptSource="镜头文字", visual=shot["visual"], camera=shot["camera"], line=shot["line"])
        if take:
            original = take.get("prompt")
            provider = VIDEO_MODELS.get(take.get("videoModel"), {}).get("label", "万相")
            if not original and take.get("source") in ("万相", provider) and re.fullmatch(r"[a-f0-9]{32}", take["id"]):
                folder = store.root / "runs" / take["id"]
                original = archived_input(folder / "submitted-prompt.json").get("prompt") or archived_input(folder / "input.json").get("prompt")
            if not original and take.get("source") in ("万相 · 快速出片", provider + " · 快速出片"):
                if quick_prompts is None:
                    quick_prompts = saved_quick_prompts(store, project)
                original = quick_prompts.get(take["id"])
            row.update(takeId=take["id"], version=shot["takes"].index(take)+1, file=take["file"])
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


def reference_selection(project, shot):
    from . import staging
    result = {"reference": shot.get("reference"),
              "assets": [{key: asset[key] for key in ("id", "name", "category", "file")}
                         for asset in shot_assets(project, shot)]}
    state = project.get("stageState", {}).get(shot["id"], {})
    if state.get("rows") or state.get("marks"):
        result["scenePlan"] = staging.digest([state["rows"], state["marks"], state.get("notes", "")])
    extra = staging.references(project, shot)
    if extra:
        result["viewRefs"] = [file for file, _ in extra]
    grids = staging.grid_snapshot(project, [shot])
    if grids:
        result["sceneGrids"] = grids
    return result


def shot_signature(history, project, shot, next_head):
    from . import staging
    grids = staging.grid_snapshot(project, [shot])
    if not next_head and not shot.get("assetIds") and not shot.get("reference") and not grids:
        return signature(history)
    intent = {k: shot.get(k) for k in ("title", "visual", "camera", "line", "duration", "reference", "assetIds")}
    context = {"nextHead": next_head, "shot": intent, "ratio": project["ratio"],
               "quality": project["quality"], "style": project["style"]}
    if shot.get("assetIds"):
        context["assets"] = reference_selection(project, shot)["assets"]
    marks = project.get("stageState", {}).get(shot["id"], {}).get("marks")
    if marks:
        context["blocking"] = marks
    if grids:
        context["sceneGrids"] = grids
    return signature([*history, context])


def adjacent_versions(project, sid):
    shots = project["shots"]
    index = next((i for i, shot in enumerate(shots) if shot["id"] == sid), None)
    if index is None:
        raise Problem("该镜头已移除，请重新选择。", 404)
    neighbors = {"previous": None, "next": None}
    for side, pos in (("previous", index - 1), ("next", index + 1)):
        if 0 <= pos < len(shots):
            shot = shots[pos]
            take = active_take(shot)
            if take:
                neighbors[side] = dict(shot=shot["id"], take=take["id"], number=pos + 1, title=shot["title"],
                                       version=shot["takes"].index(take) + 1, duration=shot["duration"], file=take["file"])
    return neighbors


def check_frame_choice(neighbors, choice, *, optional_sides=False):
    if not isinstance(choice, dict) or set(choice) != {"previous", "next"}:
        raise Problem("请核对前镜尾帧和后镜首帧的选择。")
    selected = {}
    for side, wanted in choice.items():
        if wanted is None:
            continue
        source = neighbors[side]
        if not source or wanted != {k: source[k] for k in ("shot", "take")}:
            raise Problem("相邻镜头或选用版本已变更，请重新核对衔接画面。", 409)
        selected[side] = source
    if not optional_sides and ("previous" not in selected or bool(neighbors["next"]) != ("next" in selected)):
        raise Problem("相邻镜头或选用版本已变更，请重新核对衔接画面。", 409)
    return selected


def matching_take_is_current(project, shot, spec):
    if shot["selected"] != spec["targetTake"] or any(project[k] != spec[k] for k in ("ratio", "quality", "style") if k in spec):
        return False
    if any(shot[k] != spec["shot"][k] for k in ("visual", "camera", "line", "duration", "prompt")):
        return False
    if not spec.get("matchFrames"):
        return True
    current = adjacent_versions(project, shot["id"])
    for side, source in spec["frameNeighbors"].items():
        keys = ("shot", "take", "duration") if side == "previous" else ("shot", "take")
        if any((source or {}).get(k) != (current[side] or {}).get(k) for k in keys):
            return False
    return True


def cut_frame(store, source, side, ratio, quality):
    """Render the frame shown at this end of a shot on the exporter's 24 fps timeline."""
    clip = store.asset(source["file"])
    duration = source["duration"]
    try:
        stat = clip.stat()
    except OSError as exc:
        raise Problem(f"找不到镜头 {source['number']:02d} 所选版本的视频，请选择可播放的版本。", 422) from exc
    cache = store.root / "cache" / "continuity"
    cache.mkdir(parents=True, exist_ok=True)
    frame = duration * 24 - 1 if side == "previous" else 0
    key = hashlib.sha256(f"cut-v1|{clip}|{stat.st_size}|{stat.st_mtime_ns}|{frame}|{ratio}|{quality}".encode()).hexdigest()
    dest = cache / f"cut-{key}.jpg"
    if dest.is_file():
        return dest
    exe = export.ffmpeg()
    if not exe:
        raise Problem("提取衔接画面需要 FFmpeg，请运行 setup.cmd 安装视频剪辑组件。", 422)
    w, h = export.dimensions(ratio, quality)
    filters = (f"setpts=PTS-STARTPTS,fps=24,tpad=stop_mode=clone:stop_duration={duration},"
               f"select='eq(n,{frame})',scale={w}:{h}:force_original_aspect_ratio=decrease,"
               f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1")
    temp = cache / (uid() + ".jpg")
    try:
        export.command([exe, "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                        "-i", str(clip), "-map", "0:V:0", "-an", "-vf", filters, "-frames:v", "1",
                        "-threads", "1", "-q:v", "2", "-update", "1", str(temp)])
        if not temp.is_file() or not temp.stat().st_size:
            raise ValueError("no video frame")
        os.replace(temp, dest)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise Problem(f"无法提取镜头 {source['number']:02d} 的衔接画面，请检查所选视频版本。", 422) from exc
    finally:
        temp.unlink(missing_ok=True)
    return dest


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
                role = "本镜" if row.get("role") == "本镜历史版本" else "前镜"
                raise Problem(f"无法读取{role} {row['number']:02d}「{row['title']}」版本 {row['version']} 的视频画面，请更换版本或重新导入 MP4。", 422) from exc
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
剧本明确转场时交代变化，仅延续仍相关的细节。没有视频的前镜只作为文字参考；看不到已列出的画面表就停止生成。
按 frameNeighbors 清单读取所附的衔接画面。看到前镜尾帧时，以画中人物的动作阶段、道具位置和运动方向作为本镜起点。
看到后镜首帧时，让本镜的动作自然落到该帧可见的姿态和构图。两张都有时，在这两个切点之间完成本镜动作。"""
