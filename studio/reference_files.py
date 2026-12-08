"""Publish private Bailian inference files as short-lived, verified HTTPS references."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

from .store import Problem


FILES = "https://dashscope.aliyuncs.com/api/v1/files"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def open_request(request):
    # File management credentials go only to FILES. The signed object is read without a Key.
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=90)


class MissingFile(Exception):
    pass


def file_api(key, method, file_id=None, data=None, headers=None):
    path = FILES
    if file_id is not None:
        if not isinstance(file_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", file_id):
            raise Problem("百炼返回的参考文件编号无效。")
        path += "/" + file_id
    req = urllib.request.Request(path, data, method=method, headers={"Authorization": "Bearer " + key, **(headers or {})})
    try:
        with open_request(req) as res:
            response = json.load(res)
    except urllib.error.HTTPError as exc:
        with exc:
            detail = exc.read(4096).decode("utf-8", errors="replace").lower()
        if file_id and (exc.code in (404, 410) or (exc.code == 400 and ("file not found" in detail or "filenotfound" in detail))):
            raise MissingFile() from None
        raise Problem(f"百炼参考文件接口返回 HTTP {exc.code}，请检查北京地域的常规上传 Key，再继续原任务。", 422) from None
    except (OSError, ValueError) as exc:
        raise Problem("未能连接百炼参考文件服务，请检查网络后继续原任务。", 422) from exc
    if not isinstance(response, dict) or response.get("code"):
        raise Problem("百炼未能处理参考文件，请核对上传密钥和文件使用额度。", 422)
    value = response.get("data") or response.get("output") or {}
    if not isinstance(value, dict):
        raise Problem("百炼返回的参考文件信息格式异常，请继续原任务重试。", 422)
    return value


def upload(path, key):
    size = path.stat().st_size
    token = uuid.uuid4().hex
    name = "studio-" + uuid.uuid4().hex + path.suffix
    mime = "audio/wav" if path.suffix == ".wav" else "video/mp4"
    pre = (f'--{token}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\ninference\r\n'
           f'--{token}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
           f'Content-Type: {mime}\r\n\r\n').encode()
    end = f"\r\n--{token}--\r\n".encode()
    with path.open("rb") as src:
        head = hashlib.sha256(src.read(32)).hexdigest()

    def chunks():
        yield pre
        with path.open("rb") as src:
            while block := src.read(256 * 1024):
                yield block
        yield end

    result = file_api(key, "POST", data=chunks(), headers={
        "Content-Type": "multipart/form-data; boundary=" + token,
        "Content-Length": str(len(pre) + size + len(end))})
    items = result.get("uploaded_files") or []
    fid = items[0].get("file_id") if len(items) == 1 else None
    if not isinstance(fid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", fid):
        raise Problem("参考文件上传未成功，请检查百炼上传密钥的文件权限或空间配额。", 422)
    return {"file_id": fid, "size": size, "head": head}


def verify_link(key, record, digest=None):
    meta = file_api(key, "GET", record["file_id"])
    url = urllib.parse.urlsplit(meta.get("url") or "")
    if (url.scheme not in ("http", "https") or not (url.hostname or "").endswith(".aliyuncs.com")
            or url.username is not None or url.password is not None or not url.query
            or str(meta.get("size")) != str(record["size"])):
        raise Problem("百炼返回的文件信息不完整，无法确认参考素材。请继续原任务重新取链接。", 422)
    link = url._replace(scheme="https").geturl()
    expiry = link_expiry(link, time.time() + 600)
    if not time.time() + 120 < expiry < float("inf"):
        raise Problem("百炼返回的参考素材链接即将到期，请继续原任务重新取链接。", 422)
    verify_bytes(link, digest or record["head"], record["size"] if digest else None)
    return {"url": link, "expires_at": expiry}


def link_expiry(link, fallback):
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(link).query))
    expiry = fallback
    try:
        if "Expires" in query:
            expiry = float(query["Expires"])
        elif "x-oss-date" in query and "x-oss-expires" in query:
            start = datetime.strptime(query["x-oss-date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            expiry = start.timestamp() + int(query["x-oss-expires"])
    except (TypeError, ValueError, OverflowError):
        raise Problem("参考素材链接的有效期无效，请继续原任务重新取链接。", 422) from None
    return expiry


def verify_bytes(link, expected, size=None):
    try:
        req = urllib.request.Request(link, headers={} if size is not None else {"Range": "bytes=0-31"})
        with open_request(req) as res:
            actual = res.read(size + 1 if size is not None else 32)
            if res.status not in (200, 206) or hashlib.sha256(actual).hexdigest() != expected:
                raise Problem("参考素材的在线内容与本机文件不符，已停止提交。", 422)
    except urllib.error.HTTPError as exc:
        # A fresh signature for a vanished object can still produce a valid metadata response.
        exc.close()
        if exc.code in (404, 410):
            raise MissingFile() from None
        raise Problem(f"百炼的参考文件下载链接返回 HTTP {exc.code}，请继续原任务重新取链接。", 422) from None
    except OSError as exc:
        raise Problem("无法读取百炼的参考文件下载链接，请检查网络后继续原任务。", 422) from exc


def register(store, job, kind, path, key):
    record = upload(path, key)
    try:
        with store.db(write=True) as con:
            con.execute("INSERT INTO reference_uploads (file_id,job,kind,size,head,created) VALUES(?,?,?,?,?,?)",
                        (record["file_id"], job, kind, record["size"], record["head"], time.time()))
    except Exception:
        remove(key, record["file_id"])
        raise
    return record


def remove(key, file_id):
    try:
        file_api(key, "DELETE", file_id)
    except MissingFile:
        pass


def retire(store, fid):
    with store.db(write=True) as con:
        con.execute("UPDATE reference_uploads SET retired=1 WHERE file_id=?", (fid,))


def cleanup_candidates(store):
    with store.db() as con:
        return [r[0] for r in con.execute("""
            SELECT u.file_id FROM reference_uploads u LEFT JOIN jobs j ON j.id=u.job
            WHERE u.retired=1 OR j.id IS NULL OR j.status IN ('closed','done') OR u.created < ?
            ORDER BY u.created LIMIT 40""", (time.time() - 48 * 3600,))]


def cleanup(store, ids, key):
    if not key:
        return
    for fid in ids:
        try:
            remove(key, fid)
        except Problem:
            continue
        with store.db(write=True) as con:
            con.execute("DELETE FROM reference_uploads WHERE file_id=?", (fid,))
