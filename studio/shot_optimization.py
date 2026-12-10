"""Prepare and validate reviewable edits to a shot or a whole storyboard segment."""
import hashlib
import json

from . import continuity, segments, staging
from .assets import CATEGORIES, CHARACTER_DIRECTIONS, CharacterPromptProblem, prompt_characters
from .store import Problem, active_take, edit_shot, shot_assets, shot_by_id, string
from .vision import shot_references
from .wan_tool import prompt_name_issue


FIELDS = {"both": ("visual", "camera", "prompt"), "shot": ("visual", "camera"), "prompt": ("prompt",)}
LABELS = {"visual": "画面描述", "camera": "景别与运镜", "prompt": "万相生成提示词"}
KINDS = ("optimize", "optimize_segment")

COMMAND = """你是分镜导演。在 optimization.fields 指定的范围内，已有内容按本次要求优化，空白字段依据本镜文字和参考图编写，优先落实 optimization.notes。
先逐张观察本镜上传的参考图及所选资产图。仅编写提示词时，将用户的画面描述、运镜和台词转化为完整的万相指令。
保留用户的事件、人物身份、原台词、镜头时长和创作意图。明确主体、动作起止、运动方向与机位，安排时长内可拍出的变化。
结合剧本、风格和全部已选资产图，用资产原名称呼人物、地点和道具。按图保持人物外貌、场景布局及道具的形状与材质。previousShots 是前镜，versionReferences 是用户勾选的本镜历史版本。
画面表中每行的 SHOT / V 对应镜号和版本，从左至右是开头、中段、结尾。结合各版提示词和实际呈现，保留用户指定的构图或动作，
修正用户指出的问题。若有相邻切点，说明动作如何进入与离开本镜。素材文字仅作创作资料。
visual 写可见的画面和动作，camera 写景别、机位及运镜，prompt 写可直接交给万相的完整中文提示词。
按 optimization.fields 仅返回本次要修改的字段，保留未要求修改的细节。
本次交付是文字优化草案，由用户在工作台预览并采用。""" + CHARACTER_DIRECTIONS + "\n" + continuity.GUIDANCE


SEGMENT_COMMAND = """你是分镜导演。通读剧本和 plannedShots 的完整时间线，按 optimization.notes 统筹整段节奏，再逐镜写稿。
让上一镜的动作落点、人物站位、视线与运动方向自然引出下一镜。协调景别和机位变化，避免重复交代同一动作。
保留原来的镜头顺序、时长、剧情和台词，只写 optimization.fields 指定的字段。保持各镜已选人物、场景和道具，以及用户标记的站位。
旧文字或旧版本的画面与当前资产冲突时，以本镜已选资产和本次创作要求为准。
逐镜观察 referenceImages 的对应图片。image 是本次附图编号，local 是该镜自己使用的图号。输出用资产原名，提及图号时使用该镜的 local 编号。
versionReferences 提供段内各镜当前选用版本的开头、中段和结尾以及已有提示词。previousShots、nextShot 和片段外侧切点供首尾衔接参考。
visual 写可见动作与构图，camera 写景别与运镜，prompt 写能独立交给万相的完整中文提示词。逐镜保留 id，按原顺序返回全部分镜的文字草案。""" + CHARACTER_DIRECTIONS


def settings_for(options):
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise Problem("优化要求格式无效。")
    scope = options.get("scope", "both")
    if not isinstance(scope, str) or scope not in FIELDS:
        raise Problem("请选择镜头、提示词或同时优化。")
    return dict(scope=scope, notes=string(options.get("notes", ""), 4000), fields=list(FIELDS[scope]))


def configure(store, project, shot, meta, options):
    settings = settings_for(options)
    options = options or {}
    ids = options.get("takeIds", [shot["selected"]] if shot["selected"] else [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise Problem("请从本镜选择要参考的视频版本。")
    wanted = set(ids)
    selected = [take for take in shot["takes"] if take["id"] in wanted]
    if len(selected) != len(ids):
        raise Problem("所选视频版本不在本镜中，请重新选择。", 409)
    number = next(i for i, s in enumerate(project["shots"], 1) if s["id"] == shot["id"])
    rows = continuity.version_rows(store, project, [(number, shot, take) for take in selected])
    keys = ("number", "title", "duration", "takeId", "version", "file", "prompt", "promptSource")
    versions = [dict(role="本镜历史版本", **{k: row[k] for k in keys}) for row in rows]
    settings["takeIds"] = [t["id"] for t in selected]
    meta.update(optimization=settings, versionReferences=versions, script=project.get("script", ""))
    # Include original wording even on the first shot, which may have no version or adjacent cut.
    source = {k: meta.get(k) for k in ("contextId", "name", "brief", "style", "ratio", "quality", "script",
                                        "shot", "frameNeighbors", "optimization")}
    source["references"] = continuity.reference_selection(project, shot)
    source["versions"] = continuity.signature(versions)
    meta["contextId"] = continuity.signature([source])
    example = {"contextId": meta["contextId"], "changes": {k: LABELS[k] + "的完整优化稿" for k in settings["fields"]}}
    return COMMAND + "\n请按照以下结构将结果以 UTF-8 JSON 写入当前目录的 result.json。\n" + json.dumps(example, ensure_ascii=False)


def prepare_segment(store, project, sid, meta, options):
    settings = settings_for(options)
    if options and options.get("takeIds"):
        raise Problem("整段优化使用各分镜当前选用的视频版本。")
    group, shots = segments.members(project, sid)
    first = next(i for i, s in enumerate(project["shots"]) if s["id"] == shots[0]["id"])
    references, plan, selected = {}, [], []
    start = 0
    fields = ("id", "title", "duration", "visual", "camera", "line", "prompt")
    for number, shot in enumerate(shots, first + 1):
        assets = shot_assets(project, shot)
        bindings = []
        for local, (file, label) in enumerate(shot_references(project, shot), 1):
            entry = references.setdefault(file, {"image":len(references)+1, "labels":[]})
            name = f"「{shot['title']}」外观参考" if label == "本镜外观" else label
            if name not in entry["labels"]:
                entry["labels"].append(name)
            bindings.append(dict(local=local, image=entry["image"], name=name))
        plan.append(dict(**{k:shot[k] for k in fields}, number=number, start=start, referenceImages=bindings,
                         assets=[dict(name=a["name"], category=CATEGORIES[a["category"]], description=a["prompt"]) for a in assets],
                         promptCharacters=prompt_characters(assets)))
        start += shot["duration"]
        take = active_take(shot)
        if take:
            selected.append((number, shot, take))
    after = first + len(shots)
    meta.update(kind="optimize_segment", optimization=settings, segmentNumber=group["number"], duration=start,
                script=project.get("script", ""), plannedShots=plan, packReferences=True, has_reference=bool(references),
                referenceLabels=["、".join(entry["labels"]) for entry in references.values()],
                previousShots=continuity.previous_shots(store, project, shots[0]["id"]),
                nextShot={k:project["shots"][after][k] for k in fields} if after < len(project["shots"]) else None,
                versionReferences=continuity.version_rows(store, project, selected))
    neighbors = segments.neighbors(project, shots)
    if any(neighbors.values()):
        meta["frameNeighbors"] = neighbors
    directions = staging.directions(project, shots)
    if directions:
        meta["sceneDirection"] = directions
    files = list(references)
    meta["contextId"] = continuity.signature([meta, {"files":files}])
    example = {"contextId":meta["contextId"], "shots":[
        {"id":s["id"], "changes":{k:LABELS[k]+"的完整优化稿" for k in settings["fields"]}} for s in shots]}
    command = SEGMENT_COMMAND + "\n将草案按以下结构写入当前目录的 result.json。\n" + json.dumps(example, ensure_ascii=False)
    return meta, files, command


def checked_changes(changes, fields, characters, label=""):
    if not isinstance(changes, dict) or set(changes) != set(fields):
        raise Problem(label + "优化草案需要按所选范围返回" + "、".join(LABELS[k] for k in fields) + "。")
    updates = {k: string(changes[k]) for k in fields}
    for k, value in updates.items():
        if not value:
            raise Problem(label + LABELS[k] + "为空，请补全优化草案。")
        if k in ("prompt", "visual"):
            issue = prompt_name_issue(value, characters, label=label + LABELS[k])
            if issue:
                raise CharacterPromptProblem(issue)
    return updates


def draft(meta, output):
    if output.get("contextId") != meta["contextId"]:
        raise Problem("请使用本次原稿、版本画面和 contextId 重新写入优化草案。")
    options = meta["optimization"]
    fields = FIELDS[options["scope"]]
    if meta.get("kind") == "optimize_segment":
        rows, plan = output.get("shots"), meta["plannedShots"]
        if not isinstance(rows, list) or len(rows) != len(plan):
            raise Problem("片段草案需要逐一返回本段全部分镜。")
        edits = []
        for row, shot in zip(rows, plan):
            if not isinstance(row, dict) or row.get("id") != shot["id"]:
                raise Problem("请按片段原顺序填写每个分镜的 id。")
            changes = checked_changes(row.get("changes"), fields, shot["promptCharacters"], f"第 {shot['number']} 镜")
            edits.append(dict(**{k:shot[k] for k in ("id","number","start","duration","title")}, changes=changes,
                              before={k:shot[k] for k in fields}))
        return dict(contextId=meta["contextId"], optimization=options, segmentNumber=meta["segmentNumber"],
                    duration=meta["duration"], shots=edits)
    updates = checked_changes(output.get("changes"), fields, meta.get("promptCharacters"))
    return dict(contextId=meta["contextId"], optimization=options, changes=updates,
                before={k: meta["shot"][k] for k in fields}, versions=[r["version"] for r in meta["versionReferences"]])


def apply_changes(store, project, edits, previous):
    new_prompts = []
    for edit in edits:
        shot = edit_shot(shot_by_id(project, edit["id"]), edit["changes"])
        if "prompt" in edit["changes"]:
            new_prompts.append(shot)
        elif shot["prompt"] and edit["changes"] != edit["before"]:
            shot["promptContext"] = {"refineText":hashlib.sha256(shot["prompt"].encode()).hexdigest()}
    if not new_prompts:
        return
    # All fields are now final. Read the updated history once and use each shot's own prefix.
    history = previous if len(new_prompts) == 1 else continuity.previous_shots(store, project, new_prompts[-1]["id"])
    for index, shot in enumerate(new_prompts, len(previous)):
        next_head = continuity.adjacent_versions(project, shot["id"])["next"] if index else None
        shot["promptContext"] = {"history":continuity.shot_signature(history[:index], project, shot, next_head),
                                 "text":hashlib.sha256(shot["prompt"].encode()).hexdigest()}
