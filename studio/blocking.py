"""Freeze saved foot positions into numbered scene references for a generation task."""
from PIL import Image, ImageDraw

from . import segments, staging
from .assets import read_reference
from .store import Problem, shot_assets
from .vision import shot_references


GUIDANCE = """观察每张人物站位图。数字的圆点是人物脚下起点，带 E 的标记是走位终点。根据对应场景原图、人物资产和本镜时间码安排画面。
当前标记优先于旧文字、历史视频与衔接帧里的站位。把冲突的位置描述直接改写为标记的调度，保留剧情、动作、台词、运镜和外观。
在原机位保持脚下落点及相对位置。图中百分比以完整原图为准，换画幅或换机位时按同一处地标定位，特写允许人物脚部出画。编号和引线仅供调度。"""

WAN_TASK = GUIDANCE + """
读取 blockingTimeline 和 sceneDirection，只为 guides 非空的每个镜头按原顺序写完整的中文拍摄提示词，用人物和场景名称写动作。
从该镜站位开始，按剧情运动，有终点时抵达指定终点。原稿中的图号以本次资产绑定为准，输出正文直接使用资产名称，工作台会填写图号。
结合 shotNotes 和提供的相邻画面。有外部衔接要求时用 continuity 补充首尾动作。保留台词和镜头时长。
在当前目录写 blocking-prompt.json，格式为 {"contextId":"本次 contextId","shots":[{"id":"镜头ID","prompt":"完整拍摄提示词"}],"continuity":"可选的首尾衔接"}。
写完直接执行下方视频命令。如果脚本提示稿件与镜号或人物不符，在本会话中修正稿件并再次执行。
"""


def configure(project, shots, files, meta, kind):
    states = project.get("stageState", {})
    if not any(states.get(s["id"], {}).get("marks") for s in shots):
        return False
    numbers = {}
    for i, file in enumerate(files, 1):
        numbers.setdefault(file, i)
    labels = [[] for _ in files]
    people, layouts, timeline = {}, {}, []
    start = 0
    for shot in shots:
        refs = shot_references(project, shot)
        bindings = []
        for file, label in refs:
            n = numbers[file]
            if label not in labels[n-1]:
                labels[n-1].append(label)
            if n not in bindings:
                bindings.append(n)
        by_scene = {}
        for mark in states.get(shot["id"], {}).get("marks", []):
            aid = mark["character"]
            person = project["shotAssets"][aid]
            pin = people.setdefault(aid, len(people)+1)
            point = dict(pin=pin, name=person["name"], image=numbers[person["file"]], x=mark["x"], y=mark["y"])
            if mark.get("end"):
                point["end"] = mark["end"]
            by_scene.setdefault(mark["scene"], []).append(point)
        guides = []
        for scene_id, points in by_scene.items():
            scene = project["shotAssets"].get(scene_id)
            source = numbers[scene["file"] if scene else shot["reference"]]
            points.sort(key=lambda m: m["pin"])
            key = staging.digest([scene_id, points])
            if key not in layouts:
                layouts[key] = dict(image=len(files)+len(layouts)+1, source=source, scene=scene_id,
                                    name=scene["name"] if scene else shot["title"]+" · 站位原图", points=points, shots=[])
            layout = layouts[key]
            layout["shots"].append(shot["id"])
            guides.append(layout["image"])
        assets = shot_assets(project, shot)
        mapping = {str(i): f"图{numbers[file]}" for i, (file, _) in enumerate(refs, 1)}
        row = {k: shot[k] for k in ("id", "title", "duration", "line")}
        for key in ("visual","camera","prompt"):
            row[key] = segments.bind_image_numbers(shot[key], mapping, assets)
        row.update(start=start, images=bindings, guides=guides, characters=[a["name"] for a in assets if a["category"]=="character"])
        timeline.append(row)
        start += row["duration"]
    guides = list(layouts.values())
    base_labels = meta.get("referenceLabels", ["、".join(names) for names in labels])
    meta.update(blockingGuides=guides, has_reference=True, packReferences=True, kind=kind,
                referenceLabels=[*base_labels, *(g["name"]+" · 人物站位图" for g in guides)],
                sceneDirection=staging.directions(project, shots, guides))
    if kind in ("video", "segment", "rough"):
        meta["blockingTimeline"] = timeline
        if "contextId" not in meta:
            meta["contextId"] = staging.digest([timeline, guides, meta["sceneDirection"]])
    return True


def write_guides(folder, meta):
    colors = ("#ef6d29", "#147bba", "#9158b2", "#2c8a58", "#bd3762", "#916c17")
    for guide in meta.get("blockingGuides", []):
        try:
            with read_reference(folder / meta["refs"][guide["source"]-1]) as source:
                scale = 1536 / max(source.size)
                size = tuple(max(1, round(length * scale)) for length in source.size)
                img = source.resize(size, Image.Resampling.LANCZOS)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise Problem(f"无法读取「{guide['name']}」的站位原图，请检查本地场景图。", 422) from exc
        draw = ImageDraw.Draw(img)
        width, height = img.size
        unit = max(3, round(min(width, height)/120))
        def pixel(point):
            return round(point["x"]*(width-1)), round(point["y"]*(height-1))
        for point in guide["points"]:
            if point.get("end"):
                draw.line([pixel(point), pixel(point["end"])], fill="white", width=max(2,unit//2))
        for point in guide["points"]:
            color = colors[(point["pin"]-1) % len(colors)]
            for dest, suffix in ((point, ""), (point.get("end"), "E")):
                if not dest:
                    continue
                x, y = pixel(dest)
                label = str(point["pin"]) + suffix
                left, top, right, bottom = draw.textbbox((0,0),label)
                glyph = Image.new("L", (right-left, bottom-top))
                ImageDraw.Draw(glyph).text((-left,-top),label,fill=255)
                glyph = glyph.resize((max(1,round(glyph.width*3*unit/glyph.height)),3*unit), Image.Resampling.NEAREST)
                half = (glyph.width+1)//2 + unit
                cx = max(half, min(width-1-half, x))
                cy = y-4*unit if y>=6*unit else y+4*unit
                cy = max(2*unit, min(height-1-2*unit, cy))
                draw.line([(cx,cy),(x,y)], fill="white", width=max(2,unit//2))
                draw.rounded_rectangle((cx-half,cy-2*unit,cx+half,cy+2*unit), radius=unit,
                                       fill="#202327", outline="white", width=max(1,unit//4))
                img.paste("white", (cx-glyph.width//2,cy-glyph.height//2), glyph)
                draw.ellipse((x-unit,y-unit,x+unit,y+unit), fill=color if not suffix else "white",
                             outline="white" if not suffix else color, width=max(2,unit//3))
        name = f"ref-{guide['image']}.jpg"
        img.save(folder/name, "JPEG", quality=94)
        meta["refs"].append(name)
