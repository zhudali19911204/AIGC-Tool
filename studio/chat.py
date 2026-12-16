"""A task's interactive Qwen Code session over ACP stdio."""
import copy
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from queue import SimpleQueue

from .assets import board_shot_assets
from .store import Problem
from . import segment_insert, segments, shot_optimization, staging
from .vision import pending_part, prompt_attachments, visual_turns
from .wan_tool import atomic_json, model_id, model_spec, prompt_name_issue


PROMPT_WRITE_TIMEOUT = 45


def transcript(folder):
    path = folder / "conversation.json"
    if path.is_file():
        return json.loads(path.read_text("utf-8"))
    return {"session": None, "messages": []}


def content_text(content):
    if isinstance(content, list):
        return "\n".join(filter(None, (content_text(item) for item in content)))
    if not isinstance(content, dict):
        return ""
    if content.get("type") == "diff":
        return str(content.get("path", "")) + "\n" + str(content.get("newText", ""))
    if content.get("type") == "content":
        return content_text(content.get("content"))
    return content.get("text", "") if content.get("type") == "text" else ""


class Conversation:
    def __init__(self, folder, proc, secret, initial, find_previous, on_close=None, shot_prompt=False, *, auto_approve_tools=False):
        self.folder, self.proc, self.secret = folder, proc, secret
        saved = transcript(folder)
        self.session, self.messages = saved["session"], saved["messages"]
        self.initial, self.find_previous = initial, find_previous
        self.shot_prompt = shot_prompt
        self.auto_approve_tools = auto_approve_tools
        self.can_send_images = self.sent_visual_context = False
        self.visual_queue = []
        self.draft_to_check = None
        self.quick_job = False
        self.sent_part = None
        self.on_close = on_close
        self.lock = threading.RLock()
        self.phase = "starting"
        self.pending = {}
        self.requests = {}
        self.serial = 0
        self.skip_replay = False
        self.version = 0
        self.last_save = 0
        self.stderr = deque(maxlen=4)
        self.failure = ""
        self.idle_timer = None
        self.startup_timer = None
        self.outbox = None
        self.delivery_timer = None

    def start(self):
        self.outbox = SimpleQueue()
        threading.Thread(target=self._send_packets, daemon=True).start()
        threading.Thread(target=self._drain_errors, daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()
        with self.lock:
            self.startup_timer = threading.Timer(60, self._startup_timeout)
            self.startup_timer.daemon = True
            self.startup_timer.start()
            self._request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                          "clientInfo": {"name": "yingge", "title": "映格分镜工作台", "version": "1"}})

    def _clean(self, value):
        value = str(value)
        if self.secret:
            value = value.replace(self.secret, "[已隐藏]")
        return re.sub(r"sk-sp-[A-Za-z0-9_-]+", "[已隐藏]", value)

    def _startup_timeout(self):
        with self.lock:
            if self.phase == "starting":
                self.failure = "连接创作对话超时，可以重新连接。"
                self._add("system", self.failure)
                self.stop()

    def _drain_errors(self):
        with self.proc.stderr as stream:
            for line in stream:
                self.stderr.append(self._clean(line.strip())[:350])

    def _write_packet(self, packet):
        try:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **packet}, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise Problem("会话连接已关闭，可以重新连接。", 409) from exc

    def _send_packets(self):
        # Qwen can send notifications while accepting a large prompt. Keep stdout draining.
        failure = None
        try:
            for packet, timer in iter(self.outbox.get, None):
                try:
                    if self.phase != "offline" or packet.get("method") != "session/prompt":
                        self._write_packet(packet)
                finally:
                    if timer:
                        timer.cancel()
        except Problem as exc:
            failure = str(exc)
        finally:
            try:
                self.proc.stdin.close()
            except (OSError, ValueError):
                pass
        if failure:
            with self.lock:
                if self.phase != "offline":
                    self.failure = failure
                    self._add("system", failure)
                    self.stop()

    def _write(self, packet):
        if self.outbox is None:
            self._write_packet(packet)
            return
        timer = None
        if packet.get("method") == "session/prompt":
            timer = threading.Timer(PROMPT_WRITE_TIMEOUT, self._delivery_timeout, args=(packet["id"],))
            timer.daemon = True
            self.delivery_timer = timer
            timer.start()
        self.outbox.put((packet, timer))

    @property
    def sending(self):
        return self.phase == "responding" and self.delivery_timer is not None and not self.delivery_timer.finished.is_set()

    def _delivery_timeout(self, ident):
        with self.lock:
            if self.phase != "offline" and self.requests.get(ident) == "session/prompt" and not self.delivery_timer.finished.is_set():
                self.failure = "发送创作资料超时，连接已暂停。可在任务列表继续原任务。"
                self._add("system", self.failure)
                self.stop()

    def _request(self, method, params):
        self.serial += 1
        self.requests[self.serial] = method
        self._write({"id": self.serial, "method": method, "params": params})

    def _changed(self, save=False):
        self.version += 1
        if save or time.monotonic() - self.last_save >= 1:
            atomic_json(self.folder / "conversation.json", {"session": self.session, "messages": self.messages})
            self.last_save = time.monotonic()

    def _add(self, role, text, chunk=False):
        if not text:
            return
        text = self._clean(text)
        if chunk and self.messages and self.messages[-1]["role"] == role:
            self.messages[-1]["text"] += text
        else:
            self.messages.append({"role": role, "text": text})
        self._changed()

    def _update(self, event):
        kind = event.get("sessionUpdate")
        if self.skip_replay:
            return
        if kind in ("agent_message_chunk", "user_message_chunk"):
            role = "assistant" if kind == "agent_message_chunk" else "user"
            self._add(role, content_text(event.get("content")), chunk=True)
        elif kind in ("tool_call", "tool_call_update"):
            call = event.get("toolCallId")
            item = next((m for m in reversed(self.messages) if m.get("call") == call), None)
            if not item:
                item = {"role": "tool", "call": call, "text": "", "title": "工具操作"}
                self.messages.append(item)
            if event.get("title"):
                item["title"] = self._clean(event["title"])
            if event.get("status"):
                item["status"] = event["status"]
            detail = content_text(event.get("content"))
            if detail:
                item["text"] = self._clean(detail)
            self._changed()

    def _receive(self, message):
        method = message.get("method")
        params = message.get("params") or {}
        ident = message.get("id")
        if method == "session/update":
            self._update(params["update"])
        elif method == "session/request_permission":
            tool = params["toolCall"]
            meta = tool.get("_meta") or {}
            details = content_text(tool.get("content"))
            raw = tool.get("rawInput")
            if isinstance(raw, dict) and raw:
                details = "\n".join(filter(None, (json.dumps(raw, ensure_ascii=False), details)))
            self.pending[str(ident)] = {
                "id": ident, "title": self._clean(tool.get("title") or "工具操作"),
                "text": self._clean(details), "options": params["options"],
                "questions": meta.get("qwenQuestions", []),
                "interactionKind": meta.get("qwenInteractionKind")}
            self._auto_approve(ident)
            self._changed(True)
        elif method and ident is not None:
            self._write({"id": ident, "error": {"code": -32601, "message": "Method not supported"}})
        elif method == "$/cancel_request":
            item = self.pending.pop(str(params.get("requestId", params.get("id"))), None)
            if item:
                self._write({"id": item["id"], "result": {"outcome": {"outcome": "cancelled"}}})
            self._changed()
        elif method is None and ident in self.requests:
            self._response(self.requests.pop(ident), message)

    def _response(self, method, message):
        result = message.get("result") or {}
        error = message.get("error")
        cwd = {"cwd": str(self.folder), "mcpServers": []}
        if error:
            detail = self._clean(error.get("message", "会话请求失败"))
            if (method == "session/load" and "not found" in detail.lower()
                    and not any(m.get("role") in ("assistant", "tool", "action") for m in self.messages)):
                # The outgoing prompt is saved locally even if Qwen never received it.
                self.session = None
                self.skip_replay = False
                self._request("session/new", cwd)
                return
            if method == "session/prompt":
                self.failure = detail
                self.visual_queue.clear()
                self.draft_to_check = None
                self.sent_visual_context = False
                self._add("system", detail)
                self._idle()
                return
            if method != "session/list":
                raise Problem(detail)
        if method == "initialize":
            self.can_send_images = bool(result.get("agentCapabilities", {}).get("promptCapabilities", {}).get("image"))
            if self.session and any(m.get("role") != "system" for m in self.messages):
                self.skip_replay = True
                self._request("session/load", {**cwd, "sessionId": self.session})
            elif self.find_previous:
                self._request("session/list", {"cwd": str(self.folder)})
            else:
                self._request("session/new", cwd)
        elif method == "session/list":
            matches = [s for s in result.get("sessions", []) if s.get("cwd") and Path(s["cwd"]) == self.folder]
            if matches:
                self.session = max(matches, key=lambda s: s.get("updatedAt", ""))["sessionId"]
                self._request("session/load", {**cwd, "sessionId": self.session})
            else:
                self._request("session/new", cwd)
        elif method in ("session/new", "session/load"):
            self.session = result.get("sessionId") or self.session
            self.skip_replay = False
            self._idle()
            if self.initial:
                initial, self.initial = self.initial, None
                try:
                    self.send(initial)
                except Problem as exc:
                    self.failure = str(exc)
                    self._add("system", self.failure)
        elif method == "session/prompt":
            reason = result.get("stopReason", "end_turn")
            if reason == "cancelled":
                self._add("system", "已停止本轮回复。")
            self._idle()
            if reason != "end_turn":
                self.visual_queue.clear()
                self.draft_to_check = None
                self.sent_visual_context = False
            elif self.visual_queue:
                self._send_blocks(self.visual_queue.pop(0))
            elif self.draft_to_check:
                self._check_draft_assets()
            elif self.quick_job:
                stage = pending_part(self.folder)
                if stage and stage != self.sent_part:
                    try:
                        self.send("/studio-task")
                    except (Problem, OSError, ValueError) as exc:
                        self.failure = str(exc)
                        self._add("system", self.failure)

    def _check_draft_assets(self):
        # One correction in the same user-started generation. Never open a new session to retry.
        manifest, self.draft_to_check = self.draft_to_check, None
        try:
            with (self.folder / "result.json").open("rb") as stream:
                raw = stream.read(2_000_001)
            if len(raw) > 2_000_000:
                return
            draft = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(draft, dict):
                return
            if manifest["kind"] == "scene_check":
                staging.results(manifest, draft)
            elif manifest["kind"] in shot_optimization.KINDS:
                shot_optimization.draft(manifest, draft)
            elif manifest["kind"] == "insert_segment":
                segment_insert.draft(manifest, draft)
            elif manifest["kind"] == "prompt":
                issue = prompt_name_issue(draft.get("prompt"), manifest["promptCharacters"])
                if issue:
                    raise Problem(issue)
            else:
                shots = draft.get("shots")
                if not isinstance(draft.get("script"), str) or not isinstance(shots, list) or not all(isinstance(s, dict) for s in shots):
                    return
                assignments = (board_shot_assets(manifest["assets"], draft["script"], shots, require_all=True,
                                                 characters=manifest.get("promptCharacters"), limit=model_spec(manifest)["maxImages"])
                               if manifest.get("assets") else [[] for _ in shots])
                if "segmentDurations" in manifest:
                    rows = [dict(duration=s.get("duration"), assetIds=ids) for s, ids in zip(shots, assignments)]
                    segments.assign(rows, shots, manifest["segmentDurations"], model_id(manifest))
                    segments.check_images(rows, model_id(manifest))
        except Problem as exc:
            if manifest["kind"] == "scene_check":
                self._add("system", "正在请创作助手补全机位检查。")
                self._send_blocks([{"type":"text", "text":f"机位检查尚未通过：{exc} 请逐镜核对附图、清单及 contextId 后更新 result.json。"}])
                return
            if manifest["kind"] in shot_optimization.KINDS:
                self._add("system", "正在请创作助手补全优化草案。")
                self._send_blocks([{"type":"text", "text":f"工作台核对了本轮优化草案。{exc} 请按 optimization.fields 和原优化要求修正 result.json。"}])
                return
            self._add("system", "正在请创作助手补全资产引用和人物名称。")
            self._send_blocks([{"type":"text", "text":f"工作台核对了本轮 result.json。{exc}\n请核对片段时长及分镜资产，在提示词正文中用人物原名写清动作。保留原剧情、运镜和总时长，将完整修订写回 result.json。"}])
        except (OSError, ValueError):
            return  # The normal result importer reports unreadable or incomplete files.

    def _idle(self):
        if self.startup_timer:
            self.startup_timer.cancel()
        self.phase = "idle"
        self.pending.clear()
        self._changed(True)
        self.idle_timer = threading.Timer(300, self._release_idle)
        self.idle_timer.daemon = True
        self.idle_timer.start()

    def _release_idle(self):
        with self.lock:
            if self.phase == "idle":
                self.stop()

    def _read(self):
        try:
            with self.proc.stdout as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    try:
                        packet = json.loads(line)
                    except ValueError:
                        continue
                    with self.lock:
                        self._receive(packet)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.failure = self._clean(exc)[:600]
        finally:
            with self.lock:
                if self.phase not in ("idle", "offline"):
                    self.failure = self.failure or next((s for s in reversed(self.stderr) if s), "会话连接已中断，可以继续。")
                    self._add("system", self.failure)
                self.stop()

    def _send_blocks(self, blocks):
        self._request("session/prompt", {"sessionId": self.session, "prompt": blocks})
        if self.idle_timer:
            self.idle_timer.cancel()
        self.failure = ""
        self.phase = "responding"

    def send(self, text):
        with self.lock:
            if self.phase != "idle":
                raise Problem("请等待本轮回复，或先停止本轮。", 409)
            blocks = [{"type": "text", "text": text}]
            stage = pending_part(self.folder) if self.quick_job else None
            add_context = self.shot_prompt and (text == "/studio-task" or not self.sent_visual_context or stage != self.sent_part)
            if add_context:
                manifest = self.folder / "input.json"
                data = json.loads(manifest.read_text("utf-8-sig"))
                self.quick_job = data.get("kind") == "quick"
                stage = pending_part(self.folder) if self.quick_job else None
                turns = visual_turns(text, prompt_attachments(self.folder, self.can_send_images, stage or manifest))
                count = sum(b["type"] == "image" for turn in turns for b in turn)
                blocks, self.visual_queue = turns[0], turns[1:]
                self.sent_part = stage
            self._send_blocks(blocks)
            if add_context:
                self.sent_visual_context = True
            if add_context and text == "/studio-task":
                if data.get("requireAllAssets") or data.get("kind") in ("board", "optimize", "optimize_segment", "insert_segment", "scene_check") or (data.get("kind") == "prompt" and data.get("promptCharacters")):
                    self.draft_to_check = data
                if stage:
                    text = f"根据前段实际视频续写第 {int(stage.parent.name[5:])} 段提示词"
                elif self.quick_job:
                    text = f"生成完整视频 · 已附 {count} 张素材图"
                elif data.get("kind") == "board":
                    text = "生成剧本与分镜" + (f" · {len(data['segmentDurations'])} 个片段" if data.get("segmentDurations") else "")
                    if data.get("assets"):
                        text += f" · 已附 {len(data['assets'])} 张资产图"
                elif data.get("kind") == "autocut":
                    text = f"AI 自动剪辑 · 已附 {len(data['sources'])} 段素材的画面与时间码"
                elif data.get("kind") == "scene_check":
                    text = f"检查片段机位 · {len(data['checkShots'])} 个分镜 · {len(data['catalog'])} 张场景机位图"
                elif data.get("kind") == "segment":
                    text = f"生成片段 {data['segmentNumber']} · {len(data['plannedShots'])} 个分镜 · {data['duration']} 秒"
                elif data.get("kind") == "rough":
                    text = "整片试拍"
                elif data.get("kind") == "insert_segment":
                    text = f"规划追加片段 · 插入第 {data['insertNumber']} 段 · {data['target']} 秒"
                    if data["assets"]:
                        text += f" · 已附 {len(data['assets'])} 张参考图"
                    if data["notes"]:
                        text += "\n" + data["notes"]
                elif data.get("kind") in shot_optimization.KINDS:
                    opts = data["optimization"]
                    text = "优化" + "、".join(shot_optimization.LABELS[k] for k in opts["fields"])
                    if data["kind"] == "optimize_segment":
                        text = f"片段 {data['segmentNumber']} · {len(data['plannedShots'])} 个分镜 · " + text
                    elif data["versionReferences"]:
                        text += " · 参考本镜 " + "、".join(f"V{r['version']}" for r in data["versionReferences"])
                    if opts["notes"]:
                        text += "\n" + opts["notes"]
                elif data.get("kind") == "video":
                    text = f"生成当前分镜 · {data['shot']['title']}"
                    if data.get("matchFrames"):
                        for side, label in (("previous", "前镜尾帧"), ("next", "后镜首帧")):
                            source = data["frameNeighbors"].get(side)
                            if source:
                                text += f" · {label}（镜头 {source['number']:02d} · V{source['version']}）"
                    if data.get("previousShots"):
                        shots = data["previousShots"]
                        text += f" · 参考前 {len(shots)} 镜，其中 {sum(bool(s.get('file')) for s in shots)} 个已选版本"
                    if data.get("shotNotes"):
                        text += "\n" + data["shotNotes"]
                elif data.get("previousShots"):
                    shots = data["previousShots"]
                    text = f"参考前 {len(shots)} 镜 · {sum(bool(s.get('file')) for s in shots)} 个视频版本 · 生成提示词"
                else:
                    text = f"生成提示词 · 已附 {count} 张参考图" if count else "按镜头文字生成提示词"
                if data.get("blockingGuides"):
                    text += f" · 已附 {len(data['blockingGuides'])} 张人物站位图"
            self._add("user", text)
            self._changed(True)

    def set_auto_approve_tools(self, enabled):
        with self.lock:
            if self.auto_approve_tools == enabled:
                return
            self.auto_approve_tools = enabled
            for ident in list(self.pending):
                self._auto_approve(ident)
            self._changed(True)

    def _auto_approve(self, ident):
        item = self.pending.get(str(ident))
        if (not self.auto_approve_tools or self.phase != "responding" or not item
                or item["questions"] or item.get("interactionKind") == "user_question"):
            return
        # Grant each tool once so switching this preference off takes effect immediately.
        choice = next((o for o in item["options"] if o["kind"] == "allow_once"), None)
        if choice:
            self.decide(ident, choice["optionId"], {}, automatic=True)

    def decide(self, ident, option, answers, *, automatic=False):
        with self.lock:
            item = self.pending.get(str(ident))
            choice = next((o for o in item["options"] if o["optionId"] == option), None) if item else None
            if not choice:
                raise Problem("这项确认已经结束，请查看最新对话。", 409)
            result = {"outcome": {"outcome": "selected", "optionId": option}}
            if item["questions"] and choice["kind"].startswith("allow"):
                indices = {str(i) for i in range(len(item["questions"]))}
                if (not isinstance(answers, dict) or set(answers) != indices or
                        any(not isinstance(v, str) or not v.strip() or len(v) > 12000 for v in answers.values())):
                    raise Problem("请先填写回答。")
                result["answers"] = answers
            self._write({"id": item["id"], "result": result})
            self.pending.pop(str(ident))
            lines = [item["title"] + " · " + ("自动允许" if automatic else choice["name"])]
            if result.get("answers"):
                for i, question in enumerate(item["questions"]):
                    lines.extend((question.get("question", ""), answers[str(i)]))
            self._add("action", "\n".join(lines))
            self._changed(True)

    def cancel(self):
        with self.lock:
            if self.phase != "responding":
                return
            self.draft_to_check = None
            self._write({"method": "session/cancel", "params": {"sessionId": self.session}})
            for item in self.pending.values():
                self._write({"id": item["id"], "result": {"outcome": {"outcome": "cancelled"}}})
            self.pending.clear()
            self.phase = "stopping"
            self._changed(True)

    def snapshot(self):
        with self.lock:
            return {"messages": copy.deepcopy(self.messages), "permissions": copy.deepcopy(list(self.pending.values())),
                    "phase": "sending" if self.sending else self.phase, "version": self.version, "failure": self.failure,
                    "autoApproveTools": self.auto_approve_tools}

    def stop(self):
        with self.lock:
            if self.phase == "offline":
                return
            if self.phase == "responding" and self.proc.poll() is None:
                try:
                    self.cancel()
                except Problem:
                    pass
            self.phase = "offline"
            self.pending.clear()
            if self.idle_timer:
                self.idle_timer.cancel()
            if self.startup_timer:
                self.startup_timer.cancel()
            if self.delivery_timer:
                self.delivery_timer.cancel()
            if self.outbox is not None:
                self.outbox.put(None)
            else:
                try:
                    self.proc.stdin.close()
                except (OSError, ValueError):
                    pass
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if os.name == "nt" and self.proc.poll() is None:
                    # The Windows CLI can have a second Node process holding the same pipes.
                    try:
                        subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if self.proc.poll() is None:
                    self.proc.kill()
                self.proc.wait(timeout=5)
            finally:
                self._changed(True)
                if self.on_close:
                    self.on_close()
