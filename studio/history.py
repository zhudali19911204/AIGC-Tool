"""Workspace task history. Archived entries are never work items for a generator."""
import json
from collections import defaultdict


ARCHIVE_SCHEMA = "CREATE TABLE IF NOT EXISTS job_archive (id TEXT PRIMARY KEY, entry TEXT NOT NULL)"


def result_fields(raw):
    try:
        value = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def saved_document(path):
    try:
        if path.stat().st_size <= 2_000_000:
            return result_fields(path.read_text("utf-8-sig"))
    except (OSError, UnicodeError):
        pass
    return {}


def saved_result(folder):
    return saved_document(folder / "result.json")


def entry_for(job, project, root):
    entry = {k: job[k] for k in ("id", "project", "kind", "shot", "created", "status", "message", "result")}
    shot = next((s for s in project["shots"] if s["id"] == job["shot"]), {})
    entry.update(projectName=project["name"], shotTitle=shot.get("title"), archived=False)
    if job["kind"] == "segment" and job["status"] == "done":
        entry["file"] = result_fields(job["result"]).get("file")
    if job["status"] == "done" and job["kind"] in ("video", "lipsync", "rough"):
        takes = project.get("roughs", []) if job["kind"] == "rough" else shot.get("takes", [])
        take = next((v for v in takes if v["id"] == job["id"]), None)
        key = "media/" + job["id"] + ".mp4"
        if take:
            entry["file"] = take["file"]
        elif (root / key).is_file():
            entry["file"] = key
    return entry


def archive(con, entry):
    saved = {**entry, "archived": True}
    con.execute("INSERT INTO job_archive(id,entry) VALUES(?,?) ON CONFLICT(id) DO NOTHING",
                (saved["id"], json.dumps(saved, ensure_ascii=False)))


def board_key(doc):
    shots = doc.get("shots")
    if not isinstance(doc.get("script"), str) or not doc["script"] or not isinstance(shots, list) or not shots:
        return None
    if not all(isinstance(s, dict) and isinstance(s.get("title"), str) and
               isinstance(s.get("visual", ""), str) and type(s.get("duration")) is int for s in shots):
        return None
    return doc["script"], tuple((s["title"], s.get("visual", ""), s["duration"]) for s in shots)


def link_older_boards(con, root):
    """Old releases discarded the destination on adoption. Only link one-to-one matches."""
    if not con.execute("SELECT 1 FROM jobs WHERE kind='board' AND status='done' AND result IS NULL LIMIT 1").fetchone():
        return
    projects, jobs = defaultdict(list), defaultdict(list)
    for row in con.execute("SELECT id,body FROM projects"):
        key = board_key(json.loads(row["body"]))
        if key:
            projects[key].append(row["id"])
    for row in con.execute("SELECT id,result FROM jobs WHERE kind='board' AND status='done'"):
        key = board_key(saved_result(root / "runs" / row["id"]))
        if key in projects:
            jobs[key].append(row)
    for key, matches in jobs.items():
        if len(matches) == len(projects[key]) == 1 and matches[0]["result"] is None:
            con.execute("UPDATE jobs SET result=? WHERE id=? AND result IS NULL",
                        (json.dumps({"project": projects[key][0]}), matches[0]["id"]))


def list_entries(con, root):
    # One snapshot prevents a concurrent project deletion from hiding or duplicating a row.
    con.execute("BEGIN")
    projects = {row["id"]: json.loads(row["body"]) for row in con.execute("SELECT id,body FROM projects")}
    entries = [entry_for(j, projects[j["project"]], root) for j in con.execute("SELECT * FROM jobs ORDER BY rowid DESC")
               if j["project"] in projects]
    entries.extend(json.loads(row[0]) for row in con.execute("SELECT entry FROM job_archive ORDER BY rowid DESC"))
    images = {r[0] for r in con.execute("SELECT id FROM image_assets")}
    for e in entries:
        destination = None
        if e["kind"] in ("board", "quick") and e["status"] == "done" and e.get("result"):
            destination = result_fields(e["result"]).get("project")
        e["resultProject"] = destination if isinstance(destination, str) and destination in projects else None
        if e["kind"] == "image":
            e["hasAsset"] = e["id"] in images
        # A draft can be large. Its owner supplies the full draft when the user opens it.
        if e["kind"] in ("board", "prompt", "optimize", "autocut") or (e["kind"] in ("insert_segment","optimize_segment") and e["status"] != "done"):
            e["result"] = None
    return sorted(entries, key=lambda e: e["created"], reverse=True)
