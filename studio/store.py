import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
QUALITIES = ("480P", "720P", "1080P")


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def uid():
    return uuid.uuid4().hex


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
        shot["duration"] = seconds(fields["duration"])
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
             quality="720P", target=20, shots=[], script="", roughs=[], revision=0)
    return edit_project(p, fields)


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
        self.root, self.resources = Path(root).resolve(), Path(resources).resolve()
        for part in ("media", "runs", "exports"):
            (self.root / part).mkdir(parents=True, exist_ok=True)
        with self.db(write=True) as con:
            first_workspace = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'").fetchone() is None
            con.execute("""CREATE TABLE IF NOT EXISTS image_assets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, prompt TEXT NOT NULL,
                file TEXT UNIQUE NOT NULL, source TEXT NOT NULL, created TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0)""")
            con.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, body TEXT NOT NULL, updated TEXT NOT NULL)")
            con.execute("CREATE TABLE IF NOT EXISTS quick_requests (id TEXT PRIMARY KEY, digest TEXT NOT NULL, job TEXT NOT NULL UNIQUE)")
            con.execute("CREATE TABLE IF NOT EXISTS retained_exports (id TEXT PRIMARY KEY, project TEXT NOT NULL)")
            con.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, shot TEXT, kind TEXT NOT NULL,
                status TEXT NOT NULL, message TEXT NOT NULL, created TEXT NOT NULL, result TEXT, owner INTEGER, chat_owner INTEGER)""")
            columns = {row["name"] for row in con.execute("PRAGMA table_info(jobs)")}
            if "owner" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN owner INTEGER")
            if "chat_owner" not in columns:
                con.execute("ALTER TABLE jobs ADD COLUMN chat_owner INTEGER")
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

    def get(self, con, pid):
        row = con.execute("SELECT body FROM projects WHERE id=?", (pid,)).fetchone()
        if not row:
            raise Problem("找不到这个项目。", 404)
        return self.with_shot_assets(con, json.loads(row[0]))

    @staticmethod
    def with_shot_assets(con, project):
        ids = {aid for shot in project["shots"] for aid in shot.setdefault("assetIds", [])}
        project["shotAssets"] = {}
        if ids:
            # Read only referenced records, including archived images pinned to a shot.
            rows = con.execute("SELECT * FROM image_assets WHERE id IN (SELECT value FROM json_each(?))",
                               (json.dumps(sorted(ids)),))
            project["shotAssets"] = {r["id"]: dict(r) for r in rows}
        return project

    def put(self, con, project):
        project["revision"] += 1
        project["updated"] = now()
        body = {k: v for k, v in project.items() if k != "shotAssets"}
        con.execute("INSERT OR REPLACE INTO projects VALUES(?,?,?)",
                    (project["id"], json.dumps(body, ensure_ascii=False), project["updated"]))
        return self.with_shot_assets(con, project)

    def update(self, pid, fn, expected=None):
        with self.db(write=True) as con:
            p = self.get(con, pid)
            if expected is not None and p["revision"] != expected:
                raise Problem("项目已在另一窗口更新，请刷新后再保存。", 409)
            fn(p)
            return self.put(con, p)

    def read(self, pid):
        with self.db() as con:
            return self.get(con, pid)

    def list_projects(self):
        with self.db() as con:
            docs = [json.loads(row[0]) for row in con.execute("SELECT body FROM projects ORDER BY updated DESC, rowid DESC")]
        return [dict(id=p["id"], name=p["name"], count=len(p["shots"]), ratio=p["ratio"],
                     duration=sum(s["duration"] for s in p["shots"]), revision=p["revision"], updated=p["updated"]) for p in docs]

    def delete_projects(self, selected, session_phases):
        if not isinstance(selected, list) or not selected:
            raise Problem("请选择要删除的项目。")
        versions = {}
        for item in selected:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise Problem("项目选择无效。")
            revision = item.get("revision")
            if revision is not None and (type(revision) is not int or revision < 0):
                raise Problem("项目版本无效。")
            versions[item["id"]] = revision
        ids = (json.dumps(list(versions)),)
        with self.db(write=True) as con:
            names = {}
            for row in con.execute("SELECT id,body FROM projects WHERE id IN (SELECT value FROM json_each(?))", ids):
                p = json.loads(row["body"])
                if versions[p["id"]] not in (None, p["revision"]):
                    raise Problem(f"「{p['name']}」刚刚有更新，请重新核对后删除。", 409)
                names[p["id"]] = p["name"]
            jobs = con.execute("SELECT * FROM jobs WHERE project IN (SELECT value FROM json_each(?))", ids).fetchall()
            for job in jobs:
                phase = session_phases.get(job["id"])
                if phase:
                    busy = phase not in ("idle", "offline")
                else:
                    busy = process_alive(job["chat_owner"]) or (job["status"] == "running" and process_alive(job["owner"]))
                if busy:
                    raise Problem(f"「{names.get(job['project'], '所选项目')}」还有运行中的任务或会话。请等待任务结束，或先在创作对话中停止回复。", 409)
            con.execute("DELETE FROM jobs WHERE project IN (SELECT value FROM json_each(?))", ids)
            con.execute("DELETE FROM retained_exports WHERE project IN (SELECT value FROM json_each(?))", ids)
            con.execute("""UPDATE jobs SET result=json_set(result,'$.project',NULL)
                           WHERE kind='quick' AND status='done' AND json_valid(result)
                           AND json_extract(result,'$.project') IN (SELECT value FROM json_each(?))""", ids)
            con.execute("DELETE FROM projects WHERE id IN (SELECT value FROM json_each(?))", ids)
            return [j["id"] for j in jobs]

    def asset(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"(demo/[a-z]+\.jpg|media/[a-f0-9]{32}\.(jpg|png|mp4|wav|mp3|m4a))", key):
            raise Problem("素材地址无效。", 404)
        return (self.resources / "web" if key.startswith("demo/") else self.root) / key

    def jobs(self, pid):
        with self.db() as con:
            if not con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                raise Problem("找不到这个项目。", 404)
            return [dict(r) for r in con.execute("SELECT * FROM jobs WHERE project=? ORDER BY created DESC, rowid DESC", (pid,))]

    def job(self, jid):
        with self.db() as con:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row:
                raise Problem("任务不存在。", 404)
            return dict(row)

    def add_job(self, pid, sid, kind, message):
        jid = uid()
        with self.db(write=True) as con:
            self.get(con, pid)
            con.execute("INSERT INTO jobs(id,project,shot,kind,status,message,created,owner) VALUES(?,?,?,?,?,?,?,?)",
                        (jid, pid, sid, kind, "running", message, now(), os.getpid() if kind == "export" else None))
        return jid

    def delete_job(self, jid):
        with self.db(write=True) as con:
            con.execute("""INSERT OR IGNORE INTO retained_exports (id, project)
                           SELECT id, project FROM jobs
                           WHERE id=? AND kind IN ('export','quick') AND status='done'""", (jid,))
            con.execute("DELETE FROM jobs WHERE id=?", (jid,))

    def export_project(self, jid):
        with self.db() as con:
            row = con.execute("""SELECT project FROM jobs WHERE id=? AND kind IN ('export','quick') AND status='done'
                                 UNION ALL SELECT project FROM retained_exports WHERE id=?""", (jid, jid)).fetchone()
            if not row:
                raise Problem("该导出文件尚未就绪。", 404)
            return self.get(con, row["project"])

    def set_job(self, jid, status, message, result=None, expected=None):
        with self.db(write=True) as con:
            updated = con.execute("UPDATE jobs SET status=?, message=?, result=? WHERE id=? AND (? IS NULL OR status=?)",
                                  (status, message, result, jid, expected, expected))
            return updated.rowcount > 0
