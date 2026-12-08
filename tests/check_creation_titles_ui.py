"""Exercise brief and image-task titles in WebView2 with a temporary store and no model calls."""
import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from studio.assets import add_asset
from studio.store import Problem, new_shot, uid
from PIL import Image
from werkzeug.serving import WSGIRequestHandler, make_server
import webview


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

    for category, name in (("character", "柳如烟"), ("scene", "雨后街角")):
        click('#nav [data-page=assets]')
        click('#assets-view [data-do=asset-generate]')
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
    assert len(images) == 2
    click(f'#projects [data-do=project][data-id="{saved_id}"]')
    wait("document.querySelector('#project-name').textContent === '新片'")
    for job in images:
        data = json.loads((store.root / "runs" / job["id"] / "input.json").read_text("utf-8"))
        click('#nav [data-page=jobs]')
        click(f'#jobs-view [data-do=conversation][data-id="{job["id"]}"]')
        asset_heading(data["name"])
    click('#nav [data-page=board]')
    wait("!document.querySelector('#project-meta').hidden && document.querySelector('#project-name').textContent === '原项目'")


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
        app.view_functions["settings"] = lambda: {"hasKey": True, "qwen": True}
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
            with patch.object(agent, "launch"), patch.object(agent, "require_ready", side_effect=[
                Problem("本地模拟暂时失败", 503), None, None, None,
            ]):
                webview.start(run, gui="edgechromium", storage_path=str(Path(temp) / "browser"))
        finally:
            server.shutdown()
            server.server_close()
            agent.shutdown()
        if errors:
            raise AssertionError(errors[0])
        print("PASS: blank and same-name briefs, save, cancel, retry, adoption, character and scene titles on launch and reopen")


if __name__ == "__main__":
    main()
