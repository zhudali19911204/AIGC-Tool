"""Character casting and delivery of the exact voice samples authorized for a Wan job."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from http.client import HTTPException
from urllib.error import HTTPError

from . import audio_tool, recordings, reference_files, voice_profiles
from .store import Problem, string, uid
from .wan_tool import ApiError, atomic_json


def selection(con, raw, assets):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 24:
        raise Problem("角色音色清单无效。")
    cast, roles, assigned = [], set(), set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise Problem("请选择角色和音色。")
        aid = string(entry.get("assetId", ""), 64)
        if aid and (aid not in assets or assets[aid]["category"] != "character" or aid in assigned):
            raise Problem("请选择本次画面引用的人物，每个人物只需设置一次音色。")
        speaker = assets[aid]["name"] if aid else string(entry.get("speaker", ""), 120)
        if not speaker or speaker in roles:
            raise Problem("请给说话角色填写可区分的名称。")
        voice = entry.get("voice")
        name = voice_profiles.voice_name(con, voice)
        cast.append({"assetId": aid, "speaker": speaker, "voice": voice, "name": name})
        roles.add(speaker)
        assigned.add(aid)
    return cast


def for_images(cast, numbers):
    rows = [{**role, "image": numbers.get(role["assetId"])} for role in cast
            if not role["assetId"] or role["assetId"] in numbers]
    if len({r["voice"] for r in rows}) > 5:
        raise Problem("万相单次视频最多参考 5 种音色，请将部分角色设为「万相自动」。")
    return rows


@contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "sample-lock.sqlite3", timeout=30)) as con, con:
        try:
            con.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise Problem("另一个任务正在准备同一段样音，请稍后继续。", 409) from exc
        yield


def generated_sample(store, key, voice, row, need_link):
    # Older profiles retain only a provider ID. A neutral phrase also works for system voices.
    provider_id = row["voice_id"] if row else voice
    folder = store.root / "voices" / hashlib.sha256(provider_id.encode()).hexdigest()
    with locked(folder):
        receipt = folder / "audio-receipt.json"
        def sample_for(url):
            return folder / (hashlib.sha256(url.encode()).hexdigest() + ".wav")
        if receipt.is_file():
            saved = json.loads(receipt.read_text("utf-8"))
            sample = sample_for(saved["url"])
            if sample.is_file() and not need_link:
                return sample.read_bytes(), None
            expiry = reference_files.link_expiry(saved["url"], receipt.stat().st_mtime + 3600)
            if expiry <= time.time() + 120:
                # The previous paid request has a receipt. A new URL is needed only for direct delivery
                # or if the original download never finished.
                receipt.rename(folder / ("receipt-" + uid() + ".json"))
                (folder / "audio-submitted").unlink(missing_ok=True)
        spec = {"voice": provider_id, "text": "早上好，欢迎回来。"}
        if row:
            spec.update(profileId=row["id"], targetModel=row["model"])
        try:
            result = audio_tool.request_audio(folder, "speech", key, spec)
            sample = sample_for(result["url"])
            if not sample.is_file():
                audio_tool.download(result["url"], sample, validate=audio_tool.speech_seconds)
        except ApiError as exc:
            raise Problem(f"百炼未能合成角色样音（HTTP {exc.status}），请检查套餐和音色状态。", 422) from None
        except HTTPError as exc:
            exc.close()
            raise Problem(f"角色样音下载失败（HTTP {exc.code}），请稍后继续原任务。", 422) from None
        except Problem:
            raise
        except (OSError, HTTPException, RuntimeError, ValueError):
            raise Problem("未能取回角色样音，请检查网络后继续原任务。", 502) from None
        return sample.read_bytes(), result["url"]


def references(store, jid, voices, rejected, plan_key, upload_key):
    job = store.job(jid)
    allowed = {r["voice"] for r in json.loads(job["voice_cast"] or "[]")}
    if (job["kind"] not in ("video", "segment", "rough", "quick") or job["status"] not in ("running", "paused", "error")
            or not isinstance(voices, list) or not 1 <= len(voices) <= 5
            or any(not isinstance(v, str) or v not in allowed for v in voices) or len(set(voices)) != len(voices)):
        raise Problem("本次任务没有选择这些角色音色。", 403)
    if not isinstance(rejected, list) or len(rejected) > 5 or any(not isinstance(v, str) or len(v) != 64 for v in rejected):
        raise Problem("样音链接状态无效。")
    folder = store.root / "runs" / jid / "voice-references"
    links = []
    with locked(folder):
        history = folder / "issued.json"
        issued = json.loads(history.read_text("utf-8")) if history.is_file() else {}
        rejected_ids = {issued[digest] for digest in rejected if digest in issued}
        for voice in voices:
            store.job(jid)
            row = voice_profiles.lookup(store, voice[8:]) if voice.startswith("profile:") else None
            data = row["sample"] if row else None
            url = None
            if not data or not upload_key:
                data, url = generated_sample(store, plan_key, voice, row, not upload_key)
                if row and row["sample"] is None:
                    with store.db(write=True) as con:
                        con.execute("UPDATE voice_profiles SET sample=? WHERE id=? AND sample IS NULL",
                                    (recordings.wav_excerpt(data, 15), row["id"]))
            budget = 15 / len(voices)
            clip = recordings.wav_excerpt(data, budget)
            if not upload_key:
                if len(clip) < len(recordings.wav_excerpt(data, 60)) or hashlib.sha256(url.encode()).hexdigest() in rejected:
                    raise Problem("请在套餐设置填写北京常规百炼 Key，以便上传截取后的样音，或更新失效链接。", 422)
                try:
                    reference_files.verify_bytes(url, hashlib.sha256(data).hexdigest(), len(data))
                except reference_files.MissingFile:
                    raise Problem("样音链接已失效。请配置北京常规百炼 Key，继续原任务即可使用本机样音。", 422) from None
                links.append(url)
                continue
            digest = hashlib.sha256(clip).hexdigest()
            tag = "voice-" + digest
            with store.db() as con:
                record = con.execute("SELECT * FROM reference_uploads WHERE job=? AND kind=? AND retired=0",
                                     (jid, tag)).fetchone()
            if record and record["file_id"] not in rejected_ids:
                try:
                    link = reference_files.verify_link(upload_key, record, digest)["url"]
                    if hashlib.sha256(link.encode()).hexdigest() not in rejected:
                        links.append(link)
                        issued[hashlib.sha256(link.encode()).hexdigest()] = record["file_id"]
                        continue
                except reference_files.MissingFile:
                    pass
            if record:
                reference_files.retire(store, record["file_id"])
            path = folder / (tag + ".wav")
            try:
                path.write_bytes(clip)
                store.job(jid)
                record = reference_files.register(store, jid, tag, path, upload_key)
            finally:
                path.unlink(missing_ok=True)
            for delay in (0, .5, 1.5):
                if delay:
                    time.sleep(delay)
                try:
                    link = reference_files.verify_link(upload_key, record, digest)["url"]
                    links.append(link)
                    issued[hashlib.sha256(link.encode()).hexdigest()] = record["file_id"]
                    break
                except reference_files.MissingFile:
                    continue
            else:
                reference_files.retire(store, record["file_id"])
                raise Problem("百炼未能读回样音，请稍后继续原任务。", 422)
        if upload_key:
            atomic_json(history, issued)
    return links
