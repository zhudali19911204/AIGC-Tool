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
        app.view_functions["settings"] = lambda: {"hasKey":True, "qwen":True}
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
            state = js("""JSON.stringify({open:document.querySelector('dialog')?.open,title:document.querySelector('dialog h2')?.textContent,
                error:document.querySelector('.modal-error')?.textContent,status:document.querySelector('[data-frame-status]')?.textContent,
                images:Array.from(document.querySelectorAll('dialog img'),i=>[i.alt,i.complete,i.naturalWidth]),
                video:Array.from(document.querySelectorAll('dialog video'),v=>[v.currentSrc,v.readyState,v.networkState,v.error?.message])})""")
            raise AssertionError((expr, state))

        def click(selector):
            node = f"document.querySelector({json.dumps(selector)})"
            wait(f"{node}?.getClientRects().length && !{node}.disabled && !{node}.dataset.busy")
            js(node + ".click()")

        def check_optimization():
            def set_versions(p):
                p["shots"][1].update(takes=[take,later], selected=later["id"], visual="原画面",
                                     camera="原运镜", prompt="原提示词", line="请进。")
            store.update(pid, set_versions)
            click(f'#projects [data-do=project][data-id="{pid}"]')
            wait(f"document.querySelector('.shot-card.selected')?.dataset.id==='{before['id']}'")
            click(f'.shot-card[data-id="{middle["id"]}"]')
            wait(f"document.querySelector('.shot-card.selected')?.dataset.id==='{middle['id']}'")
            click('[data-do=optimize-shot]')
            wait("document.querySelectorAll('dialog[open] [name=opt-take]').length===2")
            assert js("document.querySelector('dialog [name=opt-take]:checked').value") == later["id"]
            click('dialog [data-do=close]')
            click('[data-do=tab][data-tab=prompt]')
            click('[data-do=optimize-shot]')
            wait("!!document.querySelector('dialog[open] [name=opt-notes]')")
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

        def check():
            try:
                wait("document.querySelectorAll('.shot-card').length === 4")
                assert js("document.querySelectorAll('.segment-group').length") == 3
                assert not js("!!document.querySelector('[data-do=generate-matched]')")
                click(f'.shot-card[data-id="{after["id"]}"]')
                wait("document.querySelector('[data-do=generate-matched]')?.disabled")
                click(f'.shot-card[data-id="{middle["id"]}"]')
                click('[data-do=generate]')
                captions = "Array.from(document.querySelectorAll('dialog[open] .prompt-refs img'),img=>img.alt)"
                wait("document.querySelectorAll('dialog[open] .prompt-refs img').length===3")
                assert js("document.querySelectorAll('dialog .segment-plan li').length") == 2
                assert js("document.querySelector('dialog [data-do=launch]').dataset.kind") == "segment"
                names = ["人物 · 大力", "人物 · 女主柳如烟", "场景 · 公司停车场"]
                assert js(captions) == names
                click('dialog [data-do=close]')
                click('[data-do=generate-matched]')
                wait("document.querySelector('dialog[open] [data-do=launch]')?.disabled === false")
                assert js("document.querySelector('#dialog h2').textContent") == "接前后片段首尾帧"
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
                assert not store.jobs(pid)
                click('dialog [data-do=launch]')
                wait("!document.querySelector('#chat-view').hidden")
                jobs = store.jobs(pid)
                assert len(jobs) == 1
                folder = store.root / "runs" / jobs[0]["id"]
                data = json.loads((folder / "input.json").read_text("utf-8"))
                assert data["duration"] == 4 and len(data["plannedShots"]) == 2
                assert data["matchFrames"] and data["frameNeighbors"]["next"]["take"] == later["id"]
                assert [m["type"] for m in wan_tool.payload(folder, data)["input"]["media"]] == ["reference_image"] * 5
                store.update(pid, lambda p:p["shots"][-1].update(selected=None))
                click(f'#projects [data-do=project][data-id="{pid}"]')
                click(f'.shot-card[data-id="{middle["id"]}"]')
                click('[data-do=generate-matched]')
                wait("document.querySelector('dialog[open] [data-do=launch]')?.disabled === false")
                assert js("document.querySelector('#dialog h2').textContent") == "接上一片段尾帧"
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
        print("PASS: grouped generation, cross-segment frame selection, shot optimization, original segment playback and script planning")


if __name__ == "__main__":
    main()
