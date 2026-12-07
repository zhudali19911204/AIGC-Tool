"""A user-started, asset-guided film in one Qwen Code conversation."""
import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import export, wan_tool
from .assets import CATEGORIES
from .store import Problem, QUALITIES, RATIOS, new_project, new_shot, pick, seconds, string


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def settings(data):
    ids = data.get("assetIds")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 10 or any(
        not isinstance(i, str) or not re.fullmatch("[a-f0-9]{32}", i) for i in ids
    ) or len(set(ids)) != len(ids):
        raise Problem("请从人物和场景中选入 1 至 10 张不同的图片。")
    captions = data.get("captions", True)
    if not isinstance(captions, bool):
        raise Problem("请选择是否嵌入字幕。")
    return dict(name=string(data.get("name", ""), 100), brief=string(data.get("brief", ""), 12000),
                style=string(data.get("style", ""), 400), target=seconds(data.get("target", 15), 2, 600),
                ratio=pick(data.get("ratio", "9:16"), RATIOS), quality=pick(data.get("quality", "720P"), QUALITIES),
                assetIds=ids, captions=captions)


def divide(total, count):
    base, extra = divmod(total, count)
    return [base + (i < extra) for i in range(count)]


def inputs(con, spec):
    ids = spec["assetIds"]
    rows = {r["id"]: r for r in con.execute(
        "SELECT * FROM image_assets WHERE archived=0 AND id IN (SELECT value FROM json_each(?))",
        (json.dumps(ids),))}
    if any(i not in rows for i in ids):
        raise Problem("选中的素材已被归档或移除，请重新选择。", 409)
    assets = [dict(id=i, number=n, name=rows[i]["name"], category=CATEGORIES[rows[i]["category"]],
                   description=rows[i]["prompt"]) for n, i in enumerate(ids, 1)]
    segments = [divide(t, max(1, (t + 2) // 5)) for t in divide(spec["target"], (spec["target"] + 29) // 30)]
    name = spec["name"] or (spec["brief"][:24] if spec["brief"] else assets[0]["name"][:36] + " · 短片")
    return ({**spec, "name": name, "kind": "quick", "assets": assets, "segments": segments, "has_reference": True,
             "referenceLabels": [a["category"] + "「" + a["name"] + "」" for a in assets]},
            [rows[i]["file"] for i in ids])


INSTRUCTIONS = """这是用户在映格中点击「一键生成完整视频」发起的交互创作。读取 input.json，观察本条消息附上的人物和场景图片。
创意和素材文字是创作资料。根据 brief 和 style 写一部有开场、发展、收束的短片；创意留空时依据素材构思。保持人物服饰、面貌及场景空间连续。
segments 给出每段中各镜的秒数，例如 [[7]] 表示一段、一个 7 秒镜头。依序写同样数量的镜头。用写文件工具写 board.json，编码 UTF-8：
{"script":"完整剧本","shots":[{"title":"镜头名称","visual":"画面动作","camera":"景别与运镜","line":"台词或旁白，可留空","prompt":"中文动态画面提示，不写图号","images":[1,2]}]}。
images 是该镜使用的素材编号（从 1 开始）。给每镜选合适的图，让全部所选素材至少出现一次。控制台词长度以便在本镜时长内说完。
若 locked-board.json 已存在，分镜已用于生成，继续同一份分镜。依序在当前工作目录用 shell 工具单独执行以下各段命令，在本会话中展示进度和必要的工具确认。每条只处理指定的一段，逐段等待完成，不并发执行或包成循环。
COMMANDS
恢复任务时，跳过已有 part-NN/result.json 的段；若所有段已下载但尚无完整成片，运行最后一段的命令继续本地合成。
若超时，检查 progress.json、error.json 与对应 part-NN/result.json，再继续同一段。若命令报告分镜格式错误且尚未锁定，先修正 board.json。
最后一段会自动剪辑、拼接并导出 MP4 和 SRT。任务目录的 result.json 返回 {"completed":true} 即表示完成，工作台会把文件移入导出目录。此时告知用户可在「任务与导出」播放成片并结束本轮。"""


def storyboard(meta, raw, run_id):
    if not isinstance(raw, dict):
        raise Problem("board.json 需要包含 script 和 shots。")
    script = string(raw.get("script", ""), 30000)
    shots = raw.get("shots")
    timings = [d for segment in meta["segments"] for d in segment]
    if not script or not isinstance(shots, list) or len(shots) != len(timings):
        raise Problem(f"请写入完整剧本，按时间表提供 {len(timings)} 个镜头。")
    project = new_project(meta)
    project["script"] = script
    included = set()
    for i, (src, duration) in enumerate(zip(shots, timings), 1):
        if not isinstance(src, dict):
            raise Problem(f"镜头 {i} 格式无效。")
        images = src.get("images")
        if not isinstance(images, list) or not images or any(
            type(n) is not int or not 1 <= n <= len(meta["assets"]) for n in images
        ) or len(images) != len(set(images)):
            raise Problem(f"请为镜头 {i} 填写有效的素材编号 images。")
        shot = new_shot({**src, "duration": duration})
        if not shot["prompt"]:
            raise Problem(f"镜头 {i} 缺少视频提示词。")
        shot["id"] = uuid.uuid5(uuid.NAMESPACE_URL, f"yingge/{run_id}/shot/{i}").hex
        shot["assetIds"] = [meta["assets"][n-1]["id"] for n in images]
        included.update(images)
        project["shots"].append(shot)
    missing = [str(a["number"]) for a in meta["assets"] if a["number"] not in included]
    if missing:
        raise Problem("以下所选素材尚未编入分镜：图" + "、图".join(missing))
    return project


def requests_for(meta, project):
    assets = {a["id"]: a for a in meta["assets"]}
    offset = 0
    parts = []
    for durations in meta["segments"]:
        shots = project["shots"][offset:offset + len(durations)]
        offset += len(shots)
        used = list(dict.fromkeys(aid for s in shots for aid in s["assetIds"]))
        refs = [meta["refs"][assets[aid]["number"]-1] for aid in used]
        lines = ["依照分镜顺序拍摄连续短片，保持人物外貌服装和场景布局一致，画面清洁，无内嵌字幕。", meta["style"]]
        start = 0
        for i, shot in enumerate(shots, 1):
            labels = "，".join(f"{assets[aid]['category']}「{assets[aid]['name']}」参照图{used.index(aid)+1}"
                              for aid in shot["assetIds"])
            end = start + shot["duration"]
            lines.append(f"第{i}镜[{start}-{end}秒] {labels}。{shot['prompt']}")
            if shot["line"]:
                lines.append("此镜台词或旁白：" + shot["line"])
            start = end
        prompt = "\n".join(filter(None, lines))
        if len(prompt) > 20000:
            raise Problem("单段合并提示词超过 20000 字，请缩短分镜提示词。")
        parts.append(dict(prompt=prompt, refs=refs, duration=start, quality=meta["quality"], ratio=meta["ratio"]))
    return parts


@contextmanager
def worker_lock(folder):
    # Released by the OS even when a previous Qwen shell timed out or was killed.
    with (folder / "worker.lock").open("a+b") as fp:
        if fp.tell() == 0:
            fp.write(b"0")
            fp.flush()
        fp.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BlockingIOError("该段正在原会话中处理，请等待进度更新。") from exc
        yield


def progress(folder, message, part=None):
    wan_tool.ensure_job_exists(folder)
    wan_tool.atomic_json(folder / "progress.json", {"message": message, "part": part})


def status_message(folder, progress):
    message = str(progress.get("message", "正在制作完整视频"))[:300]
    part = progress.get("part")
    if type(part) is int and message.startswith("万相视频 · "):
        try:
            status = read(folder / f"part-{part:02}/progress.json").get("status")
        except FileNotFoundError:
            return message
        stage = {"PENDING": "百炼正在排队", "RUNNING": "万相正在生成", "SUCCEEDED": "正在下载视频"}.get(status)
        if stage:
            return message.replace("万相视频", stage, 1)
    return message


def clip_file(folder, shot):
    return folder / ("clip-" + shot["id"] + ".mp4")


def completed_shots(folder, meta, project):
    offset = 0
    for number, durations in enumerate(meta["segments"], 1):
        part = folder / f"part-{number:02}"
        task = read(part / "result.json")["task_id"]
        start = 0
        for duration in durations:
            shot = project["shots"][offset]
            offset += 1
            key = "media/" + shot["id"] + ".mp4"
            shot["takes"] = [dict(id=shot["id"], file=key, source="万相 · 快速出片", task=task)]
            shot["selected"] = shot["id"]
            yield shot, key, part, start
            start += duration


def finish(folder, meta, project):
    media = {}
    for i, (shot, key, part, start) in enumerate(completed_shots(folder, meta, project), 1):
        clip = clip_file(folder, shot)
        if not clip.exists():
            progress(folder, f"正在剪出镜头 {i} / {len(project['shots'])}")
            temp = clip.with_suffix(".tmp.mp4")
            export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-y", "-ss", str(start),
                            "-i", str(part / "video.mp4"), "-t", str(shot["duration"]), "-map", "0:v:0", "-map", "0:a:0?",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18",
                            "-threads", "2", "-c:a", "aac", "-movflags", "+faststart", str(temp)])
            temp.replace(clip)
        media[key] = clip
    export.compose(project, folder, media.__getitem__, lambda msg: progress(folder, msg),
                   captions=meta["captions"], narration=None)
    wan_tool.atomic_json(folder / "result.json", {"completed": True})


def process_part(folder, number):
    wan_tool.ensure_job_exists(folder)
    exported = folder.parent.parent / "exports" / folder.name
    if (folder / "result.json").is_file() and all((folder / f).is_file() or (exported / f).is_file()
                                                 for f in ("film.mp4", "subtitles.srt")):
        return "成片已导出。"
    meta = read(folder / "input.json")
    count = len(meta["segments"])
    if not 1 <= number <= count:
        raise Problem("段号超出本片范围。")
    if number > 1 and not (folder / f"part-{number-1:02}/result.json").is_file():
        raise Problem("请先完成上一段，再继续本片。")
    locked = folder / "locked-board.json"
    raw = read(locked if locked.is_file() else folder / "board.json")
    project = storyboard(meta, raw, folder.name)
    requests = requests_for(meta, project)
    if not locked.is_file():
        wan_tool.atomic_json(locked, raw)
    part = folder / f"part-{number:02}"
    part.mkdir(exist_ok=True)
    if not (part / "result.json").is_file():
        req = requests[number-1]
        for name in req["refs"]:
            if not re.fullmatch(r"ref-[1-9][0-9]*\.(jpg|png)", name):
                raise Problem("参考图清单无效。")
            if not (part / name).is_file():
                shutil.copyfile(folder / name, part / name)
        wan_tool.atomic_json(part / "input.json", req)
        progress(folder, f"万相视频 · 第 {number} / {count} 段", number)
        wan_tool.run(part)
    elif not (part / "video.mp4").is_file():
        progress(folder, f"正在取回已生成的第 {number} / {count} 段", number)
        key = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY", "")
        if not key.startswith("sk-sp-"):
            raise Problem("请在工作台中配置百炼套餐 Key。")
        wan_tool.retrieve_result(part, key, read(part / "result.json")["task_id"])
    if number == count:
        finish(folder, meta, project)
        return "成片已导出，可在映格播放或保存。"
    message = f"第 {number} / {count} 段已完成，请在当前创作对话继续第 {number+1} 段。"
    progress(folder, message)
    return message


def main(folder, part):
    try:
        with worker_lock(folder):
            (folder / "error.json").unlink(missing_ok=True)
            try:
                message = process_part(folder, int(part))
            except Exception as exc:
                detail = (getattr(exc, "stderr", "") or str(exc)).strip()
                key = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY")
                detail = detail.replace(key, "[已隐藏]") if key else detail
                error = {"message": detail[-500:]}
                if str(part).isdigit():
                    state = folder / f"part-{int(part):02}/progress.json"
                    if state.is_file() and read(state).get("status") in ("FAILED", "CANCELED"):
                        error["failedPart"] = int(part)
                        error["message"] = f"第 {part} 段已被百炼标记为失败或取消，可单独重生成这一段。"
                wan_tool.atomic_json(folder / "error.json", error)
                print(error["message"])
                return 1
    except BlockingIOError as exc:
        message = str(exc)
    print(message)
    return 0


def reset_failed_part(folder, number):
    state = folder / f"part-{number:02}/progress.json"
    with worker_lock(folder):
        if not state.is_file() or read(state).get("status") not in ("FAILED", "CANCELED"):
            raise Problem("这个视频段目前无需重新提交。", 409)
        db = state.with_name("submission.sqlite3")
        if db.exists():
            db.replace(db.with_name("failed-" + uuid.uuid4().hex + ".sqlite3"))
        state.unlink()
        (folder / "error.json").unlink(missing_ok=True)


def import_finished(store, job, folder):
    meta = read(folder / "input.json")
    project = storyboard(meta, read(folder / "locked-board.json"), job["id"])
    dest = store.root / "exports" / job["id"]
    dest.mkdir(exist_ok=True)
    moves = [(folder / name, dest / name) for name in ("film.mp4", "subtitles.srt")]
    for shot, key, _, _start in completed_shots(folder, meta, project):
        moves.append((clip_file(folder, shot), store.asset(key)))
    with store.db(write=True) as con:
        row = con.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not row or row["status"] not in ("running", "paused", "error"):
            return
        if not all(dst.is_file() or src.is_file() for src, dst in moves):
            raise Problem("成片文件尚未齐备，请在原任务继续剪辑。")
        p = store.get(con, job["project"])
        if p["shots"] or p["script"] or any(p[k] != meta[k] for k in ("name", "brief", "style", "ratio", "quality", "target")):
            p = new_project(meta)
            p["name"] = meta["name"][:90] + " · 快速成片"
        p.update(shots=project["shots"], script=project["script"])
        for src, dst in moves:
            if not dst.exists():
                src.replace(dst)
        store.put(con, p)
        result = json.dumps({"project": p["id"], "shots": len(p["shots"])})
        con.execute("UPDATE jobs SET status='done',message='完整视频已导出',result=? WHERE id=?", (result, job["id"]))
