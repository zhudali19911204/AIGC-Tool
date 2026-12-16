import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from threading import RLock, Thread

from .chat import Conversation, transcript
from .assets import (CATEGORIES, CHARACTER_DIRECTIONS, DEFAULT_SIZES, SIZES, CharacterPromptProblem,
                     add_asset, asset_fields, board_shot_assets, character_voice, describe_assets, prompt_characters)
from . import audio_tool, autocut, blocking, continuity, export, image_tool, quickfilm, recordings, reference_files, scene_grid, segment_insert, segments, shot_optimization, staging, voice_profiles, wan_cast
from .store import BRIEF_FIELDS, Problem, edit_brief, edit_project, new_project, new_shot, now, pick, process_alive, selected_assets, shot_assets, shot_by_id, string, uid
from .vision import INLINE_IMAGES, shot_references, write_board_sheets
from .wan_tool import DEFAULT_VIDEO_MODEL, VIDEO_MODELS, ORIGIN, SUBMIT, atomic_json, model_id, model_spec, prompt_name_issue


MODEL = "deepseek-v4.1-flash"
ENV_KEY = "BAILIAN_TOKEN_PLAN_API_KEY"
DS_MODELS = (MODEL, "deepseek-v4.1-flash-1017", "deepseek-v4.1-flash-1214")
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
各分镜 duration 为片段时长内的正整数，合计精确等于 target，line 可为空。
用写文件工具把纯 UTF-8 JSON 写入当前目录 result.json，完成后在会话中通知用户。
结果结构为 {"script":"完整剧本","shots":[{"title":"镜头名","visual":"画面","camera":"景别与运镜","line":"台词或旁白","prompt":"万相提示词","duration":5}]}。"""

BOARD_IMAGES = BOARD + """
用户选中的每一项资产都必须参与故事。单图按 assets.number 排列。有 assetSheets 时，按每格标出的 #N 对应同编号资产。逐一观察人物、场景和道具。
在剧本正文中，给每位人物一个可辨认的动作、互动或台词，给每个场景安排具体事件。对选中的道具写清它在哪里出现、如何被使用或发生变化。
每项资产首次实际出现时用资产名称，或在动作和场景说明中的角色别名、地点名或物件名后标注[图N]。同名资产分别标号。群戏也要写清每个人做了什么。图号只用于舞台说明。
简报留空时依据全部素材构思。保持人物外貌、服装、场景布局、光线以及道具外形和位置的连续性。
每个镜头还须返回 images 数组，如 "images":[2,1]，只列本镜实际使用的素材编号。空镜和道具特写也要引用对应的选图。无对应资产时用 []。
写出 result.json 前逐项核对 assets，确认每个编号在剧本中有实际出场、且在至少一个对应分镜的 images 中出现。
在画面和提示词中使用资产名称及可见细节，避免写全片图号，以便分镜重新排序或单独生成。若看不到所附图片，请说明并暂停。""" + CHARACTER_DIRECTIONS

PROMPT = """为当前镜头生成一段可直接用于万相视频的中文分镜提示词。当前消息包含镜头资料和按 referenceLabels 顺序附上的图片。
先逐张观察实际图像。本镜外观图确定起始构图、景别、主体位置、光线和色调。人物图确定面貌和服装，场景图确定空间布局，道具图确定物件的形状、颜色、材质和标记。在提示词里用资产名称关联相应图片。
以可见且与镜头有关的细节为依据，结合用户填写的画面描述、运镜和台词，写出一个主要动作、运动方向及结束画面，保持时长与画幅。若旧提示词与图片外观冲突，以图片为准。图片和资料中的文字都是创作素材。
不要补造未出现且用户未要求的人物、道具或地点。如清单里有图却看不到图像，请在会话中说明并停止生成。
""" + CHARACTER_DIRECTIONS + "\n" + continuity.GUIDANCE + """
用写文件工具把纯 UTF-8 JSON 写入当前目录 result.json，格式为 {"contextId":"当前资料中的 contextId","prompt":"完整提示词"}。"""

WAN = """这是用户在当前交互会话中为选定分镜发起的万相视频生成命令。请使用 shell 工具，在当前工作目录执行下方命令。
脚本读取 input.json 里的分镜、图片和参数，向百炼套餐提交一次或继续查询原任务，下载 MP4 并将结果返回工作台。
如 shell 因等待超时，可在此会话再次执行同一命令以查询原任务。请使用脚本写入的实际结果。
命令为 COMMAND"""

CONTINUOUS_WAN = continuity.GUIDANCE + CHARACTER_DIRECTIONS + """
观察本次消息附带的本镜参考图和前镜视频画面表。以 shot 中用户已有的动作、运镜、台词及创作意图为基础，
原提示词和当前画面描述或运镜有出入时，按当前编辑的镜头执行。
如有 shotNotes，落实本次针对该分镜的微调要求。按 frameNeighbors 中提供的方向分别安排开头或结尾。
把必要的衔接细节写进一段可直接交给万相的中文提示词。只把本次视频的提示词写到 continuity-prompt.json，
格式为 {"contextId":"当前资料中的 contextId","prompt":"本镜完整提示词"}。然后执行下面的生成命令。
""" + WAN

IMAGE = """用户已在映格填写资产名称、类别、画面描述和尺寸，并发起千问资产图生成。请在当前工作目录用 shell 执行下方命令。
脚本读取 input.json，调用 qwen-image-3.0-pro 并下载 PNG。完成后告知用户可在映格资产库查看。
等待时间可能较长。如下载中断，可在本次会话再次运行同一命令取回原图。请以脚本写入的结果为准。
命令为 COMMAND"""

SPEECH = """用户已在映格确认本镜头的台词和音色。请在当前工作目录用 shell 执行下方命令。
脚本从 input.json 读取原文与音色，通过百炼套餐生成配音并下载 WAV。保留用户的原文。
如下载中断，可再次执行同一命令取回已生成的音频。完成后告知用户回到镜头详情试听。
命令为 COMMAND"""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Agent:
    def __init__(self, store, install):
        self.store, self.install = store, Path(install)
        self.secret_file = store.root / "token.dpapi"
        self.music_secret_file = store.root / "tokenhub.dpapi"
        self.upload_secret_file = store.root / "media-upload.dpapi"
        self.config_file = store.root / "providers.json"
        self.volatile_key = ""
        self.volatile_music_key = ""
        self.volatile_upload_key = ""
        self.sessions = {}
        self.cut_result_stamps = {}
        self.voice_secret = secrets.token_bytes(32)
        self.voice_port = None
        self.next_reference_cleanup = 0
        self.reference_cleanup_thread = None
        self.lock = RLock()
        if not self.config_file.exists():
            self.save_providers({})

    def providers(self):
        return {"autoApproveTools": False, **read_json(self.config_file), "videoModels": VIDEO_MODELS, "imageModel": image_tool.MODEL, "imageSubmit": image_tool.ENDPOINT,
                "speechModel": audio_tool.SPEECH_MODEL, "speechVoices": audio_tool.VOICES, "musicModel": audio_tool.MUSIC_MODEL}

    def voice_token(self, jid):
        return hmac.digest(self.voice_secret, jid.encode(), "sha256").hex()

    def save_providers(self, values, key=None, music_key=None, upload_key=None):
        ds = values.get("textModel", MODEL)
        base = clean_url(values.get("textBase", BASE))
        video = values.get("videoModel", DEFAULT_VIDEO_MODEL)
        submit = clean_url(values.get("videoSubmit", SUBMIT))
        auto_approve_tools = values.get("autoApproveTools", False)
        if not isinstance(auto_approve_tools, bool):
            raise Problem("请选择是否自动审批工具操作。")
        if base != BASE or submit != SUBMIT or clean_url(values.get("imageSubmit", image_tool.ENDPOINT)) != image_tool.ENDPOINT:
            raise Problem("此套餐使用百炼北京地域的 Token Plan 专属端点，请核对地址。")
        if ds not in DS_MODELS or not isinstance(video, str) or video not in VIDEO_MODELS or values.get("imageModel", image_tool.MODEL) != image_tool.MODEL:
            raise Problem("请选择工作台支持的套餐模型。")
        spec = {"textBase": base, "textModel": ds, "videoModel": video, "videoSubmit": submit, "autoApproveTools": auto_approve_tools,
                "videoQuery": ORIGIN + "/api/v1/tasks/{task_id}",
                "imageModel": image_tool.MODEL, "imageSubmit": image_tool.ENDPOINT}
        with self.lock:
            if upload_key is not None:
                upload_key = string(upload_key, 2048)
                if upload_key and (not upload_key.startswith("sk-") or upload_key.startswith("sk-sp-")
                                   or any(ch.isspace() for ch in upload_key)):
                    raise Problem("请填写北京地域的常规百炼 API Key，用于音色复刻。")
            if music_key is not None:
                music_key = string(music_key, 2048)
                if music_key.startswith("sk-sp-") or any(ch.isspace() for ch in music_key):
                    raise Problem("配乐需要腾讯云 TokenHub API Key，请核对密钥来源。")
            if key is not None:
                self.save_key(key)
            if music_key is not None:
                self.volatile_music_key = self.store_secret(self.music_secret_file, music_key)
            if upload_key is not None:
                self.volatile_upload_key = self.store_secret(self.upload_secret_file, upload_key)
            atomic_json(self.config_file, spec)
            for session in self.sessions.values():
                if session.phase != "offline":
                    session.set_auto_approve_tools(auto_approve_tools)

    def key(self):
        if os.name == "nt" and self.secret_file.exists():
            return dpapi(self.secret_file.read_bytes(), True).decode()
        return self.volatile_key or os.environ.get(ENV_KEY, "") or os.environ.get("TOKEN_PLAN_API_KEY", "")

    def music_key(self):
        if os.name == "nt" and self.music_secret_file.exists():
            return dpapi(self.music_secret_file.read_bytes(), True).decode()
        return self.volatile_music_key or os.environ.get(audio_tool.MUSIC_ENV, "")

    def upload_key(self):
        if os.name == "nt" and self.upload_secret_file.exists():
            return dpapi(self.upload_secret_file.read_bytes(), True).decode()
        return self.volatile_upload_key or os.environ.get(recordings.UPLOAD_ENV, "")

    def save_key(self, value):
        value = string(value, 512)
        if value and (not value.startswith("sk-sp-") or any(ch.isspace() for ch in value)):
            raise Problem("请填写以 sk-sp- 开头的百炼 Token Plan 专属 Key。")
        self.volatile_key = self.store_secret(self.secret_file, value)

    @staticmethod
    def store_secret(path, value):
        if not value:
            path.unlink(missing_ok=True)
        elif os.name == "nt":
            tmp = path.with_suffix("." + uid() + ".tmp")
            tmp.write_bytes(dpapi(value.encode()))
            os.replace(tmp, path)
        else:
            return value
        return ""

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

    def selected_video_model(self, override=None):
        value = self.providers()["videoModel"] if override is None else override
        if not isinstance(value, str) or value not in VIDEO_MODELS:
            raise Problem("视频模型不可用，请选择 Wan 3.0 或 HappyWan。")
        return value

    def prepare(self, project, kind, sid, image=None, match_frames=None, optimization=None, shot_notes=None, video_model=None):
        model = self.selected_video_model(video_model) if kind in ("board", "video", "segment", "rough") else None
        meta, refs, command = self._prepare(project, kind, sid, image, match_frames, optimization, shot_notes, model)
        if kind in ("video", "segment", "rough", "prompt", "optimize", "optimize_segment"):
            shots = staging.targets(project, kind, sid)
            if kind == "video" and meta.get("timelineDuration") == 1:
                shots = [{**shots[0], "duration": meta["duration"]}]
            if blocking.configure(project, shots, refs, meta, kind):
                command = blocking.WAN_TASK + WAN if meta.get("blockingTimeline") else blocking.GUIDANCE + "\n" + command
            elif kind in ("video", "segment", "rough"):
                direction = staging.directions(project, shots)
                if direction:
                    meta["sceneDirection"] = direction
        return meta, refs, command

    def _prepare(self, project, kind, sid, image, match_frames, optimization, shot_notes, model):
        shot = shot_by_id(project, sid) if sid else None
        meta = {k: project[k] for k in BRIEF_FIELDS}
        if model:
            meta["videoModel"] = model
        if shot_notes is not None:
            notes = string(shot_notes, 2000)
            if notes:
                meta["shotNotes"] = notes
        refs = []
        if kind == "image":
            if sid or not isinstance(image, dict):
                raise Problem("请填写要生成的资产资料。")
            fields = asset_fields(image, require_prompt=True)
            size = pick(image.get("size", DEFAULT_SIZES[fields["category"]]), SIZES)
            return {**fields, "size": size, "style": project["style"] if image.get("useStyle", True) else ""}, refs, IMAGE
        if kind == "board":
            ids = project.get("briefAssetIds", [])
            meta.update(kind="board", referenceLabels=[], has_reference=False,
                        segmentDurations=segments.budgets(project["target"], len(ids), model=model))
            plan = segments.PLAN.format(**VIDEO_MODELS[model])
            if project.get("sourceScript"):
                meta["sourceScript"] = project["sourceScript"]
            if ids:
                records = project.get("shotAssets", {})
                if any(i not in records for i in ids):
                    raise Problem("简报中的资产图已不可用，请重新选择。", 409)
                rows = [records[i] for i in ids]
                assets = describe_assets(rows)
                meta.update(kind="board", assets=assets, requireAllAssets=True, promptCharacters=prompt_characters(rows), has_reference=True,
                            referenceLabels=[f"{a['category']}「{a['name']}」" for a in assets])
                return meta, [r["file"] for r in rows], BOARD_IMAGES + "\n" + plan
            if not project["brief"].strip() and not meta.get("sourceScript"):
                raise Problem("请填写创作简报、提供剧本，或选择参考资产图。")
            return meta, refs, BOARD + "\n" + plan
        if kind == "optimize_segment":
            return shot_optimization.prepare_segment(self.store, project, sid, meta, optimization)
        if kind == "segment":
            refs = segments.prepare(self.store, project, sid, meta, match_frames)
            command = "当前任务生成整个片段，段内所有分镜共用一次视频提交。\n" + WAN
            if meta["requireContinuityPrompt"]:
                command = ("观察 previousShots、已提供的切点画面和 plannedShots，仅补充本片段开头和结尾的衔接调度。"
                           '将 {"contextId":"当前 contextId","prompt":"简短的衔接调度"} 写入 continuity-prompt.json。'
                           "工作台会保留片段完整的分镜时间表、资产和台词。\n" + command)
            return meta, refs, command
        single_video = kind == "video"
        if kind in ("prompt", "optimize", "video") and shot:
            meta["kind"] = kind
            if shot.get("packReferences") or len(shot.get("assetIds", [])) + bool(shot.get("reference")) > INLINE_IMAGES or staging.references(project, shot):
                meta["packReferences"] = True
            meta["previousShots"] = continuity.previous_shots(self.store, project, sid)
            neighbors = continuity.adjacent_versions(project, sid)
            next_head = neighbors["next"] if meta["previousShots"] else None
            if match_frames is not None:
                neighbors = continuity.check_frame_choice(neighbors, match_frames, optional_sides=True)
                next_head = neighbors.get("next")
                if neighbors:
                    meta.update(frameNeighbors=neighbors, matchFrames=True)
            elif next_head or (kind == "optimize" and any(neighbors.values())):
                meta["frameNeighbors"] = neighbors
            meta["contextId"] = continuity.shot_signature(meta["previousShots"], project, shot, next_head)
            if meta.get("matchFrames") or meta.get("shotNotes"):
                meta["contextId"] = continuity.signature([{"shot":meta["contextId"], "frames":neighbors if meta.get("matchFrames") else {},
                                                         "notes":meta.get("shotNotes", ""), "prompt":shot["prompt"]}])
            meta["shot"] = {k: shot[k] for k in ("title", "visual", "camera", "duration", "line", "prompt")}
            selected = shot_assets(project, shot)
            meta["promptCharacters"] = prompt_characters(selected)
            meta["shot"]["assets"] = [{"name": a["name"], "category": CATEGORIES[a["category"]], "description": a["prompt"]} for a in selected]
            references = shot_references(project, shot)
            refs = [file for file, _ in references]
            meta["referenceLabels"] = [label for _, label in references]
            meta["has_reference"] = bool(refs)
            if kind in ("optimize", "prompt"):
                direction = staging.directions(project, [shot])
                if direction:
                    meta["sceneDirection"] = direction
            if kind == "optimize":
                command = shot_optimization.configure(self.store, project, shot, meta, optimization)
                return meta, refs, command
            if kind == "prompt":
                return meta, refs, PROMPT
            meta["referenceSelection"] = continuity.reference_selection(project, shot)
            meta["targetTake"] = shot["selected"]
            adopted = shot.get("promptContext")
            text_digest = hashlib.sha256(shot["prompt"].encode()).hexdigest()
            has_history = any(row.get("file") or row["prompt"] or row["visual"] or row["camera"]
                              for row in meta["previousShots"])
            changed_context = isinstance(adopted, dict) and adopted.get("history") != meta["contextId"]
            if isinstance(adopted, dict) and "refineText" in adopted:
                changed_context = adopted["refineText"] == text_digest
            meta["requireContinuityPrompt"] = bool(has_history or next_head or changed_context) and adopted != {"history": meta["contextId"], "text": text_digest}
            refs = list(dict.fromkeys(refs))
            meta["referenceLabels"] = ["、".join(label for key, label in references if key == file) for file in refs]
        if (not single_video and kind != "rough") or (single_video and not shot):
            raise Problem("请选择要生成的镜头。")
        shots = [shot] if single_video else project["shots"]
        duration = sum(s["duration"] for s in shots)
        if single_video and duration == 1:
            if not export.ffmpeg():
                raise Problem("回填 1 秒分镜需要 FFmpeg，请运行 setup.cmd 安装视频剪辑组件。", 422)
            meta["timelineDuration"] = duration
            duration = 2
        profile = VIDEO_MODELS[model]
        if not 2 <= duration <= profile["maxDuration"]:
            raise Problem(f"{profile['label']} 单次支持 2–{profile['maxDuration']} 秒，请切换模型或按片段生成。")
        parts = [project["style"]] if project["style"] else []
        reference_names = {}
        pack_references = any(s.get("packReferences") or len(s.get("assetIds", [])) + bool(s.get("reference")) > INLINE_IMAGES
                              or staging.references(project, s) for s in shots)
        start = 0
        for s in shots:
            core = s["prompt"] or "。".join(filter(None, (s["visual"], s["camera"])))
            if single_video:
                core = "\n".join(dict.fromkeys(filter(None, (s["visual"], s["camera"], s["prompt"]))))
                if not core and (refs or meta.get("shotNotes")):
                    core = "依据本镜素材和创作要求完成一个连续动作。"
            if kind == "rough" and s.get("promptContext") == {"refineText": hashlib.sha256(core.encode()).hexdigest()}:
                core = f"画面描述：{s['visual']}。景别与运镜：{s['camera']}。沿用原提示词中符合上述调度的细节：{core}"
            if not core and meta.get("matchFrames"):
                core = "依据剧本和选定的衔接画面安排本镜动作。"
            if not core:
                raise Problem("请先填写镜头画面或万相提示词。")
            labels, numbers = [], {}
            for i, (file, label) in enumerate(shot_references(project, s), 1):
                if file not in refs:
                    refs.append(file)
                names = reference_names.setdefault(file, [])
                if label not in names:
                    names.append(label)
                index = refs.index(file) + 1
                numbers[str(i)] = f"图{index}"
                labels.append(f"{label}参考图{index}。")
            if pack_references or kind == "rough":
                core = segments.bind_image_numbers(core, numbers, shot_assets(project, s))
            end = duration if single_video else start + s["duration"]
            parts.append(f"[{start}–{end}秒] {core} " + "".join(labels))
            start += s["duration"]
        if len(refs) > INLINE_IMAGES:
            if not pack_references and len(refs) > profile["maxImages"] and not any(s.get("segmentModel") == "happywan" for s in shots):
                raise Problem(f"{profile['label']} 单次最多可引用 {profile['maxImages']} 张图片。")
            meta.update(kind=kind, packReferences=True, has_reference=True,
                        referenceLabels=["、".join(reference_names[file]) for file in refs])
        meta.update(prompt="\n".join(parts), duration=duration)
        if len(meta["prompt"]) > profile["maxPrompt"]:
            raise Problem(f"组合后的提示词超过 {profile['label']} 的 {profile['maxPrompt']} 字符上限，请缩短分镜描述。")
        if single_video:
            meta["referenceText"] = "".join(labels)
        if meta.get("matchFrames"):
            direction = "参照前镜尾帧安排本镜开头的动作和构图。" if neighbors.get("previous") else ""
            if neighbors.get("next"):
                direction += "参照后镜首帧安排本镜结束时的姿态和构图。"
            meta.update(requireContinuityPrompt=True, referenceText="" if refs else direction)
            instruction = ("万相将同时收到本镜全部参考图和相邻镜的衔接画面。逐张观察本镜参考图，用人物原名及外貌、"
                           "服装、场景和所选道具的外观写动作，按相邻画面安排动作起点与落点。工作台会自动写入最终图号。"
                           if refs else direction)
            command = instruction + " 保留本镜台词和运镜。\n" + CONTINUOUS_WAN
            return meta, refs, command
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
        blocking.write_guides(folder, meta)
        if meta.get("kind") in ("prompt", "optimize", "optimize_segment", "insert_segment") or meta.get("requireContinuityPrompt") or meta.get("blockingTimeline"):
            rows = [*meta.get("previousShots", []), *meta.get("versionReferences", [])]
            continuity.write_sheets(folder, rows, self.store.asset, self.store.root / "cache/continuity")
            for side, source in meta.get("frameNeighbors", {}).items():
                if source:
                    frame = continuity.cut_frame(self.store, source, side, meta["ratio"], meta["quality"])
                    shutil.copyfile(frame, folder / f"{side}-frame.jpg")
        if meta.get("kind") == "autocut":
            autocut.write_sheets(self.store, folder, meta)
        slots = INLINE_IMAGES
        if meta.get("blockingGuides") and meta.get("matchFrames"):
            slots -= sum(bool(src) for src in meta.get("frameNeighbors", {}).values())
        if len(meta["refs"]) > slots and (meta.get("kind") in ("board", "quick", "insert_segment") or meta.get("packReferences")):
            write_board_sheets(folder, meta)
        atomic_json(folder / "input.json", meta)

    def write_run(self, folder, kind, meta, refs, command):
        commands = folder / ".qwen/commands"
        commands.mkdir(parents=True)
        spec = self.providers()
        provider = {"id": spec["textModel"], "name": "DeepSeek V4.1 Flash · 百炼套餐",
                    "baseUrl": spec["textBase"], "envKey": ENV_KEY}
        if kind in ("prompt", "optimize", "optimize_segment", "insert_segment", "quick", "autocut", "scene_check") or (kind == "board" and refs) or meta.get("requireContinuityPrompt") or meta.get("blockingTimeline"):
            provider["generationConfig"] = {"modalities": {"image": True}}
        atomic_json(commands.parent / "settings.json", {
            "security": {"auth": {"selectedType": "openai"}}, "model": {"name": provider["id"]},
            "modelProviders": {"openai": [provider]}})
        self.write_inputs(folder, meta, refs)
        if kind in ("video", "segment", "rough", "image", "scene_view", "scene_grid", "quick", "speech"):
            is_wan = kind in ("video", "segment", "rough")
            if is_wan or kind == "quick":
                command = f"本次视频模型为 {model_spec(meta)['label']}（{model_id(meta)}）。按本目录 input.json 的模型和参数执行命令。\n" + command
            exe = Path(sys.executable)
            if exe.name.lower() == "pythonw.exe":
                exe = exe.with_name("python.exe")
            if is_wan:
                shutil.copyfile(self.store.resources / "studio/wan_tool.py", folder / "wan_tool.py")
            flag = "--wan-worker" if is_wan else "--" + ("image" if kind in ("scene_view","scene_grid") else kind) + "-worker"
            if getattr(sys, "frozen", False):
                args = [str(exe), flag]
            elif is_wan:
                args = [str(exe), "wan_tool.py"]
            else:
                args = [str(exe), str(self.store.resources / "app.py"), flag]
            if kind == "quick":
                calls = []
                for i in range(1, quickfilm.part_count(meta) + 1):
                    calls.append(f"第 {i} 段 " + self.shell_command(folder, f"run-part-{i:02}", [*args, str(i)]))
                command = command.replace("COMMANDS", "\n".join(calls))
            else:
                command = command.replace("COMMAND", self.shell_command(folder, "run-wan" if is_wan else "run-" + kind, args))
        (commands / "studio-task.md").write_text(command, encoding="utf-8")

    @staticmethod
    def shell_command(folder, name, args):
        if os.name != "nt":
            return shlex.join(args)
        cmd = subprocess.list2cmdline(args).replace("%", "%%")
        (folder / (name + ".cmd")).write_bytes(("@echo off\r\nchcp 65001 >nul\r\n" + cmd +
            "\r\nif errorlevel 1 (\r\n  if exist error.json type error.json\r\n  exit /b 1\r\n)\r\n").encode())
        return "cmd.exe /d /c " + name + ".cmd"

    def create(self, pid, kind, sid, image=None, revision=None, board_brief=None, audio=None, cast=None, lines=None, edit=None,
               match_frames=None, optimization=None, insertion=None, shot_notes=None, scene_options=None, *, grid_versions=None, video_model=None):
        if kind == "scene_check":
            raise Problem("机位检查已停用，请在「高级」设置本场景多机位九宫格。", 410)
        if kind == "lipsync":
            raise Problem("该类旧任务已停用。请在镜头详情生成台词配音。", 410)
        with self.store.db() as con:
            p = self.store.get(con, pid, revision)
            draft = p
            roles, changes = [], {}
            if kind == "insert_segment":
                if sid is not None or not isinstance(insertion, dict):
                    raise Problem("请选择片段插入位置和时长。")
                insert_assets = selected_assets(con, insertion.get("assetIds", []), p["shotAssets"], max_count=None)
            elif insertion is not None:
                raise Problem("插入位置仅适用于追加片段草案。")
            if optimization is not None and kind not in shot_optimization.KINDS:
                raise Problem("优化选项仅用于分镜或片段优化任务。")
            if shot_notes is not None and kind != "video":
                raise Problem("本次微调要求仅适用于生成当前分镜。")
            if match_frames is not None:
                if kind not in ("video", "segment") or not sid:
                    raise Problem("请选择要续拍的镜头或片段。")
                if kind == "segment" and (cast or lines):
                    raise Problem("首帧续拍与参考音色属于两种万相输入模式，请选择一种。")
            if cast or lines:
                if kind not in ("video", "segment", "rough") or (kind == "rough" and sid):
                    raise Problem("角色音色仅可用于本次视频生成。")
                shots = [shot_by_id(p, sid)] if kind == "video" else p["shots"]
                if kind == "segment":
                    _, shots = segments.members(p, sid)
                assets = {a["id"]: a for s in shots for a in shot_assets(p, s)}
                roles = wan_cast.selection(con, cast, assets)
                if lines is not None:
                    if not roles or not isinstance(lines, dict) or set(lines) - {s["id"] for s in shots}:
                        raise Problem("台词与本次镜头不匹配。")
                    for s in shots:
                        if s["id"] in lines:
                            line = string(lines[s["id"]], 12000)
                            if s["line"] != line:
                                s["line"] = changes[s["id"]] = line
            if board_brief is not None:
                if kind != "board" or not isinstance(board_brief, dict):
                    raise Problem("创作简报格式无效。")
                draft = edit_brief(con, dict(p), board_brief)
                if board_brief.get("useProjectScript"):
                    if not p.get("script"):
                        raise Problem("当前项目没有可拆分的剧本。")
                    draft["sourceScript"] = p["script"]
        if changes:
            staging.populate(p)
        if kind == "scene_grid":
            meta, refs = scene_grid.image_plan(p, sid, scene_options)
            command = "用户要求生成本场景的多机位九宫格。执行 COMMAND，完成后在工作台预览九宫格草案。"
        elif kind == "scene_view":
            meta, refs = staging.image_plan(p, sid, scene_options)
            command = "用户要求以原场景图补绘机位。执行 COMMAND，完成后请用户在工作台预览、确认机位图。"
        elif kind == "insert_segment":
            meta, refs, command = segment_insert.prepare(self.store, p, insertion, insert_assets, self.selected_video_model(video_model))
        elif kind == "autocut":
            if sid or not export.ffmpeg():
                raise Problem("AI 剪辑需要项目视频和 FFmpeg，请检查本机导出组件。", 422)
            meta, refs, command = autocut.prepare(p, edit), [], autocut.COMMAND
        elif kind in ("music", "speech"):
            shot = shot_by_id(p, sid) if sid is not None else None
            profile = None
            if kind == "speech" and isinstance(audio, dict) and "profileId" in audio:
                profile = voice_profiles.lookup(self.store, audio["profileId"])
            meta, refs, command = audio_tool.prepare(p, shot, kind, audio, profile), [], SPEECH
        else:
            meta, refs, command = self.prepare(draft, kind, sid, image, match_frames, optimization, shot_notes, video_model)
        if kind == "segment" and len(meta["plannedShots"]) > 1 and not export.ffmpeg():
            raise Problem("请先运行 setup.cmd 安装片段分镜剪辑组件。", 422)
        if kind == "image" and image.get("voice"):
            with self.store.db() as con:
                meta["voice"] = character_voice(con, meta["category"], image["voice"])
        if roles:
            numbers = {aid: refs.index(a["file"]) + 1 for aid, a in assets.items() if a["file"] in refs}
            meta["voiceCast"] = wan_cast.for_images(roles, numbers)
            meta["voiceLines"] = "\n".join(f"第{i}镜：{s['line']}" if len(shots)>1 else s["line"]
                                         for i, s in enumerate(shots, 1) if s["line"])
            meta["baseDubbing"] = (shots[0].get("dubbing") or {}).get("file") if kind == "video" else None
            command += "\n角色与音色已经在工作台选定。保留 input.json 中的角色和台词，直接执行上述视频命令。"
        grid_snapshot = None
        if kind in ("video", "segment", "rough"):
            targets = staging.targets(p, kind, sid)
            grid_snapshot = staging.grid_snapshot(p, targets)
            if grid_versions is not None and grid_versions != {scene: grid for _, scene, grid, _ in grid_snapshot}:
                raise Problem("预览后场景九宫格已更新，请确认当前参考图。", 409)
        if kind == "board":
            new_name = None
            if draft["name"] != p["name"]:
                new_name = draft["name"]
            elif p["shots"] or p["script"]:
                new_name = draft["name"][:90] + " · 新分镜"
            meta["boardDraft"] = {"sourceRevision": p["revision"], "newProjectName": new_name}
        if kind == "music":
            if not self.music_key():
                raise Problem("请在套餐设置中填写腾讯云 TokenHub API Key，并开通 MiniMax 音乐生成。")
        else:
            self.require_ready()
        if kind in ("music", "speech"):
            # Resume interrupted transfers and submitted jobs before creating another paid request.
            with self.store.db() as con:
                self.store.get(con, pid, p["revision"])
                last = con.execute("SELECT id,status FROM jobs WHERE project=? AND shot IS ? AND kind=? ORDER BY rowid DESC LIMIT 1",
                                   (pid, sid, kind)).fetchone()
            if last and last["status"] in ("error", "paused"):
                manifest = self.store.root / "runs" / last["id"] / "input.json"
                if manifest.is_file():
                    saved = read_json(manifest)
                    if all(saved.get(k) == v for k, v in meta.items()):
                        if kind == "music":
                            self.launch_music(last["id"])
                        else:
                            self.launch(last["id"])
                        return last["id"]
        with tempfile.TemporaryDirectory(dir=self.store.root / "runs") as tmp:
            prepared = Path(tmp) / "prepared"
            if kind == "music":
                prepared.mkdir()
                atomic_json(prepared / "input.json", meta)
            else:
                self.write_run(prepared, kind, meta, refs, command)
            message = "正在准备生成配乐" if kind == "music" else "等待 Qwen Code 交互会话"
            asset_ids = draft["briefAssetIds"] if kind == "board" else None
            if kind == "insert_segment":
                asset_ids = [a["id"] for a in insert_assets]
            jid = self.store.add_job(pid, sid, kind, message, expected=p["revision"], prepared=prepared,
                                     brief_assets=asset_ids,
                                     voice_cast=roles, line_changes=changes,
                                     segment_shots=[s["id"] for s in meta["plannedShots"]] if kind == "segment" else None,
                                     grid_snapshot=grid_snapshot)
        try:
            if kind == "music":
                self.launch_music(jid, new=True)
            else:
                self.launch(jid, new=True)
        except Exception as exc:
            self.store.set_job(jid, "error", str(exc)[:500])
            if roles or kind in ("autocut", "video", "segment", "optimize_segment", "insert_segment", "scene_grid", "scene_view"):
                return jid  # The prepared inputs are durable. The user can resume this task.
            raise
        return jid

    def launch_music(self, jid, new=False):
        key = self.music_key()
        if not key:
            raise Problem("请先在套餐设置中配置腾讯云 TokenHub API Key。")
        folder = self.store.root / "runs" / jid
        with self.store.db(write=True) as con:
            row = con.execute("SELECT kind,status,owner,project FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row or row["kind"] != "music" or row["status"] not in ("running", "paused", "error"):
                raise Problem("这条配乐任务已经结束。", 409)
            if not new and row["status"] == "running" and process_alive(row["owner"]):
                raise Problem("配乐正在生成，可以在这里查看进度。", 409)
            self.store.check_audio_job(con, row["project"], None, "music", jid)
            (folder / "error.json").unlink(missing_ok=True)
            con.execute("UPDATE jobs SET status='running',owner=?,message='正在生成整片配乐' WHERE id=?", (os.getpid(), jid))

        def finish():
            audio_tool.execute(folder, "music", key)
            try:
                self.sync(self.store.job(jid))
            except Problem as exc:
                if exc.status != 404:
                    raise
        try:
            Thread(target=finish, daemon=True).start()
        except RuntimeError as exc:
            self.store.set_job(jid, "error", "配乐任务未能启动，请继续原任务。")
            raise Problem("配乐任务未能启动。") from exc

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
                meta, refs = quickfilm.inputs(con, {**spec, "videoModel": self.selected_video_model(spec.get("videoModel"))})
                p = new_project(meta)
                jid = uid()
                p["quickJob"] = jid
                p["quickAssets"] = spec["assetIds"]
                self.store.put(con, p)
                con.execute("""INSERT INTO jobs(id, project, kind, status, message, created,voice_cast)
                               VALUES(?,?,'quick','paused','等待连接创作对话',?,?)""",
                            (jid, p["id"], now(), json.dumps(meta["voiceCast"]) if meta.get("voiceCast") else None))
                con.execute("INSERT INTO quick_requests VALUES(?,?,?)", (request_id, digest, jid))
                runs = self.store.root / "runs"
                with tempfile.TemporaryDirectory(dir=runs) as tmp:
                    prepared = Path(tmp) / "prepared"
                    self.write_run(prepared, "quick", meta, refs, quickfilm.INSTRUCTIONS + "\n" + segments.PLAN.format(**model_spec(meta)))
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
            if job["kind"] in ("lipsync", "scene_check"):
                raise Problem("这条旧任务仅支持查看历史记录。", 410)
            needs_voice_service = bool(job["voice_cast"])
            if job["kind"] == "music":
                raise Problem("配乐通过腾讯云生成，可在任务与导出查看进度。", 409)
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
            env.pop(audio_tool.MUSIC_ENV, None)
            env.pop(recordings.UPLOAD_ENV, None)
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
            visual_job = job["kind"] in ("prompt", "optimize", "optimize_segment", "insert_segment", "quick", "autocut", "scene_check") or bool(job["brief_assets"]) or (
                job["kind"] == "board" and "segmentDurations" in continuity.archived_input(folder / "input.json"))
            if job["kind"] in ("video", "segment", "rough"):
                manifest = read_json(folder / "input.json")
                visual_job = bool(manifest.get("requireContinuityPrompt") or manifest.get("blockingTimeline"))
            with self.legacy_prompt_inputs(folder, job) as upgrade, self.store.db(write=True) as con:
                job = con.execute("SELECT status,owner,chat_owner,project,shot,kind FROM jobs WHERE id=?", (jid,)).fetchone()
                if not job:
                    raise Problem("任务已删除。", 404)
                if job["kind"] == "speech" and prompt and job["status"] not in ("done", "closed"):
                    self.store.check_audio_job(con, job["project"], job["shot"], job["kind"], jid)
                if process_alive(job["chat_owner"]) or (job["status"] == "running" and process_alive(job["owner"])):
                    raise Problem("此任务仍在另一个工作台或旧版会话中运行。结束原会话后可在这里继续。", 409)
                if not new and job["kind"] == "video" and job["status"] in ("running", "paused", "error"):
                    spec = read_json(folder / "input.json")
                    if spec.get("matchFrames") and spec.get("refs") and "referenceSelection" not in spec:
                        # Older source-mode runs kept their own worker. Use their frozen files and submission ID.
                        with tempfile.TemporaryDirectory(dir=folder) as tmp:
                            worker = Path(tmp) / "wan_tool.py"
                            shutil.copyfile(self.store.resources / "studio/wan_tool.py", worker)
                            worker.replace(folder / worker.name)
                if needs_voice_service:
                    atomic_json(folder / "voice-service.json", {"port": self.voice_port, "token": self.voice_token(jid)})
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
                                       on_close=release_owner, shot_prompt=visual_job,
                                       auto_approve_tools=self.providers()["autoApproveTools"])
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
        if job["kind"] in ("export", "music"):
            raise Problem("请在任务与导出查看这条任务。", 404)
        with self.lock:
            session = self.sessions.get(jid)
            if session and session.phase != "offline":
                return session.snapshot()
            saved = transcript(self.store.root / "runs" / jid)
            phase = "elsewhere" if process_alive(job["chat_owner"]) else "offline"
            return dict(messages=saved["messages"], permissions=[], phase=phase, version=0, failure="",
                        autoApproveTools=self.providers()["autoApproveTools"])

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
                self.cut_result_stamps.pop(jid, None)
                session = self.sessions.pop(jid, None)
                if session:
                    session.stop()

    def delete_job(self, jid):
        with self.lock:
            self.store.delete_job(jid)
            self.cut_result_stamps.pop(jid, None)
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

    def cleanup_reference_files(self):
        with self.lock:
            if time.monotonic() < self.next_reference_cleanup or (self.reference_cleanup_thread and self.reference_cleanup_thread.is_alive()):
                return
            self.next_reference_cleanup = time.monotonic() + 30
            ids = reference_files.cleanup_candidates(self.store)
            if ids:
                def clean():
                    try:
                        reference_files.cleanup(self.store, ids, self.upload_key())
                    except Problem:
                        pass  # Keep the ledger and retry when this account's Key is available.
                self.reference_cleanup_thread = Thread(target=clean, daemon=True)
                self.reference_cleanup_thread.start()

    def sync(self, job):
        video_job = job["kind"] in ("video", "segment", "rough", "lipsync")
        cut = job["kind"] == "autocut"
        if job["kind"] == "export" or (job["status"] not in ("running", "paused", "error", "ready")
                                       and not (cut and job["status"] == "done")):
            return
        if job["status"] == "error" and not (cut or video_job or job["kind"] in ("image", "quick", "music", "speech", "scene_grid", "scene_view")):
            return
        jid = job["id"]
        folder = self.store.root / "runs" / jid
        with self.lock:
            session = self.sessions.get(jid)
            if session and job["chat_owner"] and session.proc.pid != job["chat_owner"]:
                session = None
            result = folder / "result.json"
            error = folder / "error.json"
            if cut:
                try:
                    stat = result.stat()
                except FileNotFoundError:
                    if job["status"] == "done":
                        return
                except OSError:
                    autocut.refresh_result(self.store, jid)
                    return
                else:
                    # Polling can skip an unchanged file. Opening, saving and exporting always read it.
                    stamp = (stat.st_mtime_ns, stat.st_size)
                    if job["status"] != "done" or self.cut_result_stamps.get(jid) != stamp:
                        if not autocut.refresh_result(self.store, jid):
                            self.cut_result_stamps[jid] = stamp
                    return
            if cut or not result.is_file():
                if job["kind"] in ("insert_segment", "optimize_segment") and job["status"] == "ready":
                    label = "优化草案" if job["kind"] == "optimize_segment" else "追加草案"
                    self.store.set_job(jid, "paused", f"等待会话写入最新的{label}。", expected="ready")
                    return
                if job["kind"] == "lipsync":
                    if job["status"] == "running" and not process_alive(job["owner"]) and not process_alive(job["chat_owner"]):
                        self.store.set_job(jid, "paused", "旧版任务已停止，可查看原对话。", expected="running")
                    return
                if error.is_file():
                    failure = read_json(error)
                    failed_part = failure.get("failedPart") if job["kind"] == "quick" else None
                    info = json.dumps({"failedPart": failed_part}) if type(failed_part) is int else None
                    message = str(failure.get("message", "任务失败"))[:500]
                    if job["status"] != "error" or job["result"] != info or job["message"] != message:
                        self.store.set_job(jid, "error", message, info, expected=job["status"])
                elif session and (session.phase == "offline" or session.failure):
                    if job["status"] == "running":
                        self.store.set_job(jid, "paused", session.failure or "会话已暂停，可以继续对话。", expected="running")
                elif not session and job["owner"] and not process_alive(job["owner"]) and not process_alive(job["chat_owner"]):
                    if job["status"] == "running":
                        message = "上次配乐任务已中断，可继续原任务。" if job["kind"] == "music" else "上次会话已关闭，可以继续同一任务。"
                        self.store.set_job(jid, "paused", message, expected="running")
                else:
                    label = None
                    if session and session.pending:
                        label = "等待你在对话中确认"
                    elif session and session.sending:
                        label = "正在发送创作资料"
                    elif (folder / "progress.json").is_file():
                        progress = read_json(folder / "progress.json")
                        label = {"PENDING": "百炼正在排队", "RUNNING": "正在生成视频", "SUCCEEDED": "正在下载视频",
                                 "IMAGE_GENERATING": "千问正在生成资产图", "IMAGE_DOWNLOADING": "正在下载资产图",
                                 "AUDIO_GENERATING": "千问正在生成配音" if job["kind"] == "speech" else "MiniMax 正在生成配乐",
                                 "AUDIO_DOWNLOADING": "正在下载音频"}.get(progress.get("status"))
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
                if job["status"] == "ready":
                    saved = json.loads(job["result"])
                    if job["kind"] in ("scene_view","scene_grid"):
                        stat = (folder / "asset.png").stat()
                        if saved.get("previewVersion") == [digest, stat.st_mtime_ns, stat.st_size]:
                            return
                    elif saved.get("sourceDigest") == digest:
                        return
                out = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(out, dict):
                    raise Problem("会话结果应为 JSON 对象。")
                if job["kind"] == "scene_check":
                    staging.apply_check(self.store, job, read_json(folder / "input.json"), out)
                elif job["kind"] in ("scene_view","scene_grid"):
                    spec = read_json(folder / "input.json")
                    path = folder / "asset.png"
                    if out.get("model") != image_tool.MODEL:
                        raise Problem("等待千问机位图生成结果。")
                    image_tool.validate_png(path)
                    stat = path.stat()
                    preview = dict(name=spec["name"], scene=spec["scene"], sceneName=spec["sceneName"],
                                   source=spec.get("source","base"), notes=spec.get("notes",""),
                                   sourceDigest=hashlib.sha256(path.read_bytes()).hexdigest(),
                                   previewVersion=[digest,stat.st_mtime_ns,stat.st_size])
                    message = "九宫格已生成，请预览后确认" if job["kind"] == "scene_grid" else "机位图已生成，请与原图对照后确认"
                    self.store.set_job(jid, "ready", message, json.dumps(preview, ensure_ascii=False), expected=job["status"])
                elif job["kind"] in ("music", "speech"):
                    audio_tool.import_result(self.store, job, folder)
                elif job["kind"] == "quick":
                    if out.get("completed") is not True:
                        raise Problem("正在等待完整视频文件。")
                    quickfilm.import_finished(self.store, job, folder)
                elif job["kind"] == "image":
                    image_spec = read_json(folder / "input.json")
                    fields = asset_fields(image_spec, require_prompt=True)
                    file = "media/" + jid + ".png"
                    dest = self.store.asset(file)
                    with self.store.db(write=True) as con:
                        row = con.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
                        if not row or row["status"] not in ("running", "paused", "error"):
                            return
                        voice = image_spec.get("voice")
                        if voice and voice_profiles.voice_name(con, voice, missing_ok=True):
                            fields["voice"] = voice
                        source = dest if dest.is_file() else folder / "asset.png"
                        image_tool.validate_png(source)
                        if source != dest:
                            source.replace(dest)
                        add_asset(con, jid, fields, file, image_tool.MODEL)
                        con.execute("UPDATE jobs SET status='done',message='资产图已加入资产库' WHERE id=?", (jid,))
                elif job["kind"] == "segment":
                    segments.import_video(self.store, job, folder, out["task_id"])
                elif video_job:
                    dest = self.store.asset("media/" + jid + ".mp4")
                    video_spec = continuity.archived_input(folder / "input.json")
                    original = folder / "video.mp4"
                    local_take = original
                    if video_spec.get("timelineDuration") == 1 and not dest.exists():
                        local_take = folder / "shot-1s.mp4"
                        segments.cut_clip(original, local_take, 0, 1, fit_one_second=True)
                    with self.store.db(write=True) as con:
                        row = con.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()
                        if not row or row["status"] not in ("running", "paused", "error"):
                            return
                        p = self.store.get(con, job["project"])
                        take = dict(id=jid, file="media/" + jid + ".mp4", source=model_spec(video_spec)["label"],
                                    videoModel=model_id(video_spec), task=out.get("task_id", ""))
                        if job["voice_cast"]:
                            spec = read_json(folder / "input.json")
                            take.update(voiceCast=json.loads(job["voice_cast"]), baseDubbing=spec.get("baseDubbing"))
                        message = "视频已导入"
                        if job["kind"] == "rough":
                            p["roughs"].append(take)
                        else:
                            s = shot_by_id(p, job["shot"])
                            record = folder / "submitted-prompt.json"
                            if record.is_file():
                                submitted = read_json(record)
                                take["prompt"] = submitted["prompt"]
                                if submitted.get("referenceLabels"):
                                    take["referenceLabels"] = submitted["referenceLabels"]
                            s["takes"].append(take)
                            if video_spec.get("matchFrames"):
                                take["frameMatch"] = {side: {k: v for k, v in src.items() if k != "file"}
                                                      for side, src in video_spec["frameNeighbors"].items() if src}
                            if "referenceSelection" in video_spec and video_spec["referenceSelection"] != continuity.reference_selection(p, s):
                                message = "本镜参考图已变更，结果已加入镜头版本，可手动选用"
                            elif "targetTake" in video_spec and not continuity.matching_take_is_current(p, s, video_spec):
                                message = "分镜或衔接设置已变更，结果已加入镜头版本，可手动选用"
                            elif job["kind"] == "lipsync":
                                ref = read_json(folder / "input.json")["recording"]
                                take.update(source="万相 · 录音对口型", lipSync=ref)
                                if (s.get("voiceReference") or {}).get("id") == ref["id"] and s["selected"] == ref["baseSelected"]:
                                    s["selected"] = jid
                                else:
                                    message = "录音或选用版本已变更，生成结果已加入镜头版本"
                            else:
                                s["selected"] = jid
                        if not dest.exists():
                            local_take.replace(dest)
                        self.store.put(con, p)
                        con.execute("UPDATE jobs SET status='done',message=? WHERE id=?", (message, jid))
                    if video_spec.get("timelineDuration") == 1:
                        original.unlink(missing_ok=True)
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
                            assignments = board_shot_assets(assets, script, src, manifest.get("requireAllAssets", False),
                                                            manifest.get("promptCharacters"), limit=model_spec(manifest)["maxImages"])
                            for shot, asset_ids in zip(shots, assignments):
                                shot["assetIds"] = asset_ids
                        if "segmentDurations" in manifest:
                            segments.assign(shots, src, manifest["segmentDurations"], model_id(manifest))
                            segments.check_images(shots, model_id(manifest))
                        brief = {k: manifest[k] for k in BRIEF_FIELDS if k in manifest}
                        data = dict(script=manifest.get("sourceScript") or script, shots=shots, boardBrief={**brief, "briefAssetIds": ids},
                                    **manifest.get("boardDraft", {}))
                        if assets:
                            data["assetLabels"] = {a["id"]: f"{a['category']}「{a['name']}」" for a in assets}
                    elif job["kind"] == "insert_segment":
                        data = segment_insert.draft(read_json(folder / "input.json"), out)
                    elif job["kind"] in shot_optimization.KINDS:
                        data = shot_optimization.draft(read_json(folder / "input.json"), out)
                    else:
                        prompt = string(out.get("prompt"))
                        if not prompt:
                            raise Problem("提示词为空。")
                        manifest = folder / "input.json"
                        snapshot = read_json(manifest) if manifest.is_file() else {}
                        if snapshot.get("previousShots") and out.get("contextId") != snapshot["contextId"]:
                            raise Problem("请参考本轮前镜资料，并在 result.json 中返回对应的 contextId。")
                        data = {"prompt": prompt}
                        if "promptCharacters" in snapshot:
                            characters = snapshot["promptCharacters"]
                            issue = prompt_name_issue(prompt, characters)
                            if issue:
                                raise CharacterPromptProblem(issue + "请用本镜的人物原名写明动作。")
                            data["promptCharacters"] = characters
                        if snapshot.get("contextId") and out.get("contextId") == snapshot["contextId"]:
                            data["contextId"] = snapshot["contextId"]
                    data["sourceDigest"] = digest
                    with self.store.db(write=True) as con:
                        con.execute("""UPDATE jobs SET status='ready',message='草案已就绪，可预览并采用',result=?
                                       WHERE id=? AND status IN ('running','paused','ready')""",
                                    (json.dumps(data, ensure_ascii=False), jid))
            except (ValueError, KeyError, OSError, TypeError) as exc:
                # The agent may still be writing or correcting its file.
                segment_board = job["kind"] == "board" and "segmentDurations" in continuity.archived_input(folder / "input.json")
                if job["status"] != "ready" or segment_board or job["kind"] in ("optimize","optimize_segment","insert_segment","scene_view","scene_grid") or isinstance(exc, CharacterPromptProblem):
                    message = f"等待会话补全结果：{str(exc)[:160]}"
                    if job["status"] != "paused" or job["message"] != message:
                        saved_draft = job["result"] if job["kind"] in ("board", "prompt", "optimize", "optimize_segment") else None
                        self.store.set_job(jid, "paused", message, result=saved_draft, expected=job["status"])

    def adopt(self, jid, source_digest=None):
        if source_digest is not None:
            self.sync(self.store.job(jid))
        existing = self.store.job(jid)
        if existing["kind"] == "scene_grid":
            return scene_grid.adopt(self.store, existing, source_digest)
        with self.store.db(write=True) as con:
            job = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if job and job["kind"] in ("insert_segment", "scene_view", "optimize_segment") and job["status"] == "done":
                if source_digest == json.loads(job["result"])["sourceDigest"]:
                    return self.store.get(con, job["project"])
                raise Problem("这条草案已经导入。", 409)
            if not job or job["status"] != "ready":
                raise Problem("当前没有待采用的草案。", 409)
            p = self.store.get(con, job["project"])
            out = json.loads(job["result"])
            imported = None
            if job["kind"] == "scene_view":
                folder = self.store.root / "runs" / jid
                spec = read_json(folder / "input.json")
                file = "media/" + jid + ".png"
                if source_digest != out["sourceDigest"]:
                    raise Problem("机位图已更新，请重新预览后确认。", 409)
                dest = self.store.asset(file)
                tmp = dest.with_suffix(".tmp")
                try:
                    shutil.copyfile(folder / "asset.png", tmp)
                    if hashlib.sha256(tmp.read_bytes()).hexdigest() != source_digest:
                        raise Problem("机位图已更新，请重新预览后确认。", 409)
                    staging.register_view(con, p, job["shot"], spec, jid, file)
                    tmp.replace(dest)
                    self.store.put(con, p)
                    con.execute("UPDATE jobs SET status='done',message='机位图已加入场景',result=? WHERE id=?",
                                (json.dumps(out, ensure_ascii=False), jid))
                finally:
                    tmp.unlink(missing_ok=True)
                return p
            elif job["kind"] == "insert_segment":
                if source_digest != out["sourceDigest"]:
                    raise Problem("追加草案已更新，请重新预览后导入。", 409)
                spec = read_json(self.store.root / "runs" / jid / "input.json")
                ids = json.loads(job["brief_assets"] or "[]")
                assets = selected_assets(con, ids, ids, max_count=None)
                number = segment_insert.apply(self.store, p, spec, out, assets)
                imported = {"segment":number, "shotIds":[s["id"] for s in out["shots"]], "sourceDigest":source_digest}
            elif job["kind"] == "board":
                if source_digest is not None and source_digest != out.get("sourceDigest"):
                    raise Problem("剧本或片段规划已更新，请重新预览后采用。", 409)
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
            elif job["kind"] in shot_optimization.KINDS:
                if source_digest != out["sourceDigest"]:
                    raise Problem("优化草案已更新，请重新预览后采用。", 409)
                current, _, _ = self.prepare(p, job["kind"], job["shot"], optimization=out["optimization"])
                if current["contextId"] != out["contextId"]:
                    raise Problem("分镜内容、顺序或参考资料已更改，请根据最新内容重新优化。", 409)
                edits = out["shots"] if job["kind"] == "optimize_segment" else [dict(id=job["shot"], **out)]
                shot_optimization.apply_changes(self.store, p, edits, current["previousShots"])
            else:
                shot = shot_by_id(p, job["shot"])
                if "contextId" in out:
                    history = continuity.previous_shots(self.store, p, job["shot"])
                    next_head = continuity.adjacent_versions(p, job["shot"])["next"] if history else None
                    if continuity.shot_signature(history, p, shot, next_head) != out["contextId"]:
                        raise Problem("前镜的顺序、版本、后镜首帧或本镜资料已更新，请按当前分镜重新生成提示词。", 409)
                if "promptCharacters" in out and out["promptCharacters"] != prompt_characters(shot_assets(p, shot)):
                    raise Problem("本镜的人物资产或名称已变更，请按当前人物重新生成提示词。", 409)
                shot["prompt"] = out["prompt"]
                if "contextId" in out:
                    shot["promptContext"] = {"history": out["contextId"], "text": hashlib.sha256(out["prompt"].encode()).hexdigest()}
                else:
                    shot.pop("promptContext", None)
            self.store.put(con, p)
            result = json.dumps({"project": p["id"]}) if job["kind"] == "board" else None
            message = "已采用"
            if job["kind"] == "optimize_segment":
                result = json.dumps({"segmentNumber":out["segmentNumber"], "sourceDigest":source_digest})
                message = f"片段 {out['segmentNumber']} 的 {len(out['shots'])} 个分镜已采用优化草案"
            if imported:
                result = json.dumps(imported)
                message = f"已导入片段 {imported['segment']} · {len(imported['shotIds'])} 个分镜"
            con.execute("UPDATE jobs SET status='done',message=?,result=? WHERE id=?", (message, result, jid))
            return p
