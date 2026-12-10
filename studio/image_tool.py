"""Token Plan image generation, invoked by a user-initiated Qwen Code session."""
import json
import os
from pathlib import Path

from PIL import Image

from .assets import CATEGORIES, SIZES, asset_fields
from .store import pick
from .wan_tool import ORIGIN, ApiError, atomic_json, download, ensure_job_exists, remote


MODEL = "qwen-image-3.0-pro"
ENDPOINT = ORIGIN + "/api/v1/services/aigc/multimodal-generation/generation"


def payload(request, folder=None):
    fields = asset_fields(request, require_prompt=True)
    prompt = f"{CATEGORIES[fields['category']]}资产图《{fields['name']}》。{fields['prompt']}"
    if fields["category"] == "prop":
        prompt += "\n清楚呈现道具的外形、材质及可辨认的细节，供后续分镜参考。"
    if request.get("style"):
        prompt += "\n视觉风格：" + request["style"]
    content = []
    if request.get("kind") in ("scene_view","scene_grid"):
        from .vision import image_block
        refs = request.get("refs", [])
        if folder is None or not 1 <= len(refs) <= 3:
            raise ValueError("补充机位需要原场景图。")
        for i, file in enumerate(refs, 1):
            if file not in (f"ref-{i}.jpg", f"ref-{i}.png"):
                raise ValueError("补充机位的参考图无效。")
            block = image_block(folder / file, "机位参考图")
            content.append({"image": "data:" + block["mimeType"] + ";base64," + block["data"]})
    content.append({"text": prompt})
    return {"model": MODEL, "input": {"messages": [{"role": "user", "content": content}]},
            "parameters": {"size": pick(request["size"], SIZES), "n": 1}}


def validate_png(path):
    with Image.open(path) as image:
        if image.format != "PNG" or image.width * image.height > 50_000_000:
            raise ValueError("生成结果不是有效的 PNG 图片。")
        image.verify()
    with Image.open(path) as image:
        image.load()


def receipt(folder, key, request):
    record = folder / "image-receipt.json"
    if record.is_file():
        return json.loads(record.read_text("utf-8"))
    body = payload(request, folder)
    ensure_job_exists(folder)
    claim = folder / "image-submitted"
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        raise RuntimeError("上次生图请求尚未返回图片地址，请先在百炼核对该次请求。") from None
    try:
        response = remote(ENDPOINT, key, body, asynchronous=False, timeout=300)
    except ApiError as exc:
        if exc.status in (400, 401, 403, 404, 413, 422, 429):
            claim.unlink(missing_ok=True)
        raise
    if response.get("code"):
        claim.unlink(missing_ok=True)
        raise RuntimeError(str(response.get("message") or response["code"])[:500])
    choices = response.get("output", {}).get("choices") or []
    urls = [item["image"] for choice in choices for item in choice.get("message", {}).get("content", [])
            if isinstance(item.get("image"), str) and item["image"].startswith("https://")]
    if not urls:
        raise RuntimeError("百炼未返回图片地址，请在控制台核对这次请求。")
    result = {"request_id": response.get("request_id", ""), "url": urls[0]}
    atomic_json(record, result)
    return result


def run(folder, key):
    if (folder / "result.json").is_file():
        return
    if not key.startswith("sk-sp-"):
        raise RuntimeError("请在映格的套餐设置中配置 Token Plan 专属 Key。")
    request = json.loads((folder / "input.json").read_text("utf-8-sig"))
    (folder / "error.json").unlink(missing_ok=True)
    atomic_json(folder / "progress.json", {"status": "IMAGE_GENERATING"})
    result = receipt(folder, key, request)
    ensure_job_exists(folder)
    atomic_json(folder / "progress.json", {"status": "IMAGE_DOWNLOADING"})
    download(result["url"], folder / "asset.png", validate=validate_png)
    atomic_json(folder / "result.json", {"request_id": result["request_id"], "model": MODEL})


def main():
    folder = Path.cwd()
    key = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY", "").strip()
    try:
        run(folder, key)
    except Exception as exc:
        message = str(exc).replace(key, "[已隐藏]") if key else str(exc)
        atomic_json(folder / "error.json", {"message": message[:500]})
        print("资产图任务未完成，详情已返回映格。")
        return 1
    print("图片已生成，可回到映格查看结果。")
    return 0
