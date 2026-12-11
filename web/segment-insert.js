import {assetCategories} from "./assets.js";
import {videoOptions, videoProfile} from "./video-models.js";

export function insertionForm(project, anchor, side, assets, saved, {modal,button,field,esc,url,cfg}){
  const groups=project.segments;
  const index=groups.findIndex(group=>group.shotIds.includes(anchor));
  if(index<0&&(anchor!==null||groups.length))throw Error("原片段已变更，请重新选择插入位置。");
  const slot=index<0?0:index+(side==="after"?1:0);
  const left=groups[slot-1],right=groups[slot];
  const position=left&&right?`片段 ${left.number} 与片段 ${right.number} 之间`:left?`片段 ${left.number} 之后`:right?`片段 ${right.number} 之前`:"第一个片段";
  const shots=new Map(project.shots.map(s=>[s.id,s]));
  const nearby=(groups[index]?.shotIds||[]).flatMap(id=>shots.get(id).assetIds||[]);
  const defaults=nearby.length?nearby:project.briefAssetIds;
  const available=assets.filter(a=>!a.archived||project.shotAssets[a.id]);
  const present=new Set(available.map(a=>a.id));
  const selected=new Set((saved?.assetIds||defaults).filter(id=>present.has(id)));
  const cards=available.map(a=>`<label class="picker-card"><input type="checkbox" name="asset" value="${esc(a.id)}"${selected.has(a.id)?" checked":""}>
    <img src="${esc(url(a.file))}" alt="" loading="lazy"><span>${assetCategories[a.category]} · ${esc(a.name)}${a.archived?" · 已归档":""}</span></label>`).join("");
  const edges=[[left?.shotIds.at(-1),"前段末镜"],[right?.shotIds[0],"后段首镜"]].filter(([id])=>id).map(([id,label])=>{
    const s=shots.get(id);
    return `<span>${label} · ${esc(s.title)}${s.selected?"（含视频画面）":""}</span>`;
  }).join("");
  const picker=cards?`<details class="insert-assets"><summary>参考资产图 <small data-count aria-live="polite"></small></summary>
    <div class="library-search"><input type="search" aria-label="搜索参考资产" placeholder="搜索人物、场景或道具">
    <button class="text-btn" type="button" data-select-assets>全选当前结果</button></div>
    <div class="picker-grid">${cards}</div></details>`:"";
  modal("追加片段",`<form id="segment-insertion" data-project="${esc(project.id)}" data-revision="${project.revision}">
    <p class="insert-position">${position}</p><div class="insert-neighbors hint">${edges}</div>
    ${field("新片段剧情",`<textarea name="notes" rows="3" maxlength="4000" placeholder="想补充什么动作、转场或对白？留空时由 AI 根据上下文构思。">${esc(saved?.notes||"")}</textarea>`)}
    ${field("规划使用的视频模型",`<select name="videoModel">${videoOptions(cfg,saved?.videoModel,esc)}</select>`)}
    ${field("片段时长（秒）",`<input name="duration" type="number" min="2" max="${videoProfile(cfg,saved?.videoModel).maxDuration}" step="1" required value="${esc(saved?.duration??6)}">`)}
    ${picker}<p class="hint">DeepSeek 会结合全部选图和相邻片段编写剧情、规划分镜。预览时可查看每镜使用的素材和万相提示词。</p></form>`,
    button("close","取消","light")+button("plan-insertion","生成分镜与提示词","accent","spark",'form="segment-insertion"'));
  const form=document.querySelector("#segment-insertion");
  form.elements.videoModel.addEventListener("change",()=>{form.elements.duration.max=videoProfile(cfg,form.elements.videoModel.value).maxDuration;});
  form.addEventListener("submit",e=>{
    e.preventDefault();
    form.closest("dialog").querySelector('[data-do="plan-insertion"]').click();
  });
  const updateCount=()=>{if(cards)form.querySelector("[data-count]").textContent=`已选 ${selected.size} 张`;};
  updateCount();
  form.addEventListener("change",e=>{
    if(e.target.name!=="asset")return;
    if(e.target.checked)selected.add(e.target.value);else selected.delete(e.target.value);
    updateCount();
  });
  form.querySelector("[data-select-assets]")?.addEventListener("click",()=>{
    for(const input of form.querySelectorAll(".picker-card:not([hidden]) input")){
      input.checked=true;
      selected.add(input.value);
    }
    updateCount();
  });
  form.querySelector('[type="search"]')?.addEventListener("input",e=>{
    const term=e.target.value.trim().toLowerCase();
    form.querySelectorAll(".picker-card").forEach(card=>{card.hidden=!card.textContent.toLowerCase().includes(term);});
  });
  form.readInsertion=()=>({anchor,side,notes:form.elements.notes.value,duration:Number(form.elements.duration.value),assetIds:[...selected],videoModel:form.elements.videoModel.value});
}

export function previewInsertion(job, draft, {modal,button,esc}){
  const titles=draft.adjacentTitles;
  const position=titles.previous&&titles.next?`「${titles.previous}」之后、「${titles.next}」之前`:
    titles.previous?`「${titles.previous}」之后`:titles.next?`「${titles.next}」之前`:"第一个片段";
  let time=0;
  const shots=draft.shots.map((s,i)=>{
    const start=time;time+=s.duration;
    const refs=s.assetIds.map(id=>draft.assetLabels[id]).join("、");
    const rows=[["画面",s.visual],["运镜",s.camera],["台词 / 旁白",s.line],["万相提示词",s.prompt],["资产图",refs]];
    return `<section class="insert-shot"><h3>${i+1} · ${esc(s.title)} <small>${start}–${time} 秒</small></h3>
      <dl>${rows.filter(([,v])=>v).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl></section>`;
  }).join("");
  const assetCount=Object.keys(draft.assetLabels).length;
  modal("预览追加片段",`<div class="insert-preview"><p class="insert-position">${esc(position)}</p>
    <p class="hint">${draft.target} 秒 · ${draft.shots.length} 个新分镜${assetCount?` · 已用 ${assetCount} 张参考图`:""}</p><p class="copy">${esc(draft.script)}</p>${shots}</div>`,
    button("close","返回","light")+button("adopt","导入追加片段","accent","plus",
      `data-id="${esc(job.id)}" data-project="${esc(job.project)}" data-digest="${esc(draft.sourceDigest)}" data-shot="${esc(draft.shots[0].id)}" data-inserted="1"`));
}
