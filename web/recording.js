export function openVoiceSample(project, shot, {modal, button, esc, url, fail, current, save, back, library=false}) {
  const prior = shot?.voiceReference;
  const canRecord = !!(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
  const existing = prior?.source === "file" && prior.file && (!prior.duration || prior.duration >= 5);
  const sources = [...(existing ? [["existing", "使用本镜之前保存的录音"]] : []),
    ...(canRecord ? [["mic", "麦克风录制"]] : []), ["file", "本地录音文件"]];
  const modes = sources.map(([key, name]) => `<option value="${key}">${name}</option>`).join("");
  modal(library?"添加音色资产":"添加我的音色", `<form id="recording-form" class="recording-form">
    <p class="modal-copy">用平时说话的声音读一段任意内容，建议 10–20 秒。之后每个镜头都可以用这个音色朗读新台词。</p>
    <label class="field"><span>音色名称</span><input name="voiceName" value="我的声音" maxlength="60" required></label>
    <label class="field"><span>样本来源</span><select name="source">${modes}</select></label>
    ${existing ? `<div data-source="existing"><p class="hint">${esc(prior.name)}${prior.duration ? " · " + Number(prior.duration).toFixed(1) + " 秒" : ""}</p>
      <audio controls preload="none" aria-label="试听原有录音" src="${esc(url(prior.file))}"></audio></div>` : ""}
    <div data-source="mic" hidden><div class="recording-controls"><button type="button" class="button light" data-mic>开始录音</button>
      <span class="hint" role="status" data-clock></span></div></div>
    <label class="field" data-source="file" hidden><span>录音文件</span><input type="file" name="file" accept=".wav,.mp3,.m4a,.webm"></label>
    <audio controls hidden preload="metadata" data-preview aria-label="试听待保存的录音"></audio>
    <p class="hint">支持 5–60 秒、10 MB 以内的录音，请包含至少 5 秒清晰连续的单人说话声。创建时将录音发给百炼复刻，并在本机资产库保存最多 15 秒样音，用于试听和万相角色音色。</p>
  </form>`, button("sample-back", library?"返回资产库":"返回配音", "light") + button("apply-recording", "创建音色", "accent", "check"));
  const form = document.querySelector("#recording-form");
  form.back = back;
  const {source, file, voiceName} = form.elements;
  const mic = form.querySelector("[data-mic]"), clock = form.querySelector("[data-clock]");
  const preview = form.querySelector("[data-preview]");
  const submit = form.closest("dialog").querySelector('[data-do="apply-recording"]');
  let stream, recorder, timer, limit, blob, previewUrl, generation = 0, pending = false, saving = false;
  const live = () => form.closest("dialog[open]") && current(project?.id, shot?.id);
  function stopMic() {
    clearInterval(timer);
    clearTimeout(limit);
    if (recorder?.state === "recording") recorder.stop();
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
  }
  function setPreview(selected) {
    preview.pause();
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = selected ? URL.createObjectURL(selected) : "";
    if (previewUrl) preview.src = previewUrl;
    else preview.removeAttribute("src");
    preview.hidden = !previewUrl;
  }
  function reset() {
    generation++;
    stopMic();
    blob = null;
    pending = false;
    setPreview(null);
  }
  function render() {
    for (const section of form.querySelectorAll("[data-source]")) section.hidden = section.dataset.source !== source.value;
    const active = recorder?.state === "recording";
    mic.disabled = pending || saving;
    mic.textContent = active ? "停止录音" : blob ? "重新录音" : "开始录音";
    submit.disabled = saving || pending || active || !voiceName.value.trim()
      || (source.value === "mic" && !blob) || (source.value === "file" && !file.files.length);
    submit.textContent = saving ? "正在创建音色…" : "创建音色";
    source.disabled = file.disabled = voiceName.disabled = saving;
  }
  source.onchange = () => {
    reset();
    form.querySelectorAll("audio").forEach(player => player.pause());
    clock.textContent = "";
    if (source.value === "file") setPreview(file.files[0]);
    render();
  };
  file.onchange = () => { setPreview(file.files[0]); render(); };
  voiceName.oninput = render;
  mic.onclick = async () => {
    if (recorder?.state === "recording") { stopMic(); return; }
    reset();
    const attempt = generation;
    pending = true;
    clock.textContent = "正在打开麦克风…";
    render();
    try {
      const acquired = await navigator.mediaDevices.getUserMedia({audio: true});
      if (!live() || attempt !== generation) { acquired.getTracks().forEach(t => t.stop()); return; }
      stream = acquired;
      const mimeType = ["audio/webm;codecs=opus", "audio/mp4"].find(type => MediaRecorder.isTypeSupported(type));
      if (!mimeType) throw Error("当前桌面窗口无法录制可导入的格式，可以选择本地录音文件。");
      recorder = new MediaRecorder(stream, {mimeType});
      const pieces = [];
      recorder.ondataavailable = event => { if (event.data.size) pieces.push(event.data); };
      recorder.onstop = () => {
        if (!live() || attempt !== generation) return;
        stopMic();
        pending = false;
        blob = pieces.length ? new Blob(pieces, {type: mimeType}) : null;
        setPreview(blob);
        clock.textContent = blob ? "录制完成，可试听" : "没有录到声音，请重试";
        render();
      };
      recorder.onerror = () => {
        if (live() && attempt === generation) {
          reset(); clock.textContent = "录音中断，请检查麦克风后重试。"; render();
        }
      };
      recorder.start();
      pending = false;
      const start = performance.now();
      const tick = () => { clock.textContent = `正在录音 · ${Math.floor((performance.now() - start) / 1000)} / 60 秒`; };
      tick();
      timer = setInterval(tick, 200);
      limit = setTimeout(stopMic, 59800);
      render();
    } catch (error) {
      if (attempt !== generation || !live()) return;
      reset();
      clock.textContent = "";
      render();
      fail(Error(error.name === "NotAllowedError" ? "麦克风权限未开启，可以允许访问或选择本地录音文件。" :
        error.name === "NotFoundError" ? "未找到麦克风，可以选择本地录音文件。" : error.message));
    }
  };
  form.apply = async () => {
    if (!live() || submit.disabled) return;
    let input;
    if (source.value === "mic") {
      const ext = blob.type.includes("mp4") ? "m4a" : "webm";
      input = new File([blob], "麦克风录音." + ext, {type: blob.type});
    } else if (source.value === "file") input = file.files[0];
    if (input && input.size > 10 * 1024 * 1024) throw Error("请选择 10 MB 以内的音色样本。");
    saving = true;
    render();
    try {
      await save(project, shot, voiceName.value.trim(), input, prior?.id, form);
    } finally {
      saving = false;
      if (live()) render();
    }
  };
  form.dispose = reset;
  render();
}
