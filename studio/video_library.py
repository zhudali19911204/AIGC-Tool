"""Workspace videos, their storyboard uses, and persistent favorites."""
import hashlib
import json
import re
import subprocess
import threading

from . import export, history
from .store import Problem, uid


VIDEO_ID = re.compile(r"(media|export)-([0-9a-f]{32})")
MEDIA_FILE = re.compile(r"media/([0-9a-f]{32})\.mp4")
VIDEO_JOBS = "('video','lipsync','segment','rough','quick','export')"
POSTERS = threading.BoundedSemaphore(2)


def video_path(root, key):
    match = VIDEO_ID.fullmatch(key)
    if not match:
        raise Problem("视频编号无效。", 404)
    kind, ident = match.groups()
    path = root / "media" / (ident + ".mp4") if kind == "media" else root / "exports" / ident / "film.mp4"
    if path.resolve() != path:
        raise Problem("视频文件不在工作台目录内。", 404)
    return path


def existing(root, key):
    path = video_path(root, key)
    if not path.is_file():
        raise Problem("视频已移除，请刷新视频库。", 404)
    return path


def media_key(file):
    match = MEDIA_FILE.fullmatch(file or "")
    return "media-" + match[1] if match else None


def disk_videos(root):
    entries = {}
    for kind, paths in (("media", (root/"media").glob("*.mp4")), ("export", (root/"exports").glob("*/film.mp4"))):
        for path in paths:
            ident = path.stem if kind == "media" else path.parent.name
            key = f"{kind}-{ident}"
            if not VIDEO_ID.fullmatch(key):
                continue
            try:
                stamp = existing(root, key).stat()
            except (OSError, Problem):
                continue
            entries[key] = dict(id=key, modified=int(stamp.st_mtime*1000), size=stamp.st_size,
                                uses=[], favorite=False)
    return entries


def catalog(store, con):
    entries = disk_videos(store.root)
    projects = {pid:json.loads(body) for pid,body in con.execute("SELECT id,body FROM projects")}
    names = {pid:p["name"] for pid,p in projects.items()}
    archived = [json.loads(r[0]) for r in con.execute(
        f"SELECT entry FROM job_archive WHERE json_extract(entry,'$.kind') IN {VIDEO_JOBS}")]
    for job in archived:
        names.setdefault(job["project"], job["projectName"])

    def link(key, pid, kind, title, *, selected=False, once=False):
        if key not in entries:
            return
        if pid not in names:
            pid = ""
        uses = entries[key]["uses"]
        if once and any(u["project"] == pid and u["kind"] == kind for u in uses):
            return
        uses.append(dict(project=pid, projectName=names.get(pid,"未关联项目"), kind=kind,
                         title=title, selected=selected))

    for pid, project in projects.items():
        for shot in project["shots"]:
            for i, take in enumerate(shot["takes"], 1):
                link(media_key(take["file"]), pid, "分镜版本", f"{shot['title']} · V{i}", selected=take["id"]==shot["selected"])
                if take.get("segmentFile"):
                    number = shot.get("segment")
                    title = f"片段 {number} · 原片" if number else f"{shot['title']} · 片段原片"
                    link(media_key(take["segmentFile"]), pid, "片段原片", title, once=True)
        for i, take in enumerate(project.get("roughs", []), 1):
            link(media_key(take["file"]), pid, "整片试拍", f"整片试拍 · V{i}")

    rows = con.execute(f"SELECT * FROM jobs WHERE kind IN {VIDEO_JOBS}")
    active = [history.entry_for(row,projects[row["project"]],store.root) for row in rows if row["project"] in projects]
    for job in [*active, *archived]:
        jid, pid, kind = job["id"], job["project"], job["kind"]
        film = kind in ("export","quick")
        key = "export-" + jid if film else media_key(job.get("file")) or "media-" + jid
        if job["status"] != "done":
            if job["status"] == "running" and key in entries and not entries[key]["uses"]:
                entries.pop(key)
            continue
        result = history.result_fields(job.get("result"))
        if film:
            owner = result.get("project") if kind=="quick" else None
            title = "快速出片" if kind=="quick" else "导出成片"
            if job.get("message") == "分镜预演已导出":
                title = "分镜预演"
            elif result.get("versions"):
                title = "AI 剪辑成片" if any("from" in v for v in result["versions"]) else "分镜合成"
            link(key, owner if owner in names else pid, "导出成片", title, once=True)
        elif kind == "segment":
            number = result.get("segment")
            link(key, pid, "片段原片", f"片段 {number} · 原片" if number else "片段原片", once=True)
        elif kind == "rough":
            link(key, pid, "整片试拍", "整片试拍", once=True)
        else:
            link(key, pid, "分镜版本", job.get("shotTitle") or "历史分镜视频", once=True)
    for jid, pid in con.execute("SELECT id,project FROM retained_exports"):
        key = "export-" + jid
        if key in entries and not entries[key]["uses"]:
            link(key, pid, "导出成片", "导出成片")
    for key, deleted in con.execute("SELECT video,deleted FROM video_marks"):
        if deleted:
            entries.pop(key, None)
        elif key in entries:
            entries[key]["favorite"] = True
    for key, entry in entries.items():
        if not entry["uses"]:
            kind = "导出成片" if key.startswith("export-") else "历史视频"
            link(key, "", kind, f"{kind} · {key.split('-')[1][:8]}")
    return sorted(entries.values(), key=lambda e:(e["modified"],e["id"]), reverse=True)


def favorite(store, key, value):
    if type(value) is not bool:
        raise Problem("请选择有效的收藏状态。")
    with store.db(write=True) as con:
        existing(store.root, key)
        if value:
            con.execute("INSERT OR IGNORE INTO video_marks(video,deleted) VALUES(?,0)", (key,))
        else:
            con.execute("DELETE FROM video_marks WHERE video=? AND deleted=0", (key,))


def poster(store, key):
    source = existing(store.root, key)
    stat = source.stat()
    target = store.root / "cache/video-posters" / f"{key}-{stat.st_mtime_ns}-{stat.st_size}.jpg"
    if target.resolve() != target:
        raise Problem("无法访问视频封面缓存。", 404)
    with POSTERS:
        if target.is_file():
            return target
        exe = export.ffmpeg()
        if not exe:
            raise Problem("本机暂时无法读取视频封面。", 404)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(uid()+".jpg")
        try:
            made = export.command([exe, "-nostdin", "-loglevel", "error", "-i", str(source), "-frames:v", "1",
                                   "-vf", "scale=352:220:force_original_aspect_ratio=decrease",
                                   "-threads", "1", "-q:v", "4", str(temp)], check=False, timeout=15)
            if made.returncode or not temp.is_file() or not source.is_file():
                raise Problem("无法读取此视频的封面。", 404)
            if not target.is_file():
                temp.replace(target)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if not target.is_file():
                raise Problem("暂时无法读取此视频的封面。", 404) from exc
        finally:
            temp.unlink(missing_ok=True)
    return target


def selection_ids(ids):
    if not isinstance(ids, list) or not ids:
        raise Problem("请先选择要删除的视频。")
    if any(not isinstance(key, str) or not VIDEO_ID.fullmatch(key) for key in ids):
        raise Problem("视频编号无效。", 404)
    return list(dict.fromkeys(ids))


def detach_videos(project, files):
    """Record impacts using the original version numbers and edit the project once."""
    changed = False
    owner = dict(project=project["id"], projectName=project["name"])
    for shot in project["shots"]:
        keep = []
        for number, take in enumerate(shot["takes"], 1):
            version = files.get(take["file"])
            original = files.get(take.get("segmentFile"))
            if version is not None or original is not None:
                changed = True
                ref = dict(**owner, shot=shot["id"], take=take["id"], title=shot["title"], version=number)
                if original is not None and original is not version:
                    original["affected"].append(dict(**ref, selected=False, role="original"))
                    take.pop("segmentFile")
                if version is not None:
                    selected = shot["selected"] == take["id"]
                    version["affected"].append(dict(**ref, selected=selected, role="version"))
                    if selected:
                        shot["selected"] = None
                    continue
            keep.append(take)
        shot["takes"] = keep
    roughs = []
    for number, take in enumerate(project.get("roughs", []), 1):
        if take["file"] in files:
            changed = True
            files[take["file"]]["affected"].append(dict(**owner, take=take["id"], title="整片试拍",
                                                       version=number, selected=False, role="rough"))
        else:
            roughs.append(take)
    project["roughs"] = roughs
    return changed


def check_removal_jobs(store, con, files):
    for row in con.execute(f"SELECT id,project,kind,video_inputs FROM jobs WHERE status='running' AND kind IN {VIDEO_JOBS}"):
        is_film = row["kind"] in ("export", "quick")
        output = f"exports/{row['id']}/film.mp4" if is_film else f"media/{row['id']}.mp4"
        if output in files:
            files[output]["busy"] = "工作台正在写入这个视频，完成后可删除。"
        if row["kind"] == "export":
            if row["video_inputs"] is None:  # Older exports only recorded the project.
                inputs = [file for file, info in files.items()
                          if any(ref["project"] == row["project"] for ref in info["affected"])]
            else:
                inputs = json.loads(row["video_inputs"])
            for file in files.keys() & inputs:
                files[file]["busy"] = "正在导出的成片使用了这个视频，导出结束后可删除。"

    plans = set()
    if any(file.startswith("media/") for file in files):
        for row in con.execute("SELECT id,status,result FROM jobs WHERE kind='autocut' AND status!='closed' ORDER BY id"):
            plan = history.result_fields(row["result"])
            if "sources" not in plan:
                plan = history.saved_document(store.root / "runs" / row["id"] / "input.json")
            for file in files.keys() & {s.get("file") for s in plan.get("sources", [])}:
                files[file]["planIds"].append(row["id"])
                plans.add(row["id"])
                if row["status"] == "running":
                    files[file]["busy"] = "AI 剪辑正在分析这个视频，分析结束后可删除。"
    return len(plans)


def deletion_plan(store, con, keys):
    favorites = {row[0] for row in con.execute("SELECT video FROM video_marks WHERE deleted=0")}
    files = {}
    for key in keys:
        path = existing(store.root, key)
        try:
            stat = path.stat()
        except FileNotFoundError as exc:
            raise Problem("视频已移除，请刷新视频库。", 404) from exc
        files[path.relative_to(store.root).as_posix()] = dict(id=key, modified=stat.st_mtime_ns, size=stat.st_size,
                                                            favorite=key in favorites, affected=[], planIds=[], busy="")
    edits = []
    for (body,) in con.execute("SELECT body FROM projects ORDER BY id"):
        project = json.loads(body)
        if detach_videos(project, files):
            edits.append(project)
    plans = check_removal_jobs(store, con, files)
    # Bind the confirmation to the complete set and its exact files, favorites and references.
    signature = [files[file] for file in sorted(files)]
    stamp = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    videos = list(files.values())
    for video in videos:
        video.pop("modified")
        video["plans"] = len(video.pop("planIds"))
    return dict(videos=videos, stamp=stamp, size=sum(v["size"] for v in videos), plans=plans), edits


def settle_removals(con, root):
    # Recover a crash between the file rename and the SQLite commit.
    folder = root / "cache/video-removals"
    if folder.resolve() != folder or not folder.is_dir():
        return
    for staged in folder.glob("*.mp4"):
        if not VIDEO_ID.fullmatch(staged.stem) or staged.resolve() != staged:
            continue
        try:
            row = con.execute("SELECT deleted FROM video_marks WHERE video=?", (staged.stem,)).fetchone()
            if row and row[0]:
                staged.unlink(missing_ok=True)
                posters = root / "cache/video-posters"
                if posters.resolve() == posters:
                    for cover in posters.glob(staged.stem+"-*.jpg"):
                        cover.unlink(missing_ok=True)
            else:
                original = video_path(root, staged.stem)
                if not original.exists():
                    staged.rename(original)
        except (OSError, Problem):
            continue


def remove_videos(store, keys, stamp):
    folder = store.root / "cache/video-removals"
    moved = False
    try:
        with store.db(write=True) as con:
            deleted = con.execute("""SELECT COUNT(*) FROM video_marks WHERE deleted=1
                                     AND video IN (SELECT value FROM json_each(?))""", (json.dumps(keys),)).fetchone()[0]
            if deleted == len(keys):
                return dict(projects=[], deleted=0)
            if deleted:
                raise Problem("部分所选视频已移除，请重新核对删除范围。", 409)
            plan, edits = deletion_plan(store, con, keys)
            for video in plan["videos"]:
                if video["busy"]:
                    raise Problem(video["busy"], 409)
            if stamp != plan["stamp"]:
                raise Problem("所选视频、收藏或分镜引用已更新，请重新核对删除范围。", 409)
            try:
                if folder.resolve() != folder:
                    raise Problem("无法访问视频删除目录。", 409)
                folder.mkdir(parents=True, exist_ok=True)
                for key in keys:
                    staged = folder / (key+".mp4")
                    if staged.resolve() != staged or staged.exists():
                        raise Problem("无法准备删除文件，请重新打开工作台后重试。", 409)
                    video_path(store.root, key).rename(staged)
                    moved = True
            except OSError as exc:
                raise Problem("无法移除文件，请关闭占用该视频的播放器后重试。", 409) from exc
            for project in edits:
                store.put(con, project)
            con.executemany("INSERT OR REPLACE INTO video_marks(video,deleted) VALUES(?,1)", [(key,) for key in keys])
    finally:
        if moved:
            with store.db(write=True) as con:
                settle_removals(con, store.root)
    return dict(projects=[p["id"] for p in edits], deleted=len(keys))


def mark_deleted(con, jobs):
    removed = {r[0] for r in con.execute("SELECT video FROM video_marks WHERE deleted=1")}
    for job in jobs:
        kind = job["kind"]
        if kind in ("quick","export"):
            key = "export-" + job["id"]
        elif kind in ("video","lipsync","rough","segment"):
            key = media_key(job.get("file")) or "media-" + job["id"]
        else:
            continue
        if key in removed:
            job["videoDeleted"] = True
            job.pop("file",None)
