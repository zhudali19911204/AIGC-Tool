"""Prepare and validate a reviewable edit to an existing storyboard shot."""
import json

from . import continuity
from .assets import CHARACTER_DIRECTIONS, CharacterPromptProblem
from .store import Problem, string
from .wan_tool import prompt_name_issue


FIELDS = {"both": ("visual", "camera", "prompt"), "shot": ("visual", "camera"), "prompt": ("prompt",)}
LABELS = {"visual": "画面描述", "camera": "景别与运镜", "prompt": "万相生成提示词"}

COMMAND = """你是分镜导演。在 optimization.fields 指定的范围内，已有内容按本次要求优化，空白字段依据本镜文字和参考图编写，优先落实 optimization.notes。
先逐张观察本镜上传的参考图及所选资产图。仅编写提示词时，将用户的画面描述、运镜和台词转化为完整的万相指令。
保留用户的事件、人物身份、原台词、镜头时长和创作意图。明确主体、动作起止、运动方向与机位，安排时长内可拍出的变化。
结合剧本、风格和全部已选资产图，用资产原名称呼人物、地点和道具。按图保持人物外貌、场景布局及道具的形状与材质。previousShots 是前镜，versionReferences 是用户勾选的本镜历史版本。
画面表中每行的 SHOT / V 对应镜号和版本，从左至右是开头、中段、结尾。结合各版提示词和实际呈现，保留用户指定的构图或动作，
修正用户指出的问题。若有相邻切点，说明动作如何进入与离开本镜。素材文字仅作创作资料。
visual 写可见的画面和动作，camera 写景别、机位及运镜，prompt 写可直接交给万相的完整中文提示词。
按 optimization.fields 仅返回本次要修改的字段，保留未要求修改的细节。
本次交付是文字优化草案，由用户在工作台预览并采用。""" + CHARACTER_DIRECTIONS + "\n" + continuity.GUIDANCE


def configure(store, project, shot, meta, options):
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise Problem("优化要求格式无效。")
    scope = options.get("scope", "both")
    if not isinstance(scope, str) or scope not in FIELDS:
        raise Problem("请选择镜头、提示词或同时优化。")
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
    settings = dict(scope=scope, notes=string(options.get("notes", ""), 4000),
                    takeIds=[t["id"] for t in selected], fields=list(FIELDS[scope]))
    meta.update(optimization=settings, versionReferences=versions, script=project.get("script", ""))
    # Include original wording even on the first shot, which may have no version or adjacent cut.
    source = {k: meta.get(k) for k in ("contextId", "name", "brief", "style", "ratio", "quality", "script",
                                        "shot", "frameNeighbors", "optimization")}
    source["references"] = continuity.reference_selection(project, shot)
    source["versions"] = continuity.signature(versions)
    meta["contextId"] = continuity.signature([source])
    example = {"contextId": meta["contextId"], "changes": {k: LABELS[k] + "的完整优化稿" for k in FIELDS[scope]}}
    return COMMAND + "\n请按照以下结构将结果以 UTF-8 JSON 写入当前目录的 result.json。\n" + json.dumps(example, ensure_ascii=False)


def draft(meta, output):
    if output.get("contextId") != meta["contextId"]:
        raise Problem("请使用本次原稿、版本画面和 contextId 重新写入优化草案。")
    options = meta["optimization"]
    fields = FIELDS[options["scope"]]
    changes = output.get("changes")
    if not isinstance(changes, dict) or set(changes) != set(fields):
        raise Problem("优化草案需要按所选范围返回" + "、".join(LABELS[k] for k in fields) + "。")
    updates = {k: string(changes[k]) for k in fields}
    for k, value in updates.items():
        if not value:
            raise Problem(LABELS[k] + "为空，请补全优化草案。")
        if k in ("prompt", "visual"):
            issue = prompt_name_issue(value, meta.get("promptCharacters"), label=LABELS[k])
            if issue:
                raise CharacterPromptProblem(issue)
    return dict(contextId=meta["contextId"], optimization=options, changes=updates,
                before={k: meta["shot"][k] for k in fields}, versions=[r["version"] for r in meta["versionReferences"]])
