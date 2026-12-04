"""Build the image inputs for one shot's DeepSeek conversation."""
import base64
import json
import os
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


def prompt_attachments(folder, can_send_images):
    manifest = folder / "input.json"
    data = json.loads(manifest.read_text("utf-8-sig"))
    names, labels = data["refs"], data["referenceLabels"]
    if len(names) != len(labels) or len(names) > 10 or bool(names) != data["has_reference"]:
        raise Problem("任务的参考图清单不完整，请从当前镜头重新生成。", 409)
    if names and not can_send_images:
        raise Problem("当前 Qwen Code 未提供图片输入能力，请更新 Qwen Code 后继续本任务。", 422)
    fields = ("assets", "segments", "target") if data.get("kind") == "quick" else ("shot",)
    context = {k: data[k] for k in ("name", "brief", "style", "ratio", "quality", "referenceLabels", *fields)}
    parts = [{"type": "resource", "resource": {"uri": manifest.as_uri(), "mimeType": "text/plain",
              "text": json.dumps(context, ensure_ascii=False)}}]
    for i, (name, label) in enumerate(zip(names, labels), 1):
        if name not in (f"ref-{i}.jpg", f"ref-{i}.png"):
            raise Problem("任务的参考图文件不匹配，请从当前镜头重新生成。", 409)
        parts.append(image_block(folder / name, f"图{i}（{label}）"))
    return parts
