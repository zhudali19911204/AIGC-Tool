import json
import re
import tempfile
import unittest
from pathlib import Path

from app import create_app
from studio.assets import add_asset
from studio.store import new_shot


class TaskHistoryTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.app = create_app(self.root)
        self.store, self.agent = self.app.extensions["studio"]
        self.client = self.app.test_client()
        self.headers = {"X-Studio-Token": re.search(r'name="studio-session" content="([^"]+)', self.client.get("/").text)[1]}
        self.source = self.store.list_projects()[0]["id"]

    def history(self, client=None):
        response = (client or self.client).get("/api/history")
        self.assertEqual(response.status_code, 200)
        return {r["id"]: r for r in response.json}

    def run_file(self, jid, name, data):
        folder = self.root / "runs" / jid
        folder.mkdir(exist_ok=True)
        (folder/name).write_text(json.dumps(data), "utf-8")

    def test_image_conversation_title_comes_from_the_requested_asset(self):
        jid = self.store.add_job(self.source, None, "image", "")
        chat = f"/api/jobs/{jid}/chat"
        self.assertEqual(self.client.get(chat + "?asset=1").json["assetName"], "")
        with self.store.db(write=True) as db:
            add_asset(db, jid, {"name": "库中场景", "category": "scene", "prompt": ""}, f"media/{jid}.png", "测试")
        self.run_file(jid, "input.json", {"name": "生成时的场景"})
        self.assertEqual(self.client.get(chat + "?asset=1").json["assetName"], "生成时的场景")
        self.assertNotIn("assetName", self.client.get(chat).json)
        self.store.set_job(jid, "done", "已加入资产库")
        self.assertEqual(self.client.delete("/api/projects/" + self.source, headers=self.headers).status_code, 200)
        archive = f"/api/history/{jid}/archive"
        self.assertEqual(self.client.get(archive).json["assetName"], "生成时的场景")
        self.run_file(jid, "input.json", [])
        self.assertEqual(self.client.get(archive).json["assetName"], "库中场景")

    def test_adopting_opens_new_project_and_history_keeps_both_owners(self):
        project = self.store.read(self.source)
        produced = self.store.add_job(self.source, None, "board", "")
        brief = {"name":"新片名","brief":"新片内容","target":6}
        shot = new_shot({"title":"夜景","duration":6,"prompt":"固定镜头"})
        self.store.set_job(produced,"ready","待采用",json.dumps({
            "script":"开场剧本","shots":[shot],"boardBrief":brief,
            "sourceRevision":project["revision"],"newProjectName":"新片名"}))
        target = self.agent.adopt(produced)
        self.assertNotEqual(target["id"], self.source)
        video = self.store.add_job(target["id"], shot["id"], "video", "")
        file = "media/"+video+".mp4"
        def finish(p):
            p["shots"][0].update(selected=video,takes=[{"id":video,"file":file}])
        self.store.update(target["id"], finish)
        self.store.set_job(video,"done","下载完成")
        self.assertEqual([j["id"] for j in self.store.jobs(self.source)], [produced])
        self.assertEqual([j["id"] for j in self.store.jobs(target["id"])], [video])
        history = self.history()
        self.assertEqual(set(history), {video,produced})
        self.assertEqual((history[produced]["project"],history[produced]["resultProject"]), (self.source,target["id"]))
        self.assertEqual((history[video]["shotTitle"],history[video]["file"]), ("夜景",file))
        self.assertEqual(self.history(create_app(self.root).test_client()), history)

    def test_project_deletion_archives_read_only_chats_drafts_and_exports_atomically(self):
        jid = self.store.add_job(self.source,None,"board","")
        self.store.set_job(jid,"ready","待采用",json.dumps({"script":"原草案","shots":[]}))
        self.run_file(jid,"conversation.json",{"session":"test","messages":[{"role":"assistant","text":"原对话"}]})
        film = self.store.add_job(self.source,None,"export","")
        self.store.set_job(film,"done","成片已导出")
        folder = self.root/"exports"/film
        folder.mkdir()
        (folder/"film.mp4").write_bytes(b"finished")
        result = self.client.delete("/api/projects/"+self.source, headers=self.headers)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json,[])
        records = self.history(create_app(self.root).test_client())
        self.assertEqual(set(records),{jid,film})
        self.assertTrue(all(j["archived"] for j in records.values()))
        # A stale window may retry after the first window has already archived this project.
        retry = self.client.delete("/api/projects/"+self.source, headers=self.headers, json={"deleteHistory":True})
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(self.history(), records)
        self.assertEqual(self.client.get("/api/jobs/"+jid+"/chat").status_code,404)
        self.assertEqual(self.client.post("/api/jobs/"+jid+"/resume",headers=self.headers).status_code,404)
        detail = self.client.get("/api/history/"+jid+"/archive").json
        self.assertEqual(detail["messages"][0]["text"],"原对话")
        self.assertEqual(detail["script"],"原草案")
        (self.root/"runs"/jid/"conversation.json").write_bytes(b"{")
        partial = self.client.get("/api/history/"+jid+"/archive").json
        self.assertEqual(partial["script"], "原草案")
        self.assertIn("无法读取", partial["notice"])
        with self.client.get(f"/api/exports/{film}/film.mp4") as response:
            self.assertEqual(response.data,b"finished")
        self.assertEqual(self.client.delete("/api/jobs/"+jid, headers=self.headers).status_code,200)
        self.assertEqual(self.client.get("/api/history/"+jid+"/archive").status_code,404)
        self.assertNotIn(jid,self.history(create_app(self.root).test_client()))

    def test_explicit_deletions_stay_deleted_and_same_named_project_is_separate(self):
        name = self.store.read(self.source)["name"]
        other = self.client.post("/api/projects", headers=self.headers, json={"name":name}).json
        own = self.store.add_job(self.source,None,"board","")
        dropped = self.store.add_job(other["id"],None,"prompt","")
        self.run_file(dropped,"conversation.json",{"messages":[{"role":"assistant","text":"旧文件"}]})
        kept = self.store.add_job(other["id"],None,"board","")
        self.client.delete("/api/jobs/"+dropped, headers=self.headers)
        self.assertEqual(self.client.delete("/api/projects", headers=self.headers,
                          json={"projects":[{"id":self.source}],"deleteHistory":"false"}).status_code,400)
        self.assertIn(own,self.history())
        self.client.delete("/api/projects", headers=self.headers, json={"projects":[{"id":self.source}],"deleteHistory":True})
        entries = self.history(create_app(self.root).test_client())
        self.assertEqual(set(entries),{kept})
        self.assertEqual(entries[kept]["project"],other["id"])
        self.assertEqual(self.client.get("/api/history/"+kept+"/archive").status_code,404)

    def test_legacy_backfill_uses_unique_script_and_shots_and_does_not_repeat(self):
        project = self.store.read(self.source)
        self.store.update(self.source,lambda p:p.update(script="完整的旧剧本"))
        raw = {"script":"完整的旧剧本","shots":project["shots"]}
        jid = self.store.add_job(self.source,None,"board","")
        self.run_file(jid,"result.json",raw)
        self.store.set_job(jid,"done","已采用")
        duplicate = self.store.add_job(self.source,None,"board","")
        self.run_file(duplicate,"result.json",{"script":"另一份相同片名但不同的剧本","shots":project["shots"]})
        self.store.set_job(duplicate,"done","已采用")
        with self.store.db(write=True) as db:
            db.execute("DROP TABLE job_archive")
        records = self.history(create_app(self.root).test_client())
        self.assertEqual(records[jid]["resultProject"],self.source)
        self.assertIsNone(records[duplicate]["resultProject"])
        self.client.delete("/api/jobs/"+jid,headers=self.headers)
        self.assertNotIn(jid,self.history(create_app(self.root).test_client()))

    def test_old_window_finishing_later_does_not_link_an_ambiguous_board(self):
        project = self.store.update(self.source, lambda p: p.update(script="旧窗口采用的草案"))
        raw = {"script": project["script"], "shots": project["shots"]}
        jobs = []
        for _ in range(2):
            jid = self.store.add_job(self.source, None, "board", "")
            self.run_file(jid, "result.json", raw)
            self.store.set_job(jid, "done", "已采用")
            jobs.append(jid)
        records = self.history(create_app(self.root).test_client())
        self.assertTrue(all(records[jid]["resultProject"] is None for jid in jobs))

        updated = self.store.update(self.source, lambda p: p.update(script="另一份独立草案"))
        unique = self.store.add_job(self.source, None, "board", "")
        self.run_file(unique, "result.json", {"script": updated["script"], "shots": updated["shots"]})
        self.store.set_job(unique, "done", "已采用")
        self.assertEqual(self.history(create_app(self.root).test_client())[unique]["resultProject"], self.source)
