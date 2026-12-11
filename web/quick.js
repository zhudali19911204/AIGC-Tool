import {mountCasting} from "./casting.js";
import {assetCategories} from "./assets.js";
import {videoCatalog, videoOptions, videoProfile} from "./video-models.js";

const $ = selector => document.querySelector(selector);
const draftKey = "studio-quick-film-v1";

export function createQuickFilm({api, esc, url, button, modal, close, fail, cfg, openJob}) {
  const form = $("#quick-form");
  let draft = {assetIds:[]}, images = [], picking = null, busy = false;
  let profiles=[], readCast=()=>[], refreshing=null;
  try { Object.assign(draft, JSON.parse(localStorage.getItem(draftKey) || "{}")); } catch {}
  for (const key of ["name", "brief", "style", "target", "ratio", "quality"]) {
    if (draft[key] != null) form.elements[key].value = draft[key];
  }
  form.elements.captions.checked = draft.captions !== false;
  const picture = (a, lazy=false) => `<img src="${url(a.file)}" alt="${esc(a.name)}"${lazy?' loading="lazy"':""}>`;
  const save = () => localStorage.setItem(draftKey, JSON.stringify(draft));

  function changed() {
    delete draft.requestId;
    delete draft.submittedCast;
    delete draft.submittedModel;
    delete draft.job;
    save();
  }

  function checkProjects(projects) {
    if (draft.job && !projects.some(p=>p.id===draft.job.project)) {
      changed();controls();
    }
  }

  function forgetJob(id) {
    if (draft.job && draft.job.id===id) { changed(); controls(); }
  }

  function checkJobs(project, jobs, id) {
    if (draft.job?.project===project && !jobs.some(j=>j.id===id)) forgetJob(id);
  }

  function controls() {
    const time = Number(form.elements.target.value);
    const valid = Number.isInteger(time) && time >= 2 && time <= 600;
    const roles = draft.submittedCast || readCast();
    const shared = new Set(roles.filter(r=>!r.assetId).map(r=>r.voice));
    const separate = new Set(roles.map(r=>r.voice).filter(v=>!shared.has(v)));
    const slots = 5 - shared.size;
    const profile=videoProfile(cfg(),draft.submittedModel||form.elements.videoModel.value);
    const parts = Math.max(Math.ceil(time / profile.maxDuration), Math.ceil(draft.assetIds.length / profile.maxImages), Math.ceil(separate.size / Math.max(1,slots)));
    const voiceIssue = slots<0 || (!slots&&separate.size) ? "画外音占满了每段的音色参考位，请减少指定音色。" :
      (valid&&parts*2>time ? `这些素材至少需要 ${parts} 个片段，请将时长增加到 ${parts*2} 秒或减少素材。` : "");
    $("#quick-estimate").textContent = draft.job ? "打开本次制作可查看片段进度。" : voiceIssue ||
      (valid ? `${parts} 个片段 · ${parts} 次 ${profile.label} 视频生成 · AI 规划段内分镜后合成 MP4` : "请选择 2 至 600 秒的整数时长。");
    $("#quick-count").textContent = `已选 ${draft.assetIds.length} 张`;
    $("#quick-start-label").textContent = draft.job ? "打开本次制作" : "一键生成完整视频";
    $('[data-do="quick-again"]').hidden = !draft.job;
    $('[data-do="quick-start"]').disabled = busy || !!refreshing || !draft.assetIds.length || (!draft.job&&!!voiceIssue);
    form.querySelectorAll("input,textarea,select,#quick-cast button").forEach(el => {el.disabled = busy;});
    $("#quick-view").querySelectorAll('[data-do]:not([data-do="quick-start"]),input[type=file]').forEach(el => {el.disabled = busy;});
  }

  function materials() {
    const models=form.elements.videoModel;
    models.innerHTML=`<option value="">跟随套餐设置（${esc(videoProfile(cfg()).label)}）</option>`+videoOptions(cfg(),draft.videoModel,esc);
    models.value=draft.videoModel in videoCatalog(cfg())?draft.videoModel:"";
    $("#quick-groups").innerHTML = Object.entries(assetCategories).map(([type, label]) => {
      const selected = draft.assetIds.map(id=>images.find(a=>a.id===id)).filter(a=>a?.category===type);
      const cards = selected.map(a => `<figure class="quick-asset">${picture(a)}<figcaption>${esc(a.name)}</figcaption>
        <button type="button" class="quick-remove" data-do="quick-remove" data-id="${a.id}" aria-label="移除${esc(a.name)}">×</button></figure>`).join("");
      return `<section class="quick-group"><div class="field-title"><h3>${label}素材</h3>
        ${button("quick-pick","从资产库选择","subtle","folder",`data-type="${type}"`)}</div>
        <div class="quick-tiles">${cards}<button class="quick-upload" type="button" data-do="quick-upload" data-type="${type}"><b>＋</b>上传${label}图片</button></div>
        <input hidden type="file" id="quick-file-${type}" data-type="${type}" multiple accept="image/jpeg,image/png,image/webp"></section>`;
    }).join("");
    const characters=draft.assetIds.map(id=>images.find(a=>a.id===id)).filter(a=>a?.category==="character");
    readCast=mountCasting($("#quick-cast"),{characters,profiles,system:cfg().speechVoices,esc,saved:draft.cast||[],
      hasUploadKey:cfg().hasUploadKey,onChange:(_selected,overrides)=>{draft.cast=overrides;changed();controls();}});
    controls();
  }

  function refresh(){
    if(!refreshing){
      refreshing=loadMaterials().finally(()=>{refreshing=null;controls()});
      controls();
    }
    return refreshing;
  }

  async function loadMaterials() {
    const previous = draft.job;
    if (previous) {
      try { checkJobs(previous.project, await api("/api/projects/"+previous.project+"/jobs"), previous.id); }
      catch (error) { if (error.status===404) forgetJob(previous.id); else throw error; }
    }
    [images,profiles] = await Promise.all([api("/api/assets"),api("/api/voice-profiles")]);
    const visible = new Set(images.filter(a=>!a.archived).map(a=>a.id));
    const valid = draft.assetIds.filter(id=>visible.has(id));
    if (valid.length !== draft.assetIds.length && !draft.job) {
      draft.assetIds = valid; changed();
      $("#quick-upload-status").textContent = "已移除不可用素材，请核对本次选择。";
    }
    materials();
  }

  async function upload(type, files) {
    if (!files.length || busy) return;
    busy = true; controls();
    try {
      for (const [i,file] of files.entries()) {
        $("#quick-upload-status").textContent = `正在导入 ${i+1} / ${files.length} · ${file.name}`;
        const data = new FormData();
        data.set("file", file);
        data.set("category", type);
        data.set("name", file.name.replace(/\.[^.]+$/, "").slice(0,120) || assetCategories[type]);
        const asset = await api("/api/assets", "POST", data);
        images.unshift(asset); draft.assetIds.push(asset.id); changed();
      }
      $("#quick-upload-status").textContent = `已导入 ${files.length} 张${assetCategories[type]}图，也可在资产库复用。`;
    } catch (e) {
      $("#quick-upload-status").textContent = e.message;
      throw e;
    } finally {busy = false; materials();}
  }

  function pickerGrid() {
    const query = $("#quick-search").value.trim().toLowerCase();
    const visible = images.filter(a=>!a.archived && a.category===picking.type &&
      (a.name+" "+a.prompt).toLowerCase().includes(query));
    $("#quick-picker").innerHTML = visible.map((a,i)=>`<label class="picker-card"><input type="checkbox" value="${a.id}" ${picking.ids.has(a.id)?"checked":""}>
      ${picture(a,i>=12)}<span>${esc(a.name)}</span></label>`).join("") || '<p class="empty">没有匹配图片，可返回上传素材。</p>';
  }

  async function start() {
    if (busy) return;
    if(refreshing)await refreshing;
    if (draft.job) {await openJob(draft.job);return;}
    if (!form.reportValidity() || !draft.assetIds.length) return;
    const values = Object.fromEntries(new FormData(form));
    const cast=draft.requestId?(draft.submittedCast||[]):readCast();
    if(!draft.requestId)draft.submittedModel=values.videoModel||cfg().videoModel;
    if(draft.submittedModel)values.videoModel=draft.submittedModel;
    else delete values.videoModel; // A retry preserves the request identity of drafts created before model selection.
    draft.submittedCast=cast;
    draft.requestId ||= crypto.randomUUID().replaceAll("-","");
    save();
    busy = true; controls();
    try {
      const job = await api("/api/quick-films", "POST", {...values,requestId:draft.requestId,assetIds:draft.assetIds,
        target:Number(values.target),captions:form.elements.captions.checked,...(cast.length?{cast}:{})});
      draft.job = job; save();
      await openJob(job);
    } catch (e) {
      if (e.status===410) changed();
      throw e;
    } finally {busy = false;controls();}
  }

  async function handle(action, el) {
    const type = el.dataset.type;
    switch(action) {
      case "quick-upload": $("#quick-file-"+type).click(); break;
      case "quick-remove": draft.assetIds = draft.assetIds.filter(id=>id!==el.dataset.id);changed();materials();break;
      case "quick-pick":
        await refresh();
        picking = {type,ids:new Set(draft.assetIds)};
        modal("选择"+assetCategories[type]+"素材",'<div class="library-search"><input type="search" id="quick-search" placeholder="搜索素材名称或描述" aria-label="搜索素材"></div><div class="picker-grid" id="quick-picker"></div>',
          button("close","取消","light")+button("quick-apply","使用所选素材","accent","check"));
        pickerGrid(); break;
      case "quick-apply":
        draft.assetIds = [...picking.ids]; changed(); close(); materials(); break;
      case "quick-start": await start(); break;
      case "quick-again":
        modal("用相同素材制作新版本",'<p class="modal-copy">将开启新的生成任务并使用套餐额度。已有成片可在项目列表中查看。</p>',
          button("close","返回","light")+button("quick-new","生成新版本","accent","spark"));break;
      case "quick-new": changed();close();await refresh();await start();break;
    }
  }

  form.addEventListener("input", e => {
    const input=e.target;
    if(!input.name||input.closest("#quick-cast"))return;
    draft[input.name]=input.type==="checkbox" ? input.checked : input.value; changed(); controls();
  });
  $("#quick-groups").addEventListener("change", e => {
    if (e.target.type==="file") upload(e.target.dataset.type,[...e.target.files]).catch(fail);
  });
  document.addEventListener("input", e=>{if(e.target.id==="quick-search")pickerGrid();});
  document.addEventListener("change", e=>{
    if (!e.target.matches("#quick-picker input")) return;
    if (e.target.checked) picking.ids.add(e.target.value); else picking.ids.delete(e.target.value);
  });
  materials();
  return {refresh,handle,checkProjects,checkJobs,forgetJob,get jobId(){return draft.job?.id;}};
}
