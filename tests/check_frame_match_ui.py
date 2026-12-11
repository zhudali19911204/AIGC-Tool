"""Verify shot continuation and optimization in WebView2 with local fixtures."""
import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from studio import export, wan_tool
from studio.assets import add_asset
from studio.store import new_shot, uid
from werkzeug.serving import WSGIRequestHandler, make_server
import webview


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def main():
    with tempfile.TemporaryDirectory() as temp:
        app = create_app(Path(temp) / "data")
        store, agent = app.extensions["studio"]
        pid = store.list_projects()[0]["id"]
        before, middle, after = [new_shot({"title": name, "duration": 2}) for name in ("伸手", "推门", "进门")]
        take = {"id": uid(), "file": "media/" + uid() + ".mp4", "source": "本地导入"}
        args = [export.ffmpeg(), "-nostdin", "-loglevel", "error"]
        for color in ("red", "blue", "lime"):
            args += ["-f", "lavfi", "-i", f"color=c={color}:s=96x64:r=24:d=1"]
        export.command([*args, "-filter_complex", "concat=n=3:v=1:a=0", "-c:v", "libx264", str(store.asset(take["file"]))])
        before.update(takes=[take], selected=take["id"], segment=1)
        middle["segment"] = 2
        inside = new_shot(dict(title="门缓缓打开", duration=2, visual="门被推开"))
        inside["segment"] = 2
        later = {**take, "id":uid()}
        after.update(takes=[take, later], selected=take["id"], segment=3)
        with store.db(write=True) as db:
            for name, category, color in (("大力","character","red"), ("女主柳如烟","character","blue"), ("公司停车场","scene","green")):
                aid = uid()
                file = f"media/{aid}.png"
                Image.new("RGB", (320,320), color).save(store.asset(file))
                add_asset(db, aid, dict(name=name, category=category, prompt=name), file, "本地导入")
                middle["assetIds"].append(aid)
        store.update(pid, lambda p:p.update(shots=[before, middle, inside, after], quality="480P",
                                           script="门内招手，门外回应，两人一同进门。"))
        app.view_functions["settings"] = lambda: {**agent.providers(), "hasKey":True, "qwen":True}
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        win = webview.create_window("衔接画面验证", f"http://127.0.0.1:{server.server_port}", hidden=True)
        js = win.evaluate_js
        failures = []

        def wait(expr):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if js(expr):
                    return
                time.sleep(.06)
            state = js("""JSON.stringify({open:document.querySelector('dialog')?.open,title:document.querySelector('dialog h2')?.textContent,toast:document.querySelector('#toast')?.textContent,
                error:document.querySelector('.modal-error')?.textContent,status:document.querySelector('[data-frame-status]')?.textContent,
                images:Array.from(document.querySelectorAll('dialog img'),i=>[i.alt,i.complete,i.naturalWidth]),
                video:Array.from(document.querySelectorAll('dialog video'),v=>[v.currentSrc,v.readyState,v.networkState,v.error?.message])})""")
            raise AssertionError((expr, state))

        def click(selector):
            node = f"document.querySelector({json.dumps(selector)})"
            wait(f"{node}?.getClientRects().length && !{node}.disabled && !{node}.dataset.busy")
            js(node + ".click()")

        def check_preview_transport():
            # A hidden WebView can suspend animation. Step a playback frame between press and release.
            js("""window.previewClock = {original: window.requestAnimationFrame};
                window.requestAnimationFrame = callback => {
                    previewClock.start ??= performance.now();
                    previewClock.frame = callback;
                    return 0;
                }; true""")

            def click_across_frame(action, elapsed):
                stable = js("""(([action, elapsed]) => {
                    const button = document.querySelector('.transport [data-do='+action+']');
                    const rect = button.getBoundingClientRect();
                    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
                    const pressed = document.elementFromPoint(x, y);
                    previewClock.frame(previewClock.start + elapsed);
                    if (!button.contains(pressed) || pressed !== document.elementFromPoint(x, y)) return false;
                    pressed.dispatchEvent(new MouseEvent('click', {bubbles:true, clientX:x, clientY:y}));
                    return true;
                })(%s)""" % json.dumps([action, elapsed]))
                assert stable, f"Preview progress replaced the pressed {action} target"

            try:
                click('.transport [data-do=play]')
                wait("typeof previewClock.frame === 'function'")
                click_across_frame("mute", 100)
                wait("document.querySelector('#screen-video').muted")
                click_across_frame("play", 200)
                wait("document.querySelector('#screen-video').paused")
                position = js("document.querySelector('#scrub').value")
                js("previewClock.frame(previewClock.start + 500)")
                assert float(position) > 0 and js("document.querySelector('#scrub').value") == position
                click('.transport [data-do=mute]')
                assert not js("document.querySelector('#screen-video').muted")
            finally:
                js("window.requestAnimationFrame = previewClock.original; delete window.previewClock")

        def drag_on_scene(start, end):
            # The hidden WebView has no hardware pointer to capture. Deliver its drag events to the map.
            js("""(([start,end])=>{
                const map=document.querySelector('.blocking-map'),r=map.querySelector('img').getBoundingClientRect();
                map.setPointerCapture=()=>{};
                try {
                    for(const [type,[x,y]] of [['pointerdown',start],['pointermove',end],['pointerup',end],['lostpointercapture',end]]){
                        map.dispatchEvent(new PointerEvent(type,{bubbles:true,pointerId:1,button:0,clientX:r.left+x*r.width,clientY:r.top+y*r.height}));
                        const next=map.querySelector('img').getBoundingClientRect();
                        if(Math.abs(r.left-next.left)>1||Math.abs(r.top-next.top)>1)throw Error('Scene image moved while positioning a character');
                    }
                } finally {delete map.setPointerCapture}
            })(%s)""" % json.dumps([start,end]))

        def check_inspector_scroll():
            layout = js("""(() => {
                const panel = document.querySelector('#inspector');
                const left = document.querySelector('.timeline');
                const right = document.querySelector('.inspector');
                const page = document.scrollingElement;
                const bottom = el => el.getBoundingClientRect().bottom;
                const leftBottom = bottom(left), rightBottom = bottom(right);
                panel.scrollTop = panel.scrollHeight;
                const result = {
                    aligned: Math.abs(leftBottom - rightBottom) <= 1 && rightBottom <= innerHeight,
                    pageFits: page.scrollHeight === page.clientHeight && page.scrollWidth === page.clientWidth,
                    scrolled: panel.scrollTop > 0 && window.scrollY === 0 && bottom(left) === leftBottom,
                    reachable: bottom(panel.querySelector('[data-do=generate]')) <= bottom(panel)
                };
                panel.scrollTop = 0;
                return result;
            })()""")
            assert all(layout.values()), layout

        def check_segment_versions():
            shots = [new_shot({"title":f"分镜 {i+1}", "duration":2}) for i in range(5)]
            clip = store.asset(take["file"]).read_bytes()
            for i, shot in enumerate(shots):
                versions = []
                for job, model in (("wan", "万相"), ("happy", "HappyWan"), ("partial", "万相")):
                    if job == "partial" and i in (2, 3):
                        continue
                    tid = uid()
                    file = f"media/{tid}.mp4"
                    store.asset(file).write_bytes(clip)
                    versions.append(dict(id=tid, source=f"{model} · 片段 1", file=file, segmentJob=job))
                shot.update(segment=1, takes=versions, selected=versions[0]["id"])
            shots[-1]["selected"] = shots[-1]["takes"][1]["id"]
            store.update(pid, lambda p:p.update(shots=shots))
            click(f'#projects [data-do=project][data-id="{pid}"]')
            click(f'.shot-card[data-id="{shots[-1]["id"]}"]')
            click('[data-do=tab][data-tab=takes]')
            full = '.take-row.selected [data-do=segment-version]'
            wait(f"document.querySelector('{full}')?.textContent==='整段使用'")
            click(full)
            wait(f"document.querySelector('{full}')?.textContent==='整段使用中'")
            selected = [s["takes"][1]["id"] for s in shots]
            assert [s["selected"] for s in store.read(pid)["shots"]] == selected

            click(f'.shot-card[data-id="{shots[0]["id"]}"]')
            wait(f"document.querySelector('#screen-video')?.src.endsWith('{shots[0]['takes'][1]['file']}')")
            click('[data-do=assemble]')
            wait("document.querySelectorAll('dialog[open] [data-shot-version]').length===5")
            assert js("Array.from(document.querySelectorAll('[data-shot-version]'),s=>s.value)") == selected
            click('dialog [data-do=close]')

            partial = f'[data-do=segment-version][data-id="{shots[0]["takes"][2]["id"]}"]'
            wait(f"document.querySelector('{partial}')?.textContent==='应用到 3/5 镜'")
            click(partial)
            wait(f"document.querySelector('{partial}')?.textContent==='已用 3/5 镜'")
            for i in (0, 1, 4):
                selected[i] = shots[i]["takes"][2]["id"]
            assert [s["selected"] for s in store.read(pid)["shots"]] == selected
            selected[0] = shots[0]["takes"][0]["id"]
            click(f'[data-do=take][data-id="{selected[0]}"]')
            wait(f"document.querySelector('#screen-video')?.src.endsWith('{shots[0]['takes'][0]['file']}')")
            assert [s["selected"] for s in store.read(pid)["shots"]] == selected

        def check_optimization():
            def set_versions(p):
                p["shots"][1].update(takes=[take,later], selected=later["id"], visual="原画面",
                                     camera="原运镜", prompt="原提示词", line="请进。")
            store.update(pid, set_versions)
            click(f'#projects [data-do=project][data-id="{pid}"]')
            wait(f"document.querySelector('.shot-card.selected')?.dataset.id==='{before['id']}'")
            click(f'.shot-card[data-id="{middle["id"]}"]')
            wait(f"document.querySelector('.shot-card.selected')?.dataset.id==='{middle['id']}'")
            assert js("Array.from(document.querySelectorAll('#inspector .tabs button'),b=>b.textContent)") == ["镜头与提示词","高级","版本 2"]
            assert js("Array.from(document.querySelectorAll('#inspector [data-field]'),f=>f.dataset.field).sort()") == ["camera","duration","line","prompt","title","visual"]
            assert js("document.querySelectorAll('#inspector [data-do=optimize-shot]').length") == 1
            assert js("Array.from(document.querySelectorAll('#inspector img'),i=>i.alt)") == ["大力","女主柳如烟","公司停车场"]
            click('[data-do=tab][data-tab=takes]')
            wait("document.querySelectorAll('#inspector .take-row').length===2")
            click('[data-do=tab][data-tab=shot]')
            click('[data-do=optimize-shot]')
            wait("!!document.querySelector('dialog[open] [name=opt-notes]')")
            assert js("document.querySelector('dialog [name=opt-scope]').value") == "both"
            assert js("document.querySelector('dialog [name=opt-take]:checked').value") == later["id"]
            assert js("document.querySelectorAll('dialog .prompt-refs img').length") == 3
            click(f'dialog [name=opt-take][value="{take["id"]}"]')
            js("document.querySelector('[name=opt-notes]').value='结合两个版本保留运镜'")
            click('dialog [data-do=launch]')
            wait("!document.querySelector('#chat-view').hidden")
            job = next(j for j in store.jobs(pid) if j["kind"] == "optimize")
            folder = store.root / "runs" / job["id"]
            meta = json.loads((folder/"input.json").read_text("utf8"))
            assert meta["optimization"]["takeIds"] == [take["id"],later["id"]]
            assert meta["optimization"]["notes"] == "结合两个版本保留运镜"
            assert meta["shot"]["prompt"] == "原提示词"
            changes = {"visual":"大力向女主柳如烟推开停车场的门。", "camera":"从中景缓推至近景。",
                       "prompt":"大力与女主柳如烟从公司停车场进入画面，镜头随门缓推。"}
            wan_tool.atomic_json(folder/"result.json", {"contextId":meta["contextId"], "changes":changes})
            click(f'#chat-result [data-do=review][data-id="{job["id"]}"]')
            wait("document.querySelectorAll('dialog[open] .optimization-pair').length===3")
            view = js("document.querySelector('.optimization-preview').textContent")
            assert "原提示词" in view and changes["prompt"] in view and "V1、V2" in view
            assert store.read(pid)["shots"][1]["visual"] == "原画面"
            click('dialog [data-do=adopt]')
            wait("!document.querySelector('dialog').open && !!document.querySelector('.shot-card.selected')")
            assert js("document.querySelector('.shot-card.selected').dataset.id") == middle["id"]
            result = store.read(pid)["shots"][1]
            assert all(result[k] == v for k,v in changes.items())
            assert result["selected"] == later["id"] and result["line"] == "请进。"

            # Autosave both edits before switching views, then fill only the empty prompt.
            js("""(() => {
                for (const [field,text] of [['visual','大力向女主柳如烟挥手。'],['prompt','']]) {
                    const input=document.querySelector('#inspector [data-field='+field+']');
                    input.value=text; input.dispatchEvent(new Event('input',{bubbles:true}));
                }
            })()""")
            click('[data-do=tab][data-tab=takes]')
            click('[data-do=tab][data-tab=shot]')
            click('[data-do=optimize-shot]')
            wait("document.querySelector('dialog[open] [name=opt-scope]')?.value==='prompt'")
            click('dialog [data-do=launch]')
            wait("!document.querySelector('#chat-view').hidden")
            second = next(j for j in store.jobs(pid) if j["kind"]=="optimize" and j["id"]!=job["id"])
            folder = store.root / "runs" / second["id"]
            meta = json.loads((folder/"input.json").read_text("utf8"))
            assert meta["optimization"]["fields"] == ["prompt"]
            assert meta["shot"]["prompt"] == "" and meta["shot"]["visual"] == "大力向女主柳如烟挥手。"
            prompt = "公司停车场里，大力向女主柳如烟挥手，镜头缓缓推近。"
            wan_tool.atomic_json(folder/"result.json", {"contextId":meta["contextId"], "changes":{"prompt":prompt}})
            click(f'#chat-result [data-do=review][data-id="{second["id"]}"]')
            wait("document.querySelectorAll('dialog[open] .optimization-pair').length===1")
            assert store.read(pid)["shots"][1]["prompt"] == ""
            click('dialog [data-do=adopt]')
            wait(f"document.querySelector('#inspector [data-field=prompt]')?.value==={json.dumps(prompt)}")
            assert js("document.querySelector('.shot-card.selected').dataset.id")==middle["id"]
            assert js("document.querySelector('#inspector [data-field=visual]').value")==meta["shot"]["visual"]
            assert store.read(pid)["shots"][1]["selected"] == later["id"]

            # Previously created prompt-only jobs still open their own shot on adoption.
            old_id = agent.create(pid, "prompt", middle["id"])
            old_run = store.root/"runs"/old_id
            old = json.loads((old_run/"input.json").read_text("utf8"))
            old_text = "在公司停车场，大力推门迎接女主柳如烟。"
            wan_tool.atomic_json(old_run/"result.json", {"contextId":old["contextId"], "prompt":old_text})
            click(f'.shot-card[data-id="{before["id"]}"]')
            click('#nav [data-page=jobs]')
            click(f'[data-job="{old_id}"] [data-do=review]')
            click('dialog [data-do=adopt]')
            wait(f"document.querySelector('#inspector [data-field=prompt]')?.value==={json.dumps(old_text)}")
            assert js("document.querySelector('.shot-card.selected').dataset.id")==middle["id"]

            click(f'.shot-card[data-id="{inside["id"]}"]')
            click('[data-do=optimize-shot]')
            wait("document.querySelector('dialog[open] [name=opt-target]')?.value==='optimize'")
            def choose(name, value):
                js(f"""(() => {{
                    const input=document.querySelector('dialog [name={name}]');
                    input.value={json.dumps(value)}; input.dispatchEvent(new Event('change',{{bubbles:true}}));
                }})()""")
            js("document.querySelector('dialog [name=opt-notes]').value='接住上一镜的推门动作'")
            choose("opt-target", "optimize_segment")
            assert js("document.querySelector('dialog [name=opt-scope]').value")=="both"
            assert js("document.querySelectorAll('#opt-segment-sources li').length")==2
            assert js("document.querySelector('#opt-segment-sources li').textContent.includes('V2')")
            assert js("document.querySelectorAll('#opt-segment-sources .prompt-refs img').length")==3
            choose("opt-target", "optimize")
            assert js("document.querySelector('dialog [name=opt-notes]').value")=="接住上一镜的推门动作"
            choose("opt-target", "optimize_segment")
            # Reopen the confirmation after an intervening save in another window.
            store.update(pid, lambda p:p.update(brief="保持推门动作连贯"))
            click('dialog [data-do=launch]')
            wait("!!document.querySelector('dialog[open] .modal-error')?.textContent")
            assert js("document.querySelector('dialog [name=opt-target]').value")=="optimize_segment"
            assert js("document.querySelector('dialog [name=opt-notes]').value")=="接住上一镜的推门动作"
            click('dialog [data-do=launch]')
            wait("!document.querySelector('#chat-view').hidden")
            jobs=[j for j in store.jobs(pid) if j["kind"]=="optimize_segment"]
            assert len(jobs)==1 and jobs[0]["shot"]==inside["id"]
            job=jobs[0];folder=store.root/"runs"/job["id"]
            spec=json.loads((folder/"input.json").read_text("utf8"))
            assert [r["version"] for r in spec["versionReferences"]]==[2]
            assert (folder/"history-1.jpg").is_file() and (folder/"previous-frame.jpg").is_file()
            rows=[dict(id=middle["id"],changes=changes),
                  dict(id=inside["id"],changes=dict(visual="门沿着上一镜的方向打开。",camera="贴近门框向前推。",prompt="承接推门动作。"))]
            wan_tool.atomic_json(folder/"result.json",dict(contextId=spec["contextId"],shots=rows))
            click(f'#chat-result [data-do=review][data-id="{job["id"]}"]')
            wait("document.querySelectorAll('dialog[open] .optimization-shot').length===2")
            click('.optimization-shot:nth-of-type(2) summary')
            assert js("document.querySelectorAll('dialog details[open] .optimization-pair').length")==6
            assert js("document.querySelector('dialog [data-do=adopt]').textContent").strip()=="采用整段草案"
            assert store.read(pid)["shots"][1]["prompt"]==old_text
            click('dialog [data-do=close]')
            click('#nav [data-page=jobs]')
            click(f'[data-job="{job["id"]}"] [data-do=review]')
            click('dialog [data-do=adopt]')
            wait("document.querySelector('#inspector [data-field=prompt]')?.value==='承接推门动作。'")
            assert js("document.querySelector('.shot-card.selected').dataset.id")==inside["id"]
            assert store.read(pid)["shots"][1]["prompt"]==changes["prompt"]

        def check_single_shot():
            def prepare(p):
                position = next(i for i,s in enumerate(p["shots"]) if s["id"]==middle["id"])
                p["shots"][position]["duration"] = 1
                p["shots"][position-1].update(takes=[take],selected=take["id"])
                p["shots"][position+1].update(takes=[take,later],selected=take["id"])
                assert p["shots"][position+1]["id"]==inside["id"]
            store.update(pid,prepare)
            click(f'#projects [data-do=project][data-id="{pid}"]')
            wait(f"document.querySelector('.shot-card.selected')?.dataset.id==='{before['id']}'")
            click('[data-do=generate-shot]')
            wait("document.querySelector('dialog[open] [data-side=previous]')?.disabled")
            click('dialog [data-do=close]')
            click(f'.shot-card[data-id="{middle["id"]}"]')
            wait(f"document.querySelector('[data-do=generate-shot]')?.dataset.id==='{middle['id']}'")
            assert js("document.querySelector('[data-do=generate-shot]').getBoundingClientRect().bottom <= document.querySelector('[data-do=generate]').getBoundingClientRect().top")
            click('[data-do=generate-shot]')
            wait("document.querySelector('dialog[open] [data-do=launch]')?.dataset.kind==='video'")
            assert js("document.querySelector('#generation-model').value")=="wan3.0-video"
            js("const s=document.querySelector('#generation-model');s.value='happywan';s.dispatchEvent(new Event('change'))")
            assert "加速回填为 1 秒" in js("document.querySelector('dialog .modal-copy').textContent")
            assert js("document.querySelector('dialog [name=checkCamera]')===null")
            assert js("document.querySelectorAll('#shot-frame-options input:checked').length")==0
            assert js("Array.from(document.querySelectorAll('dialog .prompt-refs img'),i=>i.alt)")==["人物 · 大力","人物 · 女主柳如烟","场景 · 公司停车场"]
            js("document.querySelector('#shot-notes').value='保持低机位，动作放轻。'")
            click('#shot-frame-options [data-side=previous]')
            click('#shot-frame-options [data-side=next]')
            wait("Array.from(document.querySelectorAll('#shot-frame-options img'),im=>im.naturalWidth>0).every(Boolean)")
            assert js("document.querySelector('#shot-frame-options [data-frame-side=next]').src").find("shot="+inside["id"])>=0
            click('#shot-frame-options [data-side=previous]')
            store.update(pid,lambda p:next(s for s in p["shots"] if s["id"]==inside["id"]).update(selected=later["id"]))
            click('dialog [data-do=launch]')
            wait("!!document.querySelector('dialog[open] .modal-error')?.textContent")
            assert not js("document.querySelector('#shot-frame-options [data-side=next]').checked")
            assert js("document.querySelector('#shot-notes').value")=="保持低机位，动作放轻。"
            assert js("document.querySelector('#generation-model').value")=="happywan"
            assert js("document.querySelector('dialog [name=checkCamera]')===null")
            click('#shot-frame-options [data-side=next]')
            click('dialog [data-do=launch]')
            wait("!document.querySelector('#chat-view').hidden")
            jobs = [j for j in store.jobs(pid) if j["kind"]=="video"]
            assert len(jobs)==1 and jobs[0]["shot"]==middle["id"]
            folder=store.root/"runs"/jobs[0]["id"]
            spec=json.loads((folder/"input.json").read_text("utf8"))
            assert spec["videoModel"]=="happywan" and agent.providers()["videoModel"]=="wan3.0-video"
            assert set(spec["frameNeighbors"])=={"next"} and spec["frameNeighbors"]["next"]["take"]==later["id"]
            assert spec["shotNotes"]=="保持低机位，动作放轻。" and spec["timelineDuration"]==1
            assert len(spec["blockingGuides"])==1
            wan_tool.atomic_json(folder/"blocking-prompt.json",dict(contextId=spec["contextId"], shots=[
                {"id":middle["id"],"prompt":"大力、女主柳如烟从标记的位置起步，保持低机位。"}]))
            assert len(wan_tool.payload(folder,spec)["input"]["media"])==5

        def check_scene_grid():
            click('#nav [data-page=board]')
            click(f'.shot-card[data-id="{middle["id"]}"]')
            click('[data-do=tab][data-tab=advanced]')
            assert js("document.querySelector('[data-do=stage-check]')===null")
            click('[data-do=stage-grid-edit]')
            wait("document.querySelector('#scene-grid-form [data-grid-source=upload]')?.getAttribute('aria-pressed')==='true'")
            assert js("document.querySelector('[data-do=stage-save-grid]').disabled")
            js("""(() => {
                const canvas=document.createElement('canvas'), ctx=canvas.getContext('2d');
                canvas.width=180; canvas.height=90;
                for(let i=0;i<9;i++){ctx.fillStyle='hsl('+i*40+' 70% 50%)';ctx.fillRect((i%3)*60,Math.floor(i/3)*30,60,30)}
                canvas.toBlob(blob=>{
                    const photos=document.querySelector('#scene-grid-form [name=photos]');
                    const dt=new DataTransfer();dt.items.add(new File([blob],'九机位.png',{type:'image/png'}));
                    photos.files=dt.files;photos.dispatchEvent(new Event('change'));
                });
            })()""")
            wait("document.querySelector('dialog .grid-sheet img')?.naturalWidth===180")
            click('[data-do=stage-save-grid]')
            wait("!document.querySelector('dialog').open && document.querySelectorAll('#inspector [data-do=stage-angle][data-cell]').length===9")
            cells="#inspector [data-do=stage-angle][data-cell]"
            click(cells+":nth-child(5)")
            wait("document.querySelector('#inspector .grid-cell:nth-child(5)')?.getAttribute('aria-pressed')==='true'")
            assert js("getComputedStyle(document.querySelector('#inspector .scene-grid-cells')).gridTemplateColumns.split(' ').length") == 3
            click('.stage-scene img')
            wait("document.querySelector('.blocking-map img')?.naturalWidth>0")
            assert js("document.querySelector('.blocking-map img').src===document.querySelector('.stage-scene img').src")
            assert js("document.querySelectorAll('.blocking-map .blocking-pin[data-point=start]').length")==2
            click('dialog [data-do=close]')
            click('[data-do=generate-shot]')
            wait("Array.from(document.querySelectorAll('dialog[open] .prompt-refs img'),i=>i.alt).some(n=>n.includes('九宫格 5 号'))")
            click('dialog [data-do=close]')
            scene=next(a for a in store.read(pid)["shotAssets"].values() if a["category"]=="scene")
            click('[data-do=stage-grid-edit]')
            click('[data-grid-source=library]')
            click(f'button[data-pick="{scene["id"]}"]')
            wait("document.querySelectorAll('dialog .grid-sheet b').length===9")
            click('[data-do=stage-save-grid]')
            wait("!document.querySelector('dialog').open && !document.querySelector('#inspector .grid-cell[aria-pressed=true]')")
            shared=store.read(pid)["shotAssets"][scene["id"]]["grid"]
            assert shared["file"]==scene["file"]
            click('[data-do=stage-grid-edit]')
            click('[data-grid-source=library]')
            js("const layout=document.querySelector('#scene-grid-form [name=layout]');layout.value='photos';layout.dispatchEvent(new Event('change'))")
            ids = js("Array.from(document.querySelectorAll('dialog [data-pick]')).slice(0,9).map(b=>b.dataset.pick)")
            assert len(ids)==9
            for aid in ids:
                click(f'button[data-pick="{aid}"]')
            order = js("Array.from(document.querySelectorAll('[data-order] img'),i=>i.alt)")
            click('[data-swap="0"]')
            click('[data-swap="8"]')
            assert js("document.querySelector('[data-order] img').alt")==order[-1]
            click('[data-do=stage-save-grid]')
            wait("!document.querySelector('dialog').open")
            shared=store.read(pid)["shotAssets"][scene["id"]]["grid"]
            assert shared["file"]!=scene["file"]
            click('[data-do=stage-grid-edit]')
            click('[data-grid-source=ai]')
            js("document.querySelector('#scene-grid-form [name=notes]').value='保留入口右侧的黄线'")
            click('[data-do=stage-save-grid]')
            wait("!document.querySelector('#chat-view').hidden")
            job=store.jobs(pid)[0]
            assert job["kind"]=="scene_grid"
            folder=store.root/"runs"/job["id"]
            spec=json.loads((folder/"input.json").read_text("utf8"))
            assert "入口右侧的黄线" in spec["prompt"] and spec["grid"]==shared["id"]
            Image.new("RGB",(270,180),"silver").save(folder/"asset.png")
            wan_tool.atomic_json(folder/"result.json",{"model":"qwen-image-3.0-pro"})
            click(f'#chat-result [data-do=review][data-id="{job["id"]}"]')
            wait("document.querySelector('dialog[open] .grid-sheet img')?.naturalWidth===270")
            assert js("document.querySelectorAll('dialog .grid-sheet b').length")==9
            assert store.read(pid)["shotAssets"][scene["id"]]["grid"]["id"]==shared["id"]
            click('dialog [data-do=adopt][data-grid-adopt]')
            wait("!document.querySelector('dialog').open && document.querySelector('#inspector [data-tab=advanced]')?.getAttribute('aria-pressed')==='true'")
            assert store.read(pid)["shotAssets"][scene["id"]]["grid"]["id"]!=shared["id"]
            assert all(j["kind"]!="scene_check" for j in store.jobs(pid))
            click('[data-do=stage-grid-remove]')
            click('dialog [data-do=close]')
            assert js("document.querySelectorAll('#inspector .grid-cell').length")==9
            click('[data-do=stage-grid-remove]')
            click('dialog [data-do=stage-confirm-remove]')
            wait("!document.querySelector('dialog').open && document.querySelectorAll('#inspector .grid-cell').length===0")
            assert "grid" not in store.read(pid)["shotAssets"][scene["id"]]
            person=next(a for a in store.read(pid)["shotAssets"].values() if a["category"]=="character")
            store.update(pid,lambda p:next(s for s in p["shots"] if s["id"]==before["id"]).update(
                reference=scene["file"],assetIds=[person["id"]]))
            click(f'#projects [data-do=project][data-id="{pid}"]')
            click(f'.shot-card[data-id="{before["id"]}"]')
            click('[data-do=tab][data-tab=advanced]')
            click('[data-do=stage-mark]')
            wait("document.querySelector('.blocking-map img')?.naturalWidth>0")
            assert js("document.querySelector('#blocking-editor [name=scope]').value")== "shot"
            assert js("document.querySelector('.blocking-map img').src").endswith(scene["file"])
            drag_on_scene((.30,.64),(.33,.61))
            click('dialog [data-do=stage-save-marks]')
            wait("!document.querySelector('dialog').open")
            assert abs(store.read(pid)["stageState"][before["id"]]["marks"][0]["x"]-.33)<.01


        def check():
            try:
                wait("document.querySelectorAll('.shot-card').length === 4")
                check_preview_transport()
                check_inspector_scroll()
                assert js("document.querySelectorAll('.segment-group').length") == 3
                assert not js("!!document.querySelector('[data-do=generate-matched]')")
                click(f'.shot-card[data-id="{after["id"]}"]')
                wait("document.querySelector('[data-do=generate-matched]')?.disabled")
                click(f'.shot-card[data-id="{middle["id"]}"]')
                click('[data-do=tab][data-tab=advanced]')
                assert js("document.querySelector('#inspector [data-stage-angle],#inspector [data-do=stage-view]')===null")
                click('.stage-scene img')
                wait("document.querySelector('.blocking-map img')?.naturalWidth>0")
                assert js("document.querySelector('.blocking-map img').src===document.querySelector('.stage-scene img').src")
                assert js("!document.querySelector('.blocking-options').open && document.querySelector('#blocking-editor [name=facing]').value===''")
                drag_on_scene((.24,.55),(.39,.73))
                click('.blocking-options summary')
                js("""(() => {
                    const anchor=document.querySelector('#blocking-editor [name=anchor]');
                    anchor.value='车场黄线内侧';anchor.dispatchEvent(new Event('input',{bubbles:true}));
                    const cast=document.querySelector('#blocking-editor [name=character]');
                    cast.selectedIndex=1;cast.dispatchEvent(new Event('change'));
                })()""")
                drag_on_scene((.72,.61),(.72,.61))
                click('dialog [data-do=stage-save-marks]')
                wait("document.querySelector('#inspector').textContent.includes('已标记 · 大力、女主柳如烟')")
                marks=store.read(pid)["stageState"][middle["id"]]["marks"]
                assert marks[0]["anchor"]=="车场黄线内侧" and marks[0]["facing"]==""
                assert abs(marks[0]["x"]-.39)<.01 and abs(marks[0]["y"]-.73)<.01
                assert abs(marks[1]["x"]-.72)<.01 and abs(marks[1]["y"]-.61)<.01
                click('[data-do=tab][data-tab=shot]')
                click('[data-do=generate]')
                captions = "Array.from(document.querySelectorAll('dialog[open] .prompt-refs img'),img=>img.alt)"
                wait("document.querySelectorAll('dialog[open] .prompt-refs img').length===3")
                assert js("document.querySelectorAll('dialog .segment-plan li').length") == 2
                assert js("document.querySelector('dialog [data-do=launch]').dataset.kind") == "segment"
                assert js("document.querySelector('dialog [name=checkCamera]')===null")
                assert "生成" in js("document.querySelector('dialog [data-do=launch]').textContent")
                names = ["人物 · 大力", "人物 · 女主柳如烟", "场景 · 公司停车场"]
                assert js(captions) == names
                click('dialog .blocking-preview summary')
                assert js("Array.from(document.querySelectorAll('dialog .blocking-preview .blocking-pin[data-point=start] span'),el=>el.textContent)").count("大力")==1
                click('dialog [data-do=close]')
                click('[data-do=generate-matched]')
                wait("document.querySelector('dialog[open] [data-do=launch]')?.disabled === false")
                assert js("document.querySelector('#dialog h2').textContent") == "接前后片段首尾帧"
                assert js("document.querySelector('dialog [name=checkCamera]')===null")
                assert js(captions) == names
                assert js("document.querySelector('.match-frames figcaption').textContent.includes('起始动作参考')")
                colors = js("""Array.from(document.querySelectorAll('.match-frames img'),img=>{
                    const c=document.createElement('canvas'),ctx=c.getContext('2d');
                    ctx.drawImage(img,0,0,1,1); return Array.from(ctx.getImageData(0,0,1,1).data).slice(0,3);
                })""")
                assert len(colors) == 2 and max(colors[0]) == colors[0][2] and max(colors[1]) == colors[1][0], colors
                store.update(pid, lambda p:p["shots"][-1].update(selected=later["id"]))
                click('dialog [data-do=launch]')
                wait("document.querySelectorAll('.match-frames figcaption')[1]?.textContent.includes('V2')")
                assert js("document.querySelector('dialog [name=checkCamera]')===null")
                assert not store.jobs(pid)
                click('dialog [data-do=launch]')
                wait("!document.querySelector('#chat-view').hidden")
                jobs = [j for j in store.jobs(pid) if j["kind"]=="segment"]
                assert len(jobs) == 1
                folder = store.root / "runs" / jobs[0]["id"]
                data = json.loads((folder / "input.json").read_text("utf-8"))
                assert data["duration"] == 4 and len(data["plannedShots"]) == 2
                assert data["matchFrames"] and data["frameNeighbors"]["next"]["take"] == later["id"]
                wan_tool.atomic_json(folder/"blocking-prompt.json",dict(contextId=data["contextId"], shots=[
                    {"id":r["id"],"prompt":"、".join(r["characters"])+"从站位开始行动。"} for r in data["blockingTimeline"] if r["guides"]]))
                assert len(data["blockingGuides"])==1
                assert [m["type"] for m in wan_tool.payload(folder, data)["input"]["media"]] == ["reference_image"] * 6
                store.update(pid, lambda p:p["shots"][-1].update(selected=None))
                click(f'#projects [data-do=project][data-id="{pid}"]')
                click(f'.shot-card[data-id="{middle["id"]}"]')
                click('[data-do=generate-matched]')
                wait("document.querySelector('dialog[open] [data-do=launch]')?.disabled === false")
                assert js("document.querySelector('#dialog h2').textContent") == "接上一片段尾帧"
                assert js("document.querySelector('dialog [name=checkCamera]')===null")
                assert js("document.querySelectorAll('.match-frames img').length") == 1
                assert js(captions) == names
                click('dialog [data-do=close]')
                assert len(store.jobs(pid)) == 1
                check_optimization()
                export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                                "color=c=red:s=96x64:r=12:d=4", "-c:v", "libx264", str(folder/"video.mp4")])
                wan_tool.atomic_json(folder/"result.json", {"task_id":"local-test"})
                click('#nav [data-page=jobs]')
                click(f'[data-job="{jobs[0]["id"]}"] [data-do=watch-segment]')
                wait("!!document.querySelector('dialog video')?.currentSrc")
                source_url = js("document.querySelector('dialog video').currentSrc")
                assert source_url.endswith(f"/media/media/{jobs[0]['id']}.mp4")
                # Hidden WebView2 may defer decoding until the window is visible. Verify its
                # player URL supports seeking and decode the entire stream using the same URL.
                js("""fetch(document.querySelector('dialog video').currentSrc,{headers:{Range:'bytes=0-15'}})
                    .then(async r=>{window.clipHeader=[r.status,String.fromCharCode(...new Uint8Array(await r.arrayBuffer()).slice(4,8))]})""")
                wait("window.clipHeader?.[0]===206")
                assert js("window.clipHeader[1]") == "ftyp"
                frames = export.command([export.ffmpeg(), "-nostdin", "-loglevel", "error", "-i", source_url,
                                         "-f", "framemd5", "-"]).stdout
                assert len([line for line in frames.splitlines() if line.startswith("0,")]) == 48
                click('dialog [data-do=close]')
                click('#nav [data-page=brief]')
                click('[data-do=plan-script]')
                wait("document.querySelector('dialog[open] [data-do=launch]')?.dataset.kind==='board'")
                click('dialog [data-do=launch]')
                wait("!document.querySelector('#chat-view').hidden")
                board = next(j for j in store.jobs(pid) if j["kind"] == "board")
                source = json.loads((store.root/"runs"/board["id"]/"input.json").read_text("utf8"))
                assert source["sourceScript"] == store.read(pid)["script"]
                props = []
                with store.db(write=True) as db:
                    for i in range(11):
                        aid = uid()
                        file = f"media/{aid}.png"
                        Image.new("RGB",(96,96),(20+i*10,120,75)).save(store.asset(file))
                        add_asset(db,aid,dict(name=f"车灯{i+1:02}",category="prop",prompt="车灯外观"),file,"测试")
                        props.append(aid)
                store.update(pid,lambda p:p.update(briefAssetIds=props))
                click('#nav [data-page=board]')
                click(f'.shot-card[data-id="{after["id"]}"]')
                click(f'[data-do=insert-segment][data-anchor="{before["id"]}"][data-side=before]')
                wait("document.querySelector('#segment-insertion .insert-position')?.textContent==='片段 1 之前'")
                wait("document.querySelector('#segment-insertion [data-count]').textContent==='已选 11 张'")
                click('dialog [data-do=close]')
                click(f'[data-do=insert-segment][data-anchor="{before["id"]}"][data-side=after]')
                wait("document.querySelector('#segment-insertion .insert-position')?.textContent==='片段 1 与片段 2 之间'")
                js("document.querySelector('#segment-insertion [name=notes]').value='补一个停车场的转场'")
                click('#segment-insertion summary')
                click(f'#segment-insertion input[value="{props[0]}"]')
                scene = next(a for a in store.read(pid)["shotAssets"].values() if a["category"]=="scene")
                click(f'#segment-insertion input[value="{scene["id"]}"]')
                wait("document.querySelector('#segment-insertion [data-count]').textContent==='已选 11 张'")
                js("const s=document.querySelector('#segment-insertion [type=search]');s.value='车灯';s.dispatchEvent(new Event('input',{bubbles:true}))")
                click('#segment-insertion [data-select-assets]')
                wait("document.querySelector('#segment-insertion [data-count]').textContent==='已选 12 张'")
                click('dialog [data-do=plan-insertion]')
                wait("!document.querySelector('#chat-view').hidden")
                insert = next(j for j in store.jobs(pid) if j["kind"]=="insert_segment")
                run = store.root/"runs"/insert["id"]
                spec = json.loads((run/"input.json").read_text("utf8"))
                assert spec["notes"]=="补一个停车场的转场" and {a["id"] for a in spec["assets"]}=={*props,scene["id"]}
                plan = {"contextId":spec["contextId"], "script":"、".join(a["name"] for a in spec["assets"])+"逐渐亮起。", "shots":[
                    {"title":name,"visual":"车灯逐渐亮起","camera":"低机位","line":"","duration":3,
                     "prompt":"公司停车场里车灯亮起。","images":list(range(1,13)) if name=="灯光" else [1]} for name in ("灯光","远景")]}
                wan_tool.atomic_json(run/"result.json",plan)
                click(f'#chat-result [data-do=review][data-id="{insert["id"]}"]')
                wait("document.querySelectorAll('dialog[open] .insert-shot').length===2")
                assert "公司停车场里车灯亮起" in js("document.querySelector('.insert-preview').textContent")
                assert "已用 12 张参考图" in js("document.querySelector('.insert-preview').textContent")
                assert len(store.read(pid)["shots"])==4
                click('dialog [data-do=adopt]')
                wait("!document.querySelector('dialog').open && document.querySelectorAll('.segment-group').length===4")
                wait("document.querySelector('.shot-card.selected .shot-title')?.textContent==='灯光'")
                assert js("document.querySelector('.shot-card.selected').closest('.segment-group').getAttribute('aria-label')")=="片段 2"
                assert store.read(pid)["shots"][3]["id"]==middle["id"]
                click('[data-do=generate]')
                wait("document.querySelectorAll('dialog[open] .prompt-refs img').length===12")
                assert "整段提交一次" in js("document.querySelector('dialog .modal-copy').textContent")
                assert js("document.querySelector('dialog [name=checkCamera]')===null")
                click('dialog [data-do=launch]')
                wait("!document.querySelector('#chat-view').hidden")
                direct=store.jobs(pid)[0]
                assert direct["kind"]=="segment"
                data=json.loads((store.root/"runs"/direct["id"]/"input.json").read_text("utf8"))
                assert "checkCamera" not in data and len(data["refs"])==12
                check_single_shot()
                check_scene_grid()
                click('[data-do=settings]')
                wait("document.querySelector('#providers-form [name=videoModel]')?.options.length===2")
                js("document.querySelector('#providers-form [name=videoModel]').value='happywan'")
                click('[data-do=save-key]')
                wait("document.querySelector('#toast').textContent.includes('套餐与模型配置已保存')")
                assert agent.providers()["videoModel"]=="happywan"
                click('#nav [data-page=quick]')
                wait("document.querySelector('#quick-form [name=videoModel]')?.selectedOptions[0]?.textContent.includes('HappyWan')")
                js("const t=document.querySelector('#quick-form [name=target]');t.value='40';t.dispatchEvent(new Event('input',{bubbles:true}))")
                wait("document.querySelector('#quick-estimate').textContent.includes('1 次 HappyWan')")
                js("const s=document.querySelector('#quick-form [name=videoModel]');s.value='wan3.0-video';s.dispatchEvent(new Event('input',{bubbles:true}))")
                wait("document.querySelector('#quick-estimate').textContent.includes('2 次 Wan 3.0')")
                check_segment_versions()
            except Exception:
                failures.append(traceback.format_exc())
            finally:
                win.destroy()

        try:
            with patch.object(agent, "require_ready"), patch.object(agent, "launch"):
                webview.start(check, gui="edgechromium", storage_path=str(Path(temp) / "browser"))
        finally:
            server.shutdown()
            server.server_close()
            agent.shutdown()
        if failures:
            raise AssertionError(failures[0])
        print("PASS: preview playback controls, segment and shot generation, advanced blocking, scene grid upload, asset selection and AI draft review, retakes, editing, insertion and segment version selection")


if __name__ == "__main__":
    main()
