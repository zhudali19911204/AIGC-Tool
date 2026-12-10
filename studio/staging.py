"""Scene views, blocking marks and the storyboard's pre-generation camera check."""
import hashlib
import json
import math

from .store import Problem, pick, shot_assets, shot_by_id, string


BASE = "base"
FACINGS = ("面向镜头", "背向镜头", "向左", "向右", "向左前方", "向右前方", "向左后方", "向右后方")
CHECK = """你是现场导演。根据完整剧本、片段时间顺序、当前镜头文字、微调要求和人物站位，逐镜看实际提供的场景机位图。
判断镜头从开场到收尾（包括跟随、绕行、反打和穿门中途）会露出哪些区域。只把图中确实可见的空间算作覆盖。
同方向裁切、推近或已有其他机位可覆盖时复用。对遮挡背后、画外空间或无法确定的部分，列出具体待补角度及原因。
catalog 按素材编号对应附图。为 checkShots 中每一对镜头 id 与场景 scenes 返回一条记录，views 填实际使用的本场景视图 ID，
base 表示原始场景图。缺图时为每个不同角度填写简短、可复用的名称，并给出在已有图内拍摄的备选运镜、画面与完整提示词。
当已有站位标记而机位改变时，依据标记里的空间参照、实际图片和两视图可见的共同地标，给出新视图内的脚下位置建议。
只有能确定对应关系才填写 projections，坐标 x,y 从左上起归一化至 0 到 1，不要照抄原图坐标。
只用写文件工具在当前目录写 result.json，不执行视频或生图命令。格式如下：
{"contextId":"原值","rows":[{"shot":"镜头ID","scene":"场景ID","views":["base"],"reason":"覆盖判断依据",
"missing":["库外回望"],"alternative":{"camera":"备选机位","visual":"画面","prompt":"完整提示词"},
"projections":[{"view":"已确认视图ID","character":"人物资产ID","x":0.4,"y":0.8,"facing":"向右","anchor":"黄线内侧"}]}]}。
已覆盖时 missing 为空数组。请勿宣称已经生成视频。"""


class CoverageGap(Problem):
    def __init__(self, shot):
        super().__init__(f"「{shot['title']}」还有待补的机位图。可去「高级」补图，也可取消勾选「生成前检查机位」后直接生成。", 422)
        self.shot = shot["id"]


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def with_views(con, assets):
    scenes = {a["id"]: a for a in assets if a["category"] == "scene"}
    for a in scenes.values():
        a["views"] = []
    if scenes:
        rows = con.execute("SELECT id,scene,name,file FROM scene_views WHERE scene IN (SELECT value FROM json_each(?)) ORDER BY rowid",
                           (json.dumps(list(scenes)),))
        for row in rows:
            scenes[row["scene"]]["views"].append(dict(row))
    return assets


def catalogue(scene):
    return [{"id": BASE, "name": "原始机位", "file": scene["file"]}, *scene.get("views", [])]


def view_for(scene, key):
    result = next((v for v in catalogue(scene) if v["id"] == key), None)
    if result is None:
        raise Problem("机位图已变更，请重新选择。", 409)
    return result


def text(value, maximum):
    result = string(value, maximum)
    if not result:
        raise Problem("请填写机位名称或检查依据。")
    return result


def coordinate(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise Problem("人物落点应当位于场景图内。")
    return round(value, 4)


def mark(value, characters):
    if not isinstance(value, dict) or not isinstance(value.get("character"), str) or value["character"] not in characters:
        raise Problem("站位人物必须来自选定的人物资产。")
    result = dict(character=value["character"], x=coordinate(value.get("x")), y=coordinate(value.get("y")),
                  facing=pick(value.get("facing"), FACINGS), anchor=string(value.get("anchor", ""), 200))
    if value.get("end") is not None:
        end = value["end"]
        if not isinstance(end, dict):
            raise Problem("请选择有效的走位终点。")
        result["end"] = dict(x=coordinate(end.get("x")), y=coordinate(end.get("y")))
    return result


def populate(project):
    """Derive effective scenes and marks once per segment. Keep these out of stored JSON."""
    assets = project["shotAssets"]
    lookup = {s["id"]: s for s in project["shots"]}
    state = project["stageState"] = {}
    script = digest([project.get(k) for k in ("brief", "script", "ratio", "style")])
    for group in project["segments"]:
        shots = [lookup[sid] for sid in group["shotIds"]]
        explicit = [[a["id"] for a in shot_assets(project, s) if a["category"] == "scene"] for s in shots]
        if not any(explicit):
            continue
        current = []
        defaults = {}
        for s in shots:
            defaults.update(s.get("segmentBlocking", {}))
        context = []
        for s, ids in zip(shots, explicit):
            current = ids or current
            chars = {a["id"] for a in shot_assets(project, s) if a["category"] == "character"}
            marks = []
            for scene in current:
                for v in catalogue(assets[scene]):
                    key = scene + "/" + v["id"]
                    saved = s.get("shotBlocking", {}).get(key, defaults.get(key, []))
                    marks.extend(dict(m, scene=scene, view=v["id"]) for m in saved if m["character"] in chars)
            if current:
                state[s["id"]] = dict(scenes=current, marks=marks, status="unchecked", rows=[])
            context.append([[s.get(k) for k in ("id","title","visual","camera","prompt","duration","line","reference")],
                            [[a["id"],a["name"],a["category"],a["file"],a["prompt"]] for a in shot_assets(project,s)], current, marks])
        angles = {a: catalogue(assets[a]) for ids in explicit for a in ids}
        token = digest([script, context, angles])
        for s in shots:
            info = state.get(s["id"])
            if not info:
                continue
            info["contextId"] = token
            saved = s.get("sceneCheck", {})
            if saved.get("contextId") == token:
                info.update(rows=saved["rows"], notes=saved.get("notes", ""))
                info["status"] = "missing" if any(r["missing"] for r in info["rows"]) else "covered"
    return state


def set_blocking(project, sid, data):
    shot = shot_by_id(project, sid)
    scene = data.get("scene")
    if scene not in project["stageState"].get(sid, {}).get("scenes", []):
        raise Problem("请先为分镜选择场景资产。", 409)
    view = view_for(project["shotAssets"][scene], data.get("view"))
    key = scene + "/" + view["id"]
    scope = pick(data.get("scope"), ("shot", "segment", "inherit"))
    if scope == "inherit":
        shot.get("shotBlocking", {}).pop(key, None)
        return
    group = next(g for g in project["segments"] if sid in g["shotIds"])
    targets = [s for s in project["shots"] if s["id"] in group["shotIds"]] if scope == "segment" else [shot]
    chars = {a["id"] for s in targets for a in shot_assets(project, s) if a["category"] == "character"}
    if not isinstance(data.get("marks"), list):
        raise Problem("请核对人物站位。")
    marks = [mark(m, chars) for m in data["marks"]]
    if len({m["character"] for m in marks}) != len(marks):
        raise Problem("每个人物在同一机位只设置一个起点。")
    for s in targets:
        s.setdefault("segmentBlocking" if scope == "segment" else "shotBlocking", {})[key] = marks


def targets(project, kind, sid):
    if kind == "video":
        return [shot_by_id(project, sid)]
    if kind == "rough":
        return project["shots"]
    from .segments import members
    return members(project, sid)[1]


def first_unchecked(project, shots, notes="", target=None):
    unchecked = None
    for shot in shots:
        info = project["stageState"].get(shot["id"])
        if not info:
            continue
        expected = notes if shot["id"] == target else ""
        if info["status"] == "unchecked" or info.get("notes", "") != expected:
            unchecked = unchecked or shot["id"]
        elif info["status"] == "missing":
            raise CoverageGap(shot)
    return unchecked


def snapshot(project, shots):
    return digest([project["stageState"].get(s["id"]) for s in shots])


def prior_intent(project, sid):
    shot = shot_by_id(project, sid)
    intent = shot.get("sceneCheck", {}).get("intent", {})
    if intent.get("kind") == "rough":
        return intent
    if intent.get("kind") in ("video", "segment") and any(
        sid in group["shotIds"] and intent.get("shot") in group["shotIds"] for group in project["segments"]
    ):
        return intent
    return {}


def plan(project, sid, options):
    shots = targets(project, "segment", sid)
    selected = project["stageState"].get(sid)
    if not selected:
        raise Problem("请先选择场景资产图，再检查机位。")
    ids = list(dict.fromkeys(a for s in shots for a in project["stageState"].get(s["id"], {}).get("scenes", [])))
    catalog, refs, labels = [], [], []
    for aid in ids:
        scene = project["shotAssets"][aid]
        for v in catalogue(scene):
            refs.append(v["file"])
            labels.append(f"{scene['name']} · {v['name']}")
            catalog.append(dict(scene=aid, name=scene["name"], description=scene["prompt"], view=v["id"],
                                angle=v["name"], image=len(refs)))
    rows = []
    for s in shots:
        info = project["stageState"].get(s["id"], {"scenes":[], "marks":[]})
        marks = [dict(m, name=project["shotAssets"][m["character"]]["name"]) for m in info["marks"]]
        assets = [dict(name=a["name"],category=a["category"]) for a in shot_assets(project,s)]
        rows.append(dict(**{k:s[k] for k in ("id","title","visual","camera","prompt","line","duration")}, assets=assets,
                         scenes=info["scenes"], marks=marks, notes=options.get("notes", "") if s["id"] == options.get("shot", sid) else ""))
    token = digest([selected["contextId"],catalog,rows,[s.get("sceneCheck") for s in shots]])
    return dict(kind="scene_check", contextId=token, baseContext=selected["contextId"], catalog=catalog, checkShots=rows,
                script=project.get("script",""), referenceLabels=labels, has_reference=True, packReferences=True,
                intent=options), refs, CHECK


def view_spec(project, sid, data):
    if not isinstance(data, dict):
        raise Problem("请选择场景和需要补充的角度。")
    scene_id = data.get("scene")
    info = project["stageState"].get(sid, {})
    if scene_id not in info.get("scenes", []):
        raise Problem("本镜的场景已改变，请重新选择机位。", 409)
    scene = project["shotAssets"][scene_id]
    name = text(data.get("name"), 100)
    view = view_for(scene, data.get("source", BASE))
    return scene, view, name


def image_plan(project, sid, data):
    scene, source, name = view_spec(project, sid, data)
    shot = shot_by_id(project, sid)
    notes = string(data.get("notes", ""), 2000)
    reason = next((r["reason"] for r in project["stageState"][sid]["rows"] if r["scene"] == scene["id"]), "")
    prompt = (f"根据所附同一场景「{scene['name']}」的实际参考图绘制新的空场机位「{name}」。"
              f"保留建筑结构、出入口、固定物件的空间关系、材质与光照。新角度中可见的共有地标应能与原图对照。"
              f"场景描述：{scene['prompt'][:2000]}。镜头要拍：{shot['camera'][:900]}。{shot['visual'][:1400]}。"
              f"机位检查：{reason[:900]}。用户对画外空间的设计：{notes}。单幅干净的场景图，画面无人物、站位标记或标注。")
    refs = [scene["file"]]
    prompt += "图1为该场景的原始机位。"
    if source["id"] != BASE:
        refs.append(source["file"])
        prompt += f"图2为同一场景已确认的「{source['name']}」机位，依照两张图的共同地标安排新机位。"
    size = {"9:16":"1024*1536", "1:1":"1024*1024"}.get(project["ratio"], "1536*1024")
    return dict(kind="scene_view", scene=scene["id"], name=name, category="scene", prompt=prompt, size=size,
                style=project["style"], sceneName=scene["name"], source=source["id"], notes=notes), refs


def register_view(con, project, sid, data, view_id, file):
    scene, _, name = view_spec(project, sid, data)
    con.execute("INSERT INTO scene_views(id,scene,name,file) VALUES(?,?,?,?)", (view_id,scene["id"],name,file))


def apply_check(store, job, spec, out):
    rows = results(spec, out)
    with store.db(write=True) as con:
        current = con.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not current or current[0] in ("done", "closed"):
            return
        project = store.get(con, job["project"])
        sid = job["shot"]
        if sid not in project["stageState"] or plan(project, sid, spec["intent"])[0]["contextId"] != spec["contextId"]:
            con.execute("UPDATE jobs SET status='closed',message='检查期间分镜或机位图已更新，请按当前资料重新检查。' WHERE id=?", (job["id"],))
            return
        missing = []
        for s in spec["checkShots"]:
            if not s["scenes"]:
                continue
            shot = shot_by_id(project, s["id"])
            shot["sceneCheck"] = dict(contextId=spec["baseContext"], rows=rows[s["id"]], notes=s["notes"], intent=spec["intent"])
            if any(row["missing"] for row in rows[s["id"]]):
                missing.append(s["id"])
        store.put(con, project)
        outcome = dict(shot=sid, missing=missing, intent=spec["intent"])
        message = f"有 {len(missing)} 个分镜需要补充机位或调整运镜" if missing else "片段机位已覆盖，可以生成视频"
        con.execute("UPDATE jobs SET status='done',message=?,result=? WHERE id=?", (message,json.dumps(outcome,ensure_ascii=False),job["id"]))


def results(spec, out):
    if out.get("contextId") != spec["contextId"] or not isinstance(out.get("rows"), list):
        raise Problem("请按本轮机位资料返回完整的检查结果。")
    shots = {s["id"]:s for s in spec["checkShots"]}
    expected = {(s["id"],a) for s in shots.values() for a in s["scenes"]}
    rows = {sid:[] for sid in shots}
    for item in out["rows"]:
        if not isinstance(item, dict):
            raise Problem("机位检查结果格式有误。")
        sid, scene = item.get("shot"), item.get("scene")
        if not isinstance(sid,str) or not isinstance(scene,str) or (sid,scene) not in expected:
            raise Problem("机位检查中的镜头和场景不匹配。")
        expected.remove((sid,scene))
        known = {v["view"] for v in spec["catalog"] if v["scene"] == scene}
        views, gaps = item.get("views"), item.get("missing")
        if (not isinstance(views,list) or any(not isinstance(v,str) or v not in known for v in views)
                or not isinstance(gaps,list) or not (views or gaps)):
            raise Problem("请明确每个镜头使用的已知机位或待补角度。")
        row = dict(scene=scene, views=list(dict.fromkeys(views)), missing=list(dict.fromkeys(text(v,120) for v in gaps)),
                   reason=text(item.get("reason"),2000), projections=[])
        alt = item.get("alternative")
        if gaps and isinstance(alt,dict) and all(alt.get(k) for k in ("camera","visual","prompt")):
            row["alternative"] = {k:text(alt[k],12000) for k in ("camera","visual","prompt")}
        chars = {m["character"] for m in shots[sid]["marks"] if m["scene"] == scene}
        projections = item.get("projections", [])
        if not isinstance(projections, list):
            raise Problem("机位站位建议格式有误。")
        for m in projections:
            if not isinstance(m,dict) or m.get("view") not in views:
                raise Problem("站位建议引用了无效机位。")
            row["projections"].append(dict(mark(m,chars),view=m["view"]))
        rows[sid].append(row)
    if expected:
        raise Problem("AI 尚未检查片段内全部镜头和场景，请在原对话补齐。")
    return rows


def references(project, shot):
    info = project.get("stageState", {}).get(shot["id"], {})
    refs = []
    for aid in info.get("scenes", []):
        scene = project["shotAssets"][aid]
        rows = [r for r in info["rows"] if r["scene"] == aid]
        marks = [m for m in info["marks"] if m["scene"] == aid]
        keys = [BASE] if (rows or marks) and aid not in shot.get("assetIds", []) else []
        keys += [v for row in rows for v in row["views"] if v != BASE]
        keys += [m["view"] for m in marks if m["view"] != BASE]
        for key in dict.fromkeys(keys):
            view = view_for(scene,key)
            label = f"场景「{scene['name']}」"
            if key != BASE:
                label += f"机位「{view['name']}」"
            refs.append((view["file"], label))
    return refs


def directions(project, shots):
    lines = []
    start = 0
    for shot in shots:
        info = project.get("stageState", {}).get(shot["id"], {})
        for aid in info.get("scenes", []):
            scene = project["shotAssets"][aid]
            views = [view_for(scene, v)["name"] for r in info["rows"] if r["scene"] == aid for v in r["views"]]
            marks = [m for m in info["marks"] if m["scene"] == aid]
            if not (views or marks):
                continue
            line = f"[{start}–{start+shot['duration']}秒] {shot['title']}，{scene['name']}。"
            if views:
                line += "机位参考：" + "、".join(views) + "。"
            for m in marks:
                name = project["shotAssets"][m["character"]]["name"]
                angle = view_for(scene,m["view"])["name"]
                line += f" 人物{name}在「{angle}」图的脚下落点（从左、从上）{m['x']:.0%}、{m['y']:.0%}，{m['facing']}。"
                if m["anchor"]:
                    line += "空间参照："+m["anchor"]+"。"
                if m.get("end"):
                    line += f"走向该图的 {m['end']['x']:.0%}、{m['end']['y']:.0%} 处。"
            lines.append(line)
        start += shot["duration"]
    return "\n".join(lines)
