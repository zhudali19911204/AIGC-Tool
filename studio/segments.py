"""Plan contiguous Wan requests while keeping editable shots and their video versions."""
import hashlib
import json
import re
import subprocess
import uuid

from . import continuity, export
from .assets import SHOT_IMAGE_LIMIT
from .store import Problem, quick_shot_id, seconds, shot_assets
from .vision import shot_references
from .wan_tool import DEFAULT_VIDEO_MODEL, VIDEO_MODELS, model_id, model_spec, remove_named_image_tags


MAX_IMAGES = SHOT_IMAGE_LIMIT


def budgets(total, image_count=0, min_parts=1, *, model=DEFAULT_VIDEO_MODEL):
    duration, images = VIDEO_MODELS[model]["maxDuration"], VIDEO_MODELS[model]["maxImages"]
    count = max(min_parts, (total + duration - 1) // duration, (image_count + images - 1) // images)
    if total < 2 * count:
        raise Problem(f"所选素材至少需要 {count} 个片段，请把目标时长调到至少 {2 * count} 秒。")
    base, extra = divmod(total, count)
    return [base + (i < extra) for i in range(count)]


PLAN = """按 input.json 的 segmentDurations 所列片段数，从片段1开始编排。每个片段由万相一次生成。
每段的分镜数量、切换时机、机位、动作和台词由你按剧情安排，同段的分镜应形成连续叙事。
在 shots 中为每镜填写 segment（从1开始的片段序号）和 duration（正整数秒，快切可用1秒）。同段相邻排列，
segmentDurations 是建议时长，可按转场调整切点。每个片段合计2至{maxDuration}秒，所有片段总长必须精确等于 target。
每片段全部分镜合计最多引用{maxImages}张不同的图片。按片段分配素材，片段内可以复用图片。
若提供 sourceScript 或简报中已有完整剧本，保留其剧情、顺序及台词，在此基础上拆分片段。"""


def assign(shots, raw, durations, model=DEFAULT_VIDEO_MODEL):
    """Keep story-driven boundaries. Infer omitted segment tags from the suggested timecodes."""
    limit = VIDEO_MODELS[model]["maxDuration"]
    if model != DEFAULT_VIDEO_MODEL:
        for shot in shots:
            shot["segmentModel"] = model
    if any("segment" in item for item in raw):
        totals = []
        for shot, item in zip(shots, raw):
            number = item.get("segment")
            if type(number) is not int or not 1 <= number <= len(durations) or number not in (len(totals), len(totals)+1):
                raise Problem("请按顺序为每个分镜填写片段序号，片段从1开始。")
            if number > len(totals):
                totals.append(0)
            totals[-1] += seconds(shot["duration"], 1, limit)
            if totals[-1] > limit:
                raise Problem(f"片段 {number} 超过 {limit} 秒，请按剧情调整分段。")
            shot["segment"] = number
        if any(t < 2 for t in totals):
            raise Problem("每个片段至少需要2秒，1秒的分镜可以与相邻分镜安排在同段。")
        if len(totals) != len(durations) or sum(totals) != sum(durations):
            raise Problem("片段数量或总时长不符，请核对 segmentDurations 和目标片长。")
        return
    number, elapsed = 1, 0
    for shot in shots:
        if number > len(durations):
            raise Problem("分镜的片段序号或总时长不符，请按 segmentDurations 顺序安排。")
        elapsed += seconds(shot["duration"], 1, limit)
        if elapsed > durations[number-1]:
            raise Problem(f"片段 {number} 的分镜超过 {durations[number-1]} 秒，请调整段内分镜时长。")
        shot["segment"] = number
        if elapsed == durations[number-1]:
            number, elapsed = number + 1, 0
    if elapsed or number != len(durations) + 1:
        raise Problem("分镜时长没有覆盖所有片段，请逐段核对 segmentDurations。")


def check_images(shots, model=DEFAULT_VIDEO_MODEL):
    seen = {}
    for shot in shots:
        ids = seen.setdefault(shot["segment"], set())
        ids.update(shot.get("assetIds", []))
        limit = VIDEO_MODELS[model]["maxImages"]
        if len(ids) > limit:
            raise Problem(f"片段 {shot['segment']} 合计引用超过{limit}张资产图，请在片段间重新分配出场。")


def shared_versions(shots):
    """Map each shared generation to its own cut in each shot of the current segment."""
    generations = {}
    for shot in shots:
        for take in shot["takes"]:
            # Segment jobs have a local ID. Quick films share one provider task per part.
            for field in ("segmentJob", "task", "segmentFile"):
                if take.get(field):
                    cuts = generations.setdefault((field, take[field]), {})
                    cuts[shot["id"]] = take["id"]
                    break
    return [cuts for cuts in generations.values() if len(cuts) > 1]


def layout(project):
    groups, files = [], set()
    previous, previous_model, was_packed = None, None, False
    assets = project.get("shotAssets", {})
    for shot in project["shots"]:
        refs = {assets.get(aid, {}).get("file", aid) for aid in shot.get("assetIds", [])}
        if shot.get("reference"):
            refs.add(shot["reference"])
        model = shot.get("segmentModel", DEFAULT_VIDEO_MODEL)
        profile = VIDEO_MODELS[model]
        mark = shot.get("segment")
        packed = mark is not None and bool(shot.get("packReferences"))
        if (not groups or model != previous_model or (mark is not None and mark != previous) or packed != was_packed
                or groups[-1]["duration"] + shot["duration"] > profile["maxDuration"]
                or (not packed and len(files | refs) > profile["maxImages"])):
            groups.append({"number": len(groups) + 1, "duration": 0, "shotIds": []})
            files = set()
        groups[-1]["shotIds"].append(shot["id"])
        groups[-1]["duration"] += shot["duration"]
        files.update(refs)
        previous, previous_model, was_packed = mark, model, packed
    return groups


def members(project, sid):
    group = next((g for g in layout(project) if sid in g["shotIds"]), None)
    if group is None:
        raise Problem("找不到要生成的片段，请重新选择。", 404)
    ids = set(group["shotIds"])
    return group, [s for s in project["shots"] if s["id"] in ids]


def neighbors(project, shots):
    return {"previous": continuity.adjacent_versions(project, shots[0]["id"])["previous"],
            "next": continuity.adjacent_versions(project, shots[-1]["id"])["next"]}


def fingerprint(project, shots, edges):
    rows = [{**{k:s.get(k) for k in ("id", "title", "duration", "visual", "camera", "line", "prompt", "selected")},
             "references": continuity.reference_selection(project, s)} for s in shots]
    return continuity.signature([*rows, {"edges":edges, **{k:project[k] for k in ("ratio","quality","style")}}])


def bind_image_numbers(text, numbers, assets=()):
    # Named annotations in a saved script can refer to the original brief's numbering.
    # The current shot already binds each asset by name. Keep bare local references.
    text = remove_named_image_tags(text, (a["name"] for a in assets))
    return re.sub(r"(?:参考图|(?<!构)图)\s*([1-9]\d*)", lambda m: numbers.get(m[1], m[0]), text)


def prepare(store, project, sid, meta, match):
    group, shots = members(project, sid)
    if group["duration"] < 2:
        raise Problem("万相单次至少生成2秒。请延长当前片段，或将这个1秒分镜与相邻分镜排在同段。")
    profile = model_spec(meta)
    if group["duration"] > profile["maxDuration"]:
        raise Problem(f"{profile['label']} 单次最多生成 {profile['maxDuration']} 秒。本段为 {group['duration']} 秒，请切换模型或缩短片段。")
    edges = neighbors(project, shots)
    if match is not None:
        continuity.check_frame_choice(edges, match)
    history = continuity.previous_shots(store, project, shots[0]["id"])
    refs, labels, plan = [], [], []
    lines = ["按以下片内时间码依次呈现各分镜，保留指定的景别变化、台词和切镜。各镜描述内部的时间从该镜起点计。", project["style"]]
    start = 0
    for i, shot in enumerate(shots, 1):
        bindings, image_numbers = [], {}
        for local_number, (file, label) in enumerate(shot_references(project, shot), 1):
            if label == "本镜外观":
                label = f"「{shot['title']}」外观参考"
            if file not in refs:
                refs.append(file)
                labels.append([])
            index = refs.index(file)
            if label not in labels[index]:
                labels[index].append(label)
            bindings.append(label if match else f"{label}参照图{index+1}")
            image_numbers[str(local_number)] = label if match else f"图{index+1}"
        details = list(dict.fromkeys(v for v in (shot["visual"], shot["camera"], shot["prompt"]) if v))
        if not details and not bindings:
            raise Problem(f"请先填写分镜「{shot['title']}」的画面或提示词。")
        end = start + shot["duration"]
        line = f"第{i}镜 [{start}–{end}秒] {shot['title']}。"
        content = bind_image_numbers("。".join(details), image_numbers, shot_assets(project, shot))
        line += "。".join([*bindings, content])
        if shot["prompt"] and shot.get("promptContext") == {"refineText": hashlib.sha256(shot["prompt"].encode()).hexdigest()}:
            line += "\n当前画面描述和运镜已修订，按这两项拍摄，沿用原提示词中与新调度一致的细节。"
        if shot["line"]:
            line += "\n台词或旁白：" + shot["line"]
        lines.append(line)
        plan.append({**{k:shot[k] for k in ("id","title","visual","camera","prompt","line","duration")},
                     "start":start, "images":bindings, "assetIds":shot.get("assetIds", []),
                     "baseDubbing":(shot.get("dubbing") or {}).get("file")})
        start = end
    prompt = "\n".join(filter(None, lines))
    if len(prompt) > profile["maxPrompt"]:
        raise Problem(f"片段的合并提示词超过 {profile['maxPrompt']} 字，请缩短段内分镜描述。")
    signature = fingerprint(project, shots, edges)
    meta.update(kind="segment", segmentNumber=group["number"], duration=start, plannedShots=plan,
                prompt=prompt, previousShots=history, has_reference=bool(refs),
                referenceLabels=["、".join(names) for names in labels],
                contextId=continuity.signature([*history, {"segment":signature}]),
                requireContinuityPrompt=bool(history or edges["next"] or match))
    if len(refs) > MAX_IMAGES:
        meta["packReferences"] = True
    if any(edges.values()):
        meta["frameNeighbors"] = edges
    if match:
        meta["matchFrames"] = True
    return refs


def cut_clip(source, target, start, duration, *, fit_one_second=False):
    if target.is_file():
        return
    ffmpeg = export.ffmpeg()
    if not ffmpeg:
        raise Problem("片段已生成，请运行 setup.cmd 安装 FFmpeg 后继续原任务，工作台将从原片剪出分镜。")
    temp = target.with_name(target.stem + "-" + uuid.uuid4().hex + ".tmp.mp4")
    try:
        filters = []
        if fit_one_second:
            # Sample even frames in the first half and odd frames in the second.
            # This keeps both cut frames when fitting 48 frames to the 24 fps timeline.
            filters = ["-vf", "fps=24,tpad=stop_mode=clone:stop_duration=2,trim=end_frame=48,"
                       "select='eq(mod(n,2),gte(n,24))',setpts=N/(24*TB)",
                       "-af", "asetpts=PTS-STARTPTS,atempo=2,apad"]
        export.command([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-ss", str(start),
                        "-i", str(source), "-t", str(duration), "-map", "0:v:0", "-map", "0:a:0?",
                        *filters, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18",
                        "-threads", "2", "-c:a", "aac", "-movflags", "+faststart", str(temp)])
        temp.replace(target)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Problem("片段已生成，本地分镜切分失败。请检查视频及 FFmpeg 后继续原任务。") from exc
    finally:
        temp.unlink(missing_ok=True)


def import_video(store, job, folder, task):
    spec = continuity.archived_input(folder / "input.json")
    revised = continuity.archived_input(folder / "submitted-prompt.json").get("shotPrompts", {})
    plan = spec["plannedShots"]
    full = "media/" + job["id"] + ".mp4"
    original = store.asset(full)
    source = original if original.is_file() else folder / "video.mp4"
    clips = []
    for i, row in enumerate(plan, 1):
        tid = quick_shot_id(job["id"], i)
        key = full if len(plan) == 1 else f"media/{tid}.mp4"
        local = folder / (tid + ".mp4")
        if len(plan) > 1 and not store.asset(key).is_file():
            cut_clip(source, local, row["start"], row["duration"])
        clips.append((row, tid, key, local))
    with store.db(write=True) as con:
        live = con.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not live or live[0] not in ("running","paused","error"):
            return
        p = store.get(con, job["project"])
        current = {s["id"]:s for s in p["shots"]}
        select = False
        if plan[0]["id"] in current:
            _, shots = members(p, plan[0]["id"])
            signature = fingerprint(p, shots, neighbors(p, shots))
            prior = continuity.previous_shots(store, p, shots[0]["id"])
            select = spec["contextId"] == continuity.signature([*prior, {"segment":signature}])
        if not original.is_file():
            source.replace(original)
        cast = spec.get("voiceCast", [])
        for row, tid, key, local in clips:
            if not store.asset(key).is_file():
                local.replace(store.asset(key))
            shot = current.get(row["id"])
            if shot is None:
                continue
            take = dict(id=tid, file=key, source=f"{model_spec(spec)['label']} · 片段 {spec['segmentNumber']}", task=task, videoModel=model_id(spec),
                        segmentJob=job["id"], segmentFile=full, prompt=revised.get(row["id"]) or row["prompt"] or row["visual"])
            if cast:
                take["voiceCast"] = [r for r in cast if not r.get("assetId") or r["assetId"] in row["assetIds"]]
                take["baseDubbing"] = row["baseDubbing"]
            if spec.get("matchFrames"):
                take["frameMatch"] = {side:{k:v for k,v in frame.items() if k != "file"}
                                      for side,frame in spec["frameNeighbors"].items() if frame}
            shot["takes"].append(take)
            if select:
                shot["selected"] = tid
        store.put(con, p)
        message = f"片段 {spec['segmentNumber']} 已生成，已导入 {len(plan)} 个分镜版本"
        if not select:
            message += "，创作资料已变更，可手动选用"
        con.execute("UPDATE jobs SET status='done',message=?,result=? WHERE id=?",
                    (message, json.dumps({"file":full, "segment":spec["segmentNumber"]}), job["id"]))
