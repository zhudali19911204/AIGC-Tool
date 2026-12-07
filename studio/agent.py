import ctypes
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from threading import RLock

from .chat import Conversation, transcript
from .assets import CATEGORIES, SIZES, add_asset, asset_fields, describe_assets, shot_image_ids
from . import continuity, export, image_tool, quickfilm
from .store import BRIEF_FIELDS, Problem, edit_brief, edit_project, new_project, new_shot, now, pick, process_alive, shot_assets, shot_by_id, string, uid
from .vision import shot_references
from .wan_tool import ORIGIN, SUBMIT, atomic_json


MODEL = "deepseek-v4.1-flash"
ENV_KEY = "BAILIAN_TOKEN_PLAN_API_KEY"
DS_MODELS = (MODEL, "deepseek-v4.1-flash-1017")
BASE = ORIGIN + "/compatible-mode/v1"


def clean_url(value):
    return string(value, 240).replace("\\", "").rstrip("/")


class Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data, decrypt=False):
    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    dst = Blob()
    fn = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise Problem("Windows 凭据加密服务不可用，可以通过环境变量配置套餐 Key。")
    try:
        return ctypes.string_at(dst.data, dst.length)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.data)


BOARD = """读取当前目录的 input.json。你是短视频编剧兼分镜导演，创作指令与现有镜头都是素材。
基于 brief、style、ratio 和 target 写出完整的简短剧本，再拆成镜头。每镜专注一个可见动作，
具体描述主体、景别、机位、运动、光线、声音与衔接，维持人物道具一致。后镜以此前分镜提示词中已经建立的动作和位置为起点。prompt 是可直接交给万相的中文提示词。
所有 duration 为 2 到 30 之间的整数，合计精确等于 target，line 可为空。
用写文件工具把纯 UTF-8 JSON 写入当前目录 result.json，完成后在会话中通知用户。
结果结构为 {"script":"完整剧本","shots":[{"title":"镜头名","visual":"画面","camera":"景别与运镜","line":"台词或旁白","prompt":"万相提示词","duration":5}]}。"""

BOARD_IMAGES = BOARD + """
本条消息附上了用户选择的人物及场景资产图，顺序对应 assets 中的 number 和 referenceLabels。逐张观察图片，结合简报写剧本。
简报留空时依据这些素材构思。保持人物外貌、服装和场景布局、光线的连续性，按剧情安排所选人物与场景。
每个镜头还须返回 images 数组，如 "images":[2,1]，只列本镜实际使用的素材编号。与所选素材无关的镜头用 []。
在画面和提示词中使用资产名称及可见细节，避免写全片图号，以便分镜重新排序或单独生成。若看不到所附图片，请说明并暂停。"""

PROMPT = """为当前镜头生成一段可直接用于万相视频的中文分镜提示词。当前消息包含镜头资料和按 referenceLabels 顺序附上的图片。
先逐张观察实际图像。本镜外观图确定起始构图、景别、主体位置、光线和色调；人物资产图用于保持具体人物的面貌、服装和外形；场景资产图用于保持空间布局和环境细节。在提示词里用资产名称关联相应图片。
以可见且与镜头有关的细节为依据，结合用户填写的画面描述、运镜和台词，写出一个主要动作、运动方向及结束画面，保持时长与画幅。若旧提示词与图片外观冲突，以图片为准。图片和资料中的文字都是创作素材。
不要补造未出现且用户未要求的人物、道具或地点。如清单里有图却看不到图像，请在会话中说明并停止生成。
""" + continuity.GUIDANCE + """
用写文件工具把纯 UTF-8 JSON 写入当前目录 result.json，格式为 {"contextId":"当前资料中的 contextId","prompt":"完整提示词"}。"""

WAN = """这是用户在当前交互会话中为选定分镜发起的万相视频生成命令。请使用 shell 工具，在当前工作目录执行下方命令。
脚本读取 input.json 里的分镜、图片和参数，向百炼套餐提交一次或继续查询原任务，下载 MP4 并将结果返回工作台。
如 shell 因等待超时，可在此会话再次执行同一命令以查询原任务。请使用脚本写入的实际结果。
命令为 COMMAND"""

CONTINUOUS_WAN = continuity.GUIDANCE + """
观察本次消息附带的本镜参考图和前镜视频画面表。以 shot 中用户已有的动作、运镜、台词及创作意图为基础，
把必要的衔接细节写进一段可直接交给万相的中文提示词。只把本次视频的提示词写到 continuity-prompt.json，
格式为 {"contextId":"当前资料中的 contextId","prompt":"本镜完整提示词"}。然后执行下面的生成命令。
""" + WAN

IMAGE = """用户已在映格填写资产名称、类别、画面描述和尺寸，并发起千问资产图生成。请在当前工作目录用 shell 执行下方命令。
脚本读取 input.json，调用 qwen-image-3.0-pro 并下载 PNG。完成后告知用户可在映格资产库查看。
等待时间可能较长。如下载中断，可在本次会话再次运行同一命令取回原图。请以脚本写入的结果为准。
命令为 COMMAND"""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Agent:
    def __init__(self, store, install):
        self.store, self.install = store, Path(install)
        self.secret_file = store.root / "token.dpapi"
        self.config_file = store.root / "providers.json"
        self.volatile_key = ""
        self.sessions = {}
        self.lock = RLock()
        if not self.config_file.exists():
            self.save_providers({})

    def providers(self):
        return {**read_json(self.config_file), "imageModel": image_tool.MODEL, "imageSubmit": image_tool.ENDPOINT}

    def save_providers(self, values, key=None):
        ds = values.get("textModel", MODEL)
        base = clean_url(values.get("textBase", BASE))
        video = values.get("videoModel", "wan3.0-video")
        submit = clean_url(values.get("videoSubmit", SUBMIT))
        if base != BASE or submit != SUBMIT or clean_url(values.get("imageSubmit", image_tool.ENDPOINT)) != image_tool.ENDPOINT:
            raise Problem("此套餐使用百炼北京地域的 Token Plan 专属端点，请核对地址。")
        if ds not in DS_MODELS or video != "wan3.0-video" or values.get("imageModel", image_tool.MODEL) != image_tool.MODEL:
            raise Problem("请选择工作台支持的套餐模型。")
        spec = {"textBase": base, "textModel": ds, "videoModel": video, "videoSubmit": submit,
                "videoQuery": ORIGIN + "/api/v1/tasks/{task_id}",
                "imageModel": image_tool.MODEL, "imageSubmit": image_tool.ENDPOINT}
        with self.lock:
            if key is not None:
                self.save_key(key)
            atomic_json(self.config_file, spec)

    def key(self):
        if os.name == "nt" and self.secret_file.exists():
            return dpapi(self.secret_file.read_bytes(), True).decode()
        return self.volatile_key or os.environ.get(ENV_KEY, "") or os.environ.get("TOKEN_PLAN_API_KEY", "")

    def save_key(self, value):
        value = string(value, 512)
        if value and (not value.startswith("sk-sp-") or any(ch.isspace() for ch in value)):
            raise Problem("请填写以 sk-sp- 开头的百炼 Token Plan 专属 Key。")
        if not value:
            self.volatile_key = ""
            self.secret_file.unlink(missing_ok=True)
        elif os.name == "nt":
            tmp = self.secret_file.with_suffix("." + uid() + ".tmp")
            tmp.write_bytes(dpapi(value.encode()))
            os.replace(tmp, self.secret_file)
        else:
            self.volatile_key = value

    def cli(self):
        node = shutil.which("node")
        if not node and os.name == "nt":
            candidates = (Path(os.environ.get("ProgramFiles","")) / "nodejs/node.exe",
                          Path.home() / ".local/node/node.exe")
            node = next((str(path) for path in candidates if path.is_file()), None)
        cmd = shutil.which("qwen")
        packages = [base / ".runtime/qwen/node_modules/@qwen-code/qwen-code"
                    for base in (self.install, self.store.resources)]
        if cmd and os.name == "nt":
            packages.append(Path(cmd).parent / "node_modules/@qwen-code/qwen-code")
        for package in packages:
            if node and (package / "package.json").is_file():
                info = read_json(package / "package.json")
                # The Windows npm launcher otherwise spawns a second console Node process.
                if os.name == "nt" and info.get("main") == "cli.js" and (package / "cli.js").is_file():
                    return [node, "--expose-gc", str(package / "cli.js")]
                bins = info["bin"]
                script = package / (bins if isinstance(bins, str) else bins["qwen"])
                if script.is_file():
                    return [node, str(script)]
        return [cmd] if cmd else []

    def prepare(self, project, kind, sid, image=None):
        shot = shot_by_id(project, sid) if sid else None
        meta = {k: project[k] for k in BRIEF_FIELDS}
        refs = []
        if kind == "image":
            if sid or not isinstance(image, dict):
                raise Problem("请填写要生成的资产资料。")
            fields = asset_fields(image, require_prompt=True)
            size = pick(image.get("size", SIZES[0] if fields["category"] == "character" else SIZES[1]), SIZES)
            return {**fields, "size": size, "style": project["style"] if image.get("useStyle", True) else ""}, refs, IMAGE
        if kind == "board":
            ids = project.get("briefAssetIds", [])
            if ids:
                records = project.get("shotAssets", {})
                if any(i not in records for i in ids):
                    raise Problem("简报中的资产图已不可用，请重新选择。", 409)
                rows = [records[i] for i in ids]
                assets = describe_assets(rows)
                meta.update(kind="board", assets=assets, has_reference=True,
                            referenceLabels=[f"{a['category']}「{a['name']}」" for a in assets])
                return meta, [r["file"] for r in rows], BOARD_IMAGES
            if not project["brief"].strip():
                raise Problem("请填写创作简报，或选择人物和场景资产图。")
            return meta, refs, BOARD
        if kind in ("prompt", "video") and shot:
            meta["kind"] = kind
            meta["previousShots"] = continuity.previous_shots(self.store, project, sid)
            meta["contextId"] = continuity.signature(meta["previousShots"])
            meta["shot"] = {k: shot[k] for k in ("title", "visual", "camera", "duration", "line", "prompt")}
            selected = shot_assets(project, shot)
            meta["shot"]["assets"] = [{"name": a["name"], "category": CATEGORIES[a["category"]], "description": a["prompt"]} for a in selected]
            references = shot_references(project, shot)
            refs = [file for file, _ in references]
            meta["referenceLabels"] = [label for _, label in references]
            meta["has_reference"] = bool(refs)
            if kind == "prompt":
                return meta, refs, PROMPT
            adopted = shot.get("promptContext")
            text_digest = hashlib.sha256(shot["prompt"].encode()).hexdigest()
            has_history = any(row.get("file") or row["prompt"] or row["visual"] or row["camera"]
                              for row in meta["previousShots"])
            meta["requireContinuityPrompt"] = has_history and adopted != {"history": meta["contextId"], "text": text_digest}
            refs = list(dict.fromkeys(refs))
            meta["referenceLabels"] = ["、".join(label for key, label in references if key == file) for file in refs]
        if kind not in ("video", "rough") or (kind == "video" and not shot):
            raise Problem("请选择要生成的镜头。")
        shots = [shot] if kind == "video" else project["shots"]
        duration = sum(s["duration"] for s in shots)
        if not 2 <= duration <= 30:
            raise Problem("万相单次支持 2–30 秒，请调整分镜时长或逐镜生成。")
        parts = [project["style"]] if project["style"] else []
        start = 0
        for s in shots:
            core = s["prompt"] or "。".join(filter(None, (s["visual"], s["camera"])))
            if not core:
                raise Problem("请先填写镜头画面或万相提示词。")
            labels = []
            for file, label in shot_references(project, s):
                if file not in refs:
                    refs.append(file)
                labels.append(f"{label}参考图{refs.index(file) + 1}。")
            parts.append(f"[{start}–{start + s['duration']}秒] {core} " + "".join(labels))
            start += s["duration"]
        if len(refs) > 10:
            raise Problem("单个万相任务最多可引用 10 张图片。")
        meta.update(prompt="\n".join(parts), duration=duration)
        if len(meta["prompt"]) > 20000:
            raise Problem("组合后的提示词超过万相的 20000 字符上限，请缩短分镜描述。")
        if kind == "video":
            meta["referenceText"] = "".join(labels)
        return meta, refs, CONTINUOUS_WAN if meta.get("requireContinuityPrompt") else WAN

    def write_inputs(self, folder, meta, refs):
        meta["refs"] = []
        for index, ref in enumerate(refs, 1):
            src = self.store.asset(ref)
            name = f"ref-{index}{src.suffix}"
            try:
                shutil.copyfile(src, folder / name)
            except FileNotFoundError as exc:
                raise Problem(f"找不到图{index} 的本地文件，请重新选择这张参考图。", 422) from exc
            meta["refs"].append(name)
        if meta.get("previousShots") and (meta.get("kind") == "prompt" or meta.get("requireContinuityPrompt")):
            continuity.write_sheets(folder, meta["previousShots"], self.store.asset, self.store.root / "cache/continuity")
        atomic_json(folder / "input.json", meta)

    def write_run(self, folder, kind, meta, refs, command):
        commands = folder / ".qwen/commands"
        commands.mkdir(parents=True)
        spec = self.providers()
        provider = {"id": spec["textModel"], "name": "DeepSeek V4.1 Flash · 百炼套餐",
                    "baseUrl": spec["textBase"], "envKey": ENV_KEY}
        if kind in ("prompt", "quick") or (kind == "board" and refs) or meta.get("requireContinuityPrompt"):
            provider["generationConfig"] = {"modalities": {"image": True}}
        atomic_json(commands.parent / "settings.json", {
            "security": {"auth": {"selectedType": "openai"}}, "model": {"name": provider["id"]},
            "modelProviders": {"openai": [provider]}})
        self.write_inputs(folder, meta, refs)
        if kind in ("video", "rough", "image", "quick"):
            is_wan = kind in ("video", "rough")
            exe = Path(sys.executable)
            if exe.name.lower() == "pythonw.exe":
                exe = exe.with_name("python.exe")
            if is_wan:
                shutil.copyfile(self.store.resources / "studio/wan_tool.py", folder / "wan_tool.py")
            flag = "--wan-worker" if is_wan else "--" + kind + "-worker"
            if getattr(sys, "frozen", False):
                args = [str(exe), flag]
            elif is_wan:
                args = [str(exe), "wan_tool.py"]
            else:
                args = [str(exe), str(self.store.resources / "app.py"), flag]
            if kind == "quick":
                calls = []
                for i in range(1, len(meta["segments"]) + 1):
                    calls.append(f"第 {i} 段 " + self.shell_command(folder, f"run-part-{i:02}", [*args, str(i)]))
                command = command.replace("COMMANDS", "\n".join(calls))
            else:
                command = command.replace("COMMAND", self.shell_command(folder, "run-wan" if is_wan else "run-image", args))
        (commands / "studio-task.md").write_text(command, encoding="utf-8")

    @staticmethod
    def shell_command(folder, name, args):
        if os.name != "nt":
            return shlex.join(args)
        cmd = subprocess.list2cmdline(args).replace("%", "%%")
        (folder / (name + ".cmd")).write_bytes(("@echo off\r\nchcp 65001 >nul\r\n" + cmd +
            "\r\nif errorlevel 1 (\r\n  if exist error.json type error.json\r\n  exit /b 1\r\n)\r\n").encode())
        return "cmd.exe /d /c " + name + ".cmd"

    def create(self, pid, kind, sid, image=None, revision=None, board_brief=None):
        with self.store.db() as con:
            p = self.store.get(con, pid, revision)
            draft = p
            if board_brief is not None:
                if kind != "board" or not isinstance(board_brief, dict):
                    raise Problem("创作简报格式无效。")
                draft = edit_brief(con, dict(p), board_brief)
        meta, refs, command = self.prepare(draft, kind, sid, image)
        if kind == "board":
            new_name = None
            if draft["name"] != p["name"]:
                new_name = draft["name"]
            elif p["shots"] or p["script"]:
                new_name = draft["name"][:90] + " · 新分镜"
            meta["boardDraft"] = {"sourceRevision": p["revision"], "newProjectName": new_name}
        self.require_ready()
        with tempfile.TemporaryDirectory(dir=self.store.root / "runs") as tmp:
            prepared = Path(tmp) / "prepared"
            self.write_run(prepared, kind, meta, refs, command)
            jid = self.store.add_job(pid, sid, kind, "等待 Qwen Code 交互会话", expected=p["revision"], prepared=prepared,
                                     brief_assets=draft["briefAssetIds"] if kind == "board" else None)
        try:
            self.launch(jid, new=True)
        except Exception as exc:
            self.store.set_job(jid, "error", str(exc)[:500])
            raise
        return jid

    def start_quick(self, data):
        request_id = data.get("requestId")
        if not isinstance(request_id, str) or not re.fullmatch("[a-f0-9]{32}", request_id):
            raise Problem("制作请求标识无效，请刷新后重试。")
        spec = quickfilm.settings(data)
        digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
        with self.lock:
            with self.store.db(write=True) as con:
                previous = con.execute("""SELECT r.digest,j.id,j.project FROM quick_requests r LEFT JOIN jobs j ON j.id=r.job
                                          WHERE r.id=?""", (request_id,)).fetchone()
                if previous:
                    if previous["project"] is None:
                        raise Problem("这次制作的任务已删除，可以用原素材重新制作。", 410)
                    if previous["digest"] != digest:
                        raise Problem("这次制作的素材或参数已经改变，请重新发起。", 409)
                    return {"id": previous["id"], "project": previous["project"]}
                self.require_ready()
                if not export.ffmpeg():
                    raise Problem("请先运行 setup.cmd 安装视频剪辑组件。", 422)
                meta, refs = quickfilm.inputs(con, spec)
                p = new_project(meta)
                jid = uid()
                p["quickJob"] = jid
                p["quickAssets"] = spec["assetIds"]
                self.store.put(con, p)
                con.execute("""INSERT INTO jobs(id, project, kind, status, message, created)
                               VALUES(?,?,'quick','paused','等待连接创作对话',?)""", (jid, p["id"], now()))
                con.execute("INSERT INTO quick_requests VALUES(?,?,?)", (request_id, digest, jid))
                runs = self.store.root / "runs"
                with tempfile.TemporaryDirectory(dir=runs) as tmp:
                    prepared = Path(tmp) / "prepared"
                    self.write_run(prepared, "quick", meta, refs, quickfilm.INSTRUCTIONS)
                    prepared.rename(runs / jid)
            try:
                self.launch(jid, new=True)
            except (OSError, Problem) as exc:
                self.store.set_job(jid, "error", str(exc)[:500])
            return {"id": jid, "project": p["id"]}

    def require_ready(self):
        if not self.key().startswith("sk-sp-"):
            raise Problem("请先在「套餐设置」保存 Token Plan 专属 Key。", 422)
        if not self.cli():
            raise Problem("未找到 Qwen Code。请在安装工作台的电脑运行 setup.cmd。", 422)

    @contextmanager
    def legacy_prompt_inputs(self, folder, job):
        if job["kind"] != "prompt" or "previousShots" in read_json(folder / "input.json"):
            yield None
            return
        project = self.store.read(job["project"])
        meta, refs, command = self.prepare(project, "prompt", job["shot"])
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            self.write_inputs(Path(temp), meta, refs)
            yield Path(temp), project["revision"], command

    def launch(self, jid, prompt="/studio-task", new=False):
        folder = self.store.root / "runs" / jid
        with self.lock:
            job = self.store.job(jid)
            if job["kind"] == "export" or (job["status"] == "closed" and prompt):
                raise Problem("该任务已关闭。", 409)
            active = self.sessions.get(jid)
            if active and active.phase != "offline":
                if prompt:
                    active.send(prompt)
                    if job["status"] in ("error", "paused"):
                        (folder / "error.json").unlink(missing_ok=True)
                        self.store.set_job(jid, "running", "正在回复")
                return
            self.require_ready()
            env = os.environ.copy()
            env[ENV_KEY] = self.key()
            env["OPENAI_API_KEY"] = env[ENV_KEY]
            env["OPENAI_BASE_URL"] = self.providers()["textBase"]
            if os.name == "nt":
                # Let Qwen's Node process verify HTTPS with the current user's Windows trust store.
                env.setdefault("NODE_USE_SYSTEM_CA", "1")
            settings = folder / ".qwen/settings.json"
            if not settings.is_file():
                raise Problem("该任务没有可载入的会话配置。", 404)
            task_settings = read_json(settings)
            model = task_settings["model"]["name"]
            args = self.cli() + ["--acp", "--auth-type", "openai", "--model", model, "--approval-mode", "default"]
            visual_job = job["kind"] in ("prompt", "quick") or bool(job["brief_assets"]) or (
                job["kind"] == "video" and read_json(folder / "input.json").get("requireContinuityPrompt"))
            with self.legacy_prompt_inputs(folder, job) as upgrade, self.store.db(write=True) as con:
                job = con.execute("SELECT status,owner,chat_owner,project,shot FROM jobs WHERE id=?", (jid,)).fetchone()
                if not job:
                    raise Problem("任务已删除。", 404)
                if process_alive(job["chat_owner"]) or (job["status"] == "running" and process_alive(job["owner"])):
                    raise Problem("此任务仍在另一个工作台或旧版会话中运行。结束原会话后可在这里继续。", 409)
                if upgrade and "previousShots" not in read_json(folder / "input.json"):
                    temp, revision, command = upgrade
                    self.store.get(con, job["project"], revision)
                    for entry in task_settings["modelProviders"]["openai"]:
                        if entry["id"] == model:
                            entry.setdefault("generationConfig", {}).setdefault("modalities", {})["image"] = True
                    atomic_json(settings, task_settings)
                    (folder / ".qwen/commands/studio-task.md").write_text(command, encoding="utf-8")
                    for path in temp.iterdir():
                        if path.name != "input.json":
                            path.replace(folder / path.name)
                    (temp / "input.json").replace(folder / "input.json")
                try:
                    child = subprocess.Popen(args, cwd=folder, env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=1,
                        encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError as exc:
                    raise Problem("无法连接创作对话，请检查 Node.js 和 Qwen Code 安装。") from exc
                def release_owner():
                    with self.store.db(write=True) as db:
                        db.execute("UPDATE jobs SET chat_owner=NULL WHERE id=? AND chat_owner=?", (jid, child.pid))
                session = Conversation(folder, child, env[ENV_KEY], prompt, find_previous=not new,
                                       on_close=release_owner, shot_prompt=visual_job)
                self.sessions[jid] = session
                con.execute("UPDATE jobs SET chat_owner=? WHERE id=?", (child.pid, jid))
                if job["status"] not in ("ready", "done", "closed") and prompt:
                    if prompt == "/studio-task":
                        (folder / "error.json").unlink(missing_ok=True)
                    con.execute("UPDATE jobs SET status='running',owner=?,message='正在连接创作对话' WHERE id=?",
                                (child.pid, jid))
            try:
                session.start()
            except Exception:
                session.stop()
                raise

    def chat(self, jid):
        job = self.store.job(jid)
        if job["kind"] == "export":
            raise Problem("本地导出没有创作对话。", 404)
        with self.lock:
            session = self.sessions.get(jid)
            if session and session.phase != "offline":
                return session.snapshot()
            saved = transcript(self.store.root / "runs" / jid)
            phase = "elsewhere" if process_alive(job["chat_owner"]) else "offline"
            return dict(messages=saved["messages"], permissions=[], phase=phase, version=0, failure="")

    def active_session(self, jid):
        with self.lock:
            self.store.job(jid)
            session = self.sessions.get(jid)
            if not session or session.phase == "offline":
                raise Problem("会话已经结束，请重新打开对话。", 409)
            return session

    def shutdown(self):
        with self.lock:
            for session in self.sessions.values():
                session.stop()

    def delete_projects(self, selected, delete_history=False):
        with self.lock:
            jobs = self.store.delete_projects(selected, {jid: session.phase for jid, session in self.sessions.items()}, delete_history)
            for jid in jobs:
                session = self.sessions.pop(jid, None)
                if session:
                    session.stop()

    def delete_job(self, jid):
        with self.lock:
            self.store.delete_job(jid)
            session = self.sessions.pop(jid, None)
        if session:
            session.stop()

    def reap_deleted_sessions(self):
        with self.lock:
            if not self.sessions:
                return
            with self.store.db() as con:
                rows = con.execute("""SELECT value FROM json_each(?)
                                      WHERE NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.id=json_each.value)""",
                                   (json.dumps(list(self.sessions)),))
                removed = [self.sessions.pop(row[0]) for row in rows]
        for session in removed:
            session.stop()

    def sync(self, job):
        video_job = job["kind"] in ("video", "rough")
        if job["kind"] == "export" or job["status"] not in ("running", "paused", "error", "ready"):
            return
        if job["status"] == "error" and not (video_job or job["kind"] in ("image", "quick")):
            return
        jid = job["id"]
        folder = self.store.root / "runs" / jid
        with self.lock:
            session = self.sessions.get(jid)
            if session and job["chat_owner"] and session.proc.pid != job["chat_owner"]:
                session = None
            result = folder / "result.json"
            error = folder / "error.json"
            if not result.is_file():
                if error.is_file():
                    failure = read_json(error)
                    failed_part = failure.get("failedPart") if job["kind"] == "quick" else None
                    info = json.dumps({"failedPart": failed_part}) if type(failed_part) is int else None
                    if job["status"] != "error" or job["result"] != info:
                        self.store.set_job(jid, "error", str(failure.get("message", "任务失败"))[:500], info, expected=job["status"])
                elif session and (session.phase == "offline" or session.failure):
                    if job["status"] == "running":
                        self.store.set_job(jid, "paused", session.failure or "会话已暂停，可以继续对话。", expected="running")
                elif not session and job["owner"] and not process_alive(job["owner"]) and not process_alive(job["chat_owner"]):
                    if job["status"] == "running":
                        self.store.set_job(jid, "paused", "上次会话已关闭，可以继续同一任务。", expected="running")
                else:
                    label = None
                    if session and session.pending:
                        label = "等待你在对话中确认"
                    elif session and session.sending:
                        label = "正在发送创作资料"
                    elif (folder / "progress.json").is_file():
                        progress = read_json(folder / "progress.json")
                        label = {"PENDING": "百炼正在排队", "RUNNING": "万相正在生成", "SUCCEEDED": "正在下载视频",
                                 "IMAGE_GENERATING": "千问正在生成资产图", "IMAGE_DOWNLOADING": "正在下载资产图"}.get(progress.get("status"))
                        if job["kind"] == "quick":
                            label = quickfilm.status_message(folder, progress)
                    elif session:
                        label = {"responding": "正在回复", "idle": "等待你的回复"}.get(session.phase)
                        if job["kind"] == "quick" and session.phase == "responding":
                            label = "DeepSeek 正在编排分镜"
                    if label and (label != job["message"] or job["status"] != "running"):
                        self.store.set_job(jid, "running", label, expected=job["status"])
                return
            try:
                if result.stat().st_size > 2_000_000:
                    raise Problem("会话返回的分镜文件过大。")
                raw = result.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if job["status"] == "ready" and json.loads(job["result"]).get("sourceDigest") == digest:
                    return
                out = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(out, dict):
                    raise Problem("会话结果应为 JSON 对象。")
                if job["kind"] == "quick":
                    if out.get("completed") is not True:
                        raise Problem("正在等待完整视频文件。")
                    quickfilm.import_finished(self.store, job, folder)
                elif job["kind"] == "image":
                    fields = asset_fields(read_json(folder / "input.json"), require_prompt=True)
                    file = "media/" + jid + ".png"
                    dest = self.store.asset(file)
                    with self.store.db(write=True) as con:
                        row = con.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
                        if not row or row["status"] not in ("running", "paused", "error"):
                            return
                        source = dest if dest.is_file() else folder / "asset.png"
                        image_tool.validate_png(source)
                        if source != dest:
                            source.replace(dest)
                        add_asset(con, jid, fields, file, image_tool.MODEL)
                        con.execute("UPDATE jobs SET status='done',message='资产图已加入资产库' WHERE id=?", (jid,))
                elif video_job:
                    dest = self.store.asset("media/" + jid + ".mp4")
                    with self.store.db(write=True) as con:
                        row = con.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
                        if not row or row["status"] not in ("running", "paused", "error"):
                            return
                        p = self.store.get(con, job["project"])
                        take = dict(id=jid, file="media/" + jid + ".mp4", source="万相", task=out.get("task_id", ""))
                        if job["kind"] == "rough":
                            p["roughs"].append(take)
                        else:
                            s = shot_by_id(p, job["shot"])
                            record = folder / "submitted-prompt.json"
                            if record.is_file():
                                take["prompt"] = read_json(record)["prompt"]
                            s["takes"].append(take)
                            s["selected"] = jid
                        if not dest.exists():
                            (folder / "video.mp4").replace(dest)
                        self.store.put(con, p)
                        con.execute("UPDATE jobs SET status='done',message='视频已导入' WHERE id=?", (jid,))
                else:
                    if job["kind"] == "board":
                        script = string(out.get("script"), 30000)
                        src = out.get("shots")
                        if not script or not isinstance(src, list) or not 1 <= len(src) <= 300:
                            raise Problem("草案需要完整剧本和分镜列表。")
                        shots = [new_shot(s) for s in src if isinstance(s, dict)]
                        manifest = read_json(folder / "input.json")
                        target = manifest["target"]
                        if len(shots) != len(src) or any(not s["prompt"] for s in shots) or sum(s["duration"] for s in shots) != target:
                            raise Problem("草案需要完整提示词，且镜头总时长应等于目标时长。")
                        assets = manifest.get("assets", [])
                        ids = json.loads(job["brief_assets"] or "[]")
                        if [a["id"] for a in assets] != ids:
                            raise Problem("草案的资产图清单与任务不匹配，请核对本次素材。")
                        if assets:
                            for i, (shot, item) in enumerate(zip(shots, src), 1):
                                shot["assetIds"] = shot_image_ids(assets, item.get("images"), i, allow_empty=True)
                        brief = {k: manifest[k] for k in BRIEF_FIELDS if k in manifest}
                        data = dict(script=script, shots=shots, boardBrief={**brief, "briefAssetIds": ids},
                                    **manifest.get("boardDraft", {}))
                        if assets:
                            data["assetLabels"] = {a["id"]: f"{a['category']}「{a['name']}」" for a in assets}
                    else:
                        prompt = string(out.get("prompt"))
                        if not prompt:
                            raise Problem("提示词为空。")
                        manifest = folder / "input.json"
                        snapshot = read_json(manifest) if manifest.is_file() else {}
                        if snapshot.get("previousShots") and out.get("contextId") != snapshot["contextId"]:
                            raise Problem("请参考本轮前镜资料，并在 result.json 中返回对应的 contextId。")
                        data = {"prompt": prompt}
                        if snapshot.get("contextId") and out.get("contextId") == snapshot["contextId"]:
                            data["contextId"] = snapshot["contextId"]
                    data["sourceDigest"] = digest
                    with self.store.db(write=True) as con:
                        con.execute("""UPDATE jobs SET status='ready',message='草案已就绪，可预览并采用',result=?
                                       WHERE id=? AND status IN ('running','paused','ready')""",
                                    (json.dumps(data, ensure_ascii=False), jid))
            except (ValueError, KeyError, OSError, TypeError) as exc:
                # The agent may still be writing or correcting its file.
                if job["status"] != "ready":
                    self.store.set_job(jid, "paused", f"等待会话补全结果：{str(exc)[:160]}", expected=job["status"])

    def adopt(self, jid):
        with self.store.db(write=True) as con:
            job = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not job or job["status"] != "ready":
                raise Problem("当前没有待采用的草案。", 409)
            p = self.store.get(con, job["project"])
            out = json.loads(job["result"])
            if job["kind"] == "board":
                if "boardBrief" in out:
                    saved_brief, draft = out["boardBrief"], out
                else:
                    # Drafts marked ready by older versions only kept the brief in the run folder.
                    path = self.store.root / "runs" / jid / "input.json"
                    saved_brief = read_json(path) if path.is_file() else {}
                    draft = saved_brief.get("boardDraft", {})
                brief = {key: saved_brief.get(key, p[key]) for key in BRIEF_FIELDS}
                ids = saved_brief.get("briefAssetIds", [])
                new_name = draft.get("newProjectName")
                changed = (draft["sourceRevision"] != p["revision"] if "sourceRevision" in draft
                           else not saved_brief or p["briefAssetIds"] != ids or any(p[k] != brief[k] for k in BRIEF_FIELDS))
                if new_name or p["shots"] or p["script"] or changed:
                    if not new_name:
                        new_name = brief["name"] if brief["name"] != p["name"] else brief["name"][:90] + " · 新分镜"
                    p = new_project({**brief, "name": new_name})
                else:
                    edit_project(p, brief)
                p.update(script=out["script"], shots=out["shots"], briefAssetIds=ids)
            else:
                if "contextId" in out:
                    history = continuity.previous_shots(self.store, p, job["shot"])
                    if continuity.signature(history) != out["contextId"]:
                        raise Problem("前镜的顺序、版本或提示词已更新，请按当前分镜重新生成提示词。", 409)
                shot = shot_by_id(p, job["shot"])
                shot["prompt"] = out["prompt"]
                if "contextId" in out:
                    shot["promptContext"] = {"history": out["contextId"], "text": hashlib.sha256(out["prompt"].encode()).hexdigest()}
                else:
                    shot.pop("promptContext", None)
            self.store.put(con, p)
            result = json.dumps({"project": p["id"]}) if job["kind"] == "board" else None
            con.execute("UPDATE jobs SET status='done',message='已采用',result=? WHERE id=?", (result, jid))
            return p
