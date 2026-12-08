// Version choices live in this dialog until the user submits a cut.
export function mountVersionPicker(container, shots, previous, {esc, url, icon}) {
  container.innerHTML = `<div class="assembly-heading"><h3>分镜版本</h3><span data-ready-count aria-live="polite"></span></div>
    <ol class="assembly-list">${shots.map((shot, index) => {
      const current = previous[shot.id] ?? shot.selected;
      let selected = current;
      if (!shot.takes.some(take => take.id === current)) {
        selected = Object.hasOwn(previous, shot.id) ? "" : shot.takes.at(-1)?.id;
      }
      const options = shot.takes.map((take, n) =>
        `<option value="${esc(take.id)}" ${take.id === selected ? "selected" : ""}>版本 ${n + 1} · ${esc(take.source || "视频")}</option>`
      ).join("");
      const label = `镜头 ${index + 1} ${shot.title}`;
      const controls = shot.takes.length ?
        `<select data-shot-version="${esc(shot.id)}" aria-label="${esc(label)}的视频版本">
          ${options}<option value="" ${selected?"":"selected"}>AI 剪辑时跳过</option></select>
         <button type="button" class="text-btn" data-preview-take aria-expanded="false" aria-label="试看${esc(label)}">${icon("play")}试看</button>` :
        `<span class="assembly-missing">暂无视频版本</span>
         <button type="button" class="text-btn" data-do="assembly-import" data-id="${esc(shot.id)}">导入 MP4</button>`;
      return `<li data-shot-id="${esc(shot.id)}"><div class="assembly-track">
        <span class="shot-num">${String(index + 1).padStart(2, "0")}</span>
        <div class="assembly-shot"><strong>${esc(shot.title)}</strong><small>${shot.duration} 秒</small></div>
        ${controls}</div></li>`;
    }).join("")}</ol>`;

  function preview(row, takeId) {
    const shot = shots.find(item => item.id === row.dataset.shotId);
    const take = shot?.takes.find(item => item.id === takeId);
    if (!take) return;
    let player = row.querySelector("video");
    if (!player) {
      player = document.createElement("video");
      player.className = "assembly-player";
      player.controls = true;
      player.playsInline = true;
      player.setAttribute("aria-label", shot.title + "版本试看");
      row.append(player);
    }
    player.src = url(take.file);
    player.play().catch(() => {});
  }
  container.addEventListener("click", event => {
    const button = event.target.closest("[data-preview-take]");
    if (!button) return;
    const wasOpen = button.getAttribute("aria-expanded") === "true";
    const player = container.querySelector("video");
    if (player) {
      player.pause();
      player.remove();
    }
    container.querySelector('[aria-expanded="true"]')?.setAttribute("aria-expanded", "false");
    if (wasOpen) return;
    const row = button.closest("li");
    const value = row.querySelector("select").value;
    if (value) {
      button.setAttribute("aria-expanded", "true");
      preview(row, value);
    }
  });
  container.addEventListener("change", event => {
    if (!event.target.matches("select")) return;
    const row = event.target.closest("li");
    if(row.querySelector("video")){
      if(event.target.value)preview(row,event.target.value);
      else {row.querySelector("video").pause();row.querySelector("video").remove();row.querySelector("[data-preview-take]").setAttribute("aria-expanded","false");}
    }
  });
}
