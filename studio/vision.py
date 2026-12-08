"""Build labelled image inputs for storyboard, shot and quick-film conversations."""
import base64
import json
import os
import re
from io import BytesIO

from PIL import Image, ImageOps

from .assets import CATEGORIES
from .store import Problem, shot_assets


def shot_references(project, shot):
    assets = shot_assets(project, shot)
    if len(assets) != len(shot.get("assetIds", [])):
        raise Problem("有一张分镜资产图已不可用，请在镜头详情重新选择。", 409)
    refs = [(shot["reference"], "本镜外观")] if shot["reference"] else []
    refs.extend((a["file"], f"{CATEGORIES[a['category']]}「{a['name']}」") for a in assets)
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
    names, labels = data["refs"], data["referenceLabels"]
    if len(names) != len(labels) or len(names) > 10 or bool(names) != data["has_reference"]:
        raise Problem("任务的参考图清单不完整，请从当前镜头重新生成。", 409)
    history = data.get("previousShots", [])
    videos = [row for row in history if row.get("file")]
    if any(not row.get("sheet") or not row.get("row") for row in videos):
        raise Problem("前镜视频的画面表不完整，请重新生成本镜提示词。", 409)
    if (names or videos) and not can_send_images:
        raise Problem("当前 Qwen Code 未提供图片输入能力，请更新 Qwen Code 后继续本任务。", 422)
    if data.get("kind") == "board":
        fields = ("assets", "target")
    elif data.get("kind") in ("quick", "quick-part"):
        fields = ("assets", "segments", "target")
    else:
        fields = ("shot",)
    context = {k: data[k] for k in ("name", "brief", "style", "ratio", "quality", "referenceLabels", *fields)}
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
        if data.get("voiceLines"):
            context["voiceLines"] = data["voiceLines"]
    if "previousShots" in data:
        context["previousShots"] = [{k:v for k,v in row.items() if k != "file"} for row in history]
    if videos:
        context["historyLayout"] = "本镜参考图依 referenceLabels 排列。历史画面表依 sheet 编号，row 从上到下，每行从左到右为开头、中段和收尾。"
    for key in ("contextId", "part", "plannedShots"):
        if key in data:
            context[key] = data[key]
    parts = [{"type": "resource", "resource": {"uri": manifest.as_uri(), "mimeType": "text/plain",
              "text": json.dumps(context, ensure_ascii=False)}}]
    for i, (name, label) in enumerate(zip(names, labels), 1):
        if name not in (f"ref-{i}.jpg", f"ref-{i}.png"):
            raise Problem("任务的参考图文件不匹配，请从当前镜头重新生成。", 409)
        parts.append(image_block(folder / name, f"图{i}（{label}）"))
    for n in sorted({row["sheet"] for row in videos}):
        path = manifest.parent / f"history-{n}.jpg"
        shared = data.get("sharedSheets", {}).get(str(n))
        if shared:
            if data.get("kind") != "quick-part" or not re.fullmatch(r"sheet-[a-f0-9]{64}\.jpg", shared):
                raise Problem("前镜画面表文件名无效，请重新准备本镜任务。", 409)
            path = folder / "frame-cache" / shared
        parts.append(image_block(path, f"前镜视频画面表 {n}"))
    return parts


def pending_part(folder):
    if (folder / "result.json").is_file():
        return None
    stages = (p for p in folder.glob("part-*/continuity.json") if p.parent.name[5:].isdigit() and not (p.parent / "result.json").is_file())
    return min(stages, key=lambda p: int(p.parent.name[5:]), default=None)


def visual_turns(text, parts):
    final = [{"type":"text", "text":text}, *parts]
    if len(parts)-1 <= 10:
        return [final]
    context = json.loads(parts[0]["resource"]["text"])
    split = 1+len(context["referenceLabels"])
    sheets = parts[split:]
    turns = []
    for start in range(0, len(sheets), 10):
        batch = sheets[start:start+10]
        rows = [r for r in context["previousShots"] if start < r.get("sheet", 0) <= start+len(batch)]
        instruction = (f"先观察并记住历史画面表 {start+1} 至 {start+len(batch)}，每行从左到右为开头、中段和收尾。"
                       "本轮只确认收到资料并结束回复，等待工作台发送本镜的创作指令。\n" + json.dumps(rows, ensure_ascii=False))
        turns.append([{"type":"text","text":instruction}, *batch])
    context["historyLayout"] = "历史画面表已在本会话前置消息中依序发送。本条消息所附图片按 referenceLabels 排列。"
    parts[0]["resource"]["text"] = json.dumps(context, ensure_ascii=False)
    return [*turns, final[:split+1]]
