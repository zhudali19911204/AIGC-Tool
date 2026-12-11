import argparse
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
INSTALL = Path(sys.executable).parent if FROZEN else RESOURCES
if not FROZEN:
    for library in (".runtime/native", ".runtime/python"):
        if (INSTALL / library).is_dir():
            sys.path.insert(0, str(INSTALL / library))

if __name__ == "__main__" and "--wan-worker" in sys.argv:
    from studio.wan_tool import main
    raise SystemExit(main())

if __name__ == "__main__" and "--image-worker" in sys.argv:
    from studio.image_tool import main
    raise SystemExit(main())

if __name__ == "__main__" and "--speech-worker" in sys.argv:
    from studio.audio_tool import main
    raise SystemExit(main())

if __name__ == "__main__" and "--quick-worker" in sys.argv:
    from studio.quickfilm import main
    raise SystemExit(main(Path.cwd(), sys.argv[-1]))

from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

from studio import autocut, continuity, export, history, quickfilm, scene_grid, segments, shot_optimization, staging, video_library, voice_profiles, wan_cast
from studio.assets import add_asset, asset_fields, assign_assets, character_voice, save_reference, shot_image_limit
from studio.agent import Agent
from studio.chat import transcript
from studio.store import (Problem, Store, active_take, edit_brief, edit_shot, new_project, new_shot,
                          shot_by_id, string, uid)


def create_app(data_dir):
    app = Flask(__name__, static_folder=str(RESOURCES / "web"), static_url_path="/ui",
                template_folder=str(RESOURCES / "web"))
    store = Store(data_dir, RESOURCES)
    agent = Agent(store, INSTALL)
    token = secrets.token_urlsafe(32)
    app.config.update(MAX_CONTENT_LENGTH=320 * 1024 * 1024)
    app.extensions["studio"] = (store, agent)

    @app.before_request
    def local_only():
        if request.host.partition(":")[0].lower() not in ("localhost", "127.0.0.1"):
            raise Problem("请从本机工作台访问。", 403)
        if agent.voice_port is None:
            agent.voice_port = int(request.environ["SERVER_PORT"])
        if request.endpoint == "job_voice_links":
            jid = request.view_args["jid"]
            if not secrets.compare_digest(request.headers.get("X-Studio-Voice", ""), agent.voice_token(jid)):
                raise Problem("本次音色会话已结束，请在工作台继续原任务。", 403)
        elif request.method not in ("GET", "HEAD", "OPTIONS"):
            if not secrets.compare_digest(request.headers.get("X-Studio-Token", ""), token):
                raise Problem("窗口会话已更新，请刷新工作台。", 403)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.path == "/" or request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(Problem)
    def app_error(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error="文件超过 320 MB。" if error.code == 413 else error.description), error.code

    def body():
        data = request.get_json()
        if not isinstance(data, dict):
            raise Problem("请求需要 JSON 对象。")
        return data

    @app.get("/")
    def home():
        return render_template("index.html", session_token=token)

    @app.get("/media/<path:key>")
    def media(key):
        path = store.asset(key)
        if not path.is_file():
            raise Problem("找不到该素材文件。", 404)
        return send_file(path, conditional=True, as_attachment=request.args.get("download") == "1")

    @app.get("/api/videos")
    def videos():
        with store.db() as con:
            con.execute("BEGIN")
            return jsonify(video_library.catalog(store, con))

    @app.get("/api/videos/<key>/file")
    def library_file(key):
        path = video_library.existing(store.root,key)
        response = send_file(path, conditional=True)
        # Let the library's download link suggest a project/shot name instead of the storage UUID.
        response.headers.pop("Content-Disposition", None)
        return response

    @app.get("/api/videos/<key>/poster")
    def library_poster(key):
        return send_file(video_library.poster(store,key), conditional=True)

    @app.put("/api/videos/<key>/favorite")
    def favorite_video(key):
        value = body().get("favorite")
        video_library.favorite(store,key,value)
        return jsonify(favorite=value)

    @app.post("/api/videos/deletion", defaults={"key": None})
    @app.get("/api/videos/<key>/deletion")
    def video_deletion(key):
        keys = video_library.selection_ids([key] if key else body().get("ids"))
        with store.db() as con:
            con.execute("BEGIN")
            plan, _ = video_library.deletion_plan(store, con, keys)
        if key:
            return jsonify(**plan["videos"][0], stamp=plan["stamp"])
        return jsonify(plan)

    @app.delete("/api/videos", defaults={"key": None})
    @app.delete("/api/videos/<key>")
    def delete_video(key):
        data = body()
        keys = video_library.selection_ids([key] if key else data.get("ids"))
        return jsonify(video_library.remove_videos(store, keys, data.get("stamp")))

    def config():
        return {"hasKey": bool(agent.key()), "hasMusicKey": bool(agent.music_key()), "hasUploadKey": bool(agent.upload_key()),
                "qwen": bool(agent.cli()), "ffmpeg": bool(export.ffmpeg()), "audioMix": True,
                "dataDir": str(store.root), "persistentKey": os.name == "nt", **agent.providers()}

    @app.get("/api/settings")
    def settings():
        return jsonify(config())

    @app.post("/api/settings")
    def save_settings():
        d = body()
        agent.save_providers({**agent.providers(), **d}, d.get("key"), d.get("musicKey"), d.get("uploadKey"))
        return jsonify(config())

    @app.get("/api/voice-profiles")
    def list_voices():
        return jsonify(voice_profiles.profiles(store))

    @app.post("/api/voice-profiles")
    def create_voice():
        if request.is_json:
            data = body()
            profile = voice_profiles.enroll(store, agent.upload_key(), data.get("name"), existing=data)
        else:
            profile = voice_profiles.enroll(store, agent.upload_key(), request.form.get("name"), request.files.get("file"))
        return jsonify(profile), 202 if profile["status"] == "pending" else 200

    @app.patch("/api/voice-profiles/<profile_id>")
    def rename_voice(profile_id):
        return jsonify(voice_profiles.rename(store, profile_id, body().get("name")))

    @app.delete("/api/voice-profiles/<profile_id>")
    def delete_voice(profile_id):
        voice_profiles.remove(store, profile_id)
        return jsonify(ok=True)

    @app.post("/api/voice-profiles/<profile_id>/refresh")
    def refresh_voice(profile_id):
        return jsonify(voice_profiles.refresh(store, profile_id, agent.upload_key()))

    @app.get("/api/voice-profiles/<profile_id>/sample")
    def audition_voice(profile_id):
        sample = voice_profiles.lookup(store, profile_id)["sample"]
        if not sample:
            raise Problem("此音色尚无本地样音。", 404)
        return send_file(io.BytesIO(sample), mimetype="audio/wav")

    @app.post("/api/jobs/<jid>/voice-references")
    def job_voice_links(jid):
        d = body()
        return jsonify(links=wan_cast.references(store, jid, d.get("voices"), d.get("rejected", []),
                                                 agent.key(), agent.upload_key()))

    def library_record(con, aid):
        row = con.execute("SELECT * FROM image_assets WHERE id=?", (aid,)).fetchone()
        if not row:
            raise Problem("找不到这张资产图。", 404)
        return staging.with_views(con, [dict(row)])[0]

    def image_task_name(jid):
        manifest = history.saved_document(store.root / "runs" / jid / "input.json")
        name = manifest.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        with store.db() as con:
            asset = con.execute("SELECT name FROM image_assets WHERE id=?", (jid,)).fetchone()
        return asset["name"] if asset else ""

    @app.get("/api/assets")
    def library():
        with store.db() as con:
            pending = con.execute("SELECT * FROM jobs WHERE kind='image' AND status IN ('running','paused','error')").fetchall()
        for job in pending:
            agent.sync(dict(job))
        with store.db() as con:
            return jsonify(staging.with_views(con, [dict(r) for r in con.execute("SELECT * FROM image_assets ORDER BY created DESC,rowid DESC")]))

    @app.post("/api/assets")
    def import_asset():
        fields = asset_fields(request.form)
        fields["voice"] = request.form.get("voice", "")
        if "file" not in request.files:
            raise Problem("请选择一张要导入的图片。")
        aid = uid()
        file = "media/" + aid + ".jpg"
        dest = store.asset(file)
        try:
            save_reference(request.files["file"].stream, dest)
            with store.db(write=True) as con:
                add_asset(con, aid, fields, file, "本地导入")
                asset = library_record(con, aid)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        return jsonify(asset), 201

    @app.patch("/api/assets/<aid>")
    def change_asset(aid):
        data = body()
        with store.db(write=True) as con:
            asset = library_record(con, aid)
            fields = asset_fields({**asset, **data})
            if (asset.get("views") or asset.get("grid")) and fields["category"] != "scene":
                raise Problem("含有机位图的资产需要保留场景类别。", 409)
            if "archived" in data and not isinstance(data["archived"], bool):
                raise Problem("归档状态无效。")
            voice = character_voice(con, fields["category"], data.get("voice", asset["voice"]))
            con.execute("UPDATE image_assets SET name=?,category=?,prompt=?,archived=?,voice=? WHERE id=?",
                        (fields["name"], fields["category"], fields["prompt"], data.get("archived", asset["archived"]), voice, aid))
            return jsonify(library_record(con, aid))

    @app.delete("/api/assets/<aid>")
    def delete_asset(aid):
        with store.db(write=True) as con:
            asset = library_record(con, aid)
            used = con.execute("""SELECT json_extract(p.body,'$.name'),json_extract(s.value,'$.title')
                FROM projects p, json_each(p.body,'$.shots') s, json_each(s.value,'$.assetIds') a
                WHERE a.value=? LIMIT 1""", (aid,)).fetchone()
            if used:
                raise Problem(f"「{used[0]}」的镜头「{used[1]}」仍在使用这张图。可以归档，或解除镜头引用后删除。", 409)
            brief = con.execute("""SELECT json_extract(p.body,'$.name') FROM projects p,
                json_each(p.body,'$.briefAssetIds') a WHERE a.value=? LIMIT 1""", (aid,)).fetchone()
            if brief:
                raise Problem(f"「{brief[0]}」的创作简报仍在使用这张图。可先归档，或从简报移除并保存。", 409)
            if con.execute("""SELECT 1 FROM jobs j, json_each(j.brief_assets) a WHERE j.kind IN ('board','insert_segment')
                              AND j.status NOT IN ('closed','done') AND a.value=? LIMIT 1""", (aid,)).fetchone():
                raise Problem("分镜草案正在使用这张资产图，可以先归档。", 409)
            pending = con.execute("""SELECT 1 FROM projects p JOIN jobs j ON j.id=json_extract(p.body,'$.quickJob'),
                                     json_each(p.body,'$.quickAssets') a WHERE a.value=?
                                     AND j.status NOT IN ('closed','done') LIMIT 1""", (aid,)).fetchone()
            if pending:
                raise Problem("进行中的快速出片任务正在使用这张素材，可以先归档。", 409)
            con.execute("DELETE FROM image_assets WHERE id=?", (aid,))
            try:
                store.asset(asset["file"]).unlink(missing_ok=True)
            except OSError as exc:
                raise Problem("图片文件正被占用或无法删除，请稍后再试。", 409) from exc
        if asset.get("views") or asset.get("grid"):
            with store.db(write=True) as con:
                store.remove_unused_scene_views(con)
        return jsonify(ok=True)

    @app.get("/api/projects")
    def projects():
        agent.cleanup_reference_files()
        return jsonify(store.list_projects())

    @app.post("/api/quick-films")
    def quick_film():
        return jsonify(agent.start_quick(body())), 201

    @app.post("/api/projects")
    def create_project():
        fields = body()
        with store.db(write=True) as con:
            project = new_project({})
            if "briefAssetIds" in fields and "sourceProject" in fields:
                source = store.get(con, string(fields["sourceProject"], 32), fields.get("sourceRevision"))
                project["briefAssetIds"] = source["briefAssetIds"]
            return jsonify(store.put(con, edit_brief(con, project, fields))), 201

    @app.get("/api/projects/<pid>")
    def read_project(pid):
        return jsonify(store.read(pid))

    @app.delete("/api/projects")
    def delete_projects():
        data = body()
        agent.delete_projects(data.get("projects"), data.get("deleteHistory", False))
        return jsonify(store.list_projects())

    @app.delete("/api/projects/<pid>")
    def delete_project(pid):
        data = body() if request.is_json else {}
        agent.delete_projects([{"id": pid, "revision": data.get("revision")}], data.get("deleteHistory", False))
        return jsonify(store.list_projects())

    @app.patch("/api/projects/<pid>")
    def change_project(pid):
        data = body()
        with store.db(write=True) as con:
            p = store.get(con, pid, data.get("revision"))
            return jsonify(store.put(con, edit_brief(con, p, data)))

    @app.post("/api/projects/<pid>/shots")
    def add_shot(pid):
        data = body()
        shot = new_shot(data)
        return jsonify(store.update(pid, lambda p: p["shots"].append(shot), data.get("revision")))

    @app.put("/api/projects/<pid>/order")
    def reorder(pid):
        data = body()
        def change(p):
            order = data.get("ids")
            by_id = {s["id"]: s for s in p["shots"]}
            if not isinstance(order, list) or len(order) != len(by_id) or set(order) != set(by_id):
                raise Problem("分镜顺序已发生变化，请刷新。", 409)
            p["shots"] = [by_id[i] for i in order]
        return jsonify(store.update(pid, change, data.get("revision")))

    @app.patch("/api/projects/<pid>/shots/<sid>")
    def change_shot(pid, sid):
        data = body()
        def change(p):
            s = edit_shot(shot_by_id(p, sid), data)
            if "selected" in data:
                selected = data["selected"]
                if selected is not None and selected not in [v["id"] for v in s["takes"]]:
                    raise Problem("该版本不存在。")
                s["selected"] = selected
            if data.get("clearReference"):
                s["reference"] = None
            if "voiceReference" in data:
                raise Problem("此入口已停用。请在「生成配音」中添加音色样本。", 410)
            if "assetIds" in data:
                assign_assets(store, s, data["assetIds"], agent.selected_video_model())
        return jsonify(store.update(pid, change, data.get("revision")))

    @app.put("/api/projects/<pid>/shots/<sid>/segment-version")
    def select_segment_version(pid, sid):
        data = body()
        if type(data.get("revision")) is not int:
            raise Problem("请按当前项目版本选择片段版本。")
        with store.db(write=True) as con:
            project = store.get(con, pid, data["revision"])
            anchor = shot_by_id(project, sid)
            take_id = data.get("takeId")
            if not any(t["id"] == take_id for t in anchor["takes"]):
                raise Problem("该分镜中找不到这个视频版本。", 404)
            group = next(g for g in project["segments"] if sid in g["shotIds"])
            versions = project["segmentVersions"][str(group["number"])]
            cuts = next((v for v in versions if v.get(sid) == take_id), None)
            if not cuts:
                raise Problem("当前片段没有其他分镜可以使用这次生成的版本。")
            changes = [s for s in project["shots"] if s["id"] in cuts and s["selected"] != cuts[s["id"]]]
            if changes:
                for shot in changes:
                    shot["selected"] = cuts[shot["id"]]
                project = store.put(con, project)
            return jsonify(project)

    @app.put("/api/projects/<pid>/shots/<sid>/blocking")
    def save_blocking(pid, sid):
        data = body()
        return jsonify(store.update(pid, lambda p: staging.set_blocking(p, sid, data), data.get("revision")))

    @app.post("/api/projects/<pid>/shots/<sid>/scene-views")
    def upload_scene_view(pid, sid):
        if "file" not in request.files:
            raise Problem("请选择机位图片。")
        try:
            revision = int(request.form["revision"])
        except (KeyError, ValueError):
            raise Problem("请按当前镜头重新打开机位窗口。", 409) from None
        vid = uid()
        file = "media/" + vid + ".jpg"
        dest = store.asset(file)
        try:
            save_reference(request.files["file"].stream, dest)
            with store.db(write=True) as con:
                p = store.get(con, pid, revision)
                staging.register_view(con, p, sid, request.form, vid, file)
                return jsonify(store.put(con, p)), 201
        except Exception:
            dest.unlink(missing_ok=True)
            raise

    @app.put("/api/projects/<pid>/shots/<sid>/scene-grid")
    def save_scene_grid(pid, sid):
        revision = request.form.get("revision", type=int)
        if revision is None:
            raise Problem("请按当前镜头重新打开九宫格。", 409)
        result = scene_grid.replace(store, pid, sid, request.form.get("scene"), request.form.get("grid"),
                                    revision, request.form.get("mode"), [f.stream for f in request.files.getlist("images")],
                                    request.form.getlist("assetIds"))
        return jsonify(result)

    @app.put("/api/projects/<pid>/shots/<sid>/scene-angle")
    def select_scene_angle(pid, sid):
        data = body()
        return jsonify(store.update(pid, lambda p: scene_grid.select(p, sid, data), data.get("revision")))

    @app.delete("/api/projects/<pid>/shots")
    @app.delete("/api/projects/<pid>/shots/<sid>")
    def delete_shots(pid, sid=None):
        data = body()
        return jsonify(store.delete_shots(pid, [sid] if sid is not None else data.get("ids"), data.get("revision")))

    @app.get("/api/projects/<pid>/shots/<sid>/cut-frame/<side>")
    def preview_cut_frame(pid, sid, side):
        if side not in ("previous", "next"):
            raise Problem("请选择前镜尾帧或后镜首帧。")
        revision = request.args.get("revision", type=int)
        if revision is None:
            raise Problem("需要当前项目版本。")
        with store.db() as con:
            project = store.get(con, pid, revision)
        if request.args.get("unit") == "segment":
            _, members = segments.members(project, sid)
            source = segments.neighbors(project, members)[side]
        else:
            source = continuity.adjacent_versions(project, sid)[side]
        if not source or any(source[k] != request.args.get(k) for k in ("shot", "take")):
            raise Problem("相邻镜头或版本已变更，请重新打开衔接预览。", 409)
        path = continuity.cut_frame(store, source, side, project["ratio"], project["quality"])
        return send_file(path, mimetype="image/jpeg")

    @app.post("/api/projects/<pid>/upload")
    def upload(pid):
        p = store.read(pid)
        mode = request.form.get("kind")
        sid = request.form.get("shot")
        audio = mode in ("narration", "music")
        if not (audio or mode in ("reference", "video")) or "file" not in request.files:
            raise Problem("请选择要导入的素材。")
        if not audio:
            shot_by_id(p, sid)
        expected = request.form.get("revision", type=int) if audio else None
        if audio and "revision" in request.form and (expected is None or expected < 0):
            raise Problem("项目版本无效。")
        file = request.files["file"]
        suffix = Path(file.filename or "").suffix.lower()
        aid = uid()
        if mode == "reference":
            key = "media/" + aid + ".jpg"
            save_reference(file.stream, store.asset(key))
        else:
            exts = (".mp4",) if mode == "video" else (".wav", ".mp3", ".m4a")
            if suffix not in exts:
                raise Problem("请选择 " + " / ".join(exts) + " 文件。")
            key = "media/" + aid + suffix
            if mode == "video":
                if b"ftyp" not in file.stream.read(32):
                    raise Problem("文件不是有效的 MP4。")
                file.stream.seek(0)
        def attach(p):
            if audio:
                if not p.get(mode) and "audioMix" in p:
                    p["audioMix"][mode] = 25 if mode == "music" else 100
                p[mode] = key
                p[mode + "Name"] = Path(file.filename).name
                if mode == "narration":
                    p["narrationSource"] = "file"
                else:
                    p.pop("musicPrompt", None)
            elif mode == "reference":
                shot = shot_by_id(p, sid)
                limit = shot_image_limit(shot, agent.selected_video_model())
                if limit is not None and len(shot.get("assetIds", [])) >= limit:
                    raise Problem(f"该镜头已使用 {limit} 张资产图，请先移除一张再添加参考图。")
                shot["reference"] = key
            else:
                s = shot_by_id(p, sid)
                s["takes"].append(dict(id=aid, file=key, source="本地导入", importPrompt=s["prompt"]))
                s["selected"] = aid
        try:
            if mode != "reference":
                file.save(store.asset(key))
            if audio:
                export.check_audio_file(store.asset(key))
            return jsonify(store.update(pid, attach, expected))
        except Exception:
            store.asset(key).unlink(missing_ok=True)
            raise

    @app.post("/api/projects/<pid>/jobs")
    def start_job(pid):
        d = body()
        jid = agent.create(pid, d.get("kind"), d.get("shot"), d.get("image"), d.get("revision"),
                           d.get("boardBrief"), d.get("audio"), d.get("cast"), d.get("voiceLines"), d.get("edit"),
                           d.get("matchFrames"), d.get("optimization"), d.get("insertion"), d.get("shotNotes"),
                           d.get("sceneGrid") if d.get("kind") == "scene_grid" else d.get("sceneView"),
                           grid_versions=d.get("gridVersions"), video_model=d.get("videoModel"))
        job = store.job(jid)
        return jsonify(id=jid, kind=job["kind"], shot=job["shot"]), 201

    @app.get("/api/jobs/<jid>/scene-preview")
    def scene_preview(jid):
        job = store.job(jid)
        if job["kind"] not in ("scene_view","scene_grid") or job["status"] not in ("ready", "done"):
            raise Problem("机位图尚未就绪。", 404)
        path = store.root/"runs"/jid/"asset.png" if job["kind"] == "scene_grid" or job["status"] == "ready" else store.asset("media/"+jid+".png")
        if not path.is_file():
            raise Problem("找不到这张机位图。", 404)
        return send_file(path, mimetype="image/png")

    @app.get("/api/projects/<pid>/jobs")
    def jobs(pid):
        agent.reap_deleted_sessions()
        for j in reversed(store.jobs(pid)):
            agent.sync(j)
        agent.cleanup_reference_files()
        rows = store.jobs(pid)
        with store.db() as con:
            video_library.mark_deleted(con, rows)
        for job in rows:
            if job["kind"] == "autocut":
                job["result"] = None  # The editor fetches the complete timeline when opened.
        return jsonify(rows)

    @app.get("/api/history")
    def task_history():
        agent.cleanup_reference_files()
        return jsonify(store.history())

    @app.get("/api/history/<jid>/archive")
    def archived_task(jid):
        job = store.archived_job(jid)
        folder = store.root / "runs" / jid
        draft = history.result_fields(job.get("result"))
        if job["kind"] in ("board", "insert_segment", "prompt") and not (draft.get("script") or draft.get("prompt")):
            draft = history.saved_result(folder)
        try:
            messages = transcript(folder)["messages"]
            if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
                raise ValueError("Invalid transcript")
            notice = ""
        except (OSError, ValueError, KeyError, TypeError):
            messages, notice = [], "这条任务的对话文件暂时无法读取。"
        record = dict(messages=messages, notice=notice, script=draft.get("script") or draft.get("prompt"))
        if job["kind"] in shot_optimization.KINDS:
            if job["kind"] == "optimize_segment":
                shots = draft.get("shots") or history.saved_result(folder).get("shots")
                titles = {s["id"]:s["title"] for s in history.saved_document(folder/"input.json").get("plannedShots", [])}
                parts = [(titles.get(s["id"], ""), s.get("changes")) for s in shots
                         if isinstance(s, dict) and isinstance(s.get("id"), str)] if isinstance(shots, list) else []
            else:
                parts = [("", draft.get("changes") or history.saved_result(folder).get("changes"))]
            sections = []
            for title, changes in parts:
                if isinstance(changes, dict):
                    fields = [f"{label}\n{changes[k]}" for k, label in shot_optimization.LABELS.items() if isinstance(changes.get(k), str)]
                    sections.append("\n\n".join(filter(None, [title, *fields])))
            record["script"] = "\n\n".join(sections)
        if job["kind"] == "image":
            record["assetName"] = image_task_name(jid)
        return jsonify(record)

    @app.delete("/api/jobs/<jid>")
    def delete_job(jid):
        agent.delete_job(jid)
        return jsonify(ok=True)

    @app.post("/api/jobs/<jid>/resume")
    def resume(jid):
        job = store.job(jid)
        if job["kind"] == "export" or job["status"] in ("ready", "done", "closed"):
            raise Problem("这个任务不能继续。")
        if job["kind"] == "music":
            agent.launch_music(jid)
        else:
            agent.launch(jid)
        return jsonify(ok=True)

    @app.post("/api/jobs/<jid>/retry-part")
    def retry_part(jid):
        number = body().get("part")
        with agent.lock:
            job = store.job(jid)
            if job["kind"] != "quick" or job["status"] != "error" or type(number) is not int or number < 1:
                raise Problem("当前没有可单独重生成的视频段。", 409)
            try:
                quickfilm.reset_failed_part(store.root / "runs" / jid, number)
            except BlockingIOError as exc:
                raise Problem("原任务还在结束，请稍后再试。", 409) from exc
            store.set_job(jid, "paused", f"准备重生成第 {number} 段")
            agent.launch(jid, prompt="/studio-task")
        return jsonify(ok=True)

    @app.get("/api/jobs/<jid>/chat")
    def chat(jid):
        snapshot = agent.chat(jid)
        if request.args.get("asset") == "1" and store.job(jid)["kind"] == "image":
            snapshot["assetName"] = image_task_name(jid)
        return jsonify(snapshot)

    @app.post("/api/jobs/<jid>/chat/connect")
    def connect_chat(jid):
        agent.launch(jid, prompt=None)
        return jsonify(agent.chat(jid))

    @app.post("/api/jobs/<jid>/chat/messages")
    def send_message(jid):
        text = string(body().get("text"), 20000)
        if not text:
            raise Problem("请输入消息。")
        agent.launch(jid, prompt=text)
        return jsonify(agent.chat(jid))

    @app.post("/api/jobs/<jid>/chat/decision")
    def chat_decision(jid):
        data = body()
        agent.active_session(jid).decide(data.get("id"), data.get("option"), data.get("answers"))
        return jsonify(agent.chat(jid))

    @app.post("/api/jobs/<jid>/chat/cancel")
    def cancel_chat(jid):
        agent.active_session(jid).cancel()
        return jsonify(agent.chat(jid))

    @app.post("/api/jobs/<jid>/close")
    def close_job(jid):
        j = store.job(jid)
        if j["kind"] == "export" or j["status"] not in ("paused", "error", "ready"):
            raise Problem("请先关闭生成会话，或等待任务结束。")
        store.set_job(jid, "closed", "已关闭")
        with agent.lock:
            if jid in agent.sessions:
                agent.sessions[jid].stop()
        return jsonify(ok=True)

    @app.post("/api/jobs/<jid>/adopt")
    def adopt(jid):
        data = body() if request.data else {}
        return jsonify(agent.adopt(jid, data.get("sourceDigest")))

    @app.route("/api/jobs/<jid>/edit-plan", methods=["GET","PATCH"])
    def edit_plan(jid):
        writing = request.method == "PATCH"
        notice = autocut.refresh_result(store, jid)
        with store.db(write=writing) as con:
            pid, plan = autocut.saved(con, jid)
            if writing:
                d = body()
                autocut.check_version(plan, d.get("version"))
                clips = autocut.clips_for(plan["sources"], d.get("clips"))
                if clips != plan["clips"]:
                    if clips != plan.get("dialogueClips"):
                        plan["manualClips"] = clips
                    plan.update(clips=clips, version=plan["version"]+1)
                    con.execute("UPDATE jobs SET result=?,message=? WHERE id=?",
                                (json.dumps(plan, ensure_ascii=False), f"剪辑方案 V{plan['version']} 已保存", jid))
            return jsonify(project=pid, plan=plan, notice=notice)

    @app.post("/api/projects/<pid>/assemble", defaults={"assembly": True})
    @app.post("/api/projects/<pid>/export")
    def export_video(pid, assembly=False):
        d = body()
        mode = d.get("mode", "film")
        versions = None
        if "editJob" in d:
            if not assembly or mode != "film" or "versions" in d:
                raise Problem("请从 AI 剪辑方案导出成片。")
            autocut.refresh_result(store, d["editJob"], pid)
        with store.db(write=True) as con:
            p = store.get(con, pid)
            if "revision" in d and p["revision"] != d["revision"]:
                raise Problem("项目已更新，请核对最新的分镜和音轨后再导出。", 409)
            if "editJob" in d:
                _, plan = autocut.saved(con, d["editJob"], pid)
                autocut.check_version(plan, d.get("planVersion"))
                versions = autocut.apply(p, plan, store.asset)
                d = {**plan["mix"], **d}
            elif assembly or "versions" in d:
                if mode != "film":
                    raise Problem("版本选择仅用于合成成片。")
                versions = export.select_versions(p, d.get("versions"), store.asset)
            export.validate(p, mode)
            source = d.get("narrationSource", p.get("narrationSource", "file")) if "audioMix" in d else "file"
            if source not in ("file", "shots"):
                raise Problem("请选择分镜配音或整段旁白。")
            p["narrationSource"] = source
            if ("editJob" in d and source == "shots" and isinstance(d.get("audioMix"), dict)
                    and not any(export.shot_voice(s) for s in p["shots"])):
                d["audioMix"] = {**d["audioMix"], "narration":0}
            levels = export.audio_levels(p, d, store.asset)
            scratch = export.pin_preview_assets(store, p) if mode == "preview" else None
        jid = None
        try:
            remember_mix = "audioMix" in d and "editJob" not in d
            jid = store.add_job(pid, None, "export", "正在准备分镜合成" if versions else "正在准备本地导出",
                                expected=p["revision"], export_mix=levels if remember_mix else None,
                                narration_source=d.get("narrationSource") if remember_mix else None,
                                video_inputs=list(dict.fromkeys(v["file"] for s in p["shots"] if (v := active_take(s)))))
            threading.Thread(target=export.render,
                             args=(store, p, jid, mode, bool(d.get("captions"))),
                             kwargs={"scratch": scratch, "versions": versions, "levels": levels}, daemon=True).start()
        except Exception:
            if scratch:
                scratch.cleanup()
            if jid:
                store.set_job(jid, "error", "本地导出未能启动，请重新导出。")
            raise
        return jsonify(id=jid), 202

    @app.get("/api/exports/<jid>/<filename>")
    def output(jid, filename):
        if filename not in ("film.mp4", "subtitles.srt"):
            raise Problem("该导出文件尚未就绪。", 404)
        project = store.export_project(jid)
        path = store.root / "exports" / jid / filename
        if not path.is_file():
            raise Problem("找不到该导出文件。", 404)
        return send_file(path, as_attachment=request.args.get("preview") != "1",
                         download_name=project["name"] + Path(filename).suffix)

    @app.post("/api/exports/<jid>/reveal")
    def reveal(jid):
        store.export_project(jid)
        path = store.root / "exports" / jid
        if os.name == "nt":
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        return jsonify(ok=True)

    return app


def main():
    parser = argparse.ArgumentParser(description="映格 · 桌面分镜工作台")
    parser.add_argument("--serve", action="store_true", help="仅启动本机服务")
    parser.add_argument("--configure-key", action="store_true", help="从无回显输入配置本机套餐 Key")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--data-dir", type=Path, default=INSTALL / "workspace-data")
    args = parser.parse_args()
    app = create_app(args.data_dir)
    if args.configure_key:
        from getpass import getpass
        agent = app.extensions["studio"][1]
        agent.save_key(getpass("Token Plan API key (hidden): "))
        print("Token Plan configuration saved.", flush=True)
        return
    server = make_server("127.0.0.1", args.port, app, threaded=True)
    url = f"http://127.0.0.1:{server.server_port}"
    if args.serve:
        print(url, flush=True)
        try:
            server.serve_forever()
        finally:
            app.extensions["studio"][1].shutdown()
        return
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        try:
            import webview
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window("映格 · 分镜工作台", url, width=1510, height=940,
                                  min_size=(980, 650), background_color="#111316")
            webview.start(gui="edgechromium" if os.name == "nt" else None)
        except (ImportError, RuntimeError, OSError):
            edge = Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe"
            if not edge.is_file():
                raise RuntimeError("请运行 setup.cmd 安装桌面窗口组件。")
            profile = args.data_dir / ("edge-" + hashlib.sha256(str(args.data_dir.resolve()).encode()).hexdigest()[:8])
            subprocess.run([str(edge), "--app="+url, "--user-data-dir="+str(profile.resolve()),
                            "--window-size=1510,940", "--no-first-run"], check=True)
    finally:
        app.extensions["studio"][1].shutdown()
        server.shutdown()


if __name__ == "__main__":
    main()
