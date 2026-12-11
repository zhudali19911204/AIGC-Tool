import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import history
from .wan_tool import VIDEO_MODELS


RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
QUALITIES = ("480P", "720P", "1080P")
BRIEF_FIELDS = ("name", "brief", "style", "target", "ratio", "quality")


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def uid():
    return uuid.uuid4().hex


def quick_shot_id(run_id, index):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"yingge/{run_id}/shot/{index}").hex


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def process_alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, 0, pid)
        if not handle:
            return False
        code = ctypes.c_uint32()
        try:
            return bool(kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def string(value, maximum=12000):
    if not isinstance(value, str) or len(value) > maximum:
        raise Problem(f"文字长度应在 {maximum} 个字符以内。")
    return value.strip()


def seconds(value, low=2, high=30):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Problem(f"时长应为 {low} 至 {high} 秒的整数。")
    return value


def pick(value, choices):
    if value not in choices:
        raise Problem("所选规格不可用。")
    return value


def edit_shot(shot, fields):
    for key in ("title", "visual", "camera", "line", "prompt"):
        if key in fields:
            shot[key] = string(fields[key], 120 if key == "title" else 12000)
    if "duration" in fields:
        shot["duration"] = seconds(fields["duration"], 1, max(p["maxDuration"] for p in VIDEO_MODELS.values()))
    if not shot.get("title"):
        raise Problem("请填写镜头名称。")
    return shot


def new_shot(fields):
    shot = dict(id=uid(), title="新镜头", duration=5, visual="", camera="",
                line="", prompt="", reference=None, assetIds=[], takes=[], selected=None)
    return edit_shot(shot, fields)


def edit_project(p, fields):
    for key, limit in (("name", 100), ("brief", 12000), ("style", 400)):
        if key in fields:
            p[key] = string(fields[key], limit)
    if not p.get("name"):
        raise Problem("请填写项目名称。")
    if "ratio" in fields:
        p["ratio"] = pick(fields["ratio"], RATIOS)
    if "quality" in fields:
        p["quality"] = pick(fields["quality"], QUALITIES)
    if "target" in fields:
        p["target"] = seconds(fields["target"], 2, 600)
    return p


def new_project(fields):
    p = dict(id=uid(), name="未命名项目", brief="", style="", ratio="16:9",
             quality="720P", target=20, briefAssetIds=[], shots=[], script="", roughs=[], revision=0)
    return edit_project(p, fields)


def selected_assets(con, ids, retained=(), *, max_count=10):
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise Problem("请选择有效的资产图，每张只需添加一次。")
    if max_count is not None and len(ids) > max_count:
        raise Problem(f"合计最多可选 {max_count} 张资产图。")
    rows = {r["id"]: dict(r) for r in con.execute(
        "SELECT * FROM image_assets WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}
    if any(i not in rows or (rows[i]["archived"] and i not in retained) for i in ids):
        raise Problem("选中的资产图已被移除或归档，请重新选择。", 409)
    return [rows[i] for i in ids]


def edit_brief(con, project, fields):
    if "briefAssetIds" in fields:
        rows = selected_assets(con, fields["briefAssetIds"], project.get("briefAssetIds", []), max_count=None)
        project["briefAssetIds"] = [r["id"] for r in rows]
        project["shotAssets"] = {**project.get("shotAssets", {}), **{r["id"]: r for r in rows}}
    return edit_project(project, fields)


def shot_by_id(project, sid):
    for shot in project["shots"]:
        if shot["id"] == sid:
            return shot
    raise Problem("该镜头已不存在，请刷新项目。", 404)


def active_take(shot):
    return next((v for v in shot["takes"] if v["id"] == shot["selected"]), None)


def shot_assets(project, shot):
    images = project.get("shotAssets", {})
    return [images[aid] for aid in shot.get("assetIds", []) if aid in images]


def preview_image(project, shot):
    if shot["reference"]:
        return shot["reference"]
    return next((asset["file"] for asset in shot_assets(project, shot)), None)


def sample():
    p = new_project(dict(name="雨巷咖啡馆", brief="一场雨，把路人带进街角的咖啡馆。用四个镜头拍一支安静、温暖的短片。",
                         style="写实电影感，雨天，暖琥珀色灯光与青灰色街景。"))
    p["script"] = "街巷被细雨淋湿。有人推开亮着暖灯的木门，咖啡落入杯中。窗边的一杯热咖啡，让这场雨慢了下来。"
    entries = [
        ("雨巷街角", 5, "雨水落在街角，木框橱窗透出暖光，湿漉漉的路面倒映着咖啡馆。", "远景 · 缓慢推近", "雨落下来的时候，", "alley"),
        ("推门入店", 4, "一只手推开木框玻璃门，雨滴沿玻璃滑下，暖光从门缝里透出来。", "近景 · 跟随", "街角留了一盏灯。", "door"),
        ("咖啡萃取", 6, "深褐色咖啡从黄铜出液口缓缓流下，在白瓷杯里漾起一圈细密的油脂。", "特写 · 固定机位", "等一杯咖啡，", "espresso"),
        ("靠窗片刻", 5, "一只白瓷杯停在木窗台上，热气升起，窗外的树影和雨滴慢慢虚化。", "中近景 · 拉焦", "也等一场雨慢下来。", "window"),
    ]
    for title, duration, visual, camera, line, asset in entries:
        shot = new_shot(dict(title=title, duration=duration, visual=visual, camera=camera, line=line,
                             prompt=f"{duration} 秒，一镜到底。{visual} {camera}。延续参考图里的空间与暖琥珀色光线，保留自然环境声。"))
        shot["reference"] = f"demo/{asset}.jpg"
        p["shots"].append(shot)
    return p


class Store:
    def __init__(self, root, resources):
        from .video_library import settle_removals
        from . import scene_grid
        self.root, self.resources = Path(root).resolve(), Path(resources).resolve()
        for part in ("media", "runs", "exports"):
            (self.root / part).mkdir(parents=True, exist_ok=True)
        with self.db(write=True) as con:
            first_workspace = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'").fetchone() is None
            con.execute("""CREATE TABLE IF NOT EXISTS image_assets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, prompt TEXT NOT NULL,
                file TEXT UNIQUE NOT NULL, source TEXT NOT NULL, created TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0)""")
            if "voice" not in {r["name"] for r in con.execute("PRAGMA table_info(image_assets)")}:
                con.execute("ALTER TABLE image_assets ADD COLUMN voice TEXT NOT NULL DEFAULT ''")
            con.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated TEXT NOT NULL)")
            con.execute("""CREATE TABLE IF NOT EXISTS scene_views
                        (id TEXT PRIMARY KEY, scene TEXT NOT NULL, name TEXT NOT NULL, file TEXT NOT NULL UNIQUE)""")
            con.execute("CREATE INDEX IF NOT EXISTS scene_views_parent ON scene_views(scene)")
            scene_grid.setup(con)
            self.remove_unused_scene_views(con)
            con.execute("CREATE TABLE IF NOT EXISTS quick_requests (id TEXT PRIMARY KEY, digest TEXT NOT NULL, job TEXT NOT NULL UNIQUE)")
            con.execute("""CREATE TABLE IF NOT EXISTS voice_profiles (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, model TEXT NOT NULL, digest TEXT NOT NULL,
                voice_id TEXT, status TEXT NOT NULL, submitted REAL NOT NULL, UNIQUE(model, digest))""")
            if "sample" not in {r["name"] for r in con.execute("PRAGMA table_info(voice_profiles)")}:
                con.execute("ALTER TABLE voice_profiles ADD COLUMN sample BLOB")
            con.execute("CREATE TABLE IF NOT EXISTS retained_exports (id TEXT PRIMARY KEY, project TEXT NOT NULL)")
            con.execute("CREATE TABLE IF NOT EXISTS video_marks (video TEXT PRIMARY KEY, deleted INTEGER NOT NULL DEFAULT 0)")
            settle_removals(con, self.root)
            # Keep ownership even when a task is deleted so only our uploaded copies are reclaimed.
            con.execute("""CREATE TABLE IF NOT EXISTS reference_uploads (
                file_id TEXT PRIMARY KEY, job TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL,
                head TEXT NOT NULL, created REAL NOT NULL, retired INTEGER NOT NULL DEFAULT 0)""")
            con.execute(history.ARCHIVE_SCHEMA)
            con.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, shot TEXT, kind TEXT NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL, created TEXT NOT NULL, result TEXT,
                owner INTEGER, chat_owner INTEGER, brief_assets TEXT)""")
            columns = {row["name"] for row in con.execute("PRAGMA table_info(jobs)")}
            if "owner" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN owner INTEGER")
            if "chat_owner" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN chat_owner INTEGER")
            if "brief_assets" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN brief_assets TEXT")
            if "voice_cast" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN voice_cast TEXT")
            if "segment_shots" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN segment_shots TEXT")
            if "video_inputs" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN video_inputs TEXT")
            history.link_older_boards(con, self.root)
            if first_workspace:
                self.put(con, sample())
            active = con.execute("SELECT id,owner FROM jobs WHERE kind='export' AND status='running'").fetchall()
            for row in active:
                if not process_alive(row["owner"]):
                    con.execute("UPDATE jobs SET status='error',message='上次导出已中断，可重新导出。' WHERE id=?", (row["id"],))

    @contextmanager
    def db(self, write=False):
        con = sqlite3.connect(self.root / "studio.sqlite3", timeout=20)
        con.row_factory = sqlite3.Row
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        finally:
            con.close()

    def get(self, con, pid, expected=None):
        row = con.execute("SELECT body FROM projects WHERE id=?", (pid,)).fetchone()
        if not row:
            raise Problem("找不到这个项目。", 404)
        project = json.loads(row[0])
        if expected is not None and project["revision"] != expected:
            raise Problem("项目已在另一窗口更新，请刷新后再保存。", 409)
        return self.with_shot_assets(con, project)

    @staticmethod
    def with_shot_assets(con, project):
        from .segments import layout, shared_versions
        from . import staging
        ids = {aid for shot in project["shots"] for aid in shot.setdefault("assetIds", [])}
        ids.update(project.setdefault("briefAssetIds", []))
        project["shotAssets"] = {}
        if ids:
            # Saved briefs and shots keep their images when a library asset is archived.
            rows = con.execute("SELECT * FROM image_assets WHERE id IN (SELECT value FROM json_each(?))",
                               (json.dumps(sorted(ids)),))
            project["shotAssets"] = {a["id"]: a for a in staging.with_views(con, [dict(r) for r in rows])}
        project["segments"] = layout(project)
        by_id = {shot["id"]: shot for shot in project["shots"]}
        project["segmentVersions"] = {
            str(group["number"]): shared_versions(by_id[sid] for sid in group["shotIds"])
            for group in project["segments"]
        }
        staging.populate(project)
        return project

    def put(self, con, project):
        project["revision"] += 1
        project["updated"] = now()
        body = {k: v for k, v in project.items() if k not in ("shotAssets", "segments", "segmentVersions", "stageState")}
        con.execute("INSERT OR REPLACE INTO projects VALUES(?,?,?)",
                    (project["id"], json.dumps(body, ensure_ascii=False), project["updated"]))
        return self.with_shot_assets(con, project)

    def update(self, pid, fn, expected=None):
        with self.db(write=True) as con:
            p = self.get(con, pid, expected)
            fn(p)
            return self.put(con, p)

    def delete_shots(self, pid, ids, expected=None):
        if not isinstance(ids, list) or not ids or any(not isinstance(sid, str) or not sid for sid in ids):
            raise Problem("请选择要删除的镜头。")
        selected = set(ids)
        if len(selected) != len(ids):
            raise Problem("同一个镜头只能选择一次。")
        with self.db(write=True) as con:
            project = self.get(con, pid, expected)
            shots = project["shots"]
            if selected.difference(s["id"] for s in shots):
                raise Problem("所选镜头已不存在，请刷新分镜序列。", 404)
            rows = con.execute("""SELECT DISTINCT shot FROM jobs WHERE project=?
                               AND status IN ('running','ready','paused')
                               AND shot IN (SELECT value FROM json_each(?))""", (pid, json.dumps(ids)))
            blocked = {row["shot"] for row in rows}
            extra = con.execute("""SELECT member.value FROM jobs, json_each(jobs.segment_shots) member
                                WHERE jobs.project=? AND jobs.status IN ('running','paused','ready')
                                AND member.value IN (SELECT value FROM json_each(?))""", (pid, json.dumps(ids)))
            blocked.update(row[0] for row in extra)
            if blocked:
                names = "、".join(f"{i:02d} {s['title']}" for i, s in enumerate(shots, 1) if s["id"] in blocked)
                raise Problem(f"镜头「{names}」还有未结束的任务，请先完成或关闭任务。", 409)
            project["shots"] = [s for s in shots if s["id"] not in selected]
            return self.put(con, project)

    def read(self, pid):
        with self.db() as con:
            return self.get(con, pid)

    def list_projects(self):
        with self.db() as con:
            docs = [json.loads(row[0]) for row in con.execute("SELECT body FROM projects ORDER BY updated DESC, rowid DESC")]
        return [dict(id=p["id"], name=p["name"], count=len(p["shots"]), ratio=p["ratio"],
                     duration=sum(s["duration"] for s in p["shots"]), revision=p["revision"], updated=p["updated"]) for p in docs]

    def delete_projects(self, selected, session_phases, delete_history=False):
        if not isinstance(selected, list) or not selected:
            raise Problem("请选择要删除的项目。")
        if not isinstance(delete_history, bool):
            raise Problem("请选择是否同时删除任务历史。")
        versions = {}
        for item in selected:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise Problem("项目选择无效。")
            revision = item.get("revision")
            if revision is not None and (type(revision) is not int or revision < 0):
                raise Problem("项目版本无效。")
            versions[item["id"]] = revision
        with self.db(write=True) as con:
            projects = {}
            for row in con.execute("SELECT id,body FROM projects WHERE id IN (SELECT value FROM json_each(?))",
                                   (json.dumps(list(versions)),)):
                p = json.loads(row["body"])
                if versions[p["id"]] not in (None, p["revision"]):
                    raise Problem(f"「{p['name']}」刚刚有更新，请重新核对后删除。", 409)
                projects[p["id"]] = p
            if not projects:
                return []
            ids = (json.dumps(list(projects)),)
            jobs = con.execute("SELECT * FROM jobs WHERE project IN (SELECT value FROM json_each(?))", ids).fetchall()
            for job in jobs:
                phase = session_phases.get(job["id"])
                if phase:
                    busy = phase not in ("idle", "offline")
                else:
                    busy = process_alive(job["chat_owner"]) or (job["status"] == "running" and process_alive(job["owner"]))
                if busy:
                    raise Problem(f"「{projects[job['project']]['name']}」还有运行中的任务或会话。请等待任务结束，或先在创作对话中停止回复。", 409)
            if delete_history:
                con.execute("DELETE FROM job_archive WHERE json_extract(entry,'$.project') IN (SELECT value FROM json_each(?))", ids)
            else:
                for job in jobs:
                    history.archive(con, history.entry_for(job, projects[job["project"]], self.root))
            con.execute("DELETE FROM jobs WHERE project IN (SELECT value FROM json_each(?))", ids)
            con.execute("DELETE FROM retained_exports WHERE project IN (SELECT value FROM json_each(?))", ids)
            con.execute("""UPDATE jobs SET result=json_set(result,'$.project',NULL)
                           WHERE kind IN ('quick','board') AND status='done' AND json_valid(result)
                           AND json_extract(result,'$.project') IN (SELECT value FROM json_each(?))""", ids)
            con.execute("DELETE FROM projects WHERE id IN (SELECT value FROM json_each(?))", ids)
            return [j["id"] for j in jobs]

    def asset(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"(demo/[a-z]+\.jpg|media/[a-f0-9]{32}\.(jpg|png|mp4|wav|mp3|m4a))", key):
            raise Problem("素材地址无效。", 404)
        return (self.resources / "web" if key.startswith("demo/") else self.root) / key

    def remove_unused_scene_views(self, con):
        from . import scene_grid
        scene_grid.cleanup(self, con)
        rows = con.execute("""SELECT id,file FROM scene_views v
                              WHERE NOT EXISTS (SELECT 1 FROM image_assets a WHERE a.id=v.scene)""").fetchall()
        for row in rows:
            try:
                self.asset(row["file"]).unlink(missing_ok=True)
            except OSError:
                continue  # WebView may still have the preview open. Retry on startup.
            con.execute("DELETE FROM scene_views WHERE id=?", (row["id"],))

    def jobs(self, pid):
        with self.db() as con:
            if not con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                raise Problem("找不到这个项目。", 404)
            return [dict(r) for r in con.execute("SELECT * FROM jobs WHERE project=? ORDER BY created DESC, rowid DESC", (pid,))]

    def history(self):
        from .video_library import mark_deleted
        with self.db() as con:
            entries = history.list_entries(con, self.root)
            mark_deleted(con, entries)
            return entries

    def archived_job(self, jid):
        with self.db() as con:
            row = con.execute("SELECT entry FROM job_archive WHERE id=?", (jid,)).fetchone()
            if row is None:
                raise Problem("这条历史记录已移除。", 404)
            return json.loads(row[0])

    def job(self, jid):
        with self.db() as con:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row:
                raise Problem("任务不存在。", 404)
            return dict(row)

    @staticmethod
    def check_audio_job(con, pid, sid, kind, jid=""):
        row = con.execute("""SELECT 1 FROM jobs WHERE project=? AND shot IS ? AND kind=? AND id!=?
                             AND status IN ('running','paused') LIMIT 1""", (pid, sid, kind, jid)).fetchone()
        if row:
            raise Problem("已有同一音轨的生成任务，请在「任务与导出」查看或继续原任务。", 409)

    def add_job(self, pid, sid, kind, message, expected=None, prepared=None, brief_assets=None, export_mix=None,
                narration_source=None, voice_cast=None, line_changes=None, segment_shots=None, video_inputs=None,
                grid_snapshot=None):
        jid = uid()
        with self.db(write=True) as con:
            project = self.get(con, pid, expected)
            if sid is not None:
                shot_by_id(project, sid)
            if kind in ("music", "speech"):
                self.check_audio_job(con, pid, sid, kind)
            if segment_shots:
                busy = con.execute("""SELECT jobs.id FROM jobs, json_each(jobs.segment_shots) member
                                   WHERE jobs.project=? AND jobs.status IN ('running','paused')
                                   AND member.value IN (SELECT value FROM json_each(?)) LIMIT 1""",
                                   (pid, json.dumps(segment_shots))).fetchone()
                if busy:
                    raise Problem("这个片段已有生成任务，请在「任务与导出」查看或继续原任务。", 409)
            if brief_assets:
                retained = project["shotAssets"] if kind == "insert_segment" else project["briefAssetIds"]
                selected_assets(con, brief_assets, retained, max_count=None)
            if voice_cast:
                # Deletion and job creation must agree on who still needs the samples.
                from .voice_profiles import voice_name
                for role in voice_cast:
                    voice_name(con, role["voice"])
            if line_changes:
                for shot_id, line in line_changes.items():
                    shot_by_id(project, shot_id)["line"] = line
                self.put(con, project)
            if grid_snapshot is not None:
                from . import staging
                if grid_snapshot != staging.grid_snapshot(project, staging.targets(project,kind,sid)):
                    raise Problem("场景九宫格已更新，请核对本次参考图。", 409)
            if export_mix is not None and (export_mix != project.get("audioMix") or
                                           narration_source is not None and narration_source != project.get("narrationSource")):
                project["audioMix"] = export_mix
                if narration_source is not None:
                    project["narrationSource"] = narration_source
                self.put(con, project)
            con.execute("INSERT INTO jobs(id,project,shot,kind,status,message,created,owner,brief_assets,voice_cast,segment_shots,video_inputs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (jid, pid, sid, kind, "running", message, now(), os.getpid() if kind in ("export", "music") else None,
                         json.dumps(brief_assets) if brief_assets else None, json.dumps(voice_cast) if voice_cast else None,
                         json.dumps(segment_shots) if segment_shots else None,
                         json.dumps(video_inputs) if video_inputs is not None else None))
            if prepared is not None:
                prepared.rename(self.root / "runs" / jid)
        return jid

    def delete_job(self, jid):
        with self.db(write=True) as con:
            con.execute("""INSERT OR IGNORE INTO retained_exports (id, project)
                           SELECT id, project FROM jobs
                           WHERE id=? AND kind IN ('export','quick') AND status='done'""", (jid,))
            con.execute("DELETE FROM jobs WHERE id=?", (jid,))
            con.execute("DELETE FROM job_archive WHERE id=?", (jid,))

    def export_project(self, jid):
        with self.db() as con:
            row = con.execute("""SELECT project FROM jobs WHERE id=? AND kind IN ('export','quick') AND status='done'
                                 UNION ALL SELECT project FROM retained_exports WHERE id=?""", (jid, jid)).fetchone()
            if not row:
                archive = con.execute("""SELECT json_extract(entry,'$.projectName') FROM job_archive WHERE id=?
                    AND json_extract(entry,'$.status')='done' AND json_extract(entry,'$.kind') IN ('export','quick')""", (jid,)).fetchone()
                if archive:
                    return {"name": archive[0]}
                raise Problem("该导出文件尚未就绪。", 404)
            return self.get(con, row["project"])

    def set_job(self, jid, status, message, result=None, expected=None):
        with self.db(write=True) as con:
            updated = con.execute("UPDATE jobs SET status=?, message=?, result=? WHERE id=? AND (? IS NULL OR status=?)",
                                  (status, message, result, jid, expected, expected))
            return updated.rowcount > 0
