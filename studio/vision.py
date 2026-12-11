"""Build labelled image inputs for storyboard, shot and quick-film conversations."""
import base64
import json
import math
import os
import re
from io import BytesIO

from PIL import Image, ImageDraw, ImageOps

from .assets import CATEGORIES
from . import staging
from .store import Problem, shot_assets


INLINE_IMAGES = 10


def board_sheet_groups(count, slots=INLINE_IMAGES):
    per_sheet = max(1, math.ceil(count / slots))
    return [list(range(first, min(first + per_sheet, count + 1))) for first in range(1, count + 1, per_sheet)]


def reference_sheet_groups(meta):
    reserved = sum(bool(frame) for frame in meta.get("frameNeighbors", {}).values()) if meta.get("matchFrames") else 0
    return board_sheet_groups(len(meta["refs"]), INLINE_IMAGES - reserved)


def write_board_sheets(folder, meta):
    """Keep each original and its number visible within the available image slots."""
    groups = reference_sheet_groups(meta)
    for page, numbers in enumerate(groups, 1):
        columns = math.ceil(math.sqrt(len(numbers)))
        cell = min(880, 1920 // columns)
        rows = math.ceil(len(numbers) / columns)
        sheet = Image.new("RGB", (columns * cell, rows * cell), "#212326")
        draw = ImageDraw.Draw(sheet)
        header, pad = min(45, cell // 4), max(2, cell // 90)
        for i, number in enumerate(numbers):
            x, y = (i % columns) * cell, (i // columns) * cell
            mark = f"#{number}"
            left, top, right, bottom = draw.textbbox((0, 0), mark)
            label = Image.new("L", (right-left, bottom-top))
            ImageDraw.Draw(label).text((-left, -top), mark, fill=255)
            label = ImageOps.contain(label, (cell-2*pad, header-2*pad), Image.Resampling.NEAREST)
            sheet.paste("white", (x + pad, y + pad), label)
            try:
                with Image.open(folder / meta["refs"][number-1]) as im:
                    if im.format not in ("JPEG", "PNG") or im.width * im.height > 50_000_000:
                        raise ValueError("unsupported image")
                    tile = ImageOps.contain(ImageOps.exif_transpose(im).convert("RGBA"),
                                            (cell - 2*pad, cell - header - pad), Image.Resampling.LANCZOS)
                    sheet.paste(tile, (x + (cell-tile.width)//2, y + header + (cell-header-tile.height)//2), tile)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                label = meta["referenceLabels"][number-1]
                raise Problem(f"无法读取图{number}（{label}），请检查这张资产图。", 422) from exc
        sheet.save(folder / f"board-assets-{page}.jpg", "JPEG", quality=90)
    meta["assetSheets"] = groups


def shot_references(project, shot):
    assets = shot_assets(project, shot)
    if len(assets) != len(shot.get("assetIds", [])):
        raise Problem("有一张分镜资产图已不可用，请在镜头详情重新选择。", 409)
    refs = []
    if shot["reference"]:
        marks = project.get("stageState", {}).get(shot["id"], {}).get("marks", [])
        label = f"{shot['title']} · 站位原图" if any(m["scene"] == shot["reference"] for m in marks) else "本镜外观"
        refs.append((shot["reference"], label))
    refs.extend((a["file"], f"{CATEGORIES[a['category']]}「{a['name']}」") for a in assets)
    refs.extend(staging.references(project, shot))
    return refs


def image_block(path, label):
    # Ten visually detailed inputs must also fit in one inline model request.
    limit = 1_500_000
    try:
        configured = int(os.environ.get("QWEN_CODE_MAX_INLINE_MEDIA_BYTES", limit))
        if configured > 0:
            limit = min(limit, configured)
    except ValueError:
        pass
    try:
        with Image.open(path) as img:
            if img.format not in ("JPEG", "PNG") or img.width * img.height > 50_000_000:
                raise ValueError("unsupported image")
            img.load()
            if path.stat().st_size <= limit and max(img.size) <= 2048:
                mime, raw = Image.MIME[img.format], path.read_bytes()
            else:
                preview = ImageOps.exif_transpose(img).convert("RGBA")
                preview.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                rgb = Image.new("RGB", preview.size, "white")
                rgb.paste(preview, mask=preview.getchannel("A"))
                while True:
                    buf = BytesIO()
                    rgb.save(buf, "JPEG", quality=88)
                    mime, raw = "image/jpeg", buf.getvalue()
                    if len(raw) <= limit:
                        break
                    if max(rgb.size) <= 256:
                        raise ValueError("image exceeds inline limit")
                    rgb.thumbnail((max(1, rgb.width * 3 // 4), max(1, rgb.height * 3 // 4)), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise Problem(f"无法发送{label}，请检查图片文件并重新选择。", 422) from exc
    return {"type": "image", "mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}


def prompt_attachments(folder, can_send_images, manifest=None):
    manifest = manifest or folder / "input.json"
    data = json.loads(manifest.read_text("utf-8-sig"))
    if data.get("kind") == "autocut":
        if not can_send_images:
            raise Problem("AI 剪辑需要 Qwen Code 的图片输入能力，请更新后继续原任务。", 422)
        context = {k:data[k] for k in ("kind","name","brief","style","script","editTarget","pace","notes","referenceLabels")}
        context["sources"] = [{k:v for k,v in row.items() if k not in ("file","take","stamp","shot")}
                              for row in data["sources"]]
        context["taskInstructions"] = (folder / ".qwen/commands/studio-task.md").read_text("utf-8")
        parts = [{"type":"resource","resource":{"uri":manifest.as_uri(),"mimeType":"text/plain",
                                                 "text":json.dumps(context, ensure_ascii=False)}}]
        for n in sorted({s["sheet"] for s in context["sources"]}):
            parts.append(image_block(folder / f"cut-{n}.jpg", f"剪辑素材画面表{n}"))
        return parts
    names, labels = data["refs"], data["referenceLabels"]
    board = data.get("kind") == "board"
    planning = board or data.get("kind") in ("quick", "quick-part", "insert_segment")
    if (len(names) != len(labels) or bool(names) != data["has_reference"]
            or (len(names) > INLINE_IMAGES and not (planning or data.get("packReferences")))):
        raise Problem("任务的参考图清单不完整，请从当前镜头重新生成。", 409)
    history = data.get("previousShots", [])
    versions = data.get("versionReferences", [])
    videos = [row for row in [*history, *versions] if row.get("file")]
    if any(not row.get("sheet") or not row.get("row") for row in videos):
        raise Problem("镜头视频的画面表不完整，请重新准备本镜任务。", 409)
    neighbors = data.get("frameNeighbors", {})
    if (names or videos or neighbors) and not can_send_images:
        raise Problem("当前 Qwen Code 未提供图片输入能力，请更新 Qwen Code 后继续本任务。", 422)
    if board:
        fields = ("assets", "target") if "assets" in data else ("target",)
    elif data.get("kind") in ("quick", "quick-part"):
        fields = ("assets", "target")
    elif data.get("kind") == "scene_check":
        fields = ("script", "catalog", "checkShots")
    elif data.get("blockingTimeline"):
        fields = ("duration", "segmentNumber") if data.get("kind") == "segment" else ("duration",)
    elif data.get("kind") == "segment":
        fields = ("segmentNumber", "duration", "plannedShots")
    elif data.get("kind") == "insert_segment":
        fields = ("script", "target", "notes", "insertNumber", "adjacent", "assets")
    elif data.get("kind") == "optimize_segment":
        fields = ("segmentNumber", "duration", "optimization", "script", "nextShot")
    elif data.get("kind") == "optimize":
        fields = ("shot", "optimization", "script")
    else:
        fields = ("shot",)
    context = {k: data[k] for k in ("name", "brief", "style", "ratio", "quality", "referenceLabels", *fields)}
    if "shot" in context and data.get("promptCharacters"):
        context["shot"]["characterNames"] = list(data["promptCharacters"].values())
    sheets = []
    if len(names) > INLINE_IMAGES or data.get("assetSheets"):
        sheets = reference_sheet_groups(data)
        if sheets != data.get("assetSheets") or (planning and [a["number"] for a in data["assets"]] != list(range(1, len(names)+1))):
            raise Problem("参考图表与所选素材清单不一致，请重新创建任务。", 409)
        context["assetSheets"] = sheets
        context["assetLayout"] = ("按 assetSheets 的页序读图。每格左上角的 #N 对应 referenceLabels 中第 N 张原图。"
                                  "同页各格是独立素材。分镜画面和提示词使用各素材的名称。")
        if planning:
            context["assetLayout"] += "每格的编号也是 assets.number，填写 images 时沿用这个编号。"
    command = folder / ".qwen/commands/studio-task.md"
    if command.is_file():
        # Multimodal ACP clients may forward the slash command literally. Ship the actual
        # workstation instructions in the same model input as the labelled frames.
        context["taskInstructions"] = command.read_text("utf-8")
    if data.get("kind") == "quick-part":
        n = data["part"]
        context["currentStep"] = f"根据附图续写第 {n} 段各镜提示词，写 part-{n:02}/directions.json，再执行第 {n} 段的命令。"
    if "kind" in data:
        context["kind"] = data["kind"]
    if data.get("voiceCast"):
        context["voiceCast"] = [{k: r[k] for k in ("assetId", "speaker", "image") if k in r} for r in data["voiceCast"]]
        if "segmentDurations" in data and data.get("kind") == "quick":
            voices = list(dict.fromkeys(r["voice"] for r in data["voiceCast"]))
            for entry, role in zip(context["voiceCast"], data["voiceCast"]):
                entry["voiceGroup"] = voices.index(role["voice"]) + 1
        if data.get("voiceLines"):
            context["voiceLines"] = data["voiceLines"]
    if "previousShots" in data:
        context["previousShots"] = [{k:v for k,v in row.items() if k != "file"} for row in history]
    if "versionReferences" in data:
        context["versionReferences"] = [{k:v for k,v in row.items() if k != "file"} for row in versions]
    if videos:
        ref_order = "本镜参考图表按 assetSheets 页序排列。" if sheets else "本镜参考图依 referenceLabels 排列。"
        context["historyLayout"] = ref_order + "历史画面表依 sheet 编号，row 从上到下，每行从左到右为开头、中段和收尾。"
        if versions and data.get("kind") == "optimize_segment":
            context["historyLayout"] += " versionReferences 是段内各分镜当前选用的视频，用镜号和 sheet、row 找到对应画面。"
        elif versions:
            context["historyLayout"] += " 前镜与本镜各版本按各自的 sheet、row 定位。带有「本镜历史版本」的行供对照本镜原有画面。"
    if neighbors:
        context["frameNeighbors"] = {side: {k: src[k] for k in ("number", "version", "title")}
                                     for side, src in neighbors.items() if src}
        context["frameLayout"] = "画面表之后，依次附上清单中已有的 previous（前镜尾帧）和 next（后镜首帧）。"
        if data.get("matchFrames") and names:
            context["frameLayout"] += " 万相同步使用本镜全部参考图和这些衔接画面。按资产名称写明人物、地点及使用的道具，由工作台按最终提交顺序补充图号。"
    for key in ("contextId", "videoModel", "part", "plannedShots", "segmentDurations", "segments", "sourceScript", "shotNotes", "timelineDuration", "sceneDirection", "blockingGuides", "blockingTimeline"):
        if key in data and not (key == "plannedShots" and data.get("blockingTimeline")):
            context[key] = data[key]
    if data.get("kind") == "segment" and not data.get("blockingTimeline"):
        context["plannedShots"] = [{k:v for k,v in row.items() if k != "baseDubbing"} for row in data["plannedShots"]]
    parts = [{"type": "resource", "resource": {"uri": manifest.as_uri(), "mimeType": "text/plain",
              "text": json.dumps(context, ensure_ascii=False)}}]
    for i, (name, label) in enumerate(zip(names, labels), 1):
        if name not in (f"ref-{i}.jpg", f"ref-{i}.png"):
            raise Problem("任务的参考图文件不匹配，请从当前镜头重新生成。", 409)
        if not sheets:
            parts.append(image_block(folder / name, f"图{i}（{label}）"))
    for page, numbers in enumerate(sheets, 1):
        parts.append(image_block(folder / f"board-assets-{page}.jpg", f"资产图表 {page}（图{numbers[0]} 至图{numbers[-1]}）"))
    for n in sorted({row["sheet"] for row in videos}):
        path = manifest.parent / f"history-{n}.jpg"
        shared = data.get("sharedSheets", {}).get(str(n))
        if shared:
            if data.get("kind") != "quick-part" or not re.fullmatch(r"sheet-[a-f0-9]{64}\.jpg", shared):
                raise Problem("前镜画面表文件名无效，请重新准备本镜任务。", 409)
            path = folder / "frame-cache" / shared
        parts.append(image_block(path, f"镜头版本画面表 {n}"))
    for side, label in (("previous", "前镜尾帧"), ("next", "后镜首帧")):
        if neighbors.get(side):
            parts.append(image_block(folder / f"{side}-frame.jpg", label))
    return parts


def pending_part(folder):
    if (folder / "result.json").is_file():
        return None
    stages = (p for p in folder.glob("part-*/continuity.json") if p.parent.name[5:].isdigit() and not (p.parent / "result.json").is_file())
    return min(stages, key=lambda p: int(p.parent.name[5:]), default=None)


def visual_turns(text, parts):
    final = [{"type":"text", "text":text}, *parts]
    if len(parts)-1 <= INLINE_IMAGES:
        return [final]
    context = json.loads(parts[0]["resource"]["text"])
    split = 1 + len(context.get("assetSheets") or context["referenceLabels"])
    neighbors = context.get("frameNeighbors", {})
    labels = [label for side, label in (("previous", "前镜尾帧"), ("next", "后镜首帧")) if neighbors.get(side)]
    end = len(parts) - len(labels)
    sheets, frames = parts[split:end], parts[end:]
    turns = []
    editing = context.get("kind") == "autocut"
    label = "剪辑素材画面表" if editing else "历史画面表"
    sources = context["sources"] if editing else [*context.get("previousShots", []), *context.get("versionReferences", [])]
    for start in range(0, len(sheets), INLINE_IMAGES):
        batch = sheets[start:start+INLINE_IMAGES]
        rows = [r for r in sources if start < r.get("sheet", 0) <= start+len(batch)]
        layout = "每格标有素材时间和 24fps 帧号。" if editing else "每行从左到右为开头、中段和收尾。"
        instruction = (f"先观察并记住{label} {start+1} 至 {start+len(batch)}，{layout}"
                       "本轮只确认收到资料并结束回复，等待工作台发送本镜的创作指令。\n" + json.dumps(rows, ensure_ascii=False))
        turns.append([{"type":"text","text":instruction}, *batch])
    if sheets:
        order = "assetSheets 页序" if context.get("assetSheets") else "referenceLabels 顺序"
        context["historyLayout"] = f"{label}已在本会话前置消息中依序发送。本条消息的参考图按 {order} 排列。"
    if frames and split - 1 + len(frames) > INLINE_IMAGES:
        note = "本批最后的单帧图片依次为" + "、".join(labels) + "。记住切点的动作与构图。"
        if turns and len(turns[-1]) - 1 + len(frames) <= INLINE_IMAGES:
            turns[-1][0]["text"] += "\n" + note
            turns[-1].extend(frames)
        else:
            turns.append([{"type":"text", "text":note+" 本轮只确认收到资料，等待创作指令。"}, *frames])
        context["frameLayout"] = "、".join(labels) + "已在前置消息中按顺序发送。"
        frames = []
    elif frames:
        context["frameLayout"] = "本镜参考图之后，最后的单帧图片依次为" + "、".join(labels) + "。"
    parts[0]["resource"]["text"] = json.dumps(context, ensure_ascii=False)
    return [*turns, final[:split+1]+frames]
