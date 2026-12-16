import {icon,paintIcons} from "./icons.js";
import {createChat} from "./chat.js";
import {assetCategories,createLibrary} from "./assets.js";
import {createQuickFilm} from "./quick.js";
import {videoCatalog, videoOptions, videoProfile} from "./video-models.js";
import {mountVersionPicker} from "./assembly.js";
import {cutSettings,editCut} from "./autocut.js";
import {cutVoice,mountSoundtrack,readAudioMix,shotSpeechPanel} from "./soundtrack.js";
import {openVoiceSample} from "./recording.js";
import {mountCasting} from "./casting.js";
import {insertionForm,previewInsertion} from "./segment-insert.js";
import {createVideoLibrary} from "./video-library.js";
import {blockingPreview,createStaging,extraSceneRefs,gridVersions} from "./staging.js";

const $=(s)=>document.querySelector(s);
const esc=(s)=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const url=(key)=>"/media/"+key.split("/").map(encodeURIComponent).join("/");
const saveVideo=(file,cls="button light")=>`<a class="${cls}" href="${url(file)}?download=1" download>保存 MP4</a>`;
const pad=n=>String(n).padStart(2,"0");
const tc=n=>pad(Math.floor(n/60))+":"+pad(Math.floor(n)%60);
const session=$('meta[name="studio-session"]').content;
const S={p:null,projects:[],sid:null,page:"board",tab:"shot",jobs:[],cfg:{},time:0,playing:false,muted:false};
const projectPages=["board","brief","chat"];
const blankBrief={name:"",brief:"",style:"",ratio:"9:16",quality:"720P",target:30};
let dirty={},formatEdits={},saving=null,saveTimer,toastTimer,frame,lastTick,stageKey="",polling=null,jobSignature="";
let pendingRemoval=[], projectLoad=0, jobsVersion=0;
let insertionRequest=0;
let historyRows=null,historyScope="all",historyFlight=null,historyError="";
const total=()=>S.p?.shots.reduce((v,s)=>v+s.duration,0)||0;
const shot=()=>S.p?.shots.find(s=>s.id===S.sid);
const hasEdits=()=>Object.keys(dirty).length>0||Object.keys(formatEdits).length>0;
const segmentFor=sid=>S.p?.segments?.find(group=>group.shotIds.includes(sid));
const segmentShots=group=>S.p.shots.filter(s=>group.shotIds.includes(s.id));
const segmentVersion=(group,sid,takeId)=>S.p.segmentVersions?.[group.number]?.find(cuts=>cuts[sid]===takeId);
const shotSpecs=s=>{const group=segmentFor(s.id);return group?`片段 ${group.number} · ${group.shotIds.length} 个分镜 · ${group.duration} 秒 · ${S.p.quality}`:"";};
const chosen=s=>s?.takes.find(v=>v.id===s.selected);
const previewImage=s=>s?.reference||S.p?.shotAssets?.[s?.assetIds?.[0]]?.file;
const startOf=id=>{let t=0;for(const s of S.p.shots){if(s.id===id)break;t+=s.duration}return t};
const root=()=>"/api/projects/"+S.p.id;
const button=(a,t,cls="light",ico="",extra="")=>`<button type="button" class="button ${cls}" data-do="${a}" ${extra}>${ico?icon(ico):""}${esc(t)}</button>`;
const mini=(a,label,ico,extra="")=>`<button type="button" class="icon" data-do="${a}" aria-label="${esc(label)}" title="${esc(label)}" ${extra}>${icon(ico)}</button>`;
const action=(a,t,ico="")=>`<button type="button" class="text-btn" data-do="${a}">${ico?icon(ico):""}${esc(t)}</button>`;
const options=(values,value)=>values.map(v=>`<option ${v===value?"selected":""}>${esc(v)}</option>`).join("");
const field=(label,content)=>`<label class="field"><span>${label}</span>${content}</label>`;
const fieldText=(name,value,attrs="")=>`<input data-field="${name}" value="${esc(value)}" ${attrs}>`;
const area=(name,value,rows=3,placeholder="")=>`<textarea id="shot-${name}" data-field="${name}" rows="${rows}" maxlength="12000" placeholder="${esc(placeholder)}">${esc(value)}</textarea>`;
const kinds={board:"生成剧本与分镜",insert_segment:"追加片段分镜",prompt:"生成提示词",optimize:"AI 编写与优化",video:"生成镜头",segment:"生成片段",lipsync:"录音对口型",rough:"整片试拍",image:"生成资产图",quick:"快速出片",export:"本地导出",speech:"生成配音",music:"生成配乐",autocut:"AI 自动剪辑"};
Object.assign(kinds,{scene_check:"机位检查（历史）",scene_view:"补充场景机位图",scene_grid:"生成场景九宫格"});
const isOptimization=kind=>kind==="optimize"||kind==="optimize_segment";
kinds.optimize_segment="整段分镜优化";
const reviewLabels={optimize:"预览镜头草案",optimize_segment:"预览片段草案",insert_segment:"预览追加片段",scene_view:"预览机位图",scene_grid:"预览九宫格"};
const statuses={running:"进行中",paused:"待继续",ready:"待采用",done:"已完成",error:"需要处理",closed:"已关闭"};

async function api(path,method="GET",data){
  const opt={method,headers:{"X-Studio-Token":session}};
  if(data instanceof FormData)opt.body=data;
  else if(data!==undefined){opt.headers["Content-Type"]="application/json";opt.body=JSON.stringify(data);}
  const response=await fetch(path,opt);
  const v=await response.json().catch(()=>({error:"本机服务没有返回可读的结果。"}));
  if(!response.ok){const err=Error(v.error||"操作失败，请重试。");err.status=response.status;throw err;}
  return v;
}
function toast(message){const el=$("#toast");el.textContent=message;el.classList.add("show");clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.classList.remove("show"),3700)}
function status(message="已保存到本机"){ $("#save-status").innerHTML=icon("cloud")+esc(message); }
function modal(title,body,foot=""){
  const dlg=$("#dialog");
  dlg.querySelector("#recording-form")?.dispose?.();
  dlg.querySelector("#cut-editor")?.dispose?.();
  dlg.querySelector("#scene-grid-form")?.dispose?.();
  dlg.querySelectorAll("audio,video").forEach(player=>player.pause());
  $("#dialog-body").innerHTML=`<div class="modal-head"><h2>${esc(title)}</h2>${mini("close","关闭","close")}</div>${body}<div class="modal-error" role="alert"></div>${foot?'<hr class="divider"><div class="form-actions">'+foot+"</div>":""}`;
  if(!dlg.open)dlg.showModal();
}
function close(){if($("#dialog").open)$("#dialog").close()}
const videos=createVideoLibrary({api,esc,icon,button,modal,close,toast,afterDelete:async projects=>{
  historyFlight=null;historyRows=null;jobSignature="";
  const pid=S.p?.id;
  if(projects.includes(pid)){
    const updated=await api("/api/projects/"+pid);
    if(S.p?.id===pid&&updated.revision>S.p.revision&&!hasEdits())refreshBoard(updated);
  }
}});
function fail(err){const msg=err.message||String(err);if($("#dialog").open&&$(".modal-error"))$(".modal-error").textContent=msg;else toast(msg);}
const taskChat=createChat(api,esc,fail,id=>{
  forgetJob(id);
  if(S.page==="chat"){S.page="jobs";render();refreshTasks().catch(fail);}
},header,config=>{S.cfg=config;});
const quick=createQuickFilm({api,esc,url,button,modal,close,fail,cfg:()=>S.cfg,openJob:async job=>{
  await listProjects();
  if(!S.projects.some(p=>p.id===job.project))throw Error("这次制作的项目已删除，可以用原素材重新制作。");
  S.page="jobs";if(await openProject(job.project))await openChat(job.id,"quick");
}});
const library=createLibrary({api,esc,url,button,field,modal,close,toast,fail,project:()=>S.p,shot,cfg:()=>S.cfg,
  updateProject:p=>{S.p=p;stageKey="";render()},generate:async (image,form)=>{
    const pid=form.dataset.project;
    const current=()=>S.p?.id===pid&&form.closest("dialog[open]");
    if(!current())throw Error("项目已切换，请重新打开资产生成窗口。");
    S.cfg=await api("/api/settings");
    if(!current())return;
    if(!S.cfg.hasKey||!S.cfg.qwen)throw Error(!S.cfg.hasKey?"请先在套餐设置中保存 Key。":"请先运行 setup.cmd 安装 Qwen Code。");
    const job=await api("/api/projects/"+pid+"/jobs","POST",{kind:"image",image});
    if(!current())return;
    close();await openChat(job.id,"image",image.name.trim());await poll();
  }});
const staging=createStaging({esc,url,button,field,modal,close,api,toast,project:()=>S.p,shot,update:refreshBoard,
  openJob:async j=>{await openChat(j.id,j.kind);await poll()}});
function setProject(p,sid=null){
  if($("#dialog[open] #recording-form"))close();
  projectLoad++;
  if(S.p?.id!==p?.id)jobsVersion++;
  taskChat.leave();
  pause();clearTimeout(saveTimer);S.p=p;S.sid=p?.shots.find(s=>s.id===sid)?.id||p?.shots[0]?.id||null;
  S.time=S.sid?startOf(S.sid):0;dirty={};formatEdits={};stageKey="";S.tab="shot";
  if(p)localStorage.setItem("studio-project",p.id);else localStorage.removeItem("studio-project");
  render();
}
async function openProject(id){
  const load=++projectLoad;
  await flush();
  if(load!==projectLoad)return false;
  return loadProject(id,load);
}
async function loadProject(id,load=++projectLoad){
  let project;
  try{project=await api("/api/projects/"+id);}
  catch(err){
    if(err.status!==404)throw err;
    if(load===projectLoad){await reconcileProjects(await api("/api/projects"));render();}
    return false;
  }
  if(load!==projectLoad)return false;
  if(saving||hasEdits()){
    await flush();
    if(load!==projectLoad)return false;
  }
  if(S.p?.id===id&&S.p.revision>project.revision)project=S.p;
  S.jobs=[];jobSignature="";setProject(project);
  const opened=projectLoad;await poll();return opened===projectLoad&&S.p?.id===id;
}
async function listProjects(){S.projects=await api("/api/projects");quick.checkProjects(S.projects);renderNav()}
async function reconcileProjects(projects){
  S.projects=projects;quick.checkProjects(projects);
  if(S.p&&projects.some(p=>p.id===S.p.id)){renderNav();return;}
  projectLoad++;
  S.jobs=[];jobSignature="";
  if(projectPages.includes(S.page))S.page="board";
  setProject(null);
  if(projects.length)await loadProject(projects[0].id);
}
function projectSummary(p){
  const updated=new Date(p.updated).toLocaleString("zh-CN",{hour12:false});
  const current=S.page!=="new-brief"&&p.id===S.p?.id?" · 当前打开":"";
  return `${p.count} 个镜头 · ${p.duration} 秒 · ${p.ratio} · ${updated}${current}`;
}
function removalRow(p, selectable){
  const tag=selectable?"label":"div";
  const check=selectable?`<input type="checkbox" value="${esc(p.id)}">`:"";
  return `<${tag} class="removal-row">${check}<span><strong>${esc(p.name)}</strong><small>${esc(projectSummary(p))}</small></span></${tag}>`;
}
async function manageProjects(){
  await listProjects();
  if(!S.projects.length){await reconcileProjects([]);return;}
  modal("管理项目",`<div id="project-picker" class="removal-list">${S.projects.map(p=>removalRow(p,true)).join("")}</div>`,
    button("close","取消","light")+button("ask-remove-selection","删除所选项目","light danger","trash","disabled"));
}
async function confirmRemoval(ids){
  await listProjects();
  pendingRemoval=S.projects.filter(p=>ids.includes(p.id));
  if(!pendingRemoval.length){close();await reconcileProjects(S.projects);toast("所选项目已删除");return;}
  const title=pendingRemoval.length===1?"删除这个项目？":`删除选中的 ${pendingRemoval.length} 个项目？`;
  modal(title,`<div class="removal-list">${pendingRemoval.map(p=>removalRow(p,false)).join("")}</div>
    <p class="hint">项目和分镜会移除。对话与导出记录将保存在「任务与导出 → 全部项目」。</p>
    <label class="check"><input id="remove-project-history" type="checkbox">同时删除所选项目的任务历史</label>`,
    button("close","取消","light")+button("remove-projects","确认删除","light danger","trash"));
}
async function removeProjects(){
  const projects=pendingRemoval.map(({id,revision})=>({id,revision}));
  if(!projects.length)return;
  let remaining;
  try{remaining=await api("/api/projects","DELETE",{projects,deleteHistory:$("#remove-project-history").checked});}
  catch(err){
    if(err.status===409)await confirmRemoval(projects.map(p=>p.id));
    throw err;
  }
  pendingRemoval=[];close();historyFlight=null;await reconcileProjects(remaining);
  if(S.page==="jobs")await refreshHistory();
  toast(`已删除 ${projects.length} 个项目`);
}
function renderNav(){
  const navPage={chat:"jobs","new-brief":"brief"}[S.page]||S.page;
  $("#projects").innerHTML=S.projects.map(p=>`<div class="project-row"><button type="button" data-do="project" data-id="${p.id}" class="project-open ${S.page!=="new-brief"&&S.p?.id===p.id?"selected":""}" title="${esc(p.name)} · ${p.count} 个镜头 · ${p.duration} 秒">${icon("folder")}<span>${esc(p.name)}</span></button>
    <button type="button" class="project-remove" data-do="ask-remove-project" data-id="${p.id}" title="删除项目" aria-label="删除项目 ${esc(p.name)}，${p.count} 个镜头，${p.duration} 秒">${icon("trash")}</button></div>`).join("");
  $("#manage-projects").disabled=!S.projects.length;
  document.querySelectorAll("#nav button").forEach(b=>b.classList.toggle("active",b.dataset.page===navPage));
  $("#key-dot").classList.toggle("on",!!S.cfg.hasKey);
  const count=S.jobs.filter(j=>["running","ready","paused"].includes(j.status)).length;
  $("#job-count").textContent=count||"";
}
function header(){
  const imageChat=S.page==="chat"&&taskChat.target?.kind==="image";
  let workspaceTitle={settings:"套餐设置",assets:"资产库",videos:"视频库",quick:"快速出片","new-brief":"新建创作简报"}[S.page];
  if(S.page==="jobs"&&(historyScope==="all"||!S.p))workspaceTitle="任务与导出";
  if(S.page==="chat"&&!taskChat.target)workspaceTitle="创作对话";
  if(imageChat)workspaceTitle=taskChat.target.assetName||kinds.image;
  const projectName=$("#project-name");
  projectName.textContent=workspaceTitle||S.p?.name||"本地项目";
  projectName.title=projectName.textContent;
  $("#crumb-title").textContent=imageChat?kinds.image:{board:"分镜工作台",brief:"剧本与简报","new-brief":"剧本与简报",jobs:"任务与导出",chat:"创作对话",assets:"资产库",videos:"视频库",settings:"套餐设置",quick:"快速出片"}[S.page];
  $(".head-actions").hidden=!!workspaceTitle;
  $('.head-actions [data-do="export"]').hidden=!S.p;
  $("#project-meta").hidden=!!workspaceTitle||!S.p;
  if(!S.p||workspaceTitle)return;
  const wide=S.p.ratio==="9:16"||S.p.ratio==="3:4"?"竖屏":S.p.ratio==="1:1"?"方形":"横屏";
  $("#project-meta").innerHTML=[[icon("ratio"),S.p.ratio+" "+wide],[icon("monitor"),S.p.quality],[icon("film"),(S.p.segments?.length||0)+" 个片段 · "+S.p.shots.length+" 个分镜"],[icon("clock"),total()+" 秒"]].map(([i,v])=>"<span>"+i+esc(v)+"</span>").join("");
  const form=$("#board-format");
  if(!form.elements.length)form.innerHTML=formatFields(S.p);
  form.elements.ratio.value=S.p.ratio;form.elements.quality.value=S.p.quality;
  const [width,height]=S.p.ratio.split(":").map(Number);
  $("#preview-frame").style.setProperty("--frame-aspect",width/height);
  const spec=$("#shot-specs"),s=shot();
  if(spec&&s)spec.textContent=shotSpecs(s);
}
function render(){
  renderNav();header();
  const page=S.page==="new-brief"?"brief":S.page;
  const view=!S.p&&projectPages.includes(S.page)?"empty":page;
  for(const page of ["board","brief","jobs","chat","assets","videos","settings","quick","empty"])$("#"+page+"-view").hidden=view!==page;
  if(view==="empty"){status("本地工作台");return;}
  if(S.page==="board"){timeline();inspector();stage();updatePreviewProgress();}
  if(S.page==="brief")briefPage();
  if(S.page==="jobs")jobsPage();
  if(S.page==="chat")chatResult();
  if(S.page==="assets")library.render();
  if(S.page==="videos")videos.render();
  if(S.page==="settings")settingsPage();
  status(S.page==="new-brief"?"简报尚未保存":undefined);
}
function timeline(){
  $("#shot-count").textContent=String(S.p.segments?.length||0);
  $('[data-do="assemble"]').disabled=!S.p.shots.length;
  $('[data-do="score"]').disabled=!S.p.shots.length;
  const cards=new Map(S.p.shots.map((s,i)=>{
    const clip=chosen(s);
    const ref=previewImage(s);
    const thumb=ref?`<img src="${url(ref)}" alt="" draggable="false">`:clip?`<video src="${url(clip.file)}#t=0.1" muted preload="metadata"></video>`:icon("image");
    const number=pad(i+1),label=`${number} · ${esc(s.title)}`;
    return [s.id,`<div class="shot-tile">
      <button type="button" class="shot-card ${s.id===S.sid?"selected":""}" data-do="select" data-id="${esc(s.id)}" draggable="true" aria-label="选择镜头 ${label}"><div class="thumb">${thumb}<span class="badge-time">${s.duration}s</span></div><div class="cap"><span class="shot-num">${number}</span><span class="shot-title">${esc(s.title)}</span></div></button>
      <button type="button" class="shot-remove" data-do="delete" data-id="${esc(s.id)}" aria-label="删除镜头 ${label}" title="删除镜头 ${label}">${icon("trash")}</button>
    </div>`];
  }));
  $("#strip").innerHTML=(S.p.segments||[]).map(g=>`<section class="segment-group" aria-label="片段 ${g.number}">
    <button class="segment-heading" data-do="select" data-id="${esc(g.shotIds[0])}"><strong>片段 ${g.number}</strong><small>${g.duration} 秒 · ${g.shotIds.length} 个分镜</small></button>
    <div class="segment-cards">${g.shotIds.map(id=>cards.get(id)).join("")}</div>
    <div class="segment-insert-actions">${[["before","前"],["after","后"]].map(([side,label])=>
      button("insert-segment",label+"插片段","text-btn","plus",`data-anchor="${esc(g.shotIds[0])}" data-side="${side}" aria-label="在片段 ${g.number} ${label}插入新片段"`)).join("")}</div></section>`).join("")||
    button("insert-segment","AI 创建首个片段","light","plus",'data-side="after"');
}
async function openInsertion(anchor,side,saved=null){
  const pid=S.p.id, request=++insertionRequest, load=projectLoad;
  await flush();
  const [p,assets]=await Promise.all([api("/api/projects/"+pid),api("/api/assets")]);
  if(request!==insertionRequest||load!==projectLoad||S.page!=="board"||S.p?.id!==pid)return;
  if(p.revision>S.p.revision)refreshBoard(p);
  insertionForm(p,anchor,side,assets,saved,{modal,button,field,esc,url,cfg:S.cfg});
}
async function planInsertion(form){
  if(!form?.reportValidity()||S.p?.id!==form.dataset.project||!form.closest("dialog[open]"))return;
  const pid=form.dataset.project, insertion=form.readInsertion();
  let job;
  try{
    job=await api("/api/projects/"+pid+"/jobs","POST",{kind:"insert_segment",revision:Number(form.dataset.revision),videoModel:insertion.videoModel,insertion});
  }catch(err){
    if(err.status===409&&form.isConnected&&S.p?.id===pid)await openInsertion(insertion.anchor,insertion.side,insertion);
    throw err;
  }
  if(S.p?.id===pid&&form.closest("dialog[open]")){close();await openChat(job.id,"insert_segment");await poll();}
}
function chooseShotsToRemove(ids){
  const rows=S.p.shots.map((s,i)=>`<label class="removal-row">
    <input type="checkbox" name="shot" value="${esc(s.id)}" ${ids.includes(s.id)?"checked":""}>
    <span><strong>${pad(i+1)} · ${esc(s.title)}</strong><small>${s.duration} 秒 · ${s.takes.length} 个视频版本</small></span></label>`);
  modal("删除镜头",`<p class="modal-copy">勾选要从分镜序列移除的镜头。确认后会一并移除这些镜头的视频版本。</p>
    <form id="shot-removal" class="removal-list" data-project="${esc(S.p.id)}" data-revision="${S.p.revision}">${rows.join("")}</form>`,
    button("close","取消","light")+button("do-delete","删除所选镜头","light danger"));
  const form=$("#shot-removal");
  function updateCount(){
    const count=form.querySelectorAll("input:checked").length,submit=$('#dialog [data-do="do-delete"]');
    submit.disabled=!count;
    submit.textContent=count?`删除所选镜头（${count}）`:"删除所选镜头";
  }
  form.addEventListener("change",updateCount);
  updateCount();
  form.querySelector("input:checked")?.focus();
}
async function removeShots(){
  const form=$("#dialog[open] #shot-removal");
  if(!form||form.dataset.project!==S.p?.id)return;
  const ids=new FormData(form).getAll("shot");
  if(!ids.length)return;
  const pid=form.dataset.project,revision=Number(form.dataset.revision),path="/api/projects/"+pid;
  let project;
  try{
    const target=ids.length===1?"/shots/"+encodeURIComponent(ids[0]):"/shots";
    project=await api(path+target,"DELETE",{ids,revision});
  }catch(err){
    if(err.status!==409&&err.status!==404)throw err;
    let current;
    try{current=await api(path);}
    catch(refreshError){
      if(refreshError.status!==404)throw refreshError;
      if(form===$("#dialog[open] #shot-removal"))close();
      await reconcileProjects(await api("/api/projects"));toast("项目已删除");return;
    }
    if(S.p?.id!==pid||form!==$("#dialog[open] #shot-removal"))return;
    if(current.revision===revision)throw err;
    if(current.revision>S.p.revision)refreshBoard(current);
    const remaining=ids.filter(id=>S.p.shots.some(s=>s.id===id));
    if(!remaining.length){close();toast("所选镜头已移除");}
    else{chooseShotsToRemove(remaining);fail(Error("分镜序列已更新，请核对勾选的镜头后再删除。"));}
    await listProjects();
    return;
  }
  if(S.p?.id===pid&&project.revision>S.p.revision)refreshBoard(project);
  if(form===$("#dialog[open] #shot-removal")){
    close();
    const focusTarget=$("#strip .shot-card.selected")||$('#board-view [data-do="add"]');
    focusTarget?.focus({preventScroll:true});
  }
  toast(`已删除 ${ids.length} 个镜头`);
  await listProjects();
}
function stage(){
  const ix=S.p.shots.findIndex(s=>s.id===S.sid)+1;
  const s=shot(),v=chosen(s),ref=previewImage(s),key=[s?.id,ix,ref,v?.id].join("|");
  if(stageKey===key)return;stageKey=key;
  $("#screen-video")?.pause();
  let media="";
  if(v)media=`<video id="screen-video" src="${url(v.file)}" playsinline preload="metadata"></video>`;
  else if(ref)media=`<img src="${url(ref)}" alt="${esc(s.title)}的参考画面">`;
  $("#preview-frame").innerHTML=(media?`<div class="frame-media">${media}</div>`:`<div class="empty-stage">${icon("image")}<div>${s?"添加参考图或生成视频":"还没有分镜"}</div></div>`)+(s?`<div class="stage-tag"><span class="stage-no">SHOT ${pad(ix)}</span><span>·</span>${v?"视频版本":"分镜预演"}</div>`:"");
  const video=$("#screen-video");
  if(video){
    video.muted=S.muted;
    video.addEventListener("loadedmetadata",()=>{
      if(!video.isConnected||s.id!==S.sid)return;
      video.currentTime=Math.max(0,Math.min(S.time-startOf(s.id),video.duration||0));
      if(S.playing)video.play().catch(()=>{});
    },{once:true});
  }
}
function updatePreviewProgress(){
  const end=total();$("#time").textContent=tc(S.time)+" / "+tc(end);
  const slider=$("#scrub");slider.max=String(end||1);slider.value=String(S.time);
}
function setPreviewButton(action,glyph,label){
  const button=$(`.transport [data-do="${action}"]`);
  for(const graphic of button.querySelectorAll("[data-icon]"))graphic.hidden=graphic.dataset.icon!==glyph;
  button.title=label;
  button.setAttribute("aria-label",label);
}
function pause(){
  S.playing=false;
  cancelAnimationFrame(frame);
  $("#screen-video")?.pause();
  setPreviewButton("play","play","播放预览");
}
function seek(t,scroll=false){
  S.time=Math.max(0,Math.min(total(),t));
  let end=0;const s=S.p.shots.find(s=>{end+=s.duration;return S.time<end})||S.p.shots.at(-1);
  if(s&&s.id!==S.sid){S.sid=s.id;timeline();inspector();stage();if(scroll)$(".shot-card.selected")?.scrollIntoView({block:"nearest",inline:"nearest"});}
  updatePreviewProgress();
}
async function playback(){
  if(S.playing){pause();return;}
  const load=projectLoad;
  await flush();
  if(S.playing||load!==projectLoad||S.page!=="board"||!total())return;
  if(S.time>=total())seek(0);
  S.playing=true;
  lastTick=performance.now();
  setPreviewButton("play","pause","暂停预览");
  const video=$("#screen-video");
  if(video){
    video.currentTime=Math.min(video.duration||0,S.time-startOf(S.sid));
    video.play().catch(()=>{});
  }
  function tick(now){
    if(!S.playing)return;
    const time=S.time+(now-lastTick)/1000;
    lastTick=now;
    seek(time,true);
    if(time>=total())pause();
    else frame=requestAnimationFrame(tick);
  }
  frame=requestAnimationFrame(tick);
}
function promptRefs(s){
  const marked=S.p.stageState?.[s.id]?.marks?.some(m=>m.scene===s.reference);
  const refs=s.reference?[{file:s.reference,name:marked?s.title+" · 站位原图":"镜头参考图"}]:[];
  for(const id of s.assetIds||[]){
    const a=S.p.shotAssets?.[id];
    if(a)refs.push({file:a.file,name:assetCategories[a.category]+" · "+a.name});
  }
  return refs.concat(extraSceneRefs(S.p,s));
}
function referenceGallery(refs,label){
  if(!refs.length)return "";
  return `<div class="prompt-refs" aria-label="${esc(label)}">${refs.map((r,i)=>
    `<figure title="${esc(r.name)}"><img src="${url(r.file)}" alt="${esc(r.name)}"><figcaption>图${i+1} · ${esc(r.name)}</figcaption></figure>`).join("")}</div>`;
}
function segmentRefs(shots){
  const files=new Map();
  for(const s of shots)for(const ref of promptRefs(s)){
    const names=files.get(ref.file)||new Set();
    names.add(ref.name==="镜头参考图"?s.title+" · 外观参考":ref.name);
    files.set(ref.file,names);
  }
  return Array.from(files,([file,names])=>({file,name:[...names].join("、")}));
}
function segmentContents(shots,showVersions=false){
  let time=0;
  return '<ol class="segment-plan">'+shots.map(s=>{
    const start=time;time+=s.duration;
    const version=showVersions?s.takes.findIndex(t=>t.id===s.selected)+1:0;
    return `<li><span>${start}–${time} 秒</span>${esc(s.title)}${version?" · V"+version:""}</li>`;
  }).join("")+'</ol>';
}
function videoReferenceGallery(refs){
  if(!refs.length)return "";
  return `<div class="field-title">随视频提交的分镜参考图 · ${refs.length} 张</div>`+referenceGallery(refs,"随视频提交的分镜参考图");
}
function earlierShots(s){
  return S.p.shots.slice(0,S.p.shots.findIndex(item=>item.id===s.id));
}
function versionAt(index){
  const s=S.p.shots[index],take=chosen(s);
  return take?{shot:s.id,take:take.id,title:s.title,number:index+1,version:s.takes.indexOf(take)+1}:null;
}
function continuityPanel(history){
  const next=versionAt(history.length+1);
  if(!history.length&&!next)return "";
  const rows=history.map((s,i)=>{
    const take=chosen(s)||s.takes.at(-1);
    const source=take?`V${s.takes.indexOf(take)+1} · 开头、中段和尾帧`:(s.prompt||s.visual||s.camera?"仅文字":"暂无资料");
    return `<li><span>${pad(i+1)} · ${esc(s.title)}</span><small>${source}</small></li>`;
  });
  if(next)rows.push(`<li><span>后镜 ${pad(next.number)} · ${esc(next.title)}</span><small>首帧 V${next.version}</small></li>`);
  const label=next?(history.length?"前后镜参考":"后镜首帧参考"):"前镜参考 · "+history.length+" 镜";
  return `<details class="continuity-panel"><summary>${label}</summary><ol>${rows.join("")}</ol></details>`;
}
function segmentButtons(s){
  const group=segmentFor(s.id),begin=S.p.shots.findIndex(item=>item.id===group.shotIds[0]);
  const id=`data-id="${esc(s.id)}"`;
  const match=begin>0?button("generate-matched",versionAt(begin+group.shotIds.length)?"接前后片段首尾帧":"接上一片段尾帧","light","film",
    id+(versionAt(begin-1)?"":' disabled title="请先为上一片段的末镜选用视频"')):"";
  return button("generate","生成片段 "+group.number,"accent","spark",id)+match;
}
function segmentVersionButton(takeId,cuts,shots){
  if(!cuts)return "";
  const count=Object.keys(cuts).length,full=count===shots.length;
  const inUse=shots.every(s=>!cuts[s.id]||cuts[s.id]===s.selected);
  let label=inUse?"整段使用中":"整段使用";
  if(!full)label=`${inUse?"已用":"应用到"} ${count}/${shots.length} 镜`;
  const title=full?`同一次生成的 ${count} 个分镜`:`当前片段共 ${shots.length} 个分镜，其中 ${count} 个有这次生成的版本`;
  return `<button type="button" class="text-btn segment-version" data-do="segment-version" data-id="${esc(takeId)}" data-revision="${S.p.revision}" title="${title}" ${inUse?"disabled":""}>${label}</button>`;
}
function inspector(){
  const s=shot(),idx=S.p.shots.findIndex(s=>s.id===S.sid);
  $("#inspector-no").textContent=s?"SHOT "+pad(idx+1):"";
  if(!s){$("#inspector").innerHTML=`<div class="empty">${icon("board")}请选择或添加镜头。</div>`;return}
  const tabs=[["shot","镜头与提示词"],["advanced","高级"],["takes","版本 "+s.takes.length]].map(([key,n])=>`<button type="button" class="${S.tab===key?"active":""}" aria-pressed="${S.tab===key}" data-do="tab" data-tab="${key}">${n}</button>`).join("");
  let fields="";
  if(S.tab==="shot"){
    fields='<div class="field-grid narrow">'+field("镜头名称",fieldText("title",s.title,'maxlength="120"'))+
      field("时长（秒）",fieldText("duration",s.duration,`type="number" min="1" max="${Math.max(s.duration,videoProfile(S.cfg).maxDuration,videoProfile(S.cfg,s.segmentModel).maxDuration)}" step="1"`))+"</div>"+
      field("景别与运镜",fieldText("camera",s.camera,'placeholder="如：特写 · 推近"'))+
      field("画面描述",area("visual",s.visual,3,"描述主体和动作"))+
      '<div class="field"><div class="field-title"><label for="shot-prompt">万相生成提示词</label>'+
      button("optimize-shot",kinds.optimize,"subtle","spark",`data-id="${esc(s.id)}"`)+"</div>"+
      area("prompt",s.prompt,4,"可直接填写，也可让 AI 根据画面和运镜编写")+"</div>"+
      field("角色台词 / 旁白（同时用作字幕）",area("line",s.line,2,"填写希望 AI 朗读的话"))+
      shotSpeechPanel(s,{esc,url,button})+library.shotPanel(s);
  }else if(S.tab==="advanced"){
    fields=staging.panel(S.p,s,segmentFor(s.id))+continuityPanel(earlierShots(s));
  }else{
    const group=segmentFor(s.id),shots=segmentShots(group);
    const versions=s.takes.map((v,i)=>{
      const selected=v.id===s.selected,cuts=segmentVersion(group,s.id,v.id);
      const select=selected?"":`<button type="button" class="text-btn" data-do="take" data-id="${esc(v.id)}">本镜使用</button>`;
      const voices=(v.voiceCast||[]).map(r=>esc(r.speaker)+" · "+esc(r.name)).join("，");
      const frames=Object.entries(v.frameMatch||{}).map(([side,src])=>(side==="previous"?"接自":"接至")+"「"+esc(src.title)+"」V"+esc(src.version)).join(" · ");
      const refs=(v.referenceLabels||[]).map(esc).join("、");
      const whole=v.segmentFile?button("watch-segment","播放整段","text-btn","play",`data-file="${esc(v.segmentFile)}"`):"";
      return `<div class="take-row ${selected?"selected":""}">${icon("film")}<div class="take-info">版本 ${i+1} · ${esc(v.source)}${voices?`<small class="secondary">${voices}</small>`:""}${frames?`<small class="secondary">${frames}</small>`:""}${refs?`<small class="secondary">参考图 · ${refs}</small>`:""}</div>
        ${selected?'<span class="tag">本镜使用中</span>':""}<div class="take-actions">${segmentVersionButton(v.id,cuts,shots)}${select}${whole}${saveVideo(v.file,"text-btn")}</div></div>`;
    }).join("");
    fields=button("upload-video","导入本地 MP4","light wide","plus")+'<div class="versions">'+(versions||'<div class="empty">此镜头还没有视频版本。</div>')+"</div>";
  }
  const shotId=`data-id="${esc(s.id)}"`;
  $("#inspector").innerHTML=`<div class="inspector-body"><div class="tabs">${tabs}</div>${fields}<div class="title-row"><strong>镜头操作</strong><div class="shot-tools">${mini("move-left","镜头向前","left",idx===0?"disabled":"")}${mini("move-right","镜头向后","right",idx===S.p.shots.length-1?"disabled":"")}${mini("delete","删除镜头","trash",shotId)}</div></div><div class="inspector-foot">
    ${button("generate-shot","生成当前分镜","light wide","film",shotId)}<div class="shot-generate-actions">${segmentButtons(s)}</div><span class="secondary" id="shot-specs">${shotSpecs(s)}</span></div></div>`;
}
async function flush(){
  clearTimeout(saveTimer);
  if(!saving&&hasEdits())saving=saveEdits().finally(()=>{saving=null});
  return saving;
}
async function saveEdits(){
  while(hasEdits()&&S.p){
    const pid=S.p.id,isFormat=Object.keys(formatEdits).length>0;
    const edits=isFormat?formatEdits:dirty;
    const path=isFormat?root():root()+"/shots/"+S.sid;
    if(isFormat)formatEdits={};else dirty={};
    try{
      let p;
      try{p=await api(path,"PATCH",{...edits,revision:S.p.revision})}
      catch(err){
        if(err.status!==409)throw err;
        const current=await api("/api/projects/"+pid);
        p=await api(path,"PATCH",{...edits,revision:current.revision});
      }
      if(S.p?.id!==pid)return;
      S.p=Object.assign(p,formatEdits);header();
      if(!isFormat){
        timeline();updatePreviewProgress();
        const actions=$(".inspector-foot .shot-generate-actions");
        if(actions&&shot()&&edits.duration!==undefined)actions.innerHTML=segmentButtons(shot());
      }
      status(hasEdits()?"正在保存":"已保存到本机");
    }catch(err){
      if(S.p?.id===pid){
        if(isFormat)formatEdits={...edits,...formatEdits};else dirty={...edits,...dirty};
        status("修改待保存");
      }
      throw err;
    }
  }
}
$("#board-format").addEventListener("change",event=>{
  const {name,value}=event.target;
  if(!S.p||!["ratio","quality"].includes(name))return;
  formatEdits[name]=value;S.p[name]=value;
  header();status("正在保存");flush().catch(fail);
});
document.addEventListener("input",event=>{
  const el=event.target;
  if(el.matches("#inspector [data-field]")){
    if(S.playing)pause();
    dirty[el.dataset.field]=el.dataset.field==="duration"?Number(el.value):el.value;
    if(el.dataset.field==="line"&&shot()?.dubbing){
      const dub=shot().dubbing, label=$("[data-dub-status]");
      if(label)label.textContent=(el.value.trim()===dub.text?"当前台词":"台词已更改，需重新生成")+" · "+Number(dub.duration).toFixed(1)+" 秒";
    }
    status("正在编辑");clearTimeout(saveTimer);saveTimer=setTimeout(()=>flush().catch(fail),700);
  }
});
$("#scrub").addEventListener("input",async e=>{
  const value=Number(e.target.value);try{await flush();pause();seek(value);const v=$("#screen-video");if(v&&Number.isFinite(v.duration))v.currentTime=Math.min(v.duration,value-startOf(S.sid));}catch(err){fail(err)}
});
function formatFields(p){
  return field("画幅",`<select name="ratio">${options(["16:9","9:16","1:1","4:3","3:4","21:9"],p.ratio)}</select>`)+
    field("分辨率",`<select name="quality">${options(["480P","720P","1080P"],p.quality)}</select>`);
}
function projectForm(p){
  return field("项目名称",`<input name="name" maxlength="100" required autocomplete="off" placeholder="输入项目名称" value="${esc(p.name)}">`)+
    field("创作简报或剧本",`<textarea name="brief" rows="4" maxlength="12000" placeholder="写下创意，或粘贴要拆分成片段的完整剧本">${esc(p.brief)}</textarea>`)+
    field("视觉风格",`<input name="style" maxlength="400" value="${esc(p.style)}" placeholder="如：写实、暖色、浅景深">`)+
    '<div class="field-grid">'+formatFields(p)+"</div>"+
    field("目标片长（秒）",`<input type="number" name="target" value="${p.target}" min="2" max="600" required>`);
}
function readForm(form){
  const name=form.elements.namedItem("name");
  name.value=name.value.trim();
  if(!form.reportValidity())throw Error("请检查项目名称和目标时长。");
  const d=Object.fromEntries(new FormData(form));
  if(form.briefAssetIds)d.briefAssetIds=[...form.briefAssetIds];
  return {...d,brief:d.brief.trim(),style:d.style.trim(),target:Number(d.target)};
}
const sameIds=(a,b)=>a.length===b.length&&a.every((id,i)=>id===b[i]);
function bindBrief(form,p){
  form.dataset.project=p.id||"";form.dataset.revision=p.revision??"";
  form.savedBrief=Object.fromEntries(["name","brief","style","target","ratio","quality"].map(k=>[k,p[k]]));
  form.savedBrief.briefAssetIds=[...(p.briefAssetIds||[])];
}
function briefPage(p=S.p){
  $("#brief-view").innerHTML=`<div class="brief-grid"><section class="panel"><div class="section-head"><h2>创作简报</h2></div><form id="brief-form">${projectForm(p)}<section class="brief-assets" aria-label="人物、场景与道具资产图"></section></form><div class="form-actions">${button("save-brief","保存简报","light","check",'form="brief-form"')}${button("gen-board","生成剧本与分镜","accent","spark",'form="brief-form"')}</div></section><section class="panel"><div class="section-head"><h2>剧本</h2></div><p class="copy">${esc(p.script||"生成并采用一份分镜草案后，剧本会显示在这里。")}</p><hr class="divider"><p class="hint">DeepSeek V4.1 Flash · 百炼 Token Plan</p></section></div>`;
  if(p.script)$("#brief-view .panel:last-child .section-head").insertAdjacentHTML("beforeend",
    button("plan-script","按此剧本规划片段","light","film",'form="brief-form"'));
  const form=$("#brief-form");bindBrief(form,p);library.setBriefAssets(form,form.savedBrief.briefAssetIds);
}
function currentBrief({form,pid}){
  return form===$("#brief-form")&&(pid?S.page==="brief"&&S.p?.id===pid:S.page==="new-brief");
}
async function reviewChangedBrief(draft,error){
  const latest=await api("/api/projects/"+draft.pid);
  if(!currentBrief(draft))return;
  if(latest.revision===draft.revision)throw error;
  const edits={...draft.edits};
  for(const [k,v] of new FormData(draft.form))if(v!==String(draft.values[k]))edits[k]=v;
  if(!sameIds(draft.form.briefAssetIds,draft.values.briefAssetIds))edits.briefAssetIds=[...draft.form.briefAssetIds];
  close();refreshBoard(latest);briefPage();
  const form=$("#brief-form");
  for(const [k,v] of Object.entries(edits)){
    if(k==="briefAssetIds")library.setBriefAssets(form,v);
    else form.elements.namedItem(k).value=v;
  }
  toast("项目资料已更新，已保留你填写的修改，请核对后重试。");
}
async function saveBrief(draft){
  if(!currentBrief(draft))return;
  if(!Object.keys(draft.edits).length){toast("简报已保存");return;}
  let saved;
  try{saved=await api("/api/projects/"+draft.pid,"PATCH",{...draft.edits,revision:draft.revision});}
  catch(err){if(err.status===409)return reviewChangedBrief(draft,err);throw err;}
  if(currentBrief(draft)){
    if(saved.revision>=S.p.revision){S.p=saved;header();bindBrief(draft.form,saved);}
    if($('#dialog[open] [data-do="rename-brief"]')?.briefDraft===draft)close();
    status();toast("简报已保存");
  }
  await listProjects();
}
function readBriefDraft(form){
  const values=readForm(form),base=form.savedBrief;
  const edits=Object.fromEntries(Object.entries(values).filter(([k,v])=>k==="briefAssetIds"?!sameIds(v,base[k]):v!==base[k]));
  return {form,pid:form.dataset.project,revision:Number(form.dataset.revision),base,values,edits};
}
async function saveNewBrief(draft){
  const form=draft.form;
  if(form.inert||!currentBrief(draft))return;
  form.inert=true;
  try{
    const project=await api("/api/projects","POST",draft.values);
    let saved;
    if(currentBrief(draft)){
      S.page="brief";S.jobs=[];jobSignature="";setProject(project);
      saved=readBriefDraft($("#brief-form"));
    }
    await listProjects().catch(fail);
    return saved;
  }finally{form.inert=false;}
}
async function briefAction(action,form){
  if(!form||form.inert||!currentBrief({form,pid:form.dataset.project}))return;
  const draft=readBriefDraft(form),{values,base}=draft;
  await flush();if(!currentBrief(draft))return;
  if(action==="gen-board"||action==="plan-script")return startCloud("board",null,{...draft,useProjectScript:action==="plan-script"});
  if(!draft.pid){if(await saveNewBrief(draft))toast("简报已保存为新项目");return;}
  if(values.name===base.name)return saveBrief(draft);
  modal("保存到哪个项目？",`<p class="modal-copy">当前项目是「${esc(base.name)}」，填写的新片名是「${esc(values.name)}」。新建独立项目会使用这份简报，从空分镜开始。</p>`,
    button("close","取消")+button("rename-brief","重命名当前项目","light")+button("copy-brief","新建独立项目","accent","plus"));
  for(const b of document.querySelectorAll('#dialog [data-do="rename-brief"],#dialog [data-do="copy-brief"]'))b.briefDraft=draft;
}
async function createProject(values,trigger){
  const intent=++projectLoad,draft=trigger.briefDraft;
  const payload=draft?{...values,sourceProject:draft.pid,sourceRevision:draft.revision}:values;
  let p;
  try{p=await api("/api/projects","POST",payload);}
  catch(err){if(draft&&err.status===409)return reviewChangedBrief(draft,err);throw err;}
  if(intent===projectLoad&&trigger.isConnected&&$("#dialog").open){
    close();S.page="board";S.jobs=[];jobSignature="";setProject(p);
  }
  await listProjects();
}
function jobResult(job){
  try{return JSON.parse(job.result)||{}}catch{return {}}
}
function cameraActions(job){
  if(job.kind!=="scene_check"||job.status!=="done")return "";
  return jobResult(job).intent?.kind?button("stage-continue","按现有素材生成","accent","film",`data-id="${esc(job.id)}"`):"";
}
async function showAdvanced(sid){
  if(!S.p?.shots.some(s=>s.id===sid))throw Error("这个分镜已移除。");
  close();S.sid=sid;S.time=startOf(sid);S.tab="advanced";await go("board");
}
const historyJob=id=>historyRows?.find(j=>j.id===id)||S.jobs.find(j=>j.id===id);
function filmActions(job){
  const id=job.id, project=job.resultProject===undefined?jobResult(job).project:job.resultProject;
  const label=job.message==="分镜预演已导出"?"播放预演":"播放成片";
  const video=job.videoDeleted?"":button("watch-film",label,"light","play",`data-id="${id}"`)+
    `<a class="button accent" href="/api/exports/${id}/film.mp4" download>保存 MP4</a>`;
  return video+`<a class="button light" href="/api/exports/${id}/subtitles.srt" download>字幕 SRT</a>`+
    (project?button("project","编辑分镜","light","board",`data-id="${esc(project)}"`):"");
}
function watchFilm(id){
  const versions=jobResult(historyJob(id)).versions;
  const record=Array.isArray(versions)?`<details class="assembly-record"><summary>本片使用的分镜版本</summary><ol>${
    versions.map(v=>`<li>${esc(v.title)} · 版本 ${esc(v.version)}${Number.isInteger(v.from)?" · "+(v.from/24).toFixed(2)+"–"+(v.to/24).toFixed(2)+" 秒":""}</li>`).join("")
  }</ol></details>`:"";
  modal("完整视频",`<video class="film-player" src="/api/exports/${id}/film.mp4?preview=1" controls autoplay playsinline></video>${record}`,
    `<a class="button accent" href="/api/exports/${id}/film.mp4" download>保存 MP4</a>`);
}
function resumeAction(job){
  if(job.kind==="lipsync")return "";
  const part=job.kind==="quick"&&jobResult(job).failedPart;
  return part?button("retry-part","重生成第 "+part+" 段","light","",`data-id="${job.id}" data-part="${part}"`):
    button("resume","继续原任务","light","",`data-id="${job.id}"`);
}
function jobTitle(j){
  if(j.kind==="optimize_segment"){
    const number=jobResult(j).segmentNumber||(S.p?.id===j.project&&segmentFor(j.shot)?.number);
    return number?"优化片段 "+number:kinds.optimize_segment;
  }
  if(j.kind==="segment"){
    const number=jobResult(j).segment||(S.p?.id===j.project&&segmentFor(j.shot)?.number);
    return number?"生成片段 "+number:kinds.segment;
  }
  if(j.kind==="export"&&Array.isArray(jobResult(j).versions))
    return jobResult(j).versions.some(v=>Number.isInteger(v.from))?"AI 剪辑成片":"分镜合成";
  return [kinds[j.kind]||j.kind,j.shotTitle||(S.p?.id===j.project?S.p.shots.find(s=>s.id===j.shot)?.title:"")].filter(Boolean).join(" · ");
}
const jobTime=j=>new Date(j.created).toLocaleString("zh-CN",{hour12:false});
function askDeleteJob(id){
  const j=historyJob(id);
  if(!j)return;
  const detail=j.archived?"这份存档会从任务历史移除。":j.status==="ready"?"删除后将无法采用这份草案。":
    j.status==="running"?(j.kind==="export"?"工作台将停止本次导出。":"工作台将停止跟进这条任务。已提交到生成平台的请求可能继续执行。"):"";
  modal("删除这条任务？",`<div class="removal-row"><span><strong>${esc(jobTitle(j))}</strong><small>${esc(j.projectName||S.p?.name)} · ${esc(jobTime(j))} · ${esc(j.message)}</small></span></div>
    <p class="modal-copy">${detail}项目分镜、素材和已导出的文件会保留。</p>`,
    button("close","取消","light")+button("delete-job","确认删除","light danger","trash",`data-id="${esc(id)}"`));
}
function forgetJob(id){
  jobsVersion++;
  historyFlight=null;if(historyRows)historyRows=historyRows.filter(j=>j.id!==id);
  quick.forgetJob(id);
  S.jobs=S.jobs.filter(j=>j.id!==id);jobSignature=null;
}
async function deleteJob(id){
  await api("/api/jobs/"+id,"DELETE");
  forgetJob(id);
  renderNav();if(S.page==="jobs")jobsPage();
  if($('#dialog [data-do="delete-job"]')?.dataset.id===id)close();
  toast("已删除这条任务");
}
function jobsPage(){
  const all=historyRows||[],scoped=S.p?all.filter(j=>j.project===S.p.id||j.resultProject===S.p.id):[];
  const isAll=historyScope==="all"||!S.p;
  const rows=(isAll?all:scoped).map(j=>{
    let buttons="";
    const status=j.archived?"历史存档":statuses[j.status];
    const readOnly=j.archived||["lipsync","scene_check"].includes(j.kind);
    if(!["export","music"].includes(j.kind))buttons+=button(readOnly?"archive-record":"conversation",readOnly?"查看记录":"打开对话","light","",`data-id="${j.id}"`);
    if(!j.archived){
      buttons+=cameraActions(j);
      if(j.kind==="autocut"&&j.status==="done")buttons+=button("cut-review","预览剪辑方案","accent","film",`data-id="${j.id}"`);
      if(j.status==="ready")buttons+=button("review",reviewLabels[j.kind]||"预览草案","accent","script",`data-id="${j.id}"`);
      if(["paused","error"].includes(j.status)&&j.kind!=="export"&&!readOnly)buttons+=resumeAction(j);
      if(j.kind!=="export"&&["paused","error","ready"].includes(j.status))buttons+=button("close-job","关闭","subtle","",`data-id="${j.id}"`);
    }
    if(j.kind==="board"&&j.resultProject)buttons+=button("project","查看生成的分镜","light","board",`data-id="${esc(j.resultProject)}"`);
    if(j.kind==="export"&&j.status==="done")buttons+=filmActions(j)+button("reveal","打开文件夹","light","folder",`data-id="${j.id}"`);
    if(j.kind==="image"&&j.status==="done"&&j.hasAsset)buttons+=button("asset-detail","查看资产图","light","image",`data-id="${j.id}"`);
    if(j.kind==="segment"&&j.file)buttons+=button("watch-segment","播放整段","light","play",`data-file="${esc(j.file)}"`);
    if(j.file)buttons+=saveVideo(j.file);
    if(jobResult(j).audioFile)buttons+=button("listen-audio","试听音频","light","play",`data-id="${esc(j.id)}"`);
    if(j.kind==="quick"&&j.status==="done")buttons+=filmActions(j);
    buttons+=button("ask-delete-job","删除","subtle danger","trash",`data-id="${esc(j.id)}" aria-label="删除任务 · ${esc(jobTitle(j))} · ${esc(jobTime(j))}"`);
    return `<div class="task-row" data-job="${esc(j.id)}"><div><div class="task-head"><b>${esc(jobTitle(j))}</b><span class="status-pill">${esc(status)}</span></div><p class="hint">${esc(j.projectName)} · ${esc(jobTime(j))} · ${esc(j.videoDeleted?"视频已删除":j.message)}</p></div><div class="form-actions">${buttons}</div></div>`;
  }).join("");
  const rough=isAll?"":S.p.roughs.map((v,i)=>`<p class="title-row"><span>整片试拍 · 版本 ${i+1}</span><button class="text-btn" data-do="view-rough" data-id="${v.id}">播放视频</button></p>`).join("");
  const choices=[["all","全部项目",all.length],["current","当前项目",scoped.length]].map(([key,title,count])=>
    `<button type="button" data-do="history-scope" data-scope="${key}" aria-pressed="${(key==="all")===isAll}" class="${(key==="all")===isAll?"active":""}" ${key==="current"&&!S.p?"disabled":""}>${title}${historyRows?" · "+count:""}</button>`).join("");
  const error=historyError?`<p role="status" class="hint">任务历史读取失败 · ${esc(historyError)} ${button("history-retry","重新读取","subtle")}</p>`:"";
  const empty=historyError?"":`<div class="empty">${icon("queue")}${!historyRows?"正在读取本机任务历史…":isAll?"还没有任务记录。":"当前项目还没有任务，可以查看「全部项目」。"}</div>`;
  $("#jobs-view").innerHTML=`<section class="panel"><div class="section-head"><div class="tabs history-tabs" aria-label="任务范围">${choices}</div>${isAll?"":button("nav","按片段生成","light","camera",'data-page="board"')}</div>${error}${rough}${rows||empty}</section>`;
}
function refreshHistory(){
  if(historyFlight)return historyFlight;
  const request=api("/api/history").then(rows=>{
    if(historyFlight!==request)return;
    const changed=!!historyError||JSON.stringify(historyRows)!==JSON.stringify(rows);
    historyRows=rows;historyError="";
    if(changed&&S.page==="jobs")jobsPage();
  }).catch(err=>{
    if(historyFlight!==request)return;
    historyError=err.status===404?"当前窗口使用旧版服务，可通过 Start.cmd 打开新版工作台。":err.message;
    if(S.page==="jobs")jobsPage();
  }).finally(()=>{if(historyFlight===request)historyFlight=null;});
  historyFlight=request;return request;
}
async function refreshTasks(){
  await Promise.all([poll(),S.page==="jobs"?refreshHistory():null]);
}
function poll(){
  if(!S.p)return Promise.resolve();
  const pid=S.p.id,version=jobsVersion;
  if(polling?.pid===pid&&polling.version===version)return polling.request;
  const request=pollProject(pid,version,quick.jobId).finally(()=>{if(polling?.request===request)polling=null;});
  polling={pid,version,request};return request;
}
async function pollProject(pid,version,quickId){
  const current=()=>S.p?.id===pid&&jobsVersion===version;
  try{
    const jobs=await api("/api/projects/"+pid+"/jobs");if(!current())return;
    quick.checkJobs(pid,jobs,quickId);
    const sig=jobs.map(j=>j.id+j.status+j.message+(j.result||"")+(j.videoDeleted?"removed":"")).join("|");
    if(S.page==="assets"||(sig!==jobSignature&&jobs.some(j=>j.kind==="image"&&j.status==="done")))await library.refresh();
    if(!current())return;
    if(sig!==jobSignature){
      if(S.page==="videos")await videos.refresh();
      if(!current())return;
      S.jobs=jobs;renderNav();
      updateMusicStatus();
      if(jobs.some(j=>j.status==="done"&&["video","segment","insert_segment","lipsync","rough","quick","music","speech","scene_check","scene_view","scene_grid"].includes(j.kind))){
        if(hasEdits()||saving)return;
        const p=await api("/api/projects/"+pid);
        if(!current()||hasEdits()||saving)return;
        if(p.revision>S.p.revision){
          refreshBoard(p);
          const form=$("#dialog[open] #export-options");
          if(form?.dataset.project===pid&&!form.dataset.uploading&&!$('[data-do="do-export"]')?.dataset.busy){
            const draft=exportChoices(form);
            if(p.shots.length)exportDialog(draft.direct,draft);else close();
          }
        }
      }
      jobSignature=sig;
      if(S.page==="chat")chatResult();
    }
  }catch(err){
    if(err.status!==404)throw err;
    if(current()){const projects=await api("/api/projects");if(current()){await reconcileProjects(projects);toast("项目列表已更新");}}
  }
}
async function go(page){
  await flush();pause();if(page!=="chat")taskChat.leave();
  if(page==="brief"&&!S.p)page="new-brief";
  if(page==="new-brief"&&S.page!==page)briefPage(blankBrief);
  S.page=page;render();
  if(page==="new-brief")$("#brief-form [name=name]").focus();
  if(page==="jobs")await refreshTasks();
  if(page==="assets")await library.refresh();
  if(page==="videos")await videos.refresh();
  if(page==="quick")await quick.refresh();
}
function chatResult(){
  const j=S.jobs.find(j=>j.id===taskChat.id), el=$("#chat-result");
  el.hidden=!j;
  if(!j)return;
  const target=S.p.shots.find(s=>s.id===j.shot);
  let actions="";
  if(j.kind==="image"&&j.status==="done"&&library.byId(j.id)){
    const image=library.byId(j.id);
    actions=`<button class="chat-asset" data-do="asset-detail" data-id="${j.id}"><img src="${url(image.file)}" alt=""><span>查看${esc(image.name)}</span></button>`;
  }
  if(j.status==="ready")actions=button("review",reviewLabels[j.kind]||"预览草案","accent","script",`data-id="${j.id}"`);
  if(j.status==="done"&&["video","lipsync","rough"].includes(j.kind)){
    const take=(j.kind==="rough"?S.p.roughs:target?.takes)?.find(v=>v.id===j.id);
    if(take)actions=saveVideo(take.file);
  }
  if(["paused","error"].includes(j.status))actions=resumeAction(j);
  if(j.kind==="quick"&&j.status==="done")actions=filmActions(j);
  if(j.kind==="segment"&&j.status==="done"&&!j.videoDeleted&&jobResult(j).file){
    const file=jobResult(j).file;
    actions=button("watch-segment","播放整段","light","play",`data-file="${esc(file)}"`)+saveVideo(file);
  }
  if(j.kind==="autocut"&&j.status==="done")actions=button("cut-review","预览剪辑方案","accent","film",`data-id="${j.id}"`);
  if(j.kind==="scene_check"&&j.status==="done")actions=cameraActions(j);
  if(j.status==="done"&&jobResult(j).audioFile)actions=button("listen-audio","试听音频","light","play",`data-id="${j.id}"`);
  el.innerHTML=`<span>${esc(j.videoDeleted?"视频已删除":j.message)}</span>${actions}`;
}
async function openChat(id,kind,assetName=""){
  const j=S.jobs.find(j=>j.id===id)||historyRows?.find(j=>j.id===id)||{id,kind,project:S.p?.id,shot:["video","segment","lipsync","prompt","optimize","optimize_segment","speech"].includes(kind)?S.sid:null,status:"running"};
  const target=S.p.shots.find(s=>s.id===j.shot);
  await go("chat");
  const chatJob=j.kind==="image"?{...j,assetName:assetName||library.byId(id)?.name}:j;
  const opened=taskChat.open(chatJob,["segment","optimize_segment"].includes(j.kind)?jobTitle(j):kinds[j.kind]+(target?" · "+target.title:""));
  chatResult();
  await opened;
}
function settingsPage(){
  const c=S.cfg;
  $("#settings-view").innerHTML=`<div class="settings-layout"><form id="providers-form" class="panel"><div class="section-head"><h2>百炼 Token Plan</h2><span class="status-pill">${c.hasKey?"密钥已配置":"等待配置"}</span></div>${field("套餐 API Key",`<input type="password" name="key" autocomplete="off" spellcheck="false" placeholder="${c.hasKey?"已配置 · 输入新 Key 可替换":"sk-sp-…"}">`)}<p class="hint">${c.persistentKey?"Key 使用当前 Windows 账户加密存储。":"Key 从环境变量或当前会话读取。"}</p><hr class="divider"><h3>剧本与提示词 · DeepSeek</h3>${field("模型",`<select name="textModel">${options(["deepseek-v4.1-flash","deepseek-v4.1-flash-1017","deepseek-v4.1-flash-1214"],c.textModel)}</select>`)}${field("文本 Base URL",`<input name="textBase" spellcheck="false" required value="${esc(c.textBase)}">`)}<hr class="divider"><h3>资产图 · 千问</h3>${field("模型",`<input readonly value="${esc(c.imageModel)}">`)}${field("图像生成接口",`<input readonly value="${esc(c.imageSubmit)}">`)}<hr class="divider"><h3>视频生成</h3>${field("默认视频模型",`<select name="videoModel">${videoOptions(c,c.videoModel,esc)}</select>`)}${field("视频提交接口",`<input name="videoSubmit" spellcheck="false" required value="${esc(c.videoSubmit)}">`)}${field("任务查询接口",`<input readonly value="${esc(c.videoQuery)}">`)}<div class="form-actions">${button("save-key","保存配置","accent","check")}</div></form><section class="panel settings-side"><div class="section-head"><h2>本机接入状态</h2></div><ul class="facts"><li>套餐密钥<b>${c.hasKey?"已就绪":"尚未配置"}</b></li><li>Qwen Code<b>${c.qwen?"已安装":"需运行 setup.cmd"}</b></li><li>视频导出组件<b>${c.ffmpeg?"可用":"需运行 setup.cmd"}</b></li></ul><p class="hint">在映格内开始创作对话，使用北京地域的套餐额度。实际 Credits 可在百炼订阅页查看。</p><div class="form-actions">${button("check-local","刷新状态","light","check")}</div>${c.hasKey?'<hr class="divider">'+action("ask-clear-key","移除本机密钥"):""}</section></div>`;
  $("#providers-form .form-actions").insertAdjacentHTML("beforebegin",`<hr class="divider"><h3>创作会话审批</h3>
    <label class="check"><input type="checkbox" name="autoApproveTools" ${c.autoApproveTools?"checked":""}>自动审批工具操作</label>
    <p class="hint">应用到全部创作会话，保存后立即生效。开启后，写文件、执行命令和提交生成会自动继续，可能消耗套餐额度。创作选项仍由你回答。</p>`);
  if(c.speechModel){
    $("#providers-form .form-actions").insertAdjacentHTML("beforebegin",`<hr class="divider"><h3>我的音色</h3>
      ${field("北京地域常规百炼 API Key",`<input type="password" name="uploadKey" autocomplete="off" spellcheck="false"
        placeholder="${c.hasUploadKey?"已配置 · 输入新 Key 可替换":"同账号北京地域的常规百炼 sk-…"}">`)}
      <p class="hint">使用与套餐相同账号、相同业务空间的北京地域 Key，创建个人音色或将本机样音交给万相。生成视频和分镜配音使用上方的套餐 Key。</p>
      ${c.hasUploadKey?action("ask-clear-upload-key","移除常规百炼密钥"):""}`);
    $("#providers-form .form-actions").insertAdjacentHTML("beforebegin",`<hr class="divider"><h3>分镜配音 · 百炼</h3>
      ${field("语音模型",`<input readonly value="${esc(c.speechModel)}">`)}<p class="hint">使用上方的百炼套餐 Key。</p>
      <hr class="divider"><h3>整片配乐 · 腾讯云 TokenHub</h3>
      ${field("音乐模型",`<input readonly value="${esc(c.musicModel)}">`)}
      ${field("腾讯云 TokenHub API Key",`<input type="password" name="musicKey" autocomplete="off" spellcheck="false"
        placeholder="${c.hasMusicKey?"已配置 · 输入新 Key 可替换":"输入腾讯云 TokenHub API Key"}">`)}
      <p class="hint">百炼 Token Plan 的公开清单暂未包含独立音乐生成。AI 配乐使用腾讯云单独计费，也可以直接导入本地音乐。</p>
      ${c.hasMusicKey?action("ask-clear-music-key","移除本机配乐密钥"):""}`);
  }
}
async function settings(scoreDraft=null){
  S.cfg=await api("/api/settings");close();await go("settings");
  if(scoreDraft){
    const form=$("#providers-form");
    form.scoreDraft=scoreDraft;
    form.querySelector(".form-actions").insertAdjacentHTML("afterbegin",button("back-to-score","返回成片音轨","light"));
    form.elements.musicKey?.focus();
  }
}
async function backToScore(saved){
  if(!saved||S.p?.id!==saved.project)return;
  await go("board");
  if(S.p?.id===saved.project)await openExport(saved.draft.direct,saved.draft,true);
}

function currentShot(pid,sid){return S.page==="board"&&S.p?.id===pid&&S.sid===sid}
async function saveVoiceSample(project,shot,name,file,referenceId,form){
  if(!currentShot(project.id,shot.id))return;
  const data=file?new FormData():{name,project:project.id,shot:shot.id,referenceId};
  if(file){data.set("name",name);data.set("file",file);}
  const profile=await api("/api/voice-profiles","POST",data);
  if(form.closest("dialog[open]")&&currentShot(project.id,shot.id))await openSpeech(shot.id,profile.id);
}
async function addVoiceSample(inLibrary=false){
  const pid=S.p?.id,sid=S.sid;
  const active=()=>inLibrary?S.page==="assets":currentShot(pid,sid);
  if(!S.cfg.hasUploadKey){
    await settings();
    const form=$("#providers-form");
    form.voiceTarget={pid,sid,inLibrary};form.elements.uploadKey?.focus();
    toast("创建音色需要同账号北京地域的常规百炼 Key。");return;
  }
  if(!active())return;
  if(!inLibrary){
    openVoiceSample(S.p,shot(),{modal,button,esc,url,fail,current:currentShot,save:saveVoiceSample,back:()=>openSpeech(sid)});
    return;
  }
  openVoiceSample(null,null,{modal,button,esc,url,fail,current:active,library:true,back:close,
    save:async(_project,_shot,name,file,_reference,form)=>{
      if(!active()||!file)return;
      const data=new FormData();data.set("name",name);data.set("file",file);
      const profile=await api("/api/voice-profiles","POST",data);
      if(active()&&form.closest("dialog[open]")){
        close();library.showAddedVoice(profile);
        toast(profile.status==="ready"?"音色已加入资产库":"音色已保存，可在资产库查看准备状态");
      }
    }});
}
async function openSpeech(id,preferred=null){
  const pid=S.p.id,origin=$("#dialog[open] form");
  const current=()=>currentShot(pid,id)&&(!origin||origin.closest("dialog[open]"));
  await flush();
  if(!current())return;
  const active=S.jobs.find(j=>j.kind==="speech"&&j.shot===id&&["running","paused"].includes(j.status));
  if(active)return openChat(active.id,"speech");
  const [cfg,profiles]=await Promise.all([api("/api/settings"),api("/api/voice-profiles")]);
  if(!current())return;
  S.cfg=cfg;
  if(!cfg.speechVoices)throw Error("请重新通过 Start.cmd 打开工作台，载入配音功能。");
  const s=shot(), revision=S.p.revision;
  const labels={pending:"准备中",retry:"可重新提交",failed:"样本未通过"};
  const profileName=p=>p.name+(labels[p.status]?`（${labels[p.status]}）`:"");
  const personal=profiles.map(p=>`<option value="profile:${esc(p.id)}">${esc(profileName(p))}</option>`).join("");
  const system=Object.entries(cfg.speechVoices).map(([v,name])=>`<option value="${esc(v)}">${esc(name)}</option>`).join("");
  modal("生成配音",`<form id="speech-form"><p class="modal-copy">${esc(s.title)} · ${s.duration} 秒</p>
    <div class="read-box">${esc(s.line)||"请回到镜头详情填写要朗读的台词。"}</div>
    ${field("朗读音色",`<select name="voice">${personal?'<optgroup label="我的音色">'+personal+'</optgroup>':""}<optgroup label="系统音色">${system}</optgroup></select>`)}
    <div class="title-row">${button("add-voice-sample","添加我的音色","light","plus")}<span role="status" data-voice-status class="hint"></span></div>
    <p class="hint">AI 用所选音色朗读上面的台词，使用百炼 Token Plan 额度。</p></form>`,
    button("close","返回","light")+button("submit-speech","开始配音","accent","spark",`data-project="${esc(pid)}" data-id="${esc(id)}" data-revision="${revision}"`));
  const form=$("#speech-form"),select=form.elements.voice,info=form.querySelector("[data-voice-status]");
  const submit=$('#dialog [data-do="submit-speech"]');
  const selected=preferred||s.dubbing?.profileId;
  const people=(s.assetIds||[]).map(aid=>S.p.shotAssets?.[aid]).filter(a=>a?.category==="character"&&a.voice);
  if(profiles.some(p=>p.id===selected))select.value="profile:"+selected;
  else if(Object.hasOwn(cfg.speechVoices,s.dubbing?.voice))select.value=s.dubbing.voice;
  else if(people.length===1&&[...select.options].some(o=>o.value===people[0].voice))select.value=people[0].voice;
  else{
    const saved=profiles.find(p=>p.status==="ready")||profiles[0];
    select.value=saved?"profile:"+saved.id:Object.keys(cfg.speechVoices)[0];
  }
  const chosenProfile=()=>profiles.find(p=>select.value==="profile:"+p.id);
  let timer,checks=0,checking=false;
  function display(){
    clearTimeout(timer);
    const p=chosenProfile();
    info.replaceChildren();
    if(p?.status==="pending"){
      info.innerHTML=checking?"正在查询音色…":"百炼正在准备音色。"+action("refresh-voice","刷新状态");
      if(!checking&&checks<8&&cfg.hasUploadKey)timer=setTimeout(()=>form.refreshVoice().catch(fail),3500);
    }else if(p?.status==="failed")info.textContent="样本未通过，请用清晰的单人录音重新添加音色。";
    else if(p?.status==="retry")info.textContent="百炼未收到样本，可点「添加我的音色」重新提交。";
    else if(p)info.textContent="已保存，可用于其他镜头和项目";
    submit.disabled=!s.line.trim()||!!(p&&p.status!=="ready");
  }
  form.refreshVoice=async()=>{
    const p=chosenProfile();
    if(checking||p?.status!=="pending"||!form.closest("dialog[open]")||!currentShot(pid,id))return;
    checking=true;checks++;display();
    try{
      const fresh=await api("/api/voice-profiles/"+p.id+"/refresh","POST",{});
      Object.assign(p,fresh);
      const option=[...select.options].find(o=>o.value==="profile:"+p.id);
      option.textContent=profileName(p);
    }catch(err){checks=8;if(form.closest("dialog[open]"))throw err;}
    finally{checking=false;if(form.closest("dialog[open]"))display();}
  };
  select.onchange=()=>{checks=0;display()};
  display();
}

function updateMusicStatus(){
  const form=$("#dialog[open] #export-options");
  if(!form||form.dataset.project!==S.p?.id)return;
  const trigger=form.querySelector('[data-do="generate-music"]'), info=form.querySelector("[data-music-status]");
  if(!trigger||!info)return;
  const job=S.jobs.find(j=>j.project===S.p.id&&j.kind==="music");
  const busy=job?.status==="running";
  const pending=busy||!!form.dataset.generating;
  trigger.disabled=pending||!!form.dataset.uploading;
  const message=busy?job.message:["paused","error"].includes(job?.status)?job.message+" · 可在「任务与导出」继续原任务。":"";
  info.textContent=message;
  info.hidden=!message;
  form.updateSubmit?.(pending);
}

async function generateMusic(form){
  if(!form||form.dataset.project!==S.p?.id||form.dataset.generating)return;
  const prompt=form.elements.musicPrompt.value.trim();
  if(!prompt){form.querySelector(".score-prompt").open=true;form.elements.musicPrompt.focus();throw Error("请填写配乐描述。")}
  if(!S.cfg.musicModel)throw Error("请重新通过 Start.cmd 打开工作台，载入配乐功能。");
  if(!S.cfg.hasMusicKey)throw Error("请点击「配置配乐密钥」，填写已开通音乐生成的腾讯云 TokenHub API Key。");
  const pid=form.dataset.project;
  form.dataset.generating="1";updateMusicStatus();
  try{
    await api("/api/projects/"+pid+"/jobs","POST",{kind:"music",audio:{prompt},revision:Number(form.dataset.revision)});
    if(S.p?.id===pid){await poll();toast("已提交整片配乐，可继续编辑分镜");}
  }catch(err){
    if(err.status===409&&form.isConnected)await reloadExport(form);
    throw err;
  }finally{delete form.dataset.generating;updateMusicStatus()}
}
function cutFrameUrl(sid,side,source,revision,unit){
  const query=new URLSearchParams({shot:source.shot,take:source.take,revision,unit});
  return `${root()}/shots/${encodeURIComponent(sid)}/cut-frame/${side}?${query}`;
}
function generationModelField(model){
  return field("视频模型",`<select id="generation-model">${videoOptions(S.cfg,model,esc)}</select>`)+
    '<p class="hint" id="generation-model-hint" role="status" hidden></p>';
}
function watchGenerationModel(duration,images,onChange){
  const select=$("#generation-model"),hint=$("#generation-model-hint");
  function refresh(){
    const profile=videoProfile(S.cfg,select.value);
    const warning=duration>profile.maxDuration?`本次为 ${duration} 秒，${profile.label} 单次最多 ${profile.maxDuration} 秒。请切换视频模型或缩短时长。`:"";
    select.setCustomValidity(warning);
    const count=typeof images==="function"?images():images;
    hint.textContent=warning||(count>profile.maxImages?`本次共 ${count} 张参考图，${profile.label} 单次最多直接参考 ${profile.maxImages} 张原图。`:"");
    hint.hidden=!hint.textContent;
  }
  select.addEventListener("change",()=>{refresh();onChange();});
  refresh();onChange();
  return refresh;
}
function mountShotFrames(launch,shot,refs,saved={}){
  const panel=$("#shot-frame-options"),index=S.p.shots.findIndex(s=>s.id===shot.id);
  const frames=[["previous","前镜尾帧",index-1],["next","后镜首帧",index+1]].map(([side,label,pos])=>({
    side,label,source:versionAt(pos),neighbor:S.p.shots[pos]
  }));
  panel.innerHTML=`<legend>衔接参考（可选）</legend><div class="shot-frame-choices">${frames.map(({side,label,source,neighbor})=>{
    const restored=source&&saved?.[side]?.shot===source.shot&&saved?.[side]?.take===source.take;
    const detail=source?`镜头 ${pad(source.number)} · ${esc(source.title)} · V${source.version}`:
      neighbor?`请先到「${esc(neighbor.title)}」的版本页选用视频`:(side==="previous"?"当前是第一镜":"当前是最后一镜");
    return `<div><label class="check"><input type="checkbox" data-side="${side}" ${source?"":"disabled"} ${restored?"checked":""}>${label}</label>
      <small>${detail}</small><img data-frame-side="${side}" alt="${label}预览" hidden></div>`;
  }).join("")}</div><p class="hint" data-frame-status role="status" hidden></p>`;
  const statusEl=panel.querySelector("[data-frame-status]");
  const assets=Array.from(launch.closest("dialog").querySelectorAll(".prompt-refs img"));
  function update(){
    const images=[...assets],choice={previous:null,next:null};
    for(const {side,source} of frames){
      const selected=panel.querySelector(`[data-side="${side}"]`).checked&&source;
      const img=panel.querySelector(`[data-frame-side="${side}"]`);
      img.hidden=!selected;
      if(selected){
        choice[side]={shot:source.shot,take:source.take};
        if(!img.hasAttribute("src"))img.src=cutFrameUrl(shot.id,side,source,launch.dataset.revision,"shot");
        images.push(img);
      }
    }
    launch.matchFrames=choice;
    launch.refreshModelHint?.();
    launch.disabled=images.some(img=>!img.complete||!img.naturalWidth);
    let message="";
    if(launch.disabled){
      message=images.some(img=>img.complete&&!img.naturalWidth)?"图片读取失败，请核对本镜素材和所选版本，或取消勾选该衔接帧。":"正在读取生成用图…";
    }else if(choice.previous||choice.next){
      if(!refs.length&&!launch.readCast().length&&(choice.previous||$("#generation-model").value==="happywan")){
        message=choice.previous&&choice.next?"使用所选两帧固定本镜首尾画面。":choice.next?"使用后镜首帧固定本镜结束画面。":"使用前镜尾帧固定本镜开场画面。";
      }else{
        message=choice.previous&&choice.next?"两帧分别参考开场与收尾构图。":choice.next?"后镜首帧用于参考本镜的结束构图。":"前镜尾帧用于参考本镜的开场构图。";
      }
    }
    if(!$("#generation-model").validity.valid)launch.disabled=true;
    statusEl.textContent=message;statusEl.hidden=!message;
  }
  for(const img of [...assets,...panel.querySelectorAll("img")]){
    img.addEventListener("load",update);img.addEventListener("error",update);
  }
  panel.addEventListener("change",update);
  update();
  return update;
}
function frameDialog(sid,group,model){
  const shots=segmentShots(group), index=S.p.shots.findIndex(s=>s.id===shots[0].id),end=index+shots.length;
  const previous=versionAt(index-1),next=versionAt(end);
  if(!previous)throw Error("请先在上一片段的末镜选用一个视频版本。");
  const revision=S.p.revision;
  const refs=segmentRefs(shots);
  const sources={previous,next}, choice={previous:null,next:null};
  const frames=Object.entries(sources).filter(([,source])=>source);
  const figures=frames.map(([side,source])=>{
    choice[side]={shot:source.shot,take:source.take};
    const role=side==="previous"?(refs.length?"前镜尾帧 → 起始动作参考":"前镜尾帧 → 本镜首帧"):
      (refs.length?"后镜首帧 → 结束动作参考":"后镜首帧 → 本镜尾帧");
    return `<figure><img data-frame-side="${side}" alt="${role}"><figcaption>${role}<small>镜头 ${pad(source.number)} · ${esc(source.title)} · V${source.version}</small></figcaption></figure>`;
  }).join("");
  const pendingNext=!next&&S.p.shots[end]?'<p class="hint">下一片段的首镜尚未选用视频，本次承接前段结尾。</p>':"";
  const count=new Set(refs.map(r=>r.file)).size;
  const positions=blockingPreview(S.p,shots,{esc,url});
  const mode=refs.length?"万相同时参考本段全部选图和衔接画面。人物、场景和道具按选图生成，切点构图可能略有变化。":
    (next?"万相使用这两张图固定本镜首尾画面。":"万相使用前镜尾帧固定本镜起始画面。");
  modal(next?"接前后片段首尾帧":"接上一片段尾帧",`${generationModelField(model)}<div class="match-frames">${figures}</div>${segmentContents(shots)}${videoReferenceGallery(refs)}${positions}
    <p class="hint" data-frame-status role="status">正在读取生成用图…</p>${pendingNext}<p class="modal-copy">${mode} 本片段全部分镜合计提交一次。</p>
    <p class="hint">${esc(shotSpecs(shot()))} · 生成使用百炼套餐额度</p>`,
    button("close","返回")+button("launch","生成衔接片段","accent","spark",`disabled data-kind="segment" data-project="${esc(S.p.id)}" data-id="${esc(sid)}" data-revision="${revision}"`));
  const launch=$('#dialog [data-do="launch"]'),statusEl=$('#dialog [data-frame-status]');
  launch.gridVersions=gridVersions(S.p,shots);
  launch.matchFrames=choice;
  for(const [side,source] of frames){
    const image=$(`#dialog [data-frame-side="${side}"]`);
    image.src=cutFrameUrl(sid,side,source,revision,"segment");
  }
  const images=Array.from($('#dialog').querySelectorAll('.match-frames img, .prompt-refs img'));
  const checkImages=()=>{
    launch.disabled=true;
    if(images.some(img=>img.complete&&!img.naturalWidth)){
      statusEl.textContent="有图片无法读取，请检查本镜参考图和相邻视频版本后重新打开。";
    }else if(images.every(img=>img.complete&&img.naturalWidth)){
      launch.disabled=!$("#generation-model").validity.valid;statusEl.hidden=true;
    }
  };
  for(const img of images){img.onload=checkImages;img.onerror=checkImages;}
  watchGenerationModel(group.duration,count+frames.length,checkImages);
}
const optimizationLabels={visual:"画面描述",camera:"景别与运镜",prompt:"万相生成提示词"};
function optimizationDialog(s,saved={},kind="optimize"){
  const group=segmentFor(s.id),shots=segmentShots(group);
  const ids=new Set(saved.takeIds??(s.selected?[s.selected]:[]));
  const versions=s.takes.map((v,i)=>`<label class="optimization-take"><input type="checkbox" name="opt-take" value="${esc(v.id)}" ${ids.has(v.id)?"checked":""}>V${i+1}${v.id===s.selected?" · 使用中":""}</label>`).join("");
  const scopes=[["both","画面、运镜和提示词"],["shot","仅画面与运镜"],["prompt","仅提示词"]];
  const shotScope=!s.prompt&&(s.visual||s.camera)?"prompt":"both";
  const scope=`<select name="opt-scope">${scopes.map(([key,text])=>`<option value="${key}">${text}</option>`).join("")}</select>`;
  const target=`<select name="opt-target"><option value="optimize">当前分镜 · ${esc(s.title)}</option><option value="optimize_segment">整个片段 ${group.number} · ${shots.length} 个分镜 · ${group.duration} 秒</option></select>`;
  const refs=promptRefs(s);
  modal(kinds.optimize,`${field("优化对象",target)}<p class="hint" id="opt-description"></p>
    ${field("编写内容",scope)}
    ${field("创作要求（可选）",`<textarea name="opt-notes" rows="3" maxlength="4000" placeholder="例如，保留构图，写清人物从转身到推门的动作。">${esc(saved.notes||"")}</textarea>`)}
    <div id="opt-shot-sources">${versions?`<fieldset class="optimization-versions"><legend>参考本镜视频版本（可多选）</legend><div>${versions}</div><p class="hint">每个版本取开头、中段、结尾三帧。有原提示词时也会一并参考。</p></fieldset>`:""}
    ${refs.length?`<div class="field-title">本镜参考图 · ${refs.length} 张</div>${referenceGallery(refs,"优化使用的本镜参考图")}`:""}</div><div id="opt-segment-sources" hidden></div>`,
    button("close","取消")+button("launch","生成草案","accent","spark",`data-kind="${kind}" data-project="${esc(S.p.id)}" data-id="${esc(s.id)}" data-revision="${S.p.revision}"`));
  const pick=$('#dialog [name="opt-target"]'),fields=$('#dialog [name="opt-scope"]'),wholeSources=$("#opt-segment-sources");
  let chosenScope=saved.scope;
  function showTarget(){
    const whole=pick.value==="optimize_segment";
    fields.value=chosenScope||(whole?"both":shotScope);
    $("#opt-description").textContent=whole?"DeepSeek 会统筹整段节奏、动作和镜头衔接，参考各镜选用的视频版本。生成后可逐镜对照草案。":
      "DeepSeek 会参考本镜文字和画面编写草案，供你预览后采用。";
    $("#opt-shot-sources").hidden=whole;
    wholeSources.hidden=!whole;
    if(whole&&!wholeSources.childElementCount){
      const images=segmentRefs(shots);
      wholeSources.innerHTML=segmentContents(shots,true)+(images.length?`<div class="field-title">片段参考图 · ${images.length} 张</div>${referenceGallery(images,"优化使用的片段参考图")}`:"");
    }
    $('#dialog [data-do="launch"]').dataset.kind=pick.value;
  }
  pick.value=kind;pick.onchange=showTarget;fields.onchange=()=>{chosenScope=fields.value};
  showTarget();
}
function optimizationComparison(edit){
  const fields=Object.keys(optimizationLabels).filter(k=>Object.hasOwn(edit.changes,k));
  return fields.map(k=>`<section class="optimization-change"><h3>${optimizationLabels[k]}</h3><div class="optimization-pair">
    <div><small>原文</small><p>${esc(edit.before[k]||"（空）")}</p></div><div><small>草案</small><p>${esc(edit.changes[k])}</p></div></div></section>`).join("");
}
function previewOptimization(job,draft){
  const whole=job.kind==="optimize_segment";
  let content;
  if(whole){
    content=`<p class="secondary">片段 ${draft.segmentNumber} · ${draft.shots.length} 个分镜 · ${draft.duration} 秒</p>`+
      draft.shots.map((s,i)=>`<details class="optimization-shot" ${i===0?"open":""}><summary>镜头 ${pad(s.number)} · ${esc(s.title)} · ${s.start}–${s.start+s.duration} 秒</summary>${optimizationComparison(s)}</details>`).join("");
  }else{
    const versions=draft.versions.map(n=>"V"+n).join("、");
    const s=S.p.shots.find(item=>item.id===job.shot);
    content=`<p class="secondary">${esc(s?.title||"")}${versions?" · 参考本镜 "+esc(versions):""}</p>`+optimizationComparison(draft);
  }
  const target=`data-id="${esc(job.id)}" data-project="${esc(job.project)}" data-shot="${esc(job.shot)}" data-digest="${esc(draft.sourceDigest)}"`;
  modal(reviewLabels[job.kind],`<div class="optimization-preview">${content}</div>`,
    button("close","返回")+button("adopt",whole?"采用整段草案":"采用草案","accent","check",target));
}
async function startCloud(kind,sid=S.sid,boardBrief=null,options={}){
  const pid=boardBrief?boardBrief.pid:S.p.id,page=S.page,oneShot=kind==="video",
    single=oneShot||isOptimization(kind)||kind==="segment",video=oneShot||kind==="segment"||kind==="rough";
  await flush();
  const [config,profiles]=await Promise.all([api("/api/settings"),video&&!(kind==="segment"&&options.matchFrames)?api("/api/voice-profiles"):[]]);
  const current=boardBrief?currentBrief(boardBrief)&&!boardBrief.form.inert:S.p?.id===pid&&S.page===page;
  if(!current)return;
  S.cfg=config;
  if(boardBrief&&(!S.cfg.hasKey||!S.cfg.qwen))throw Error(!S.cfg.hasKey?"请先在套餐设置中保存 Key。":"请先运行 setup.cmd 安装 Qwen Code。");
  if(!S.cfg.hasKey||!S.cfg.qwen){await settings();toast(!S.cfg.hasKey?"请先配置你的套餐 Key。":"请先运行 setup.cmd 安装 Qwen Code。");return}
  if(single&&S.sid!==sid)return;
  if(single||video){
    const p=await api(root());
    if(S.p?.id!==pid||S.page!==page||(single&&S.sid!==sid))return;
    if(p.revision>S.p.revision)refreshBoard(p);
    else if(p.revision===S.p.revision){S.p.shotAssets=p.shotAssets;S.p.stageState=p.stageState;}
    if(single&&S.sid!==sid)throw Error("该镜头已移除，请重新选择。");
  }
  const group=kind==="segment"?segmentFor(sid):null;
  const shots=group?segmentShots(group):single?[shot()]:S.p?.shots||[];
  const history=single?earlierShots(shots[0]):[],title=oneShot?"生成当前分镜":group?"生成片段 "+group.number:kinds[kind],clip=group?group.duration:single?shot().duration:total();
  if(isOptimization(kind))return optimizationDialog(shot(),options.optimization,kind);
  if(group&&clip<2)throw Error("当前片段只有 1 秒，万相至少需要 2 秒。请延长分镜或调整分镜顺序。");
  if(group&&options.matchFrames)return frameDialog(sid,group,options.videoModel);
  const maxDuration=Math.max(...Object.values(videoCatalog(S.cfg)).map(profile=>profile.maxDuration));
  if(kind==="rough"&&(clip<2||clip>maxDuration))throw Error(`整片试拍支持 2–${maxDuration} 秒，较长剧本请在分镜工作台按片段生成。`);
  let text="DeepSeek 将读取当前项目的创作资料，返回可编辑的草案。", submit="开始对话", choices="";
  if(boardBrief){
    const name=boardBrief.values.name,rename=name!==boardBrief.base.name;
    if(!boardBrief.pid)text=`本次简报和生成的分镜将保存到独立项目「${esc(name)}」。`;
    else if(rename||S.p.shots.length||S.p.script)text=`将按这份简报生成草案，采用时建立独立项目「${esc(rename?name:Array.from(name).slice(0,90).join("")+" · 新分镜")}」。`;
    else text=`将按这份简报生成草案，采用后写入「${esc(name)}」。`;
    const count=boardBrief.values.briefAssetIds.length;
    if(boardBrief.useProjectScript)text+=" 本次保留右侧剧本原文。";
    choices=generationModelField(options.videoModel)+'<p class="hint" id="board-parts"></p>';
    if(count)text+=` 本次会将全部 ${count} 张资产图随简报发给 DeepSeek，为每项素材安排出场分镜。如有遗漏，会在本次对话补写一次。`;
  }else if(video){
    text=`${clip} 秒 · ${esc(S.p.ratio)} · ${esc(S.p.quality)}。生成将消耗套餐 Credits。`;
    if(group)text+=` 本段的 ${shots.length} 个分镜按时间码合并，整段提交一次。`+(history.length?"会参考前段已有画面和提示词。":"");
    choices=group?segmentContents(shots)+videoReferenceGallery(segmentRefs(shots)):"";
    if(oneShot){
      text=`镜头 ${pad(S.p.shots.indexOf(shots[0])+1)} · ${esc(shots[0].title)} · ${clip} 秒 · ${esc(S.p.quality)}。新版本将加入本镜。 `+
        (clip===1?"万相按 2 秒生成并使用套餐额度，本机将完整动作加速回填为 1 秒。":"生成使用百炼套餐额度。");
      choices=field("本次微调要求（可选）",`<textarea id="shot-notes" maxlength="2000" rows="2" placeholder="例如，镜头降低一点，轮组触地时少扬些尘土">${esc(options.shotNotes??"")}</textarea>`)+
        '<fieldset id="shot-frame-options"></fieldset>'+videoReferenceGallery(promptRefs(shots[0]));
    }
    choices=generationModelField(options.videoModel)+choices+blockingPreview(S.p,shots,{esc,url});
    choices+=`<section class="wan-cast" id="wan-cast"></section><div id="wan-lines" hidden>${shots.map(s=>{
      const line=options.edits?.[s.id]??s.line;
      return field(shots.length===1?"角色台词":esc(s.title)+" · 角色台词",`<textarea data-cast-line="${esc(s.id)}" rows="3" maxlength="12000">${esc(line)}</textarea>`);
    }).join("")}<p class="hint">多人对话请每行写「角色名：台词」。开始生成时会将修改保存到对应镜头。</p></div>`;
    submit=title;
  }
  modal(title,`<p class="modal-copy">${text}</p>${choices}`,
    button("close","返回","light")+button("launch",submit,"accent","spark",`data-kind="${kind}" data-project="${esc(pid)}" data-id="${single?esc(sid):""}" data-revision="${boardBrief?.revision??S.p.revision}"`));
  const launch=$('#dialog [data-do="launch"]');
  if(boardBrief){
    launch.briefDraft=boardBrief;
    const select=$("#generation-model");
    const estimate=()=>{
      const profile=videoProfile(S.cfg,select.value);
      const parts=Math.max(Math.ceil(boardBrief.values.target/profile.maxDuration),Math.ceil(boardBrief.values.briefAssetIds.length/profile.maxImages));
      $("#board-parts").textContent=`按 ${profile.label} 规划 ${parts} 个片段，每段各生成一次视频。`;
    };
    select.addEventListener("change",estimate);estimate();
  }
  if(video){
    launch.gridVersions=gridVersions(S.p,shots);
    launch.baseLines=Object.fromEntries(shots.map(s=>[s.id,s.line]));
    launch.castOverrides=options.cast||[];
    const ids=new Set(shots.flatMap(s=>s.assetIds||[]));
    const characters=[...ids].map(id=>S.p.shotAssets?.[id]).filter(a=>a?.category==="character");
    const lines=$("#wan-lines"),showLines=cast=>{lines.hidden=!cast.length;launch.updateShotFrames?.()};
    launch.readCast=mountCasting($("#wan-cast"),{characters,profiles,system:S.cfg.speechVoices,esc,
      saved:launch.castOverrides,hasUploadKey:S.cfg.hasUploadKey,onChange:(cast,overrides)=>{launch.castOverrides=overrides;showLines(cast)}});
    showLines(launch.readCast());
    if(oneShot)launch.updateShotFrames=mountShotFrames(launch,shots[0],promptRefs(shots[0]),options.matchFrames);
    const referenceCount=new Set(segmentRefs(shots).map(r=>r.file)).size;
    launch.refreshModelHint=watchGenerationModel(clip,()=>referenceCount+Object.values(launch.matchFrames||{}).filter(Boolean).length,
      ()=>{if(oneShot)launch.updateShotFrames();else launch.disabled=!$("#generation-model").validity.valid;});
  }
}
function exportChoices(form){
  return {
    direct:form.dataset.direct==="true", mode:form.elements.mode.value,
    captions:form.elements.captions.checked, audioMix:readAudioMix(form),
    narrationSource:form.elements.narrationSource?.value, musicPrompt:form.elements.musicPrompt?.value,
    promptOpen:form.querySelector(".score-prompt")?.open, scoreEntry:form.dataset.scoreEntry==="true",
    cutPace:form.elements.cutPace?.value,cutTarget:form.elements.cutTarget?.value,cutNotes:form.elements.cutNotes?.value,
    cutOpen:form.querySelector("[data-cut-settings]")?.open,
    hadMusic:!form.querySelector("#volume-music").disabled, hadVoice:!form.querySelector("#volume-narration").disabled,
    versions:Object.fromEntries([...form.querySelectorAll("[data-shot-version]")].map(el=>[el.dataset.shotVersion,el.value]))
  };
}
function refreshBoard(p){
  const previous=S.p.shots,kept=p.shots.find(s=>s.id===S.sid);
  const offset=kept?Math.min(kept.duration,Math.max(0,S.time-startOf(S.sid))):0;
  if(!kept){
    const index=previous.findIndex(s=>s.id===S.sid);
    const remaining=new Set(p.shots.map(s=>s.id));
    const next=previous.slice(index+1).find(s=>remaining.has(s.id))
      ||previous.slice(0,Math.max(0,index)).reverse().find(s=>remaining.has(s.id));
    S.sid=next?.id||p.shots[0]?.id||null;
    S.tab="shot";
  }
  S.p=p;
  S.time=S.sid?startOf(S.sid)+offset:0;
  header();
  if(S.page==="board"){stage();timeline();inspector();updatePreviewProgress();}
}
async function applySegmentVersion(el){
  if(!el.isConnected||S.page!=="board")return;
  const active=projectLoad,path=root(),sid=S.sid,takeId=el.dataset.id,revision=Number(el.dataset.revision);
  const group=segmentFor(sid),cuts=segmentVersion(group,sid,takeId);
  const stale="片段版本已刷新，请重新选择。";
  if(revision!==S.p.revision||!cuts){inspector();toast(stale);return;}
  const count=Object.keys(cuts).length,total=group.shotIds.length;
  let message=`片段 ${group.number} 的 ${count===total?count:count+"/"+total} 个分镜已使用该版本`;
  let p;
  try{
    p=await api(path+"/shots/"+sid+"/segment-version","PUT",{takeId,revision});
  }catch(err){
    if(err.status!==409)throw err;
    p=await api(path);message=stale;
  }
  if(active===projectLoad&&p.revision>=S.p.revision){refreshBoard(p);toast(message);}
}
async function openExport(direct=false,draft={},focusScore=false){
  const pid=S.p.id, current=await api(root());
  if(S.p?.id!==pid)return;
  if(current.revision>S.p.revision&&!hasEdits()&&!saving)refreshBoard(current);
  exportDialog(direct,focusScore?{...draft,promptOpen:true,scoreEntry:true}:draft);
  if(focusScore){
    const prompt=$("#export-options [name=musicPrompt]");
    prompt.focus({preventScroll:true});
    prompt.closest(".soundtrack-row").scrollIntoView({block:"center"});
  }
}
function exportDialog(direct=false,draft={}){
  if(!S.p.shots.length)throw Error("请先添加分镜。");
  const p=S.p, mode=direct?"film":draft.mode||(p.shots.every(chosen)?"film":"preview");
  if(draft.hadMusic===false&&p.music)delete draft.audioMix.music;
  if(draft.hadVoice===false&&(p.narration||p.shots.some(s=>cutVoice(s,mode==="film"?draft.versions:null))))delete draft.audioMix.narration;
  const modes=direct?'<input type="hidden" name="mode" value="film">':
    `<label class="choice"><input type="radio" name="mode" value="preview" ${mode==="preview"?"checked":""}>分镜预演<small>依序使用选中的视频、参考图或镜头名卡。</small></label>
     <label class="choice"><input type="radio" name="mode" value="film" ${mode==="film"?"checked":""}>正式成片<small>逐镜选择视频版本，按分镜顺序拼接。</small></label>`;
  modal(direct?"合成成片":"导出视频",`<form id="export-options" data-project="${p.id}" data-revision="${p.revision}" data-direct="${direct}" data-score-entry="${!!draft.scoreEntry}">
    <p class="modal-copy">${esc(p.name)} · ${p.shots.length} 个镜头 · ${total()} 秒 · ${esc(p.ratio)} · ${esc(p.quality)}</p>
    ${modes}<section id="assembly-picker" aria-label="选择成片使用的分镜版本"></section>${cutSettings(draft,esc,button)}
    <label class="check"><input type="checkbox" name="captions" id="cap-opt" ${draft.captions!==false?"checked":""}>将分镜字幕嵌入画面，同时保存 SRT 文件</label>
    <section class="soundtrack" id="soundtrack" aria-label="音轨与音量"></section></form>`,
    button("close","返回","light")+button("do-export","开始合成","accent","export"));
  const form=$("#export-options"), picker=$("#assembly-picker"), submit=$('[data-do="do-export"]');
  mountVersionPicker(picker,p.shots,draft.versions||{},{esc,url,icon});
  mountSoundtrack($("#soundtrack"),p,{...draft,mode},{esc,url,button,cfg:S.cfg});
  form.updateSubmit=pendingMusic=>{
    const film=form.elements.mode.value==="film";
    const ready=[...picker.querySelectorAll("select")].filter(el=>el.value).length;
    form.querySelector('[data-do="cut-start"]').disabled=!ready||!!form.dataset.uploading||!!form.dataset.analyzing;
    picker.querySelector("[data-ready-count]").textContent=`已选 ${ready} / ${p.shots.length} 个镜头`;
    submit.disabled=!!form.dataset.uploading||!!form.dataset.analyzing||pendingMusic||(film&&ready!==p.shots.length);
    submit.textContent=form.dataset.uploading?"正在导入音频…":pendingMusic?"等待配乐生成…":film?"开始合成":"开始导出";
  };
  function update(){
    picker.hidden=form.elements.mode.value!=="film";
    form.querySelector("[data-cut-settings]").hidden=picker.hidden;
    if(picker.hidden)picker.querySelector("video")?.pause();
    form.querySelectorAll("#soundtrack [data-do]").forEach(b=>b.disabled=!!form.dataset.uploading);
    updateMusicStatus();
  }
  form.addEventListener("change",event=>{
    const switching=event.target.matches("[data-shot-version],[name=mode]")&&p.shots.some(s=>s.takes.some(t=>t.lipSync||t.voiceCast?.length));
    if(event.target.name==="narrationSource"||switching){
      const next=exportChoices(form);exportDialog(next.direct,next);
      if(event.target.dataset.shotVersion)document.querySelector(`[data-shot-version="${CSS.escape(event.target.dataset.shotVersion)}"]`)?.focus();
    }
    else update();
  });
  update();
}
async function reloadExport(form){
  const pid=form.dataset.project, current=await api("/api/projects/"+pid);
  if(S.p?.id===pid&&form===$("#dialog[open] #export-options")){
    const draft=exportChoices(form);
    refreshBoard(current);
    if(current.shots.length)exportDialog(draft.direct,draft);else close();
  }
}
async function startCut(form){
  if(!form?.closest("dialog[open]")||S.p?.id!==form.dataset.project||form.dataset.analyzing)return;
  const pid=form.dataset.project,draft=exportChoices(form);
  if(!form.elements.cutTarget.reportValidity())return;
  if(!S.cfg.hasKey||!S.cfg.qwen)throw Error(!S.cfg.hasKey?"请先在套餐设置保存 Token Plan Key。":"请运行 setup.cmd 安装 Qwen Code。");
  const target=draft.cutTarget===""?null:Number(draft.cutTarget);
  const edit={versions:draft.versions,pace:draft.cutPace,target,notes:draft.cutNotes,captions:draft.captions,
              audioMix:draft.audioMix,narrationSource:draft.narrationSource};
  form.dataset.analyzing="1";form.inert=true;
  form.querySelector("[data-cut-status]").textContent="正在读取所选视频的画面和音轨…";
  $('#dialog [data-do="do-export"]').disabled=true;
  try{
    const job=await api("/api/projects/"+pid+"/jobs","POST",{kind:"autocut",revision:Number(form.dataset.revision),edit});
    if(S.p?.id!==pid||!form.closest("dialog[open]"))return;
    close();await openChat(job.id,"autocut");await poll();
  }catch(err){
    if(err.status===409&&form.closest("dialog[open]"))await reloadExport(form);
    throw err;
  }finally{
    delete form.dataset.analyzing;form.inert=false;
    if(form.closest("dialog[open]")){form.querySelector("[data-cut-status]").textContent="";updateMusicStatus();}
  }
}
async function reviewCut(id,fromDialogue=false){
  const pid=S.p?.id;
  const path="/api/jobs/"+id+"/edit-plan";
  const reload=()=>api(path);
  const [record,current]=await Promise.all([reload(),api("/api/projects/"+pid)]);
  if(S.p?.id!==pid||record.project!==pid)return;
  const revision=current.revision;
  editCut({plan:record.plan,notice:record.notice,fromDialogue,reload,format:`${current.name} · ${current.ratio} · ${current.quality}`,modal,button,esc,url,fail,
    save:(version,clips)=>api(path,"PATCH",{version,clips}),
    submit:async(version,form)=>{
      try{
        await api("/api/projects/"+pid+"/assemble","POST",{mode:"film",editJob:id,planVersion:version,revision});
      }catch(err){
        if(err.status===409&&form.closest("dialog[open]")&&(await api("/api/projects/"+pid)).revision!==revision){
          if(form.closest("dialog[open]")&&S.p?.id===pid){
            await reviewCut(id);toast("项目已更新，剪辑方案已保存。请核对后导出。");
          }
          return;
        }
        throw err;
      }
      if(S.p?.id===pid&&form.closest("dialog[open]")){close();await go("jobs");}
    }});
}
async function submitExport(){
  const form=$("#export-options"), pid=form.dataset.project, draft=exportChoices(form);
  if(form.dataset.uploading||form.dataset.analyzing)return;
  const payload={mode:draft.mode,captions:draft.captions,audioMix:draft.audioMix,narrationSource:draft.narrationSource,revision:Number(form.dataset.revision)};
  if(!S.cfg.audioMix){
    const {music,narration,original}=draft.audioMix;
    if(music||![0,100].includes(narration)||original!==(narration?40:100))throw Error("请通过 Start.cmd 打开新版工作台，当前服务只支持原声和旧版旁白混音。");
    payload.narration=!!narration;
  }
  if(draft.mode==="film")payload.versions=draft.versions;
  const projectPath="/api/projects/"+pid;
  try{await api(projectPath+(draft.mode==="film"?"/assemble":"/export"),"POST",payload);}
  catch(err){
    if(err.status===404&&draft.mode==="film"){
      await api(projectPath);
      throw Error("当前窗口还在运行旧版工作台，请从新版桌面程序打开这个项目后合成。");
    }
    if(err.status===409&&S.p?.id===pid&&form.isConnected)await reloadExport(form);
    throw err;
  }
  if(S.p?.id===pid&&form===$("#dialog[open] #export-options")){
    close();await go("jobs");
    const current=await api(projectPath);
    if(S.p?.id===pid&&current.revision>S.p.revision&&!hasEdits()&&!saving)refreshBoard(current);
  }
}
function upload(kind,sid=S.sid){
  const audio=kind==="music"||kind==="narration";
  if(kind==="music"&&!S.cfg.audioMix)throw Error("请通过 Start.cmd 打开新版工作台后导入配乐。");
  const el=document.createElement("input");el.type="file";el.accept=audio?".wav,.mp3,.m4a":{reference:"image/png,image/jpeg,image/webp",video:"video/mp4"}[kind];
  const pid=S.p.id, chooser=$("#dialog[open] #export-options");
  const firstTrack=audio&&!S.p[kind];
  el.onchange=async()=>{
    if(!el.files.length)return;
    if(audio){
      if(!chooser||chooser!==$("#dialog[open] #export-options")||chooser.dataset.uploading)return;
      chooser.dataset.uploading=kind;
      chooser.dispatchEvent(new Event("change"));
    }
    try{
      await flush();
      if(audio&&chooser!==$("#dialog[open] #export-options"))return;
      const form=new FormData();form.set("file",el.files[0]);form.set("kind",kind);
      if(audio)form.set("revision",chooser.dataset.revision);else if(sid)form.set("shot",sid);
      const p=await api("/api/projects/"+pid+"/upload","POST",form);
      if(S.p?.id!==pid||p.revision<S.p.revision)return;
      S.p=p;stageKey="";render();
      const currentChooser=$("#dialog[open] #export-options");
      if(chooser&&currentChooser?.dataset.project===pid&&(!audio||chooser===currentChooser)){
        const draft=exportChoices(currentChooser);
        if(firstTrack)draft.audioMix[kind]=p.audioMix?.[kind]??(kind==="music"?25:100);
        if(kind==="narration")draft.narrationSource="file";
        if(kind==="video")draft.versions[sid]=p.shots.find(s=>s.id===sid).selected;
        exportDialog(draft.direct,draft);
      }
      toast("素材已导入");
    }catch(err){
      if(audio&&err.status===409&&chooser===$("#dialog[open] #export-options"))await reloadExport(chooser).catch(fail);
      fail(err);
    }finally{
      if(audio&&chooser?.dataset.uploading===kind&&chooser.isConnected){
        delete chooser.dataset.uploading;chooser.dispatchEvent(new Event("change"));
      }
    }
  };
  el.click();
}
async function reorder(ids){
  const active=projectLoad;
  await flush();if(active!==projectLoad)return;
  const p=await api(root()+"/order","PUT",{ids,revision:S.p.revision});
  if(active!==projectLoad||p.revision<S.p.revision)return;
  S.p=p;S.time=startOf(S.sid);render();
}
async function perform(a,el){
  if(a==="close"){close();return}
  if(a==="save-brief"||a==="gen-board"||a==="plan-script")return briefAction(a,el.form);
  if(a==="project"){S.page="board";return openProject(el.dataset.id);}
  if(a.startsWith("quick-")){await flush();return quick.handle(a,el)}
  if(a==="play"){await playback();return}
  if(a==="mute"){
    S.muted=!S.muted;
    const video=$("#screen-video");
    if(video)video.muted=S.muted;
    setPreviewButton("mute",S.muted?"mute":"volume",S.muted?"取消静音":"静音");
    return;
  }
  if(a==="full"){if(document.fullscreenElement)await document.exitFullscreen();else await $("#stage-wrap").requestFullscreen();return}
  await flush();
  if(a!=="select"&&S.playing)pause();
  if(a.startsWith("asset-"))return library.handle(a,el);
  if(a.startsWith("video-"))return videos.handle(a,el);
  if(S.page==="jobs"&&["conversation","review","resume","retry-part","cut-review","stage-continue"].includes(a)){
    const j=historyJob(el.dataset.id);
    if(!j||j.archived)return;
    if(j.project!==S.p?.id&&!(await openProject(j.project)))return;
    if(S.p?.id!==j.project)return;
  }
  if(a==="stage-continue"||a==="stage-revise"){
    const j=S.jobs.find(x=>x.id===el.dataset.id)||historyJob(el.dataset.id);
    if(!j||S.p?.id!==j.project)return;
    const result=jobResult(j),intent=result.intent||{},pid=j.project;
    const p=await api(root());if(S.p?.id!==pid)return;
    if(p.revision>=S.p.revision)refreshBoard(p);
    if(a==="stage-revise"){await showAdvanced(j.shot);return staging.revise(result)}
    await showAdvanced(intent.shot||j.shot);
    const cast=[...(intent.cast||[]),...(intent.mutedActors||[]).map(assetId=>({assetId,voice:""}))];
    return startCloud(intent.kind,intent.shot,null,{shotNotes:intent.notes,matchFrames:intent.matchFrames,cast});
  }
  if(a.startsWith("stage-"))return staging.handle(a,el);
  switch(a){
    case "history-scope":historyScope=el.dataset.scope;header();jobsPage();return refreshHistory();
    case "history-retry":return refreshTasks();
    case "archive-record":{
      const j=historyJob(el.dataset.id);if(!j||(!j.archived&&!["lipsync","scene_check"].includes(j.kind)))break;
      const record=await api(j.archived?"/api/history/"+j.id+"/archive":"/api/jobs/"+j.id+"/chat");
      if(S.page!=="jobs"||!historyJob(j.id))break;
      const copy=record.script?`<details class="assembly-record"><summary>查看草案</summary><p class="copy">${esc(record.script)}</p></details>`:"";
      const dialogue=taskChat.historyMessages(record.messages,jobTitle(j))||`<p class="empty">${esc(record.notice||"这条任务没有保存对话文本。")}</p>`;
      const title=j.kind==="image"?(record.assetName||kinds.image):jobTitle(j);
      const context=j.kind==="image"?kinds.image:j.projectName;
      modal(title,`<p class="hint">${esc(context)} · ${esc(jobTime(j))} · 历史存档</p>${copy}<div class="archived-chat">${dialogue}</div>`,button("close","关闭","light"));break}
    case "manage-projects":return manageProjects();
    case "ask-remove-project":return confirmRemoval([el.dataset.id]);
    case "ask-remove-selection":return confirmRemoval([...document.querySelectorAll("#project-picker input:checked")].map(input=>input.value));
    case "remove-projects":return removeProjects();
    case "nav":return go(el.dataset.page);
    case "brief":return go("new-brief");
    case "retry-part":await api("/api/jobs/"+el.dataset.id+"/retry-part","POST",{part:Number(el.dataset.part)});await openChat(el.dataset.id,"quick");await poll();break;
    case "watch-film":watchFilm(el.dataset.id);break;
    case "watch-segment":{
      const file=el.dataset.file;
      modal("片段原片",`<video class="film-player" aria-label="播放片段原片" controls autoplay playsinline preload="metadata" src="${esc(url(file))}"></video>`,saveVideo(file));
      break}
    case "listen-audio":{
      const j=historyJob(el.dataset.id), file=j&&jobResult(j).audioFile;
      if(file)modal(jobTitle(j),`<audio class="generated-player" aria-label="试听音频" controls autoplay src="${esc(url(file))}"></audio>`,
        `<a class="button light" href="${esc(url(file))}?download=1" download>保存音频</a>`);
      break}
    case "select":pause();S.sid=el.dataset.id;S.time=startOf(S.sid);render();break;
    case "tab":S.tab=el.dataset.tab;inspector();break;
    case "new-project":modal("新建项目",'<form id="new-form">'+projectForm(blankBrief)+"</form>",button("close","取消","light")+button("create","创建项目","accent","plus",'form="new-form"'));break;
    case "create":if(el.form&&el.closest("dialog[open]"))return createProject(readForm(el.form),el);break;
    case "rename-brief":if(el.closest("dialog[open]")&&el.briefDraft)return saveBrief(el.briefDraft);break;
    case "copy-brief":if(el.closest("dialog[open]")&&el.briefDraft&&currentBrief(el.briefDraft))return createProject(el.briefDraft.values,el);break;
    case "add":{
      const active=projectLoad,p=await api(root()+"/shots","POST",{title:"镜头 "+pad(S.p.shots.length+1),revision:S.p.revision});
      if(active===projectLoad&&p.revision>=S.p.revision){setProject(p,p.shots.at(-1).id);$("#inspector input")?.focus();}break}
    case "delete":if(S.p?.shots.some(s=>s.id===el.dataset.id))chooseShotsToRemove([el.dataset.id]);break;
    case "do-delete":return removeShots();
    case "move-left":case "move-right":{const ids=S.p.shots.map(s=>s.id),i=ids.indexOf(S.sid),j=i+(a==="move-left"?-1:1);if(j>=0&&j<ids.length){[ids[i],ids[j]]=[ids[j],ids[i]];await reorder(ids)}break}
    case "ref":upload("reference");break;
    case "upload-video":upload("video");break;
    case "assembly-import":upload("video",el.dataset.id);break;
    case "music":upload("music");break;
    case "generate-music":return generateMusic(el.form);
    case "generate-speech":return openSpeech(el.dataset.id);
    case "add-voice-sample":return addVoiceSample();
    case "library-new-voice":return addVoiceSample(true);
    case "sample-back":return $("#dialog[open] #recording-form")?.back?.();
    case "refresh-voice":return $("#dialog[open] #speech-form")?.refreshVoice();
    case "apply-recording":return $("#dialog[open] #recording-form")?.apply();
    case "submit-speech":{
      const {id,project,revision}=el.dataset, form=$("#dialog[open] #speech-form");
      if(!form||S.p?.id!==project||S.sid!==id)return;
      if(!S.cfg.hasKey||!S.cfg.qwen){
        const message=S.cfg.hasKey?"请先运行 setup.cmd 安装 Qwen Code。":"请填写百炼 Token Plan Key。";
        await settings();toast(message);return;
      }
      const voice=form.elements.voice.value;
      const audio=voice.startsWith("profile:")?{profileId:voice.slice(8)}:{voice};
      let j;
      try{j=await api("/api/projects/"+project+"/jobs","POST",{kind:"speech",shot:id,audio,revision:Number(revision)})}
      catch(err){if(err.status===409&&form.isConnected){await poll();const p=await api(root());if(S.p?.id===project&&S.sid===id){refreshBoard(p);close();await openSpeech(id);}}throw err}
      if(form.isConnected&&S.p?.id===project){close();await openChat(j.id,"speech");await poll();}
      break}
    case "voice":upload("narration");break;
    case "segment-version":return applySegmentVersion(el);
    case "take":case "clear-ref":{
      const active=projectLoad,p=await api(root()+"/shots/"+S.sid,"PATCH",a==="take"?{selected:el.dataset.id}:{clearReference:true});
      if(active===projectLoad&&p.revision>=S.p.revision){S.p=p;render();}break}
    case "settings":await settings();break;
    case "music-settings":if(el.form)await settings({project:el.form.dataset.project,draft:exportChoices(el.form)});break;
    case "back-to-score":return backToScore(el.form?.scoreDraft);
    case "check-local":await settings();toast("本机配置状态已刷新");break;
    case "ask-clear-key":modal("移除本机密钥？",'<p class="modal-copy">下次从此工作台生成时，需要重新填写套餐 Key。</p>',button("close","取消","light")+button("clear-key","移除密钥","light danger"));break;
    case "clear-key":S.cfg=await api("/api/settings","POST",{key:""});close();render();toast("本机保存的密钥已移除");break;
    case "ask-clear-music-key":modal("移除本机配乐密钥？",'<p class="modal-copy">再次生成配乐时可重新填写腾讯云 TokenHub API Key。</p>',button("close","取消","light")+button("clear-music-key","移除配乐密钥","light danger"));break;
    case "clear-music-key":S.cfg=await api("/api/settings","POST",{musicKey:""});close();render();toast("本机配乐密钥已移除");break;
    case "ask-clear-upload-key":modal("移除常规百炼密钥？","",button("close","取消","light")+button("clear-upload-key","移除密钥","light danger"));break;
    case "clear-upload-key":S.cfg=await api("/api/settings","POST",{uploadKey:""});close();render();toast("常规百炼密钥已移除");break;
    case "save-key":{
      const form=$("#providers-form");if(!form.reportValidity())break;
      const values=Object.fromEntries(new FormData(form));
      values.autoApproveTools=form.elements.autoApproveTools.checked;
      if(!values.key.trim())delete values.key;
      if(!values.musicKey?.trim())delete values.musicKey;
      if(!values.uploadKey?.trim())delete values.uploadKey;
      const saved=form.scoreDraft,target=form.voiceTarget;
      S.cfg=await api("/api/settings","POST",values);render();toast("套餐与模型配置已保存");
      if(saved&&S.cfg.hasMusicKey)await backToScore(saved);
      if(target?.inLibrary&&S.cfg.hasUploadKey){
        await go("assets");await addVoiceSample(true);
      }else if(target&&S.cfg.hasUploadKey&&S.p?.id===target.pid&&S.sid===target.sid){
        await go("board");await addVoiceSample();
      }
      break}
    case "insert-segment":return openInsertion(el.dataset.anchor||null,el.dataset.side);
    case "plan-insertion":return planInsertion(el.form);
    case "generate-shot":return startCloud("video",el.dataset.id);
    case "generate":return startCloud("segment",el.dataset.id);
    case "generate-matched":return startCloud("segment",el.dataset.id,null,{matchFrames:true});
    case "optimize-shot":return startCloud("optimize",el.dataset.id);
    case "rough":await startCloud("rough");break;
    case "launch":{
      let draft=el.briefDraft;
      if(!el.closest("dialog[open]")||(draft&&!currentBrief(draft)))return;
      if(draft&&!draft.pid){
        draft=await saveNewBrief(draft);
        if(!draft||!currentBrief(draft)||!el.closest("dialog[open]"))return;
        el.briefDraft=draft;el.dataset.project=draft.pid;el.dataset.revision=draft.revision;
      }
      const {kind,project,id,revision}=el.dataset;
      if(S.p?.id!==project||(id&&id!==S.sid))throw Error("当前分镜已切换，请重新打开生成窗口。");
      const request={kind,shot:id||null,revision:Number(revision),boardBrief:draft?.values};
      const model=el.closest("dialog").querySelector("#generation-model");
      if(model){if(!model.reportValidity())return;request.videoModel=model.value;}
      if(draft?.useProjectScript)request.boardBrief={...draft.values,useProjectScript:true};
      if(isOptimization(kind)){
        const dialog=el.closest("dialog");
        request.optimization={scope:dialog.querySelector("[name=opt-scope]").value,notes:dialog.querySelector("[name=opt-notes]").value};
        if(kind==="optimize")request.optimization.takeIds=Array.from(dialog.querySelectorAll("[name=opt-take]:checked"),node=>node.value);
      }
      if(el.matchFrames)request.matchFrames=el.matchFrames;
      if(el.gridVersions)request.gridVersions=el.gridVersions;
      if(kind==="video")request.shotNotes=$("#shot-notes").value.trim();
      const cast=el.readCast?.();
      if(cast?.length){
        request.cast=cast;
        request.voiceLines=Object.fromEntries([...$("#wan-lines").querySelectorAll("[data-cast-line]")]
          .filter(t=>t.value!==el.baseLines[t.dataset.castLine]).map(t=>[t.dataset.castLine,t.value]));
      }
      let j;
      try{j=await api("/api/projects/"+project+"/jobs","POST",request);}
      catch(err){
        if(err.status===409&&draft)return reviewChangedBrief(draft,err);
        if(err.status===409&&S.p?.id===project&&(!id||S.sid===id)&&el.closest("dialog[open]")){
          if(isOptimization(kind))await startCloud(kind,id,null,{optimization:request.optimization});
          else if(["video","segment","rough"].includes(kind))await startCloud(kind,id||null,null,{
            matchFrames:el.matchFrames,shotNotes:request.shotNotes,cast:el.castOverrides,edits:request.voiceLines,videoModel:request.videoModel});
          else if(id)await startCloud(kind,id);
        }
        throw err;
      }
      if(S.p?.id!==project||(id&&S.sid!==id)||!el.closest("dialog[open]"))return;
      close();await openChat(j.id,j.kind||kind);
      if(Object.keys(request.voiceLines||{}).length&&S.p?.id===project){
        const fresh=await api("/api/projects/"+project);
        if(S.p?.id===project&&fresh.revision>S.p.revision&&!hasEdits()&&!saving)refreshBoard(fresh);
      }
      await poll();break}
    case "conversation":await openChat(el.dataset.id);break;
    case "ask-delete-job":return askDeleteJob(el.dataset.id);
    case "delete-job":return deleteJob(el.dataset.id);
    case "resume":{
      const id=el.dataset.id,j=S.jobs.find(row=>row.id===id)||historyJob(id);
      if(!j||j.kind==="lipsync"||j.archived||j.project!==S.p?.id)return;
      await api("/api/jobs/"+id+"/resume","POST",{});
      if(j.project===S.p?.id&&j.kind!=="music")await openChat(id,j.kind);
      await refreshTasks();break}
    case "close-job":await api("/api/jobs/"+el.dataset.id+"/close","POST",{});await refreshTasks();break;
    case "review":{await poll();const j=S.jobs.find(j=>j.id===el.dataset.id);if(j?.status!=="ready"||!j.result){await refreshTasks();break;}const d=JSON.parse(j.result);
      if(isOptimization(j.kind))return previewOptimization(j,d);
      if(j.kind==="insert_segment")return previewInsertion(j,d,{modal,button,esc});
      if(j.kind==="scene_view"||j.kind==="scene_grid")return staging.review(j,d);
      let preview=d.prompt||d.script;
      if(d.shots)preview+="\n\n"+d.shots.map((s,i)=>{
        const refs=(s.assetIds||[]).map(id=>d.assetLabels?.[id]).filter(Boolean);
        const heading=s.segment&&s.segment!==d.shots[i-1]?.segment?"片段 "+s.segment+"\n":"";
        return heading+pad(i+1)+"  "+s.title+" · "+s.duration+" 秒\n"+s.prompt+(refs.length?"\n参考资产："+refs.join("、"):"");
      }).join("\n\n");
      const destination=d.newProjectName?`采用后将创建独立项目「${d.newProjectName}」。`:
        d.shots&&(S.p.shots.length||S.p.script)?"采用后将创建一个独立的分镜项目。":"";
      const digest=j.kind==="board"&&d.sourceDigest?` data-digest="${esc(d.sourceDigest)}"`:"";
      const sourceShot=j.kind==="prompt"&&j.shot?` data-shot="${esc(j.shot)}"`:"";
      modal("预览草案",`${library.appearances(d)}<div class="read-box">${esc(preview)}</div>${destination?`<p class="hint">${esc(destination)}</p>`:""}`,button("close","返回","light")+button("adopt","采用草案","accent","check",`data-id="${j.id}" data-project="${esc(S.p.id)}"${sourceShot}${digest}`));break}
    case "adopt":{
      if(S.p?.id!==el.dataset.project||!el.closest("dialog[open]"))break;
      const active=projectLoad,p=await api("/api/jobs/"+el.dataset.id+"/adopt","POST",{sourceDigest:el.dataset.digest});
      if(active===projectLoad&&el.closest("dialog[open]")){
        close();S.page="board";S.jobs=[];jobSignature="";setProject(p,el.dataset.shot);
        if(el.hasAttribute("data-scene-adopt")||el.hasAttribute("data-grid-adopt")){S.tab="advanced";inspector();toast(el.hasAttribute("data-grid-adopt")?"九宫格已用于此场景":"机位图已加入场景");}
        if(el.dataset.inserted){$(".shot-card.selected")?.scrollIntoView({block:"nearest",inline:"center"});toast("新片段已导入当前项目");}
      }
      await listProjects();await poll();break}
    case "view-rough":{const v=S.p.roughs.find(v=>v.id===el.dataset.id);modal("整片试拍",`<video style="width:100%" src="${url(v.file)}" controls></video><a class="button light" href="${url(v.file)}" download="试拍.mp4">保存 MP4</a>`);break}
    case "export":await openExport();break;
    case "score":await openExport(false,{},true);break;
    case "assemble":await openExport(true);break;
    case "cut-start":return startCut(el.form);
    case "cut-review":return reviewCut(el.dataset.id,!!el.closest("#chat-result"));
    case "do-export":await submitExport();break;
    case "reveal":await api("/api/exports/"+el.dataset.id+"/reveal","POST",{});break;
  }
}
document.addEventListener("click",async event=>{
  const el=event.target.closest("[data-do]");if(!el||el.disabled||el.dataset.busy)return;
  el.dataset.busy="1";try{await perform(el.dataset.do,el)}catch(err){fail(err)}finally{delete el.dataset.busy}
});
document.addEventListener("submit",e=>e.preventDefault());
document.addEventListener("change",e=>{
  if(!e.target.matches("#project-picker input"))return;
  const count=document.querySelectorAll("#project-picker input:checked").length;
  const submit=$('[data-do="ask-remove-selection"]');
  submit.disabled=!count;submit.textContent=count?`删除所选项目（${count}）`:"删除所选项目";
});
$("#dialog").addEventListener("close",()=>{
  if($("#dialog").open)return;
  $("#recording-form")?.dispose?.();
  $("#cut-editor")?.dispose?.();
  $("#scene-grid-form")?.dispose?.();
  $("#dialog").querySelectorAll("audio,video").forEach(player=>player.pause());
});
window.addEventListener("pagehide",()=>$("#recording-form")?.dispose?.());
document.addEventListener("keydown",e=>{
  if(e.code==="Space"&&!$("#dialog").open&&S.page==="board"&&!e.target.closest("input,textarea,select,button,#inspector")){
    e.preventDefault();playback().catch(fail);
  }
});
let dragId=null;
$("#strip").addEventListener("dragstart",e=>{const c=e.target.closest(".shot-card");if(c){dragId=c.dataset.id;e.dataTransfer.effectAllowed="move";e.dataTransfer.setData("text/plain",dragId)}});
$("#strip").addEventListener("dragover",e=>{if(dragId){e.preventDefault();e.target.closest(".shot-card")?.classList.add("drag-over")}});
$("#strip").addEventListener("dragleave",e=>e.target.closest(".shot-card")?.classList.remove("drag-over"));
$("#strip").addEventListener("drop",async e=>{e.preventDefault();const id=e.target.closest(".shot-card")?.dataset.id;if(id&&dragId&&id!==dragId){const ids=S.p.shots.map(s=>s.id);const at=ids.indexOf(id);ids.splice(ids.indexOf(dragId),1);ids.splice(at,0,dragId);try{await reorder(ids)}catch(err){fail(err)}}dragId=null});
$("#strip").addEventListener("dragend",()=>{dragId=null;document.querySelectorAll(".drag-over").forEach(e=>e.classList.remove("drag-over"))});
window.addEventListener("beforeunload",e=>{if(hasEdits()||saving){e.preventDefault();e.returnValue=""}});
async function boot(){
  paintIcons();[S.projects,S.cfg]=await Promise.all([api("/api/projects"),api("/api/settings")]);
  const id=localStorage.getItem("studio-project");
  quick.checkProjects(S.projects);
  if(S.projects.length)await openProject(S.projects.find(v=>v.id===id)?.id||S.projects[0].id);
  else setProject(null);
  setInterval(()=>refreshTasks().catch(()=>{}),2500);
}
boot().catch(err=>{status("启动失败");toast(err.message)});
