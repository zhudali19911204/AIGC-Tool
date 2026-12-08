"""Image library shared by the projects in a workspace."""
import re
from collections import Counter

from PIL import Image, ImageOps, UnidentifiedImageError

from .store import Problem, now, pick, selected_assets, string
from .voice_profiles import voice_name


CATEGORIES = {"character": "人物", "scene": "场景"}
SIZES = ("1024*1536", "1536*1024", "1024*1024")
SHOT_IMAGE_LIMIT = 10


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
    voice = character_voice(con, fields["category"], fields.get("voice", ""))
    con.execute("""INSERT INTO image_assets(id,name,category,prompt,file,source,created,voice)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (aid, fields["name"], fields["category"], fields["prompt"], file, source, now(), voice))


def character_voice(con, category, value):
    if category != "character" or value == "":
        return ""
    voice_name(con, value)
    return value


def assign_assets(store, shot, ids):
    if isinstance(ids, list) and len(ids) + bool(shot["reference"]) > SHOT_IMAGE_LIMIT:
        raise Problem("每个镜头最多使用 10 张参考图，包含单独上传的参考图。")
    with store.db() as con:
        selected_assets(con, ids, shot.get("assetIds", []))
    shot["assetIds"] = ids


def describe_assets(rows):
    return [dict(id=a["id"], number=n, name=a["name"], category=CATEGORIES[a["category"]],
                 description=a["prompt"]) for n, a in enumerate(rows, 1)]


def shot_image_ids(assets, numbers, shot_index, *, allow_empty=False):
    if (not isinstance(numbers, list) or (not numbers and not allow_empty)
            or any(type(n) is not int or not 1 <= n <= len(assets) for n in numbers)
            or len(set(numbers)) != len(numbers)):
        raise Problem(f"请为镜头 {shot_index} 填写有效的素材编号 images。")
    if len(numbers) > SHOT_IMAGE_LIMIT:
        raise Problem(f"镜头 {shot_index} 引用了 {len(numbers)} 张图，每镜最多 {SHOT_IMAGE_LIMIT} 张。请将出场分配到多个镜头。")
    return [assets[n - 1]["id"] for n in numbers]


def board_shot_assets(assets, script, shots, require_all):
    assignments = [shot_image_ids(assets, s.get("images"), i, allow_empty=True) for i, s in enumerate(shots, 1)]
    if not require_all:
        return assignments
    used = {aid for row in assignments for aid in row}
    names = Counter(a["name"] for a in assets)
    # Match the longest name first so an appearance by “同事15” never counts as “同事1”.
    marker = re.compile(r"[\[【（(]\s*图\s*([1-9][0-9]*)\s*[\]】）)]")
    markers = set(marker.findall(script))
    names_pattern = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    mentions = set(re.findall(names_pattern, marker.sub("", script)))
    missing_shots, missing_script = [], []
    for asset in assets:
        number, name = asset["number"], asset["name"]
        label = f"图{number}「{name}」"
        if asset["id"] not in used:
            missing_shots.append(label)
        if str(number) not in markers and (names[name] != 1 or name not in mentions):
            missing_script.append(label)
    issues = []
    if missing_script:
        issues.append("剧本尚未写入" + "、".join(missing_script) + "。请在出场动作或场景说明中写资产名称或[图N]。")
    if missing_shots:
        issues.append("分镜尚未引用" + "、".join(missing_shots) + "。请在实际出镜的镜头填写 images。")
    if issues:
        raise Problem("".join(issues))
    return assignments
