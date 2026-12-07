import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.chat import Conversation


# Both ends send frames larger than an OS pipe. Neither end can wait for its own
# synchronous write to finish before it starts reading the other end.
PEER = """
import json, sys, time
def read(): return json.loads(sys.stdin.readline())
def send(value): print(json.dumps(value), flush=True)
def result(request, **fields): send({'jsonrpc':'2.0','id':request['id'],'result':fields})
init = read()
result(init, agentCapabilities={'promptCapabilities':{'image':True}})
request = read()
if request['method']=='session/list':
    result(request, sessions=[{'cwd':request['params']['cwd'],'sessionId':'gone'}])
    request = read()
if request['method']=='session/load':
    send({'id':request['id'],'error':{'code':-32002,'message':'Resource not found: session:gone'}})
    request = read()
assert request['method']=='session/new'
result(request, sessionId='fresh')
if sys.argv[1]=='stall': time.sleep(20)
send({'method':'test/notification','params':{'padding':'n'*256000}})
p = read()
assert p['method']=='session/prompt' and len(p['params']['prompt'][1]['data'])==600000
send({'method':'session/update','params':{'update':{'sessionUpdate':'agent_message_chunk',
      'content':{'type':'text','text':'two-way transfer complete'}}}})
result(p, stopReason='end_turn')
for _ in sys.stdin: pass
"""


class ChatTransportTests(unittest.TestCase):
    def run_peer(self, mode, check, saved_user_prompt=False):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder/"input.json").write_text('{"kind":"quick"}', encoding="utf-8")
            messages = [{"role":"system","text":"Earlier connection ended"}]
            if saved_user_prompt:
                messages.append({"role":"user","text":"Previous outgoing prompt"})
            (folder/"conversation.json").write_text(json.dumps({
                "session":"empty-session-before-disconnect",
                "messages":messages}), encoding="utf-8")
            child = subprocess.Popen([sys.executable, "-u", "-c", PEER, mode], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            closed = threading.Event()
            session = Conversation(folder, child, "", "/studio-task", True, on_close=closed.set, shot_prompt=True)
            image = {"type":"image","mimeType":"image/jpeg","data":"AAAA"*150000}
            try:
                with patch("studio.chat.prompt_attachments", return_value=[image]):
                    session.start()
                    check(session, closed)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=4)
                session.stop()
                self.assertTrue(closed.wait(2))
                child.stdout.close()
                child.stderr.close()

    def test_large_prompt_and_simultaneous_stdout_resume_empty_session(self):
        def verify(session, closed):
            end = time.monotonic() + 6
            while time.monotonic()<end:
                if session.phase=="idle" and any(m["text"]=="two-way transfer complete" for m in session.messages):
                    break
                time.sleep(.025)
            self.assertEqual(session.session, "fresh")
            self.assertTrue(any(m["text"]=="two-way transfer complete" for m in session.messages))
            self.assertEqual(session.snapshot()["phase"],"idle")
        for saved_user_prompt in (False, True):
            with self.subTest(saved_user_prompt=saved_user_prompt):
                self.run_peer("normal", verify, saved_user_prompt=saved_user_prompt)

    def test_unresponsive_stdin_keeps_chat_readable_and_times_out(self):
        def verify(session, closed):
            end=time.monotonic()+3
            while time.monotonic()<end and not session.sending:
                time.sleep(.01)
            self.assertTrue(session.sending)
            self.assertEqual(session.snapshot()["phase"],"sending")
            self.assertTrue(closed.wait(6))
            self.assertEqual(session.snapshot()["phase"],"offline")
            self.assertIn("发送创作资料超时",session.failure)
            self.assertIsNotNone(session.proc.poll())
        with patch("studio.chat.PROMPT_WRITE_TIMEOUT",.45):
            self.run_peer("stall",verify)
