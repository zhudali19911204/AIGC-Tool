"""Wan Slash Command helper, run inside the user's interactive Qwen Code session."""
import base64
import hashlib
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, IncompleteRead
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps


ORIGIN = "https://token-plan.cn-beijing.maas.aliyuncs.com"
SUBMIT = ORIGIN + "/api/v1/services/aigc/video-generation/video-synthesis"
DEFAULT_VIDEO_MODEL = "wan3.0-video"
VIDEO_MODELS = {
    DEFAULT_VIDEO_MODEL: {"label": "Wan 3.0", "maxDuration": 30, "maxImages": 10, "maxPrompt": 20000},
    "happywan": {"label": "HappyWan", "maxDuration": 45, "maxImages": 50, "maxPrompt": 25000},
}


def model_id(request):
    model = request.get("videoModel", DEFAULT_VIDEO_MODEL)
    if not isinstance(model, str) or model not in VIDEO_MODELS:
        raise ValueError("视频模型不可用，请选择 Wan 3.0 或 HappyWan。")
    return model


def model_spec(request):
    return VIDEO_MODELS[model_id(request)]


def image_slots(request):
    reserved = sum(bool(frame) for frame in request.get("frameNeighbors", {}).values()) if request.get("matchFrames") else 0
    return model_spec(request)["maxImages"] - reserved


def uses_sheets(request):
    count = len(request.get("refs", []))
    if model_id(request) == DEFAULT_VIDEO_MODEL and request.get("matchFrames") and request.get("assetSheets"):
        return True
    return count > model_spec(request)["maxImages"] or (count > image_slots(request) and bool(request.get("assetSheets")))


class ApiError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def atomic_json(path, data):
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def ensure_job_exists(folder):
    # One worker may outlive its chat process. Quick-film parts share their parent's job.
    job = folder.parent if re.fullmatch(r"part-\d+", folder.name) else folder
    if job.parent.name != "runs" or not re.fullmatch(r"[a-f0-9]{32}", job.name):
        return
    database = job.parent.parent / "studio.sqlite3"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)) as con:
        if not con.execute("SELECT 1 FROM jobs WHERE id=?", (job.name,)).fetchone():
            raise InterruptedError("任务已删除。")


def remote(url, key, body=None, *, asynchronous=True, timeout=90, provider="百炼"):
    headers = {"Authorization": "Bearer " + key}
    if body is not None:
        headers["Content-Type"] = "application/json"
        if asynchronous:
            headers["X-DashScope-Async"] = "enable"
            if any(item.get("url", "").startswith("oss://") for item in body.get("input", {}).get("media", [])):
                headers["X-DashScope-OssResourceResolve"] = "enable"
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.load(res)
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read(32000))
            detail = ""
            if isinstance(error, dict):
                nested = error.get("base_resp")
                provider_message = nested.get("status_msg") if isinstance(nested, dict) else None
                detail = str(error.get("message") or provider_message or error.get("code") or "")
        except (ValueError, UnicodeError):
            detail = ""
        raise ApiError(exc.code, f"{provider} HTTP {exc.code} {redact_urls(detail)[:500]}".replace(key, "[redacted]")) from exc


def redact_urls(message):
    return re.sub(r"""(?:https?|oss)://[^\s"'<>]+""", "[素材地址]", message)


def remove_named_image_tags(text, names):
    """A named subject can retain an obsolete [图N] tag from an earlier asset order."""
    aliases = {alias for name in names for alias in (name, *name.split()[-1:]) if alias}
    if not aliases:
        return text
    pattern = "|".join(re.escape(n) for n in sorted(aliases, key=len, reverse=True))
    return re.sub(r"(" + pattern + r")\s*[\[【［]\s*(?:参考图|图)\s*\d+\s*[\]】］]", r"\1", text)


def prompt_name_issue(prompt, characters, asset_ids=None, label="本镜"):
    """Check the generated prose before reference labels or voice instructions are appended."""
    if not characters:
        return ""
    selected = characters if asset_ids is None else asset_ids
    required = list(dict.fromkeys(characters[i] for i in selected if i in characters))
    if not required:
        return ""
    patterns = []
    for name in sorted(set(characters.values()), key=len, reverse=True):
        start = r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]", name) else ""
        end = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", name) else ""
        patterns.append(start + re.escape(name) + end)
    mentioned = set(re.findall("|".join(patterns), prompt if isinstance(prompt, str) else ""))
    missing = [f"「{name}」" for name in required if name not in mentioned]
    return f"{label}提示词正文缺少人物资产名{'、'.join(missing)}。" if missing else ""


def voice_prompt(request):
    cast = request.get("voiceCast") or []
    if cast and request.get("matchFrames") and request.get("kind") != "video":
        raise ValueError("参考音色须使用普通视频生成模式。")
    voices = list(dict.fromkeys(r["voice"] for r in cast))
    if len(voices) > 5:
        raise ValueError("一次万相生成最多使用 5 种参考音色。")
    if not voices:
        return "", []
    lines = ["人物对白，样音仅提供音色。保留画面环境声，按分镜台词生成新语音。"]
    for role in cast:
        image = ""
        if role.get("image"):
            number = role["image"]
            packed = uses_sheets(request)
            if request.get("matchFrames") and not packed:
                number = min(number, image_slots(request))
            ref = f"素材 #{number}" if packed else f"图{number}"
            image = f"（{ref}中的人物）"
        lines.append(f"「{role['speaker']}」{image}说话时，音色参考音频{voices.index(role['voice']) + 1}。")
    if len(cast) == 1:
        lines.append(f"未标明说话人的台词由「{cast[0]['speaker']}」说出。")
    if request.get("voiceLines"):
        lines.append("依照以下台词和说话顺序演绎：\n" + request["voiceLines"])
    return "\n" + "\n".join(lines), voices


def voice_links(folder, voices):
    job = folder.parent if re.fullmatch(r"part-\d+", folder.name) else folder
    access = json.loads((job / "voice-service.json").read_text("utf-8"))
    rejected = folder / "voice-rejected.json"
    body = {"voices": voices, "rejected": json.loads(rejected.read_text("utf-8")) if rejected.is_file() else []}
    conn = HTTPConnection("127.0.0.1", access["port"], timeout=650)
    try:
        conn.request("POST", "/api/jobs/" + job.name + "/voice-references", json.dumps(body),
                     {"Content-Type": "application/json", "X-Studio-Voice": access["token"]})
        response = conn.getresponse()
        result = json.load(response)
        if response.status != 200:
            raise ValueError(result.get("error") or "工作台无法准备角色音色，请继续原任务。")
    except (OSError, IncompleteRead) as exc:
        raise ValueError("无法连接本机音色库，请在工作台继续原任务。") from exc
    finally:
        conn.close()
    return result["links"]


def image_media(folder, names, kind="reference_image"):
    paths = [folder / Path(name).name for name in names]
    if len(paths) == 1:
        raw = paths[0].read_bytes()
        mime = "image/png" if paths[0].suffix.lower() == ".png" else "image/jpeg"
    else:
        # At the ten-image limit the last two or three assets share a strip.
        # Keep both cut frames and the other assets at their original resolution.
        cell = 1024
        sheet = Image.new("RGB", (cell * len(paths), cell), "#252525")
        for column, path in enumerate(paths):
            with Image.open(path) as source:
                tile = ImageOps.contain(ImageOps.exif_transpose(source).convert("RGBA"),
                                        (cell, cell), Image.Resampling.LANCZOS)
                sheet.paste(tile, (column * cell + (cell - tile.width)//2, (cell - tile.height)//2), tile)
        buffer = BytesIO()
        sheet.save(buffer, format="JPEG", quality=94)
        raw, mime = buffer.getvalue(), "image/jpeg"
    if not raw:
        raise ValueError("参考图文件为空，请检查本镜的素材。")
    return {"type": kind, "url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")}


def sheet_images(folder, request, slots):
    refs, labels = request["refs"], request.get("referenceLabels", [])
    groups = request.get("assetSheets")
    if (len(labels) != len(refs) or not isinstance(groups, list) or not 1 <= len(groups) <= slots
            or not all(isinstance(page, list) and page and all(type(n) is int for n in page) for page in groups)
            or [n for page in groups for n in page] != list(range(1, len(refs) + 1))):
        raise ValueError("参考图表未完整覆盖本次选图，请重新准备任务。")
    media = []
    guide = ["分镜中的图N指参考图表中标有 #N 的素材格。按各格素材的外观拍摄，每格独立，成片中省略图表的编号、边框和排版。"]
    for i, numbers in enumerate(groups, 1):
        media.append(image_media(folder, [f"board-assets-{i}.jpg"]))
        guide.append(f"第{i}张图表包含" + "、".join(f"#{n} {labels[n-1]}" for n in numbers) + "。")
    return media, guide


def matched_images(folder, request):
    neighbors = request.get("frameNeighbors", {})
    anchors = []
    if neighbors.get("previous"):
        anchors.append(("previous-frame.jpg", "first_frame", "前镜尾帧", "起始的构图、姿态与运动方向"))
    if neighbors.get("next"):
        anchors.append(("next-frame.jpg", "last_frame", "后镜首帧", "结束时的构图与动作落点"))
    if not anchors:
        raise ValueError("衔接模式需要选择前镜尾帧或后镜首帧。")
    refs, labels = request.get("refs", []), request.get("referenceLabels", [])
    limit = model_spec(request)["maxImages"]
    if len(refs) != len(labels) or (len(refs) > limit and not request.get("packReferences")):
        raise ValueError(f"本镜参考图和名称不匹配或超过 {limit} 张，请重新选择。")
    if not refs and not request.get("voiceCast") and (neighbors.get("previous") or model_id(request) == "happywan"):
        return [image_media(folder, [name], kind) for name, kind, _, _ in anchors], ""
    slots = image_slots(request)
    packed = uses_sheets(request)
    if packed:
        media, guide = sheet_images(folder, request, slots)
    else:
        media, guide = [], []
        for i in range(min(slots, len(refs))):
            end = len(refs) if i == slots - 1 else i + 1
            media.append(image_media(folder, refs[i:end]))
            if end == i + 1:
                guide.append(f"图{i+1}对应{labels[i]}。")
            else:
                guide.append(f"图{i+1}从左到右分别为{'、'.join(labels[i:end])}，每格是一项独立素材。")
    if refs:
        guide.append("按所选人物图保持面貌和服装，按场景图保持空间布局，按道具图保持物件的外形与材质。" +
                     ("片段内按分镜时间码切镜。" if request.get("kind") == "segment" else "成片使用单一连续画面。"))
    for name, _, role, purpose in anchors:
        media.append(image_media(folder, [name]))
        source = f"输入的第{len(media)}张图片" if packed else f"图{len(media)}"
        guide.append(f"{source}为{role}，参照它安排本镜{purpose}。")
    return media, "".join(guide)


def blocking_prompt(folder, request):
    path = folder / "blocking-prompt.json"
    if not path.is_file():
        raise ValueError("请先按本次站位图写入 blocking-prompt.json，再执行生成命令。")
    draft = json.loads(path.read_text("utf-8-sig"))
    timeline = request["blockingTimeline"]
    marked = [row for row in timeline if row["guides"]]
    rows = draft.get("shots") if isinstance(draft, dict) else None
    if (not isinstance(rows, list) or draft.get("contextId") != request["contextId"] or len(rows) != len(marked)
            or any(not isinstance(item, dict) or item.get("id") != row["id"] for item, row in zip(rows, marked))):
        raise ValueError("站位拍摄稿须按本次 contextId 和镜头顺序逐一覆盖已标记分镜。")
    revised = {}
    for item, row in zip(rows, marked):
        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"请根据站位图补写「{row['title']}」的拍摄提示词。")
        issue = prompt_name_issue(prompt, {name:name for name in row["characters"]}, label=row["title"])
        if issue:
            raise ValueError(issue)
        names = [name for n in row["images"] for name in re.findall("「([^」]+)」", request["referenceLabels"][n-1])]
        revised[row["id"]] = remove_named_image_tags(prompt.strip(), names)
    lines = ["人物从各镜对应站位图的脚下圆点开始表演。原机位保留纵深和左右关系，换机位按地标还原同一空间位置。"
             "只拍摄真实场景和人物，画面中省略站位编号、圆点与引线。", request["sceneDirection"], request.get("style", "")]
    for i, row in enumerate(timeline, 1):
        text = revised.get(row["id"]) or "。".join(dict.fromkeys(filter(None,(row["visual"],row["camera"],row["prompt"]))))
        bindings = "。".join(f"图{n}为{request['referenceLabels'][n-1]}" for n in row["images"]+row["guides"])
        lines.append(f"第{i}镜 [{row['start']}–{row['start']+row['duration']}秒] {row['title']}。{bindings}。{text}")
        if row["line"]:
            lines.append("台词或旁白：" + row["line"])
    edge = draft.get("continuity")
    if isinstance(edge, str) and edge.strip():
        lines.append("按站位衔接首尾动作：" + edge.strip())
    return "\n".join(filter(None, lines)), revised


def payload(folder, request, links=None, *, layout=None):
    if request.get("recording") or (folder / "reference-sources.json").is_file():
        raise ValueError("旧版录音视频任务已停用。请在镜头详情生成台词配音。")
    model = model_id(request)
    profile = VIDEO_MODELS[model]
    duration = request["duration"]
    if type(duration) is not int or not 2 <= duration <= profile["maxDuration"]:
        raise ValueError(f"{profile['label']} 单次支持 2–{profile['maxDuration']} 秒。")
    if request.get("blockingTimeline"):
        layout = layout or blocking_prompt(folder, request)
    src = {"prompt": layout[0] if layout else request["prompt"]}
    if request.get("sceneDirection") and not layout:
        camera = request.get("shot", {}).get("camera")
        if camera and camera not in src["prompt"]:
            src["prompt"] += "\n本镜运镜：" + camera
        if request.get("checkCamera") is True:  # Older prepared runs with an explicit coverage check.
            src["prompt"] += "\n摄影机的全程运动限于以下机位图已覆盖的空间，在已确认的视野内完成衔接动作。"
        src["prompt"] += "\n参照场景图与人物站位，切换视角时保持人物与地标的空间关系。\n" + request["sceneDirection"]
    if request.get("kind") == "video":
        if request.get("shotNotes") and not layout:
            src["prompt"] += "\n本次分镜微调要求：" + request["shotNotes"]
        line = request.get("shot", {}).get("line")
        if line and not request.get("voiceLines") and line not in src["prompt"]:
            src["prompt"] += "\n本镜台词或旁白：" + line
        if request.get("timelineDuration") == 1:
            src["prompt"] += "\n本镜按完整 2 秒拍摄一个动作，从起始姿态自然推进到结束姿态，本机会加速回填为 1 秒。"
    if "referenceSelection" in request:
        selection = request["referenceSelection"]
        files = [selection["reference"]] if selection["reference"] else []
        files.extend(asset["file"] for asset in selection["assets"])
        files.extend(selection.get("viewRefs", []))
        expected = [f"ref-{n}{Path(file).suffix}" for n, file in enumerate(dict.fromkeys(files), 1)]
        originals = len(expected)
        for guide in request.get("blockingGuides", []):
            number = len(expected) + 1
            if guide["image"] != number or not 1 <= guide["source"] <= originals:
                raise ValueError("人物站位图与本镜场景不匹配，请重新生成本镜。")
            expected.append(f"ref-{number}.jpg")
        if request.get("refs") != expected or len(request.get("referenceLabels", [])) != len(expected):
            raise ValueError("任务图片清单与本镜选定的参考图不一致，请从当前分镜重新生成。")
    direction, voices = voice_prompt(request)
    if request.get("matchFrames"):
        media, guide = matched_images(folder, request)
        if guide:
            src["prompt"] += "\n" + guide
    elif uses_sheets(request):
        media, guide = sheet_images(folder, request, image_slots(request))
        src["prompt"] += "\n" + "".join(guide)
    else:
        media = [image_media(folder, [name]) for name in request.get("refs", [])]
    if voices:
        if not isinstance(links, list) or len(links) != len(voices) or any(
                not isinstance(u, str) or not u.startswith("https://") for u in links):
            raise ValueError("角色音色样音不完整，请继续原任务重新准备。")
        media.extend({"type": "reference_audio", "url": link} for link in links)
        src["prompt"] += direction
    if len(src["prompt"]) > profile["maxPrompt"]:
        raise ValueError(f"画面提示词、素材说明和台词合计超过 {profile['maxPrompt']} 字，请缩短后继续。")
    if media:
        src["media"] = media
    params = {"resolution": request["quality"], "ratio": request["ratio"], "duration": duration, "audio": True}
    if model == "happywan":
        fixed_frames = any(item["type"] in ("first_frame", "last_frame") for item in media)
        params["reference_task_type"] = "reference" if media and not fixed_frames else "auto"
        if fixed_frames:
            params["ratio"] = "adaptive"  # The workbench extracts these frames in the project's aspect ratio.
    return {"model": model, "input": src, "parameters": params}


class UnavailableVoice(ValueError):
    pass


def submit_once(folder, key, request):
    try:
        return submit_attempt(folder, key, request)
    except UnavailableVoice:
        return submit_attempt(folder, key, request)


def submit_attempt(folder, key, request):
    # Commit the claim before the POST. A lost response must never replay a paid request.
    with closing(sqlite3.connect(folder / "submission.sqlite3", timeout=10)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS submission (id INTEGER PRIMARY KEY, task TEXT)")
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT task FROM submission WHERE id=1").fetchone()
        if row:
            if row[0]:
                return row[0]
            raise RuntimeError("上次提交尚未取得任务编号。请先在百炼核对任务记录，避免重复扣减额度。")
        limit = model_spec(request)["maxPrompt"]
        layout = blocking_prompt(folder, request) if request.get("blockingTimeline") else None
        if request.get("requireContinuityPrompt") and not layout:
            directions = folder / "continuity-prompt.json"
            if not directions.is_file():
                raise ValueError("请先根据前镜实际画面和提示词写入本镜的 continuity-prompt.json。")
            refined = json.loads(directions.read_text("utf-8-sig"))
            prompt = refined.get("prompt") if isinstance(refined, dict) else None
            if not isinstance(prompt, str) or not prompt.strip() or refined.get("contextId") != request.get("contextId"):
                raise ValueError("本镜的新提示词与前镜资料不匹配，请重新参考本次附图。")
            issue = prompt_name_issue(prompt, request.get("promptCharacters"))
            if issue:
                raise ValueError(issue + "请在 continuity-prompt.json 中用人物原名写明动作后继续。")
            guidance = request.get("referenceText")
            if request.get("matchFrames") and request.get("refs"):
                guidance = None  # The exact image bindings are appended when the Wan media array is built.
            text = "\n".join(filter(None, [request.get("style"), prompt.strip(), guidance]))
            if request.get("kind") == "segment":
                text = request["prompt"] + "\n片段首尾的衔接调度：" + prompt.strip()
            if len(text) > limit:
                raise ValueError(f"本镜提示词超过 {limit} 字，请缩短后继续。")
            request = {**request, "prompt": text}
        direction, voices = voice_prompt(request)
        if voices and len((layout[0] if layout else request["prompt"]) + direction) > limit:
            raise ValueError(f"台词、音色指令和画面提示词合计超过 {limit} 字。")
        links = voice_links(folder, voices) if voices else []
        data = payload(folder, request, links, layout=layout)
        if request.get("kind") in ("video", "segment"):
            record = {"videoModel": data["model"], "prompt": data["input"]["prompt"]}
            if layout:
                record["shotPrompts"] = layout[1]
            if request.get("referenceLabels"):
                record["referenceLabels"] = request["referenceLabels"]
            atomic_json(folder / "submitted-prompt.json", record)
        ensure_job_exists(folder)
        con.execute("INSERT INTO submission VALUES(1,NULL)")
        con.commit()
        try:
            result = remote(SUBMIT, key, data)
        except ApiError as exc:
            if exc.status in (400, 401, 403, 404, 413, 422, 429):
                rejected = bool(voices and exc.status in (400, 403, 404, 422) and re.search(
                    r"not found or inaccessible|resource not found|expired.*url|url.*expired", str(exc), re.I))
                if rejected:
                    atomic_json(folder / "voice-rejected.json", [hashlib.sha256(u.encode()).hexdigest() for u in links])
                con.execute("DELETE FROM submission WHERE id=1")
                con.commit()
                if rejected:
                    raise UnavailableVoice("万相未能读取音色样音，请在工作台继续原任务以更新链接。") from None
            raise
        task = result.get("output", {}).get("task_id")
        if not task:
            raise RuntimeError("百炼未返回任务编号，请在控制台查看请求记录。")
        con.execute("UPDATE submission SET task=? WHERE id=1", (task,))
        return task


def download_bytes(url, temp):
    offset = temp.stat().st_size if temp.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as src:
        if src.status == 206:
            span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", src.headers.get("Content-Range", ""))
            if not span or int(span[1]) != offset or not offset <= int(span[2]) < int(span[3]):
                raise RuntimeError("服务器返回的续传位置无效。")
            expected = int(span[3])
            mode = "ab"
        else:
            length = src.headers.get("Content-Length")
            expected = int(length) if length is not None else None
            mode = "wb"
        with temp.open(mode) as out:
            while chunk := src.read(128 * 1024):
                out.write(chunk)
            size = out.tell()
        if expected is not None and size < expected:
            raise IncompleteRead(b"", expected - size)
        if expected is not None and size > expected:
            raise RuntimeError("下载的文件大小与服务器记录不符。")


def download(url, dest, validate=None):
    if urllib.parse.urlparse(url).scheme != "https":
        raise RuntimeError("百炼返回了无效的下载地址。")
    temp = dest.with_suffix("." + uuid.uuid4().hex + ".part")
    try:
        for attempt in range(4):
            try:
                download_bytes(url, temp)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    temp.unlink(missing_ok=True)
                elif exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
                if attempt == 3:
                    raise
            except (TimeoutError, ConnectionError, urllib.error.URLError, IncompleteRead) as exc:
                if attempt == 3:
                    raise RuntimeError("生成已完成，下载中断。请在原任务继续下载。") from exc
            time.sleep(2 ** attempt)
        if validate:
            validate(temp)
        else:
            with temp.open("rb") as f:
                if b"ftyp" not in f.read(32):
                    raise RuntimeError("下载的文件不是有效的 MP4。")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def retrieve_result(folder, key, task):
    (folder / "error.json").unlink(missing_ok=True)
    status_path = folder / "progress.json"
    for _ in range(160):
        ensure_job_exists(folder)
        last = remote(ORIGIN + "/api/v1/tasks/" + urllib.parse.quote(task, safe=""), key)
        out = last.get("output", {})
        status = out.get("task_status", "")
        atomic_json(status_path, {"task_id": task, "status": status})
        if status == "SUCCEEDED":
            ensure_job_exists(folder)
            download(out["video_url"], folder / "video.mp4")
            usage = last.get("usage") or {}
            receipt = folder / "video-receipt.json"
            if not receipt.exists():
                # The signed link and its duration allow later video edits to reuse the generated clip.
                duration = usage.get("output_video_duration")
                if duration is None and (folder / "input.json").is_file():
                    duration = json.loads((folder / "input.json").read_text("utf-8-sig")).get("duration")
                finished = time.time()
                if out.get("end_time"):
                    try:
                        date = datetime.fromisoformat(out["end_time"])
                        if date.tzinfo is None:
                            date = date.replace(tzinfo=timezone(timedelta(hours=8)))
                        finished = min(finished, date.timestamp())
                    except (TypeError, ValueError):
                        pass
                atomic_json(receipt, {"url": out["video_url"], "duration": duration, "expires_at": finished + 86400})
            atomic_json(folder / "result.json", {"task_id": task, "usage": usage})
            return
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise RuntimeError(str(out.get("message") or "百炼任务已结束，状态为 " + status)[:500])
        time.sleep(15)
    raise RuntimeError("任务仍在处理中，在工作台继续该会话即可按原任务编号查询。")


def run(folder):
    key = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY", "").strip()
    if not key.startswith("sk-sp-"):
        raise RuntimeError("请在工作台设置中配置 Token Plan 专属 Key。")
    req = json.loads((folder / "input.json").read_text("utf-8-sig"))
    task = submit_once(folder, key, req)
    retrieve_result(folder, key, task)


def main():
    folder = Path.cwd()
    try:
        run(folder)
    except Exception as exc:
        secret = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY")
        message = str(exc)
        if secret:
            message = message.replace(secret, "[redacted]")
        atomic_json(folder / "error.json", {"message": redact_urls(message)[:500]})
        print("视频任务未完成，详情已返回本地工作台。")
        return 1
    print("视频已保存，工作台将自动导入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
