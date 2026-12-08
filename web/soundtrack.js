const tracks = {original:"视频原声", music:"背景配乐", narration:"旁白"};
const selectedTake=(shot,versions)=>shot.takes.find(item=>item.id===(versions?.[shot.id]??shot.selected));

export function currentDub(shot) {
  return shot.dubbing?.file && shot.dubbing.text === shot.line ? shot.dubbing : null;
}

export function cutVoice(shot, versions) {
  const take = selectedTake(shot,versions);
  const dub = currentDub(shot);
  if(take?.voiceCast?.length && dub && dub.file===take.baseDubbing)return null;
  return take?.lipSync && !dub?.useForExport ? take : dub;
}

function musicPrompt(project) {
  const shots = project.shots, seconds = shots.reduce((sum, s) => sum + s.duration, 0);
  const sequence = shots.map(s => s.title).join("、").slice(0, 360);
  return [`为《${project.name}》创作一首约 ${seconds} 秒的纯音乐。`,
    project.style && "画面风格：" + project.style, project.brief && "主题：" + project.brief.slice(0, 240),
    "镜头顺序：" + sequence, "随画面推进节奏，给对白留出空间，片尾自然收束。"].filter(Boolean).join("\n");
}

export function shotSpeechPanel(shot, {esc, url, button}) {
  const dub = shot.dubbing;
  const status = dub ? `<span class="hint" data-dub-status>${currentDub(shot) ? esc(dub.voiceName || "当前台词") : "台词已更改，需重新生成"} · ${Number(dub.duration).toFixed(1)} 秒</span>` : "";
  const listen = dub ? `<audio controls preload="none" aria-label="试听本镜配音" src="${esc(url(dub.file))}"></audio>` : "";
  return `<div class="shot-dubbing"><div class="title-row">${button("generate-speech", "生成配音", "light", "spark", `data-id="${esc(shot.id)}"`)}${status}</div>${listen}</div>`;
}

export function readAudioMix(form) {
  const levels = {};
  for (const input of form.querySelectorAll("[data-track-volume]")) {
    levels[input.dataset.trackVolume] = input.valueAsNumber;
  }
  return levels;
}

export function mountSoundtrack(section, project, draft, {esc, url, button, cfg}) {
  const form = section.closest("form");
  const versions=draft.mode==="film"?draft.versions:null;
  const voices = project.shots.map(s => cutVoice(s, versions)).filter(Boolean);
  const nativeVoices=project.shots.some(s=>selectedTake(s,versions)?.voiceCast?.length);
  const source = (!project.narration && voices.length) ? "shots" : draft.narrationSource || project.narrationSource || (voices.length ? "shots" : "file");
  const defaults = {original: project.narration || voices.some(v => !v.lipSync) ? 40 : 100, music: 25, narration: 100};
  const rows = Object.entries(tracks).map(([key, title]) => {
    const original = key === "original";
    const shots = key === "narration" && source === "shots";
    const file = original || shots ? null : project[key];
    const available = original || file || (shots && voices.length);
    const level = available ? (draft.audioMix?.[key] ?? project.audioMix?.[key] ?? defaults[key]) : 0;
    const action = original ? '<button type="button" class="text-btn" data-mute-original>静音原声</button>' :
      button(key === "music" ? "music" : "voice", (project[key] ? "更换" : "导入") + (key === "music" ? "配乐" : "旁白"), "subtle");
    const generate = key === "music" ? button("generate-music", draft.scoreEntry ? "开始生成" : "生成配乐", "light", "spark") : "";
    let settings = "";
    if(original && nativeVoices){
      settings='<p class="hint">万相生成的角色对白和环境声共用原声轨。选用新生成的分镜配音后，会替换对应镜头的原声。</p>';
    }else if (key === "music") {
      const prompt = draft.musicPrompt ?? project.musicPrompt ?? musicPrompt(project);
      settings = `<details class="score-prompt" ${draft.promptOpen ? "open" : ""}><summary>配乐描述</summary>
        <label class="field"><span>情绪、乐器与节奏</span><textarea rows="4" name="musicPrompt" maxlength="2000">${esc(prompt)}</textarea></label></details>
        <p class="hint">MiniMax 生成整片纯音乐，由腾讯云 TokenHub 单独计费。${cfg.hasMusicKey ? "" : button("music-settings","配置配乐密钥","subtle")}</p>
        <p class="hint" data-music-status role="status" hidden></p>`;
    } else if (key === "narration" && (voices.length || project.shots.some(s => s.dubbing) || source === "shots")) {
      const label = `分镜配音 · ${voices.length}/${project.shots.length} 个镜头`;
      settings = `<label class="field"><span>旁白来源</span><select name="narrationSource">
        <option value="shots" ${source === "shots" ? "selected" : ""}>${label}</option>
        ${project.narration ? `<option value="file" ${source === "file" ? "selected" : ""}>整段旁白 · ${esc(project.narrationName || "已导入")}</option>` : ""}
        </select></label>`;
      if (shots) settings += '<p class="hint">配音随镜头顺序播放，超出镜头时长会加快语速。可在镜头详情逐条试听。</p>';
      if (shots && voices.some(v => v.lipSync)) settings += '<p class="hint">部分历史版本保留了原有对白，可在镜头详情生成配音来替换。</p>';
    }
    const listen = file ? `<details class="track-listen"><summary>试听${esc(title)}</summary>
      <audio controls preload="none" data-listen="${key}" aria-label="试听${esc(title)}" src="${esc(url(file))}"></audio></details>` : "";
    return `<div class="soundtrack-row">
      <div class="soundtrack-title"><label for="volume-${key}">${esc(title)}</label><div class="track-actions">${generate}${action}</div></div>${settings}
      ${file ? `<span class="track-file">${esc(project[key+"Name"] || title)}</span>` : ""}
      <div class="volume-row"><input id="volume-${key}" type="range" min="0" max="100" step="1" value="${level}" data-track-volume="${key}" ${available ? "" : "disabled"}>
        <output for="volume-${key}">${level}%</output></div>${listen}</div>`;
  }).join("");
  section.innerHTML = `<h3>音轨与音量</h3><p class="hint">要换掉视频里已有的音乐和人声，请静音原声。配乐覆盖全片，导入的整段旁白从片头播放。</p>${rows}`;

  function applyVolume(input) {
    input.nextElementSibling.value = input.value + "%";
    const key = input.dataset.trackVolume;
    const player = key === "original" ? form.querySelector(".assembly-player") : section.querySelector(`audio[data-listen="${key}"]`);
    if (player) player.volume = input.valueAsNumber / 100;
  }
  for (const input of section.querySelectorAll("[data-track-volume]")) applyVolume(input);
  section.addEventListener("input", event => {
    if (event.target.matches("[data-track-volume]")) applyVolume(event.target);
  });
  section.querySelector("[data-mute-original]").addEventListener("click", () => {
    const input = section.querySelector("#volume-original");
    input.value = 0;
    applyVolume(input);
  });
  for (const details of section.querySelectorAll(".track-listen")) {
    details.addEventListener("toggle", () => { if (!details.open) details.querySelector("audio").pause(); });
  }
  form.addEventListener("play", event => {
    for (const other of form.querySelectorAll("audio, video")) {
      if (other !== event.target) other.pause();
    }
    if (event.target.matches(".assembly-player")) applyVolume(section.querySelector("#volume-original"));
  }, true);
}
