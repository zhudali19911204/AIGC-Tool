"""Reusable Bailian timbres and their local audition samples."""
import base64
import hashlib
import re
import tempfile
import time
from http.client import HTTPException
from pathlib import Path

from . import recordings
from .audio_tool import SPEECH_MODEL, VOICES
from .store import Problem, shot_by_id, string, uid
from .wan_tool import ApiError, remote


ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization"
MAX_BYTES = 10 * 1024 * 1024


def public(row):
    return {**{key: row[key] for key in ("id", "name", "status")},
            "hasSample": bool(row["has_sample"] if "has_sample" in row.keys() else row["sample"])}


def profiles(store):
    with store.db() as con:
        return [public(row) for row in con.execute("SELECT id,name,status,sample IS NOT NULL AS has_sample FROM voice_profiles ORDER BY rowid DESC")]


def voice_name(con, key, *, missing_ok=False):
    if isinstance(key, str) and key in VOICES:
        return VOICES[key]
    if isinstance(key, str) and re.fullmatch(r"profile:[0-9a-f]{32}", key):
        row = con.execute("SELECT name,status,model FROM voice_profiles WHERE id=?", (key[8:],)).fetchone()
        if row and row["status"] == "ready" and row["model"] == SPEECH_MODEL:
            return row["name"]
    if not missing_ok:
        raise Problem("这个音色尚不可用，请在资产库中选择就绪的音色。", 422)


def _profile(con, profile_id):
    if not isinstance(profile_id, str) or not re.fullmatch("[0-9a-f]{32}", profile_id):
        raise Problem("请选择已保存的音色。")
    row = con.execute("SELECT * FROM voice_profiles WHERE id=?", (profile_id,)).fetchone()
    if not row:
        raise Problem("找不到这个音色，请重新选择。", 404)
    return row


def lookup(store, profile_id):
    with store.db() as con:
        return _profile(con, profile_id)


def _name(value):
    name = string(value, 60)
    if not name:
        raise Problem("请填写音色名称。")
    return name


def rename(store, profile_id, name):
    name = _name(name)
    with store.db(write=True) as con:
        row = _profile(con, profile_id)
        con.execute("UPDATE voice_profiles SET name=? WHERE id=?", (name, profile_id))
        return {**public(row), "name": name}


def remove(store, profile_id):
    with store.db(write=True) as con:
        _profile(con, profile_id)
        voice = "profile:" + profile_id
        busy = con.execute("""SELECT json_extract(p.body,'$.name') AS project FROM jobs j
                              LEFT JOIN projects p ON p.id=j.project, json_each(j.voice_cast) role
                              WHERE j.status IN ('running','paused','error')
                              AND json_extract(role.value,'$.voice')=? LIMIT 1""", (voice,)).fetchone()
        if busy:
            project = busy["project"] or "未命名项目"
            raise Problem(f"「{project}」的视频任务仍需这个音色的样音。请在「任务与导出」完成或关闭该任务后再删除。", 409)
        con.execute("UPDATE image_assets SET voice='' WHERE voice=?", (voice,))
        con.execute("DELETE FROM voice_profiles WHERE id=?", (profile_id,))


def require_key(key):
    if not key or not key.startswith("sk-") or key.startswith("sk-sp-"):
        raise Problem("请在「套餐设置 → 我的音色」填写同账号北京地域的常规百炼 API Key。", 422)


def call(key, **inputs):
    body = {"model": "voice-enrollment", "input": inputs}
    try:
        reply = remote(ENDPOINT, key, body, asynchronous=False, timeout=60)
    except ApiError as exc:
        # A vendor message may echo the data URI. Never return it to the UI or logs.
        if exc.status in (401, 403):
            raise Problem("百炼未授权音色复刻，请检查北京地域常规 Key 和业务空间权限。", exc.status) from None
        if exc.status in (400, 413, 422):
            raise Problem("百炼未接受这次音色请求，请检查样本是否有至少 5 秒连续清晰的单人说话声。", 422) from None
        if exc.status in (404, 429):
            raise Problem(f"百炼音色服务暂不可用（HTTP {exc.status}），请检查账号或稍后重试。", exc.status) from None
        raise Problem("未能确认百炼音色服务的响应，请稍后刷新音色状态。", 502) from None
    except (OSError, HTTPException, ValueError, EOFError) as exc:
        raise Problem("未能读取百炼音色服务的响应，请稍后刷新音色状态。", 502) from exc
    output = reply.get("output") if isinstance(reply, dict) else None
    if not isinstance(output, dict):
        raise Problem("百炼未返回有效音色信息，请刷新音色状态。", 502)
    return output


def refresh(store, profile_id, key):
    row = lookup(store, profile_id)
    if row["status"] != "pending":
        return public(row)
    require_key(key)
    voice = row["voice_id"]
    if voice:
        info = call(key, action="query_voice", voice_id=voice)
    else:
        # Recover an accepted create whose reply was lost, using the unique prefix from before submission.
        prefix = row["id"][:10]
        items = call(key, action="list_voice", prefix=prefix, page_index=0, page_size=10).get("voice_list")
        if not isinstance(items, list):
            raise Problem("百炼未返回音色列表，请稍后刷新。", 502)
        info = next((item for item in items if isinstance(item, dict) and item.get("target_model") == row["model"]
                     and isinstance(item.get("voice_id"), str) and f"-{prefix}-" in item["voice_id"]), {})
        voice = info.get("voice_id")
    status = {"OK": "ready", "UNDEPLOYED": "failed"}.get(info.get("status"), "pending")
    if not voice and time.time() - row["submitted"] > 120:
        status = "retry"
    with store.db(write=True) as con:
        con.execute("""UPDATE voice_profiles SET voice_id=?,status=? WHERE id=? AND status='pending'
                       AND (voice_id IS NULL OR voice_id=?) AND submitted=?""",
                    (voice, status, profile_id, voice, row["submitted"]))
    return public(lookup(store, profile_id))


def sample_bytes(store, upload, existing):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        if upload is not None:
            data = upload.stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise Problem("音色样本最大为 10 MB。", 413)
            source, name = folder / "input", upload.filename or ""
            source.write_bytes(data)
        else:
            shot = shot_by_id(store.read(string(existing.get("project"), 64)), string(existing.get("shot"), 64))
            ref = shot.get("voiceReference") or {}
            if not ref.get("file") or ref.get("source") != "file" or ref.get("id") != existing.get("referenceId"):
                raise Problem("原镜头的录音已更改，请重新选择样本。", 409)
            source = store.asset(ref["file"])
            if not source.is_file():
                raise Problem("这段历史录音的本地文件缺失，请重新选择样本。", 404)
            name = source.name
        wav = folder / "sample.wav"
        duration = recordings.decode_recording(source, name, wav, 60)
        if not 5 <= duration <= 60:
            raise Problem(f"这段录音为 {duration:.1f} 秒。音色样本需为 5–60 秒，建议录 10–20 秒。")
        return wav.read_bytes()


def enroll(store, key, name, upload=None, existing=None):
    require_key(key)
    name = _name(name)
    if upload is None and not existing:
        raise Problem("请录制或选择一段人声样本。")
    wav = sample_bytes(store, upload, existing)
    sample = recordings.wav_excerpt(wav, 15)
    digest = hashlib.sha256(wav).hexdigest()
    with store.db(write=True) as con:
        row = con.execute("SELECT * FROM voice_profiles WHERE model=? AND digest=?", (SPEECH_MODEL, digest)).fetchone()
        if row and row["status"] != "retry":
            if row["sample"] is None:
                con.execute("UPDATE voice_profiles SET sample=? WHERE id=?", (sample, row["id"]))
            return {**public(row), "hasSample": True}
        submitted = time.time()
        if row:
            pid = row["id"]
            con.execute("UPDATE voice_profiles SET name=?,status='pending',submitted=?,sample=? WHERE id=?", (name, submitted, sample, pid))
        else:
            pid = uid()
            con.execute("""INSERT INTO voice_profiles(id,name,model,digest,status,submitted,sample)
                           VALUES(?,?,?,?, 'pending', ?,?)""", (pid, name, SPEECH_MODEL, digest, submitted, sample))
    try:
        audio = "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
        output = call(key, action="create_voice", target_model=SPEECH_MODEL, prefix=pid[:10], audio=audio)
    except Problem as exc:
        if exc.status == 502:
            return public(lookup(store, pid))
        with store.db(write=True) as con:
            con.execute("DELETE FROM voice_profiles WHERE id=? AND voice_id IS NULL AND submitted=?", (pid, submitted))
        raise
    voice = output.get("voice_id")
    if isinstance(voice, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,250}", voice):
        with store.db(write=True) as con:
            con.execute("""UPDATE voice_profiles SET voice_id=?,status=CASE WHEN status='retry' THEN 'pending' ELSE status END
                           WHERE id=? AND submitted=?""", (voice, pid, submitted))
        try:
            return refresh(store, pid, key)
        except Problem:
            pass  # The ID is saved. The user can retry the status check without sending the sample again.
    return public(lookup(store, pid))
