"""A shared scene's 3×3 camera reference and its nine individually usable photographs."""
import hashlib
import io
import json
import tempfile
from pathlib import Path

from PIL import Image

from .assets import read_reference
from .store import Problem, selected_assets, shot_by_id, string, uid


def setup(con):
    con.execute("""CREATE TABLE IF NOT EXISTS scene_grids (
                id TEXT PRIMARY KEY, scene TEXT NOT NULL, sheet TEXT, cells TEXT NOT NULL, active INTEGER NOT NULL)""")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_scene_grid ON scene_grids(scene) WHERE active=1")


def cell_file(key):
    return f"media/{key}.jpg"


def attach(con, scenes):
    rows = con.execute("SELECT * FROM scene_grids WHERE active=1 AND scene IN (SELECT value FROM json_each(?))",
                       (json.dumps(list(scenes)),))
    for row in rows:
        scene = scenes[row["scene"]]
        scene["grid"] = dict(id=row["id"], file=row["sheet"] or scene["file"], cells=[
            dict(id=key, file=cell_file(key), number=n, name=f"九宫格 {n} 号机位")
            for n, key in enumerate(json.loads(row["cells"]), 1)])


def cleanup(store, con):
    rows = con.execute("""SELECT * FROM scene_grids g WHERE active=0
                          OR NOT EXISTS (SELECT 1 FROM image_assets a WHERE a.id=g.scene)""").fetchall()
    for row in rows:
        files = [cell_file(key) for key in json.loads(row["cells"])]
        if row["sheet"]:
            files.append(row["sheet"])
        try:
            for file in files:
                store.asset(file).unlink(missing_ok=True)
        except OSError:
            continue  # An open preview can hold a file on Windows. Retry on startup.
        con.execute("DELETE FROM scene_grids WHERE id=?", (row["id"],))


def current_scene(project, sid, scene_id, expected):
    if scene_id not in project["stageState"].get(sid, {}).get("scenes", []):
        raise Problem("当前分镜的场景已改变，请重新选择场景。", 409)
    scene = project["shotAssets"][scene_id]
    if expected != scene.get("grid", {}).get("id", ""):
        raise Problem("场景九宫格已更新，请重新打开后查看当前机位。", 409)
    return scene


def select(project, sid, data):
    scene = current_scene(project, sid, data.get("scene"), data.get("grid"))
    cell = data.get("cell")
    if not scene.get("grid") or cell is not None and not any(c["id"] == cell for c in scene["grid"]["cells"]):
        raise Problem("请选择当前九宫格中的机位。", 409)
    selected = shot_by_id(project, sid).setdefault("sceneAngles", {})
    if cell is None:
        selected.pop(scene["id"], None)
    else:
        selected[scene["id"]] = cell


def chosen(scene, shot):
    key = shot.get("sceneAngles", {}).get(scene["id"])
    return next((c for c in scene.get("grid", {}).get("cells", []) if c["id"] == key), None)


def image_plan(project, sid, data):
    if not isinstance(data, dict):
        raise Problem("请选择要生成九宫格的场景。")
    scene = current_scene(project, sid, data.get("scene"), data.get("grid"))
    notes = string(data.get("notes", ""), 2000)
    refs = [scene["file"]]
    source = next((v for v in scene.get("views", []) if v["id"] == data.get("source")), None)
    if data.get("source") not in (None, "base") and not source:
        raise Problem("参考机位已更新，请重新选择。", 409)
    if source:
        refs.append(source["file"])
    prompt = (f"图1是场景「{scene['name']}」的原始参考。"
              + (f"图2是该场景的「{source['name']}」机位。" if source else "")
              + "制作一张严格等分为三行三列、尺寸一致、贴边无缝排列的场景多机位摄影联系表。每格都是同一个地点，"
                "分别从入口全景、入口向左、入口向右、左侧斜拍、中轴正视、右侧斜拍、左后方、反打和右后方取景。"
                "各机位沿用同一空间结构、门窗位置、固定物件、材质与照明。用相邻机位共同可见的地标衔接。"
                "只呈现空场，无人物、文字、编号、边框与水印。")
    if scene["prompt"]:
        prompt += "场景资料：" + scene["prompt"][:2000]
    if notes:
        prompt += "。本次要求：" + notes
    return dict(kind="scene_grid", name=scene["name"][:110]+" · 多机位九宫格", category="scene", scene=scene["id"],
                grid=data["grid"], sceneName=scene["name"], notes=notes, prompt=prompt, size="1536*1024",
                source=source["id"] if source else "base", style=project["style"]), refs


def write_grid(folder, mode, sources, key, cells):
    if mode in ("sheet", "base"):
        with read_reference(sources[0]) as sheet:
            w, h = sheet.size
            if min(w, h) < 3:
                raise Problem("拼图尺寸太小，无法分成三行三列。")
            for i, cell in enumerate(cells):
                y, x = divmod(i, 3)
                bounds = (x*w//3, y*h//3, (x+1)*w//3, (y+1)*h//3)
                with sheet.crop(bounds) as tile:
                    tile.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                    tile.save(folder/f"{cell}.jpg", quality=93)
            if mode == "sheet":
                sheet.thumbnail((3072, 3072), Image.Resampling.LANCZOS)
                sheet.save(folder/f"{key}.jpg", quality=93)
        return
    for cell, src in zip(cells, sources):
        with read_reference(src) as tile:
            tile.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            tile.save(folder/f"{cell}.jpg", quality=93)
    with Image.open(folder/f"{cells[0]}.jpg") as first:
        scale = 896 / max(first.size)
        w, h = (max(1, round(d*scale)) for d in first.size)
    with Image.new("RGB", (3*w, 3*h), "#222222") as sheet:
        for i, cell in enumerate(cells):
            with Image.open(folder/f"{cell}.jpg") as tile:
                ratio = min(w/tile.width, h/tile.height)
                size = tuple(max(1, round(d*ratio)) for d in tile.size)
                with tile.resize(size, Image.Resampling.LANCZOS) as fit:
                    y, x = divmod(i, 3)
                    sheet.paste(fit, (x*w+(w-fit.width)//2, y*h+(h-fit.height)//2))
        sheet.save(folder/f"{key}.jpg", quality=93)


def replace(store, pid, sid, scene_id, expected, revision, mode, uploads, asset_ids=(), *, approval=None):
    counts = {"sheet":1, "photos":9, "base":0, "remove":0, "asset-sheet":1, "asset-photos":9}
    library = mode in ("asset-sheet", "asset-photos")
    if (mode not in counts or len(asset_ids if library else uploads) != counts[mode]
            or (uploads if library else asset_ids)):
        raise Problem("请选择一张完整的 3×3 拼图，或九张独立的机位照片。")

    def approved(con):
        if approval is None:
            return False
        job = con.execute("SELECT status,result FROM jobs WHERE id=?", (approval[0],)).fetchone()
        if not job or job["status"] not in ("ready","done") or json.loads(job["result"])["sourceDigest"] != approval[1]:
            raise Problem("九宫格草案已更新，请重新预览后采用。", 409)
        return job["status"] == "done"

    with store.db() as con:
        p = store.get(con, pid, revision)
        if approved(con):
            return p
        scene = current_scene(p, sid, scene_id, expected)
        sources = uploads
        if library:
            assets = selected_assets(con, list(asset_ids), p["shotAssets"], max_count=9)
            sources = [store.asset(a["file"]) for a in assets]
            mode = "base" if asset_ids == [scene_id] else mode.removeprefix("asset-")
    if mode == "remove" and not scene.get("grid"):
        raise Problem("当前场景没有九宫格。", 409)
    if mode == "base":
        sources = [store.asset(scene["file"])]
    key = uid()
    cells = [uid() for _ in range(9)]
    with tempfile.TemporaryDirectory(dir=store.root) as tmp:
        folder = Path(tmp)
        if mode != "remove":
            write_grid(folder, mode, sources, key, cells)
        published = []
        try:
            with store.db(write=True) as con:
                p = store.get(con, pid, revision)
                if approved(con):
                    return p
                current_scene(p, sid, scene_id, expected)
                con.execute("UPDATE scene_grids SET active=0 WHERE scene=? AND active=1", (scene_id,))
                if mode != "remove":
                    for part in folder.iterdir():
                        dest = store.asset("media/"+part.name)
                        part.replace(dest)
                        published.append(dest)
                    sheet = None if mode == "base" else cell_file(key)
                    con.execute("INSERT INTO scene_grids(id,scene,sheet,cells,active) VALUES(?,?,?,?,1)",
                                (key,scene_id,sheet,json.dumps(cells)))
                result = store.put(con, p)
                if approval:
                    con.execute("UPDATE jobs SET status='done',message='九宫格已用于场景' WHERE id=?", (approval[0],))
        except Exception:
            for dest in published:
                dest.unlink(missing_ok=True)
            raise
    with store.db(write=True) as con:
        cleanup(store, con)
    return result


def adopt(store, job, source_digest):
    if job["status"] not in ("ready", "done") or json.loads(job["result"])["sourceDigest"] != source_digest:
        raise Problem("请预览当前九宫格草案后再采用。", 409)
    if job["status"] == "done":
        return store.read(job["project"])
    folder = store.root/"runs"/job["id"]
    spec = json.loads((folder/"input.json").read_text("utf-8-sig"))
    try:
        data = (folder/"asset.png").read_bytes()
    except FileNotFoundError as exc:
        raise Problem("九宫格草案文件已丢失，请重新生成。", 409) from exc
    if hashlib.sha256(data).hexdigest() != source_digest:
        raise Problem("九宫格图片已更新，请重新预览。", 409)
    return replace(store, job["project"], job["shot"], spec["scene"], spec["grid"], None, "sheet", [io.BytesIO(data)],
                   approval=(job["id"], source_digest))
