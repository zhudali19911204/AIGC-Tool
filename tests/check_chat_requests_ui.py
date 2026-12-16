"""Verify the chat approval and question panes in WebView2 using a local conversation."""
import json
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from io import StringIO
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from studio.chat import Conversation
from flask import request
from werkzeug.serving import WSGIRequestHandler, make_server
import webview


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


def main():
    with tempfile.TemporaryDirectory() as temp:
        app = create_app(Path(temp) / "data")
        store, agent = app.extensions["studio"]
        project = store.list_projects()[0]["id"]
        job = store.add_job(project, None, "board", "等待确认")
        store.set_job(job, "ready", "草案可预览")
        options = [dict(optionId=key, kind=kind, name=name) for key, kind, name in (
            ("project", "allow_always", "Always Allow in project"), ("proceed_once", "allow_once", "允许一次"),
            ("cancel", "reject_once", "拒绝"))]
        details = "python -c " + "shots[idx]['visual'],"*200 + "\n" + "检查分镜的名称和提示词。\n"*70
        command = dict(id=1, title="本地命令", text=details, questions=[], options=options)
        question = dict(id=2, title="选择镜头", text="问题详情", options=options, questions=[
            dict(question="用哪个版本？", options=[{"label":"版本一","description":"保留开场动作。"},"版本二"]),
            dict(question="补充要求", options=[])])
        messages = [dict(role="assistant", text="分镜说明和修改记录。"*20) for _ in range(90)]
        pending, decisions = [command], []
        active = None

        def snapshot(jid):
            if active:
                return active.snapshot()
            return dict(phase="responding", messages=messages, permissions=list(pending),
                        autoApproveTools=agent.providers()["autoApproveTools"])

        def decide(jid):
            data = request.get_json()
            decisions.append(data)
            pending.remove(next(p for p in pending if p["id"] == data["id"]))
            return snapshot(jid)

        app.view_functions.update(chat=snapshot, chat_decision=decide)
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        win = webview.create_window("交互问答验证", f"http://127.0.0.1:{server.server_port}",
                                    width=1280, height=920, hidden=True)
        js = win.evaluate_js
        errors = []

        def wait(expr):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if js(expr):
                    return
                time.sleep(.08)
            raise AssertionError((expr, js("[outerWidth,outerHeight,innerWidth,innerHeight,devicePixelRatio]")))

        def click(selector):
            node = f"document.querySelector({json.dumps(selector)})"
            wait(f"{node}?.getClientRects().length")
            js(node+".click()")

        def check():
            nonlocal active
            try:
                click('#nav [data-page=jobs]')
                click(f'[data-do=conversation][data-id="{job}"]')
                wait("!!document.querySelector('.chat-request pre')")
                js("window.pane=document.querySelector('#chat-permissions');window.large=document.querySelector('#chat-review-dialog');true")
                for width, height in ((1280,920),(980,650)):
                    prior = js("innerHeight")
                    win.resize(width,height)
                    if height == 650:
                        wait(f"innerHeight < {prior}")
                    sizes = js("""[innerWidth,innerHeight,...['.chat-panel','.chat-head','#chat-stream','#chat-review',
                        '#chat-permissions','#chat-result','#chat-form'].map(s=>document.querySelector(s).clientHeight)]""")
                    assert sizes[6] > .35*sizes[2], sizes
                    assert js("pane.scrollWidth <= pane.clientWidth+1")
                    assert js("document.querySelector('.chat-request pre').scrollHeight <= document.querySelector('.chat-request pre').clientHeight+1")
                    for fraction in (0,.5,1):
                        js(f"pane.scrollTop = pane.scrollHeight * {fraction}")
                        assert js("""(() => {
                          const area=pane.getBoundingClientRect(), footer=pane.querySelector('.chat-request-actions').getBoundingClientRect();
                          return footer.top>=area.top && footer.bottom<=area.bottom+1;
                        })()""")
                click('#chat-review-size')
                assert js("large.open && large.clientHeight > .80*innerHeight && large.clientWidth > .85*innerWidth")
                js("pane.scrollTop=0")
                assert js("pane.querySelector('.chat-request-actions').getBoundingClientRect().bottom<=pane.getBoundingClientRect().bottom+1")
                js("large.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:1,clientY:1}))")
                assert js("large.open")
                click('#chat-review-size')
                assert js("!large.open && pane.closest('.chat-panel') !== null")
                click('#chat-review-size')
                assert not decisions
                pending[:] = [question]
                wait("!!pane.querySelector('fieldset')")
                click('[data-permission="2"] [data-option="1"]')
                assert js("!document.querySelector('#chat-review-error').hidden") and not decisions
                click('[data-permission="2"] input[value="版本一"]')
                js("pane.querySelectorAll('textarea')[1].value='放慢运镜'")
                pending.append(dict(question, id=3))
                wait("pane.children.length===2")
                click('[data-permission="3"] input[value="版本二"]')
                assert js("pane.querySelector('[data-permission=\"2\"] input:checked').value==='版本一'")
                click('[data-permission="3"] [data-option="2"]')
                wait("pane.children.length===1 && large.open")
                js("large.dispatchEvent(new Event('cancel',{cancelable:true}))")
                assert js("!large.open && pane.querySelectorAll('textarea')[1].value==='放慢运镜'")
                click('#chat-review-size')
                click('[data-permission="2"] [data-option="1"]')
                wait("!large.open && document.querySelector('#chat-review').hidden")
                assert decisions == [dict(id=3, option="cancel", answers={}),
                                     dict(id=2, option="proceed_once", answers={"0":"版本一","1":"放慢运镜"})]
                folder = store.root / "runs" / job
                folder.mkdir(exist_ok=True)
                proc = Mock(stdin=StringIO())
                active = Conversation(folder, proc, "", None, False)
                active.session, active.phase = "fixture", "responding"
                agent.sessions[job] = active
                operation = {"method":"session/request_permission","id":4,"params":{
                    "toolCall":{"title":"写入草案"}, "options":options}}
                active._receive(operation)
                wait("""!!pane.querySelector('[data-permission="4"]')""")
                click('#chat-review-size')
                click('#chat-review-auto-approve')
                wait("!large.open && document.querySelector('#chat-auto-approve').checked")
                assert agent.providers()["autoApproveTools"] and not active.pending
                assert json.loads(proc.stdin.getvalue())["result"]["outcome"]["optionId"]=="proceed_once"
                operation["id"] = 5
                operation["params"]["toolCall"]["_meta"] = {"qwenInteractionKind":"user_question","qwenQuestions":question["questions"]}
                active._receive(operation)
                wait("""!!pane.querySelector('[data-permission="5"] fieldset')""")
                click('#chat-auto-approve')
                wait("!document.querySelector('#chat-auto-approve').checked && !document.querySelector('#chat-review-auto-approve').checked")
                assert not agent.providers()["autoApproveTools"] and "5" in active.pending
                click('[data-do=settings]')
                wait("!!document.querySelector('#providers-form [name=autoApproveTools]')")
                assert not js("document.querySelector('[name=autoApproveTools]').checked")
                click('[name=autoApproveTools]')
                click('[data-do=save-key]')
                wait("document.querySelector('#toast').textContent.includes('套餐与模型配置已保存')")
                assert agent.providers()["autoApproveTools"]
            except Exception:
                errors.append(traceback.format_exc())
            finally:
                win.destroy()

        try:
            webview.start(check, gui="edgechromium", storage_path=str(Path(temp)/"browser"))
        finally:
            server.shutdown()
            server.server_close()
            agent.shutdown()
        if errors:
            raise AssertionError(errors[0])
        print("PASS: chat request sizing, scrolling, expansion, pending answers and decisions")


if __name__ == "__main__":
    main()
