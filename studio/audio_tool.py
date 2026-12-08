"""Generate a shot's speech or a film's instrumental score and retain the original receipt."""
import json
import os
import re
import urllib.error
import wave
from pathlib import Path

from . import export
from .store import Problem, pick, string
from .wan_tool import ORIGIN, ApiError, atomic_json, download, ensure_job_exists, remote


SPEECH_MODEL = "qwen-audio-3.0-tts-plus"
SPEECH_URL = ORIGIN + "/api/v1/services/audio/tts/SpeechSynthesizer"
VOICES = {"longanlingxin": "龙安灵心 · 温暖女声", "longanlufeng": "龙安鲁风 · 明亮男声"}
MUSIC_MODEL = "minimax-music-v3.0"
MUSIC_URL = "https://tokenhub.tencentmaas.com/v1/wand/minimax-music/generation"
MUSIC_ENV = "TENCENT_TOKENHUB_API_KEY"


def prepare(project, shot, kind, options, profile=None):
    if not isinstance(options, dict):
        raise Problem("请填写音频生成选项。")
    if kind == "speech":
        if not shot or not shot["line"].strip():
            raise Problem("请先在镜头详情填写要朗读的角色台词或旁白。")
        previous = shot.get("dubbing") or {}
        if profile is not None:
            if profile["status"] != "ready" or profile["model"] != SPEECH_MODEL or not profile["voice_id"]:
                raise Problem("请先在「我的音色」刷新状态并选择可用的音色。", 422)
            voice = {"voice": profile["voice_id"], "profileId": profile["id"], "voiceName": profile["name"],
                     "targetModel": profile["model"]}
        else:
            voice = {"voice": pick(string(options.get("voice", next(iter(VOICES))), 250), VOICES)}
        return {"text": shot["line"], **voice,
                "previous": previous.get("file"), "previousNarration": project.get("narration"),
                "previousSource": project.get("narrationSource")}
    if shot or not project["shots"]:
        raise Problem("请为有分镜的项目生成整片配乐。")
    prompt = string(options.get("prompt"), 2000)
    if not prompt:
        raise Problem("请描述配乐的风格、情绪或乐器。")
    return {"prompt": prompt, "previous": project.get("music")}


def request_audio(folder, kind, key, spec):
    receipt = folder / "audio-receipt.json"
    if receipt.is_file():
        return json.loads(receipt.read_text("utf-8"))
    speech = kind == "speech"
    provider = "百炼" if speech else "腾讯云 TokenHub"
    if speech:
        if not key.startswith("sk-sp-"):
            raise Problem("请在套餐设置中配置百炼 Token Plan Key。")
        voice = spec["voice"]
        if spec.get("profileId"):
            if spec.get("targetModel") != SPEECH_MODEL or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,250}", voice):
                raise Problem("音色与当前语音模型不匹配，请重新选择音色。")
        else:
            pick(voice, VOICES)
        body = {"model": SPEECH_MODEL, "input": {"text": spec["text"], "voice": voice, "format": "wav", "sample_rate": 24000}}
    else:
        if not key or key.startswith("sk-sp-"):
            raise Problem("请在套餐设置中单独配置腾讯云 TokenHub API Key。")
        body = {"model": MUSIC_MODEL, "prompt": spec["prompt"], "is_instrumental": True, "output_format": "url",
                "audio_setting": {"format": "mp3", "sample_rate": 44100, "bitrate": 256000}}
    ensure_job_exists(folder)
    claim = folder / "audio-submitted"
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        raise Problem(f"上次请求还没有取得音频地址，请先在{provider}核对生成记录，避免重复计费。") from None
    try:
        reply = remote(SPEECH_URL if speech else MUSIC_URL, key, body, asynchronous=False, timeout=600, provider=provider)
    except ApiError as exc:
        if exc.status in (400, 401, 403, 404, 413, 422, 429):
            claim.unlink(missing_ok=True)
        if speech and spec.get("profileId") and exc.status in (400, 403, 404) and re.search(r"voice|音色", str(exc), re.I):
            raise Problem("百炼套餐无法使用所选音色，请确认套餐 Key 与创建音色的常规 Key 属于同一北京账号和业务空间。") from None
        raise
    except (TimeoutError, ConnectionError, urllib.error.URLError) as exc:
        raise Problem(f"与{provider}的连接中断，未取得音频地址；请先在平台核对本次请求。") from exc
    status = reply.get("base_resp") or {}
    if reply.get("code") or status.get("status_code", 0) != 0:
        claim.unlink(missing_ok=True)
        detail = reply.get("message") or status.get("status_msg") or reply.get("code")
        raise Problem(f"{provider}生成失败：{detail}")
    if speech:
        url = (reply.get("output", {}).get("audio") or {}).get("url")
    else:
        data = reply.get("data") or {}
        url = data.get("audio") if data.get("status") == 2 else None
    if not isinstance(url, str) or not url.startswith("https://"):
        raise Problem(f"{provider}未返回已完成的音频地址，请核对本次生成记录。")
    result = {"url": url, "request_id": reply.get("request_id") or reply.get("trace_id") or ""}
    if speech and (expiry := reply["output"]["audio"].get("expires_at")):
        result["expires_at"] = expiry
    atomic_json(receipt, result)
    return result


def run(folder, kind, key):
    if (folder / "result.json").is_file():
        return
    spec = json.loads((folder / "input.json").read_text("utf-8-sig"))
    (folder / "error.json").unlink(missing_ok=True)
    atomic_json(folder / "progress.json", {"status": "AUDIO_GENERATING"})
    receipt = request_audio(folder, kind, key, spec)
    ensure_job_exists(folder)
    atomic_json(folder / "progress.json", {"status": "AUDIO_DOWNLOADING"})
    speech = kind == "speech"
    file = folder / ("speech.wav" if speech else "music.mp3")
    validate = speech_seconds if speech else export.check_audio_file
    if not file.is_file():
        try:
            download(receipt["url"], file, validate=validate)
        except urllib.error.HTTPError as exc:
            raise Problem(f"音频下载失败（HTTP {exc.code}），请核对原任务的下载链接是否仍有效。") from exc
    atomic_json(folder / "result.json", {"request_id": receipt["request_id"]})


def speech_seconds(path):
    try:
        with wave.open(str(path), "rb") as audio:
            frames, rate = audio.getnframes(), audio.getframerate()
            if not frames or not rate:
                raise ValueError
            audio.setpos(frames - 1)
            if len(audio.readframes(1)) != audio.getsampwidth() * audio.getnchannels():
                raise ValueError
            return frames / rate
    except (ValueError, EOFError, wave.Error) as exc:
        raise Problem("配音文件不完整，请在原任务继续下载。") from exc


def execute(folder, kind, key):
    try:
        run(folder, kind, key)
        return True
    except Exception as exc:
        message = str(exc).replace(key, "[已隐藏]") if key else str(exc)
        message = re.sub(r"https?://\S+", "[服务地址]", message)
        atomic_json(folder / "error.json", {"message": message[:500]})
        return False


def import_result(store, job, folder):
    speech = job["kind"] == "speech"
    spec = json.loads((folder / "input.json").read_text("utf-8-sig"))
    file = "media/" + job["id"] + (".wav" if speech else ".mp3")
    dest = store.asset(file)
    with store.db(write=True) as con:
        row = con.execute("SELECT status FROM jobs WHERE id=?", (job["id"],)).fetchone()
        if not row or row["status"] not in ("running", "paused", "error"):
            return
        project = store.get(con, job["project"])
        source = dest if dest.exists() else folder / ("speech.wav" if speech else "music.mp3")
        if speech:
            duration = speech_seconds(source)
            shot = next((s for s in project["shots"] if s["id"] == job["shot"]), None)
            apply = (shot is not None and shot["line"] == spec["text"]
                     and (shot.get("dubbing") or {}).get("file") == spec["previous"])
        else:
            export.check_audio_file(source)
            apply = project.get("music") == spec["previous"]
        if source != dest:
            source.replace(dest)
        message = "台词或配音已更改，本次录音已存入任务历史" if speech else "配乐已更换，本次音乐已存入任务历史"
        if apply:
            if speech:
                first = not any(s.get("dubbing") for s in project["shots"]) and not project.get("narration")
                shot["dubbing"] = {"file": file, "text": spec["text"], "voice": spec["voice"], "duration": duration,
                                   "useForExport": True}
                if spec.get("profileId"):
                    shot["dubbing"].update(profileId=spec["profileId"], voiceName=spec["voiceName"])
                if (project.get("narration"), project.get("narrationSource")) == (spec["previousNarration"], spec["previousSource"]):
                    project["narrationSource"] = "shots"
                if first and "audioMix" in project:
                    project["audioMix"]["narration"] = 100
                message = "配音已加入镜头"
            else:
                if not project.get("music") and "audioMix" in project:
                    project["audioMix"]["music"] = 25
                project.update(music=file, musicName="生成配乐 · " + project["name"], musicPrompt=spec["prompt"])
                message = "配乐已加入成片音轨"
            store.put(con, project)
        con.execute("UPDATE jobs SET status='done',owner=NULL,message=?,result=? WHERE id=?",
                    (message, json.dumps({"audioFile": file}), job["id"]))


def main():
    ok = execute(Path.cwd(), "speech", os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY", "").strip())
    print("配音已生成，可返回映格试听。" if ok else "配音未完成，详情已返回映格。")
    return 0 if ok else 1
