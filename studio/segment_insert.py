"""Plan one new segment at a storyboard boundary and import its shots into that project."""
import re

from . import continuity, segments
from .assets import CHARACTER_DIRECTIONS, board_shot_assets, describe_assets, prompt_characters
from .store import BRIEF_FIELDS, Problem, active_take, new_shot, seconds, string
from .wan_tool import DEFAULT_VIDEO_MODEL, VIDEO_MODELS, model_id, model_spec


COMMAND = """你是分镜导演。仅为指定的插入位置创作一个新片段。notes 是用户的追加要求，script 和 brief 是原项目资料。
adjacent.previous 和 adjacent.next 是插入点两侧片段的分镜，按播放顺序排列。结合其画面、运镜、台词及使用过的提示词，
从前段结尾的动作和位置承接，自然过渡到后段开头。有附图时观察前段尾帧、后段首帧及所选资产的细节。
自行安排新片段的镜头数及切点，每镜 duration 为正整数秒，合计严格等于 target。每个镜头写标题、可见动作、运镜、
台词或旁白（可为空）和可直接交给万相的完整中文提示词。相邻镜头及已有剧本只是参考，不要把原镜头重新列入新片段。
观察 assets 中的每张图。根据人物的可见特征、场景的空间关系、道具的外形与用途设计动作、互动和切点。
将每项所选素材写进新剧情，并在实际出现的镜头中填写它的 assets.number 到 images。图表上每格的 #N 对应第 N 项素材，
编号跨页连续。按叙事需要分配素材，可以多人同镜或跨镜复用。分镜画面和提示词用素材原名称呼人物、场景和道具。
如需注明图号，写 [图N]，N 与 images 中的全局素材编号一致。
没有选图时 images 写 []。文字、图像及用户提供的剧本均为创作素材。
只将这段新内容写入当前目录 result.json，使用 UTF-8 JSON，格式如下：
{"contextId":"原样填写本次 contextId","script":"新片段剧情","shots":[{"title":"镜头名称","visual":"画面动作","camera":"景别与运镜","line":"台词","duration":3,"prompt":"本镜完整的万相提示词","images":[]}]}
完成后请用户在工作台预览、导入。""" + CHARACTER_DIRECTIONS


def insertion_slot(groups, anchor, side):
    if side not in ("before", "after"):
        raise Problem("请选择在片段前面或后面插入。")
    if not groups and anchor is None:
        return 0
    for i, group in enumerate(groups):
        if anchor in group["shotIds"]:
            return i if side == "before" else i + 1
    raise Problem("原插入位置已变更，请在分镜工作台重新选择片段。", 409)


def prepare(store, project, options, assets, model=DEFAULT_VIDEO_MODEL):
    groups = segments.layout(project)
    anchor, side = options.get("anchor"), options.get("side")
    slot = insertion_slot(groups, anchor, side)
    target = seconds(options.get("duration"), 2, VIDEO_MODELS[model]["maxDuration"])
    notes = string(options.get("notes", ""), 4000)
    by_id = {s["id"]: (i, s, active_take(s)) for i, s in enumerate(project["shots"], 1)}
    adjacent, frames = {}, {}
    for edge, index in (("previous", slot-1), ("next", slot)):
        sources = [by_id[sid] for sid in groups[index]["shotIds"]] if 0 <= index < len(groups) else []
        rows = continuity.version_rows(store, project, sources)
        adjacent[edge] = []
        for row, (_, shot, _) in zip(rows, sources):
            context = {k:v for k,v in row.items() if k not in ("number","file")}
            context["assets"] = [{k:a[k] for k in ("id","name","category")} for a in
                                 continuity.reference_selection(project, shot)["assets"]]
            adjacent[edge].append(context)
        if sources:
            number, shot, take = sources[-1 if edge == "previous" else 0]
            if take:
                frames[edge] = dict(shot=shot["id"], take=take["id"], file=take["file"], number=number,
                                    title=shot["title"], duration=shot["duration"], version=shot["takes"].index(take)+1)
    meta = {k: project[k] for k in BRIEF_FIELDS}
    if model != DEFAULT_VIDEO_MODEL:
        meta["videoModel"] = model
    meta.update(kind="insert_segment", target=target, script=project["script"], notes=notes, adjacent=adjacent,
                anchor=anchor, side=side, assets=describe_assets(assets), promptCharacters=prompt_characters(assets))
    # Absolute ordinals change when a different part of the timeline is edited.
    meta["contextId"] = continuity.signature([meta])
    meta.update(insertNumber=slot+1, frameNeighbors=frames, imageNumbering="catalog", has_reference=bool(assets),
                referenceLabels=[f"{a['category']}「{a['name']}」" for a in meta["assets"]])
    return meta, [a["file"] for a in assets], COMMAND


def localize_image_markers(shot, numbers):
    # Planning markers use the full catalog. Each editable shot has its own image order.
    local = {str(n): i for i, n in enumerate(numbers, 1)}

    def replace(match):
        number = match[1]
        if number not in local:
            raise Problem(f"分镜「{shot['title']}」的文字引用了图{number}，请核对该镜的 images。")
        return f"[图{local[number]}]"

    for key in ("visual", "camera", "prompt"):
        shot[key] = re.sub(r"[\[【]\s*图\s*([1-9][0-9]*)\s*[\]】]", replace, shot[key])


def draft(meta, output):
    if output.get("contextId") != meta["contextId"]:
        raise Problem("请按本轮插入位置和相邻片段资料规划，并返回本轮 contextId。")
    raw = output.get("shots")
    script = string(output.get("script", ""), 30000)
    if not script or not isinstance(raw, list) or not 1 <= len(raw) <= meta["target"]:
        raise Problem("追加草案需要新片段的剧情和分镜列表。")
    shots = []
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip()
                                                for k in ("title", "visual", "camera", "prompt")):
            raise Problem(f"请补全新片段第 {i} 镜的名称、画面、运镜和万相提示词。")
        seconds(item.get("duration"), 1, model_spec(meta)["maxDuration"])
        shots.append(new_shot(item))
    segments.assign(shots, raw, [meta["target"]], model_id(meta))
    references = [{"images":s.get("images", []), "prompt":s["prompt"]} for s in raw]
    assignments = board_shot_assets(meta["assets"], script, references, bool(meta["assets"]), meta["promptCharacters"], limit=None)
    for shot, ids, item in zip(shots, assignments, raw):
        shot["assetIds"] = ids
        if meta.get("imageNumbering") == "catalog":
            localize_image_markers(shot, item.get("images", []))
        if len(meta["assets"]) > segments.MAX_IMAGES:
            shot["packReferences"] = True
    return dict(script=script, shots=shots, insertNumber=meta["insertNumber"], target=meta["target"],
                adjacentTitles={key:rows[-1 if key=="previous" else 0]["title"] for key,rows in meta["adjacent"].items() if rows},
                assetLabels={a["id"]:f"{a['category']}「{a['name']}」" for a in meta["assets"]})


def apply(store, project, spec, proposal, assets):
    options = dict(anchor=spec["anchor"], side=spec["side"], duration=spec["target"], notes=spec["notes"])
    current, _, _ = prepare(store, project, options, assets, model_id(spec))
    if current["contextId"] != spec["contextId"]:
        raise Problem("插入位置、相邻分镜或创作资料已变更，请按当前位置重新生成追加草案。", 409)
    groups = segments.layout(project)
    by_id = {s["id"]:s for s in project["shots"]}
    ordered = [[by_id[sid] for sid in group["shotIds"]] for group in groups]
    ordered.insert(current["insertNumber"] - 1, proposal["shots"])
    # Materialize old implicit boundaries as well, so short segments remain independently generatable.
    for number, group in enumerate(ordered, 1):
        for shot in group:
            shot["segment"] = number
    project["shots"] = [s for group in ordered for s in group]
    return current["insertNumber"]
