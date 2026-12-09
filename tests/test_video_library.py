import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import export, video_library
from studio.store import new_shot, uid


class VideoLibraryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = create_app(self.root)
        self.client = app.test_client()
        self.store,self.agent = app.extensions["studio"]
        token = re.search('name="studio-session" content="([^"]+)', self.client.get("/").get_data(as_text=True))[1]
        self.headers = {"X-Studio-Token":token}
        self.pid = self.store.list_projects()[0]["id"]
        self.file = "media/"+uid()+".mp4"
        self.key = video_library.media_key(self.file)
        self.api = "/api/videos/"+self.key
        self.store.asset(self.file).write_bytes(b"0123456789")
        self.other = "media/"+uid()+".mp4"
        self.store.asset(self.other).write_bytes(b"remaining clip")
        self.shot = new_shot(dict(title="门外的灯光"))
        self.take = dict(id=uid(),file=self.file,source="本地导入",segmentFile=self.file)
        self.shot.update(takes=[self.take,dict(id=uid(),file=self.other,segmentFile=self.file,source="万相")],
                         selected=self.take["id"],segment=1)
        self.store.update(self.pid,lambda p:p.update(shots=[self.shot]))

    def list(self):
        response = self.client.get("/api/videos")
        self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        return {row["id"]:row for row in response.json}

    def remove(self, api, info):
        return self.client.delete(api, headers=self.headers, json={"stamp":info["stamp"]})

    def preview_batch(self, ids):
        return self.client.post("/api/videos/deletion", headers=self.headers, json={"ids":ids})

    def delete_batch(self, ids, stamp):
        return self.client.delete("/api/videos", headers=self.headers, json={"ids":ids, "stamp":stamp})

    def film(self, kind="export", destination=None):
        jid = self.store.add_job(self.pid,None,kind,"")
        self.store.set_job(jid,"done","成片已导出",json.dumps({"project":destination} if destination else {}))
        dest = self.root/"exports"/jid
        dest.mkdir()
        (dest/"film.mp4").write_bytes(b"finished film")
        (dest/"subtitles.srt").write_text("subtitle","utf8")
        return jid

    def test_catalog_deduplicates_and_maps_current_archived_retained_and_unassigned_files(self):
        orphan = "media/"+uid()+".mp4"
        self.store.asset(orphan).write_bytes(b"old clip")
        jid = self.film()
        retained = self.film()
        self.store.delete_job(retained)
        folder = self.root/"runs"/uid()
        folder.mkdir()
        (folder/"video.mp4").write_bytes(b"temporary")
        saved = self.list()
        self.assertEqual(len(saved),5)
        self.assertEqual({u["kind"] for u in saved[self.key]["uses"]},{"分镜版本","片段原片"})
        self.assertTrue(saved[self.key]["uses"][0]["selected"])
        self.assertIn("V1",saved[self.key]["uses"][0]["title"])
        self.assertEqual(saved[video_library.media_key(orphan)]["uses"][0]["project"],"")
        self.assertEqual(saved["export-"+retained]["uses"][0]["project"],self.pid)
        name = self.store.read(self.pid)["name"]
        self.agent.delete_projects([dict(id=self.pid)],False)
        self.assertEqual(self.list()["export-"+jid]["uses"][0]["projectName"],name)
        with self.client.get("/api/videos/export-"+jid+"/file") as response:
            self.assertEqual(response.data,b"finished film")

    def test_favorite_persists_and_preview_does_not_select_another_version(self):
        before = self.store.read(self.pid)
        api="/api/videos/"+video_library.media_key(self.other)
        for _ in range(2):
            self.assertEqual(self.client.put(api+"/favorite",headers=self.headers,json={"favorite":True}).status_code,200)
        new_app = create_app(self.root)
        self.assertTrue(next(v for v in new_app.test_client().get("/api/videos").json if v["id"]==api.split("/")[-1])["favorite"])
        with self.client.get(api+"/file",headers={"Range":"bytes=0-3"}) as response:
            self.assertEqual((response.status_code,response.data),(206,b"rema"))
        self.assertEqual(self.store.read(self.pid),before)
        self.client.put(api+"/favorite",headers=self.headers,json={"favorite":False})
        self.assertFalse(self.list()[api.split("/")[-1]]["favorite"])
        self.assertEqual(self.client.put(api+"/favorite",headers=self.headers,json={"favorite":"yes"}).status_code,400)
        self.assertEqual(self.client.put(api+"/favorite",json={"favorite":True}).status_code,403)
        self.assertEqual(self.client.get("/api/videos/not-a-video/file").status_code,404)

    def test_delete_checks_stale_usage_and_removes_only_the_confirmed_file(self):
        self.client.put(self.api+"/favorite",headers=self.headers,json={"favorite":True})
        info = self.client.get(self.api+"/deletion").json
        self.assertEqual([u["role"] for u in info["affected"]],["version","original"])
        self.assertTrue(info["affected"][0]["selected"])
        self.store.update(self.pid,lambda p:p["shots"][0].update(title="新的分镜名称"))
        self.assertEqual(self.remove(self.api,info).status_code,409)
        self.assertTrue(self.store.asset(self.file).is_file())
        jid = self.film()
        info = self.client.get(self.api+"/deletion").json
        for _ in range(2):
            self.assertEqual(self.remove(self.api,info).status_code,200)
        self.assertNotIn(self.key,self.list())
        self.assertEqual(self.client.get(self.api+"/file").status_code,404)
        shot = self.store.read(self.pid)["shots"][0]
        self.assertIsNone(shot["selected"])
        self.assertEqual([t["file"] for t in shot["takes"]],[self.other])
        self.assertNotIn("segmentFile",shot["takes"][0])
        self.assertTrue(self.store.asset(self.other).is_file())
        self.assertTrue((self.root/"exports"/jid/"film.mp4").is_file())
        film_api="/api/videos/export-"+jid
        self.assertEqual(self.remove(film_api,self.client.get(film_api+"/deletion").json).status_code,200)
        row=next(j for j in self.client.get("/api/history").json if j["id"]==jid)
        self.assertTrue(row["videoDeleted"])
        self.assertEqual(self.client.get("/api/exports/"+jid+"/film.mp4").status_code,404)
        with self.client.get("/api/exports/"+jid+"/subtitles.srt") as response:
            self.assertEqual(response.data,b"subtitle")

    def test_running_export_pins_exact_source_and_locked_file_rolls_back(self):
        jid = self.store.add_job(self.pid,None,"export","",video_inputs=[self.file])
        info=self.client.get(self.api+"/deletion").json
        self.assertTrue(info["busy"])
        self.assertEqual(self.remove(self.api,info).status_code,409)
        other_api="/api/videos/"+video_library.media_key(self.other)
        self.assertFalse(self.client.get(other_api+"/deletion").json["busy"])
        self.store.set_job(jid,"done","")
        self.client.put(self.api+"/favorite",headers=self.headers,json={"favorite":True})
        info = self.client.get(self.api+"/deletion").json
        with patch.object(Path,"rename",side_effect=PermissionError("locked")):
            self.assertEqual(self.remove(self.api,info).status_code,409)
        self.assertTrue(self.list()[self.key]["favorite"])
        self.assertEqual(self.store.read(self.pid)["shots"][0]["selected"],self.take["id"])

    def test_shared_clip_lists_every_project_and_the_affected_edit_plan(self):
        initial = self.client.get(self.api+"/deletion").json
        other = self.client.post("/api/projects",headers=self.headers,json={"name":"第二个项目"}).json["id"]
        shot = new_shot({"title":"另一处灯光"})
        shot.update(takes=[self.take],selected=self.take["id"])
        self.store.update(other,lambda p:p.update(shots=[shot]))
        edit = self.store.add_job(other,None,"autocut","")
        self.store.set_job(edit,"done","",json.dumps({"sources":[{"file":self.file}]}))
        film = self.film("quick",other)
        entries = self.list()
        self.assertEqual({u["project"] for u in entries[self.key]["uses"]},{self.pid,other})
        self.assertEqual(entries["export-"+film]["uses"][0]["project"],other)
        self.assertEqual(self.remove(self.api,initial).status_code,409)
        info = self.client.get(self.api+"/deletion").json
        self.assertEqual({u["project"] for u in info["affected"] if u["selected"]},{self.pid,other})
        self.assertEqual(info["plans"],1)
        self.assertEqual(set(self.remove(self.api,info).json["projects"]),{self.pid,other})
        for pid in [self.pid,other]:
            self.assertIsNone(self.store.read(pid)["shots"][0]["selected"])
        self.assertIn("export-"+film,self.list())

    def test_batch_deletes_shared_original_versions_and_export_in_one_project_revision(self):
        film, keep = self.film(), self.film()
        edit = self.store.add_job(self.pid,None,"autocut","")
        self.store.set_job(edit,"done","",json.dumps({"sources":[{"file":self.file},{"file":self.other}]}))
        self.client.put(self.api+"/favorite",headers=self.headers,json={"favorite":True})
        other_key = video_library.media_key(self.other)
        keys = [self.key,other_key,"export-"+film,self.key]
        revision = self.store.read(self.pid)["revision"]
        preview = self.preview_batch(keys)
        self.assertEqual(preview.status_code,200)
        plan = preview.json
        self.assertEqual(plan["size"],10 + len(b"remaining clip") + len(b"finished film"))
        self.assertEqual(plan["plans"],1)
        first, second, exported = plan["videos"]
        self.assertTrue(first["favorite"])
        self.assertEqual([(u["version"],u["role"]) for u in first["affected"]],[(1,"version"),(2,"original")])
        self.assertEqual(second["affected"][0]["version"],2)
        self.assertEqual(exported["id"],"export-"+film)
        result = self.delete_batch(list(reversed(keys)),plan["stamp"])
        self.assertEqual(result.json,dict(deleted=3,projects=[self.pid]))
        project = self.store.read(self.pid)
        self.assertEqual((project["revision"],project["shots"][0]["takes"],project["shots"][0]["selected"]),(revision+1,[],None))
        self.assertEqual(set(self.list()),{"export-"+keep})
        self.assertTrue((self.root/"exports"/film/"subtitles.srt").is_file())
        self.assertEqual(self.delete_batch(keys,plan["stamp"]).json,dict(deleted=0,projects=[]))

    def test_batch_rechecks_exact_selection_usage_and_concurrent_removal(self):
        keys = [video_library.media_key(self.other),self.key]
        for invalid in ([],None,[[]],["../outside.mp4"],"all"):
            self.assertGreaterEqual(self.preview_batch(invalid).status_code,400)
        self.assertEqual(self.client.delete("/api/videos",json={"ids":keys}).status_code,403)
        plan = self.preview_batch(keys).json
        self.assertEqual(self.delete_batch(keys[:1],plan["stamp"]).status_code,409)
        self.client.put(self.api+"/favorite",headers=self.headers,json={"favorite":True})
        self.assertEqual(self.delete_batch(keys,plan["stamp"]).status_code,409)
        stamp = self.preview_batch(keys).json["stamp"]
        job = self.store.add_job(self.pid,None,"export","",video_inputs=[self.file])
        self.assertEqual(self.delete_batch(keys,stamp).status_code,409)
        self.assertEqual([bool(v["busy"]) for v in self.preview_batch(keys).json["videos"]],[False,True])
        self.assertTrue(all(k in self.list() for k in keys))
        self.store.set_job(job,"done","")
        self.remove(self.api,self.client.get(self.api+"/deletion").json)
        self.assertEqual(self.delete_batch(keys,stamp).status_code,409)
        self.assertTrue(self.store.asset(self.other).is_file())

    def test_batch_restores_every_staged_file_when_a_later_file_is_locked(self):
        keys = [self.key,video_library.media_key(self.other)]
        before = self.store.read(self.pid)
        self.client.put(self.api+"/favorite",headers=self.headers,json={"favorite":True})
        stamp = self.preview_batch(keys).json["stamp"]
        rename = Path.rename
        def lock_second(source, target):
            if source == self.store.asset(self.other):
                self.assertFalse(self.store.asset(self.file).exists())
                raise PermissionError("locked")
            return rename(source,target)
        with patch.object(Path,"rename",lock_second):
            self.assertEqual(self.delete_batch(keys,stamp).status_code,409)
        self.assertEqual(self.store.read(self.pid),before)
        self.assertEqual(self.store.asset(self.file).read_bytes(),b"0123456789")
        self.assertTrue(self.list()[self.key]["favorite"])
        self.assertEqual(list((self.root/"cache/video-removals").glob("*.mp4")),[])
        self.assertEqual(self.delete_batch(keys,stamp).json["deleted"],2)

    def test_restart_recovers_interrupted_removal_on_either_side_of_commit(self):
        stage=self.root/"cache/video-removals"
        stage.mkdir(parents=True)
        pending=stage/(self.key+".mp4")
        self.store.asset(self.file).rename(pending)
        create_app(self.root)
        self.assertTrue(self.store.asset(self.file).is_file())
        self.store.asset(self.file).rename(pending)
        with self.store.db(write=True) as con:
            con.execute("INSERT INTO video_marks VALUES(?,1)",(self.key,))
        create_app(self.root)
        self.assertFalse(pending.exists())
        self.assertFalse(self.store.asset(self.file).exists())

    @unittest.skipUnless(export.ffmpeg(),"需要 FFmpeg")
    def test_poster_comes_from_video_and_is_cached(self):
        export.command([export.ffmpeg(),"-nostdin","-loglevel","error","-y","-f","lavfi","-i",
                        "color=blue:s=96x64:r=12:d=1","-c:v","libx264",str(self.store.asset(self.file))])
        target=video_library.poster(self.store,self.key)
        with Image.open(target) as image:
            r,g,b=image.convert("RGB").resize((1,1)).getpixel((0,0))
            self.assertGreater(b,max(r,g)+160)
        with patch.object(export,"command",side_effect=AssertionError("should reuse poster")):
            with self.client.get(self.api+"/poster") as response:
                self.assertEqual(response.data,target.read_bytes())
