import io
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import create_app
from studio import autocut, export
from studio.store import Problem, new_project, new_shot, uid
from studio.vision import prompt_attachments, visual_turns
from studio.wan_tool import atomic_json
from test_soundtrack import amplitudes


@unittest.skipUnless(export.ffmpeg(), "需要 FFmpeg")
class AutoCutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        area = tempfile.TemporaryDirectory()
        cls.addClassCleanup(area.cleanup)
        cls.movies = []
        for i, (color, second, hz) in enumerate((("red","blue",420),("green","yellow",820))):
            movie = Path(area.name) / f"{i}.mp4"
            export.command([export.ffmpeg(), "-nostdin","-v","error","-f","lavfi","-i",
                            f"color=c={color}:s=144x96:d=2:r=24","-f","lavfi","-i",f"sine=f={hz}:d=3",
                            "-vf",f"drawbox=x=0:y=0:w=iw:h=ih:c={second}:t=fill:enable='gte(t,1)'",
                            "-af","volume=0:enable='lt(t,0.5)'","-c:v","libx264","-g","12","-c:a","aac",str(movie)])
            cls.movies.append(movie)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app=create_app(tmp.name)
        self.store,self.agent=self.app.extensions["studio"]
        self.client=self.app.test_client()
        self.headers={"X-Studio-Token":re.search(r'name="studio-session" content="([^"]+)',self.client.get("/").text)[1]}
        project=new_project({"name":"剪辑测试","quality":"480P","ratio":"1:1"})
        self.selected={}
        for i,movie in enumerate(self.movies,1):
            shot=new_shot({"title":f"镜头 {i}","line":f"台词{i}","duration":5})
            take=uid()
            key="media/"+take+".mp4"
            shutil.copyfile(movie,self.store.asset(key))
            shot.update(takes=[{"id":take,"file":key,"source":"本地导入"}],selected=take)
            self.selected[shot["id"]]=take
            project["shots"].append(shot)
        project["shots"].append(new_shot({"title":"待生成"}))
        with self.store.db(write=True) as con:
            self.project=self.store.put(con,project)
        self.pid=project["id"]
        self.url="/api/projects/"+self.pid
        self.clips=[{"source":2,"from":18,"to":30,"caption":"回望","reason":"先看人物反应"},
                    {"source":1,"from":30,"to":48,"caption":"到家","reason":"落在最后动作"}]

    def start(self):
        with patch.object(self.agent,"require_ready"),patch.object(self.agent,"launch") as launch:
            response=self.client.post(self.url+"/jobs",headers=self.headers,json={"kind":"autocut","revision":self.project["revision"],
                "edit":{"versions":self.selected,"pace":"紧凑快剪","target":2,"notes":"先看人物反应","captions":False,
                        "audioMix":{"original":100,"narration":0,"music":0},"narrationSource":"file"}})
        self.assertEqual(response.status_code,201,response.json)
        jid=response.json["id"]
        launch.assert_called_once_with(jid,new=True)
        return jid,self.store.root/"runs"/jid

    def finish(self,jid,folder,clips):
        atomic_json(folder/"result.json",{"clips":clips})
        self.client.get(self.url+"/jobs")
        return self.client.get("/api/jobs/"+jid+"/edit-plan")

    def test_analysis_uses_video_stream_frames_silence_and_selected_versions(self):
        jid,folder=self.start()
        meta=json.loads((folder/"input.json").read_text("utf8"))
        self.assertEqual([s["frames"] for s in meta["sources"]],[48,48])  # Audio is longer, shot length is 5.
        self.assertTrue(all(s["quiet"] and s["quiet"][0][1]>.4 for s in meta["sources"]))
        self.assertTrue(all(s["samples"][0]==0 and s["samples"][-1]>=46 for s in meta["sources"]))
        with self.assertRaises(Problem):
            prompt_attachments(folder,False)
        text,image=prompt_attachments(folder,True)
        ctx=json.loads(text["resource"]["text"])
        self.assertEqual(ctx["notes"],"先看人物反应")
        self.assertNotIn("file",ctx["sources"][0])
        self.assertIn("from",ctx["taskInstructions"])
        self.assertEqual(image["type"],"image")
        with Image.open(folder/"cut-1.jpg") as sheet:
            self.assertGreater(sheet.getpixel((84,55))[0],220)
            self.assertGreater(sheet.getpixel((4*autocut.CELL[0]+84,55))[2],220)
        bad=self.finish(jid,folder,[{**self.clips[0],"to":49}])
        self.assertEqual(bad.status_code,409)
        self.assertIn("实际时长",self.store.job(jid)["message"])
        plan=self.finish(jid,folder,self.clips).json["plan"]
        self.assertEqual((plan["clips"],plan["version"]),(self.clips,1))
        self.assertEqual(self.store.read(self.pid)["shots"],self.project["shots"])
        self.assertEqual(self.client.post("/api/jobs/"+jid+"/adopt",headers=self.headers,json={}).status_code,409)

    def test_model_and_manual_edits_validate_intervals_and_export_real_picture_sound_and_subtitles(self):
        jid,folder=self.start()
        self.finish(jid,folder,self.clips)
        url="/api/jobs/"+jid+"/edit-plan"
        def save(version,clips):
            return self.client.patch(url,headers=self.headers,json={"version":version,"clips":clips})
        for bad in ([],[{**self.clips[0],"source":99}],[{**self.clips[0],"from":False}],
                    [{**self.clips[0],"to":19.2}],[self.clips[0],self.clips[0]]):
            self.assertEqual(save(1,bad).status_code,400,bad)
        updated=[{**self.clips[0],"to":26},self.clips[1]]
        self.assertEqual(save(1,updated).json["plan"]["version"],2)
        self.assertEqual(save(1,self.clips).status_code,409)
        self.assertEqual(create_app(self.store.root).test_client().get(url).json["plan"]["clips"],updated)
        data={"mode":"film","revision":self.project["revision"],"editJob":jid,"planVersion":1}
        self.assertEqual(self.client.post(self.url+"/assemble",headers=self.headers,json=data).status_code,409)
        data["planVersion"]=2
        foreign=self.store.list_projects()[-1]["id"]
        if foreign==self.pid: foreign=next(p["id"] for p in self.store.list_projects() if p["id"]!=self.pid)
        self.assertEqual(self.client.post("/api/projects/"+foreign+"/assemble",headers=self.headers,
                                          json={"editJob":jid,"planVersion":2}).status_code,404)
        out=self.client.post(self.url+"/assemble",headers=self.headers,json=data)
        self.assertEqual(out.status_code,202,out.json)
        export_id=out.json["id"]
        deadline=time.monotonic()+25
        while self.store.job(export_id)["status"]=="running" and time.monotonic()<deadline: time.sleep(.04)
        job=self.store.job(export_id)
        self.assertEqual(job["status"],"done",job["message"])
        record=json.loads(job["result"])["versions"]
        self.assertEqual([r["from"] for r in record],[18,30])
        dest=self.store.root/"exports"/export_id
        captions=(dest/"subtitles.srt").read_text("utf-8-sig")
        self.assertIn("00:00:00,000 --> 00:00:00,333\n回望",captions)
        self.assertIn("00:00:00,333 --> 00:00:01,083\n到家",captions)
        for sec,channel,frequency in ((.05,1,820),(.5,2,420)):
            raw=subprocess.check_output([export.ffmpeg(),"-nostdin","-v","error","-ss",str(sec),"-i",str(dest/"film.mp4"),
                                         "-frames:v","1","-c:v","png","-f","image2pipe","pipe:1"],
                                        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            with Image.open(io.BytesIO(raw)) as im:
                rgb=im.convert("RGB").getpixel((im.width//2,im.height//2))
                self.assertGreater(rgb[channel],min(rgb)+90,rgb)
            expected,other=amplitudes(dest/"film.mp4",sec,[frequency,1240-frequency])
            self.assertGreater(expected,10*other)
        frames=export.command([export.ffmpeg(),"-nostdin","-v","error","-i",str(dest/"film.mp4"),
                               "-map","0:V:0","-c","copy","-f","framecrc","-"]).stdout
        self.assertEqual(len([s for s in frames.splitlines() if s.startswith("0,")]),26)
        self.assertEqual(self.store.read(self.pid)["shots"],self.project["shots"])
        self.store.update(self.pid,lambda p:p["shots"].pop(0))
        self.assertEqual(self.client.post(self.url+"/assemble",headers=self.headers,
                                          json={"editJob":jid,"planVersion":2}).status_code,409)

    def test_multi_turn_contact_sheets_and_target_cap(self):
        sources=[{"number":i+1,"sheet":i+1,"frames":48,"line":""} for i in range(11)]
        context={"kind":"autocut","sources":sources,"referenceLabels":[]}
        parts=[{"type":"resource","resource":{"text":json.dumps(context)}}]+[{"type":"image","label":i} for i in range(11)]
        turns=visual_turns("/studio-task",parts)
        self.assertEqual([sum(b["type"]=="image" for b in t) for t in turns],[10,1,0])
        with self.assertRaisesRegex(Problem,"目标时长"):
            autocut.clips_for(sources,[{"source":1,"from":0,"to":48}],1)
        self.assertEqual(len(autocut.clips_for(sources,[{"source":1,"from":0,"to":5},{"source":1,"from":8,"to":10}])),2)

    def test_preview_follows_two_dialogue_revisions_without_waiting_for_a_poll(self):
        jid,folder=self.start()
        path="/api/jobs/"+jid+"/edit-plan"
        def write(clips):
            atomic_json(folder/"result.json",{"clips":clips})
        def preview():
            return self.app.test_client().get(path).json["plan"]
        write(self.clips)
        self.assertEqual(preview()["version"],1)
        second=[{**self.clips[1],"from":12,"caption":""}]
        write(second)
        with ThreadPoolExecutor(max_workers=4) as pool:
            versions=list(pool.map(lambda _:preview(),range(4)))
        self.assertTrue(all((p["version"],p["clips"])==(2,second) for p in versions))
        third=[{**second[0],"to":36},self.clips[0]]
        write(third)
        data={"mode":"film","revision":self.project["revision"],"editJob":jid,"planVersion":2}
        self.assertEqual(self.client.post(self.url+"/assemble",headers=self.headers,json=data).status_code,409)
        self.assertFalse(any(j["kind"]=="export" for j in self.store.jobs(self.pid)))
        self.client.get(self.url+"/jobs")
        for client in (self.client,create_app(self.store.root).test_client()):
            plan=client.get(path).json["plan"]
            self.assertEqual((plan["version"],plan["clips"]),(3,third))

    def test_manual_cuts_survive_unchanged_or_incomplete_dialogue_results(self):
        jid,folder=self.start()
        path="/api/jobs/"+jid+"/edit-plan"
        self.finish(jid,folder,self.clips)
        manual=[{**self.clips[0],"from":20}]
        def save(version,clips):
            return self.client.patch(path,headers=self.headers,json={"version":version,"clips":clips})
        self.assertEqual(save(1,manual).json["plan"]["manualClips"],manual)
        output=folder/"result.json"
        output.write_text(json.dumps({"clips":self.clips},sort_keys=True,indent=2),encoding="utf-8-sig")
        self.assertEqual(create_app(self.store.root).test_client().get(path).json["plan"]["clips"],manual)
        for raw in ('{"clips":[',json.dumps({"clips":[{**self.clips[0],"to":200}]})):
            output.write_text(raw,encoding="utf8")
            self.client.get(self.url+"/jobs")
            record=self.client.get(path).json
            self.assertTrue(record["notice"])
            self.assertEqual((record["plan"]["version"],record["plan"]["clips"]),(2,manual))
            self.assertEqual(self.store.job(jid)["status"],"done")
        revised=[{**self.clips[1],"caption":"","reason":"保留结尾"}]
        atomic_json(output,{"clips":revised})
        self.assertEqual(save(2,manual).status_code,409)
        record=self.client.get(path).json
        self.assertFalse(record["notice"])
        self.assertEqual((record["plan"]["version"],record["plan"]["clips"],record["plan"]["manualClips"]),
                         (3,revised,manual))
        # A manual save remains active until the dialogue actually changes again.
        self.assertEqual(save(3,manual).json["plan"]["version"],4)
        self.assertEqual(self.client.get(path).json["plan"]["clips"],manual)
        atomic_json(output,{"clips":self.clips})
        self.agent.sync(self.store.job(jid))
        self.assertEqual(json.loads(self.store.job(jid)["result"])["version"],5)

    def test_existing_task_recovers_dialogue_revision_and_keeps_saved_manual_cuts(self):
        jid,folder=self.start()
        path="/api/jobs/"+jid+"/edit-plan"
        meta=json.loads((folder/"input.json").read_text("utf8"))
        old=autocut.result(meta,{"clips":self.clips})
        revised=[{**self.clips[0],"from":0,"caption":""}]
        atomic_json(folder/"result.json",{"clips":revised})
        for version in (1,2):
            with self.store.db(write=True) as con:
                con.execute("UPDATE jobs SET status='done',result=? WHERE id=?",
                            (json.dumps({**old,"version":version}),jid))
            recovered=self.client.get(path).json["plan"]
            self.assertEqual((recovered["version"],recovered["clips"]),(version+1,revised))
            self.assertEqual(recovered["dialogueClips"],revised)
            self.assertEqual(recovered.get("manualClips"),self.clips if version==2 else None)
            self.assertEqual(self.client.get(path).json["plan"],recovered)

    def test_trimming_a_dubbed_shot_keeps_the_matching_part_of_the_voice(self):
        project=self.store.read(self.pid)
        project["narrationSource"]="shots"
        shot=project["shots"][0]
        shot["duration"]=2
        key="media/"+uid()+".wav"
        export.command([export.ffmpeg(),"-nostdin","-v","error","-f","lavfi","-i","sine=f=340:d=1",
                        "-f","lavfi","-i","sine=f=920:d=1","-filter_complex","[0:a][1:a]concat=n=2:v=0:a=1",
                        "-c:a","pcm_s16le",str(self.store.asset(key))])
        shot["dubbing"]={"file":key,"text":shot["line"],"duration":2}
        meta=autocut.prepare(project,{"versions":{shot["id"]:shot["selected"]}})
        s=meta["sources"][0]
        s.update(frames=48,stamp=autocut.source_stamp(self.store.asset(s["file"])))
        plan=autocut.result(meta,{"clips":[{"source":1,"from":24,"to":48,"caption":"最后一句"}]})
        autocut.apply(project,plan,self.store.asset)
        dest=self.store.root/"dub-edit"
        export.compose(project,dest,self.store.asset,lambda _:None,False,levels={"original":0,"music":0,"narration":100})
        first,second,original=amplitudes(dest/"film.mp4",.2,[340,920,420])
        self.assertGreater(second,1000)
        self.assertLess(max(first,original),second/20)

    def test_silent_video_with_black_opening_and_more_than_one_row_of_frames(self):
        source=self.store.root/"silent.mp4"
        export.command([export.ffmpeg(),"-nostdin","-v","error","-f","lavfi","-i","color=black:s=96x64:r=12:d=13",
                        "-vf","drawbox=w=iw:h=ih:c=white:t=fill:enable='gte(t,1)'","-an","-c:v","libx264",str(source)])
        image,info=autocut.sample_source(source,self.store.root)
        self.assertEqual(info["frames"],13*24)
        self.assertEqual(len(info["samples"]),10)
        self.assertEqual(info["quiet"],[])
        self.assertTrue(any(a==0 and .75<=b<=1.25 for a,b in info["black"]),info["black"])
        self.assertTrue(any(.75<=t<=1.25 for t in info["sceneChanges"]),info["sceneChanges"])
        with Image.open(image) as sheet:
            self.assertEqual(sheet.height,2*(autocut.CELL[1]+20))
