import {voiceOptions} from "./casting.js";
import {sheetPreview} from "./scene-grid.js";
import {videoProfile} from "./video-models.js";

export const assetCategories = {character:"人物", scene:"场景", prop:"道具"};
const sizes = {"1024*1536":"竖幅 · 1024 × 1536", "1536*1024":"横幅 · 1536 × 1024", "1024*1024":"方形 · 1024 × 1024"};
const defaultSizes = {character:"1024*1536", scene:"1536*1024", prop:"1024*1024"};
const $ = selector => document.querySelector(selector);
const categoryOptions = selected => Object.entries(assetCategories).map(([key,name])=>
  `<option value="${key}"${key===selected?" selected":""}>${name}</option>`).join("");

export function createLibrary({api, esc, url, button, field, modal, close, toast, fail, project, shot, cfg, updateProject, generate}) {
  let images = [], profiles = [], category = "", picker = null;
  let requestNumber = 0;
  const byId = id => images.find(a => a.id === id);
  const voiceCharacters = id => images.filter(a => a.category === "character" && a.voice === "profile:"+id).map(a => a.name);
  const label = a => assetCategories[a.category];
  const imageTag = (a, lazy=false) => `<img src="${url(a.file)}" alt="${esc(a.name)}"${lazy?' loading="lazy"':""}>`;

  async function refresh() {
    const number = ++requestNumber;
    const [next,voices] = await Promise.all([api("/api/assets"),api("/api/voice-profiles")]);
    if (number !== requestNumber) return;
    const changed = JSON.stringify(next) !== JSON.stringify(images) || JSON.stringify(voices)!==JSON.stringify(profiles);
    images = next;profiles=voices;
    if (changed && !$("#assets-view").hidden) render();
  }

  function showAddedVoice(profile) {
    requestNumber++;
    profiles = [profile, ...profiles.filter(p => p.id !== profile.id)];
    category = "voice";
    $("#library-search").value = "";
    render();
  }

  function voiceCards(query){
    const state={ready:"可用",pending:"准备中",failed:"样本未通过",retry:"可重新提交"};
    return profiles.map(p=>{
      const people=voiceCharacters(p.id);
      if(!(p.name+" "+people.join(" ")).toLowerCase().includes(query))return "";
      const name=esc(p.name);
      return `<article class="voice-card" data-voice-id="${esc(p.id)}"><strong>${name}</strong><span class="hint">音色 · ${esc(state[p.status]||p.status)}${people.length?" · "+esc(people.join("、")):""}</span>
        ${p.hasSample?`<audio controls preload="none" aria-label="试听${name}" src="/api/voice-profiles/${esc(p.id)}/sample"></audio>`:""}
        <div class="voice-card-actions">
          <button type="button" class="text-btn" data-do="asset-rename-voice" aria-label="修改音色「${name}」的名称">改名</button>
          <button type="button" class="text-btn danger" data-do="asset-ask-delete-voice" aria-label="删除音色「${name}」">删除</button>
          ${p.status==="pending"?'<button type="button" class="text-btn" data-do="asset-refresh-voice">刷新状态</button>':""}
        </div></article>`;
    }).join("");
  }

  function render() {
    const query = $("#library-search").value.trim().toLowerCase();
    const archived = $("#library-scope").value === "archived";
    document.querySelectorAll(".library-types button").forEach(b => b.classList.toggle("active", b.dataset.category === category));
    const isVoice=category==="voice";
    $("#library-scope").hidden=isVoice;
    for(const action of ["asset-upload","asset-generate"])$('#assets-view [data-do="'+action+'"]').hidden=isVoice;
    $('#assets-view [data-do="library-new-voice"]').hidden=!!category&&!isVoice;
    if(isVoice){
      $("#asset-grid").innerHTML=voiceCards(query)||`<p class="empty">${query?"未找到匹配的音色。":"还没有音色资产。点「添加音色」，录制或导入人物的声音样本。"}</p>`;
      return;
    }
    const visible = images.filter(a => !!a.archived === archived && (!category || category === a.category) &&
      (a.name + " " + a.prompt).toLowerCase().includes(query));
    $("#asset-grid").innerHTML = visible.map((a,i) => `<button class="asset-card" data-do="asset-detail" data-id="${a.id}">
      ${imageTag(a,i>=12)}<span class="asset-caption"><small>${label(a)}${a.voice?" · "+esc(voiceLabel(a.voice)):""}</small><strong>${esc(a.name)}</strong></span></button>`).join("") + (!category&&!archived?voiceCards(query):"") ||
      `<p class="empty">${query ? "未找到匹配的资产图。" : archived ? "这里还没有已归档的资产图。" : "还没有这类资产图，可以生成或导入一张。"}</p>`;
  }

  function voiceLabel(key){
    return profiles.find(p=>"profile:"+p.id===key)?.name||cfg().speechVoices?.[key]||"万相自动";
  }

  function fields(mode, a = {}) {
    const type = a.category || (Object.hasOwn(assetCategories,category)?category:"character");
    const owner = mode==="generate" ? ` data-project="${esc(project().id)}"` : "";
    const form = `<form id="asset-form" class="asset-form"${owner}>
      ${field("类别",`<select name="category">${categoryOptions(type)}</select>`)}
      ${field("资产名称",`<input name="name" required maxlength="120" value="${esc(a.name||"")}" placeholder="如：阿晴、雨后街角、铜怀表">`)}
      <div data-character-voice ${type!=="character"?"hidden":""}>${field("人物默认音色",`<select name="voice"${type==="character"?"":" disabled"}>${voiceOptions(profiles,cfg().speechVoices,esc,a.voice)}</select>`)}</div>
      ${mode==="upload"?field("图片文件",'<input name="file" required type="file" accept="image/jpeg,image/png,image/webp">'):""}
      ${field(mode==="generate"?"画面描述":"资产描述",`<textarea name="prompt" rows="4" maxlength="8000" ${mode==="generate"?"required":""} placeholder="描述人物的衣着、场景的光线或道具的外形与材质">${esc(a.prompt||"")}</textarea>`)}
      ${mode==="generate"?field("图片尺寸",`<select name="size">${Object.entries(sizes).map(([k,v])=>`<option value="${k}" ${k===defaultSizes[type]?"selected":""}>${v}</option>`).join("")}</select>`):""}
      ${mode==="generate"&&project().style?`<label class="check"><input type="checkbox" name="useStyle" checked>沿用项目风格 · ${esc(project().style)}</label>`:""}
      </form>${mode==="generate"?'<p class="hint">qwen-image-3.0-pro · 生成 1 张 PNG，使用当前百炼套餐额度。</p>':""}`;
    const titles = {generate:"生成资产图", upload:"导入资产图", edit:"编辑资产"};
    const submit = {generate:"生成资产图", upload:"导入", edit:"保存修改"};
    modal(titles[mode],form,button("close","取消","light")+button("asset-submit",submit[mode],"accent","",`data-mode="${mode}" data-id="${a.id||""}"`));
  }

  function detail(id) {
    const a = byId(id);
    if (!a) throw Error("这张资产图已被删除。");
    const key = `data-id="${a.id}"`;
    const download = `<a class="button light" href="${url(a.file)}?download=1" download>保存图片</a>`;
    const views=a.views?.length?`<section class="scene-gallery"><h3>已确认机位</h3><div class="scene-compare">${a.views.map(v=>`<figure><img src="${url(v.file)}" alt="${esc(v.name)}"><figcaption>${esc(v.name)}</figcaption></figure>`).join("")}</div></section>`:"";
    const grid=a.grid?`<section class="scene-gallery"><h3>本场景多机位九宫格</h3>${sheetPreview(url(a.grid.file),esc)}</section>`:"";
    modal(a.name,`<div class="asset-preview">${imageTag(a)}</div><p class="hint">${label(a)} · ${esc(a.source)}${a.archived?" · 已归档":""}${a.category==="character"?" · 默认音色："+esc(voiceLabel(a.voice)):""}</p>${a.prompt?`<p class="asset-description">${esc(a.prompt)}</p>`:""}${grid}${views}`,
      download + button("asset-edit","编辑","light","pencil",key) +
      button("asset-archive",a.archived?"恢复到资产库":"归档","light","",key) + button("asset-ask-delete","删除","light danger","",key));
  }

  function linked(s) {
    return (s.assetIds || []).map(id=>project().shotAssets?.[id]).filter(Boolean);
  }

  function shotPanel(s) {
    const attached = linked(s);
    const uploaded = s.reference ? `<div class="linked-asset"><img src="${url(s.reference)}" alt="镜头参考图"><span><small>图1 · 本地上传</small>镜头参考图</span>
      <button type="button" class="text-btn" data-do="clear-ref" aria-label="移除镜头参考图">移除</button></div>` : "";
    const rows = attached.map((a,i)=>`<div class="linked-asset">${imageTag(a)}<span><small>图${i+1+(s.reference?1:0)} · ${label(a)}</small>${esc(a.name)}</span>
      <button class="text-btn" data-do="asset-unlink" data-id="${a.id}" aria-label="移除${esc(a.name)}">移除</button></div>`).join("");
    return `<section class="shot-references" aria-label="本镜参考图"><div class="field-title"><span>本镜参考图</span>
      <div class="reference-actions"><button type="button" class="text-btn" data-do="ref">${s.reference?"更换图片":"上传图片"}</button>
      <button type="button" class="text-btn" data-do="asset-pick">选择资产图</button></div></div>${uploaded}${rows}</section>`;
  }

  function setBriefAssets(form,ids) {
    form.briefAssetIds=[...ids];
    const cards=ids.map((id,i)=>{
      const a=byId(id)||project()?.shotAssets?.[id];
      return `<div class="linked-asset">${a?imageTag(a):""}<span><small>图${i+1}${a?" · "+label(a):""}${a?.archived?" · 已归档":""}</small>${esc(a?.name||"素材已移除")}</span>
        <button type="button" class="text-btn" data-do="asset-brief-remove" data-id="${esc(id)}" aria-label="移除${esc(a?.name||"资产图")}">移除</button></div>`;
    }).join("");
    form.querySelector(".brief-assets").innerHTML=`<div class="field-title"><span>人物、场景与道具资产图 <small>${ids.length} 张</small></span>
      ${button("asset-brief-pick","选择资产图","subtle","image")}</div>${cards?`<div class="brief-asset-grid">${cards}</div>`:'<div class="secondary">从资产库选择或导入图片，选中的素材都会编入剧本与分镜。</div>'}`;
  }

  function appearances(draft) {
    const ids=draft.boardBrief?.briefAssetIds;
    if(!ids?.length||!draft.shots)return "";
    const shotsByAsset=new Map(ids.map(id=>[id,[]]));
    draft.shots.forEach((shot,index)=>{
      for(const id of shot.assetIds||[])shotsByAsset.get(id)?.push(index+1);
    });
    const used=ids.filter(id=>shotsByAsset.get(id).length).length;
    const rows=ids.map((id,i)=>{
      const shots=shotsByAsset.get(id);
      return `<li><span>图${i+1} · ${esc(draft.assetLabels?.[id]||"资产图")}</span><small>${shots.length?"第 "+shots.join("、")+" 镜":"尚未编入分镜"}</small></li>`;
    }).join("");
    return `<details class="brief-coverage"><summary>素材出场 · ${used} / ${ids.length}</summary><ul>${rows}</ul></details>`;
  }

  function matchingAssets() {
    const query = $("#picker-search").value.trim().toLowerCase();
    const type = $("#picker-category").value;
    return images.filter(a=>(!a.archived || picker.original.includes(a.id)) &&
      (!type||a.category===type) && (a.name+" "+label(a)).toLowerCase().includes(query));
  }

  function updatePickerCount() {
    $("#picker-count").textContent=picker.max===null?`已选 ${picker.ids.length} 张`:`已选 ${picker.ids.length} / ${picker.max} 张`;
  }

  function pickerGrid() {
    const visible=matchingAssets();
    $("#picker-grid").innerHTML = visible.map((a,i)=>`<label class="picker-card">
      <input type="checkbox" value="${a.id}" ${picker.ids.includes(a.id)?"checked":""}>${imageTag(a,i>=12)}
      <span><small>${label(a)}${a.archived?" · 已归档":""}</small> ${esc(a.name)}</span></label>`).join("")||'<p class="empty">没有匹配的资产图。</p>';
    updatePickerCount();
  }

  async function pick(el,form=null) {
    const p=project(), s=shot(), ids=form?form.briefAssetIds:s.assetIds;
    await refresh();
    if(!el.isConnected||el.closest("[hidden]")||(!form&&(project()?.id!==p.id||shot()?.id!==s.id)))return;
    const original=form?form.savedBrief.briefAssetIds:s.assetIds;
    const available=ids.filter(id=>{const a=byId(id);return a&&(!a.archived||original.includes(id));});
    const max=form||s.packReferences?null:Math.max(videoProfile(cfg()).maxImages,videoProfile(cfg(),s.segmentModel).maxImages,
      (s.assetIds||[]).length+Number(!!s.reference))-Number(!!s.reference);
    picker = {form,pid:p?.id,sid:s?.id,revision:p?.revision,ids:available,original,max};
    const missing=available.length!==ids.length?'<p class="hint">部分素材已被移除或归档，请核对本次选择。</p>':"";
    const imports=form?`<div class="picker-imports">${button("asset-picker-all","全选当前结果","subtle","check")}${Object.entries(assetCategories).map(([k,v])=>
      button("asset-picker-import","导入"+v+"图","subtle","plus",`data-category="${k}"`)).join("")}
      <input id="picker-file" type="file" multiple hidden accept="image/jpeg,image/png,image/webp"></div>`:"";
    modal(form?"选择剧本参考资产":"选择分镜资产图",`<div class="library-search"><input id="picker-search" type="search" aria-label="查找资产" placeholder="搜索人物、场景或道具">
      <select id="picker-category" aria-label="资产类别"><option value="">全部类别</option>${categoryOptions("")}</select>
      <span class="hint" id="picker-count" aria-live="polite"></span></div>${missing}<div id="picker-grid" class="picker-grid"></div>${imports}`,
      button("close","取消","light")+button("asset-apply",form?"加入简报":"应用到镜头","accent","check"));
    pickerGrid();
  }

  async function importForBrief(input) {
    const target=picker, files=Array.from(input.files), type=input.dataset.category;
    input.value="";
    if(!files.length||target.importing)return;
    const current=()=>picker===target&&input.isConnected&&$("#dialog").open;
    const controls=input.closest("dialog").querySelectorAll("#picker-grid input,#picker-search,#picker-category,[data-do=asset-picker-import],[data-do=asset-picker-all],[data-do=asset-apply]");
    target.importing=true;
    controls.forEach(e=>e.disabled=true);
    try {
      for(const file of files) {
        const data=new FormData();
        data.set("file",file);data.set("category",type);
        data.set("name",file.name.replace(/\.[^.]+$/,"").slice(0,120)||assetCategories[type]);
        const a=await api("/api/assets","POST",data);
        requestNumber++;
        if(!byId(a.id))images.unshift(a);
        if(!current())return;
        target.ids.push(a.id);
      }
      if(current())toast("图片已导入资产库");
    } finally {
      target.importing=false;
      if(current()){
        controls.forEach(e=>e.disabled=false);
        $("#picker-search").value="";$("#picker-category").value="";pickerGrid();
      }
    }
  }

  async function assign(pid,sid,revision,ids) {
    const updated=await api(`/api/projects/${pid}/shots/${sid}`,"PATCH",{revision,assetIds:ids});
    if(project()?.id===pid)updateProject(updated);
  }

  async function handle(action, el) {
    const voiceCard=el.closest(".voice-card");
    const id=el.dataset.id||voiceCard?.dataset.voiceId;
    switch(action) {
      case "asset-filter": category=el.dataset.category;render();break;
      case "asset-refresh-voice": await api("/api/voice-profiles/"+id+"/refresh","POST",{});await refresh();break;
      case "asset-rename-voice": {
        const name=voiceCard.querySelector("strong").textContent;
        modal("修改音色名称",`<form id="voice-name-form">${field("音色名称",`<input name="name" value="${esc(name)}" required maxlength="60">`)}</form>`,
          button("close","取消","light")+`<button type="submit" class="button accent" form="voice-name-form" data-do="asset-save-voice-name" data-id="${esc(id)}">保存名称</button>`);
        const input=$("#voice-name-form").elements.name;
        input.focus();input.select();
        break;
      }
      case "asset-save-voice-name": {
        const form=el.form;
        if(!form.reportValidity())break;
        const name=form.elements.name.value.trim();
        if(!name)throw Error("请填写音色名称。");
        await api("/api/voice-profiles/"+id,"PATCH",{name});
        if(el.closest("dialog[open]"))close();
        await refresh();toast(`音色已改名为「${name}」`);break;
      }
      case "asset-ask-delete-voice": {
        const name=voiceCard.querySelector("strong").textContent;
        const people=voiceCharacters(id);
        const defaults=people.length?`<p class="hint">人物「${esc(people.join("、"))}」的默认音色将改为「万相自动」。</p>`:"";
        modal("删除音色",`<p class="modal-copy">从本机资产库删除音色「${esc(name)}」？</p>`+defaults,
          button("close","取消","light")+button("asset-delete-voice","删除音色","light danger","",`data-id="${esc(id)}"`));
        break;
      }
      case "asset-delete-voice": {
        const player=$(`.voice-card[data-voice-id="${id}"] audio`);
        try{await api("/api/voice-profiles/"+id,"DELETE");}
        catch(error){if(error.status!==404)throw error;}
        player?.pause();
        if(el.closest("dialog[open]"))close();
        await refresh();await reloadProject();toast("音色已从本机资产库删除");break;
      }
      case "asset-upload": fields("upload");break;
      case "asset-generate": if(!project())throw Error("请先新建项目，以便保存生图任务。");fields("generate");break;
      case "asset-edit": fields("edit",byId(id));break;
      case "asset-detail": await refresh();detail(id);break;
      case "asset-submit": {
        const form=$("#asset-form");
        if(!form.reportValidity())break;
        const data=new FormData(form), mode=el.dataset.mode;
        if(mode==="generate"){
          const values=Object.fromEntries(data);
          values.useStyle=data.has("useStyle");
          await generate(values,form);
          break;
        }
        if(mode==="upload")await api("/api/assets","POST",data);
        else await api("/api/assets/"+id,"PATCH",Object.fromEntries(data));
        close();await refresh();await reloadProject();toast(mode==="upload"?"图片已加入资产库":"资产已更新");break;
      }
      case "asset-archive": {
        const a=byId(id);
        await api("/api/assets/"+id,"PATCH",{archived:!a.archived});
        close();await refresh();await reloadProject();toast(a.archived?"已恢复到资产库":"已归档，已引用的镜头仍可使用");break;
      }
      case "asset-ask-delete": modal("删除资产图",`<p class="modal-copy">将永久删除本机资产图「${esc(byId(id).name)}」。</p>`,
        button("close","取消","light")+button("asset-delete","删除","light danger","",`data-id="${id}"`));break;
      case "asset-delete": await api("/api/assets/"+id,"DELETE",{});close();await refresh();await reloadProject();toast("资产图已删除");break;
      case "asset-pick": await pick(el);break;
      case "asset-brief-pick": await pick(el,el.closest("form"));break;
      case "asset-brief-remove": {const form=el.closest("form");setBriefAssets(form,form.briefAssetIds.filter(i=>i!==id));break;}
      case "asset-picker-all": {
        picker.ids=[...new Set([...picker.ids,...matchingAssets().map(a=>a.id)])];
        pickerGrid();break;
      }
      case "asset-picker-import": {const input=$("#picker-file");input.dataset.category=el.dataset.category;input.click();break;}
      case "asset-apply": {
        if(picker.importing||!el.closest("dialog[open]"))break;
        if(picker.form){
          if(picker.form.isConnected&&!picker.form.closest("[hidden]"))setBriefAssets(picker.form,picker.ids);
          close();
        }else if(project()?.id===picker.pid){
          await assign(picker.pid,picker.sid,picker.revision,picker.ids);
          if(el.closest("dialog[open]")){close();toast("分镜资产图已保存");}
        }
        break;
      }
      case "asset-unlink": {const p=project(),s=shot();await assign(p.id,s.id,p.revision,s.assetIds.filter(i=>i!==id));break;}
    }
  }

  async function reloadProject() {
    const pid=project()?.id;
    if(!pid)return;
    const updated=await api("/api/projects/"+pid);
    if(project()?.id===pid) updateProject(updated);
  }
  $("#library-search").addEventListener("input",render);
  $("#library-scope").addEventListener("change",render);
  document.addEventListener("input", e=>{if(e.target.id==="picker-search")pickerGrid()});
  document.addEventListener("change", e=>{
    const el=e.target;
    if(el.id==="picker-category")pickerGrid();
    if(el.id==="picker-file")importForBrief(el).catch(fail);
    if(el.matches("#picker-grid input")){
      if(el.checked && picker.max!==null && picker.ids.length>=picker.max){el.checked=false;fail(Error(`当前镜头最多可选 ${picker.max} 张资产图。`));return}
      picker.ids=picker.ids.filter(id=>id!==el.value);
      if(el.checked)picker.ids.push(el.value);
      updatePickerCount();
    }
    if(el.matches("#asset-form [name=category]")){
      $("#asset-form [data-character-voice]").hidden=el.value!=="character";
      el.form.elements.voice.disabled=el.value!=="character";
      if(el.form.elements.size)el.form.elements.size.value=defaultSizes[el.value];
    }
    if(el.matches("#asset-form [type=file]") && el.files[0] && !$("#asset-form [name=name]").value.trim())
      $("#asset-form [name=name]").value=el.files[0].name.replace(/\.[^.]+$/,"").slice(0,120);
  });
  return {byId,refresh,render,showAddedVoice,shotPanel,setBriefAssets,appearances,handle};
}
