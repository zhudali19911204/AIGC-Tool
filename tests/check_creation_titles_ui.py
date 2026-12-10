"""Exercise brief and image-task titles in WebView2 with a temporary store and no model calls."""
import json
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from studio import export, voice_profiles
from studio.assets import add_asset
from studio.store import Problem, new_shot, uid
from PIL import Image
from werkzeug.serving import WSGIRequestHandler, make_server
import webview
from test_soundtrack import tone


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def check(window, store, asset_id):
    js = window.evaluate_js

    def wait(expression):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if js(expression):
                return
            time.sleep(.05)
        raise AssertionError((expression, js("document.querySelector('#toast').textContent")))

    def click(selector):
        node = f"document.querySelector({json.dumps(selector)})"
        wait(f"{node}?.getClientRects().length && !{node}.disabled && !{node}.dataset.busy")
        js(f"{node}.click()")

    def click_backdrop():
        assert js("""(() => {
            const dialog = document.querySelector('dialog[open]');
            const point = document.elementFromPoint(1, 1);
            if (!dialog || dialog.getBoundingClientRect().top <= 1 || point !== dialog) return false;
            point.dispatchEvent(new MouseEvent('click', {bubbles:true, clientX:1, clientY:1}));
            return dialog.open;
        })()"""), "Clicking outside closed the dialog or missed its backdrop"

    def fresh():
        click('.head-actions [data-do=brief]')
        wait("document.querySelector('#project-name').textContent === '新建创作简报'")
        assert js("""(() => {
            const form = document.querySelector('#brief-form');
            return !form.dataset.project && !form.elements.name.value && !form.elements.brief.value
                && !form.elements.style.value && !form.briefAssetIds.length
                && !document.querySelector('#projects .selected') && document.querySelector('#project-meta').hidden;
        })()""")

    def fill(name, brief):
        js(f"""(() => {{
            const form = document.querySelector('#brief-form');
            form.elements.name.value = {json.dumps(name)};
            form.elements.brief.value = {json.dumps(brief)};
        }})()""")

    def save():
        click('[data-do=save-brief]')
        wait("!!document.querySelector('#brief-form').dataset.project")
        return js("document.querySelector('#brief-form').dataset.project")

    def confirm_generation():
        click('[data-do=gen-board]')
        wait("document.querySelector('dialog').open && !!document.querySelector('[data-do=launch]')")

    wait("!document.querySelector('#empty-view').hidden")
    fresh()
    click('[data-do=asset-brief-pick]')
    click(f'#picker-grid input[value="{asset_id}"]')
    click('[data-do=asset-apply]')
    fill("原项目", "原简报")
    original_id = save()
    with store.db(write=True) as db:
        original = store.get(db, original_id)
        original.update(script="已有剧本内容", shots=[new_shot({"title": "已有镜头"})])
        store.put(db, original)
    original = store.read(original_id)
    click(f'#projects [data-id="{original_id}"]')
    wait("!document.querySelector('#board-view').hidden && !!document.querySelector('.shot-card')")
    click('#nav [data-page=brief]')
    wait("document.querySelector('#brief-view .copy').textContent === '已有剧本内容'")
    assert js("document.querySelector('#brief-form').briefAssetIds") == [asset_id]

    fresh()
    assert "已有剧本内容" not in js("document.querySelector('#brief-view').innerText")
    fill("   ", "新简报")
    click('[data-do=save-brief]')
    wait("!document.querySelector('#brief-form [name=name]').validity.valid")
    assert len(store.list_projects()) == 1
    fill("新片", "新简报")
    saved_id = save()
    assert saved_id != original_id and store.read(saved_id)["brief"] == "新简报"
    assert store.read(saved_id)["briefAssetIds"] == [] and store.read(saved_id)["shots"] == []

    fresh()
    fill("原项目", "独立的同名短片")
    confirm_generation()
    click('dialog [data-do=close]')
    assert len(store.list_projects()) == 2
    assert js("document.querySelector('#brief-form [name=brief]').value") == "独立的同名短片"
    confirm_generation()
    click('dialog [data-do=launch]')
    wait("document.querySelector('dialog .modal-error')?.textContent === '本地模拟暂时失败'")
    generated_id = js("document.querySelector('#brief-form').dataset.project")
    assert generated_id not in ("", saved_id, original_id)
    click('dialog [data-do=launch]')
    wait("!document.querySelector('#chat-view').hidden")
    jobs = store.jobs(generated_id)
    assert len(jobs) == 1 and jobs[0]["kind"] == "board"
    run_directory = store.root / "runs" / jobs[0]["id"]
    manifest = json.loads((run_directory / "input.json").read_text("utf-8"))
    assert manifest["brief"] == "独立的同名短片" and manifest["boardDraft"]["newProjectName"] is None
    result = {"script": "同名新片的剧本", "shots": [
        {"title": f"新片分镜{i}", "duration": 10, "prompt": "镜头推近。"} for i in range(1, 4)
    ]}
    (run_directory / "result.json").write_text(json.dumps(result), "utf-8")
    click('#chat-result [data-do=review]')
    click('dialog [data-do=adopt]')
    wait("!document.querySelector('#board-view').hidden && document.querySelectorAll('.shot-card').length === 3")
    assert js("document.querySelector('#projects .selected').dataset.id") == generated_id
    assert js("document.querySelector('#project-name').textContent") == "原项目"
    assert store.read(generated_id)["script"] == result["script"]
    assert len(store.list_projects()) == 3 and store.jobs(original_id) == []
    assert store.read(original_id) == original

    def asset_heading(name):
        wait(f"document.querySelector('#project-name').textContent === {json.dumps(name)}")
        assert js("""!document.querySelector('#chat-view').hidden && document.querySelector('#project-meta').hidden
            && document.querySelector('.head-actions').hidden && document.querySelector('#crumb-title').textContent === '生成资产图'""")

    for category, name in (("character", "柳如烟"), ("scene", "雨后街角"), ("prop", "雕花木盒")):
        click('#nav [data-page=assets]')
        if category == "prop":
            click('.library-types [data-category=prop]')
            assert js("Array.from(document.querySelectorAll('.library-types button'),el=>el.textContent)") == ["全部","人物","场景","道具","音色"]
            for actions in (".modal-head", ".form-actions"):
                click('#assets-view [data-do=asset-upload]')
                click_backdrop()
                click(f'dialog {actions} [data-do=close]')
                wait("!document.querySelector('dialog').open")
            click('#assets-view [data-do=asset-upload]')
            assert js("document.querySelector('#asset-form').elements.category.value") == "prop"
            js("""(() => {
                const png = atob(document.createElement('canvas').toDataURL().split(',')[1]);
                const files = new DataTransfer();
                files.items.add(new File([Uint8Array.from(png,c=>c.charCodeAt(0))],'铜怀表.png',{type:'image/png'}));
                const input = document.querySelector('#asset-form [type=file]');
                input.files = files.files;
                input.dispatchEvent(new Event('change',{bubbles:true}));
                input.form.elements.prompt.value = '表盘上有细刻度';
            })()""")
            click_backdrop()
            assert js("""(() => {
                const fields = document.querySelector('dialog[open] #asset-form').elements;
                return [fields.name.value, fields.category.value, fields.prompt.value, fields.file.files[0].name];
            })()""") == ["铜怀表", "prop", "表盘上有细刻度", "铜怀表.png"]
            click('dialog [data-do=asset-submit]')
            wait("!document.querySelector('dialog').open && document.querySelector('#asset-grid .asset-card strong')?.textContent==='铜怀表'")
            assert js("document.querySelectorAll('#asset-grid .asset-card').length") == 1
        click('#assets-view [data-do=asset-generate]')
        if category == "prop":
            assert js("document.querySelector('#asset-form').elements.category.value") == "prop"
            assert js("document.querySelector('#asset-form').elements.size.value") == "1024*1024"
            assert js("document.querySelector('#asset-form').elements.voice.disabled")
        js(f"""(() => {{
            const form = document.querySelector('#asset-form');
            form.elements.category.value = {json.dumps(category)};
            form.elements.category.dispatchEvent(new Event('change', {{bubbles:true}}));
            form.elements.name.value = {json.dumps(name)};
            form.elements.prompt.value = '自然光';
        }})()""")
        click('dialog [data-do=asset-submit]')
        asset_heading(name)
    images = [j for j in store.jobs(generated_id) if j["kind"] == "image"]
    assert len(images) == 3
    click(f'#projects [data-do=project][data-id="{saved_id}"]')
    wait("document.querySelector('#project-name').textContent === '新片'")
    for job in images:
        data = json.loads((store.root / "runs" / job["id"] / "input.json").read_text("utf-8"))
        click('#nav [data-page=jobs]')
        click(f'#jobs-view [data-do=conversation][data-id="{job["id"]}"]')
        asset_heading(data["name"])
    click('#nav [data-page=board]')
    wait("!document.querySelector('#project-meta').hidden && document.querySelector('#project-name').textContent === '原项目'")
    click('[data-do=asset-pick]')
    wait("!!document.querySelector('dialog[open] #picker-category option[value=prop]')")
    js("const s=document.querySelector('#picker-category'); s.value='prop'; s.dispatchEvent(new Event('change',{bubbles:true}))")
    wait("document.querySelector('#picker-grid .picker-card')?.textContent.includes('铜怀表')")
    assert js("document.querySelectorAll('#picker-grid .picker-card').length") == 1
    click('#picker-grid input')
    click('dialog [data-do=asset-apply]')
    wait("!!document.querySelector('#inspector .shot-references img[alt=\"铜怀表\"]')")
    assert js("document.querySelector('#inspector .linked-asset small').textContent") == "图1 · 道具"
    assert js("document.querySelector('#inspector [data-field=prompt]').value") == "镜头推近。"
    click('#nav [data-page=quick]')
    click('[data-do=quick-pick][data-type=prop]')
    wait("document.querySelector('#quick-picker .picker-card')?.textContent.includes('铜怀表')")
    click('#quick-picker input')
    click('dialog [data-do=quick-apply]')
    wait("document.querySelector('#quick-groups .quick-asset figcaption')?.textContent==='铜怀表'")

    # Two versions in one project and an independently stored clip in the other.
    files = ["media/"+uid()+".mp4" for _ in range(3)]
    export.command([export.ffmpeg(),"-nostdin","-loglevel","error","-f","lavfi","-i",
                    "color=blue:s=96x64:r=12:d=1","-c:v","libx264",str(store.asset(files[0]))])
    for file in files[1:]:
        shutil.copyfile(store.asset(files[0]),store.asset(file))
    takes = [dict(id=uid(),file=file,source="万相") for file in files]
    store.update(generated_id,lambda p:p["shots"][0].update(title="灯光亮起",takes=takes[:2],selected=takes[0]["id"]))
    other = new_shot(dict(title="窗外"))
    other.update(takes=takes[2:],selected=takes[2]["id"])
    store.update(saved_id,lambda p:p.update(shots=[other]))
    click('#nav [data-page=videos]')
    wait("document.querySelectorAll('#video-grid .video-card').length===3")
    assert js("document.querySelector('#project-name').textContent")=="视频库"
    js(f"""(() => {{
        const filter=document.querySelector('#video-project');filter.value={json.dumps(generated_id)};
        filter.dispatchEvent(new Event('change'));
    }})()""")
    wait("document.querySelectorAll('#video-grid .video-card').length===2")
    js("""(() => {
        const s=document.querySelector('#video-search');s.value='V2';s.dispatchEvent(new Event('input'));
        document.querySelector('#video-grid img').loading='eager';
    })()""")
    wait("document.querySelectorAll('#video-grid .video-card').length===1 && document.querySelector('#video-grid img').naturalWidth>0")
    click('#video-grid [data-do=video-play]')
    wait("!!document.querySelector('dialog[open] .film-player')?.currentSrc")
    assert files[1].split("/")[1][:-4] in js("document.querySelector('dialog video').currentSrc")
    click('dialog [data-do=video-favorite]')
    wait("document.querySelector('dialog [data-do=video-favorite]').getAttribute('aria-pressed')==='true'")
    click('dialog .modal-head [data-do=close]')
    click('[data-do=video-scope][data-scope=favorites]')
    click('#nav [data-page=assets]')
    click('#nav [data-page=videos]')
    wait("document.querySelectorAll('#video-grid .video-card').length===1 && document.querySelector('#video-grid .asset-caption strong').textContent.includes('V2')")
    assert store.read(generated_id)["shots"][0]["selected"]==takes[0]["id"]
    click('#video-grid [data-do=video-remove]')
    wait("!!document.querySelector('dialog[open] [data-do=video-delete]')")
    click('dialog .form-actions [data-do=close]')
    assert store.asset(files[1]).is_file()
    click('#video-grid [data-do=video-remove]')
    click('dialog [data-do=video-delete]')
    wait("!document.querySelector('dialog').open && document.querySelector('#video-count').textContent==='0 个视频'")
    assert not store.asset(files[1]).exists()
    assert store.asset(files[0]).is_file() and store.asset(files[2]).is_file()
    assert store.read(generated_id)["shots"][0]["takes"] == takes[:1]
    check_batch_videos(store, files, generated_id, saved_id, js, click, wait)
    check_voice_library(store, js, click, wait)


def check_voice_library(store, js, click, wait):
    sample = "media/" + uid() + ".wav"
    store.asset(sample).write_bytes(tone(320, 6))
    click('#nav [data-page=assets]')
    click('.library-types [data-category=voice]')
    js("""const search=document.querySelector('#library-search'); search.value='旧搜索';
        search.dispatchEvent(new Event('input', {bubbles:true}));""")
    click('#assets-view [data-do=library-new-voice]')
    wait("!!document.querySelector('dialog[open] #recording-form')")
    js("""(() => {
        const form=document.querySelector('#recording-form'), source=form.elements.source;
        form.elements.voiceName.value='试录旁白';
        source.value='file'; source.dispatchEvent(new Event('change'));
        fetch(%s).then(r=>r.blob()).then(blob=>{
            const files=new DataTransfer();
            files.items.add(new File([blob], '旁白.wav', {type:'audio/wav'}));
            form.elements.file.files=files.files;
            form.elements.file.dispatchEvent(new Event('change'));
        });
    })()""" % json.dumps("/media/" + sample))
    click('dialog [data-do=apply-recording]')
    wait("!document.querySelector('dialog').open && document.querySelector('.voice-card strong')?.textContent==='试录旁白'")
    voice_id = js("document.querySelector('.voice-card').dataset.voiceId")
    card = f'.voice-card[data-voice-id="{voice_id}"]'
    audio = js("document.querySelector('.voice-card audio').src")
    click(card + ' [data-do=asset-rename-voice]')
    wait("document.querySelector('#voice-name-form')?.elements.name.value==='试录旁白'")
    js("document.querySelector('#voice-name-form').elements.name.value='片尾 & 旁白'")
    click('dialog [data-do=asset-save-voice-name]')
    wait("!document.querySelector('dialog').open && document.querySelector('.voice-card strong')?.textContent==='片尾 & 旁白'")
    assert js("document.querySelector('.voice-card audio').src") == audio
    click('.library-types [data-category=character]')
    click('#assets-view [data-do=asset-upload]')
    option = f'#asset-form [name=voice] option[value="profile:{voice_id}"]'
    wait(f"document.querySelector({json.dumps(option)})?.textContent==='片尾 & 旁白'")
    click('dialog .form-actions [data-do=close]')
    click('.library-types [data-category=voice]')
    click(card + ' [data-do=asset-ask-delete-voice]')
    wait("document.querySelector('dialog[open] .modal-copy')?.textContent.includes('片尾 & 旁白')")
    click('dialog .form-actions [data-do=close]')
    wait("!document.querySelector('dialog').open")
    click('.library-types [data-category=""]')
    click(card + ' [data-do=asset-ask-delete-voice]')
    click('dialog [data-do=asset-delete-voice]')
    wait("!document.querySelector('dialog').open && !document.querySelector('.voice-card')")
    click('.library-types [data-category=voice]')
    assert js("document.querySelector('#asset-grid .empty').textContent.includes('还没有音色')")


def check_batch_videos(store, files, first_project, second_project, js, click, wait):
    def filter_project(value):
        js(f"""(() => {{
            const el=document.querySelector('#video-project');el.value={json.dumps(value)};
            el.dispatchEvent(new Event('change'));
        }})()""")

    # A filtered selection spans all pages, including cards not yet rendered.
    for _ in range(37):
        shutil.copyfile(store.asset(files[0]),store.asset("media/"+uid()+".mp4"))
    js("const s=document.querySelector('#video-search');s.value='';s.dispatchEvent(new Event('input'))")
    click('[data-do=video-scope][data-scope=all]')
    click('[data-do=video-refresh]')
    wait("!!document.querySelector('#video-project option[value=unknown]')")
    filter_project("unknown")
    click('[data-do=video-multi]')
    wait("document.querySelectorAll('#video-grid [data-video-pick]').length===36")
    click('#video-select-all')
    wait("document.querySelector('#video-selected-count').textContent.includes('已选 37 个')")
    click('[data-do=video-more]')
    wait("document.querySelectorAll('#video-grid input:checked').length===37")
    click('#video-grid .video-pick .asset-caption')
    wait("document.querySelector('#video-select-all').indeterminate")
    click('[data-do=video-refresh]')
    wait("!document.querySelector('[data-do=video-refresh]').dataset.busy && document.querySelectorAll('#video-grid input:checked').length===36")
    click('[data-do=video-multi]')
    wait("document.querySelector('#video-selection').hidden")
    click('[data-do=video-multi]')
    assert js("document.querySelector('[data-do=video-batch-remove]').disabled")

    filter_project(first_project)
    click('#video-grid .video-pick .video-cover')
    filter_project(second_project)
    click('#video-select-all')
    wait("document.querySelector('#video-selected-count').textContent.includes('筛选外 1 个')")
    click('[data-do=video-batch-remove]')
    wait("document.querySelectorAll('dialog[open] .video-removal-list>li').length===2")
    assert js("document.querySelector('dialog').textContent.includes('2 个分镜需要重新选择')")
    click('dialog .form-actions [data-do=close]')
    assert store.asset(files[0]).is_file() and store.asset(files[2]).is_file()

    # Protect the first project's clip, then confirm the remaining two together.
    job = store.add_job(first_project,None,"export","测试导出",video_inputs=[files[0]])
    filter_project("unknown")
    orphan_id = js("document.querySelector('#video-grid input').dataset.videoPick")
    click('#video-grid input')
    click('[data-do=video-batch-remove]')
    wait("!!document.querySelector('dialog[open] [data-do=video-exclude-busy]')")
    assert js("document.querySelector('dialog [data-do=video-delete]').disabled")
    click('dialog [data-do=video-exclude-busy]')
    wait("document.querySelectorAll('dialog[open] .video-removal-list>li').length===2")
    assert js("document.querySelector('dialog [data-do=video-delete]').textContent.includes('删除 2 个视频')")
    click('dialog [data-do=video-delete]')
    wait("!document.querySelector('dialog').open && document.querySelector('#video-selection').hidden && document.querySelector('#video-count').textContent==='36 个视频'")
    assert store.asset(files[0]).is_file() and not store.asset(files[2]).is_file()
    assert not store.asset("media/"+orphan_id.removeprefix("media-")+".mp4").exists()
    assert store.read(second_project)["shots"][0]["selected"] is None
    store.set_job(job,"done","")


def main():
    with tempfile.TemporaryDirectory() as temp:
        app = create_app(Path(temp) / "data")
        store, agent = app.extensions["studio"]
        agent.delete_projects([{"id": p["id"], "revision": p["revision"]} for p in store.list_projects()])
        asset_id = uid()
        file = f"media/{asset_id}.png"
        Image.new("RGB", (16, 16)).save(store.asset(file))
        with store.db(write=True) as db:
            add_asset(db, asset_id, {"name": "原场景", "category": "scene", "prompt": ""}, file, "测试")
        app.view_functions["settings"] = lambda: {"hasKey": True, "qwen": True, "hasUploadKey": True}
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        window = webview.create_window("新简报验证", f"http://127.0.0.1:{server.server_port}", hidden=True)
        errors = []

        def run():
            try:
                check(window, store, asset_id)
            except Exception:
                errors.append(traceback.format_exc())
            finally:
                window.destroy()

        try:
            with patch.object(agent, "upload_key", return_value="sk-voice-test"), patch.object(voice_profiles, "remote", side_effect=[
                {"output": {"voice_id": "test-profile"}}, {"output": {"status": "OK"}},
            ]), patch.object(agent, "launch"), patch.object(agent, "require_ready", side_effect=[
                Problem("本地模拟暂时失败", 503), None, None, None, None,
            ]):
                webview.start(run, gui="edgechromium", storage_path=str(Path(temp) / "browser"))
        finally:
            server.shutdown()
            server.server_close()
            agent.shutdown()
        if errors:
            raise AssertionError(errors[0])
        print("PASS: brief, asset import, shot selection, video filters, favorites, single and bulk deletion, voice creation, rename and deletion")


if __name__ == "__main__":
    main()
