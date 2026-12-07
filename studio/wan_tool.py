"""Wan Slash Command helper, run inside the user's interactive Qwen Code session."""
import base64
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from http.client import IncompleteRead
from pathlib import Path


ORIGIN = "https://token-plan.cn-beijing.maas.aliyuncs.com"
SUBMIT = ORIGIN + "/api/v1/services/aigc/video-generation/video-synthesis"


class ApiError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def atomic_json(path, data):
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def ensure_job_exists(folder):
    # One worker may outlive its chat process. Quick-film parts share their parent's job.
    job = folder.parent if re.fullmatch(r"part-\d+", folder.name) else folder
    if job.parent.name != "runs" or not re.fullmatch(r"[a-f0-9]{32}", job.name):
        return
    database = job.parent.parent / "studio.sqlite3"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)) as con:
        if not con.execute("SELECT 1 FROM jobs WHERE id=?", (job.name,)).fetchone():
            raise InterruptedError("任务已删除。")


def remote(url, key, body=None, *, asynchronous=True, timeout=90):
    headers = {"Authorization": "Bearer " + key}
    if body is not None:
        headers["Content-Type"] = "application/json"
        if asynchronous:
            headers["X-DashScope-Async"] = "enable"
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.load(res)
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read(32000))
            detail = str(error.get("message") or error.get("code") or "")
        except (ValueError, UnicodeError):
            detail = ""
        raise ApiError(exc.code, f"百炼 HTTP {exc.code} {detail[:500]}".replace(key, "[redacted]")) from exc


def payload(folder, request):
    src = {"prompt": request["prompt"]}
    media = []
    for name in request.get("refs", []):
        path = folder / Path(name).name
        image = base64.b64encode(path.read_bytes()).decode("ascii")
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        media.append({"type": "reference_image", "url": f"data:{mime};base64," + image})
    if media:
        src["media"] = media
    return {"model": "wan3.0-video", "input": src, "parameters": {
        "resolution": request["quality"], "ratio": request["ratio"],
        "duration": request["duration"], "audio": True}}


def submit_once(folder, key, request):
    # Commit the claim before the POST. A lost response must never replay a paid request.
    with closing(sqlite3.connect(folder / "submission.sqlite3", timeout=10)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS submission (id INTEGER PRIMARY KEY, task TEXT)")
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT task FROM submission WHERE id=1").fetchone()
        if row:
            if row[0]:
                return row[0]
            raise RuntimeError("上次提交尚未取得任务编号。请先在百炼核对任务记录，避免重复扣减额度。")
        if request.get("requireContinuityPrompt"):
            directions = folder / "continuity-prompt.json"
            if not directions.is_file():
                raise ValueError("请先根据前镜实际画面和提示词写入本镜的 continuity-prompt.json。")
            refined = json.loads(directions.read_text("utf-8-sig"))
            prompt = refined.get("prompt") if isinstance(refined, dict) else None
            if not isinstance(prompt, str) or not prompt.strip() or refined.get("contextId") != request.get("contextId"):
                raise ValueError("本镜的新提示词与前镜资料不匹配，请重新参考本次附图。")
            text = "\n".join(filter(None, [request.get("style"), prompt.strip(), request.get("referenceText")]))
            if len(text) > 20000:
                raise ValueError("本镜提示词超过 20000 字，请缩短后继续。")
            request = {**request, "prompt": text}
        data = payload(folder, request)
        if request.get("kind") == "video":
            atomic_json(folder / "submitted-prompt.json", {"prompt": request["prompt"]})
        ensure_job_exists(folder)
        con.execute("INSERT INTO submission VALUES(1,NULL)")
        con.commit()
        try:
            result = remote(SUBMIT, key, data)
        except ApiError as exc:
            if exc.status in (400, 401, 403, 404, 413, 422, 429):
                con.execute("DELETE FROM submission WHERE id=1")
                con.commit()
            raise
        task = result.get("output", {}).get("task_id")
        if not task:
            raise RuntimeError("百炼未返回任务编号，请在控制台查看请求记录。")
        con.execute("UPDATE submission SET task=? WHERE id=1", (task,))
        return task


def download_bytes(url, temp):
    offset = temp.stat().st_size if temp.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as src:
        if src.status == 206:
            span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", src.headers.get("Content-Range", ""))
            if not span or int(span[1]) != offset or not offset <= int(span[2]) < int(span[3]):
                raise RuntimeError("服务器返回的续传位置无效。")
            expected = int(span[3])
            mode = "ab"
        else:
            length = src.headers.get("Content-Length")
            expected = int(length) if length is not None else None
            mode = "wb"
        with temp.open(mode) as out:
            while chunk := src.read(128 * 1024):
                out.write(chunk)
            size = out.tell()
        if expected is not None and size < expected:
            raise IncompleteRead(b"", expected - size)
        if expected is not None and size > expected:
            raise RuntimeError("下载的文件大小与服务器记录不符。")


def download(url, dest, validate=None):
    if urllib.parse.urlparse(url).scheme != "https":
        raise RuntimeError("百炼返回了无效的下载地址。")
    temp = dest.with_suffix("." + uuid.uuid4().hex + ".part")
    try:
        for attempt in range(4):
            try:
                download_bytes(url, temp)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    temp.unlink(missing_ok=True)
                elif exc.code not in (408, 429, 500, 502, 503, 504):
                    raise
                if attempt == 3:
                    raise
            except (TimeoutError, ConnectionError, urllib.error.URLError, IncompleteRead) as exc:
                if attempt == 3:
                    raise RuntimeError("生成已完成，下载中断。请在原任务继续下载。") from exc
            time.sleep(2 ** attempt)
        if validate:
            validate(temp)
        else:
            with temp.open("rb") as f:
                if b"ftyp" not in f.read(32):
                    raise RuntimeError("下载的文件不是有效的 MP4。")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def retrieve_result(folder, key, task):
    (folder / "error.json").unlink(missing_ok=True)
    status_path = folder / "progress.json"
    for _ in range(160):
        ensure_job_exists(folder)
        last = remote(ORIGIN + "/api/v1/tasks/" + urllib.parse.quote(task, safe=""), key)
        out = last.get("output", {})
        status = out.get("task_status", "")
        atomic_json(status_path, {"task_id": task, "status": status})
        if status == "SUCCEEDED":
            ensure_job_exists(folder)
            download(out["video_url"], folder / "video.mp4")
            atomic_json(folder / "result.json", {"task_id": task, "usage": last.get("usage", {})})
            return
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise RuntimeError(str(out.get("message") or "百炼任务已结束，状态为 " + status)[:500])
        time.sleep(15)
    raise RuntimeError("任务仍在处理中，在工作台继续该会话即可按原任务编号查询。")


def run(folder):
    key = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY", "").strip()
    if not key.startswith("sk-sp-"):
        raise RuntimeError("请在工作台设置中配置 Token Plan 专属 Key。")
    req = json.loads((folder / "input.json").read_text("utf-8-sig"))
    task = submit_once(folder, key, req)
    retrieve_result(folder, key, task)


def main():
    folder = Path.cwd()
    try:
        run(folder)
    except Exception as exc:
        secret = os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY")
        message = str(exc)
        if secret:
            message = message.replace(secret, "[redacted]")
        atomic_json(folder / "error.json", {"message": message[:500]})
        print("视频任务未完成，详情已返回本地工作台。")
        return 1
    print("视频已保存，工作台将自动导入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
