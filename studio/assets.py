"""Image library shared by the projects in a workspace."""
import json

from PIL import Image, ImageOps, UnidentifiedImageError

from .store import Problem, now, pick, string


CATEGORIES = {"character": "人物", "scene": "场景"}
SIZES = ("1024*1536", "1536*1024", "1024*1024")


def asset_fields(data, require_prompt=False):
    category = pick(data.get("category"), tuple(CATEGORIES))
    name = string(data.get("name", ""), 120)
    prompt = string(data.get("prompt", ""), 8000)
    if not name:
        raise Problem("请填写资产名称。")
    if require_prompt and not prompt:
        raise Problem("请描述要生成的人物或场景。")
    return {"name": name, "category": category, "prompt": prompt}


def save_reference(stream, dest):
    try:
        with Image.open(stream) as im:
            if im.width * im.height > 50_000_000:
                raise Problem("图片超过 5000 万像素。")
            image = ImageOps.exif_transpose(im).convert("RGB")
            image.thumbnail((2048, 2048))
            image.save(dest, "JPEG", quality=91)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise Problem("无法读取图片，请选择 JPG、PNG 或 WebP。") from exc


def add_asset(con, aid, fields, file, source):
    con.execute("""INSERT INTO image_assets(id,name,category,prompt,file,source,created)
                   VALUES(?,?,?,?,?,?,?)""",
                (aid, fields["name"], fields["category"], fields["prompt"], file, source, now()))


def assign_assets(store, shot, ids):
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise Problem("请选择有效的资产图，每张只需添加一次。")
    if len(ids) + bool(shot["reference"]) > 10:
        raise Problem("每个镜头最多使用 10 张参考图，包含单独上传的参考图。")
    with store.db() as con:
        assets = {r["id"]: r for r in con.execute(
            "SELECT id,archived FROM image_assets WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}
    previous = shot.get("assetIds", [])
    if any(i not in assets or (assets[i]["archived"] and i not in previous) for i in ids):
        raise Problem("选中的资产不存在或已归档，请重新选择。", 409)
    shot["assetIds"] = ids
