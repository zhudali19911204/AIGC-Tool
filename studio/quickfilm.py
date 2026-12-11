"""A user-started, asset-guided film in one Qwen Code conversation."""
import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import continuity, export, segments, wan_cast, wan_tool
from .assets import CHARACTER_DIRECTIONS, describe_assets, prompt_characters, shot_image_ids
from .store import Problem, QUALITIES, RATIOS, new_project, new_shot, pick, quick_shot_id, seconds, selected_assets, string


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def settings(data):
    ids = data.get("assetIds")
    if not isinstance(ids, list) or not ids or any(
        not isinstance(i, str) or not re.fullmatch("[a-f0-9]{32}", i) for i in ids
    ) or len(set(ids)) != len(ids):
        raise Problem("请选择至少一张素材图，每张只需添加一次。")
    captions = data.get("captions", True)
    if not isinstance(captions, bool):
        raise Problem("请选择是否嵌入字幕。")
    spec = dict(name=string(data.get("name", ""), 100), brief=string(data.get("brief", ""), 12000),
                style=string(data.get("style", ""), 400), target=seconds(data.get("target", 15), 2, 600),
                ratio=pick(data.get("ratio", "9:16"), RATIOS), quality=pick(data.get("quality", "720P"), QUALITIES),
                assetIds=ids, captions=captions)
    if data.get("cast"):
        spec["cast"] = data["cast"]
    if "videoModel" in data:
        spec["videoModel"] = pick(data["videoModel"], tuple(wan_tool.VIDEO_MODELS))
    return spec


def part_count(meta):
    return len(meta["segmentDurations"] if "segmentDurations" in meta else meta["segments"])


def shot_timings(meta, project):
    if "segmentDurations" not in meta:
        return meta["segments"]  # Previously submitted parts keep their frozen timecodes.
    rows = [[] for _ in meta["segmentDurations"]]
    for shot in project["shots"]:
        rows[shot["segment"] - 1].append(shot["duration"])
    return rows


def inputs(con, spec):
    ids = spec["assetIds"]
    rows = selected_assets(con, ids, max_count=None)
    assets = describe_assets(rows)
    roles = wan_cast.selection(con, spec.get("cast"), {r["id"]:r for r in rows})
    shared = {r["voice"] for r in wan_cast.for_images(roles, {})}
    separate = {r["voice"] for r in roles} - shared
    slots = 5 - len(shared)
    if separate and not slots:
        raise Problem("五个画外音已占满每段的音色参考位，请减少画外音或将部分角色设为万相自动。")
    voice_parts = (len(separate) + slots - 1) // slots if separate else 1
    durations = segments.budgets(spec["target"], len(rows), voice_parts, model=wan_tool.model_id(spec))
    name = spec["name"] or (spec["brief"][:24] if spec["brief"] else assets[0]["name"][:36] + " · 短片")
    meta = {**spec, "name": name, "kind": "quick", "continuity": True, "assets": assets, "segmentDurations": durations,
            "has_reference": True, "promptCharacters": prompt_characters(rows),
            "referenceLabels": [a["category"] + "「" + a["name"] + "」" for a in assets]}
    meta.pop("cast", None)
    if roles:
        meta["voiceCast"] = roles
    return meta, [r["file"] for r in rows]


INSTRUCTIONS = """这是用户在映格中点击「一键生成完整视频」发起的交互创作。读取 input.json，观察本条消息附上的人物、场景和道具图片。
创意和素材文字是创作资料。根据 brief 和 style 写一部有开场、发展、收束的短片，创意留空时依据素材构思。保持人物服饰、面貌和场景空间连续。为所选道具安排出镜的动作或特写，按图保持其外形与材质。
按 segmentDurations 自行规划每段内部的分镜。用写文件工具写 board.json，编码 UTF-8：
{"script":"完整剧本","shots":[{"segment":1,"duration":4,"title":"镜头名称","visual":"画面动作","camera":"景别与运镜","line":"台词或旁白，可留空","prompt":"中文动态画面提示，不写图号","images":[1,2]}]}。
images 是该镜使用的素材编号（从 1 开始）。给每镜选合适的图，让全部所选素材至少出现一次。控制台词长度以便在本镜时长内说完。
若有 voiceCast，依角色名称编写对白。每片段出场人物连同画外音，合计最多5种 voiceGroup。多人物对话在 line 中每行写「角色名：台词」，说话人物需出现在该镜所选 images 中，音色绑定由工作台处理。
若 locked-board.json 已存在，分镜已用于生成，继续同一份分镜。依序在当前工作目录用 shell 工具单独执行以下各段命令，在本会话中展示进度和必要的工具确认。每条只处理指定的一段，逐段等待完成，不并发执行或包成循环。
COMMANDS
恢复任务时，跳过已有 part-NN/result.json 的段；若所有段已下载但尚无完整成片，运行最后一段的命令继续本地合成。
若超时，检查 progress.json、error.json 与对应 part-NN/result.json，再继续同一段。若命令报告分镜格式错误且尚未锁定，先修正 board.json。
每当命令返回「等待下一段画面参考」时，结束本轮回复。工作台会在同一会话发送实际视频画面和下一段分镜。
收到带 part 和 plannedShots 的资料时，逐镜观察前段视频的开头、中段和收尾，结合对应的已用提示词更新 plannedShots 中各镜的提示词。
依 plannedShots 的 ID 和顺序写 part-NN/directions.json，格式为 {"contextId":"本轮资料中的 contextId","prompts":[{"id":"镜头ID","prompt":"完整提示词"}]}。
沿用分镜时长、人物、场景、道具和台词，只执行这一段相应的命令。
最后一段会自动剪辑、拼接并导出 MP4 和 SRT。任务目录的 result.json 返回 {"completed":true} 即表示完成，工作台会把文件移入导出目录。此时告知用户可在「任务与导出」播放成片并结束本轮。""" + CHARACTER_DIRECTIONS


def storyboard(meta, raw, run_id):
    if not isinstance(raw, dict):
        raise Problem("board.json 需要包含 script 和 shots。")
    script = string(raw.get("script", ""), 30000)
    shots = raw.get("shots")
    if not script or not isinstance(shots, list) or not 1 <= len(shots) <= 300 or not all(isinstance(s, dict) for s in shots):
        raise Problem("请提供完整剧本和按片段顺序排列的分镜。")
    profile = wan_tool.model_spec(meta)
    if "segmentDurations" in meta:
        timings = [seconds(s.get("duration"), 1, profile["maxDuration"]) for s in shots]
    else:
        timings = [d for segment in meta["segments"] for d in segment]
        if len(timings) != len(shots):
            raise Problem(f"请按原任务时间表提供 {len(timings)} 个镜头。")
    project = new_project(meta)
    project["script"] = script
    included = set()
    for i, (src, duration) in enumerate(zip(shots, timings), 1):
        images = src.get("images")
        asset_ids = shot_image_ids(meta["assets"], images, i, limit=profile["maxImages"])
        shot = new_shot({**src, "duration": duration})
        if not shot["prompt"]:
            raise Problem(f"镜头 {i} 缺少视频提示词。")
        issue = wan_tool.prompt_name_issue(shot["prompt"], meta.get("promptCharacters"), asset_ids, f"第 {i} 镜")
        if issue:
            raise Problem(issue + "请在 board.json 中用人物原名写明动作。")
        shot["id"] = quick_shot_id(run_id, i)
        shot["assetIds"] = asset_ids
        included.update(images)
        project["shots"].append(shot)
    if "segmentDurations" in meta:
        segments.assign(project["shots"], shots, meta["segmentDurations"], wan_tool.model_id(meta))
        segments.check_images(project["shots"], wan_tool.model_id(meta))
    missing = [str(a["number"]) for a in meta["assets"] if a["number"] not in included]
    if missing:
        raise Problem("以下所选素材尚未编入分镜：图" + "、图".join(missing))
    return project


def requests_for(meta, project):
    assets = {a["id"]: a for a in meta["assets"]}
    offset = 0
    parts = []
    for durations in shot_timings(meta, project):
        shots = project["shots"][offset:offset + len(durations)]
        offset += len(shots)
        used = list(dict.fromkeys(aid for s in shots for aid in s["assetIds"]))
        refs = [meta["refs"][assets[aid]["number"]-1] for aid in used]
        lines = ["依照分镜顺序拍摄连续短片，保持人物外貌服装、场景布局及出镜道具的外观一致，画面清洁，无内嵌字幕。", meta["style"]]
        start = 0
        for i, shot in enumerate(shots, 1):
            labels = "，".join(f"{assets[aid]['category']}「{assets[aid]['name']}」参照图{used.index(aid)+1}"
                              for aid in shot["assetIds"])
            end = start + shot["duration"]
            content = shot["prompt"]
            if "segmentDurations" in meta:
                content = "。".join(dict.fromkeys(v for v in (shot["visual"], shot["camera"], content) if v))
            lines.append(f"第{i}镜[{start}-{end}秒] {labels}。{content}")
            if shot["line"]:
                lines.append("此镜台词或旁白：" + shot["line"])
            start = end
        prompt = "\n".join(filter(None, lines))
        limit = wan_tool.model_spec(meta)["maxPrompt"]
        if len(prompt) > limit:
            raise Problem(f"单段合并提示词超过 {limit} 字，请缩短分镜提示词。")
        req = dict(videoModel=wan_tool.model_id(meta), prompt=prompt, refs=refs, duration=start, quality=meta["quality"], ratio=meta["ratio"])
        cast = wan_cast.for_images(meta.get("voiceCast", []), {aid: n for n, aid in enumerate(used, 1)})
        if cast:
            req["voiceCast"] = cast
        parts.append(req)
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
    if type(part) is int and "视频 · " in message:
        try:
            status = read(folder / f"part-{part:02}/progress.json").get("status")
        except FileNotFoundError:
            return message
        prefix = message.split(" · ", 1)[0]
        stage = {"PENDING": "百炼正在排队", "RUNNING": prefix.removesuffix("视频") + "正在生成", "SUCCEEDED": "正在下载视频"}.get(status)
        if stage:
            return message.replace(prefix, stage, 1)
    return message


def clip_file(folder, shot):
    return folder / ("clip-" + shot["id"] + ".mp4")


def prepare_following_part(folder, meta, project, number):
    dest = folder / f"part-{number:02}"
    if (dest / "continuity.json").is_file() or (dest / "result.json").is_file():
        return
    history = []
    timings = shot_timings(meta, project)
    for prev, durations in enumerate(timings[:number-1], 1):
        part = folder / f"part-{prev:02}"
        used = read(part / "input.json").get("shotPrompts", [])
        start = 0
        for i, duration in enumerate(durations):
            shot = project["shots"][len(history)]
            history.append(dict(id=shot["id"], number=len(history)+1, title=shot["title"], version=1,
                                file=f"{part.name}/video.mp4", start=start, duration=duration,
                                prompt=used[i] if used else shot["prompt"], promptSource="该段已用的分镜提示词"))
            start += duration
    planned = project["shots"][len(history):len(history)+len(timings[number-1])]
    planned = [{k: s[k] for k in ("id", "title", "visual", "camera", "duration", "line", "prompt", "assetIds")} for s in planned]
    context = {**meta, "kind":"quick-part", "part":number, "previousShots":history, "plannedShots":planned,
               "contextId":continuity.signature(history+planned)}
    dest.mkdir(exist_ok=True)
    context["sharedSheets"] = continuity.write_sheets(dest, history, lambda key: folder / key, folder / "frame-cache", shared=True)
    wan_tool.atomic_json(dest / "continuity.json", context)


def apply_part_directions(part, shots):
    snapshot, directions = part / "continuity.json", part / "directions.json"
    if not snapshot.is_file() or not directions.is_file():
        raise Problem("此段需先参考前段实际视频和已用提示词，在原会话写入本段 directions.json。")
    context, draft = read(snapshot), read(directions)
    rows = draft.get("prompts") if isinstance(draft, dict) else None
    if not isinstance(rows, list) or len(rows) != len(shots) or draft.get("contextId") != context["contextId"]:
        raise Problem("本段提示词与已完成的前镜不匹配，请根据本轮资料重新生成。")
    for shot, row in zip(shots, rows):
        if not isinstance(row, dict) or row.get("id") != shot["id"] or not string(row.get("prompt", "")):
            raise Problem("本段需要按原分镜顺序提供每个镜头的 ID 和完整提示词。")
        issue = wan_tool.prompt_name_issue(row["prompt"], context.get("promptCharacters"), shot["assetIds"], f"「{shot['title']}」")
        if issue:
            raise Problem(issue + "请修正本段 directions.json。")
        shot["prompt"] = row["prompt"].strip()


def completed_shots(folder, meta, project):
    offset = 0
    for number, durations in enumerate(shot_timings(meta, project), 1):
        part = folder / f"part-{number:02}"
        task = read(part / "result.json")["task_id"]
        req = part / "input.json"
        spec = read(req) if req.is_file() else {"videoModel": wan_tool.model_id(meta)}
        used = spec.get("shotPrompts", [])
        start = 0
        for i, duration in enumerate(durations):
            shot = project["shots"][offset]
            offset += 1
            key = "media/" + shot["id"] + ".mp4"
            if used:
                shot["prompt"] = used[i]
            shot["takes"] = [dict(id=shot["id"], file=key, source=wan_tool.model_spec(spec)["label"] + " · 快速出片",
                                  videoModel=wan_tool.model_id(spec), task=task, prompt=shot["prompt"])]
            if "segmentDurations" in meta:
                part_id = uuid.uuid5(uuid.NAMESPACE_URL, f"yingge/{folder.name}/segment/{number}").hex
                shot["takes"][0]["segmentFile"] = f"media/{part_id}.mp4"
            roles = [r for r in spec.get("voiceCast", []) if not r["assetId"] or r["assetId"] in shot["assetIds"]]
            if roles:
                shot["takes"][0]["voiceCast"] = roles
            shot["selected"] = shot["id"]
            yield shot, key, part, start
            start += duration


def finish(folder, meta, project):
    media = {}
    for i, (shot, key, part, start) in enumerate(completed_shots(folder, meta, project), 1):
        clip = clip_file(folder, shot)
        if not clip.exists():
            progress(folder, f"正在剪出镜头 {i} / {len(project['shots'])}")
            segments.cut_clip(part / "video.mp4", clip, start, shot["duration"])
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
    count = part_count(meta)
    if not 1 <= number <= count:
        raise Problem("段号超出本片范围。")
    if number > 1 and not (folder / f"part-{number-1:02}/result.json").is_file():
        raise Problem("请先完成上一段，再继续本片。")
    locked = folder / "locked-board.json"
    raw = read(locked if locked.is_file() else folder / "board.json")
    project = storyboard(meta, raw, folder.name)
    if not locked.is_file():
        requests_for(meta, project)
        wan_tool.atomic_json(locked, raw)
    part = folder / f"part-{number:02}"
    part.mkdir(exist_ok=True)
    if not (part / "result.json").is_file():
        timings = shot_timings(meta, project)
        start = sum(len(segment) for segment in timings[:number-1])
        shots = project["shots"][start:start+len(timings[number-1])]
        request_file = part / "input.json"
        if request_file.is_file():
            req = read(request_file)
        else:
            if meta.get("continuity") and number > 1:
                prepare_following_part(folder, meta, project, number)
                apply_part_directions(part, shots)
            req = requests_for(meta, project)[number-1]
            req["shotPrompts"] = [shot["prompt"] for shot in shots]
        for name in req["refs"]:
            if not re.fullmatch(r"ref-[1-9][0-9]*\.(jpg|png)", name):
                raise Problem("参考图清单无效。")
            if not (part / name).is_file():
                shutil.copyfile(folder / name, part / name)
        if not request_file.is_file():
            wan_tool.atomic_json(request_file, req)
        progress(folder, f"{wan_tool.model_spec(req)['label']}视频 · 第 {number} / {count} 段", number)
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
    if meta.get("continuity"):
        prepare_following_part(folder, meta, project, number+1)
        message = f"第 {number} / {count} 段已完成，等待下一段画面参考。请结束本轮，工作台会自动继续。"
    else:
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
    with worker_lock(folder):
        if not 1 <= number <= part_count(read(folder / "input.json")):
            raise Problem("当前没有可单独重生成的视频段。", 409)
        state = folder / f"part-{number:02}/progress.json"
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
    for shot, key, part, start in completed_shots(folder, meta, project):
        moves.append((clip_file(folder, shot), store.asset(key)))
        if start == 0 and shot["takes"][0].get("segmentFile"):
            moves.append((part / "video.mp4", store.asset(shot["takes"][0]["segmentFile"])))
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
