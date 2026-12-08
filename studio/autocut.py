"""Build a visual editing brief and apply a reviewed edit list to an export snapshot."""
import bisect
import hashlib
import io
import json
import math
import os
import re
import subprocess
from fractions import Fraction

from PIL import Image, ImageDraw, ImageOps

from . import export
from .store import BRIEF_FIELDS, Problem, pick, string, uid
from .wan_tool import atomic_json


FPS = 24
PACES = ("自然叙事", "紧凑快剪", "舒缓留白")
ROWS = 5
CELL = (192, 116)
COMMAND = """你是短片剪辑师。根据用户的剧本、剪辑要求及附上的真实素材抽帧，选取最能讲清故事的片段。
画面表每行对应一个素材编号 S，列上标出原视频时间和帧号 F。所有剪点使用 24fps 时间线，from 为首帧，to 为不包含的结束帧。
依照 pace 调整节奏，去掉等待和重复，按动作、视线或情绪衔接。可省略镜头、调整顺序、从同一素材选取多个不重叠片段。
优先保留完整对白。quiet 和 black 分别为静音与黑场区间（秒），sceneChanges 为画面突变的候选时间（秒）。
结合时间码和可见动作判断，允许为表演保留停顿。保留的字幕只使用原台词中对应部分，
无台词则留空。保留不了整句的对白应优先换剪点。只做素材剪辑。目标时长非空时，尽量接近且不超过目标。
使用写文件工具在当前目录写 result.json，格式为 {"clips":[{"source":1,"from":0,"to":48,"caption":"实际保留的字幕","reason":"选择这个动作或切点的理由"}]}。
source 使用素材编号，from、to 必须是整数且 0 <= from < to <= frames。clips 依成片播放顺序排列。
用户在同一对话中要求改剪时，把修改后的完整片段列表写回同一个 result.json，再告知用户可以预览。"""


def prepare(project, options):
    if not isinstance(options, dict) or not isinstance(options.get("versions"), dict):
        raise Problem("请先选择用于 AI 剪辑的视频版本。")
    versions = options["versions"]
    if set(versions) - {s["id"] for s in project["shots"]}:
        raise Problem("分镜序列已更新，请重新选择视频版本。", 409)
    sources = []
    for shot in project["shots"]:
        choice = versions.get(shot["id"])
        if not choice:
            continue
        take = next((t for t in shot["takes"] if t["id"] == choice), None)
        if not take:
            raise Problem(f"「{shot['title']}」的视频版本已更改，请重新选择。", 409)
        sources.append(dict(number=len(sources)+1, shot=shot["id"], take=choice, file=take["file"],
                            version=shot["takes"].index(take)+1, title=shot["title"], line=shot["line"], shotDuration=shot["duration"],
                            visual=shot["visual"], camera=shot["camera"], prompt=take.get("prompt") or shot["prompt"]))
    if not sources:
        raise Problem("请至少选入一个已生成或导入的视频版本。")
    target = options.get("target")
    if target is not None and (type(target) is not int or target < 1):
        raise Problem("目标时长请填正整数秒，或留空。")
    return {**{k: project[k] for k in BRIEF_FIELDS}, "kind":"autocut", "script":project["script"],
            "pace":pick(options.get("pace", PACES[0]), PACES), "editTarget":target,
            "notes":string(options.get("notes", ""), 2000), "sources":sources, "referenceLabels":[], "has_reference":False,
            "mix":{k: options[k] for k in ("audioMix", "narrationSource", "captions") if k in options}}


def source_stamp(path):
    stat = path.stat()
    return hashlib.sha256(f"{path.name}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()


def sample_source(path, cache):
    """Use video packet timestamps so a longer audio stream cannot extend the editable picture."""
    fingerprint = source_stamp(path)
    image, info = cache / ("v2-" + fingerprint + ".jpg"), cache / ("v2-" + fingerprint + ".json")
    if image.is_file() and info.is_file():
        return image, json.loads(info.read_text("utf-8"))
    base = [export.ffmpeg(), "-nostdin", "-hide_banner", "-protocol_whitelist", "file,pipe"]
    packets = export.command(base + ["-v","error","-i",str(path),"-map","0:V:0","-c","copy","-f","framecrc","-"]).stdout
    clock = re.search(r"^#tb 0:\s*(\d+/\d+)", packets, re.M)
    if not clock:
        raise ValueError("missing video time base")
    ticks = Fraction(clock[1])
    times, last = [], 0
    for row in packets.splitlines():
        if row.startswith("0,"):
            fields = row.split(",", 4)
            pts, length = int(fields[2]), int(fields[3])
            times.append(pts)
            last = max(last, pts + max(1, length))
    if not times:
        raise ValueError("empty video")
    times.sort()
    origin = times[0]
    duration = (last - origin) * ticks
    frames = int(duration * FPS)
    if not frames:
        raise ValueError("video shorter than one output frame")
    scan = export.command(base + ["-i",str(path),"-map","0:V:0","-map","0:a:0?","-sn","-dn","-filter_threads","1",
                                  "-vf","fps=4,scale=160:-2,blackdetect=d=0.25:pix_th=0.08,select='gt(scene,0.20)',metadata=print:key=lavfi.scene_score",
                                  "-af","silencedetect=n=-38dB:d=0.25","-f","null","-"])
    quiet, start = [], None
    for kind, value in re.findall(r"silence_(start|end):\s*([-\d.]+)", scan.stderr):
        if kind == "start":
            start = max(0, round(float(value), 2))
        elif start is not None:
            end = min(round(float(duration),2), round(float(value),2))
            if end > start:
                quiet.append([start,end])
            start = None
    changes = [float(t) for t in re.findall(r"Parsed_metadata[^\n]*?pts_time:\s*([\d.]+)", scan.stderr)]
    black = [[float(a),float(b)] for a,b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", scan.stderr)]
    levels = min(4, math.ceil(duration/12))
    count = 5 * levels
    strip = Image.new("RGB", (CELL[0]*5, (CELL[1]+20)*levels), "#17191b")
    draw = ImageDraw.Draw(strip)
    marks = []
    for index in range(count):
        line, col = divmod(index, 5)
        desired = float(duration)*index/(count-1)
        if changes and 0 < index < count-1:
            near = min(changes, key=lambda t: abs(t-desired))
            if abs(near-desired) <= float(duration)/(count-1)*.35:
                desired = min(float(duration), near+.125)
        pos = max(0, bisect.bisect_right(times, origin + desired/float(ticks)) - 1)
        sec = float((times[pos] - origin) * ticks)
        args = base + ["-v","error","-ss",f"{max(0, sec-.001):.6f}","-i",str(path),"-map","0:V:0","-frames:v","1",
                       "-vf","scale=192:116:force_original_aspect_ratio=decrease,setsar=1","-threads","1",
                       "-c:v","mjpeg","-f","image2pipe","pipe:1"]
        raw = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        with Image.open(io.BytesIO(raw)) as im:
            tile = ImageOps.contain(im.convert("RGB"), CELL)
            x = col * CELL[0]
            y = line*(CELL[1]+20)
            strip.paste(tile, (x+(CELL[0]-tile.width)//2,y+(CELL[1]-tile.height)//2))
            mark = min(frames-1, round(sec*FPS))
            marks.append(mark)
            draw.text((x+4,y+CELL[1]+2), f"{sec:.2f}s   F{mark}", fill="white")
    data = {"frames":frames,"samples":marks,"quiet":quiet,"black":black,"sceneChanges":changes,"stamp":fingerprint}
    temp = image.with_suffix("." + uid() + ".tmp")
    try:
        strip.save(temp, "JPEG", quality=86)
        os.replace(temp, image)
        atomic_json(info, data)
    finally:
        temp.unlink(missing_ok=True)
    return image, data


def write_sheets(store, folder, meta):
    cache = store.root / "cache" / "autocut"
    cache.mkdir(parents=True, exist_ok=True)
    limit = ROWS*(CELL[1]+40)
    sheet = Image.new("RGB", (CELL[0]*5, limit), "#17191b")
    n, y = 1, 0
    for row in meta["sources"]:
        try:
            image, data = sample_source(store.asset(row["file"]), cache)
            with Image.open(image) as strip:
                if y+strip.height+20 > limit:
                    sheet.crop((0,0,sheet.width,y)).save(folder / f"cut-{n}.jpg", "JPEG", quality=87)
                    n, y = n+1, 0
                    sheet.paste("#17191b", (0,0,sheet.width,limit))
                ImageDraw.Draw(sheet).text((4,y+2), f"S{row['number']}   V{row['version']}", fill="white")
                sheet.paste(strip, (0,y+19))
                y += strip.height+20
            row.update(data, sheet=n)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise Problem(f"无法读取「{row['title']}」版本 {row['version']} 的视频画面，请更换版本或重新导入 MP4。", 422) from exc
    sheet.crop((0,0,sheet.width,y)).save(folder / f"cut-{n}.jpg", "JPEG", quality=87)


def clips_for(sources, clips, target=None):
    if not isinstance(clips, list) or not clips:
        raise Problem("剪辑方案至少需要一个片段。")
    result, ranges, length = [], {}, 0
    for i, clip in enumerate(clips, 1):
        if not isinstance(clip, dict):
            raise Problem(f"请检查第 {i} 段的剪点。")
        source, start, end = (clip.get(k) for k in ("source","from","to"))
        if type(source) is not int or not 1 <= source <= len(sources):
            raise Problem(f"第 {i} 段引用了本次方案以外的素材。")
        row = sources[source-1]
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= row["frames"]:
            raise Problem(f"第 {i} 段的入点和出点必须在「{row['title']}」的实际时长内，且出点晚于入点。")
        ranges.setdefault(source, []).append((start,end))
        length += end-start
        result.append({"source":source,"from":start,"to":end,"caption":string(clip.get("caption", row["line"]),12000),
                       "reason":string(clip.get("reason",""),600)})
    for source, spans in ranges.items():
        spans.sort()
        if any(b[0]<a[1] for a,b in zip(spans, spans[1:])):
            raise Problem(f"「{sources[source-1]['title']}」的片段重叠，请调整剪点。")
    if target is not None and length > target*FPS:
        raise Problem("方案超过目标时长，请在原对话中缩短片段。")
    return result


def result(meta, out):
    sources = [{k: row[k] for k in ("number","shot","take","file","title","line","shotDuration","version","frames","stamp")}
               for row in meta["sources"]]
    return {"sources":sources, "clips":clips_for(sources,out.get("clips"),meta["editTarget"]), "version":1,
            "pace":meta["pace"], "target":meta["editTarget"], "mix":meta["mix"]}


def read_dialogue_result(folder):
    try:
        with (folder / "result.json").open("rb") as stream:
            raw = stream.read(2_000_001)
    except FileNotFoundError:
        return None
    if len(raw) > 2_000_000:
        raise Problem("会话返回的剪辑文件过大。")
    try:
        out = json.loads(raw.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise Problem(f"剪辑方案的 JSON 在第 {exc.lineno} 行不完整或有误。") from exc
    if not isinstance(out, dict):
        raise Problem("剪辑方案应为 JSON 对象。")
    return out


def refresh_result(store, jid, pid=None):
    """Import the dialogue's latest complete edit list, preserving separately saved cuts."""
    if not isinstance(jid, str):
        raise Problem("请选择一份已生成的剪辑方案。")
    with store.db(write=True) as con:
        row = con.execute("SELECT project,status,result,message FROM jobs WHERE id=? AND kind='autocut'", (jid,)).fetchone()
        if not row or (pid is not None and row["project"] != pid) or row["status"] == "closed":
            return ""
        folder = store.root / "runs" / jid
        completed = row["status"] == "done"
        try:
            out = read_dialogue_result(folder)
            if out is None:
                return "暂时找不到对话方案文件，当前显示上次保存的剪点。" if completed else ""
            if completed:
                plan = json.loads(row["result"])
                clips = clips_for(plan["sources"], out.get("clips"), plan["target"])
                previous = plan.get("dialogueClips")
                if clips == previous:
                    return ""
                if previous is None and plan["version"] > 1 and plan["clips"] != clips:
                    # Older releases saved manual revisions without recording the model's original list.
                    plan["manualClips"] = plan["clips"]
                if clips != plan["clips"] or previous is not None:
                    plan["version"] += 1
                plan["clips"] = clips
            else:
                meta = json.loads((folder / "input.json").read_text(encoding="utf-8-sig"))
                plan = result(meta, out)
            plan["dialogueClips"] = plan["clips"]
        except (ValueError, KeyError, OSError, TypeError) as exc:
            detail = str(exc)[:160]
            if completed:
                return f"对话中的新方案尚未通过校验，当前显示上次保存的剪点。{detail}"
            message = f"等待会话补全结果：{detail}"
            if row["status"] != "paused" or row["message"] != message:
                con.execute("UPDATE jobs SET status='paused',message=? WHERE id=?", (message, jid))
            return ""
        con.execute("UPDATE jobs SET status='done',message=?,result=? WHERE id=?",
                    (f"剪辑方案 V{plan['version']} 已就绪，可试看和调整剪点", json.dumps(plan, ensure_ascii=False), jid))
        return ""


def saved(con, jid, pid=None):
    if not isinstance(jid, str):
        raise Problem("请选择一份已生成的剪辑方案。")
    row = con.execute("SELECT project,status,result FROM jobs WHERE id=? AND kind='autocut'", (jid,)).fetchone()
    if not row or (pid is not None and row["project"] != pid):
        raise Problem("找不到本项目的剪辑方案。", 404)
    if row["status"] != "done":
        raise Problem("剪辑方案尚未生成，请查看创作对话。", 409)
    return row["project"], json.loads(row["result"])


def check_version(plan, version):
    if type(version) is not int or version != plan["version"]:
        raise Problem("剪辑方案已有新版本，请刷新方案并核对剪点。", 409)


def apply(project, plan, path_for):
    by_id = {s["id"]:s for s in project["shots"]}
    timeline, record = [], []
    for clip in clips_for(plan["sources"], plan["clips"]):
        source = plan["sources"][clip["source"]-1]
        shot = by_id.get(source["shot"])
        take = next((t for t in shot["takes"] if t["id"]==source["take"]), None) if shot else None
        path = path_for(take["file"]) if take and take["file"]==source["file"] else None
        if path is None or not path.is_file():
            raise Problem(f"「{source['title']}」的所选视频版本已移除，请在方案中移除该片段或重新分析。", 409)
        if source_stamp(path) != source["stamp"]:
            raise Problem(f"「{source['title']}」的视频文件已变更，请重新分析。", 409)
        timeline.append({**shot, "selected":take["id"], "line":source["line"], "cutCaption":clip["caption"],
                         "cutStart":clip["from"]/FPS, "originalDuration":source["shotDuration"],
                         "duration":(clip["to"]-clip["from"])/FPS})
        record.append({"shot":shot["id"], "title":source["title"], "take":take["id"], "version":source["version"],
                       "from":clip["from"], "to":clip["to"]})
    project["shots"] = timeline
    return record
